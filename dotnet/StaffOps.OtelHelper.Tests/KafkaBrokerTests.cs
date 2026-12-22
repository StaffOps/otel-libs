using System.Diagnostics;
using System.Text;
using Confluent.Kafka;
using Confluent.Kafka.Admin;
using OpenTelemetry;
using StaffOps.OtelHelper.Kafka;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Skipped unless <c>PARITY_KAFKA_BOOTSTRAP</c> is set (the CI kafka service, KRaft, auto-create off); with
/// <c>PARITY_REQUIRE_KAFKA</c> set a missing address fails the test instead (parity/README.md "Messaging cases").
/// </summary>
public sealed class KafkaFactAttribute : FactAttribute
{
    public const string Variable = "PARITY_KAFKA_BOOTSTRAP";

    public KafkaFactAttribute()
    {
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable(Variable)) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PARITY_REQUIRE_KAFKA")))
        {
            Skip = $"{Variable} is not set (the CI kafka service sets it)";
        }
    }
}

/// <summary>
/// Task MX11 (specs/messaging-instrumentation; MQ2, MQ4, MQ6, MQ7, MQ11; design MQ-D24) against a real broker: a
/// send and its process span through Confluent.Kafka, the broker's <c>MESSAGE_TOO_LARGE</c>, and the
/// <c>Activity.Current</c> rule on the client's real delivery thread (a producer built inside an activity that then
/// stops), plus the background-poll-off and delivery-reports-off modes. Each test uses topics of its own.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class KafkaBrokerTests : IAsyncLifetime
{
    private readonly string _topic = "mx11-" + Guid.NewGuid().ToString("N");
    private readonly string _small = "mx11-small-" + Guid.NewGuid().ToString("N");

    public Task InitializeAsync()
    {
        KafkaOutboxDiagnostics.ResetForTests();
        return Task.CompletedTask;
    }

    public async Task DisposeAsync()
    {
        KafkaOutboxDiagnostics.ResetForTests();
        if (Environment.GetEnvironmentVariable(KafkaFactAttribute.Variable) is not { Length: > 0 } bootstrap)
        {
            return;
        }

        try
        {
            using var admin = new AdminClientBuilder(new Dictionary<string, string> { ["bootstrap.servers"] = bootstrap }).Build();
            await admin.DeleteTopicsAsync(new[] { _topic, _small });
        }
        catch (KafkaException)
        {
            // A test that never created them (DeleteTopicsException is a KafkaException).
        }
    }

    private static string Bootstrap()
    {
        var bootstrap = Environment.GetEnvironmentVariable(KafkaFactAttribute.Variable);
        Assert.False(string.IsNullOrEmpty(bootstrap), $"{KafkaFactAttribute.Variable} is required (PARITY_REQUIRE_KAFKA is set)");
        return bootstrap!;
    }

    private async Task CreateTopicsAsync(string bootstrap)
    {
        using var admin = new AdminClientBuilder(new Dictionary<string, string> { ["bootstrap.servers"] = bootstrap }).Build();
        await admin.CreateTopicsAsync(new[]
        {
            new TopicSpecification { Name = _topic, NumPartitions = 1, ReplicationFactor = 1 },
            new TopicSpecification
            {
                Name = _small, NumPartitions = 1, ReplicationFactor = 1,
                Configs = new Dictionary<string, string> { ["max.message.bytes"] = "1024" },
            },
        });
    }

    private static Dictionary<string, string> ProducerConfig(string bootstrap, params (string Key, string Value)[] extra)
    {
        var config = new Dictionary<string, string>
        {
            ["bootstrap.servers"] = bootstrap,
            ["client.id"] = "mx11-producer",
            ["acks"] = "all",
            ["compression.type"] = "none",
        };
        foreach (var (key, value) in extra)
        {
            config[key] = value;
        }

        return config;
    }

    private static Message<string?, byte[]> Message(byte[]? value = null)
        => new() { Key = "k", Value = value ?? Encoding.UTF8.GetBytes("v"), Headers = new Headers { { "x-app", Encoding.UTF8.GetBytes("1") } } };

    [KafkaFact]
    public async Task Send_And_Process_Against_The_Broker()
    {
        var bootstrap = Bootstrap();
        await CreateTopicsAsync(bootstrap);
        using var p = KafkaPackageTests.Build();
        using var producer = new OtelHelperProducerBuilder<string?, byte[]>(ProducerConfig(bootstrap)).Build();
        DeliveryResult<string?, byte[]> sent;
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["tenant"] = "a" });
        using (p.App.StartActivity("api"))
        {
            sent = await producer.ProduceAsync(_topic, Message());
        }

        Baggage.Current = default;
        var consumerConfig = new Dictionary<string, string>
        {
            ["bootstrap.servers"] = bootstrap,
            ["group.id"] = "mx11-group",
            ["enable.auto.commit"] = "false",
        };
        using var consumer = new OtelHelperConsumerBuilder<string?, byte[]>(consumerConfig).Build();
        consumer.Assign(new TopicPartitionOffset(sent.TopicPartition, sent.Offset));
        ConsumeResult<string?, byte[]>? got = null;
        for (var i = 0; i < 60 && got is null; i++)
        {
            got = consumer.Consume(TimeSpan.FromMilliseconds(500));
        }

        Assert.NotNull(got);
        Assert.Equal(new[] { "baggage", "traceparent", "x-app" }, got!.Message.Headers.Select(h => h.Key).Order(StringComparer.Ordinal));
        string? baggage = null;
        await consumer.ProcessAsync(got, (_, _) =>
        {
            baggage = Baggage.GetBaggage("tenant");
            return Task.CompletedTask;
        });
        consumer.Close();

        var spans = p.Spans.Ended();
        Assert.Equal(2, spans.Count);
        var send = spans[0];
        var process = spans[1];
        Assert.Equal($"send {_topic}", send.DisplayName);
        Assert.Equal("0", send.GetTagItem("messaging.destination.partition.id"));
        Assert.Equal(sent.Offset.Value, send.GetTagItem("kafka.offset"));
        Assert.Equal($"process {_topic}", process.DisplayName);
        Assert.Equal(send.SpanId, process.ParentSpanId);
        Assert.Equal(send.SpanId, Assert.Single(process.Links).Context.SpanId);
        Assert.Equal("mx11-group", process.GetTagItem("messaging.consumer.group.name"));
        Assert.Equal("a", baggage);
    }

    [KafkaFact]
    public async Task The_Broker_Rejects_A_Large_Record_With_Message_Too_Large()
    {
        var bootstrap = Bootstrap();
        await CreateTopicsAsync(bootstrap);
        using var p = KafkaPackageTests.Build();
        using var producer = new OtelHelperProducerBuilder<string?, byte[]>(ProducerConfig(bootstrap)).Build();
        var oversize = new byte[2048];
        Random.Shared.NextBytes(oversize);
        var error = await Assert.ThrowsAsync<ProduceException<string?, byte[]>>(() => producer.ProduceAsync(_small, Message(oversize)));
        Assert.Equal(ErrorCode.MsgSizeTooLarge, error.Error.Code);

        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Equal("MESSAGE_TOO_LARGE", span.GetTagItem("error.type"));
        Assert.Empty(p.Logs.Records());
    }

    [KafkaFact]
    public async Task Fire_And_Forget_On_The_Clients_Delivery_Thread()
    {
        var bootstrap = Bootstrap();
        await CreateTopicsAsync(bootstrap);
        using var p = KafkaPackageTests.Build();

        // Confluent.Kafka starts its poll loop in the producer's constructor: the loop keeps this activity,
        // which stops before any report arrives (design MQ-D24 restore rule).
        IProducer<string?, byte[]> producer;
        using (p.App.StartActivity("startup"))
        {
            producer = new OtelHelperProducerBuilder<string?, byte[]>(ProducerConfig(bootstrap)).Build();
        }

        using (producer)
        {
            var reported = new TaskCompletionSource<Activity?>(TaskCreationOptions.RunContinuationsAsynchronously);
            Activity? caller;
            using (caller = p.App.StartActivity("caller"))
            {
                producer.Produce(_topic, Message(), _ => reported.TrySetResult(Activity.Current));
                Assert.Same(caller, Activity.Current);
            }

            var inApplication = await reported.Task.WaitAsync(TimeSpan.FromSeconds(30));
            Assert.Null(inApplication);
            var span = Assert.Single(p.Spans.Ended());
            Assert.Equal(caller!.SpanId, span.ParentSpanId);
            Assert.Equal(ActivityStatusCode.Unset, span.Status);
            Assert.Equal("0", span.GetTagItem("messaging.destination.partition.id"));

            var failed = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            var oversize = new byte[2048];
            Random.Shared.NextBytes(oversize);
            producer.Produce(_small, Message(oversize));
            producer.Produce(_small, Message(oversize), _ => failed.TrySetResult());
            await failed.Task.WaitAsync(TimeSpan.FromSeconds(30));
            producer.Flush(TimeSpan.FromSeconds(10));
            var errors = p.Spans.Ended().Where(s => s.Status == ActivityStatusCode.Error).ToList();
            Assert.Equal(2, errors.Count);
            Assert.All(errors, s => Assert.Equal("MESSAGE_TOO_LARGE", s.GetTagItem("error.type")));
        }
    }

    [KafkaFact]
    public async Task Background_Poll_Off_Ends_The_Span_In_Poll()
    {
        var bootstrap = Bootstrap();
        await CreateTopicsAsync(bootstrap);
        using var p = KafkaPackageTests.Build();
        using var producer = new OtelHelperProducerBuilder<string?, byte[]>(
            ProducerConfig(bootstrap, ("dotnet.producer.enable.background.poll", "false"))).Build();
        producer.Produce(_topic, Message());
        await Task.Delay(TimeSpan.FromSeconds(2));
        Assert.Empty(p.Spans.Ended());
        for (var i = 0; i < 60 && p.Spans.Ended().Count == 0; i++)
        {
            producer.Poll(TimeSpan.FromMilliseconds(500));
        }

        Assert.Equal(ActivityStatusCode.Unset, Assert.Single(p.Spans.Ended()).Status);
    }

    [KafkaFact]
    public async Task Delivery_Reports_Off_End_The_Span_At_Enqueue()
    {
        var bootstrap = Bootstrap();
        await CreateTopicsAsync(bootstrap);
        using var p = KafkaPackageTests.Build();
        using var producer = new OtelHelperProducerBuilder<string?, byte[]>(
            ProducerConfig(bootstrap, ("dotnet.producer.enable.delivery.reports", "false"))).Build();
        var result = await producer.ProduceAsync(_topic, Message());
        Assert.Equal(Offset.Unset, result.Offset);
        producer.Produce(_topic, Message());
        Assert.Throws<InvalidOperationException>(() => producer.Produce(_topic, Message(), _ => { }));
        producer.Flush(TimeSpan.FromSeconds(10));

        var spans = p.Spans.Ended();
        Assert.Equal(3, spans.Count);
        Assert.All(spans.Take(2), s =>
        {
            Assert.Equal(ActivityStatusCode.Unset, s.Status);
            Assert.Null(s.GetTagItem("kafka.offset"));
        });
        Assert.Equal(ActivityStatusCode.Error, spans[2].Status);
    }
}
