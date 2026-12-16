using System.Diagnostics;
using Confluent.Kafka;
using StaffOps.OtelHelper.Kafka;
using StaffOps.OtelLibs.Demo.Messaging;

namespace StaffOps.OtelLibs.Demo.Worker;

/// <summary>
/// The worker's Kafka consumer (messaging design MQ-D25 items 2, 3 and 5): a helper consumer
/// (<c>OtelHelperConsumerBuilder</c>, group <c>demo-workers-dotnet</c>, from the earliest offset,
/// auto-commit off) whose blocking <c>Consume</c> runs in its own task, outside any span. Each message
/// is processed in the helper's CONSUMER span (<c>ProcessAsync</c>), then committed. The topic is
/// declared first by its own loop; after an unknown-topic or topic-id error, or when the consumer has
/// held no partition of the topic for <see cref="DefaultNoAssignmentWindow"/> (a replaced broker), the
/// loop declares again and the consumer is closed and built again. At stop the message in progress finishes with its
/// commit, then one more commit and the close, each within its own timeout.
/// </summary>
public sealed class KafkaOrderConsumer : BackgroundService
{
    /// <summary>The wait before a consumer is built again, and between two checks for the first declaration.</summary>
    public static readonly TimeSpan DefaultRetryDelay = TimeSpan.FromSeconds(1);

    /// <summary>
    /// A consumer that holds no partition of the topic this long, or that consumed nothing this long while an
    /// assigned partition has data it has not read, is declared again and rebuilt.
    /// </summary>
    public static readonly TimeSpan DefaultNoAssignmentWindow = TimeSpan.FromSeconds(60);

    /// <summary>How often an idle consumer's positions are compared with the partitions' high watermarks.</summary>
    public static readonly TimeSpan DefaultStallCheckInterval = TimeSpan.FromSeconds(10);

    /// <summary>The timeout of one high-watermark query.</summary>
    public static readonly TimeSpan WatermarkTimeout = MessagingShutdown.WorkerKafkaStallCheck;

    /// <summary>The wait of one <c>Consume</c> call; the stop and the assignment are checked between calls.</summary>
    public static readonly TimeSpan DefaultPollTimeout = MessagingShutdown.WorkerKafkaPoll;

    private readonly Func<AssignmentTracker, IConsumer<Ignore, string>> _build;
    private readonly ILogger<KafkaOrderConsumer> _logger;
    private readonly Action? _closeClients;
    private readonly TimeSpan _retryDelay;
    private readonly TimeSpan _noAssignmentWindow;
    private readonly TimeSpan _pollTimeout;
    private readonly TimeSpan _stallCheckInterval;
    private readonly TimeProvider _clock;
    private bool _rebuildSeries;
    private DateTimeOffset _lastConsumed;
    private DateTimeOffset _lastStallCheck;

    /// <summary>
    /// A consumer of the consumers <paramref name="build"/> makes (it wires their partition handlers to the
    /// tracker it gets), with the topic declared by <paramref name="declare"/>; <paramref name="closeClients"/>
    /// closes the other clients at the end. <paramref name="clock"/> times the no-assignment window.
    /// </summary>
    public KafkaOrderConsumer(Func<AssignmentTracker, IConsumer<Ignore, string>> build, Func<CancellationToken, Task> declare,
        ILogger<KafkaOrderConsumer> logger, ILogger<TopologyKeeper> keeperLogger, Action? closeClients = null, TimeSpan? retryDelay = null,
        TimeSpan? declareBackoff = null, TimeProvider? clock = null, TimeSpan? noAssignmentWindow = null, TimeSpan? pollTimeout = null,
        TimeSpan? stallCheckInterval = null)
    {
        ArgumentNullException.ThrowIfNull(build);
        ArgumentNullException.ThrowIfNull(logger);
        _build = build;
        _logger = logger;
        _closeClients = closeClients;
        _retryDelay = retryDelay ?? DefaultRetryDelay;
        _noAssignmentWindow = noAssignmentWindow ?? DefaultNoAssignmentWindow;
        _pollTimeout = pollTimeout ?? DefaultPollTimeout;
        _stallCheckInterval = stallCheckInterval ?? DefaultStallCheckInterval;
        _clock = clock ?? TimeProvider.System;
        Tracker = new AssignmentTracker(_clock);
        Keeper = new TopologyKeeper("kafka", declare, keeperLogger, declareBackoff);
    }

    /// <summary>The partitions of the topic the current consumer holds.</summary>
    public AssignmentTracker Tracker { get; }

    /// <summary>The topic's declaration loop.</summary>
    public TopologyKeeper Keeper { get; }

    /// <summary>Messages processed and committed so far.</summary>
    public long Processed => Interlocked.Read(ref _processed);

    private long _processed;

    /// <summary>Builds the consumer and the admin client from <paramref name="settings"/>.</summary>
    [System.Diagnostics.CodeAnalysis.ExcludeFromCodeCoverage(Justification = "Builds broker clients: exercised by the cluster run (MX19).")]
    public static KafkaOrderConsumer Create(MessagingSettings settings, ILogger<KafkaOrderConsumer> logger, ILogger<TopologyKeeper> keeperLogger)
    {
        ArgumentNullException.ThrowIfNull(settings);
        var admin = new AdminClientBuilder(settings.KafkaAdmin("worker")).Build();
        return new KafkaOrderConsumer(tracker => new OtelHelperConsumerBuilder<Ignore, string>(settings.KafkaConsumer())
                .SetPartitionsAssignedHandler((_, partitions) => tracker.Assigned(partitions.Count(p => p.Topic == MessagingNames.KafkaTopic)))
                .SetPartitionsRevokedHandler((_, partitions) => tracker.Revoked(partitions.Count(p => p.Topic == MessagingNames.KafkaTopic)))
                .SetPartitionsLostHandler((_, _) => tracker.Lost())
                // librdkafka reports a deleted or recreated topic here, not always through Consume.
                .SetErrorHandler((_, error) =>
                {
                    if (KafkaTopology.IsUnknownTopic(error))
                    {
                        tracker.RequestRebuild();
                    }
                })
                .Build(),
            ct => KafkaTopology.DeclareAsync(admin, ct), logger, keeperLogger, admin.Dispose);
    }

    /// <inheritdoc />
    protected override Task ExecuteAsync(CancellationToken stoppingToken) =>
        Task.Run(() => RunAsync(stoppingToken), CancellationToken.None);

    /// <summary>The declaration loop and the consume loop until <paramref name="stoppingToken"/> is cancelled, then the shutdown steps.</summary>
    public async Task RunAsync(CancellationToken stoppingToken)
    {
        // The loop has no ambient span: each process span has the producer's context only (one link).
        Activity.Current = null;
        var declaring = Keeper.RunAsync(stoppingToken);
        IConsumer<Ignore, string>? consumer = null;
        try
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                if (!Keeper.Declared)
                {
                    await Task.Delay(_retryDelay, stoppingToken);
                    continue;
                }

                try
                {
                    Tracker.Reset();
                    _lastConsumed = _lastStallCheck = _clock.GetUtcNow();
                    consumer = _build(Tracker);
                    consumer.Subscribe(MessagingNames.KafkaTopic);
                    await ConsumeAsync(consumer, stoppingToken);
                }
                catch (Exception ex) when (ex is not OperationCanceledException || !stoppingToken.IsCancellationRequested)
                {
                    // Never end the worker over a client failure (it would stop the host): build a new consumer.
                    DemoLog.Write(_logger, LogLevel.Warning, "kafka consumer failed, built again", ex,
                        ("messaging.destination.name", MessagingNames.KafkaTopic));
                }

                // Unknown topic or a failure: this consumer may hold the deleted topic's id; build a new one.
                if (consumer is not null)
                {
                    await CloseAsync(consumer, commit: false);
                    consumer = null;
                }

                await Task.Delay(_retryDelay, stoppingToken);
            }
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
        {
            // Stopping.
        }
        finally
        {
            if (consumer is not null)
            {
                await CloseAsync(consumer, commit: true);
            }

            if (_closeClients is not null)
            {
                await ShutdownSteps.RunBlockingAsync("kafka admin close", _closeClients, MessagingShutdown.WorkerKafkaAdminClose, _logger);
            }

            // A declaration still waiting on the broker (a topic creation is not cancellable) is not awaited.
            _ = declaring.ContinueWith(static t => _ = t.Exception, CancellationToken.None,
                TaskContinuationOptions.OnlyOnFaulted | TaskContinuationOptions.ExecuteSynchronously, TaskScheduler.Default);
        }
    }

    // Returns when the consumer must be built again; throws when stopping.
    private async Task ConsumeAsync(IConsumer<Ignore, string> consumer, CancellationToken stoppingToken)
    {
        while (true)
        {
            stoppingToken.ThrowIfCancellationRequested();
            if (RebuildReason(consumer) is { } reason)
            {
                Rebuild(reason, null);
                return;
            }

            ConsumeResult<Ignore, string>? result;
            try
            {
                result = consumer.Consume(_pollTimeout);
            }
            catch (ConsumeException ex) when (KafkaTopology.IsUnknownTopic(ex.Error))
            {
                Rebuild("unknown-topic", ex);
                return;
            }
            catch (ConsumeException ex)
            {
                DemoLog.Write(_logger, LogLevel.Warning, "kafka consume failed", ex, ("messaging.destination.name", MessagingNames.KafkaTopic));
                await Task.Delay(_retryDelay, stoppingToken);
                continue;
            }

            if (result?.Message is null)
            {
                continue;
            }

            // Progress: a later stall starts a new series.
            _lastConsumed = _clock.GetUtcNow();
            _rebuildSeries = false;
            await HandleAsync(consumer, result);
        }
    }

    /// <summary>
    /// Why the current consumer must be built again, or null: an unknown topic reported by the error handler
    /// (<c>error</c>); no partition of the topic for the whole window (<c>no-partition</c>); nothing consumed for
    /// the whole window while an assigned partition has data it has not read (<c>stalled</c>, checked at most
    /// every <see cref="DefaultStallCheckInterval"/>).
    /// </summary>
    private string? RebuildReason(IConsumer<Ignore, string> consumer)
    {
        if (Tracker.TakeRebuildRequest())
        {
            return "error";
        }

        if (Tracker.Partitions == 0 && Tracker.UnassignedFor(_noAssignmentWindow))
        {
            return "no-partition";
        }

        var now = _clock.GetUtcNow();
        if (now - _lastConsumed < _noAssignmentWindow || now - _lastStallCheck < _stallCheckInterval)
        {
            return null;
        }

        _lastStallCheck = now;
        return HasUnreadData(consumer) ? "stalled" : null;
    }

    // One WARN per series of rebuilds (reset by the next consumed message); the topic is declared again.
    private void Rebuild(string reason, Exception? exception)
    {
        if (!_rebuildSeries)
        {
            _rebuildSeries = true;
            DemoLog.Write(_logger, LogLevel.Warning, "kafka consumer stalled, built again", exception,
                ("messaging.destination.name", MessagingNames.KafkaTopic), ("demo.reason", reason),
                ("demo.window_seconds", (long)_noAssignmentWindow.TotalSeconds));
        }

        Keeper.RequestRedeclare();
    }

    /// <summary>
    /// True when an assigned partition of the topic has data the consumer is not reading
    /// (<see cref="Unread"/>), or its watermarks name an unknown topic or partition. After a broker
    /// replacement the client can keep a partition of the deleted topic: the group assignment is unchanged
    /// (no revoked or lost callback, no error) but nothing is fetched from the recreated topic.
    /// </summary>
    public static bool HasUnreadData(IConsumer<Ignore, string> consumer)
    {
        ArgumentNullException.ThrowIfNull(consumer);
        List<TopicPartition>? assignment;
        try
        {
            assignment = consumer.Assignment;
        }
        catch (KafkaException)
        {
            return false;
        }

        foreach (var partition in assignment ?? new List<TopicPartition>())
        {
            if (partition.Topic != MessagingNames.KafkaTopic)
            {
                continue;
            }

            try
            {
                var watermarks = consumer.QueryWatermarkOffsets(partition, WatermarkTimeout);
                if (watermarks is not null && Unread(consumer.Position(partition), watermarks))
                {
                    return true;
                }
            }
            catch (KafkaException ex) when (KafkaTopology.IsUnknownTopic(ex.Error))
            {
                return true;
            }
            catch (KafkaException)
            {
                // Broker not reachable now: no decision; the next check tries again.
            }
        }

        return false;
    }

    /// <summary>
    /// True when the consumer is not at the end of the partition: its position is behind the high watermark
    /// (unread data), past it (the topic was recreated and starts again at 0), or unset while the partition
    /// holds data.
    /// </summary>
    public static bool Unread(Offset position, WatermarkOffsets watermarks)
    {
        ArgumentNullException.ThrowIfNull(watermarks);
        var high = watermarks.High;
        if (high.IsSpecial)
        {
            return false;
        }

        if (position.IsSpecial)
        {
            var low = watermarks.Low.IsSpecial ? 0 : watermarks.Low.Value;
            return high.Value > low;
        }

        return position.Value != high.Value;
    }

    /// <summary>Processes <paramref name="result"/> in the helper's CONSUMER span, then commits it.</summary>
    public async Task HandleAsync(IConsumer<Ignore, string> consumer, ConsumeResult<Ignore, string> result)
    {
        ArgumentNullException.ThrowIfNull(consumer);
        ArgumentNullException.ThrowIfNull(result);
        try
        {
            await consumer.ProcessAsync(result, (message, _) =>
            {
                DemoLog.Write(_logger, LogLevel.Information, "order message processed", null,
                    ("messaging.system.name", "kafka"), ("order.id", OrderPayload.OrderId(message.Message?.Value)));
                return Task.CompletedTask;
            });
        }
        catch (Exception ex)
        {
            // The helper recorded the handler's failure on the span; the message is still committed.
            DemoLog.Write(_logger, LogLevel.Warning, "order message not processed", ex, ("messaging.system.name", "kafka"));
        }

        try
        {
            consumer.Commit(result);
            Interlocked.Increment(ref _processed);
        }
        catch (KafkaException ex)
        {
            // Not committed: the message is delivered again after a restart or a rebalance.
            DemoLog.Write(_logger, LogLevel.Warning, "kafka commit failed", ex, ("messaging.destination.name", MessagingNames.KafkaTopic));
        }
    }

    // The last commit (stopping only) and the close, each within its own timeout (MQ-D25 item 5).
    private async Task CloseAsync(IConsumer<Ignore, string> consumer, bool commit)
    {
        if (commit)
        {
            await ShutdownSteps.RunBlockingAsync("kafka final commit", () =>
            {
                try
                {
                    consumer.Commit();
                }
                catch (KafkaException ex) when (ex.Error.Code == ErrorCode.Local_NoOffset)
                {
                    // Nothing consumed since the last commit.
                }
            }, MessagingShutdown.WorkerKafkaCommit, _logger);
        }

        await ShutdownSteps.RunBlockingAsync("kafka consumer close", () =>
        {
            consumer.Close();
            consumer.Dispose();
        }, MessagingShutdown.WorkerKafkaClose, _logger);
    }
}
