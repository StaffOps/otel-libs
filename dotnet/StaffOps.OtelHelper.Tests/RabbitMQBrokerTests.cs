using System.Diagnostics;
using System.Text;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using OpenTelemetry;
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
/// Skipped unless <c>PARITY_RABBITMQ_URI</c> is set (the CI rabbitmq service,
/// <c>amqp://parity:…@localhost:5672/parity-secret-vhost</c>); with <c>PARITY_REQUIRE_RABBITMQ</c> set a missing URI
/// fails the test instead (parity/README.md, "Messaging cases").
/// </summary>
public sealed class RabbitMQFactAttribute : FactAttribute
{
    public const string Variable = "PARITY_RABBITMQ_URI";

    public RabbitMQFactAttribute()
    {
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable(Variable)) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PARITY_REQUIRE_RABBITMQ")))
        {
            Skip = $"{Variable} is not set (the CI rabbitmq service sets it)";
        }
    }
}

/// <summary>
/// Task MX12 (specs/messaging-instrumentation; design MQ-D11, MQ-D13, MQ-D17, MQ-D20, MQ-D24) against a real
/// RabbitMQ: every test uses exclusive, auto-delete queues of its own, so it never touches the parity objects.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class RabbitMQBrokerTests : IDisposable
{
    private const string Scope = "StaffOps.OtelHelper.RabbitMQ";

    private readonly TestDiagnostics _diagnostics = new();
    private readonly RabbitMQSpanSink _spans = new();
    private readonly List<Metric> _metrics = new();
    private readonly TracerProvider? _tracerProvider;
    private readonly MeterProvider? _meterProvider;
    private readonly FailureHelperTests.RecordProvider _records = new();
    private readonly ServiceProvider _logs;
    private readonly FailureChannel _channel;

    public RabbitMQBrokerTests()
    {
        RabbitMQTelemetry.SinkOverride = _diagnostics.Sink;
        ResetGlobalPropagationAttribute.Reset();
        _tracerProvider = Sdk.CreateTracerProviderBuilder().AddSource(Scope, "mx12.broker.app").SetSampler(new AlwaysOnSampler()).AddProcessor(_spans).Build();
        _meterProvider = Sdk.CreateMeterProviderBuilder().AddMeter(Scope).AddInMemoryExporter(_metrics).Build();
        var services = new ServiceCollection();
        services.AddLogging(b => b.AddProvider(_records));
        services.AddSingleton<IOtelHelperDiagnostics>(_diagnostics.Sink);
        _logs = services.BuildServiceProvider();
        _channel = new FailureChannel(_logs);
        RabbitMQTelemetry.ChannelOverride = _channel;
    }

    public void Dispose()
    {
        _tracerProvider?.Dispose();
        _meterProvider?.Dispose();
        _channel.Dispose();
        _logs.Dispose();
        RabbitMQTelemetry.SinkOverride = null;
        RabbitMQTelemetry.ChannelOverride = null;
        NativeSourceGuard.Stop();
    }

    private static Uri BrokerUri()
    {
        var uri = Environment.GetEnvironmentVariable(RabbitMQFactAttribute.Variable);
        Assert.False(string.IsNullOrEmpty(uri), $"{RabbitMQFactAttribute.Variable} is required (PARITY_REQUIRE_RABBITMQ is set)");
        return new Uri(uri!);
    }

    private List<Activity> PackageSpans() => _spans.Of(Scope);

    private static async Task<BasicGetResult> GetAsync(IChannel channel, string queue)
    {
        var deadline = DateTime.UtcNow.AddSeconds(10);
        while (DateTime.UtcNow < deadline)
        {
            if (await channel.BasicGetAsync(queue, autoAck: false) is { } result)
            {
                return result;
            }

            await Task.Delay(20);
        }

        throw new TimeoutException("no delivery within 10 s on " + queue);
    }

    private static string? Header(IDictionary<string, object?>? headers, string key)
        => headers is not null && headers.TryGetValue(key, out var value)
            ? value switch
            {
                byte[] bytes => Encoding.UTF8.GetString(bytes),
                string s => s,
                _ => null,
            }
            : null;

    [RabbitMQFact]
    public async Task Publish_And_Process_Through_A_Real_Broker()
    {
        var uri = BrokerUri();
        var factory = new ConnectionFactory { Uri = uri }.UseOtelHelper();
        await using var connection = await factory.CreateConnectionAsync();
        await using var channel = await connection.CreateOtelHelperChannelAsync();
        var queue = (await channel.QueueDeclareAsync("", durable: false, exclusive: true, autoDelete: true)).QueueName;

        await channel.PublishAsync("", queue, false, new BasicProperties { MessageId = "m-1" }, Encoding.UTF8.GetBytes("secret-payload"));
        var got = await GetAsync(channel, queue);
        await channel.ProcessAsync(RabbitMQDelivery.FromGet(got), async _ => await channel.NackAsync(got.DeliveryTag, false, false),
            new RabbitMQProcessOptions { Queue = queue });

        var spans = PackageSpans();
        Assert.Equal(new[] { "publish amq.default", "process" }, spans.Select(s => s.DisplayName)); // a server-named queue
        Assert.Equal(uri.Host, spans[0].GetTagItem("server.address"));
        Assert.Equal(uri.Port, spans[0].GetTagItem("server.port"));
        Assert.Equal(spans[0].SpanId, spans[1].ParentSpanId);
        Assert.Equal($"00-{spans[0].TraceId.ToHexString()}-{spans[0].SpanId.ToHexString()}-{(byte)spans[0].ActivityTraceFlags:x2}", Header(got.BasicProperties.Headers, "traceparent"));
        Assert.True(spans[1].GetTagItem("messaging.destination.anonymous") is true);
        Assert.Equal(queue, spans[1].GetTagItem("messaging.destination.name")); // MX14 review H1 (SC45/rabbitmq.md:324)
        Assert.Equal("amq.default", spans[0].GetTagItem("messaging.destination.template"));
        Assert.Equal("nack", spans[1].GetTagItem("otelhelper.messaging.settlement"));
        Assert.Equal(ActivityStatusCode.Unset, spans[1].Status);
        var text = string.Join("\n", spans.SelectMany(s => s.TagObjects).Select(t => $"{t.Key}={t.Value}"));
        Assert.DoesNotContain("secret", text); // MQ18: no URI userinfo, vhost or payload
    }

    [RabbitMQFact]
    public async Task Another_Subscriber_Of_The_Native_Publisher_Does_Not_Change_The_Headers_Of_A_Helper_Factory()
    {
        var uri = BrokerUri();
        NativeSourceGuard.Start();
        using var native = new ActivityListener
        {
            ShouldListenTo = s => s.Name == NativeSourceGuard.PublisherSource,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(native);

        // A connection made before UseOtelHelper() keeps its own copy of the tracing options (MQ-D20).
        var factory = new ConnectionFactory { Uri = uri };
        await using var before = await factory.CreateConnectionAsync();
        factory.UseOtelHelper();
        await using var after = await factory.CreateConnectionAsync();

        await using var helperChannel = await after.CreateOtelHelperChannelAsync();
        await using var plainChannel = await before.CreateOtelHelperChannelAsync();
        var queue = (await helperChannel.QueueDeclareAsync("", durable: false, exclusive: true, autoDelete: true)).QueueName;
        var otherQueue = (await plainChannel.QueueDeclareAsync("", durable: false, exclusive: true, autoDelete: true)).QueueName;

        await helperChannel.PublishAsync("", queue, Encoding.UTF8.GetBytes("x"));
        await plainChannel.PublishAsync("", otherQueue, Encoding.UTF8.GetBytes("x"));
        var helperMessage = await GetAsync(helperChannel, queue);
        var plainMessage = await GetAsync(plainChannel, otherQueue);

        var spans = PackageSpans();
        Assert.Equal(2, spans.Count);
        Assert.Equal($"00-{spans[0].TraceId.ToHexString()}-{spans[0].SpanId.ToHexString()}-{(byte)spans[0].ActivityTraceFlags:x2}", Header(helperMessage.BasicProperties.Headers, "traceparent"));

        // Without the no-output propagator the native injector writes its own span over the helper's.
        var plainTraceparent = Header(plainMessage.BasicProperties.Headers, "traceparent");
        Assert.NotNull(plainTraceparent);
        Assert.DoesNotContain(spans[1].SpanId.ToHexString(), plainTraceparent);
        Assert.Contains(spans[1].TraceId.ToHexString(), plainTraceparent);
        Assert.Single(_diagnostics.Lines, l => l.Contains("native spans", StringComparison.Ordinal));
    }

    [RabbitMQFact]
    public async Task A_Confirm_Nack_A_Return_And_A_Closed_Channel_Have_Their_Error_Types()
    {
        var uri = BrokerUri();
        var factory = new ConnectionFactory { Uri = uri }.UseOtelHelper();
        await using var connection = await factory.CreateConnectionAsync();
        await using var channel = await connection.CreateOtelHelperChannelAsync(new CreateChannelOptions(true, true));
        var full = (await channel.QueueDeclareAsync("", durable: false, exclusive: true, autoDelete: true,
            arguments: new Dictionary<string, object?> { ["x-max-length"] = 0, ["x-overflow"] = "reject-publish" })).QueueName;

        await Assert.ThrowsAsync<PublishException>(async () => await channel.PublishAsync("", full, Encoding.UTF8.GetBytes("x")));
        var returned = await Assert.ThrowsAsync<PublishReturnException>(async () =>
            await channel.PublishAsync("", "mx12.no-such-queue." + Guid.NewGuid().ToString("N"), true, new BasicProperties(), Encoding.UTF8.GetBytes("x")));
        Assert.Equal(312, returned.ReplyCode);

        await using var closing = await connection.CreateOtelHelperChannelAsync();
        await closing.CloseAsync();
        await Assert.ThrowsAsync<AlreadyClosedException>(async () => await closing.PublishAsync("", full, Encoding.UTF8.GetBytes("x")));

        var spans = PackageSpans();
        Assert.Equal(new[] { "broker-nack", "no-route", "channel-error" }, spans.Select(s => s.GetTagItem("error.type") as string));
        Assert.All(spans, s => Assert.Equal(ActivityStatusCode.Error, s.Status));
        Assert.Empty(_records.Records());
    }

    [RabbitMQFact]
    public async Task The_Consumer_Decorator_Gives_A_Process_Span_Per_Delivery()
    {
        var uri = BrokerUri();
        var factory = new ConnectionFactory { Uri = uri }.UseOtelHelper();
        await using var connection = await factory.CreateConnectionAsync();
        await using var channel = await connection.CreateOtelHelperChannelAsync();
        var queue = "mx12.consumer." + Guid.NewGuid().ToString("N");
        await channel.QueueDeclareAsync(queue, durable: false, exclusive: true, autoDelete: true);

        var handled = new TaskCompletionSource<Activity?>(TaskCreationOptions.RunContinuationsAsynchronously);
        var inner = new AsyncEventingBasicConsumer(channel);
        inner.ReceivedAsync += async (_, delivery) =>
        {
            await channel.BasicAckAsync(delivery.DeliveryTag, false);
            handled.TrySetResult(Activity.Current);
        };
        await channel.BasicConsumeAsync(queue, false, new OtelHelperAsyncConsumer(inner, queue));
        await channel.PublishAsync("", queue, Encoding.UTF8.GetBytes("x"));

        var current = await handled.Task.WaitAsync(TimeSpan.FromSeconds(10));
        var deadline = DateTime.UtcNow.AddSeconds(5);
        while (PackageSpans().Count < 2 && DateTime.UtcNow < deadline)
        {
            await Task.Delay(20);
        }

        var process = Assert.Single(PackageSpans(), s => s.Kind == ActivityKind.Consumer);
        Assert.Same(process, current);
        Assert.Equal("process " + queue, process.DisplayName);
        Assert.Equal(PackageSpans().Single(s => s.Kind == ActivityKind.Producer).SpanId, process.ParentSpanId);
    }

    [RabbitMQFact]
    public async Task The_Queue_Depth_Gauge_Reads_A_Queue_And_Names_A_Missing_One_Once()
    {
        var uri = BrokerUri();
        var factory = new ConnectionFactory { Uri = uri };
        await using var connection = await factory.CreateConnectionAsync();
        await using var channel = await connection.CreateChannelAsync(new CreateChannelOptions(true, true));
        var queue = (await channel.QueueDeclareAsync("", durable: false, exclusive: true, autoDelete: true)).QueueName;
        for (var i = 0; i < 3; i++)
        {
            await channel.BasicPublishAsync("", queue, Encoding.UTF8.GetBytes("x"));
        }

        var missing = "mx12.missing." + Guid.NewGuid().ToString("N");
        using var gauge = RabbitMQQueueDepth.Register(connection, factory.VirtualHost, new[] { missing, queue });
        var deadline = DateTime.UtcNow.AddSeconds(5);
        var points = gauge.Collect();
        while ((points.Count == 0 || points[0].Value < 3) && DateTime.UtcNow < deadline)
        {
            await Task.Delay(50);
            points = gauge.Collect();
        }

        var point = Assert.Single(points);
        Assert.Equal(3, point.Value);
        gauge.Collect();
        Assert.Single(_diagnostics.Lines, l => l.Contains(missing, StringComparison.Ordinal));
        if (factory.VirtualHost != "/")
        {
            Assert.DoesNotContain(factory.VirtualHost, _diagnostics.Text);
        }
    }
}
