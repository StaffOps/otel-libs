using System.Diagnostics;
using System.Diagnostics.Metrics;
using System.Text;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using Moq;
using OpenTelemetry;
using OpenTelemetry.Context.Propagation;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using RabbitMQ.Client;
using RabbitMQ.Client.Events;
using RabbitMQ.Client.Exceptions;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;
using StaffOps.OtelHelper.RabbitMQ;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Task MX12 (specs/messaging-instrumentation; MQ1–MQ14, MQ16–MQ18; design MQ-D2, MQ-D6–MQ-D14, MQ-D16, MQ-D17,
/// MQ-D20, MQ-D24): the RabbitMQ package against mocked RabbitMQ.Client channels and connections, with SDK
/// providers on the package's scope. The broker tests are in <see cref="RabbitMQBrokerTests"/>.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class RabbitMQPackageTests : IDisposable
{
    private const string Scope = "StaffOps.OtelHelper.RabbitMQ";
    private const string AppSource = "mx12.test.app";

    private readonly TestDiagnostics _diagnostics = new();
    private readonly RabbitMQSpanSink _spans = new();
    private readonly List<Metric> _metrics = new();
    private readonly TracerProvider? _tracerProvider;
    private readonly MeterProvider? _meterProvider;
    private readonly ActivitySource _app = new(AppSource);
    private readonly FailureHelperTests.RecordProvider _records = new();
    private readonly ServiceProvider _logs;
    private readonly FailureChannel _channel;

    public RabbitMQPackageTests()
    {
        RabbitMQTelemetry.SinkOverride = _diagnostics.Sink;
        RabbitMQTelemetry.LinkOnly = false;
        RabbitMQOutboxDiagnostics.ResetForTests();
        ResetGlobalPropagationAttribute.Reset();
        _tracerProvider = Sdk.CreateTracerProviderBuilder()
            .AddSource(Scope, AppSource)
            .SetSampler(new AlwaysOnSampler())
            .AddProcessor(_spans)
            .Build();
        _meterProvider = Sdk.CreateMeterProviderBuilder()
            .AddMeter(Scope)
            .SetExemplarFilter(ExemplarFilterType.TraceBased)
            .AddInMemoryExporter(_metrics)
            .Build();
        var services = new ServiceCollection();
        services.AddLogging(b => b.AddProvider(_records).SetMinimumLevel(LogLevel.Trace));
        services.AddSingleton<IOtelHelperDiagnostics>(_diagnostics.Sink);
        _logs = services.BuildServiceProvider();
        _channel = new FailureChannel(_logs);
        RabbitMQTelemetry.ChannelOverride = _channel;
    }

    public void Dispose()
    {
        _tracerProvider?.Dispose();
        _meterProvider?.Dispose();
        _app.Dispose();
        _channel.Dispose();
        _logs.Dispose();
        RabbitMQTelemetry.SinkOverride = null;
        RabbitMQTelemetry.ChannelOverride = null;
        RabbitMQTelemetry.LinkOnly = false;
        RabbitMQOutboxDiagnostics.ResetForTests();
        NativeSourceGuard.Stop();
    }

    // ── harness ─────────────────────────────────────────────────────────

    /// <summary>A channel whose BasicPublishAsync keeps the properties it was given and completes (or fails).</summary>
    private sealed class FakeChannel
    {
        public Mock<IChannel> Mock { get; } = new();

        public List<BasicProperties> Published { get; } = new();

        public List<(ulong Tag, bool Multiple, bool Requeue)> Nacks { get; } = new();

        public List<(ulong Tag, bool Requeue)> Rejects { get; } = new();

        public Func<ValueTask> Result { get; set; } = () => ValueTask.CompletedTask;

        public FakeChannel()
        {
            Mock.Setup(c => c.BasicPublishAsync(It.IsAny<string>(), It.IsAny<string>(), It.IsAny<bool>(), It.IsAny<BasicProperties>(),
                    It.IsAny<ReadOnlyMemory<byte>>(), It.IsAny<CancellationToken>()))
                .Returns((string _, string _, bool _, BasicProperties p, ReadOnlyMemory<byte> _, CancellationToken _) =>
                {
                    Published.Add(p);
                    return Result();
                });
            Mock.Setup(c => c.BasicNackAsync(It.IsAny<ulong>(), It.IsAny<bool>(), It.IsAny<bool>(), It.IsAny<CancellationToken>()))
                .Returns((ulong t, bool m, bool r, CancellationToken _) =>
                {
                    Nacks.Add((t, m, r));
                    return ValueTask.CompletedTask;
                });
            Mock.Setup(c => c.BasicRejectAsync(It.IsAny<ulong>(), It.IsAny<bool>(), It.IsAny<CancellationToken>()))
                .Returns((ulong t, bool r, CancellationToken _) =>
                {
                    Rejects.Add((t, r));
                    return ValueTask.CompletedTask;
                });
        }

        public IChannel Object => Mock.Object;
    }

    private static Mock<IConnection> Connection(AmqpTcpEndpoint? endpoint, params IChannel[] channels)
    {
        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.Endpoint).Returns(endpoint!);
        connection.SetupGet(c => c.IsOpen).Returns(true);
        var queue = new Queue<IChannel>(channels);
        connection.Setup(c => c.CreateChannelAsync(It.IsAny<CreateChannelOptions?>(), It.IsAny<CancellationToken>()))
            .Returns(() => Task.FromResult(queue.Count > 1 ? queue.Dequeue() : queue.Peek()));
        return connection;
    }

    private static async Task<IChannel> Addressed(FakeChannel channel, string host = "broker.example.com", int port = 5673)
        => await Connection(new AmqpTcpEndpoint(host, port), channel.Object).Object.CreateOtelHelperChannelAsync();

    private List<Activity> PackageSpans() => _spans.Of(Scope);

    private sealed record Point(string Name, Dictionary<string, object?> Tags, double Count, ActivitySpanId? Exemplar);

    private List<Point> Points()
    {
        _meterProvider!.ForceFlush();
        var points = new List<Point>();
        foreach (var metric in _metrics.Where(m => m.MeterName == Scope))
        {
            foreach (ref readonly var p in metric.GetMetricPoints())
            {
                var tags = new Dictionary<string, object?>();
                foreach (var tag in p.Tags)
                {
                    tags[tag.Key] = tag.Value;
                }

                ActivitySpanId? exemplar = null;
                if (p.TryGetExemplars(out var exemplars))
                {
                    foreach (ref readonly var e in exemplars)
                    {
                        exemplar = e.SpanId;
                        break;
                    }
                }

                var count = metric.MetricType switch
                {
                    MetricType.Histogram => p.GetHistogramCount(),
                    MetricType.LongSum => p.GetSumLong(),
                    MetricType.LongGauge => p.GetGaugeLastValueLong(),
                    _ => 0,
                };
                points.Add(new Point(metric.Name, tags, count, exemplar));
            }
        }

        _metrics.Clear();
        return points;
    }

    private static string? Header(IDictionary<string, object?>? headers, string key)
        => headers is not null && headers.TryGetValue(key, out var value) ? value as string : null;

    private static RabbitMQDelivery Delivery(IDictionary<string, object?>? headers, ulong tag = 7, string exchange = "orders", string routingKey = "billing",
        string? messageId = "m-1", string? correlationId = "c-1")
        => new(tag, exchange, routingKey, new BasicProperties { Headers = headers, MessageId = messageId, CorrelationId = correlationId });

    // .NET 10 sets the W3C level-2 random flag (0x02) on new trace ids, so the flags are the context's own.
    private static string Traceparent(ActivityContext context)
        => $"00-{context.TraceId.ToHexString()}-{context.SpanId.ToHexString()}-{(byte)context.TraceFlags:x2}";

    private sealed class ManualClock : TimeProvider
    {
        public DateTimeOffset Now { get; set; } = new(2026, 12, 12, 0, 0, 0, TimeSpan.Zero);

        public override DateTimeOffset GetUtcNow() => Now;
    }

    private sealed class ParityError : Exception
    {
        public ParityError(string message)
            : base(message)
        {
        }
    }

    // ── publish ─────────────────────────────────────────────────────────

    [Fact]
    public async Task Publish_Is_A_Producer_Span_With_The_V145_Attributes_And_A_Copied_Header_Map()
    {
        var fake = new FakeChannel();
        var channel = await Addressed(fake);
        var callerHeaders = new Dictionary<string, object?> { ["x-app"] = "1", ["traceparent"] = "00-11111111111111111111111111111111-2222222222222222-01" };
        var properties = new BasicProperties { Headers = callerHeaders, MessageId = "m-1", CorrelationId = "c-1" };
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["tenant"] = "a" });
        Activity? parent;
        using (parent = _app.StartActivity("app"))
        {
            await channel.PublishAsync("orders", "billing", false, properties, Encoding.UTF8.GetBytes("payload"));
            Assert.Same(parent, Activity.Current);
        }

        var span = Assert.Single(PackageSpans());
        Assert.Equal("publish orders", span.DisplayName);
        Assert.Equal(ActivityKind.Producer, span.Kind);
        Assert.Equal(parent!.SpanId, span.ParentSpanId);
        Assert.Equal(ActivityStatusCode.Unset, span.Status);
        Assert.Empty(span.Events);
        Assert.Empty(span.Links);
        Assert.Equal("https://opentelemetry.io/schemas/1.45.0", span.Source.TelemetrySchemaUrl);
        Assert.Equal("rabbitmq", span.GetTagItem("messaging.system.name"));
        Assert.Equal("publish", span.GetTagItem("messaging.operation.name"));
        Assert.Equal("send", span.GetTagItem("messaging.operation.type"));
        Assert.Equal("orders:billing", span.GetTagItem("messaging.destination.name"));
        Assert.Equal("orders", span.GetTagItem("messaging.destination.template"));
        Assert.Equal("billing", span.GetTagItem("rabbitmq.destination.routing_key"));
        Assert.Equal("m-1", span.GetTagItem("messaging.message.id"));
        Assert.Equal("c-1", span.GetTagItem("messaging.message.conversation_id"));
        Assert.Equal("broker.example.com", span.GetTagItem("server.address"));
        Assert.Equal(5673, span.GetTagItem("server.port"));
        Assert.Null(span.GetTagItem("error.type"));
        Assert.Null(span.GetTagItem("messaging.system"));
        Assert.Null(span.GetTagItem("messaging.url"));

        // MQ6: the send span's context and the baggage replace the caller's traceparent, in a copy.
        var sent = Assert.Single(fake.Published);
        Assert.Equal(Traceparent(span.Context), Header(sent.Headers, "traceparent"));
        Assert.Equal("tenant=a", Header(sent.Headers, "baggage"));
        Assert.Equal("1", Header(sent.Headers, "x-app"));
        Assert.Equal("m-1", sent.MessageId);
        Assert.NotSame(properties, sent);
        Assert.Equal("00-11111111111111111111111111111111-2222222222222222-01", callerHeaders["traceparent"]);
        Assert.DoesNotContain("baggage", callerHeaders.Keys);

        // MQ10, MQ-D14: the template, never the composite name; an exemplar naming the send span.
        var points = Points();
        var duration = Assert.Single(points, p => p.Name == "messaging.client.operation.duration");
        Assert.Equal(1, duration.Count);
        Assert.Equal(span.SpanId, duration.Exemplar);
        Assert.Equal("orders", duration.Tags["messaging.destination.template"]);
        Assert.Equal("send", duration.Tags["messaging.operation.type"]);
        Assert.Equal("broker.example.com", duration.Tags["server.address"]);
        Assert.Equal(5673, duration.Tags["server.port"]);
        Assert.False(duration.Tags.ContainsKey("messaging.destination.name"));
        Assert.False(duration.Tags.ContainsKey("rabbitmq.destination.routing_key"));
        Assert.False(duration.Tags.ContainsKey("messaging.message.id"));
        var sentCount = Assert.Single(points, p => p.Name == "messaging.client.sent.messages");
        Assert.Equal(1, sentCount.Count);
        Assert.False(sentCount.Tags.ContainsKey("messaging.operation.type"));
        Assert.Empty(_records.Records());
    }

    [Fact]
    public async Task Publish_To_The_Default_Exchange_Is_Named_After_The_Queue_Or_Amq_Default()
    {
        // Owner ruling 2026-12-14 (MX14): the routing key (the target queue) is the default exchange's template,
        // except an empty key, an amq.gen- queue and amq.rabbitmq.reply-to; an application template still wins.
        var fake = new FakeChannel();
        await fake.Object.PublishAsync("", "orders.queue", Encoding.UTF8.GetBytes("x"));
        await fake.Object.PublishAsync("", "", Encoding.UTF8.GetBytes("x"));
        await fake.Object.PublishAsync("orders", "", Encoding.UTF8.GetBytes("x"));
        await fake.Object.PublishAsync("", "amq.gen-Xyz", Encoding.UTF8.GetBytes("x"));
        await fake.Object.PublishAsync("", "amq.rabbitmq.reply-to", Encoding.UTF8.GetBytes("x"));
        using (RabbitMQMessaging.BeginSendTemplate("app"))
        {
            await fake.Object.PublishAsync("", "orders.queue", Encoding.UTF8.GetBytes("x"));
        }

        var spans = PackageSpans();
        Assert.Equal(new[] { "publish orders.queue", "publish amq.default", "publish orders", "publish amq.default", "publish amq.default", "publish app" },
            spans.Select(s => s.DisplayName));
        Assert.Equal("orders.queue", spans[0].GetTagItem("messaging.destination.name"));
        Assert.Equal("orders.queue", spans[0].GetTagItem("messaging.destination.template"));
        Assert.Equal("amq.gen-Xyz", spans[3].GetTagItem("messaging.destination.name"));
        Assert.Equal("amq.default", spans[3].GetTagItem("messaging.destination.template"));
        Assert.Equal("amq.default", spans[4].GetTagItem("messaging.destination.template"));
        Assert.Equal("app", spans[5].GetTagItem("messaging.destination.template"));
        var sent = Points().Where(p => p.Name == "messaging.client.sent.messages").ToList();
        Assert.Equal(new[] { "amq.default", "app", "orders", "orders.queue" },
            sent.Select(p => (string?)p.Tags["messaging.destination.template"]).Order().ToArray());
        Assert.Equal(3, Assert.Single(sent, p => (string?)p.Tags["messaging.destination.template"] == "amq.default").Count);
        Assert.Equal("amq.default", spans[1].GetTagItem("messaging.destination.name"));
        Assert.Null(spans[1].GetTagItem("rabbitmq.destination.routing_key"));
        Assert.Equal("orders", spans[2].GetTagItem("messaging.destination.name"));
        Assert.Null(spans[0].GetTagItem("server.address")); // a channel without a recorded address
        Assert.Null(spans[0].GetTagItem("messaging.message.id"));

        // Empty properties: the headers carry the injected context only.
        Assert.Equal(Traceparent(spans[0].Context), Header(fake.Published[0].Headers, "traceparent"));
    }

    [Fact]
    public void Send_Error_Type_Follows_The_Table()
    {
        var cases = new (Exception Exception, string Expected)[]
        {
            (new PublishException(1, false), "broker-nack"),
            (new PublishException(1, true), "no-route"),
            (new PublishReturnException(1, "returned", "orders", "billing", 312, "NO_ROUTE"), "no-route"),
            (new PublishReturnException(1, "returned", "orders", "billing", 999, "?"), "_OTHER"),
            (new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 404, "NOT_FOUND")), "not-found"),
            (new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 320, "CONNECTION_FORCED")), "connection-forced"),
            (new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Application, 200, "Goodbye")), "channel-error"),
            (new OperationInterruptedException(new ShutdownEventArgs(ShutdownInitiator.Library, 999, "?")), "RabbitMQ.Client.Exceptions.OperationInterruptedException"),
            (new InvalidOperationException("boom"), "System.InvalidOperationException"),
        };
        foreach (var (exception, expected) in cases)
        {
            Assert.Equal(expected, RabbitMQTelemetry.SendErrorType(exception));
        }
    }

    [Fact]
    public void Send_Error_Type_Honors_The_D15_Override()
    {
        var exception = new InvalidOperationException("boom");
        exception.Data[Failures.ErrorTypeKey] = "app.publish_failed";
        Assert.Equal("app.publish_failed", RabbitMQTelemetry.SendErrorType(exception));
    }

    [Fact]
    public async Task A_Confirm_Nack_Ends_The_Span_Error_Without_A_Record_And_Reaches_The_Caller()
    {
        var fake = new FakeChannel { Result = () => ValueTask.FromException(new PublishException(3, false)) };
        var thrown = await Assert.ThrowsAsync<PublishException>(async () => await fake.Object.PublishAsync("", "parity.reject", Encoding.UTF8.GetBytes("x")));
        Assert.Equal(3ul, thrown.PublishSequenceNumber);

        var span = Assert.Single(PackageSpans());
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Null(span.StatusDescription);
        Assert.Equal("broker-nack", span.GetTagItem("error.type"));
        Assert.Empty(span.Events);
        Assert.Empty(_records.Records()); // MQ12: no record for a send failure
        var points = Points();
        Assert.Equal("broker-nack", Assert.Single(points, p => p.Name == "messaging.client.sent.messages").Tags["error.type"]);
        Assert.Equal("broker-nack", Assert.Single(points, p => p.Name == "messaging.client.operation.duration").Tags["error.type"]);
    }

    [Fact]
    public async Task A_Publish_Cancelled_By_The_Caller_Is_Unset_And_A_Continuation_Timeout_Is_A_Failure()
    {
        using var cancelled = new CancellationTokenSource();
        await cancelled.CancelAsync();
        var fake = new FakeChannel { Result = () => ValueTask.FromException(new OperationCanceledException(cancelled.Token)) };
        await Assert.ThrowsAsync<OperationCanceledException>(async () => await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"), cancelled.Token));

        // RabbitMQ.Client's ContinuationTimeout surfaces as an OperationCanceledException with the caller's token not cancelled.
        fake.Result = () => ValueTask.FromException(new OperationCanceledException("continuation timeout"));
        await Assert.ThrowsAsync<OperationCanceledException>(async () => await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x")));

        var spans = PackageSpans();
        Assert.Equal(2, spans.Count);
        Assert.Equal(ActivityStatusCode.Unset, spans[0].Status);
        Assert.Null(spans[0].GetTagItem("error.type"));
        Assert.Equal(ActivityStatusCode.Error, spans[1].Status);
        Assert.Equal("System.OperationCanceledException", spans[1].GetTagItem("error.type"));
    }

    [Fact]
    public async Task Publish_Validates_Its_Arguments()
    {
        var fake = new FakeChannel();
        await Assert.ThrowsAsync<ArgumentNullException>(async () => await ((IChannel)null!).PublishAsync("e", "k", Encoding.UTF8.GetBytes("x")));
        await Assert.ThrowsAsync<ArgumentNullException>(async () => await fake.Object.PublishAsync(null!, "k", Encoding.UTF8.GetBytes("x")));
        await Assert.ThrowsAsync<ArgumentNullException>(async () => await fake.Object.PublishAsync("e", null!, Encoding.UTF8.GetBytes("x")));
        Assert.Empty(fake.Published);
    }

    [Fact]
    public async Task An_Unsampled_Publish_Still_Injects_And_Records_The_Metrics()
    {
        _tracerProvider!.Dispose();
        using var unsampled = Sdk.CreateTracerProviderBuilder().AddSource(Scope).SetSampler(new AlwaysOffSampler()).AddProcessor(_spans).Build();
        var fake = new FakeChannel();
        await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"));

        Assert.DoesNotContain(PackageSpans(), s => s.Recorded);
        var traceparent = Header(Assert.Single(fake.Published).Headers, "traceparent");
        Assert.NotNull(traceparent);
        // Not sampled: the sampled bit (0x01) is clear; .NET 10 may set the random bit (0x02).
        Assert.Equal(0, Convert.ToByte(traceparent![^2..], 16) & 0x01);
        var points = Points();
        Assert.Contains(points, p => p.Name == "messaging.client.operation.duration");
        Assert.Contains(points, p => p.Name == "messaging.client.sent.messages");
    }

    [Fact]
    public async Task Without_A_Listener_The_Current_Context_Is_Passed_On()
    {
        _tracerProvider!.Dispose();
        var current = new Activity("app").SetIdFormat(ActivityIdFormat.W3C).Start();
        try
        {
            var fake = new FakeChannel();
            await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"));
            // The current context is passed on; a catch-all listener of another test class running in parallel
            // (review L1) can make a child span of it instead, in the same trace.
            var traceparent = Header(Assert.Single(fake.Published).Headers, "traceparent");
            Assert.NotNull(traceparent);
            Assert.Contains(current.TraceId.ToHexString(), traceparent);
        }
        finally
        {
            current.Stop();
        }
    }

    [Fact]
    public void Headers_Stay_Null_When_There_Were_None_And_Nothing_Is_Injected()
    {
        Sdk.SetDefaultTextMapPropagator(new CompositeTextMapPropagator(Array.Empty<TextMapPropagator>()));
        var copy = SendOperation.CopyWithContext(null, default, default);
        Assert.Null(copy.Headers);
        var kept = SendOperation.CopyWithContext(new BasicProperties { Headers = new Dictionary<string, object?> { ["a"] = "b" } }, default, default);
        Assert.Equal("b", Header(kept.Headers, "a"));
    }

    [Fact]
    public async Task Send_Links_And_A_Send_Template_Apply_Inside_Their_Scopes()
    {
        var extra = new ActivityContext(ActivityTraceId.CreateRandom(), ActivitySpanId.CreateRandom(), ActivityTraceFlags.Recorded, isRemote: true);
        var fake = new FakeChannel();
        using (RabbitMQMessaging.BeginSendLinks(new ActivityLink(extra), new ActivityLink(default)))
        using (RabbitMQMessaging.BeginSendTemplate("orders.{region}"))
        {
            await fake.Object.PublishAsync("orders.eu", "k", Encoding.UTF8.GetBytes("x"));
        }

        await fake.Object.PublishAsync("orders.eu", "k", Encoding.UTF8.GetBytes("x"));
        var spans = PackageSpans();
        Assert.Equal("publish orders.{region}", spans[0].DisplayName);
        Assert.Equal(extra.SpanId, Assert.Single(spans[0].Links).Context.SpanId);
        Assert.Equal("publish orders.eu", spans[1].DisplayName);
        Assert.Empty(spans[1].Links);
        Assert.Contains(Points(), p => p.Name == "messaging.client.sent.messages" && (string?)p.Tags["messaging.destination.template"] == "orders.{region}");
        Assert.Throws<ArgumentException>(() => RabbitMQMessaging.BeginSendTemplate(" "));
        using (RabbitMQMessaging.BeginSendLinks((IEnumerable<ActivityLink>?)null))
        using (RabbitMQMessaging.BeginSendLinks((ActivityLink[]?)null))
        {
            Assert.Empty(RabbitMQMessaging.CurrentLinks); // null adds no link (MQ-D3 note, MX11 review M3)
        }

        using (RabbitMQMessaging.BeginSendLinks(new List<ActivityLink> { new(extra) }))
        {
            Assert.Single(RabbitMQMessaging.CurrentLinks);
        }
    }

    [Fact]
    public async Task An_Outbox_Send_Is_A_Child_Of_The_Stored_Context_And_Links_The_Relay()
    {
        IReadOnlyDictionary<string, string> stored;
        Activity? business;
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["parity"] = "stored" });
        using (business = _app.StartActivity("business"))
        {
            stored = RabbitMQMessaging.StoreContext();
        }

        Baggage.Current = default;
        Assert.Equal(Traceparent(business!.Context), stored["traceparent"]);
        Assert.Equal("parity=stored", stored["baggage"]);

        var fake = new FakeChannel();
        Activity? relay;
        using (relay = _app.StartActivity("relay"))
        using (RabbitMQMessaging.BeginOutbox(stored))
        {
            await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"));
        }

        var span = Assert.Single(PackageSpans());
        Assert.Equal(business.TraceId, span.TraceId);
        Assert.Equal(business.SpanId, span.ParentSpanId);
        Assert.Equal(relay!.SpanId, Assert.Single(span.Links).Context.SpanId);
        var headers = Assert.Single(fake.Published).Headers;
        Assert.Equal(Traceparent(span.Context), Header(headers, "traceparent"));
        Assert.Equal("parity=stored", Header(headers, "baggage"));
        Assert.Empty(_diagnostics.Lines);
    }

    [Fact]
    public async Task An_Invalid_Outbox_Map_Keeps_The_Current_Parent_And_Writes_A_Rate_Limited_Line()
    {
        var clock = new ManualClock();
        RabbitMQOutboxDiagnostics.Clock = clock;
        var fake = new FakeChannel();
        Activity? relay;
        using (relay = _app.StartActivity("relay"))
        {
            using (RabbitMQMessaging.BeginOutbox(new Dictionary<string, string> { ["baggage"] = "parity=stored" }))
            {
                await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"));
            }

            using (RabbitMQMessaging.BeginOutbox(new Dictionary<string, string> { ["baggage"] = "parity=stored" }))
            {
            }

            clock.Now += TimeSpan.FromMinutes(5);
            using (RabbitMQMessaging.BeginOutbox(new Dictionary<string, string>()))
            {
            }

            using (RabbitMQMessaging.BeginOutbox(new Dictionary<string, string> { ["traceparent"] = "00-parity-not-a-traceparent-01" }))
            {
            }
        }

        var span = Assert.Single(PackageSpans());
        Assert.Equal(relay!.SpanId, span.ParentSpanId);
        Assert.Equal(relay.SpanId, Assert.Single(span.Links).Context.SpanId);
        Assert.Equal("parity=stored", Header(Assert.Single(fake.Published).Headers, "baggage"));
        var lines = _diagnostics.Lines;
        Assert.Equal(3, lines.Length);
        Assert.Contains("missing traceparent", lines[0]);
        Assert.Contains("(first occurrence)", lines[0]);
        Assert.Contains("(2 since the last line)", lines[1]);
        Assert.Contains("count=2", lines[1]);
        Assert.Contains("malformed traceparent", lines[2]);
        Assert.DoesNotContain("parity=stored", _diagnostics.Text);
        Assert.DoesNotContain("not-a-traceparent", _diagnostics.Text);
    }

    [Fact]
    public void Without_A_Traceparent_Propagator_An_Invalid_Map_Writes_No_Line()
    {
        Sdk.SetDefaultTextMapPropagator(new BaggagePropagator());
        using (RabbitMQMessaging.BeginOutbox(new Dictionary<string, string>()))
        {
        }

        using (RabbitMQMessaging.BeginOutbox(null))
        {
            Assert.NotNull(RabbitMQMessaging.CurrentOutbox); // null is a map without a trace context (MX11 review M3)
        }

        Assert.Empty(_diagnostics.Lines);
    }

    // ── process ─────────────────────────────────────────────────────────

    [Fact]
    public async Task Process_Is_A_Child_Of_The_Creation_Context_With_Links_Baggage_And_Metrics()
    {
        var fake = new FakeChannel();
        var channel = await Addressed(fake);
        Activity? producer;
        using (producer = _app.StartActivity("producer"))
        {
        }

        var headers = new Dictionary<string, object?>
        {
            ["traceparent"] = Encoding.UTF8.GetBytes(Traceparent(producer!.Context)),
            ["baggage"] = "parity=1",
        };
        Activity? inHandler = null;
        string? baggage = null;
        Activity? consumer;
        using (consumer = _app.StartActivity("consumer"))
        {
            await channel.ProcessAsync(Delivery(headers), _ =>
            {
                inHandler = Activity.Current;
                baggage = Baggage.GetBaggage("parity");
                return Task.CompletedTask;
            }, new RabbitMQProcessOptions { Queue = "billing.q" });
            Assert.Null(Baggage.GetBaggage("parity")); // the caller's baggage is unchanged
        }

        var span = Assert.Single(PackageSpans());
        Assert.Same(span, inHandler);
        Assert.Equal("1", baggage);
        Assert.Equal("process billing.q", span.DisplayName);
        Assert.Equal(ActivityKind.Consumer, span.Kind);
        Assert.Equal(producer.SpanId, span.ParentSpanId);
        Assert.Equal(new[] { producer.SpanId, consumer!.SpanId }, span.Links.Select(l => l.Context.SpanId));
        Assert.Equal("process", span.GetTagItem("messaging.operation.type"));
        Assert.Equal("orders:billing:billing.q", span.GetTagItem("messaging.destination.name"));
        Assert.Equal("billing.q", span.GetTagItem("messaging.destination.template"));
        Assert.Equal(7L, span.GetTagItem("rabbitmq.message.delivery_tag"));
        Assert.Equal("billing", span.GetTagItem("rabbitmq.destination.routing_key"));
        Assert.Equal("m-1", span.GetTagItem("messaging.message.id"));
        Assert.Equal("c-1", span.GetTagItem("messaging.message.conversation_id"));
        Assert.Equal("broker.example.com", span.GetTagItem("server.address"));
        Assert.Null(span.GetTagItem("messaging.destination.anonymous"));
        Assert.Equal(ActivityStatusCode.Unset, span.Status);

        var points = Points();
        var consumed = Assert.Single(points, p => p.Name == "messaging.client.consumed.messages");
        Assert.Equal(1, consumed.Count);
        Assert.Equal("billing.q", consumed.Tags["messaging.destination.template"]);
        Assert.Equal("process", consumed.Tags["messaging.operation.name"]);
        Assert.False(consumed.Tags.ContainsKey("rabbitmq.message.delivery_tag"));
        Assert.False(consumed.Tags.ContainsKey("messaging.destination.name"));
        var duration = Assert.Single(points, p => p.Name == "messaging.process.duration");
        Assert.Equal(span.SpanId, duration.Exemplar);
        Assert.False(duration.Tags.ContainsKey("error.type"));
    }

    [Fact]
    public async Task Link_Only_Keeps_The_Ambient_Parent_And_Links_The_Creation_Context()
    {
        var fake = new FakeChannel();
        Activity? producer;
        using (producer = _app.StartActivity("producer"))
        {
        }

        var headers = new Dictionary<string, object?> { ["traceparent"] = Traceparent(producer!.Context) };
        await fake.Object.ProcessAsync(Delivery(headers), _ => Task.CompletedTask, new RabbitMQProcessOptions { Queue = "q", LinkOnly = true });

        // The process-wide default (AddOtelHelperRabbitMQ's option).
        RabbitMQTelemetry.LinkOnly = true;
        Activity? consumer;
        using (consumer = _app.StartActivity("consumer"))
        {
            await fake.Object.ProcessAsync(Delivery(headers, tag: 8), _ => Task.CompletedTask, new RabbitMQProcessOptions { Queue = "q" });
        }

        // No creation context: the ambient parent, no creation link.
        RabbitMQTelemetry.LinkOnly = false;
        await fake.Object.ProcessAsync(Delivery(null, tag: 9), _ => Task.CompletedTask);

        var spans = PackageSpans();
        Assert.Equal(default, spans[0].ParentSpanId);
        Assert.Equal(producer.SpanId, Assert.Single(spans[0].Links).Context.SpanId);
        Assert.Equal(consumer!.SpanId, spans[1].ParentSpanId);
        Assert.Equal(producer.SpanId, Assert.Single(spans[1].Links).Context.SpanId);
        Assert.Equal(default, spans[2].ParentSpanId);
        Assert.Empty(spans[2].Links);
        Assert.Equal("process", spans[2].DisplayName); // no queue
    }

    [Fact]
    public async Task Anonymous_Temporary_And_Unknown_Queues_Leave_The_Queue_Out()
    {
        var fake = new FakeChannel();
        await fake.Object.ProcessAsync(Delivery(null, tag: 1), _ => Task.CompletedTask, new RabbitMQProcessOptions { Queue = "amq.gen-Xyz" });
        await fake.Object.ProcessAsync(Delivery(null, tag: 2), _ => Task.CompletedTask, new RabbitMQProcessOptions { Queue = "tmp", Temporary = true });
        await fake.Object.ProcessAsync(Delivery(null, tag: 3, exchange: "", routingKey: "q"), _ => Task.CompletedTask, new RabbitMQProcessOptions { Queue = "q" });
        await fake.Object.ProcessAsync(Delivery(null, tag: 4, exchange: ""), _ => Task.CompletedTask, new RabbitMQProcessOptions { Queue = "q2", Template = "jobs.*" });

        var spans = PackageSpans();
        Assert.Equal(new[] { "process", "process", "process q", "process jobs.*" }, spans.Select(s => s.DisplayName));
        Assert.True(spans[0].GetTagItem("messaging.destination.anonymous") is true);
        Assert.Equal("orders:billing", spans[0].GetTagItem("messaging.destination.name"));
        Assert.Null(spans[0].GetTagItem("messaging.destination.template"));
        Assert.True(spans[1].GetTagItem("messaging.destination.temporary") is true);
        Assert.Null(spans[1].GetTagItem("messaging.destination.anonymous"));
        Assert.Equal("q", spans[2].GetTagItem("messaging.destination.name")); // the routing key equal to the queue is left out
        Assert.Equal("jobs.*", spans[3].GetTagItem("messaging.destination.template"));

        // MQ-D14: without a template the points carry the exchange (amq.default for the default one).
        var templates = Points().Where(p => p.Name == "messaging.client.consumed.messages").Select(p => (string?)p.Tags["messaging.destination.template"]).Order().ToList();
        Assert.Equal(new[] { "jobs.*", "orders", "q" }, templates);
        await Assert.ThrowsAsync<ArgumentException>(() => fake.Object.ProcessAsync(Delivery(null), _ => Task.CompletedTask, new RabbitMQProcessOptions { Template = "" }));
        await Assert.ThrowsAsync<ArgumentNullException>(() => fake.Object.ProcessAsync(Delivery(null), null!));
        await Assert.ThrowsAsync<ArgumentNullException>(() => ((IChannel)null!).ProcessAsync(Delivery(null), _ => Task.CompletedTask));
    }

    [Fact]
    public async Task A_Handler_Failure_Is_Error_With_One_Record_In_The_Span_Context()
    {
        var fake = new FakeChannel();
        var error = new ParityError("parity handler failure");
        error.Data[Failures.ErrorTypeKey] = "parity.handler_error";
        var thrown = await Assert.ThrowsAsync<ParityError>(() => fake.Object.ProcessAsync(Delivery(null), _ => throw error, new RabbitMQProcessOptions { Queue = "q" }));
        Assert.Same(error, thrown);

        var span = Assert.Single(PackageSpans());
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Null(span.StatusDescription);
        Assert.Empty(span.Events);
        Assert.Equal("parity.handler_error", span.GetTagItem("error.type"));
        var record = Assert.Single(_records.Records());
        Assert.Equal(LogLevel.Error, record.Level);
        Assert.Equal("parity handler failure", record.Message);
        Assert.Equal("rabbitmq", record.Attr("messaging.system.name"));
        Assert.Equal("orders:billing:q", record.Attr("messaging.destination.name"));
        Assert.Equal("process", record.Attr("messaging.operation.name"));
        Assert.Equal("parity.handler_error", record.Attr("error.type"));
        Assert.Equal("parity.handler_error", record.Attr("exception.type"));
        Assert.Equal(span.SpanId.ToHexString(), record.Attr("span_id"));
        var points = Points();
        Assert.Equal("parity.handler_error", Assert.Single(points, p => p.Name == "messaging.process.duration").Tags["error.type"]);
        Assert.False(Assert.Single(points, p => p.Name == "messaging.client.consumed.messages").Tags.ContainsKey("error.type"));
        Assert.Empty(fake.Nacks); // MQ13: the helper never settles
    }

    [Fact]
    public async Task A_Cancellation_By_The_Caller_Is_Unset_But_Another_One_Is_A_Failure()
    {
        var fake = new FakeChannel();
        using var caller = new CancellationTokenSource();
        await Assert.ThrowsAsync<OperationCanceledException>(() => fake.Object.ProcessAsync(Delivery(null), async token =>
        {
            await caller.CancelAsync();
            token.ThrowIfCancellationRequested();
        }, cancellationToken: caller.Token));
        await Assert.ThrowsAsync<TaskCanceledException>(() => fake.Object.ProcessAsync(Delivery(null, tag: 8), _ => throw new TaskCanceledException("timeout")));

        var spans = PackageSpans();
        Assert.Equal(ActivityStatusCode.Unset, spans[0].Status);
        Assert.Null(spans[0].GetTagItem("error.type"));
        Assert.Equal(ActivityStatusCode.Error, spans[1].Status);
        Assert.Equal("System.Threading.Tasks.TaskCanceledException", spans[1].GetTagItem("error.type"));
        Assert.Single(_records.Records());
    }

    [Fact]
    public async Task A_Nack_Or_Reject_Inside_The_Span_Sets_The_Settlement_Attributes_Only()
    {
        var fake = new FakeChannel();
        await fake.Object.ProcessAsync(Delivery(null, tag: 1), async _ => await fake.Object.NackAsync(1, false, true));
        await fake.Object.ProcessAsync(Delivery(null, tag: 2), async _ => await fake.Object.RejectAsync(2, false));
        await Assert.ThrowsAsync<ParityError>(() => fake.Object.ProcessAsync(Delivery(null, tag: 3), async _ =>
        {
            await fake.Object.NackAsync(3, false, false);
            throw new ParityError("after the nack");
        }));
        await fake.Object.ProcessAsync(Delivery(null, tag: 4), async _ => await fake.Object.NackAsync(99, false, false)); // another delivery
        await fake.Object.NackAsync(1, false, false); // after the span ended

        var spans = PackageSpans();
        Assert.Equal("nack", spans[0].GetTagItem("otelhelper.messaging.settlement"));
        Assert.True(spans[0].GetTagItem("otelhelper.messaging.requeue") is true);
        Assert.Equal(ActivityStatusCode.Unset, spans[0].Status);
        Assert.Equal("reject", spans[1].GetTagItem("otelhelper.messaging.settlement"));
        Assert.True(spans[1].GetTagItem("otelhelper.messaging.requeue") is false);
        Assert.Equal("nack", spans[2].GetTagItem("otelhelper.messaging.settlement"));
        Assert.Equal(ActivityStatusCode.Error, spans[2].Status);
        Assert.Null(spans[3].GetTagItem("otelhelper.messaging.settlement"));
        Assert.Equal(4, fake.Nacks.Count);
        Assert.Single(fake.Rejects);
        Assert.Equal(0, ChannelRegistry.Find(fake.Object)!.ActiveCount);
        await Assert.ThrowsAsync<ArgumentNullException>(async () => await ((IChannel)null!).NackAsync(1, false, false));
        await Assert.ThrowsAsync<ArgumentNullException>(async () => await ((IChannel)null!).RejectAsync(1, false));
    }

    [Fact]
    public async Task Multiple_Settlement_Marks_Every_Active_Span_Up_To_The_Tag_And_Tag_Zero_Marks_All()
    {
        var fake = new FakeChannel();
        var release = new TaskCompletionSource();
        var started = new List<Task>();
        var inside = new CountdownEvent(3);
        foreach (var tag in new ulong[] { 5, 6, 9 })
        {
            started.Add(fake.Object.ProcessAsync(Delivery(null, tag: tag), async _ =>
            {
                inside.Signal();
                await release.Task;
            }));
        }

        Assert.True(inside.Wait(TimeSpan.FromSeconds(5)));
        await fake.Object.NackAsync(6, true, false);
        await fake.Object.RejectAsync(9, true);
        await fake.Object.NackAsync(0, true, true);
        release.SetResult();
        await Task.WhenAll(started);

        var byTag = PackageSpans().ToDictionary(s => (long)s.GetTagItem("rabbitmq.message.delivery_tag")!);
        Assert.True(byTag[5].GetTagItem("otelhelper.messaging.requeue") is true); // the last mark, tag 0 = all outstanding
        Assert.Equal("nack", byTag[6].GetTagItem("otelhelper.messaging.settlement"));
        Assert.Equal("nack", byTag[9].GetTagItem("otelhelper.messaging.settlement"));
    }

    [Fact]
    public async Task A_Consumer_Without_A_Channel_Is_Settled_Through_The_Current_Flow()
    {
        var fake = new FakeChannel();
        var inner = new Mock<IAsyncBasicConsumer>();
        inner.SetupGet(c => c.Channel).Returns((IChannel?)null);
        inner.Setup(c => c.HandleBasicDeliverAsync(It.IsAny<string>(), It.IsAny<ulong>(), It.IsAny<bool>(), It.IsAny<string>(), It.IsAny<string>(),
                It.IsAny<IReadOnlyBasicProperties>(), It.IsAny<ReadOnlyMemory<byte>>(), It.IsAny<CancellationToken>()))
            .Returns(async () => await fake.Object.NackAsync(11, false, false));
        var consumer = new OtelHelperAsyncConsumer(inner.Object, "jobs");
        await consumer.HandleBasicDeliverAsync("tag", 11, false, "x", "jobs", new BasicProperties(), Encoding.UTF8.GetBytes("b"));

        var span = Assert.Single(PackageSpans());
        Assert.Equal("process jobs", span.DisplayName);
        Assert.Equal("nack", span.GetTagItem("otelhelper.messaging.settlement"));
        Assert.Null(span.GetTagItem("server.address"));
    }

    [Fact]
    public async Task The_Consumer_Decorator_Wraps_Deliveries_And_Forwards_The_Rest()
    {
        var fake = new FakeChannel();
        var channel = await Addressed(fake);
        var inner = new Mock<IAsyncBasicConsumer>();
        inner.SetupGet(c => c.Channel).Returns(channel);
        Activity? seen = null;
        inner.Setup(c => c.HandleBasicDeliverAsync(It.IsAny<string>(), It.IsAny<ulong>(), It.IsAny<bool>(), It.IsAny<string>(), It.IsAny<string>(),
                It.IsAny<IReadOnlyBasicProperties>(), It.IsAny<ReadOnlyMemory<byte>>(), It.IsAny<CancellationToken>()))
            .Returns(() =>
            {
                seen = Activity.Current;
                return Task.CompletedTask;
            });
        inner.Setup(c => c.HandleBasicCancelAsync(It.IsAny<string>(), It.IsAny<CancellationToken>())).Returns(Task.CompletedTask);
        inner.Setup(c => c.HandleBasicCancelOkAsync(It.IsAny<string>(), It.IsAny<CancellationToken>())).Returns(Task.CompletedTask);
        inner.Setup(c => c.HandleBasicConsumeOkAsync(It.IsAny<string>(), It.IsAny<CancellationToken>())).Returns(Task.CompletedTask);
        inner.Setup(c => c.HandleChannelShutdownAsync(It.IsAny<object>(), It.IsAny<ShutdownEventArgs>())).Returns(Task.CompletedTask);

        var consumer = new OtelHelperAsyncConsumer(inner.Object, "billing.q", new RabbitMQProcessOptions { Queue = "ignored", Temporary = false });
        Assert.Same(inner.Object, consumer.Inner);
        Assert.Same(channel, consumer.Channel);
        await consumer.HandleBasicDeliverAsync("ctag", 3, false, "orders", "billing", new BasicProperties(), Encoding.UTF8.GetBytes("b"));
        await consumer.HandleBasicCancelAsync("ctag");
        await consumer.HandleBasicCancelOkAsync("ctag");
        await consumer.HandleBasicConsumeOkAsync("ctag");
        await consumer.HandleChannelShutdownAsync(channel, new ShutdownEventArgs(ShutdownInitiator.Application, 200, "Goodbye"));

        var span = Assert.Single(PackageSpans());
        Assert.Same(span, seen);
        Assert.Equal("process billing.q", span.DisplayName);
        Assert.Equal("broker.example.com", span.GetTagItem("server.address"));
        inner.Verify(c => c.HandleBasicCancelAsync("ctag", It.IsAny<CancellationToken>()), Times.Once);
        inner.Verify(c => c.HandleBasicCancelOkAsync("ctag", It.IsAny<CancellationToken>()), Times.Once);
        inner.Verify(c => c.HandleBasicConsumeOkAsync("ctag", It.IsAny<CancellationToken>()), Times.Once);
        inner.Verify(c => c.HandleChannelShutdownAsync(channel, It.IsAny<ShutdownEventArgs>()), Times.Once);
        Assert.Throws<ArgumentNullException>(() => new OtelHelperAsyncConsumer(null!, "q"));
        Assert.Throws<ArgumentNullException>(() => new OtelHelperAsyncConsumer(inner.Object, null!));
        Assert.Throws<ArgumentException>(() => new OtelHelperAsyncConsumer(inner.Object, "q", new RabbitMQProcessOptions { Template = " " }));
    }

    [Fact]
    public async Task A_Wrapper_Inside_The_Span_Of_The_Same_Delivery_Makes_No_Second_Span()
    {
        var fake = new FakeChannel();
        var calls = 0;
        await fake.Object.ProcessAsync(Delivery(null, tag: 5), async _ =>
            await fake.Object.ProcessAsync(Delivery(null, tag: 5), _ =>
            {
                calls++;
                return Task.CompletedTask;
            }));
        Assert.Equal(1, calls);
        Assert.Single(PackageSpans());
    }

    [Fact]
    public async Task The_Extracted_Baggage_Does_Not_Reach_The_Caller_Holder()
    {
        // Baggage.Current lives in a holder that inherited flows share (OpenTelemetry .NET): the caller has one here,
        // and a sibling flow started from the caller shares it. The sibling reads the baggage WHILE the handler runs:
        // a handler that wrote into the shared holder would show it there.
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["caller"] = "1" });
        var fake = new FakeChannel();
        var inside = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var release = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var sibling = Task.Run(async () =>
        {
            await inside.Task;
            var seen = (Baggage.GetBaggage("parity"), Baggage.GetBaggage("caller"));
            release.SetResult();
            return seen;
        });
        string? handler = null;
        string? handlerCaller = null;
        await fake.Object.ProcessAsync(Delivery(new Dictionary<string, object?> { ["baggage"] = "parity=1" }), async _ =>
        {
            handler = Baggage.GetBaggage("parity");
            handlerCaller = Baggage.GetBaggage("caller");
            inside.SetResult();
            await release.Task;
        });

        var (siblingParity, siblingCaller) = await sibling;
        Assert.Equal("1", handler);
        Assert.Null(handlerCaller); // the message's baggage replaces the ambient one, as Go and Python
        Assert.Null(siblingParity);
        Assert.Equal("1", siblingCaller);
        Assert.Null(Baggage.GetBaggage("parity"));
        Assert.Equal("1", Baggage.GetBaggage("caller"));
        Assert.Empty(_diagnostics.Lines);
    }

    [Fact]
    public async Task Without_The_Baggage_Slot_The_Handler_Runs_Without_The_Message_Baggage()
    {
        Assert.True(Tracing.BaggageIsolation.ProbeSlot()); // the slot exists at this OpenTelemetry version
        Tracing.BaggageIsolation.AvailableOverride = false;
        try
        {
            Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["caller"] = "1" });
            var fake = new FakeChannel();
            string? parity = "unset";
            for (ulong tag = 1; tag <= 2; tag++)
            {
                await fake.Object.ProcessAsync(Delivery(new Dictionary<string, object?> { ["baggage"] = "parity=1" }, tag: tag), _ =>
                {
                    parity = Baggage.GetBaggage("parity");
                    return Task.CompletedTask;
                });
            }

            Assert.Null(parity);
            Assert.Null(Baggage.GetBaggage("parity"));
            Assert.Contains("runs without the message's baggage", Assert.Single(_diagnostics.Lines));
            Assert.Equal(2, PackageSpans().Count); // the spans are unchanged
        }
        finally
        {
            Tracing.BaggageIsolation.AvailableOverride = null;
        }
    }

    [Fact]
    public void Deliveries_Read_Their_Parts()
    {
        var properties = new BasicProperties { MessageId = "m" };
        var deliver = RabbitMQDelivery.FromDeliver(new BasicDeliverEventArgs("ctag", 4, false, "ex", "rk", properties, Encoding.UTF8.GetBytes("b")));
        Assert.Equal((4ul, "ex", "rk"), (deliver.DeliveryTag, deliver.Exchange, deliver.RoutingKey));
        Assert.Same(properties, deliver.Properties);
        var get = new BasicGetResult(5, false, "ex2", "rk2", 0, properties, Encoding.UTF8.GetBytes("b"));
        var fromGet = RabbitMQDelivery.FromGet(get);
        Assert.Equal((5ul, "ex2", "rk2"), (fromGet.DeliveryTag, fromGet.Exchange, fromGet.RoutingKey));
        Assert.Equal("", default(RabbitMQDelivery).Exchange);
        Assert.Equal("", default(RabbitMQDelivery).RoutingKey);
        Assert.Throws<ArgumentNullException>(() => RabbitMQDelivery.FromGet(null!));
        Assert.Throws<ArgumentNullException>(() => RabbitMQDelivery.FromDeliver(null!));
    }

    // ── registration, factory, channel ──────────────────────────────────

    [Fact]
    public void AddOtelHelperRabbitMQ_Subscribes_The_Package_Configures_No_Factory_And_Starts_The_Guard()
    {
        NativeSourceGuard.Stop();
        var factory = new ConnectionFactory();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(_diagnostics.Sink);
        services.AddSingleton(factory);
        services.AddSingleton<IConnectionFactory>(factory);
        services.AddOtelHelper(TestDiagnostics.Identified);
        services.AddOtelHelperRabbitMQ(o => o.LinkOnly = true);
        services.AddOtelHelperRabbitMQ(o => o.LinkOnly = true);
        services.Configure<TelemetryOptions>(o => o.AdditionalActivitySources = new List<string>());
        using var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();
        provider.GetRequiredService<MeterProvider>();

        var options = provider.GetRequiredService<IOptions<TelemetryOptions>>().Value;
        Assert.Single(options.AdditionalActivitySources, s => s == Scope);
        Assert.Single(options.AdditionalMeters, s => s == Scope);
        Assert.Null(factory.TracingOptions);
        Assert.True(RabbitMQTelemetry.LinkOnly);
        Assert.True(NativeSourceGuard.Started);
        Assert.Throws<ArgumentNullException>(() => ((IServiceCollection)null!).AddOtelHelperRabbitMQ());
    }

    [Fact]
    public void UseOtelHelper_Installs_A_No_Output_Propagator_And_Keeps_The_Other_Members()
    {
        var factory = new ConnectionFactory
        {
            TracingOptions = new ConnectionTracingOptions
            {
                UseRoutingKeyAsOperationName = false,
                UsePublisherAsParent = true,
                IncludeMessageSizes = true,
                Propagator = DistributedContextPropagator.CreateW3CPropagator(),
            },
        };
        var original = factory.TracingOptions;
        Assert.Same(factory, factory.UseOtelHelper());
        Assert.NotSame(original, factory.TracingOptions);
        Assert.True(OtelRabbitMQExtensions.IsHelperPropagator(factory.TracingOptions!.Propagator));
        Assert.False(factory.TracingOptions.UseRoutingKeyAsOperationName);
        Assert.True(factory.TracingOptions.UsePublisherAsParent);
        Assert.True(factory.TracingOptions.IncludeMessageSizes);
        var line = Assert.Single(_diagnostics.Lines);
        Assert.Contains("replaced the factory's ConnectionTracingOptions.Propagator", line);
        Assert.Contains("propagator=", line);

        factory.UseOtelHelper(); // already the helper's: no second line
        Assert.Single(_diagnostics.Lines);
        var bare = new ConnectionFactory().UseOtelHelper();
        Assert.True(OtelRabbitMQExtensions.IsHelperPropagator(bare.TracingOptions!.Propagator));
        Assert.Null(bare.TracingOptions.UsePublisherAsParent);
        Assert.Single(_diagnostics.Lines);
        Assert.Throws<ArgumentNullException>(() => ((ConnectionFactory)null!).UseOtelHelper());

        // The no-output propagator writes nothing, even for a recorded activity.
        using var activity = new Activity("native").SetIdFormat(ActivityIdFormat.W3C).Start();
        var carrier = new Dictionary<string, string>();
        factory.TracingOptions.Propagator!.Inject(activity, carrier, (c, k, v) => ((Dictionary<string, string>)c!)[k] = v);
        Assert.Empty(carrier);
    }

    [Fact]
    public async Task CreateOtelHelperChannelAsync_Records_The_Endpoint_In_Use()
    {
        // A list of endpoints: the connection reports the one it connected to.
        var fake = new FakeChannel();
        var connection = Connection(new AmqpTcpEndpoint("second.example.com", 5674), fake.Object);
        var channel = await connection.Object.CreateOtelHelperChannelAsync(new CreateChannelOptions(false, false));
        Assert.Equal(new ServerAddress("second.example.com", 5674), ChannelRegistry.Find(channel)!.Address);

        var v6 = new FakeChannel();
        Assert.Equal(new ServerAddress("::1", 5672), ChannelRegistry.Find(await Connection(new AmqpTcpEndpoint("[::1]", 5672), v6.Object).Object.CreateOtelHelperChannelAsync())!.Address);
        var none = new FakeChannel();
        Assert.Null(ChannelRegistry.Find(await Connection(null, none.Object).Object.CreateOtelHelperChannelAsync())!.Address);
        await Assert.ThrowsAsync<ArgumentNullException>(() => ((IConnection)null!).CreateOtelHelperChannelAsync());
    }

    [Fact]
    public void WithServerAddress_Records_An_Explicit_Address()
    {
        var fake = new FakeChannel();
        Assert.Same(fake.Object, fake.Object.WithServerAddress("rabbit.example.com", 5671));
        Assert.Equal(new ServerAddress("rabbit.example.com", 5671), ChannelRegistry.Find(fake.Object)!.Address);
        Assert.Throws<ArgumentException>(() => fake.Object.WithServerAddress(" ", 5671));
        Assert.Throws<ArgumentException>(() => fake.Object.WithServerAddress("h", 0));
        Assert.Throws<ArgumentException>(() => fake.Object.WithServerAddress("h", 65536));
        Assert.Throws<ArgumentNullException>(() => ((IChannel)null!).WithServerAddress("h", 1));
    }

    [Fact]
    public void The_Native_Source_Guard_Creates_No_Activity_And_Warns_Once_When_Another_Listener_Samples()
    {
        NativeSourceGuard.Stop();
        NativeSourceGuard.Start();
        NativeSourceGuard.Start();
        using var publisher = new ActivitySource(NativeSourceGuard.PublisherSource);
        var byContext = default(ActivityCreationOptions<ActivityContext>);
        var byId = default(ActivityCreationOptions<string>);
        Assert.Equal(ActivitySamplingResult.None, NativeSourceGuard.NoActivity(ref byContext));
        Assert.Equal(ActivitySamplingResult.None, NativeSourceGuard.NoActivityById(ref byId));

        // Other test classes may run catch-all listeners in parallel (review L1): only the line count is asserted.

        using var other = new ActivityListener
        {
            ShouldListenTo = s => s.Name == NativeSourceGuard.PublisherSource,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(other);
        publisher.StartActivity("first")?.Stop();
        publisher.StartActivity("second")?.Stop();
        var line = Assert.Single(_diagnostics.Lines);
        Assert.Contains("native spans", line);
        Assert.Contains("RabbitMQ.Client.Publisher", line);
        NativeSourceGuard.Stop();
        Assert.False(NativeSourceGuard.Started);
    }

    // ── telemetry helpers ───────────────────────────────────────────────

    [Theory]
    [InlineData("ex", "rk", "ex:rk")]
    [InlineData("ex", "", "ex")]
    [InlineData("", "rk", "rk")]
    [InlineData("", "", "amq.default")]
    public void Send_Destination_Follows_MQ5(string exchange, string routingKey, string expected)
        => Assert.Equal(expected, RabbitMQTelemetry.SendDestination(exchange, routingKey));

    [Theory]
    [InlineData("ex", "rk", "q", "ex:rk:q")]
    [InlineData("ex", "q", "q", "ex:q")]
    [InlineData("", "", "q", "q")]
    [InlineData("ex", "rk", "", "ex:rk")]
    [InlineData("", "", "", "")]
    [InlineData("", "amq.gen-1", "", "amq.gen-1")] // MX14 review H1: an RPC reply keeps its routing key
    [InlineData("", "tmp", "", "tmp")]
    public void Process_Destination_Follows_MQ5(string exchange, string routingKey, string queuePart, string expected)
        => Assert.Equal(expected, RabbitMQTelemetry.ProcessDestination(exchange, routingKey, queuePart));

    [Theory]
    [InlineData("orders", "created", "orders")]
    [InlineData("orders", "amq.gen-1", "orders")]
    [InlineData("", "work", "work")]
    [InlineData("", "", "amq.default")]
    [InlineData("", "amq.gen-JzTY20BRgKO", "amq.default")]
    [InlineData("", "amq.rabbitmq.reply-to", "amq.default")]
    [InlineData("", "amq.rabbitmq.reply-to.g1h2AA==.xyz", "amq.default")]
    [InlineData("", "amq.genx", "amq.genx")]
    public void Send_Template_Follows_The_Owner_Ruling(string exchange, string routingKey, string expected)
        => Assert.Equal(expected, RabbitMQTelemetry.SendTemplate(exchange, routingKey));

    [Fact]
    public void Header_Values_Are_Strings_Or_Utf8_Bytes()
    {
        var headers = new Dictionary<string, object?>
        {
            ["s"] = "a",
            ["b"] = Encoding.UTF8.GetBytes("b"),
            ["m"] = new ReadOnlyMemory<byte>(Encoding.UTF8.GetBytes("m")),
            ["n"] = 5,
        };
        Assert.Equal(new[] { "a" }, RabbitMQTelemetry.GetHeader(headers, "s"));
        Assert.Equal(new[] { "b" }, RabbitMQTelemetry.GetHeader(headers, "b"));
        Assert.Equal(new[] { "m" }, RabbitMQTelemetry.GetHeader(headers, "m"));
        Assert.Null(RabbitMQTelemetry.GetHeader(headers, "n"));
        Assert.Null(RabbitMQTelemetry.GetHeader(headers, "missing"));
        Assert.Equal("orders", RabbitMQTelemetry.MetricDestination(null, "orders"));
        Assert.Equal("amq.default", RabbitMQTelemetry.MetricDestination("", ""));
        Assert.Equal("t", RabbitMQTelemetry.MetricDestination("t", "orders"));
        Assert.Null(ServerAddress.From(null));
        Assert.Null(ServerAddress.From(new AmqpTcpEndpoint("", 5672)));
        Assert.NotNull(RabbitMQTelemetry.Version);
    }

    [Fact]
    public void A_Contained_Failure_Is_Reported_Once_Per_Site_With_Its_Type_Only()
    {
        RabbitMQTelemetry.Contained("site-a", new InvalidOperationException("secret text"));
        RabbitMQTelemetry.Contained("site-a", new InvalidOperationException("secret text"));
        var line = Assert.Single(_diagnostics.Lines);
        Assert.Contains("InvalidOperationException", line);
        Assert.DoesNotContain("secret text", line);
    }

    // ── queue depth (fakes) ─────────────────────────────────────────────

    private static Mock<IChannel> GaugeChannel(Func<string, Task<QueueDeclareOk>> declare)
    {
        var channel = new Mock<IChannel>();
        var closed = false;
        channel.SetupGet(c => c.IsOpen).Returns(() => !closed);
        channel.SetupGet(c => c.IsClosed).Returns(() => closed);
        channel.Setup(c => c.QueueDeclarePassiveAsync(It.IsAny<string>(), It.IsAny<CancellationToken>()))
            .Returns((string q, CancellationToken _) =>
            {
                var task = declare(q);
                if (task.IsFaulted && task.Exception!.InnerException is OperationInterruptedException)
                {
                    closed = true;
                }

                return task;
            });
        channel.Setup(c => c.CloseAsync(It.IsAny<ushort>(), It.IsAny<string>(), It.IsAny<bool>(), It.IsAny<CancellationToken>()))
            .Returns(() =>
            {
                closed = true;
                return Task.CompletedTask;
            });
        return channel;
    }

    private static Task<QueueDeclareOk> Missing(string q)
        => Task.FromException<QueueDeclareOk>(new OperationInterruptedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 404, "NOT_FOUND - no queue " + q)));

    [Fact]
    public void The_Gauge_Reads_Each_Queue_Reopens_After_A_404_And_Writes_One_Line_Per_Kind_Change()
    {
        var missing = true;
        var channels = new List<Mock<IChannel>>();
        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.IsOpen).Returns(true);
        connection.Setup(c => c.CreateChannelAsync(It.IsAny<CreateChannelOptions?>(), It.IsAny<CancellationToken>()))
            .Returns(() =>
            {
                var channel = GaugeChannel(q => q == "dlq.missing" && missing ? Missing(q) : Task.FromResult(new QueueDeclareOk(q, q == "dlq" ? 3u : 0u, 0)));
                channels.Add(channel);
                return Task.FromResult(channel.Object);
            });

        using var gauge = RabbitMQQueueDepth.Register(connection.Object, "parity-secret-vhost", new[] { "dlq.missing", "dlq", "other" });
        var first = gauge.Collect();
        Assert.Equal(new[] { "dlq", "other" }, first.Select(Queue));
        Assert.Equal(3, first.Single(m => Queue(m) == "dlq").Value);
        Assert.Equal("parity-secret-vhost", first[0].Tags.ToArray().Single(t => t.Key == "otelhelper.rabbitmq.vhost.name").Value);
        Assert.Equal(2, channels.Count); // the 404 closed the first channel
        var line = Assert.Single(_diagnostics.Lines);
        Assert.Contains("dlq.missing", line);
        Assert.Contains("missing queue", line);
        Assert.DoesNotContain("parity-secret", _diagnostics.Text);

        // The failing queue is read last; the same kind writes no second line.
        var second = gauge.Collect();
        Assert.Equal(new[] { "dlq", "other" }, second.Select(Queue));
        Assert.Single(_diagnostics.Lines);

        missing = false;
        var third = gauge.Collect();
        Assert.Equal(new[] { "dlq", "other", "dlq.missing" }, third.Select(Queue));
        Assert.Contains("read again", _diagnostics.Lines[^1]);

        gauge.Unregister();
        gauge.Unregister();
        Assert.Empty(gauge.Collect());
    }

    [Fact]
    public void A_Lost_Connection_Fails_Every_Queue_Of_The_Collection()
    {
        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.IsOpen).Returns(false);
        using var gauge = RabbitMQQueueDepth.Register(connection.Object, "/", new[] { "a", "b" });
        Assert.Empty(gauge.Collect());
        Assert.Equal(2, _diagnostics.Lines.Count(l => l.Contains("connection lost", StringComparison.Ordinal)));
        Assert.Empty(gauge.Collect());
        Assert.Equal(2, _diagnostics.Lines.Length);

        var refused = new Mock<IConnection>();
        refused.SetupGet(c => c.IsOpen).Returns(true);
        refused.Setup(c => c.CreateChannelAsync(It.IsAny<CreateChannelOptions?>(), It.IsAny<CancellationToken>()))
            .Returns(Task.FromException<IChannel>(new InvalidOperationException("no channel")));
        using var failing = RabbitMQQueueDepth.Register(refused.Object, "/", new[] { "c" });
        Assert.Empty(failing.Collect());
        Assert.Contains("read failed", _diagnostics.Lines[^1]);
    }

    [Fact]
    public async Task A_Read_Past_The_Deadline_Is_Abandoned_And_Its_Channel_Closed()
    {
        var pending = new TaskCompletionSource<QueueDeclareOk>(TaskCreationOptions.RunContinuationsAsynchronously);
        var channels = new List<Mock<IChannel>>();
        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.IsOpen).Returns(true);
        connection.Setup(c => c.CreateChannelAsync(It.IsAny<CreateChannelOptions?>(), It.IsAny<CancellationToken>()))
            .Returns(() =>
            {
                var channel = GaugeChannel(q => channels.Count == 1 ? pending.Task : Task.FromResult(new QueueDeclareOk(q, 1, 0)));
                channels.Add(channel);
                return Task.FromResult(channel.Object);
            });

        using var gauge = RabbitMQQueueDepth.Register(connection.Object, "/", new[] { "slow", "fast" }, TimeSpan.FromMilliseconds(100));
        Assert.Empty(gauge.Collect());
        Assert.Equal(2, _diagnostics.Lines.Count(l => l.Contains("(timeout)", StringComparison.Ordinal)));
        Assert.Empty(gauge.Collect()); // the abandoned read has not returned: nothing is sent

        pending.SetResult(new QueueDeclareOk("slow", 9, 0));
        var deadline = DateTime.UtcNow.AddSeconds(5);
        IReadOnlyList<Measurement<long>> after;
        do
        {
            await Task.Delay(20);
            after = gauge.Collect();
        }
        while (after.Count == 0 && DateTime.UtcNow < deadline);

        Assert.Equal(new[] { "slow", "fast" }, after.Select(Queue));
        Assert.Equal(2, channels.Count); // the abandoned channel is never reused
        channels[0].Verify(c => c.CloseAsync(It.IsAny<ushort>(), It.IsAny<string>(), true, It.IsAny<CancellationToken>()), Times.Once);
    }

    [Fact]
    public void The_Gauge_Validates_Its_Arguments_And_Classifies_Failures()
    {
        var connection = new Mock<IConnection>().Object;
        Assert.Throws<ArgumentNullException>(() => RabbitMQQueueDepth.Register(null!, "/", new[] { "q" }));
        Assert.Throws<ArgumentNullException>(() => RabbitMQQueueDepth.Register(connection, null!, new[] { "q" }));
        Assert.Throws<ArgumentNullException>(() => RabbitMQQueueDepth.Register(connection, "/", null!));
        Assert.Throws<ArgumentException>(() => RabbitMQQueueDepth.Register(connection, "/", Array.Empty<string>()));
        Assert.Throws<ArgumentException>(() => RabbitMQQueueDepth.Register(connection, "/", new[] { "" }));
        Assert.Throws<ArgumentException>(() => RabbitMQQueueDepth.Register(connection, "/", new[] { "q" }, TimeSpan.Zero));

        static Exception Closed(ushort code) => new OperationInterruptedException(new ShutdownEventArgs(ShutdownInitiator.Peer, code, "x"));
        Assert.Equal("missing queue", RabbitMQQueueDepth.KindOf(Closed(404), true));
        Assert.Equal("access refused", RabbitMQQueueDepth.KindOf(Closed(403), true));
        Assert.Equal("connection lost", RabbitMQQueueDepth.KindOf(Closed(320), true));
        Assert.Equal("read failed", RabbitMQQueueDepth.KindOf(Closed(406), true));
        Assert.Equal("connection lost", RabbitMQQueueDepth.KindOf(new IOException("reset"), false));
    }

    [Fact]
    public void The_Gauge_Exports_Through_The_Meter_Provider_Only_The_Queues_Observed()
    {
        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.IsOpen).Returns(true);
        connection.Setup(c => c.CreateChannelAsync(It.IsAny<CreateChannelOptions?>(), It.IsAny<CancellationToken>()))
            .Returns(() => Task.FromResult(GaugeChannel(q => Task.FromResult(new QueueDeclareOk(q, 4, 0))).Object));
        var gauge = RabbitMQQueueDepth.Register(connection.Object, "/", new[] { "dlq" });
        var point = Assert.Single(Points(), p => p.Name == "otelhelper.rabbitmq.queue.messages");
        Assert.Equal(4, point.Count);
        Assert.Equal("dlq", point.Tags["otelhelper.rabbitmq.queue.name"]);
        Assert.Equal("/", point.Tags["otelhelper.rabbitmq.vhost.name"]);

        // OpenTelemetry .NET 1.21 exports only the points an asynchronous instrument observed in the collection
        // (AggregatorStore.SnapshotCumulative): no stale value after the queue stops being read.
        gauge.Unregister();
        Assert.DoesNotContain(Points(), p => p.Name == "otelhelper.rabbitmq.queue.messages");
    }

    // ── contained failures (review M2) ──────────────────────────────────

    /// <summary>A propagator whose every member throws.</summary>
    private sealed class ThrowingPropagator : TextMapPropagator
    {
        public override ISet<string>? Fields => throw new InvalidOperationException("fields");

        public override void Inject<T>(PropagationContext context, T carrier, Action<T, string, string> setter)
            => throw new InvalidOperationException("inject");

        public override PropagationContext Extract<T>(PropagationContext context, T carrier, Func<T, string, IEnumerable<string>?> getter)
            => throw new InvalidOperationException("extract");
    }

    /// <summary>A diagnostics sink whose every member throws.</summary>
    private sealed class ThrowingSink : IOtelHelperDiagnostics
    {
        public void Report(DiagnosticLevel level, string message, params (string Key, string Value)[] attributes)
            => throw new InvalidOperationException("sink");

        public bool ReportOnce(string onceKey, DiagnosticLevel level, string message, params (string Key, string Value)[] attributes)
            => throw new InvalidOperationException("sink");

        public bool ReportOnceWithConstants(string onceKey, DiagnosticLevel level, string message, (string Key, string Value)[] attributes,
            (string Key, string Value)[] constants)
            => throw new InvalidOperationException("sink");

        public void ReportSdk(DiagnosticLevel level, string source, string text, string? onceKey = null, RepeatedLine? repeated = null)
            => throw new InvalidOperationException("sink");
    }

    private bool HasSite(string site) => _diagnostics.Lines.Any(l => l.Contains("site=" + site, StringComparison.Ordinal));

    [Fact]
    public async Task A_Throwing_Propagator_Is_Contained_And_The_Message_Still_Goes()
    {
        Sdk.SetDefaultTextMapPropagator(new ThrowingPropagator());
        Assert.False(RabbitMQTelemetry.ReadsTraceparent());
        using (RabbitMQMessaging.BeginOutbox(new Dictionary<string, string>()))
        {
        }

        var fake = new FakeChannel();
        await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"));
        await fake.Object.ProcessAsync(Delivery(new Dictionary<string, object?> { ["traceparent"] = "x" }), _ => Task.CompletedTask);

        Assert.Single(fake.Published);
        Assert.Equal(2, PackageSpans().Count);
        Assert.True(HasSite("outbox-extract"));
        Assert.True(HasSite("publish-inject"));
        Assert.True(HasSite("process-extract"));
        Assert.DoesNotContain(_diagnostics.Lines, l => l.Contains("traceparent", StringComparison.Ordinal) && l.Contains("outbox", StringComparison.Ordinal));
    }

    [Fact]
    public async Task Throwing_Listeners_And_Instruments_Are_Contained()
    {
        var fake = new FakeChannel();
        using (var sampler = new ActivityListener
        {
            ShouldListenTo = s => s.Name == Scope,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => throw new InvalidOperationException("sample"),
        })
        {
            ActivitySource.AddActivityListener(sampler);
            await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"));
            await fake.Object.ProcessAsync(Delivery(null), _ => Task.CompletedTask);
        }

        using (var stopper = new ActivityListener
        {
            ShouldListenTo = s => s.Name == Scope,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
            ActivityStopped = _ => throw new InvalidOperationException("stopped"),
        })
        {
            ActivitySource.AddActivityListener(stopper);
            await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"));
            await fake.Object.ProcessAsync(Delivery(null, tag: 8), _ => Task.CompletedTask);
        }

        using (var meter = new MeterListener
        {
            InstrumentPublished = (instrument, listener) =>
            {
                if (instrument.Meter.Name == Scope && !instrument.IsObservable)
                {
                    listener.EnableMeasurementEvents(instrument);
                }
            },
        })
        {
            meter.SetMeasurementEventCallback<double>((_, _, _, _) => throw new InvalidOperationException("measure"));
            meter.SetMeasurementEventCallback<long>((_, _, _, _) => throw new InvalidOperationException("measure"));
            meter.Start();
            await fake.Object.PublishAsync("orders", "k", Encoding.UTF8.GetBytes("x"));
            await fake.Object.ProcessAsync(Delivery(null, tag: 9), _ => Task.CompletedTask);
        }

        Assert.Equal(3, fake.Published.Count); // the application's calls always go through
        foreach (var site in new[] { "publish-start", "process-start", "publish-stop", "process-stop", "publish-end", "process-end" })
        {
            Assert.True(HasSite(site), site);
        }

        Assert.DoesNotContain("measure", _diagnostics.Text);
    }

    [Fact]
    public async Task A_Throwing_Sink_Never_Reaches_The_Application()
    {
        RabbitMQTelemetry.SinkOverride = new ThrowingSink();
        RabbitMQTelemetry.Contained("site", new InvalidOperationException("x"));
        RabbitMQOutboxDiagnostics.Note(RabbitMQOutboxDiagnostics.MissingTraceparent);
        using (var native = new Activity("native").Start())
        {
            NativeSourceGuard.OnNativeActivity(native);
        }

        Tracing.BaggageIsolation.AvailableOverride = false;
        try
        {
            var fake = new FakeChannel();
            await fake.Object.ProcessAsync(Delivery(new Dictionary<string, object?> { ["baggage"] = "parity=1" }), _ => Task.CompletedTask);
        }
        finally
        {
            Tracing.BaggageIsolation.AvailableOverride = null;
        }

        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.IsOpen).Returns(false);
        using var gauge = RabbitMQQueueDepth.Register(connection.Object, "/", new[] { "q" });
        Assert.Empty(gauge.Collect());
        Assert.Single(PackageSpans());
    }

    [Fact]
    public async Task An_Endpoint_That_Throws_Leaves_The_Channel_Without_An_Address()
    {
        var fake = new FakeChannel();
        var connection = Connection(null, fake.Object);
        connection.SetupGet(c => c.Endpoint).Throws(new InvalidOperationException("endpoint"));
        var channel = await connection.Object.CreateOtelHelperChannelAsync();
        Assert.Same(fake.Object, channel);
        Assert.Null(ChannelRegistry.Find(channel)?.Address);
        Assert.True(HasSite("channel-address"));
    }

    [Fact]
    public void A_Lost_Connection_Mid_Collection_Fails_The_Rest_And_A_Throwing_Connection_Gives_No_Point()
    {
        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.IsOpen).Returns(true);
        connection.Setup(c => c.CreateChannelAsync(It.IsAny<CreateChannelOptions?>(), It.IsAny<CancellationToken>()))
            .Returns(() => Task.FromResult(GaugeChannel(_ => Task.FromException<QueueDeclareOk>(
                new OperationInterruptedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 320, "CONNECTION_FORCED")))).Object));
        using var gauge = RabbitMQQueueDepth.Register(connection.Object, "/", new[] { "a", "b", "c" });
        Assert.Empty(gauge.Collect());
        Assert.Equal(3, _diagnostics.Lines.Count(l => l.Contains("(connection lost)", StringComparison.Ordinal)));

        var throwing = new Mock<IConnection>();
        throwing.SetupGet(c => c.IsOpen).Throws(new InvalidOperationException("is-open"));
        using var broken = RabbitMQQueueDepth.Register(throwing.Object, "/", new[] { "d" });
        Assert.Empty(broken.Collect());
    }

    [Fact]
    public async Task Unregister_During_A_Pending_Channel_Open_Closes_The_Late_Channel()
    {
        var create = new TaskCompletionSource<IChannel>(TaskCreationOptions.RunContinuationsAsynchronously);
        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.IsOpen).Returns(true);
        connection.Setup(c => c.CreateChannelAsync(It.IsAny<CreateChannelOptions?>(), It.IsAny<CancellationToken>())).Returns(create.Task);
        var gauge = RabbitMQQueueDepth.Register(connection.Object, "/", new[] { "q" }, TimeSpan.FromMilliseconds(100));
        Assert.Empty(gauge.Collect());
        gauge.Unregister();

        // The late channel is closed and disposed in the background; both throw, and nothing reaches the test.
        var late = GaugeChannel(q => Task.FromResult(new QueueDeclareOk(q, 1, 0)));
        late.Setup(c => c.CloseAsync(It.IsAny<ushort>(), It.IsAny<string>(), It.IsAny<bool>(), It.IsAny<CancellationToken>()))
            .Returns(Task.FromException(new InvalidOperationException("close")));
        late.Setup(c => c.Dispose()).Throws(new InvalidOperationException("dispose"));
        create.SetResult(late.Object);
        var deadline = DateTime.UtcNow.AddSeconds(5);
        while (!late.Invocations.Any(i => i.Method.Name == nameof(IDisposable.Dispose)) && DateTime.UtcNow < deadline)
        {
            await Task.Delay(20);
        }

        late.Verify(c => c.Dispose(), Times.Once);
        late.Verify(c => c.QueueDeclarePassiveAsync(It.IsAny<string>(), It.IsAny<CancellationToken>()), Times.Never);
    }

    [Fact]
    public async Task A_Declare_That_Fails_After_Its_Deadline_Is_Ignored()
    {
        var pending = new TaskCompletionSource<QueueDeclareOk>(TaskCreationOptions.RunContinuationsAsynchronously);
        var opened = 0;
        var connection = new Mock<IConnection>();
        connection.SetupGet(c => c.IsOpen).Returns(true);
        connection.Setup(c => c.CreateChannelAsync(It.IsAny<CreateChannelOptions?>(), It.IsAny<CancellationToken>()))
            .Returns(() => Task.FromResult(GaugeChannel(q => Interlocked.Increment(ref opened) == 1 ? pending.Task : Task.FromResult(new QueueDeclareOk(q, 2, 0))).Object));
        using var gauge = RabbitMQQueueDepth.Register(connection.Object, "/", new[] { "q" }, TimeSpan.FromMilliseconds(100));
        Assert.Empty(gauge.Collect());
        pending.SetException(new IOException("late"));

        var deadline = DateTime.UtcNow.AddSeconds(5);
        IReadOnlyList<Measurement<long>> points;
        do
        {
            await Task.Delay(20);
            points = gauge.Collect();
        }
        while (points.Count == 0 && DateTime.UtcNow < deadline);

        Assert.Equal(2, Assert.Single(points).Value);
        Assert.Single(_diagnostics.Lines, l => l.Contains("(timeout)", StringComparison.Ordinal));
        Assert.DoesNotContain(_diagnostics.Lines, l => l.Contains("read failed", StringComparison.Ordinal));
    }

    private static string Queue(Measurement<long> measurement)
        => (string)measurement.Tags.ToArray().Single(t => t.Key == "otelhelper.rabbitmq.queue.name").Value!;
}

/// <summary>
/// The ended spans of the package's tests, kept under a lock: spans end on the threads of their continuations and
/// of RabbitMQ.Client's dispatcher, so a plain list read by the test would race (MX12 review L2).
/// </summary>
internal sealed class RabbitMQSpanSink : BaseProcessor<Activity>
{
    private readonly List<Activity> _ended = new();

    public override void OnEnd(Activity data)
    {
        lock (_ended)
        {
            _ended.Add(data);
        }
    }

    /// <summary>A snapshot of the ended spans of <paramref name="source"/>, in end order.</summary>
    public List<Activity> Of(string source)
    {
        lock (_ended)
        {
            return _ended.Where(a => a.Source.Name == source).ToList();
        }
    }
}
