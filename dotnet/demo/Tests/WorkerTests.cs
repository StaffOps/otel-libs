using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using System.Diagnostics;
using System.Net;
using Microsoft.Extensions.Logging;
using StackExchange.Redis;
using StaffOps.OtelLibs.Demo.Messaging;
using StaffOps.OtelLibs.Demo.Worker;

namespace StaffOps.OtelLibs.Demo.Tests;

public class WorkerTests
{
    private static readonly Consumer.Settings ConsumerSettings = new("pod-1", TimeSpan.FromSeconds(2), "demo-redis", 6379);

    [Fact]
    public void Fields_KeepTheFirstValueOfARepeatedName()
    {
        var entry = new StreamEntry("1-0", [new NameValueEntry("a", "1"), new NameValueEntry("a", "2"), new NameValueEntry("b", "3")]);
        Assert.Equal(new Dictionary<string, string> { ["a"] = "1", ["b"] = "3" }, Consumer.Fields(entry));
    }

    [Fact]
    public void StartProcessSpan_UsesTheProducerAsParentAndLinkOutsideOtherSpans()
    {
        using var spans = new SpanCollector();
        var producer = new ActivityContext(ActivityTraceId.CreateRandom(), ActivitySpanId.CreateRandom(), ActivityTraceFlags.Recorded);
        var fields = MessageCarrier.Inject(producer, default);
        var consumer = new Consumer(null!, new RecordingLogger<Consumer>(), ConsumerSettings);

        using var unrelated = DemoTelemetry.Source.StartActivity("unrelated");
        using (var span = consumer.StartProcessSpan("1-0", fields))
        {
            Assert.NotNull(span);
            Assert.Equal(ActivityKind.Consumer, span.Kind);
            Assert.Equal("process demo:dotnet:orders", span.OperationName);
            Assert.Equal(producer.TraceId, span.TraceId);
            Assert.Equal(producer.SpanId, span.ParentSpanId);
            var link = Assert.Single(span.Links);
            Assert.Equal((producer.TraceId, producer.SpanId), (link.Context.TraceId, link.Context.SpanId));
            Assert.Equal("1-0", span.GetTagItem("messaging.message.id"));
            Assert.Equal("demo-workers", span.GetTagItem("messaging.consumer.group.name"));
            Assert.Equal("demo:dotnet:orders", span.GetTagItem("messaging.destination.name"));
            Assert.Equal(6379, span.GetTagItem("server.port"));
        }
    }

    [Fact]
    public void StartProcessSpan_WithoutContextStartsARootWithoutLink()
    {
        using var spans = new SpanCollector();
        var consumer = new Consumer(null!, new RecordingLogger<Consumer>(), ConsumerSettings);
        using var span = consumer.StartProcessSpan("2-0", new Dictionary<string, string>());
        Assert.NotNull(span);
        Assert.Equal(default, span.ParentSpanId);
        Assert.Empty(span.Links);
    }

    [Fact]
    public void ConsumerTags_AreTheMessagingAttributeSet()
    {
        var tags = Consumer.ConsumerTags("3-0", "h", 1).ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal("redis", tags["messaging.system.name"]);
        Assert.Equal("redis", tags["messaging.system"]);
        Assert.Equal("process", tags["messaging.operation.name"]);
        Assert.Equal("process", tags["messaging.operation.type"]);
        Assert.Equal(9, tags.Count);
    }

    [Theory]
    [InlineData(1, HttpStatusCode.Created, null)]
    [InlineData(3, HttpStatusCode.UnprocessableEntity, "422")]
    [InlineData(6, HttpStatusCode.Conflict, "409")]
    [InlineData(9, HttpStatusCode.InternalServerError, "500")]
    public async Task DriveAsync_MarksNon2xxAnswersOnTheRootSpan(long seq, HttpStatusCode status, string? errorType)
    {
        using var spans = new SpanCollector();
        var logger = new RecordingLogger<Driver>();
        var handler = new StubHandler(_ => new HttpResponseMessage(status));
        var driver = new Driver(new HttpClient(handler) { BaseAddress = new Uri("http://api:8080/") }, logger, TimeSpan.FromSeconds(5));

        using (DemoTelemetry.Source.StartActivity("outer"))
        {
            await driver.DriveAsync(seq, CancellationToken.None);
        }

        var drive = spans.Single("demo.drive");
        Assert.Equal(default, drive.ParentSpanId);
        Assert.Equal(ScenarioCycle.At(seq), drive.GetTagItem("demo.scenario"));
        Assert.Equal(new Uri("http://api:8080/orders"), handler.Requests.Single().RequestUri);
        Assert.Contains("\"scenario\":\"" + ScenarioCycle.At(seq) + "\"", handler.Bodies.Single());
        Assert.Empty(drive.Events);
        if (errorType is null)
        {
            Assert.Equal(ActivityStatusCode.Unset, drive.Status);
            Assert.Equal("ok", drive.GetTagItem("demo.outcome"));
            Assert.Empty(logger.Entries);
        }
        else
        {
            Assert.Equal(ActivityStatusCode.Error, drive.Status);
            Assert.Equal(errorType, drive.GetTagItem("error.type"));
            Assert.Equal("error", drive.GetTagItem("demo.outcome"));
            var log = Assert.Single(logger.Entries);
            Assert.Equal((LogLevel.Warning, "order request failed"), (log.Level, log.Message));
            Assert.Equal((int)status, log.Attributes["http.response.status_code"]);
            Assert.Equal(drive.SpanId.ToHexString(), log.SpanId);
        }
    }

    [Fact]
    public async Task DriveAsync_TransportFailureLogsTheDetailNotTheSpan()
    {
        using var spans = new SpanCollector();
        var logger = new RecordingLogger<Driver>();
        var handler = new StubHandler(_ => throw new HttpRequestException("connection refused (api:8080)"));
        var driver = new Driver(new HttpClient(handler) { BaseAddress = new Uri("http://api:8080/") }, logger, TimeSpan.FromSeconds(5));

        await driver.DriveAsync(1, CancellationToken.None);

        var drive = spans.Single("demo.drive");
        Assert.Equal(ActivityStatusCode.Error, drive.Status);
        Assert.Null(drive.StatusDescription);
        Assert.Equal("HttpRequestException", drive.GetTagItem("error.type"));
        Assert.Empty(drive.Events);
        Assert.IsType<HttpRequestException>(Assert.Single(logger.Entries).Exception);
    }

    [Fact]
    public async Task ExecuteAsync_SendsTheFirstRequestImmediatelyAndStopsOnCancel()
    {
        using var spans = new SpanCollector();
        var handler = new StubHandler(_ => new HttpResponseMessage(HttpStatusCode.Created));
        var driver = new Driver(new HttpClient(handler) { BaseAddress = new Uri("http://api:8080/") }, new RecordingLogger<Driver>(), TimeSpan.FromMilliseconds(20));

        await driver.StartAsync(CancellationToken.None);
        for (var i = 0; i < 200 && Orders(handler) < 2; i++)
        {
            await Task.Delay(10);
        }

        await driver.StopAsync(CancellationToken.None);
        Assert.Equal("/health", handler.Requests[0].RequestUri!.AbsolutePath);
        Assert.True(Orders(handler) >= 2);
    }

    [Fact]
    public async Task ExecuteAsync_ASlowDriveNeverDelaysTheNextTick()
    {
        using var release = new SemaphoreSlim(0);
        var handler = new AsyncStubHandler(async (request, count) =>
        {
            if (request.RequestUri!.AbsolutePath == "/orders" && count == 1)
            {
                await release.WaitAsync(); // the first order hangs
            }

            return new HttpResponseMessage(HttpStatusCode.Created);
        });
        var driver = new Driver(new HttpClient(handler) { BaseAddress = new Uri("http://api:8080/") }, new RecordingLogger<Driver>(), TimeSpan.FromMilliseconds(20));

        await driver.StartAsync(CancellationToken.None);
        for (var i = 0; i < 300 && handler.Orders < 4; i++)
        {
            await Task.Delay(10);
        }

        Assert.True(handler.Orders >= 4, $"orders behind a hanging drive: {handler.Orders}");
        release.Release();
        await driver.StopAsync(CancellationToken.None);
    }

    [Fact]
    public async Task StopAsync_AwaitsTheDriveInFlightWithoutCancellingIt()
    {
        using var spans = new SpanCollector();
        using var started = new SemaphoreSlim(0);
        using var release = new SemaphoreSlim(0);
        var cancelled = false;
        var handler = new AsyncStubHandler(async (request, _) =>
        {
            if (request.RequestUri!.AbsolutePath == "/orders")
            {
                started.Release();
                await release.WaitAsync();
            }

            return new HttpResponseMessage(HttpStatusCode.Created);
        }, token => cancelled |= token.IsCancellationRequested);
        var driver = new Driver(new HttpClient(handler) { BaseAddress = new Uri("http://api:8080/") }, new RecordingLogger<Driver>(), TimeSpan.FromHours(1));

        await driver.StartAsync(CancellationToken.None);
        Assert.True(await started.WaitAsync(TimeSpan.FromSeconds(10)));
        var stopping = driver.StopAsync(CancellationToken.None);
        await Task.Delay(50);
        Assert.False(stopping.IsCompleted, "StopAsync returned before the drive in flight ended");
        release.Release();
        await stopping;

        Assert.False(cancelled, "the stop must not cancel the drive in flight");
        var drive = spans.Single("demo.drive");
        Assert.Equal("ok", drive.GetTagItem("demo.outcome"));
        Assert.Equal(ActivityStatusCode.Unset, drive.Status);
    }

    [Fact]
    public async Task ExecuteAsync_AnUnexpectedDriveFailureIsLoggedAndTheDriverGoesOn()
    {
        var logger = new RecordingLogger<Driver>();
        var handler = new AsyncStubHandler((request, count) => request.RequestUri!.AbsolutePath == "/orders"
            ? throw new InvalidOperationException("not a transport error")
            : Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)));
        var driver = new Driver(new HttpClient(handler) { BaseAddress = new Uri("http://api:8080/") }, logger, TimeSpan.FromMilliseconds(20));

        await driver.StartAsync(CancellationToken.None);
        for (var i = 0; i < 300 && handler.Orders < 2; i++)
        {
            await Task.Delay(10);
        }

        await driver.StopAsync(CancellationToken.None);
        Assert.True(handler.Orders >= 2);
        Assert.Contains(logger.Entries, e => e.Message == "drive cycle failed" && e.Exception is InvalidOperationException);
    }

    [Fact]
    public async Task ExecuteAsync_SkipsTicksAtTheInFlightCapWithOneWarning()
    {
        using var hang = new SemaphoreSlim(0);
        var logger = new RecordingLogger<Driver>();
        var handler = new AsyncStubHandler(async (request, _) =>
        {
            if (request.RequestUri!.AbsolutePath == "/orders")
            {
                await hang.WaitAsync();
            }

            return new HttpResponseMessage(HttpStatusCode.Created);
        });
        var driver = new Driver(new HttpClient(handler) { BaseAddress = new Uri("http://api:8080/") }, logger,
            TimeSpan.FromMilliseconds(5), maxInFlight: 2, driveGrace: TimeSpan.FromMilliseconds(50));

        await driver.StartAsync(CancellationToken.None);
        for (var i = 0; i < 300 && !logger.Entries.Any(e => e.Message.StartsWith("drive skipped", StringComparison.Ordinal)); i++)
        {
            await Task.Delay(10);
        }

        await Task.Delay(50); // more ticks at the cap: no second warning within the minute
        Assert.Equal(2, handler.Orders);
        Assert.Single(logger.Entries, e => e.Message == "drive skipped: too many drives in flight");
        var began = DateTime.UtcNow;
        await driver.StopAsync(CancellationToken.None);
        // One final report at stop for the ticks skipped since the warning.
        Assert.Equal(2, logger.Entries.Count(e => e.Message == "drive skipped: too many drives in flight"));
        Assert.True(DateTime.UtcNow - began < TimeSpan.FromSeconds(5), "a hanging drive is awaited at most the grace");
        hang.Release(2);
    }

    [Fact]
    public void ShutdownBudget_FitsThePodGrace()
    {
        // demo.sh sets terminationGracePeriodSeconds: 15 on the app pods (testing/k8s/demo/test_demo_apps.py).
        Assert.Equal(TimeSpan.FromSeconds(8), Driver.DriveGrace);
        Assert.Equal(TimeSpan.FromSeconds(9), Driver.HostShutdownTimeout);
        Assert.True(Driver.DriveGrace < Driver.HostShutdownTimeout);
        Assert.Equal(TimeSpan.FromSeconds(5), DemoHosting.FlushTimeout);
        Assert.True(Driver.DriveGrace + DemoHosting.FlushTimeout < TimeSpan.FromSeconds(15));
        Assert.Equal(32, Driver.MaxInFlight);

        // Messaging leg (MQ-D25 item 5): the steps the worker's two consumers actually run, at most 1.5 s
        // together, stop concurrently with the driver, so they overlap the drive grace.
        Assert.Equal(TimeSpan.FromSeconds(1.5), MessagingShutdown.Budget);
        var workerSteps = new[]
        {
            MessagingShutdown.WorkerKafkaCommit, MessagingShutdown.WorkerKafkaClose, MessagingShutdown.WorkerKafkaAdminClose,
            MessagingShutdown.WorkerRabbitCancel, MessagingShutdown.WorkerRabbitChannelClose, MessagingShutdown.WorkerRabbitConnectionClose,
        };
        Assert.Equal(MessagingShutdown.Worker, TimeSpan.FromTicks(workerSteps.Sum(t => t.Ticks)));
        Assert.True(MessagingShutdown.Worker <= MessagingShutdown.Budget);
        var options = new HostOptions();
        Driver.ConfigureHost(options);
        Assert.True(options.ServicesStopConcurrently);
        Assert.Equal(Driver.HostShutdownTimeout, options.ShutdownTimeout);
        // The consumers' whole stop (the last Consume poll or watermark query, then the steps) runs during the drive grace.
        Assert.Equal(KafkaOrderConsumer.DefaultPollTimeout, MessagingShutdown.WorkerKafkaPoll);
        Assert.Equal(KafkaOrderConsumer.WatermarkTimeout, MessagingShutdown.WorkerKafkaStallCheck);
        Assert.Equal(MessagingShutdown.WorkerKafkaPoll + MessagingShutdown.WorkerKafkaStallCheck + MessagingShutdown.Worker,
            MessagingShutdown.WorkerStop);
        var concurrentStop = Driver.DriveGrace > MessagingShutdown.WorkerStop ? Driver.DriveGrace : MessagingShutdown.WorkerStop;
        Assert.True(concurrentStop < Driver.HostShutdownTimeout);
        // Worst case: the host's whole stop timeout, then the telemetry flush, below the pod grace.
        Assert.True(Driver.HostShutdownTimeout + DemoHosting.FlushTimeout < TimeSpan.FromSeconds(15));
    }

    [Fact]
    public void ShutdownBudget_ApiAndBackendFitThePodGrace()
    {
        // The api's own term (MQ-D25 item 5): the steps it runs, at most 1.5 s, inside the server's stop
        // timeout (8 s, not the host default of 30 s), then the telemetry flush, below the 15 s pod grace.
        var apiSteps = new[]
        {
            MessagingShutdown.ApiKafkaFlush, MessagingShutdown.ApiKafkaClose,
            MessagingShutdown.ApiRabbitChannelClose, MessagingShutdown.ApiRabbitConnectionClose,
        };
        Assert.Equal(MessagingShutdown.Api, TimeSpan.FromTicks(apiSteps.Sum(t => t.Ticks)));
        Assert.True(MessagingShutdown.Api <= MessagingShutdown.Budget);
        Assert.True(MessagingShutdown.ApiKafkaFlushCall < MessagingShutdown.ApiKafkaFlush);
        Assert.Equal(TimeSpan.FromSeconds(8), DemoHosting.ServerShutdownTimeout);
        Assert.True(MessagingShutdown.Api + StaffOps.OtelLibs.Demo.Api.OrderMessaging.DefaultBound <= DemoHosting.ServerShutdownTimeout);
        Assert.True(DemoHosting.ServerShutdownTimeout + DemoHosting.FlushTimeout < TimeSpan.FromSeconds(15));
        // Backend (MG-D10): the MongoDB client close has its own timeout inside the server's stop.
        Assert.True(StaffOps.OtelLibs.Demo.Backend.MongoClientCloser.CloseTimeout < DemoHosting.ServerShutdownTimeout);
    }

    [Fact]
    public async Task WorkerHost_StopsItsServicesConcurrently()
    {
        // Two services whose stop takes 400 ms each: together well under their sum, as the consumers'
        // closes overlap the drive grace.
        var builder = Host.CreateApplicationBuilder();
        builder.Services.Configure<HostOptions>(Driver.ConfigureHost);
        builder.Services.AddHostedService(_ => new SlowStop());
        builder.Services.AddHostedService(_ => new SlowStop());
        using var host = builder.Build();
        await host.StartAsync();
        var watch = System.Diagnostics.Stopwatch.StartNew();
        await host.StopAsync();
        Assert.True(watch.Elapsed < TimeSpan.FromMilliseconds(750), $"stopped in {watch.Elapsed}");
    }

    private sealed class SlowStop : IHostedService
    {
        public Task StartAsync(CancellationToken cancellationToken) => Task.CompletedTask;

        public Task StopAsync(CancellationToken cancellationToken) => Task.Delay(400, CancellationToken.None);
    }

    private sealed class AsyncStubHandler(Func<HttpRequestMessage, int, Task<HttpResponseMessage>> respond, Action<CancellationToken>? onToken = null) : HttpMessageHandler
    {
        private int _orders;

        public int Orders => Volatile.Read(ref _orders);

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            var count = request.RequestUri!.AbsolutePath == "/orders" ? Interlocked.Increment(ref _orders) : 0;
            var response = await respond(request, count);
            onToken?.Invoke(cancellationToken);
            return response;
        }
    }

    private static int Orders(StubHandler handler)
    {
        lock (handler.Requests)
        {
            return handler.Requests.Count(r => r.RequestUri!.AbsolutePath == "/orders");
        }
    }

    [Fact]
    public async Task WaitForApiAsync_PollsHealthUntraced()
    {
        using var spans = new SpanCollector();
        var logger = new RecordingLogger<Driver>();
        var answers = new Queue<Func<HttpResponseMessage>>([
            () => throw new HttpRequestException("refused"),
            () => new HttpResponseMessage(HttpStatusCode.ServiceUnavailable),
            () => new HttpResponseMessage(HttpStatusCode.OK)]);
        var current = new List<(string? Name, bool Recorded, bool Suppressed)>();
        var handler = new StubHandler(_ =>
        {
            current.Add((Activity.Current?.OperationName, Activity.Current?.Recorded ?? false, OpenTelemetry.Sdk.SuppressInstrumentation));
            return answers.Dequeue()();
        });
        var driver = new Driver(new HttpClient(handler) { BaseAddress = new Uri("http://api:8080/") }, logger,
            TimeSpan.FromSeconds(5), TimeSpan.FromMilliseconds(5));

        await driver.WaitForApiAsync(CancellationToken.None);

        Assert.Equal(3, handler.Requests.Count);
        Assert.All(handler.Requests, r => Assert.Equal("/health", r.RequestUri!.AbsolutePath));
        Assert.All(current, c => Assert.Equal(("otel-libs-demo.quiet", false, true), c));
        Assert.Equal(["waiting for api", "api ready"], logger.Entries.Select(e => e.Message));
        Assert.Empty(spans.Started);
    }

    [Fact]
    public async Task WaitForApiAsync_ReadyAtOnceLogsNothing()
    {
        var logger = new RecordingLogger<Driver>();
        var driver = new Driver(new HttpClient(new StubHandler(_ => new HttpResponseMessage(HttpStatusCode.OK))) { BaseAddress = new Uri("http://api:8080/") },
            logger, TimeSpan.FromSeconds(5));
        await driver.WaitForApiAsync(CancellationToken.None);
        Assert.Empty(logger.Entries);
    }

    private sealed class StubHandler(Func<HttpRequestMessage, HttpResponseMessage> respond) : HttpMessageHandler
    {
        public List<HttpRequestMessage> Requests { get; } = [];
        public List<string> Bodies { get; } = [];

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            lock (Requests)
            {
                Requests.Add(request);
            }

            Bodies.Add(request.Content is null ? "" : await request.Content.ReadAsStringAsync(cancellationToken));
            return respond(request);
        }
    }
}
