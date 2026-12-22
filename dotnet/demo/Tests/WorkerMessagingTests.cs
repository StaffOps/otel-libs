using System.Diagnostics;
using System.Diagnostics.Metrics;
using System.Text;
using Microsoft.Extensions.Logging;
using RabbitMQ.Client;
using RabbitMQ.Client.Events;
using StaffOps.OtelHelper.RabbitMQ;
using StaffOps.OtelLibs.Demo.Messaging;
using StaffOps.OtelLibs.Demo.Worker;
using Ignore = Confluent.Kafka.Ignore;
using Error = Confluent.Kafka.Error;
using ErrorCode = Confluent.Kafka.ErrorCode;
using KafkaException = Confluent.Kafka.KafkaException;
using ConsumeException = Confluent.Kafka.ConsumeException;
using Partition = Confluent.Kafka.Partition;
using Offset = Confluent.Kafka.Offset;
using TopicPartition = Confluent.Kafka.TopicPartition;
using WatermarkOffsets = Confluent.Kafka.WatermarkOffsets;

namespace StaffOps.OtelLibs.Demo.Tests;

public sealed class WorkerMessagingTests : IDisposable
{
    private readonly BrokerSpanCollector _spans = new();

    public void Dispose() => _spans.Dispose();

    private static readonly ActivityContext Producer =
        new(ActivityTraceId.CreateRandom(), ActivitySpanId.CreateRandom(), ActivityTraceFlags.Recorded);

    private static string Traceparent => $"00-{Producer.TraceId}-{Producer.SpanId}-01";

    [Theory]
    [InlineData(1, false)]
    [InlineData(9, false)]
    [InlineData(10, true)]
    [InlineData(11, false)]
    [InlineData(20, true)]
    [InlineData(0, false)]
    public void EveryTenthMessage_IsNacked(long sequence, bool nack) => Assert.Equal(nack, RabbitOrderConsumer.Nacks(sequence));

    [Fact]
    public async Task RabbitDeliveries_AckNineNackTheTenthInsideTheProcessSpan()
    {
        var calls = new List<(string Method, ulong Tag, bool Requeue)>();
        var channel = Fake<IChannel>.Create((m, args) =>
        {
            switch (m.Name)
            {
                case nameof(IChannel.BasicAckAsync):
                    calls.Add(("ack", (ulong)args[0]!, false));
                    break;
                case nameof(IChannel.BasicNackAsync):
                    calls.Add(("nack", (ulong)args[0]!, (bool)args[2]!));
                    break;
            }

            return Loose.Default(m);
        });
        var logger = new RecordingLogger<RabbitOrderConsumer>();
        var owner = new RabbitOrderConsumer(null, logger, new RecordingLogger<TopologyKeeper>());
        var consumer = new OtelHelperAsyncConsumer(new RabbitOrderConsumer.DeliveryHandler(owner, channel), MessagingNames.RabbitQueue);
        Assert.Same(channel, consumer.Channel);

        for (ulong tag = 1; tag <= 10; tag++)
        {
            var properties = new BasicProperties { Headers = new Dictionary<string, object?> { ["traceparent"] = Traceparent } };
            await consumer.HandleBasicDeliverAsync("ctag", tag, false, MessagingNames.RabbitExchange, "order", properties,
                OrderPayload.EncodeBytes($"ok-{tag}", "ok"));
        }

        Assert.Equal(9, calls.Count(c => c.Method == "ack"));
        Assert.Equal(("nack", 10UL, false), Assert.Single(calls, c => c.Method == "nack"));

        var process = _spans.Stopped.Where(a => a.Kind == ActivityKind.Consumer).ToList();
        Assert.Equal(10, process.Count);
        Assert.All(process, span =>
        {
            Assert.Equal("process demo.dotnet.orders.rabbitmq", span.DisplayName);
            Assert.Equal(Producer.SpanId, span.ParentSpanId);
            Assert.Single(span.Links);
            Assert.Equal(ActivityStatusCode.Unset, span.Status);
        });
        Assert.Equal("nack", process[9].GetTagItem("otelhelper.messaging.settlement"));
        Assert.False((bool)process[9].GetTagItem("otelhelper.messaging.requeue")!);

        var processed = logger.Entries.Where(e => e.Message == "order message processed").ToList();
        Assert.Equal(10, processed.Count);
        Assert.Equal("ok-10", processed[9].Attributes["order.id"]);
        Assert.Equal("nack", processed[9].Attributes["demo.settlement"]);
        Assert.Equal(process[9].SpanId.ToHexString(), processed[9].SpanId);
    }

    [Fact]
    public async Task ABrokerCancel_DeclaresAndConsumesAgain()
    {
        var logger = new RecordingLogger<RabbitOrderConsumer>();
        var owner = new RabbitOrderConsumer(null, logger, new RecordingLogger<TopologyKeeper>());
        var handler = new RabbitOrderConsumer.DeliveryHandler(owner, null!);
        await handler.HandleBasicConsumeOkAsync("t");
        await handler.HandleBasicCancelOkAsync("t");
        await handler.HandleChannelShutdownAsync(new object(), new ShutdownEventArgs(ShutdownInitiator.Application, 200, "bye"));
        Assert.Empty(logger.Entries);

        await handler.HandleBasicCancelAsync("t");
        Assert.Equal("rabbitmq consumer cancelled by the broker", Assert.Single(logger.Entries).Message);

        // Without a broker the loop's declaration is a no-op: it runs once at start, then again after the cancel.
        using var cts = new CancellationTokenSource();
        var loop = owner.Keeper.RunAsync(cts.Token);
        await MessagingTests.Eventually(() => owner.Keeper.Declarations == 1, "declared");
        owner.OnCancelled();
        await MessagingTests.Eventually(() => owner.Keeper.Declarations == 2, "declared again");
        await cts.CancelAsync();
        await loop;
    }

    [Fact]
    public async Task RabbitConsumer_StopsCleanlyWithoutABroker()
    {
        var owner = new RabbitOrderConsumer(null, new RecordingLogger<RabbitOrderConsumer>(), new RecordingLogger<TopologyKeeper>());
        await owner.StartAsync(CancellationToken.None);
        await MessagingTests.Eventually(() => owner.Keeper.Declared, "declared");
        await owner.StopAsync(CancellationToken.None);
    }

    [Fact]
    public void Gauge_IsRegisteredOnTheDeadLetterQueue()
    {
        Assert.Equal([MessagingNames.DeadLetter], RabbitOrderConsumer.GaugeQueues);
        var connection = Fake<IConnection>.Create((m, _) => Loose.Default(m));
        var names = new List<string>();
        using var gauge = RabbitOrderConsumer.RegisterGauge(connection, "/");
        using var listener = new MeterListener
        {
            InstrumentPublished = (instrument, _) =>
            {
                if (instrument.Meter.Name == OtelRabbitMQExtensions.ScopeName)
                {
                    names.Add(instrument.Name);
                }
            },
        };
        listener.Start();
        Assert.Contains("otelhelper.rabbitmq.queue.messages", names);
        gauge.Unregister();
    }

    private sealed class FakeKafkaConsumer
    {
        private readonly Queue<object> _script;

        public FakeKafkaConsumer(params object[] script) => _script = new Queue<object>(script);

        public List<string> Calls { get; } = [];

        /// <summary>The partitions <c>Assignment</c> returns (null: none).</summary>
        public List<TopicPartition>? Assignment { get; init; }

        /// <summary>What <c>Position</c> returns.</summary>
        public Offset Position { get; init; } = Offset.Unset;

        /// <summary>What <c>QueryWatermarkOffsets</c> returns, or throws.</summary>
        public object? Watermarks { get; init; }

        /// <summary>The calls without the polls and the stall-check reads (their number depends on timing).</summary>
        public IEnumerable<string> Lifecycle => Calls.Where(c => c is not ("Consume" or "get_Assignment" or "Position" or "QueryWatermarkOffsets"));

        public Confluent.Kafka.IConsumer<Ignore, string> Client => Fake<Confluent.Kafka.IConsumer<Ignore, string>>.Create((m, args) =>
        {
            lock (Calls)
            {
                Calls.Add(m.Name == nameof(Confluent.Kafka.IConsumer<Ignore, string>.Commit) && args.Length == 1
                    ? $"Commit {((Confluent.Kafka.ConsumeResult<Ignore, string>)args[0]!).Offset.Value}"
                    : m.Name);
            }

            switch (m.Name)
            {
                case nameof(Confluent.Kafka.IConsumer<Ignore, string>.Consume):
                    // Consume(TimeSpan): the next scripted message or error, else nothing after a short wait.
                    if (_script.TryDequeue(out var next))
                    {
                        return next is Exception ex ? throw ex : next;
                    }

                    Thread.Sleep(2);
                    return null;
                case nameof(Confluent.Kafka.IConsumer<Ignore, string>.Commit) when args.Length == 0:
                    throw new KafkaException(new Error(ErrorCode.Local_NoOffset));
                case "get_Assignment":
                    return Assignment;
                case nameof(Confluent.Kafka.IConsumer<Ignore, string>.Position):
                    return Position;
                case nameof(Confluent.Kafka.IConsumer<Ignore, string>.QueryWatermarkOffsets):
                    return Watermarks is Exception failure ? throw failure : Watermarks;
                default:
                    return Loose.Default(m);
            }
        });
    }

    private static Confluent.Kafka.ConsumeResult<Ignore, string> Consumed(long offset) => new()
    {
        Topic = MessagingNames.KafkaTopic,
        Partition = new Partition(0),
        Offset = new Offset(offset),
        Message = new Confluent.Kafka.Message<Ignore, string>
        {
            Value = OrderPayload.Encode($"ok-{offset}", "ok"),
            Headers = new Confluent.Kafka.Headers { { "traceparent", Encoding.UTF8.GetBytes(Traceparent) } },
        },
    };

    [Fact]
    public async Task Kafka_ProcessesCommitsRebuildsAfterAnUnknownTopicAndClosesAtStop()
    {
        var first = new FakeKafkaConsumer(Consumed(1), new ConsumeException(new Confluent.Kafka.ConsumeResult<byte[], byte[]>(), new Error(ErrorCode.UnknownTopicOrPart)));
        var second = new FakeKafkaConsumer(new ConsumeException(new Confluent.Kafka.ConsumeResult<byte[], byte[]>(), new Error(ErrorCode.Local_Transport)), Consumed(2));
        var built = new Queue<FakeKafkaConsumer>([first, second]);
        var declarations = 0;
        var clientsClosed = false;
        var logger = new RecordingLogger<KafkaOrderConsumer>();
        var worker = new KafkaOrderConsumer(tracker =>
        {
            // The group assigns the one partition at once.
            tracker.Assigned(1);
            return built.Dequeue().Client;
        }, _ =>
        {
            Interlocked.Increment(ref declarations);
            return Task.CompletedTask;
        }, logger, new RecordingLogger<TopologyKeeper>(), () => clientsClosed = true, TimeSpan.FromMilliseconds(5), TimeSpan.FromMilliseconds(1),
            pollTimeout: TimeSpan.FromMilliseconds(5));

        using var cts = new CancellationTokenSource();
        var run = Task.Run(() => worker.RunAsync(cts.Token));
        await MessagingTests.Eventually(() => worker.Processed == 2, "both messages processed");
        await cts.CancelAsync();
        await run;

        await MessagingTests.Eventually(() => Volatile.Read(ref declarations) == 2, "declared again after the unknown topic");
        // Consume polls are left out: their number depends on timing.
        Assert.Equal(["Subscribe", "Commit 1", "Close", "Dispose"], first.Lifecycle);
        Assert.Equal(["Subscribe", "Commit 2", "Commit", "Close", "Dispose"], second.Lifecycle);
        Assert.Single(logger.Entries, e => e.Message == "kafka consumer stalled, built again");
        Assert.True(clientsClosed);

        var process = _spans.Stopped.Where(a => a.Kind == ActivityKind.Consumer).ToList();
        Assert.Equal(2, process.Count);
        Assert.All(process, span =>
        {
            Assert.Equal("process demo.dotnet.orders.kafka", span.DisplayName);
            Assert.Equal(Producer.SpanId, span.ParentSpanId);
            Assert.Single(span.Links);
        });
        Assert.Equal(["ok-1", "ok-2"], logger.Entries.Where(e => e.Message == "order message processed").Select(e => (string?)e.Attributes["order.id"]));
        Assert.Equal("unknown-topic", logger.Entries.Single(e => e.Message == "kafka consumer stalled, built again").Attributes["demo.reason"]);
        Assert.Contains(logger.Entries, e => e.Message == "kafka consume failed");
        // Nothing to commit at stop is not a failure.
        Assert.DoesNotContain(logger.Entries, e => e.Message == "shutdown step failed");
    }

    /// <summary>A clock that moves forward by <see cref="Step"/> at every read.</summary>
    private sealed class SteppingClock : TimeProvider
    {
        private long _ticks = new DateTimeOffset(2026, 12, 16, 22, 13, 37, TimeSpan.Zero).UtcTicks;

        public TimeSpan Step { get; set; } = TimeSpan.FromSeconds(20);

        public override DateTimeOffset GetUtcNow() => new(Interlocked.Add(ref _ticks, Step.Ticks), TimeSpan.Zero);
    }

    [Fact]
    public async Task Kafka_AConsumerWithoutPartitionsIsRebuiltAfterTheWindowWithOneWarn()
    {
        // The k8s01 recovery case: after the broker was replaced the rejoined consumer got no partition
        // and never another one; no error, no span. Two such consumers, then one that gets the partition.
        var stuck1 = new FakeKafkaConsumer();
        var stuck2 = new FakeKafkaConsumer();
        var healthy = new FakeKafkaConsumer(Consumed(7));
        var built = new Queue<(FakeKafkaConsumer Consumer, int Partitions)>([(stuck1, 0), (stuck2, 0), (healthy, 1)]);
        var declarations = 0;
        var logger = new RecordingLogger<KafkaOrderConsumer>();
        var worker = new KafkaOrderConsumer(tracker =>
        {
            var (consumer, partitions) = built.Dequeue();
            tracker.Assigned(partitions);
            return consumer.Client;
        }, _ =>
        {
            Interlocked.Increment(ref declarations);
            return Task.CompletedTask;
        }, logger, new RecordingLogger<TopologyKeeper>(), retryDelay: TimeSpan.FromMilliseconds(5), declareBackoff: TimeSpan.FromMilliseconds(1),
            clock: new SteppingClock(), pollTimeout: TimeSpan.FromMilliseconds(5));

        using var cts = new CancellationTokenSource();
        var run = Task.Run(() => worker.RunAsync(cts.Token));
        await MessagingTests.Eventually(() => worker.Processed == 1, "processed after the rebuilds");
        await cts.CancelAsync();
        await run;

        Assert.Equal(["Subscribe", "Close", "Dispose"], stuck1.Lifecycle);
        Assert.Equal(["Subscribe", "Close", "Dispose"], stuck2.Lifecycle);
        Assert.Equal(["Subscribe", "Commit 7", "Commit", "Close", "Dispose"], healthy.Lifecycle);
        await MessagingTests.Eventually(() => Volatile.Read(ref declarations) >= 3, "the topic declared again at each rebuild");
        var warning = Assert.Single(logger.Entries, e => e.Message == "kafka consumer stalled, built again");
        Assert.Equal(LogLevel.Warning, warning.Level);
        Assert.Equal("no-partition", warning.Attributes["demo.reason"]);
        Assert.Equal(60L, warning.Attributes["demo.window_seconds"]);
    }

    private static readonly TopicPartition Partition0 = new(MessagingNames.KafkaTopic, new Partition(0));

    [Fact]
    public async Task Kafka_AnIdleConsumerWithUnreadDataIsRebuiltWithOneWarn()
    {
        // The k8s01 re-run: after the broker was replaced the consumer kept its partition (no revoked or lost
        // callback, no error) but fetched nothing from the recreated topic, which holds new messages.
        var stalled1 = new FakeKafkaConsumer
        {
            Assignment = [Partition0], Position = new Offset(5),
            Watermarks = new WatermarkOffsets(new Offset(0), new Offset(9)),
        };
        var stalled2 = new FakeKafkaConsumer
        {
            // Past the high watermark: the topic was recreated and starts again at 0.
            Assignment = [Partition0], Position = new Offset(40),
            Watermarks = new WatermarkOffsets(new Offset(0), new Offset(3)),
        };
        // At the end of its partition after the message: the later stall checks find nothing unread, so it
        // stays until the stop and gets the final commit.
        var healthy = new FakeKafkaConsumer(Consumed(8))
        {
            Assignment = [Partition0], Position = new Offset(9),
            Watermarks = new WatermarkOffsets(new Offset(0), new Offset(9)),
        };
        var built = new Queue<FakeKafkaConsumer>([stalled1, stalled2, healthy]);
        var declarations = 0;
        var logger = new RecordingLogger<KafkaOrderConsumer>();
        var worker = new KafkaOrderConsumer(tracker =>
        {
            tracker.Assigned(1);
            return built.Dequeue().Client;
        }, _ =>
        {
            Interlocked.Increment(ref declarations);
            return Task.CompletedTask;
        }, logger, new RecordingLogger<TopologyKeeper>(), retryDelay: TimeSpan.FromMilliseconds(5), declareBackoff: TimeSpan.FromMilliseconds(1),
            clock: new SteppingClock(), pollTimeout: TimeSpan.FromMilliseconds(5));

        using var cts = new CancellationTokenSource();
        var run = Task.Run(() => worker.RunAsync(cts.Token));
        await MessagingTests.Eventually(() => worker.Processed == 1, "processed after the rebuilds");
        await cts.CancelAsync();
        await run;

        Assert.Equal(["Subscribe", "Close", "Dispose"], stalled1.Lifecycle);
        Assert.Equal(["Subscribe", "Close", "Dispose"], stalled2.Lifecycle);
        Assert.Contains("QueryWatermarkOffsets", stalled1.Calls);
        Assert.Equal(["Subscribe", "Commit 8", "Commit", "Close", "Dispose"], healthy.Lifecycle);
        await MessagingTests.Eventually(() => Volatile.Read(ref declarations) >= 3, "the topic declared again at each rebuild");
        var warning = Assert.Single(logger.Entries, e => e.Message == "kafka consumer stalled, built again");
        Assert.Equal("stalled", warning.Attributes["demo.reason"]);
    }

    [Fact]
    public async Task Kafka_AnUnknownTopicFromTheErrorHandlerRebuilds()
    {
        var first = new FakeKafkaConsumer();
        var second = new FakeKafkaConsumer(Consumed(9));
        var built = new Queue<FakeKafkaConsumer>([first, second]);
        var logger = new RecordingLogger<KafkaOrderConsumer>();
        var worker = new KafkaOrderConsumer(tracker =>
        {
            tracker.Assigned(1);
            var next = built.Dequeue();
            if (next == first)
            {
                // What the builder's error handler does for UNKNOWN_TOPIC_OR_PARTITION or _UNKNOWN_PARTITION.
                tracker.RequestRebuild();
            }

            return next.Client;
        }, _ => Task.CompletedTask, logger, new RecordingLogger<TopologyKeeper>(), retryDelay: TimeSpan.FromMilliseconds(5),
            declareBackoff: TimeSpan.FromMilliseconds(1), pollTimeout: TimeSpan.FromMilliseconds(5));

        using var cts = new CancellationTokenSource();
        var run = Task.Run(() => worker.RunAsync(cts.Token));
        await MessagingTests.Eventually(() => worker.Processed == 1, "processed after the rebuild");
        await cts.CancelAsync();
        await run;

        Assert.Equal(["Subscribe", "Close", "Dispose"], first.Lifecycle);
        Assert.Equal("error", Assert.Single(logger.Entries, e => e.Message == "kafka consumer stalled, built again").Attributes["demo.reason"]);
    }

    [Theory]
    [InlineData(9, 0, 9, false)]     // at the end
    [InlineData(5, 0, 9, true)]      // behind: unread data
    [InlineData(40, 0, 3, true)]     // past: the topic was recreated
    [InlineData(-1001, 0, 4, true)]  // unset while data exists
    [InlineData(-1001, 0, 0, false)] // unset, empty partition
    [InlineData(-1001, -1001, 2, true)]
    [InlineData(5, 0, -1001, false)] // high unknown: no decision
    public void Unread_ComparesThePositionWithTheHighWatermark(long position, long low, long high, bool unread) =>
        Assert.Equal(unread, KafkaOrderConsumer.Unread(new Offset(position), new WatermarkOffsets(new Offset(low), new Offset(high))));

    [Fact]
    public void HasUnreadData_ReadsOnlyTheTopicsPartitionsAndTreatsAnUnknownTopicAsStalled()
    {
        Assert.False(KafkaOrderConsumer.HasUnreadData(new FakeKafkaConsumer().Client));
        Assert.False(KafkaOrderConsumer.HasUnreadData(new FakeKafkaConsumer
        {
            Assignment = [new TopicPartition("other", new Partition(0))], Position = new Offset(1),
            Watermarks = new WatermarkOffsets(new Offset(0), new Offset(9)),
        }.Client));
        Assert.True(KafkaOrderConsumer.HasUnreadData(new FakeKafkaConsumer
        {
            Assignment = [Partition0], Watermarks = new KafkaException(new Error(ErrorCode.UnknownTopicOrPart)),
        }.Client));
        Assert.False(KafkaOrderConsumer.HasUnreadData(new FakeKafkaConsumer
        {
            Assignment = [Partition0], Watermarks = new KafkaException(new Error(ErrorCode.Local_Transport)),
        }.Client));
        Assert.False(KafkaOrderConsumer.HasUnreadData(new FakeKafkaConsumer
        {
            Assignment = [Partition0], Position = new Offset(9), Watermarks = new WatermarkOffsets(new Offset(0), new Offset(9)),
        }.Client));
    }

    [Fact]
    public void Tracker_RebuildRequestIsTakenOnceAndClearedByReset()
    {
        var tracker = new AssignmentTracker();
        Assert.False(tracker.TakeRebuildRequest());
        tracker.RequestRebuild();
        Assert.True(tracker.TakeRebuildRequest());
        Assert.False(tracker.TakeRebuildRequest());
        tracker.RequestRebuild();
        tracker.Reset();
        Assert.False(tracker.TakeRebuildRequest());
    }

    [Fact]
    public void Tracker_CountsAssignedRevokedAndLostPartitions()
    {
        var clock = new SteppingClock { Step = TimeSpan.Zero };
        var tracker = new AssignmentTracker(clock);
        tracker.Reset();
        Assert.True(tracker.UnassignedFor(TimeSpan.Zero));
        Assert.False(tracker.UnassignedFor(TimeSpan.FromSeconds(1)));

        tracker.Assigned(1);
        Assert.Equal(1, tracker.Partitions);
        Assert.False(tracker.UnassignedFor(TimeSpan.Zero));
        tracker.Revoked(1);
        Assert.Equal(0, tracker.Partitions);
        tracker.Revoked(1); // nothing left to revoke
        Assert.Equal(0, tracker.Partitions);

        clock.Step = TimeSpan.FromSeconds(30);
        Assert.False(tracker.UnassignedFor(TimeSpan.FromSeconds(60)));
        Assert.True(tracker.UnassignedFor(TimeSpan.FromSeconds(60)));

        tracker.Assigned(2);
        tracker.Lost();
        Assert.Equal(0, tracker.Partitions);
        tracker.Assigned(-1); // ignored
        Assert.Equal(0, tracker.Partitions);
    }

    [Fact]
    public async Task Kafka_ACommitFailureIsAWarnAndTheLoopGoesOn()
    {
        var logger = new RecordingLogger<KafkaOrderConsumer>();
        var worker = new KafkaOrderConsumer(_ => throw new NotSupportedException(), _ => Task.CompletedTask, logger,
            new RecordingLogger<TopologyKeeper>());
        var consumer = Fake<Confluent.Kafka.IConsumer<Ignore, string>>.Create((m, _) =>
            m.Name == nameof(Confluent.Kafka.IConsumer<Ignore, string>.Commit) ? throw new KafkaException(new Error(ErrorCode.Local_Transport)) : Loose.Default(m));

        await worker.HandleAsync(consumer, Consumed(3));

        Assert.Equal(0, worker.Processed);
        Assert.Contains(logger.Entries, e => e.Message == "kafka commit failed" && e.Level == LogLevel.Warning);
    }
}
