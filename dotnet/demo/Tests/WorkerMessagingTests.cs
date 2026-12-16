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
                    var token = (CancellationToken)args[0]!;
                    if (_script.TryDequeue(out var next))
                    {
                        return next is Exception ex ? throw ex : next;
                    }

                    token.WaitHandle.WaitOne();
                    throw new OperationCanceledException(token);
                case nameof(Confluent.Kafka.IConsumer<Ignore, string>.Commit) when args.Length == 0:
                    throw new KafkaException(new Error(ErrorCode.Local_NoOffset));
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
        var worker = new KafkaOrderConsumer(() => built.Dequeue().Client, _ =>
        {
            Interlocked.Increment(ref declarations);
            return Task.CompletedTask;
        }, logger, new RecordingLogger<TopologyKeeper>(), () => clientsClosed = true, TimeSpan.FromMilliseconds(5), TimeSpan.FromMilliseconds(1));

        using var cts = new CancellationTokenSource();
        var run = Task.Run(() => worker.RunAsync(cts.Token));
        await MessagingTests.Eventually(() => worker.Processed == 2, "both messages processed");
        await cts.CancelAsync();
        await run;

        await MessagingTests.Eventually(() => Volatile.Read(ref declarations) == 2, "declared again after the unknown topic");
        Assert.Equal(["Subscribe", "Consume", "Commit 1", "Consume", "Close", "Dispose"], first.Calls);
        Assert.Equal(["Subscribe", "Consume", "Consume", "Commit 2", "Consume", "Commit", "Close", "Dispose"], second.Calls);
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
        Assert.Contains(logger.Entries, e => e.Message == "kafka topic unknown, consumer built again");
        Assert.Contains(logger.Entries, e => e.Message == "kafka consume failed");
        // Nothing to commit at stop is not a failure.
        Assert.DoesNotContain(logger.Entries, e => e.Message == "shutdown step failed");
    }

    [Fact]
    public async Task Kafka_ACommitFailureIsAWarnAndTheLoopGoesOn()
    {
        var logger = new RecordingLogger<KafkaOrderConsumer>();
        var worker = new KafkaOrderConsumer(() => throw new NotSupportedException(), _ => Task.CompletedTask, logger,
            new RecordingLogger<TopologyKeeper>());
        var consumer = Fake<Confluent.Kafka.IConsumer<Ignore, string>>.Create((m, _) =>
            m.Name == nameof(Confluent.Kafka.IConsumer<Ignore, string>.Commit) ? throw new KafkaException(new Error(ErrorCode.Local_Transport)) : Loose.Default(m));

        await worker.HandleAsync(consumer, Consumed(3));

        Assert.Equal(0, worker.Processed);
        Assert.Contains(logger.Entries, e => e.Message == "kafka commit failed" && e.Level == LogLevel.Warning);
    }
}
