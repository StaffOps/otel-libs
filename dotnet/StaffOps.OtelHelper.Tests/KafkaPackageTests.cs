using System.Diagnostics;
using System.Diagnostics.Metrics;
using System.Text;
using Confluent.Kafka;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using Moq;
using OpenTelemetry;
using OpenTelemetry.Context.Propagation;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Kafka;
using StaffOps.OtelHelper.Logging;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Task MX11 (specs/messaging-instrumentation; MQ1–MQ12, MQ15–MQ18; design MQ-D2–MQ-D24) without a broker: the
/// producer decorator over a fake client (send span, headers on a copy, partition and offset, failure names,
/// cancellation, delivery-report modes, the <c>Activity.Current</c> rule on the caller and the delivery thread),
/// the process span (parent, links, baggage, failure record, cancellation, nested call), the outbox and
/// send-links scopes and their diagnostics line, the four metrics with the span current, the key option, the
/// configured address, the contrib guard and the builders. In the <c>EnvVarTests</c> collection: the
/// propagator, the failure channel and the outbox counters are process-wide.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class KafkaPackageTests : IDisposable
{
    private const string Topic = "orders";
    private const string Bootstrap = "PLAINTEXT://app:secret-pw@broker.example.com:9093,second.example.com:9094";
    private const string StoredTraceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01";

    public KafkaPackageTests() => KafkaOutboxDiagnostics.ResetForTests();

    public void Dispose() => KafkaOutboxDiagnostics.ResetForTests();

    // ── harness ─────────────────────────────────────────────────────────

    internal sealed class Spans : BaseProcessor<Activity>
    {
        private readonly List<Activity> _ended = new();

        public override void OnEnd(Activity data)
        {
            if (data.Source.Name == OtelKafkaExtensions.ScopeName)
            {
                lock (_ended)
                {
                    _ended.Add(data);
                }
            }
        }

        public List<Activity> Ended()
        {
            lock (_ended)
            {
                return _ended.ToList();
            }
        }
    }

    internal sealed record Measurement(string Instrument, double Value, Dictionary<string, object?> Tags, ActivitySpanId? Current);

    /// <summary>The package's measurements, each with the span id current when it was recorded (the exemplar's span).</summary>
    internal sealed class Measurements : IDisposable
    {
        private readonly MeterListener _listener = new();
        private readonly List<Measurement> _all = new();

        public Measurements()
        {
            _listener.InstrumentPublished = (instrument, listener) =>
            {
                if (instrument.Meter.Name == OtelKafkaExtensions.ScopeName)
                {
                    listener.EnableMeasurementEvents(instrument);
                }
            };
            _listener.SetMeasurementEventCallback<double>((i, v, tags, _) => Add(i.Name, v, tags));
            _listener.SetMeasurementEventCallback<long>((i, v, tags, _) => Add(i.Name, v, tags));
            _listener.Start();
        }

        public List<Measurement> Of(string instrument)
        {
            lock (_all)
            {
                return _all.Where(m => m.Instrument == instrument).ToList();
            }
        }

        public void Dispose() => _listener.Dispose();

        private void Add(string name, double value, ReadOnlySpan<KeyValuePair<string, object?>> tags)
        {
            var map = new Dictionary<string, object?>();
            foreach (var tag in tags)
            {
                map[tag.Key] = tag.Value;
            }

            lock (_all)
            {
                _all.Add(new Measurement(name, value, map, Activity.Current?.SpanId));
            }
        }
    }

    internal sealed class Pipeline : IDisposable
    {
        public required ServiceProvider Provider { get; init; }

        public required FailureHelperTests.RecordProvider Logs { get; init; }

        public required Spans Spans { get; init; }

        public required TestDiagnostics Diagnostics { get; init; }

        public required Measurements Metrics { get; init; }

        public ActivitySource App { get; } = new("kafka-test-app");

        public void Dispose()
        {
            App.Dispose();
            Metrics.Dispose();
            Provider.Dispose();
        }
    }

    internal static Pipeline Build(string? sampler = null)
    {
        var logs = new FailureHelperTests.RecordProvider();
        var spans = new Spans();
        var diagnostics = new TestDiagnostics();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        services.AddLogging(b => b.AddProvider(logs));
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "kafka-test-app";
            o.OtelCollectorEndpoint = "http://127.0.0.1:4317";
            o.PrometheusMetricsPort = 0;
            if (sampler is not null)
            {
                o.Sampler = new AlwaysOffSampler();
            }
        });
        services.AddOtelHelperKafka();
        services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(spans));
        var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();
        return new Pipeline { Provider = provider, Logs = logs, Spans = spans, Diagnostics = diagnostics, Metrics = new Measurements() };
    }

    /// <summary>A Confluent.Kafka producer stand-in: records each call, answers as configured.</summary>
    internal sealed class FakeProducer : IProducer<string?, byte[]>
    {
        public List<(TopicPartition Target, Message<string?, byte[]> Message, Action<DeliveryReport<string?, byte[]>>? Handler)> Calls { get; } = new();

        public Func<Message<string?, byte[]>, CancellationToken, Task<DeliveryResult<string?, byte[]>>>? Answer { get; set; }

        public Exception? Throw { get; set; }

        public bool ReportsOff { get; set; }

        public Handle Handle => throw new NotSupportedException();

        public string Name => "fake";

        public Task<DeliveryResult<string?, byte[]>> ProduceAsync(string topic, Message<string?, byte[]> message, CancellationToken cancellationToken = default)
            => ProduceAsync(new TopicPartition(topic, Partition.Any), message, cancellationToken);

        public Task<DeliveryResult<string?, byte[]>> ProduceAsync(TopicPartition topicPartition, Message<string?, byte[]> message, CancellationToken cancellationToken = default)
        {
            Calls.Add((topicPartition, message, null));
            if (Throw is not null)
            {
                return Task.FromException<DeliveryResult<string?, byte[]>>(Throw);
            }

            if (Answer is not null)
            {
                return Answer(message, cancellationToken);
            }

            return Task.FromResult(ReportsOff
                ? new DeliveryResult<string?, byte[]> { Topic = topicPartition.Topic, Partition = Partition.Any, Offset = Offset.Unset, Message = message }
                : new DeliveryResult<string?, byte[]> { Topic = topicPartition.Topic, Partition = new Partition(3), Offset = new Offset(42), Message = message });
        }

        public void Produce(string topic, Message<string?, byte[]> message, Action<DeliveryReport<string?, byte[]>>? deliveryHandler = null)
            => Produce(new TopicPartition(topic, Partition.Any), message, deliveryHandler);

        public void Produce(TopicPartition topicPartition, Message<string?, byte[]> message, Action<DeliveryReport<string?, byte[]>>? deliveryHandler = null)
        {
            if (ReportsOff && deliveryHandler is not null)
            {
                throw new InvalidOperationException("A delivery handler was specified, but delivery reports are disabled.");
            }

            if (Throw is not null)
            {
                throw Throw;
            }

            Calls.Add((topicPartition, message, deliveryHandler));
        }

        public int Poll(TimeSpan timeout) => 0;

        public int Flush(TimeSpan timeout) => 0;

        public void Flush(CancellationToken cancellationToken = default)
        {
        }

        public void InitTransactions(TimeSpan timeout)
        {
        }

        public void BeginTransaction()
        {
        }

        public void CommitTransaction(TimeSpan timeout)
        {
        }

        public void CommitTransaction()
        {
        }

        public void AbortTransaction(TimeSpan timeout)
        {
        }

        public void AbortTransaction()
        {
        }

        public void SendOffsetsToTransaction(IEnumerable<TopicPartitionOffset> offsets, IConsumerGroupMetadata groupMetadata, TimeSpan timeout)
        {
        }

        public int AddBrokers(string brokers) => 0;

        public void SetSaslCredentials(string username, string password)
        {
        }

        public void Dispose()
        {
        }
    }

    private static Dictionary<string, string> ProducerConfig(bool reports = true) => new()
    {
        ["bootstrap.servers"] = Bootstrap,
        ["client.id"] = "orders-api",
        ["sasl.password"] = "secret-sasl",
        ["dotnet.producer.enable.delivery.reports"] = reports ? "true" : "false",
    };

    private static OtelHelperProducer<string?, byte[]> Producer(FakeProducer fake, KafkaOptions? options = null, bool reports = true)
        => new(fake, KafkaClientInfo.From(ProducerConfig(reports)), options ?? new KafkaOptions());

    private static Message<string?, byte[]> Message(string? key = "order-7", byte[]? value = null, Headers? headers = null)
        => new() { Key = key, Value = value ?? Encoding.UTF8.GetBytes("payload-secret"), Headers = headers };

    private static string Header(Headers headers, string key) => Encoding.UTF8.GetString(headers.GetLastBytes(key));

    private static ConsumeResult<string?, byte[]> Consumed(Headers? headers, string? key = "order-7", byte[]? value = null)
        => new()
        {
            Topic = Topic,
            Partition = new Partition(2),
            Offset = new Offset(17),
            Message = new Message<string?, byte[]> { Key = key, Value = value ?? Encoding.UTF8.GetBytes("x"), Headers = headers ?? new Headers() },
        };

    private static Headers WithTraceparent(ActivityContext context, string? baggage = null)
    {
        var headers = new Headers { { "traceparent", Encoding.UTF8.GetBytes($"00-{context.TraceId.ToHexString()}-{context.SpanId.ToHexString()}-01") } };
        if (baggage is not null)
        {
            headers.Add("baggage", Encoding.UTF8.GetBytes(baggage));
        }

        return headers;
    }

    private static ActivityContext Remote(string traceId, string spanId)
        => new(ActivityTraceId.CreateFromString(traceId), ActivitySpanId.CreateFromString(spanId), ActivityTraceFlags.Recorded, isRemote: true);

    private static IConsumer<string?, byte[]> HelperConsumer(KafkaOptions? options = null)
        => new OtelHelperConsumer<string?, byte[]>(new Mock<IConsumer<string?, byte[]>>().Object,
            KafkaClientInfo.From(new Dictionary<string, string>
            {
                ["bootstrap.servers"] = "kafka-0.example.com",
                ["group.id"] = "billing",
                ["client.id"] = "billing-worker",
            }),
            options ?? new KafkaOptions());

    // ── send ────────────────────────────────────────────────────────────

    /// <summary>MQ1, MQ2, MQ3, MQ4, MQ10, MQ16, MQ18: the send span, its attributes, scope and schema, and the two send points with the span current.</summary>
    [Fact]
    public async Task ProduceAsync_Gives_One_Send_Span_With_The_Ack_And_The_Configured_Address()
    {
        using var p = Build();
        var fake = new FakeProducer();
        var producer = Producer(fake);
        Activity? app;
        using (app = p.App.StartActivity("relay"))
        {
            var result = await producer.ProduceAsync(Topic, Message());
            Assert.Equal(42, result.Offset.Value);
            Assert.Same(app, Activity.Current);
        }

        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal("send orders", span.DisplayName);
        Assert.Equal(ActivityKind.Producer, span.Kind);
        Assert.Equal(app!.SpanId, span.ParentSpanId);
        Assert.Equal(ActivityStatusCode.Unset, span.Status);
        Assert.Empty(span.Events);
        Assert.Empty(span.Links);
        Assert.Equal("StaffOps.OtelHelper.Kafka", span.Source.Name);
        Assert.Equal("https://opentelemetry.io/schemas/1.45.0", span.Source.TelemetrySchemaUrl);
        Assert.False(string.IsNullOrEmpty(span.Source.Version));
        Assert.DoesNotContain("+", span.Source.Version, StringComparison.Ordinal);
        Assert.Equal("kafka", span.GetTagItem("messaging.system.name"));
        Assert.Equal("send", span.GetTagItem("messaging.operation.name"));
        Assert.Equal("send", span.GetTagItem("messaging.operation.type"));
        Assert.Equal(Topic, span.GetTagItem("messaging.destination.name"));
        Assert.Equal("3", span.GetTagItem("messaging.destination.partition.id"));
        Assert.Equal(42L, span.GetTagItem("kafka.offset"));
        Assert.Equal("orders-api", span.GetTagItem("messaging.client.id"));
        Assert.Equal("broker.example.com", span.GetTagItem("server.address"));
        Assert.Equal(9093, span.GetTagItem("server.port"));
        Assert.Null(span.GetTagItem("kafka.message.key"));
        Assert.Null(span.GetTagItem("kafka.message.tombstone"));
        Assert.Null(span.GetTagItem("messaging.destination.template"));
        Assert.Null(span.GetTagItem("error.type"));
        foreach (var tag in span.TagObjects)
        {
            Assert.DoesNotContain("secret", tag.Value?.ToString() ?? "", StringComparison.Ordinal);
        }

        var duration = Assert.Single(p.Metrics.Of("messaging.client.operation.duration"));
        Assert.Equal((ActivitySpanId?)span.SpanId, duration.Current);
        Assert.Equal("send", duration.Tags["messaging.operation.type"]);
        Assert.Equal(Topic, duration.Tags["messaging.destination.name"]);
        Assert.Equal("broker.example.com", duration.Tags["server.address"]);
        Assert.DoesNotContain("messaging.destination.partition.id", duration.Tags.Keys);
        Assert.DoesNotContain("messaging.client.id", duration.Tags.Keys);
        var sent = Assert.Single(p.Metrics.Of("messaging.client.sent.messages"));
        Assert.Equal(1, sent.Value);
        Assert.Equal((ActivitySpanId?)span.SpanId, sent.Current);
        Assert.DoesNotContain("messaging.operation.type", sent.Tags.Keys);
        Assert.DoesNotContain("error.type", sent.Tags.Keys);
    }

    /// <summary>MX14 review M1: an acknowledgement without a known offset (acks=0) keeps the partition, no offset.</summary>
    [Fact]
    public async Task An_Unknown_Offset_Keeps_The_Partition()
    {
        using var p = Build();
        var fake = new FakeProducer
        {
            Answer = (message, _) => Task.FromResult(new DeliveryResult<string?, byte[]>
            {
                Topic = Topic, Partition = new Partition(3), Offset = Offset.Unset, Message = message,
            }),
        };
        await Producer(fake).ProduceAsync(Topic, Message());
        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal("3", span.GetTagItem("messaging.destination.partition.id"));
        Assert.Null(span.GetTagItem("kafka.offset"));
        Assert.Equal(ActivityStatusCode.Unset, span.Status);
    }

    /// <summary>
    /// MX14 review L7: with <c>always_off</c> and no parent the send still injects a valid, unsampled root context,
    /// as Go, Python and Node.js do: OpenTelemetry .NET 1.21 answers a dropped root with <c>PropagationData</c>
    /// (<c>TracerProviderSdk.PropagateOrIgnoreData</c>), so an activity exists and its context is injected.
    /// </summary>
    [Fact]
    public async Task Always_Off_Without_A_Parent_Injects_An_Unsampled_Root_Context()
    {
        using var p = Build(sampler: "always_off");
        Activity.Current = null;
        var fake = new FakeProducer();
        await Producer(fake).ProduceAsync(Topic, Message());
        var parts = Header(Assert.Single(fake.Calls).Message.Headers, "traceparent").Split('-');
        Assert.Equal(4, parts.Length);
        Assert.Equal("00", parts[0]);
        Assert.Matches("^[0-9a-f]{32}$", parts[1]);
        Assert.NotEqual(new string('0', 32), parts[1]);
        Assert.Matches("^[0-9a-f]{16}$", parts[2]);
        Assert.NotEqual(new string('0', 16), parts[2]);
        Assert.Equal(0, Convert.ToByte(parts[3], 16) & 0x01); // not sampled
        Assert.DoesNotContain(p.Spans.Ended(), s => s.Recorded);
    }

    /// <summary>MQ6: propagation keys replaced on a copy of the headers, other headers kept.</summary>
    [Fact]
    public async Task Headers_Are_Injected_Into_A_Copy_Replacing_The_Propagator_Keys()
    {
        using var p = Build();
        var fake = new FakeProducer();
        var producer = Producer(fake);
        var headers = new Headers
        {
            { "x-app", Encoding.UTF8.GetBytes("1") },
            { "traceparent", Encoding.UTF8.GetBytes("00-11111111111111111111111111111111-2222222222222222-01") },
            { "tracestate", Encoding.UTF8.GetBytes("stale=1") },
            { "x-other", Encoding.UTF8.GetBytes("2") },
        };
        var message = Message(headers: headers);
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["tenant"] = "a" });
        using (p.App.StartActivity("relay"))
        {
            await producer.ProduceAsync(Topic, message);
        }

        var span = Assert.Single(p.Spans.Ended());
        var sent = Assert.Single(fake.Calls).Message;
        Assert.NotSame(message, sent);
        Assert.Equal(4, headers.Count);
        Assert.Equal("stale=1", Header(headers, "tracestate"));
        Assert.Equal(new[] { "x-app", "x-other", "baggage", "traceparent" }, sent.Headers.Select(h => h.Key));
        Assert.Equal($"00-{span.TraceId.ToHexString()}-{span.SpanId.ToHexString()}-{(byte)span.ActivityTraceFlags:x2}", Header(sent.Headers, "traceparent"));
        Assert.Equal("tenant=a", Header(sent.Headers, "baggage"));
        Assert.Equal(message.Key, sent.Key);
        Assert.Same(message.Value, sent.Value);
    }

    [Fact]
    public async Task No_Propagator_Field_Leaves_The_Message_As_Given()
    {
        using var p = Build();
        Sdk.SetDefaultTextMapPropagator(new CompositeTextMapPropagator(Array.Empty<TextMapPropagator>()));
        var fake = new FakeProducer();
        var message = Message();
        await Producer(fake).ProduceAsync(Topic, message);
        Assert.Same(message, Assert.Single(fake.Calls).Message);
        Assert.Null(message.Headers);
    }

    /// <summary>MQ15, MQ3: the key option, the tombstone flag and the destination template.</summary>
    [Fact]
    public async Task Key_Option_Tombstone_And_Template()
    {
        using var p = Build();
        var fake = new FakeProducer();
        var options = new KafkaOptions { RecordMessageKey = true, DestinationTemplate = topic => topic == Topic ? "orders.{tenant}" : null };
        var producer = Producer(fake, options);
        await producer.ProduceAsync(Topic, new Message<string?, byte[]> { Key = new string('é', 300), Value = null! });
        await producer.ProduceAsync("other", Message());

        var spans = p.Spans.Ended();
        Assert.Equal("send orders.{tenant}", spans[0].DisplayName);
        Assert.Equal("orders.{tenant}", spans[0].GetTagItem("messaging.destination.template"));
        Assert.Equal(Topic, spans[0].GetTagItem("messaging.destination.name"));
        Assert.Equal(new string('é', 256), spans[0].GetTagItem("kafka.message.key"));
        Assert.True(spans[0].GetTagItem("kafka.message.tombstone") is true);
        Assert.Equal("send other", spans[1].DisplayName);
        Assert.Null(spans[1].GetTagItem("messaging.destination.template"));
        var points = p.Metrics.Of("messaging.client.sent.messages");
        Assert.Equal("orders.{tenant}", points[0].Tags["messaging.destination.template"]);
        Assert.DoesNotContain("messaging.destination.name", points[0].Tags.Keys);
        Assert.All(points, m => Assert.DoesNotContain("kafka.message.key", m.Tags.Keys));
    }

    [Fact]
    public async Task A_Template_That_Throws_Keeps_The_Topic_And_Is_Reported_Once()
    {
        using var p = Build();
        var producer = Producer(new FakeProducer(), new KafkaOptions { DestinationTemplate = _ => throw new FormatException("bad") });
        await producer.ProduceAsync(Topic, Message());
        await producer.ProduceAsync(Topic, Message());
        Assert.All(p.Spans.Ended(), s => Assert.Equal("send orders", s.DisplayName));
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("site=destination-template", StringComparison.Ordinal));
    }

    /// <summary>MQ11, MQ12: a failed send is ERROR with the Kafka name and writes no record.</summary>
    [Fact]
    public async Task A_Broker_Error_Marks_The_Span_With_The_Protocol_Name_And_Writes_No_Record()
    {
        using var p = Build();
        var fake = new FakeProducer
        {
            Throw = new ProduceException<string?, byte[]>(new Error(ErrorCode.MsgSizeTooLarge, "secret broker text"), new DeliveryResult<string?, byte[]>()),
        };
        await Assert.ThrowsAsync<ProduceException<string?, byte[]>>(() => Producer(fake).ProduceAsync(Topic, Message()));

        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Null(span.StatusDescription);
        Assert.Equal("MESSAGE_TOO_LARGE", span.GetTagItem("error.type"));
        Assert.Null(span.GetTagItem("kafka.offset"));
        Assert.Empty(span.Events);
        Assert.Empty(p.Logs.Records());
        Assert.Equal("MESSAGE_TOO_LARGE", Assert.Single(p.Metrics.Of("messaging.client.sent.messages")).Tags["error.type"]);
        Assert.Equal("MESSAGE_TOO_LARGE", Assert.Single(p.Metrics.Of("messaging.client.operation.duration")).Tags["error.type"]);
    }

    [Fact]
    public async Task The_Callers_Cancellation_Leaves_The_Send_Unset_And_A_Timeout_Is_A_Failure()
    {
        using var p = Build();
        using var cancelled = new CancellationTokenSource();
        cancelled.Cancel();
        var fake = new FakeProducer { Answer = (_, token) => Task.FromCanceled<DeliveryResult<string?, byte[]>>(token) };
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => Producer(fake).ProduceAsync(Topic, Message(), cancelled.Token));

        var timedOut = new FakeProducer { Answer = (_, _) => Task.FromException<DeliveryResult<string?, byte[]>>(new OperationCanceledException("client timeout")) };
        using var live = new CancellationTokenSource();
        await Assert.ThrowsAsync<OperationCanceledException>(() => Producer(timedOut).ProduceAsync(Topic, Message(), live.Token));

        var spans = p.Spans.Ended();
        Assert.Equal(ActivityStatusCode.Unset, spans[0].Status);
        Assert.Null(spans[0].GetTagItem("error.type"));
        Assert.Equal(ActivityStatusCode.Error, spans[1].Status);
        Assert.Equal("System.OperationCanceledException", spans[1].GetTagItem("error.type"));
    }

    [Theory]
    [InlineData(10, "MESSAGE_TOO_LARGE")]
    [InlineData(3, "UNKNOWN_TOPIC_OR_PARTITION")]
    [InlineData(6, "NOT_LEADER_FOR_PARTITION")]
    [InlineData(136, "CONTROLLER_ID_NOT_REGISTERED")]
    [InlineData(137, "_OTHER")]
    [InlineData(0, "_OTHER")]
    [InlineData(-1, "UNKNOWN_SERVER_ERROR")]
    [InlineData(-192, "_MSG_TIMED_OUT")]
    [InlineData(-184, "_QUEUE_FULL")]
    [InlineData(-156, "_NOENT")]
    [InlineData(-137, "_DESTROY_BROKER")]
    [InlineData(-200, "_OTHER")]
    [InlineData(-100, "_OTHER")]
    public void Kafka_Error_Names_By_Code(int code, string name)
    {
        Assert.Equal(name, KafkaErrorNames.Of(code));
        Assert.Equal(name, KafkaErrorNames.Of(new KafkaException(new Error((ErrorCode)code))));
    }

    [Fact]
    public void Other_Exceptions_Take_Their_D15_Type()
    {
        Assert.Equal("_OTHER", KafkaErrorNames.Of((Error?)null));
        Assert.Equal("System.ArgumentException", KafkaErrorNames.Of(new ArgumentException("x")));
        var overridden = new InvalidOperationException("x");
        overridden.Data[Failures.ErrorTypeKey] = "app.rejected";
        Assert.Equal("app.rejected", KafkaErrorNames.Of(overridden));
    }

    [Fact]
    public async Task Delivery_Reports_Off_End_The_Span_At_Return_Without_Partition()
    {
        using var p = Build();
        var fake = new FakeProducer { ReportsOff = true };
        var producer = Producer(fake, reports: false);
        await producer.ProduceAsync(Topic, Message());
        producer.Produce(Topic, Message());
        Assert.Throws<InvalidOperationException>(() => producer.Produce(Topic, Message(), _ => { }));

        var spans = p.Spans.Ended();
        Assert.Equal(3, spans.Count);
        Assert.All(spans.Take(2), s =>
        {
            Assert.Equal(ActivityStatusCode.Unset, s.Status);
            Assert.Null(s.GetTagItem("messaging.destination.partition.id"));
            Assert.Null(s.GetTagItem("kafka.offset"));
        });
        Assert.Null(fake.Calls[1].Handler);
        Assert.Equal("System.InvalidOperationException", spans[2].GetTagItem("error.type"));
        Assert.Null(Activity.Current);
    }

    [Fact]
    public async Task Produce_Restores_The_Callers_Activity_And_Ends_The_Span_On_The_Delivery_Thread()
    {
        using var p = Build();
        var fake = new FakeProducer();
        var producer = Producer(fake);
        Activity? seenByApplication = null;
        var applicationCalls = 0;
        using var app = p.App.StartActivity("caller");
        producer.Produce(Topic, Message(), _ =>
        {
            seenByApplication = Activity.Current;
            applicationCalls++;
        });
        producer.Produce(Topic, Message());
        Assert.Same(app, Activity.Current);
        Assert.Empty(p.Spans.Ended());
        Assert.All(fake.Calls, c => Assert.NotNull(c.Handler));

        // The delivery thread, as Confluent.Kafka's poll loop: its own (empty) activity.
        Activity? afterReport = null;
        await Task.Run(() =>
        {
            Activity.Current = null;
            fake.Calls[0].Handler!(new DeliveryReport<string?, byte[]>
            {
                Error = new Error(ErrorCode.NoError), Topic = Topic, Partition = new Partition(1), Offset = new Offset(9), Message = fake.Calls[0].Message,
            });
            fake.Calls[1].Handler!(new DeliveryReport<string?, byte[]>
            {
                Error = new Error(ErrorCode.Local_MsgTimedOut), Topic = Topic, Partition = Partition.Any, Offset = Offset.Unset, Message = fake.Calls[1].Message,
            });
            afterReport = Activity.Current;
        });

        Assert.Null(seenByApplication);
        Assert.Equal(1, applicationCalls);
        Assert.Null(afterReport);
        var spans = p.Spans.Ended();
        Assert.Equal(2, spans.Count);
        Assert.All(spans, s => Assert.Equal(app!.SpanId, s.ParentSpanId));
        var ok = Assert.Single(spans, s => s.Status == ActivityStatusCode.Unset);
        Assert.Equal("1", ok.GetTagItem("messaging.destination.partition.id"));
        Assert.Equal(9L, ok.GetTagItem("kafka.offset"));
        var failed = Assert.Single(spans, s => s.Status == ActivityStatusCode.Error);
        Assert.Equal("_MSG_TIMED_OUT", failed.GetTagItem("error.type"));
        var current = p.Metrics.Of("messaging.client.sent.messages").Select(m => m.Current).ToList();
        Assert.Contains((ActivitySpanId?)ok.SpanId, current);
        Assert.Contains((ActivitySpanId?)failed.SpanId, current);
    }

    [Fact]
    public async Task A_Delivery_Thread_Holding_A_Stopped_Activity_Is_Left_With_None()
    {
        using var p = Build();
        var fake = new FakeProducer();
        var producer = Producer(fake);

        // The producer's poll loop keeps the activity current when the producer was built; it stops later.
        ExecutionContext pollContext;
        using (var builder = p.App.StartActivity("startup"))
        {
            pollContext = ExecutionContext.Capture()!;
        }

        Activity? running;
        Activity? inApplication = null;
        using (running = p.App.StartActivity("caller"))
        {
            producer.Produce(Topic, Message(), _ => inApplication = Activity.Current);
            Assert.Same(running, Activity.Current);

            Activity? beforeReport = null;
            Activity? afterReport = null;
            var handler = fake.Calls[0].Handler!;
            await Task.Run(() => ExecutionContext.Run(pollContext, _ =>
            {
                beforeReport = Activity.Current;
                handler(new DeliveryReport<string?, byte[]> { Error = new Error(ErrorCode.NoError), Partition = new Partition(0), Offset = new Offset(1) });
                afterReport = Activity.Current;
            }, null));

            Assert.NotNull(beforeReport);
            Assert.True(beforeReport!.IsStopped);
            Assert.Null(afterReport);
            Assert.Null(inApplication);
        }

        Assert.Equal(ActivityStatusCode.Unset, Assert.Single(p.Spans.Ended()).Status);
    }

    [Fact]
    public async Task The_Applications_Handler_Runs_After_The_Span_Ended_With_The_Threads_Running_Activity()
    {
        using var p = Build();
        var fake = new FakeProducer();
        var producer = Producer(fake);
        Activity? inApplication = null;
        var endedBeforeApplication = false;
        producer.Produce(Topic, Message(), _ =>
        {
            inApplication = Activity.Current;
            endedBeforeApplication = p.Spans.Ended().Count == 1;
        });
        var handler = fake.Calls[0].Handler!;
        Activity? threadActivity = null;
        await Task.Run(() =>
        {
            using (threadActivity = p.App.StartActivity("poll-loop"))
            {
                handler(new DeliveryReport<string?, byte[]> { Error = new Error(ErrorCode.NoError), Partition = new Partition(0), Offset = new Offset(1) });
            }
        });

        Assert.True(endedBeforeApplication);
        Assert.Same(threadActivity, inApplication);
    }

    [Fact]
    public void A_Synchronous_Throw_Ends_The_Span_As_A_Failure_And_Restores_The_Caller()
    {
        using var p = Build();
        var fake = new FakeProducer { Throw = new ProduceException<string?, byte[]>(new Error(ErrorCode.Local_QueueFull), new DeliveryResult<string?, byte[]>()) };
        using var app = p.App.StartActivity("caller");
        Assert.Throws<ProduceException<string?, byte[]>>(() => Producer(fake).Produce(Topic, Message(), _ => { }));
        Assert.Same(app, Activity.Current);
        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal("_QUEUE_FULL", span.GetTagItem("error.type"));
    }

    [Fact]
    public async Task Null_Arguments_Go_To_The_Client_Unchanged()
    {
        using var p = Build();
        var inner = new Mock<IProducer<string?, byte[]>>();
        var producer = new OtelHelperProducer<string?, byte[]>(inner.Object, KafkaClientInfo.None, new KafkaOptions());
        await producer.ProduceAsync((TopicPartition)null!, Message());
        producer.Produce((TopicPartition)null!, Message());
        inner.Verify(i => i.ProduceAsync((TopicPartition)null!, It.IsAny<Message<string?, byte[]>>(), default), Times.Once);
        inner.Verify(i => i.Produce((TopicPartition)null!, It.IsAny<Message<string?, byte[]>>(), null), Times.Once);
        Assert.Empty(p.Spans.Ended());
    }

    [Fact]
    public void The_Producer_Decorator_Delegates_Every_Other_Call()
    {
        var inner = new Mock<IProducer<string?, byte[]>>();
        inner.SetupGet(i => i.Name).Returns("inner#producer-1");
        var producer = new OtelHelperProducer<string?, byte[]>(inner.Object, KafkaClientInfo.None, new KafkaOptions());
        Assert.Equal("inner#producer-1", producer.Name);
        Assert.Same(inner.Object, producer.Inner);
        _ = producer.Handle;
        producer.Poll(TimeSpan.Zero);
        producer.Flush(TimeSpan.Zero);
        producer.Flush(CancellationToken.None);
        producer.InitTransactions(TimeSpan.Zero);
        producer.BeginTransaction();
        producer.CommitTransaction(TimeSpan.Zero);
        producer.CommitTransaction();
        producer.AbortTransaction(TimeSpan.Zero);
        producer.AbortTransaction();
        producer.SendOffsetsToTransaction(Array.Empty<TopicPartitionOffset>(), null!, TimeSpan.Zero);
        producer.AddBrokers("b:1");
        producer.SetSaslCredentials("u", "p");
        producer.Dispose();
        inner.Verify(i => i.Poll(TimeSpan.Zero), Times.Once);
        inner.Verify(i => i.Flush(TimeSpan.Zero), Times.Once);
        inner.Verify(i => i.Flush(CancellationToken.None), Times.Once);
        inner.Verify(i => i.InitTransactions(TimeSpan.Zero), Times.Once);
        inner.Verify(i => i.BeginTransaction(), Times.Once);
        inner.Verify(i => i.CommitTransaction(TimeSpan.Zero), Times.Once);
        inner.Verify(i => i.CommitTransaction(), Times.Once);
        inner.Verify(i => i.AbortTransaction(TimeSpan.Zero), Times.Once);
        inner.Verify(i => i.AbortTransaction(), Times.Once);
        inner.Verify(i => i.AddBrokers("b:1"), Times.Once);
        inner.Verify(i => i.SetSaslCredentials("u", "p"), Times.Once);
        inner.Verify(i => i.Dispose(), Times.Once);
    }

    // ── outbox and send links ───────────────────────────────────────────

    /// <summary>MQ8: the outbox send span under the stored context, with the relay link and the stored baggage.</summary>
    [Fact]
    public async Task Outbox_Send_Is_A_Child_Of_The_Stored_Context_Links_The_Relay_And_Carries_The_Stored_Baggage()
    {
        using var p = Build();
        var fake = new FakeProducer();
        var stored = new Dictionary<string, string> { ["traceparent"] = StoredTraceparent, ["baggage"] = "tenant=stored" };
        Activity? relay;
        using (relay = p.App.StartActivity("relay"))
        using (KafkaMessaging.BeginOutbox(stored))
        {
            Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["tenant"] = "relay" });
            await Producer(fake).ProduceAsync(Topic, Message());
        }

        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal("0af7651916cd43dd8448eb211c80319c", span.TraceId.ToHexString());
        Assert.Equal("b7ad6b7169203331", span.ParentSpanId.ToHexString());
        Assert.Equal(relay!.SpanId, Assert.Single(span.Links).Context.SpanId);
        var headers = Assert.Single(fake.Calls).Message.Headers;
        Assert.Equal($"00-0af7651916cd43dd8448eb211c80319c-{span.SpanId.ToHexString()}-01", Header(headers, "traceparent"));
        Assert.Equal("tenant=stored", Header(headers, "baggage"));
        Assert.DoesNotContain(p.Diagnostics.Lines, l => l.Contains("Kafka:", StringComparison.Ordinal));
        Assert.Null(KafkaMessaging.Outbox);
    }

    [Fact]
    public async Task An_Invalid_Stored_Map_Keeps_The_Current_Parent_And_Writes_One_Line_Per_Reason_Per_Interval()
    {
        using var p = Build();
        var clock = new ManualClock();
        KafkaOutboxDiagnostics.Clock = clock;
        var fake = new FakeProducer();
        var malformed = new Dictionary<string, string> { ["traceparent"] = "00-not-a-traceparent-secret-01" };
        Activity? relay;
        using (relay = p.App.StartActivity("relay"))
        {
            using (KafkaMessaging.BeginOutbox(malformed))
            {
                await Producer(fake).ProduceAsync(Topic, Message());
            }

            using (KafkaMessaging.BeginOutbox(malformed))
            {
            }

            using (KafkaMessaging.BeginOutbox(new Dictionary<string, string> { ["baggage"] = "a=1" }))
            {
            }

            using (KafkaMessaging.BeginOutbox(null))
            {
            }
        }

        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal(relay!.SpanId, span.ParentSpanId);
        Assert.Equal(relay.SpanId, Assert.Single(span.Links).Context.SpanId);
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("malformed traceparent", StringComparison.Ordinal) && l.Contains("count=1", StringComparison.Ordinal));
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("missing traceparent", StringComparison.Ordinal));
        Assert.DoesNotContain("secret", p.Diagnostics.Text, StringComparison.Ordinal);

        clock.Advance(TimeSpan.FromMinutes(5));
        using (KafkaMessaging.BeginOutbox(malformed))
        {
        }

        Assert.Single(p.Diagnostics.Lines, l => l.Contains("malformed traceparent", StringComparison.Ordinal) && l.Contains("count=2", StringComparison.Ordinal));
    }

    [Fact]
    public void No_Outbox_Line_When_The_Propagator_Reads_No_Traceparent()
    {
        using var p = Build();
        Sdk.SetDefaultTextMapPropagator(new BaggagePropagator());
        using (KafkaMessaging.BeginOutbox(new Dictionary<string, string>()))
        {
        }

        Assert.DoesNotContain(p.Diagnostics.Lines, l => l.Contains("Kafka:", StringComparison.Ordinal));
    }

    /// <summary>MQ9: send links at span start, invalid ones dropped.</summary>
    [Fact]
    public async Task Send_Links_Are_Added_At_Start_Invalid_Ones_Dropped_And_Nested_Scopes_Add_Up()
    {
        using var p = Build();
        var fake = new FakeProducer();
        var a = Remote("0af7651916cd43dd8448eb211c8031a0", "e000000000000001");
        var b = Remote("0af7651916cd43dd8448eb211c8031a0", "e000000000000002");
        using (KafkaMessaging.BeginSendLinks(new[] { new ActivityLink(a), new ActivityLink(default) }))
        {
            using (KafkaMessaging.BeginSendLinks(new[] { new ActivityLink(b) }))
            {
                await Producer(fake).ProduceAsync(Topic, Message());
            }

            await Producer(fake).ProduceAsync(Topic, Message());
        }

        await Producer(fake).ProduceAsync(Topic, Message());
        var spans = p.Spans.Ended();
        Assert.Equal(new[] { a.SpanId, b.SpanId }, spans[0].Links.Select(l => l.Context.SpanId));
        Assert.Equal(new[] { a.SpanId }, spans[1].Links.Select(l => l.Context.SpanId));
        Assert.Empty(spans[2].Links);
        using (KafkaMessaging.BeginSendLinks(null))
        using (KafkaMessaging.BeginSendLinks((IEnumerable<ActivityLink>?)null))
        {
            Assert.Empty(KafkaMessaging.SendLinks);
        }

        using (KafkaMessaging.BeginSendLinks(new ActivityLink(a), new ActivityLink(b)))
        {
            Assert.Equal(2, KafkaMessaging.SendLinks.Length);
        }
    }

    [Fact]
    public void StoreContext_Writes_The_Current_Context_And_Baggage()
    {
        using var p = Build();
        Assert.Empty(KafkaMessaging.StoreContext());
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["tenant"] = "a" });
        using var app = p.App.StartActivity("business");
        var stored = KafkaMessaging.StoreContext();
        Assert.Equal($"00-{app!.TraceId.ToHexString()}-{app.SpanId.ToHexString()}-{(byte)app.ActivityTraceFlags:x2}", stored["traceparent"]);
        Assert.Equal("tenant=a", stored["baggage"]);
    }

    // ── process ─────────────────────────────────────────────────────────

    /// <summary>MQ2, MQ7, MQ10: the process span, its parent and links, and the two process points with the span current.</summary>
    [Fact]
    public async Task Process_Span_Is_A_Child_Of_The_Creation_Context_And_Links_It_Then_The_Ambient_Span()
    {
        using var p = Build();
        var creation = Remote("0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331");
        var consumer = HelperConsumer();
        string? baggage = null;
        Activity? inHandler = null;
        Activity? ambient;
        using (ambient = p.App.StartActivity("poll-loop"))
        {
            await consumer.ProcessAsync(Consumed(WithTraceparent(creation, "parity=1")), (_, _) =>
            {
                baggage = Baggage.GetBaggage("parity");
                inHandler = Activity.Current;
                return Task.CompletedTask;
            });
            Assert.Same(ambient, Activity.Current);
        }

        Assert.Null(Baggage.GetBaggage("parity"));
        var span = Assert.Single(p.Spans.Ended());
        Assert.Same(span, inHandler);
        Assert.Equal("1", baggage);
        Assert.Equal("process orders", span.DisplayName);
        Assert.Equal(ActivityKind.Consumer, span.Kind);
        Assert.Equal(creation.SpanId, span.ParentSpanId);
        Assert.Equal(new[] { creation.SpanId, ambient!.SpanId }, span.Links.Select(l => l.Context.SpanId));
        Assert.Equal("process", span.GetTagItem("messaging.operation.name"));
        Assert.Equal("process", span.GetTagItem("messaging.operation.type"));
        Assert.Equal("billing", span.GetTagItem("messaging.consumer.group.name"));
        Assert.Equal("billing-worker", span.GetTagItem("messaging.client.id"));
        Assert.Equal("kafka-0.example.com", span.GetTagItem("server.address"));
        Assert.Equal(9092, span.GetTagItem("server.port"));
        Assert.Equal("2", span.GetTagItem("messaging.destination.partition.id"));
        Assert.Equal(17L, span.GetTagItem("kafka.offset"));
        Assert.Null(span.GetTagItem("kafka.message.key"));
        var consumed = Assert.Single(p.Metrics.Of("messaging.client.consumed.messages"));
        Assert.Equal((ActivitySpanId?)span.SpanId, consumed.Current);
        Assert.Equal("billing", consumed.Tags["messaging.consumer.group.name"]);
        Assert.DoesNotContain("messaging.destination.partition.id", consumed.Tags.Keys);
        var duration = Assert.Single(p.Metrics.Of("messaging.process.duration"));
        Assert.Equal((ActivitySpanId?)span.SpanId, duration.Current);
        Assert.DoesNotContain("error.type", duration.Tags.Keys);
    }

    [Fact]
    public async Task Link_Only_Keeps_The_Ambient_Parent_And_No_Creation_Context_Gives_No_Link()
    {
        using var p = Build();
        var creation = Remote("0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331");
        var extra = Remote("0af7651916cd43dd8448eb211c8031a0", "e000000000000001");
        var linkOnly = HelperConsumer(new KafkaOptions { LinkOnly = true });
        await linkOnly.ProcessAsync(Consumed(WithTraceparent(creation)), (_, _) => Task.CompletedTask);
        await HelperConsumer().ProcessAsync(Consumed(WithTraceparent(creation)), (_, _) => Task.CompletedTask,
            new KafkaProcessOptions { LinkOnly = true, Links = new[] { new ActivityLink(extra), new ActivityLink(default) } });
        Activity? ambient;
        using (ambient = p.App.StartActivity("poll-loop"))
        {
            await linkOnly.ProcessAsync(Consumed(WithTraceparent(creation)), (_, _) => Task.CompletedTask);
            await HelperConsumer().ProcessAsync(Consumed(null), (_, _) => Task.CompletedTask);
            await linkOnly.ProcessAsync(Consumed(WithTraceparent(creation)), (_, _) => Task.CompletedTask, new KafkaProcessOptions { LinkOnly = false });
        }

        var spans = p.Spans.Ended();
        Assert.Equal(default(ActivitySpanId), spans[0].ParentSpanId);
        Assert.Equal(creation.SpanId, Assert.Single(spans[0].Links).Context.SpanId);
        Assert.Equal(new[] { creation.SpanId, extra.SpanId }, spans[1].Links.Select(l => l.Context.SpanId));
        Assert.Equal(ambient!.SpanId, spans[2].ParentSpanId);
        Assert.Equal(creation.SpanId, Assert.Single(spans[2].Links).Context.SpanId);
        Assert.Equal(ambient.SpanId, spans[3].ParentSpanId);
        Assert.Empty(spans[3].Links);
        Assert.Equal(creation.SpanId, spans[4].ParentSpanId);
    }

    [Fact]
    public async Task A_Repeated_Traceparent_Takes_The_Last_Value()
    {
        using var p = Build();
        var last = Remote("0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331");
        var headers = new Headers
        {
            { "traceparent", Encoding.UTF8.GetBytes("00-11111111111111111111111111111111-2222222222222222-01") },
            { "traceparent", Encoding.UTF8.GetBytes($"00-{last.TraceId.ToHexString()}-{last.SpanId.ToHexString()}-01") },
            { "x-null", null! },
        };
        Assert.Null(KafkaHeaders.Get(headers, "x-null"));
        Assert.Null(KafkaHeaders.Get(null, "traceparent"));
        await KafkaMessaging.ProcessAsync(Consumed(headers), (_, _) => Task.CompletedTask);
        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal(last.SpanId, span.ParentSpanId);
        Assert.Null(span.GetTagItem("messaging.consumer.group.name"));
        Assert.Null(span.GetTagItem("server.address"));
    }

    /// <summary>MQ11, MQ12: a failed handler is ERROR with its D15 type and writes one correlated record.</summary>
    [Fact]
    public async Task A_Handler_Failure_Marks_The_Span_And_Writes_One_Correlated_Record()
    {
        using var p = Build();
        var failure = new InvalidOperationException("order 42 secret failure");
        failure.Data[Failures.ErrorTypeKey] = "app.handler_error";
        var thrown = await Assert.ThrowsAsync<InvalidOperationException>(() =>
            HelperConsumer().ProcessAsync(Consumed(null, value: null), (_, _) => throw failure));
        Assert.Same(failure, thrown);

        var span = Assert.Single(p.Spans.Ended());
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Null(span.StatusDescription);
        Assert.Equal("app.handler_error", span.GetTagItem("error.type"));
        Assert.Empty(span.Events);
        var record = Assert.Single(p.Logs.Records());
        Assert.Equal("order 42 secret failure", record.Message);
        Assert.Equal("app.handler_error", record.Attr("exception.type"));
        Assert.Equal("app.handler_error", record.Attr("error.type"));
        Assert.Equal("kafka", record.Attr("messaging.system.name"));
        Assert.Equal(Topic, record.Attr("messaging.destination.name"));
        Assert.Equal("process", record.Attr("messaging.operation.name"));
        Assert.Equal(span.SpanId.ToHexString(), record.Attr("span_id"));
        Assert.Null(record.Attr("kafka.message.key"));
        var duration = Assert.Single(p.Metrics.Of("messaging.process.duration"));
        Assert.Equal("app.handler_error", duration.Tags["error.type"]);
        Assert.Equal((ActivitySpanId?)span.SpanId, duration.Current);
    }

    [Fact]
    public async Task The_Callers_Cancellation_Leaves_The_Process_Span_Unset_Without_A_Record()
    {
        using var p = Build();
        using var cancel = new CancellationTokenSource();
        await Assert.ThrowsAsync<OperationCanceledException>(() => HelperConsumer().ProcessAsync(Consumed(null), (_, token) =>
        {
            cancel.Cancel();
            throw new OperationCanceledException(token);
        }, cancellationToken: cancel.Token));

        // Not the caller's token: a failure (a timeout of the handler's own).
        using var live = new CancellationTokenSource();
        await Assert.ThrowsAsync<OperationCanceledException>(() => HelperConsumer().ProcessAsync(Consumed(null),
            (_, _) => throw new OperationCanceledException("own timeout"), cancellationToken: live.Token));

        // Synchronous form, no token: the D15 rule alone.
        Assert.Throws<OperationCanceledException>(() => HelperConsumer().Process(Consumed(null), _ => throw new OperationCanceledException()));

        var spans = p.Spans.Ended();
        Assert.Equal(ActivityStatusCode.Unset, spans[0].Status);
        Assert.Null(spans[0].GetTagItem("error.type"));
        Assert.Equal(ActivityStatusCode.Error, spans[1].Status);
        Assert.Equal(ActivityStatusCode.Unset, spans[2].Status);
        Assert.Single(p.Logs.Records());
    }

    /// <summary>
    /// MQ6, MQ12, MQ10 (review M4): a synchronous handler leaves an activity of its own current and throws; the
    /// record and the duration exemplar still name the process span, and the handler's activity is put back (none
    /// when it has stopped).
    /// </summary>
    [Fact]
    public void A_Handler_That_Leaves_Its_Activity_Current_Does_Not_Move_The_Record_Or_The_Exemplar()
    {
        using var p = Build();
        var consumer = HelperConsumer();
        Activity? leaked = null;
        Assert.Throws<InvalidOperationException>(() => consumer.Process(Consumed(null), _ =>
        {
            leaked = p.App.StartActivity("handler-work"); // never disposed
            throw new InvalidOperationException("handler failure");
        }));
        Assert.Same(leaked, Activity.Current);
        Activity.Current = null;

        Activity? stopped = null;
        Assert.Throws<InvalidOperationException>(() => consumer.Process(Consumed(null), _ =>
        {
            stopped = p.App.StartActivity("handler-work-stopped");
            var other = new Thread(() => stopped!.Stop()); // stopped elsewhere: this flow keeps it current
            other.Start();
            other.Join();
            throw new InvalidOperationException("handler failure");
        }));
        Assert.True(stopped!.IsStopped);
        Assert.Null(Activity.Current);

        var spans = p.Spans.Ended();
        Assert.Equal(2, spans.Count);
        var records = p.Logs.Records();
        Assert.Equal(2, records.Count);
        var durations = p.Metrics.Of("messaging.process.duration");
        for (var i = 0; i < 2; i++)
        {
            Assert.Equal("process orders", spans[i].DisplayName);
            Assert.Equal(spans[i].SpanId.ToHexString(), records[i].Attr("span_id"));
            Assert.Equal((ActivitySpanId?)spans[i].SpanId, durations[i].Current);
        }
    }

    /// <summary>
    /// MQ6 (design MQ-D7, MX11 review): the message's baggage is the handler's own; a sibling flow started before the
    /// handler (sharing the caller's baggage holder) never sees it, and no diagnostics line is written.
    /// </summary>
    [Fact]
    public async Task The_Message_Baggage_Never_Reaches_A_Sibling_Flow()
    {
        using var p = Build();
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["caller"] = "1" });
        var inHandler = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var release = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var sibling = Task.Run(async () =>
        {
            await inHandler.Task;
            return (Baggage.GetBaggage("parity"), Baggage.GetBaggage("caller"));
        });
        string? seen = null;
        var processing = HelperConsumer().ProcessAsync(Consumed(WithTraceparent(Remote("0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331"), "parity=1")),
            async (_, _) =>
            {
                seen = Baggage.GetBaggage("parity");
                inHandler.TrySetResult();
                await release.Task;
            });
        var (siblingParity, siblingCaller) = await sibling;
        release.TrySetResult();
        await processing;

        Assert.Equal("1", seen);
        Assert.Null(siblingParity);
        Assert.Equal("1", siblingCaller);
        Assert.Null(Baggage.GetBaggage("parity"));
        Assert.Equal("1", Baggage.GetBaggage("caller"));
        Assert.DoesNotContain(p.Diagnostics.Lines, l => l.Contains("Kafka:", StringComparison.Ordinal));
    }

    /// <summary>MQ6 (design MQ-D7): without the baggage slot the handler runs without the message's baggage, and one line says so.</summary>
    [Fact]
    public async Task Without_The_Baggage_Slot_The_Handler_Runs_Without_The_Message_Baggage()
    {
        using var p = Build();
        Assert.True(Tracing.BaggageIsolation.ProbeSlot()); // the slot exists at this OpenTelemetry version
        Tracing.BaggageIsolation.AvailableOverride = false;
        try
        {
            Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["caller"] = "1" });
            string? parity = "unset";
            for (var i = 0; i < 2; i++)
            {
                await HelperConsumer().ProcessAsync(Consumed(WithTraceparent(Remote("0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331"), "parity=1")),
                    (_, _) =>
                    {
                        parity = Baggage.GetBaggage("parity");
                        return Task.CompletedTask;
                    });
            }

            Assert.Null(parity);
            Assert.Null(Baggage.GetBaggage("parity"));
            Assert.Equal("1", Baggage.GetBaggage("caller"));
            Assert.Single(p.Diagnostics.Lines, l => l.Contains("runs without the message's baggage", StringComparison.Ordinal));
            Assert.Equal(2, p.Spans.Ended().Count);
        }
        finally
        {
            Tracing.BaggageIsolation.AvailableOverride = null;
        }
    }

    /// <summary>MQ17 (review L9): a nested call whose handler throws synchronously returns a faulted task.</summary>
    [Fact]
    public async Task A_Nested_Synchronous_Throw_Becomes_A_Faulted_Task()
    {
        using var p = Build();
        var consumer = HelperConsumer();
        var result = Consumed(null);
        Task? nested = null;
        await consumer.ProcessAsync(result, (r, ct) =>
        {
            nested = consumer.ProcessAsync(r, (_, _) => throw new FormatException("sync"), cancellationToken: ct);
            return Task.CompletedTask;
        });
        Assert.NotNull(nested);
        Assert.True(nested!.IsFaulted);
        await Assert.ThrowsAsync<FormatException>(() => nested!);
        Assert.Single(p.Spans.Ended());
    }

    [Fact]
    public async Task A_Nested_Call_For_The_Same_Message_Reuses_The_Running_Span()
    {
        using var p = Build();
        var consumer = HelperConsumer();
        var result = Consumed(null);
        Activity? outer = null;
        Activity? inner = null;
        await consumer.ProcessAsync(result, async (r, ct) =>
        {
            outer = Activity.Current;
            await consumer.ProcessAsync(r, (_, _) =>
            {
                inner = Activity.Current;
                return Task.CompletedTask;
            }, cancellationToken: ct);
            consumer.Process(r, _ => Assert.Same(outer, Activity.Current));
        });

        Assert.Same(outer, inner);
        Assert.Single(p.Spans.Ended());
    }

    [Fact]
    public async Task Synchronous_Process_With_Key_Option_And_Restored_Baggage()
    {
        using var p = Build();
        var consumer = HelperConsumer(new KafkaOptions { RecordMessageKey = true, DestinationTemplate = _ => "orders.*" });
        var creation = Remote("0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331");
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["parity"] = "ambient" });
        string? seen = null;
        consumer.Process(Consumed(WithTraceparent(creation, "parity=1"), key: "k-1"), _ => seen = Baggage.GetBaggage("parity"));
        KafkaMessaging.Process(Consumed(null, key: null), _ => { });
        Assert.Equal("1", seen);
        Assert.Equal("ambient", Baggage.GetBaggage("parity"));
        var spans = p.Spans.Ended();
        Assert.Equal("process orders.*", spans[0].DisplayName);
        Assert.Equal("k-1", spans[0].GetTagItem("kafka.message.key"));
        Assert.Equal("orders.*", Assert.Single(p.Metrics.Of("messaging.process.duration"), m => m.Current == spans[0].SpanId).Tags["messaging.destination.template"]);
        Assert.Null(spans[1].GetTagItem("kafka.message.key"));
        Assert.Throws<ArgumentNullException>(() => consumer.Process(null!, _ => { }));
        Assert.Throws<ArgumentNullException>(() => consumer.Process(Consumed(null), null!));
        Assert.Throws<ArgumentNullException>(() => ((IConsumer<string?, byte[]>)null!).Process(Consumed(null), _ => { }));
        await Assert.ThrowsAsync<ArgumentNullException>(() => ((IConsumer<string?, byte[]>)null!).ProcessAsync(Consumed(null), (_, _) => Task.CompletedTask));
        await Assert.ThrowsAsync<ArgumentNullException>(() => consumer.ProcessAsync(null!, (_, _) => Task.CompletedTask));
        await Assert.ThrowsAsync<ArgumentNullException>(() => KafkaMessaging.ProcessAsync<string?, byte[]>(Consumed(null), null!));
    }

    [Fact]
    public async Task Unsampled_Spans_Still_Record_The_Metrics()
    {
        using var p = Build(sampler: "always_off");
        await Producer(new FakeProducer()).ProduceAsync(Topic, Message());
        await HelperConsumer().ProcessAsync(Consumed(null), (_, _) => Task.CompletedTask);
        Assert.DoesNotContain(p.Spans.Ended(), s => s.Recorded);
        Assert.Single(p.Metrics.Of("messaging.client.operation.duration"));
        Assert.Single(p.Metrics.Of("messaging.client.sent.messages"));
        Assert.Single(p.Metrics.Of("messaging.client.consumed.messages"));
        Assert.Single(p.Metrics.Of("messaging.process.duration"));
    }

    [Fact]
    public void The_Consumer_Decorator_Delegates_Every_Call()
    {
        var inner = new Mock<IConsumer<string?, byte[]>>();
        inner.SetupGet(i => i.MemberId).Returns("member-1");
        var consumer = (OtelHelperConsumer<string?, byte[]>)HelperConsumerOver(inner.Object);
        Assert.Equal("member-1", consumer.MemberId);
        _ = consumer.Handle;
        _ = consumer.Name;
        _ = consumer.Assignment;
        _ = consumer.Subscription;
        _ = consumer.ConsumerGroupMetadata;
        var tp = new TopicPartition(Topic, new Partition(0));
        var tpo = new TopicPartitionOffset(tp, new Offset(1));
        consumer.Consume(1);
        consumer.Consume(CancellationToken.None);
        consumer.Consume(TimeSpan.Zero);
        consumer.Subscribe(new[] { Topic });
        consumer.Subscribe(Topic);
        consumer.Unsubscribe();
        consumer.Assign(tp);
        consumer.Assign(tpo);
        consumer.Assign(new[] { tpo });
        consumer.Assign(new[] { tp });
        consumer.IncrementalAssign(new[] { tpo });
        consumer.IncrementalAssign(new[] { tp });
        consumer.IncrementalUnassign(new[] { tp });
        consumer.Unassign();
        consumer.StoreOffset(Consumed(null));
        consumer.StoreOffset(tpo);
        consumer.Commit();
        consumer.Commit(new[] { tpo });
        consumer.Commit(Consumed(null));
        consumer.Seek(tpo);
        consumer.Pause(new[] { tp });
        consumer.Resume(new[] { tp });
        consumer.Committed(TimeSpan.Zero);
        consumer.Committed(new[] { tp }, TimeSpan.Zero);
        consumer.Position(tp);
        consumer.OffsetsForTimes(Array.Empty<TopicPartitionTimestamp>(), TimeSpan.Zero);
        consumer.GetWatermarkOffsets(tp);
        consumer.QueryWatermarkOffsets(tp, TimeSpan.Zero);
        consumer.AddBrokers("b:1");
        consumer.SetSaslCredentials("u", "p");
        consumer.Close();
        consumer.Dispose();
        inner.Verify(i => i.Consume(1), Times.Once);
        inner.Verify(i => i.Subscribe(Topic), Times.Once);
        inner.Verify(i => i.Unassign(), Times.Once);
        inner.Verify(i => i.Seek(tpo), Times.Once);
        inner.Verify(i => i.QueryWatermarkOffsets(tp, TimeSpan.Zero), Times.Once);
        inner.Verify(i => i.Close(), Times.Once);
        inner.Verify(i => i.Dispose(), Times.Once);
    }

    private static IConsumer<string?, byte[]> HelperConsumerOver(IConsumer<string?, byte[]> inner)
        => new OtelHelperConsumer<string?, byte[]>(inner, KafkaClientInfo.None, new KafkaOptions());

    // ── configuration, key, guard, builders ────────────────────────────

    [Theory]
    [InlineData("broker.example.com", "broker.example.com", 9092)]
    [InlineData("broker.example.com:9093,b2:9094", "broker.example.com", 9093)]
    [InlineData(" SASL_SSL://user:secret@broker.example.com:9094/ ", "broker.example.com", 9094)]
    [InlineData("[::1]:9093", "::1", 9093)]
    [InlineData("[::1]", "::1", 9092)]
    [InlineData("::1", "::1", 9092)]
    [InlineData("[]:1", null, 0)]
    [InlineData("[::1]x", null, 0)]
    [InlineData("[::1]:0", null, 0)]
    [InlineData("host:abc", null, 0)]
    [InlineData("host:65536", null, 0)]
    [InlineData(":9092", null, 0)]
    [InlineData("user@", null, 0)]
    [InlineData("", null, 0)]
    [InlineData(null, null, 0)]
    public void Bootstrap_Address_Is_The_First_Entry_Without_Userinfo(string? servers, string? host, int port)
    {
        var (h, p) = KafkaClientInfo.ParseBootstrap(servers);
        Assert.Equal(host, h);
        Assert.Equal(port, p);
    }

    [Fact]
    public void Client_Settings_Come_From_The_Configuration()
    {
        var info = KafkaClientInfo.From(new[]
        {
            new KeyValuePair<string, string>("metadata.broker.list", "meta.example.com:9095"),
            new KeyValuePair<string, string>("client.id", "a"),
            new KeyValuePair<string, string>("client.id", "b"),
            new KeyValuePair<string, string>("group.id", "g"),
            new KeyValuePair<string, string>("dotnet.producer.enable.delivery.reports", " False "),
        });
        Assert.Equal("meta.example.com", info.Host);
        Assert.Equal(9095, info.Port);
        Assert.Equal("b", info.ClientId);
        Assert.Equal("g", info.Group);
        Assert.False(info.DeliveryReports);
        var empty = KafkaClientInfo.From(null);
        Assert.Null(empty.Host);
        Assert.Null(empty.ClientId);
        Assert.True(empty.DeliveryReports);
        Assert.True(KafkaClientInfo.From(new Dictionary<string, string> { ["dotnet.producer.enable.delivery.reports"] = "maybe" }).DeliveryReports);
    }

    [Fact]
    public void Message_Key_Is_Utf8_Cut_At_256_Code_Points()
    {
        Assert.Equal("k", KafkaTelemetry.MessageKey("k"));
        Assert.Equal("k", KafkaTelemetry.MessageKey(Encoding.UTF8.GetBytes("k")));
        Assert.Equal(new string('é', 256), KafkaTelemetry.MessageKey(new string('é', 300)));
        var emoji = string.Concat(Enumerable.Repeat("😀", 300));
        Assert.Equal(string.Concat(Enumerable.Repeat("😀", 256)), KafkaTelemetry.MessageKey(emoji));
        Assert.Null(KafkaTelemetry.MessageKey(new byte[] { 0xff, 0xfe }));
        Assert.Null(KafkaTelemetry.MessageKey("a\ud800b"));
        Assert.Null(KafkaTelemetry.MessageKey(null));
        Assert.Null(KafkaTelemetry.MessageKey(42));
    }

    [Fact]
    public void AddOtelHelperKafka_Adds_The_Source_And_Meter_Once()
    {
        var services = new ServiceCollection();
        services.AddOtelHelperKafka();
        services.AddOtelHelperKafka();
        services.Configure<TelemetryOptions>(o =>
        {
            o.AdditionalActivitySources = null!;
            o.AdditionalMeters = null!;
        });
        using var provider = services.BuildServiceProvider();
        var options = provider.GetRequiredService<IOptions<TelemetryOptions>>().Value;
        Assert.Single(options.AdditionalActivitySources, OtelKafkaExtensions.ScopeName);
        Assert.Single(options.AdditionalMeters, OtelKafkaExtensions.ScopeName);
        Assert.Throws<ArgumentNullException>(() => OtelKafkaExtensions.AddOtelHelperKafka(null!));
    }

    /// <summary>MQ17: the contrib guard.</summary>
    [Fact]
    public void The_Guard_Reports_Contrib_Spans_And_Creates_None_Itself()
    {
        using var p = Build();
        using var contrib = new ActivitySource(OtelKafkaExtensions.ContribSource);
        Assert.Null(contrib.StartActivity("send orders"));
        Assert.DoesNotContain(p.Diagnostics.Lines, l => l.Contains("Kafka:", StringComparison.Ordinal));

        using var other = new ActivityListener
        {
            ShouldListenTo = s => s.Name == OtelKafkaExtensions.ContribSource,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(other);
        using (contrib.StartActivity("send orders"))
        {
        }

        using (contrib.StartActivity("send orders"))
        {
        }

        Assert.Single(p.Diagnostics.Lines, l => l.Contains("OpenTelemetry.Instrumentation.ConfluentKafka", StringComparison.Ordinal));
    }

    [Fact]
    public async Task A_Contrib_Consumer_Is_Reported_And_Still_Processed()
    {
        using var p = Build();
        KafkaProcess.WarnIfContrib(new OpenTelemetry.Instrumentation.ConfluentKafka.InstrumentedConsumerStandIn());
        KafkaProcess.WarnIfContrib(new object());
        await new Mock<IConsumer<string?, byte[]>>().Object.ProcessAsync(Consumed(null), (_, _) => Task.CompletedTask);
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("contrib was given to the helper", StringComparison.Ordinal));
        Assert.Single(p.Spans.Ended());
    }

    [Fact]
    public void Contained_Failures_Are_Reported_Once_Per_Site()
    {
        using var p = Build();
        KafkaTelemetry.Contained("site-a", new InvalidOperationException("secret"));
        KafkaTelemetry.Contained("site-a", new InvalidOperationException("secret"));
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("site=site-a", StringComparison.Ordinal));
        Assert.DoesNotContain("secret", p.Diagnostics.Text, StringComparison.Ordinal);
    }

    [Fact]
    public void Restore_Never_Makes_A_Stopped_Activity_Current()
    {
        using var source = new ActivitySource("kafka-restore-test");
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s.Name == "kafka-restore-test",
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        var stopped = source.StartActivity("a")!;
        stopped.Stop();
        KafkaTelemetry.RestoreCurrent(stopped);
        Assert.Null(Activity.Current);
        using var running = source.StartActivity("b")!;
        Activity.Current = null;
        KafkaTelemetry.RestoreCurrent(running);
        Assert.Same(running, Activity.Current);
        KafkaTelemetry.RestoreCurrent(null);
        Assert.Null(Activity.Current);
    }

    [Fact]
    public void Builders_Return_The_Decorators_With_The_Client_Settings()
    {
        var producerConfig = new ProducerConfig { BootstrapServers = "127.0.0.1:1", ClientId = "builder-test" };
        using var producer = new OtelHelperProducerBuilder<string, string>(producerConfig).Build();
        var decorated = Assert.IsType<OtelHelperProducer<string, string>>(producer);
        Assert.Contains("builder-test", decorated.Name, StringComparison.Ordinal);

        var consumerConfig = new ConsumerConfig { BootstrapServers = "127.0.0.1:1", GroupId = "builder-group" };
        using var consumer = new OtelHelperConsumerBuilder<string, string>(consumerConfig, new KafkaOptions { LinkOnly = true }).Build();
        var helper = Assert.IsAssignableFrom<IOtelHelperKafkaConsumer>(consumer);
        Assert.Equal("builder-group", helper.Client.Group);
        Assert.Equal("127.0.0.1", helper.Client.Host);
        Assert.Equal(1, helper.Client.Port);
        Assert.True(helper.Options.LinkOnly);
        consumer.Close();
    }

    /// <summary>A <see cref="TimeProvider"/> that moves only when told to.</summary>
    private sealed class ManualClock : TimeProvider
    {
        private long _ticks;

        public override long TimestampFrequency => TimeSpan.TicksPerSecond;

        public override long GetTimestamp() => Interlocked.Read(ref _ticks);

        public void Advance(TimeSpan by) => Interlocked.Add(ref _ticks, by.Ticks);
    }
}
