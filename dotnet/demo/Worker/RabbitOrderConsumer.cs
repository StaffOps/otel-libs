using System.Diagnostics;
using RabbitMQ.Client;
using RabbitMQ.Client.Events;
using StaffOps.OtelHelper.RabbitMQ;
using StaffOps.OtelLibs.Demo.Messaging;

namespace StaffOps.OtelLibs.Demo.Worker;

/// <summary>
/// The worker's RabbitMQ consumer (messaging design MQ-D25 items 2, 3 and 5): an
/// <c>OtelHelperAsyncConsumer</c> on the queue, so each delivery runs in the helper's CONSUMER span;
/// every tenth message is nacked without requeue (the broker moves it to the dead-letter queue), the
/// others are acked, both inside the span. The worker registers the queue-depth gauge
/// (<c>otelhelper.rabbitmq.queue.messages</c>) on the dead-letter queue. The declaration loop connects,
/// declares the topology and starts consuming; it runs again after a recovery, a broker cancel of the
/// consumer, or a closed consumer channel. At stop: cancel the consumer (the message in progress
/// finishes), close the channel, unregister the gauge, close the connection, each within its own timeout.
/// </summary>
public sealed class RabbitOrderConsumer : BackgroundService
{
    /// <summary>Every <see cref="NackEvery"/>-th message is nacked without requeue.</summary>
    public const int NackEvery = 10;

    /// <summary>Unacknowledged deliveries per consumer.</summary>
    public const ushort Prefetch = 10;

    /// <summary>The interval of the check for a closed consumer channel.</summary>
    public static readonly TimeSpan WatchInterval = TimeSpan.FromSeconds(5);

    private readonly RabbitLink? _link;
    private readonly ILogger<RabbitOrderConsumer> _logger;
    private long _received;
    private volatile bool _consuming;
    private IChannel? _channel;
    private string? _consumerTag;
    private IDisposable? _gauge;

    /// <summary>A consumer on <paramref name="link"/> (null in tests: no broker).</summary>
    public RabbitOrderConsumer(RabbitLink? link, ILogger<RabbitOrderConsumer> logger, ILogger<TopologyKeeper> keeperLogger)
    {
        ArgumentNullException.ThrowIfNull(logger);
        _link = link;
        _logger = logger;
        Keeper = new TopologyKeeper("rabbitmq", DeclareAndConsumeAsync, keeperLogger);
        if (link is not null)
        {
            link.Reconnected += Keeper.RequestRedeclare;
        }
    }

    /// <summary>The declaration loop (connect, declare, consume).</summary>
    public TopologyKeeper Keeper { get; }

    /// <summary>The queues of the gauge: the dead-letter queue only.</summary>
    public static IReadOnlyList<string> GaugeQueues { get; } = [MessagingNames.DeadLetter];

    /// <summary>True for the deliveries that are nacked: the tenth, the twentieth, … of this process.</summary>
    public static bool Nacks(long sequence) => sequence > 0 && sequence % NackEvery == 0;

    /// <summary>Registers the gauge on the dead-letter queue of <paramref name="connection"/>.</summary>
    public static RabbitMQQueueDepth RegisterGauge(IConnection connection, string virtualHost) =>
        RabbitMQQueueDepth.Register(connection, virtualHost, GaugeQueues);

    /// <summary>
    /// Settles one delivery inside its process span: nack without requeue for every tenth, ack otherwise
    /// (the helper's <c>NackAsync</c> sets the settlement attributes; the span stays Unset). Returns true for a nack.
    /// </summary>
    public async Task<bool> SettleAsync(IChannel channel, ulong deliveryTag, ReadOnlyMemory<byte> body, CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(channel);
        var nack = Nacks(Interlocked.Increment(ref _received));
        DemoLog.Write(_logger, LogLevel.Information, "order message processed", null,
            ("messaging.system.name", "rabbitmq"), ("order.id", OrderPayload.OrderId(body.Span)), ("demo.settlement", nack ? "nack" : "ack"));
        if (nack)
        {
            await channel.NackAsync(deliveryTag, false, false, cancellationToken);
        }
        else
        {
            await channel.BasicAckAsync(deliveryTag, false, cancellationToken);
        }

        return nack;
    }

    /// <summary>The broker cancelled the consumer (the queue was deleted): declare and consume again.</summary>
    public void OnCancelled()
    {
        _consuming = false;
        DemoLog.Write(_logger, LogLevel.Warning, "rabbitmq consumer cancelled by the broker", null,
            ("messaging.destination.name", MessagingNames.RabbitQueue));
        Keeper.RequestRedeclare();
    }

    /// <inheritdoc />
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        await Task.Yield();
        // No ambient span: the delivery callbacks and the loop run outside any span.
        Activity.Current = null;
        var declaring = Keeper.RunAsync(stoppingToken);
        try
        {
            using var timer = new PeriodicTimer(WatchInterval);
            while (await timer.WaitForNextTickAsync(stoppingToken))
            {
                // A channel the broker closed is not recovered by RabbitMQ.Client: start again.
                if (Keeper.Declared && Volatile.Read(ref _channel) is { IsOpen: false } && _link?.Connection is { IsOpen: true })
                {
                    _consuming = false;
                    Keeper.RequestRedeclare();
                }
            }
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
        {
            // Stopping.
        }

        // A declaration still waiting on the broker is not awaited.
        _ = declaring.ContinueWith(static t => _ = t.Exception, CancellationToken.None,
            TaskContinuationOptions.OnlyOnFaulted | TaskContinuationOptions.ExecuteSynchronously, TaskScheduler.Default);
        await StopConsumingAsync();
    }

    [System.Diagnostics.CodeAnalysis.ExcludeFromCodeCoverage(Justification = "Needs RabbitMQ: exercised by the cluster run (MX19).")]
    private async Task DeclareAndConsumeAsync(CancellationToken cancellationToken)
    {
        if (_link is null)
        {
            return;
        }

        await _link.DeclareAsync(cancellationToken);
        var connection = _link.Connection ?? throw new InvalidOperationException("RabbitMQ is not connected");
        _gauge ??= RegisterGauge(connection, _link.VirtualHost);
        if (_consuming && Volatile.Read(ref _channel) is { IsOpen: true })
        {
            return;
        }

        if (Volatile.Read(ref _channel) is { } previous)
        {
            await RabbitLink.CloseQuietlyAsync(previous);
        }

        var channel = await connection.CreateOtelHelperChannelAsync(cancellationToken: cancellationToken);
        await channel.BasicQosAsync(0, Prefetch, false);
        Volatile.Write(ref _channel, channel);
        var consumerTag = await channel.BasicConsumeAsync(MessagingNames.RabbitQueue, false,
            new OtelHelperAsyncConsumer(new DeliveryHandler(this, channel), MessagingNames.RabbitQueue));
        Volatile.Write(ref _consumerTag, consumerTag);
        _consuming = true;
    }

    [System.Diagnostics.CodeAnalysis.ExcludeFromCodeCoverage(Justification = "Needs RabbitMQ: exercised by the cluster run (MX19).")]
    private async Task StopConsumingAsync()
    {
        if (Volatile.Read(ref _channel) is { } channel)
        {
            if (Volatile.Read(ref _consumerTag) is { } tag)
            {
                await ShutdownSteps.RunAsync("rabbitmq consumer cancel", () => channel.BasicCancelAsync(tag),
                    MessagingShutdown.WorkerRabbitCancel, _logger);
            }

            await ShutdownSteps.RunAsync("rabbitmq channel close", () => channel.CloseAsync(),
                MessagingShutdown.WorkerRabbitChannelClose, _logger);
        }

        // The gauge holds a channel on the connection: unregister it first.
        _gauge?.Dispose();
        if (_link is not null)
        {
            await ShutdownSteps.RunAsync("rabbitmq connection close", _link.CloseConnectionAsync,
                MessagingShutdown.WorkerRabbitConnectionClose, _logger);
        }
    }

    /// <summary>The application consumer inside <c>OtelHelperAsyncConsumer</c>: settles each delivery.</summary>
    public sealed class DeliveryHandler(RabbitOrderConsumer owner, IChannel channel) : IAsyncBasicConsumer
    {
        /// <inheritdoc />
        public IChannel? Channel => channel;

        /// <inheritdoc />
        public Task HandleBasicCancelAsync(string consumerTag, CancellationToken cancellationToken = default)
        {
            owner.OnCancelled();
            return Task.CompletedTask;
        }

        /// <inheritdoc />
        public Task HandleBasicCancelOkAsync(string consumerTag, CancellationToken cancellationToken = default) => Task.CompletedTask;

        /// <inheritdoc />
        public Task HandleBasicConsumeOkAsync(string consumerTag, CancellationToken cancellationToken = default) => Task.CompletedTask;

        /// <inheritdoc />
        public Task HandleBasicDeliverAsync(string consumerTag, ulong deliveryTag, bool redelivered, string exchange, string routingKey,
            IReadOnlyBasicProperties properties, ReadOnlyMemory<byte> body, CancellationToken cancellationToken = default) =>
            owner.SettleAsync(channel, deliveryTag, body, cancellationToken);

        /// <inheritdoc />
        public Task HandleChannelShutdownAsync(object source, ShutdownEventArgs reason) => Task.CompletedTask;
    }
}
