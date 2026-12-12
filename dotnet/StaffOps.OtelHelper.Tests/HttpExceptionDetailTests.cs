using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Text;
using Grpc.AspNetCore.Server.Model;
using Grpc.Core;
using Grpc.Net.Client;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Server.Kestrel.Core;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using OpenTelemetry;
using OpenTelemetry.Instrumentation.AspNetCore;
using OpenTelemetry.Instrumentation.Http;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Tasks C20 and C21 (contract design D15, amendment of 2026-11-19; ADR-014 decision 4; .NET design
/// D-NET18): ASP.NET Core SERVER spans keep a type-only <c>exception</c> event and no description, and a
/// failed one writes one correlated ERROR record (category <c>StaffOps.OtelHelper.Failure</c>), sampled or
/// not, none for a cancellation; HttpClient and gRPC CLIENT spans keep a type-only event and no
/// description and write no record; a Grpc.AspNetCore handler exception never reaches ASP.NET Core, so the
/// helper writes no record for it (the framework's own log stands in).
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class HttpExceptionDetailTests : IDisposable
{
    private const string Secret = "secret-run-token-7f3a";

    public HttpExceptionDetailTests() => Clear();

    public void Dispose() => Clear();

    private static void Clear()
    {
        Environment.SetEnvironmentVariable(GrpcServerTracingCheck.GrpcInstrumentationKey, null);
        Environment.SetEnvironmentVariable("OTEL_EXPORTER_OTLP_ENDPOINT", null);
    }

    // ── harness ─────────────────────────────────────────────────────────

    private sealed class Capture : BaseProcessor<Activity>
    {
        private readonly List<Activity> _ended = new();

        public override void OnEnd(Activity data)
        {
            lock (_ended)
            {
                _ended.Add(data);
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

    private sealed class Web : IAsyncDisposable
    {
        public required WebApplication App { get; init; }

        public required Capture Spans { get; init; }

        public required FailureHelperTests.RecordProvider Logs { get; init; }

        public int Port => new Uri(App.Urls.First()).Port;

        public List<Activity> ServerSpans() => Spans.Ended()
            .Where(a => a.Kind == ActivityKind.Server && Equals(a.GetTagItem("server.port"), Port))
            .ToList();

        public async ValueTask DisposeAsync()
        {
            await App.StopAsync();
            await App.DisposeAsync();
        }
    }

    private sealed class ThrowingGrpcService
    {
    }

    private sealed class ThrowingGrpcMethods : IServiceMethodProvider<ThrowingGrpcService>
    {
        private static readonly Marshaller<byte[]> Raw = Marshallers.Create(static b => b, static b => b);

        public static readonly Method<byte[], byte[]> Throw = new(MethodType.Unary, "c21.v1.Echo", "Throw", Raw, Raw);
        public static readonly Method<byte[], byte[]> Internal = new(MethodType.Unary, "c21.v1.Echo", "Internal", Raw, Raw);

        public void OnServiceMethodDiscovery(ServiceMethodProviderContext<ThrowingGrpcService> context)
        {
            context.AddUnaryMethod(Throw, Array.Empty<object>(), (_, _, _) => throw new InvalidOperationException(Secret));
            context.AddUnaryMethod(Internal, Array.Empty<object>(),
                (_, _, _) => throw new RpcException(new Grpc.Core.Status(Grpc.Core.StatusCode.Internal, Secret)));
        }
    }

    private static async Task<Web> StartAsync(Action<WebApplication> map, bool grpc = false,
        Action<IServiceCollection>? before = null, Action<IServiceCollection>? after = null)
    {
        var capture = new Capture();
        var logs = new FailureHelperTests.RecordProvider();
        var builder = WebApplication.CreateBuilder();
        builder.Logging.ClearProviders();
        builder.Logging.AddProvider(logs);
        builder.WebHost.ConfigureKestrel(k => k.Listen(IPAddress.Loopback, 0, o => o.Protocols = grpc ? HttpProtocols.Http2 : HttpProtocols.Http1));
        builder.Services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        before?.Invoke(builder.Services);
        builder.Services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "c20-web";
            o.PrometheusMetricsPort = 0;
        });
        builder.Services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(capture));
        after?.Invoke(builder.Services);
        if (grpc)
        {
            builder.Services.AddGrpc();
            builder.Services.AddSingleton<IServiceMethodProvider<ThrowingGrpcService>, ThrowingGrpcMethods>();
        }

        var app = builder.Build();
        if (grpc)
        {
            app.MapGrpcService<ThrowingGrpcService>();
        }

        map(app);
        await app.StartAsync();
        return new Web { App = app, Spans = capture, Logs = logs };
    }

    /// <summary>One HTTP/1.1 GET over a socket (HttpClient would add a CLIENT span), with extra headers.</summary>
    private static async Task<int> GetAsync(int port, string target, string? traceparent = null)
    {
        using var client = new TcpClient();
        await client.ConnectAsync(IPAddress.Loopback, port);
        var stream = client.GetStream();
        var request = $"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n"
            + (traceparent is null ? string.Empty : $"traceparent: {traceparent}\r\n") + "\r\n";
        await stream.WriteAsync(Encoding.ASCII.GetBytes(request));
        using var reader = new StreamReader(stream, Encoding.ASCII);
        var status = (await reader.ReadLineAsync())!.Split(' ')[1];
        try
        {
            await reader.ReadToEndAsync();
        }
        catch (IOException)
        {
            // A request aborted after the response started resets the connection.
        }

        return int.Parse(status, System.Globalization.CultureInfo.InvariantCulture);
    }

    private static async Task<T> Settled<T>(Func<T> read, Func<T, bool> done)
    {
        var watch = Stopwatch.StartNew();
        var value = read();
        while (!done(value) && watch.ElapsedMilliseconds < 3000)
        {
            await Task.Delay(10);
            value = read();
        }

        await Task.Delay(50);
        return read();
    }

    private static void AssertNoDetail(Activity span)
    {
        Assert.Null(span.StatusDescription);
        Assert.All(span.Events, e =>
        {
            Assert.Equal("exception", e.Name);
            Assert.Equal(new[] { "exception.type" }, e.Tags.Select(t => t.Key).ToArray());
        });
        Assert.DoesNotContain(span.TagObjects, t => t.Value?.ToString()?.Contains(Secret, StringComparison.Ordinal) == true);
    }

    private sealed class BoomException : Exception
    {
        public BoomException(string message)
            : base(message)
        {
        }
    }

    // ── ASP.NET Core SERVER spans (C20) ─────────────────────────────────

    [Fact]
    public async Task An_Escaped_Exception_Gives_A_Type_Only_Event_No_Description_And_One_Record()
    {
        await using var web = await StartAsync(app => app.MapGet("/boom/{id}", (string id) => { throw new InvalidOperationException(Secret); }));
        Assert.Equal(500, await GetAsync(web.Port, "/boom/7"));
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        var records = await Settled(() => web.Logs.Records(), r => r.Count == 1);

        Assert.Equal(ActivityStatusCode.Error, server.Status);
        Assert.Equal("500", server.GetTagItem("error.type")); // contract A42
        AssertNoDetail(server);
        var e = Assert.Single(server.Events);
        Assert.Equal("System.InvalidOperationException", e.Tags.Single().Value);

        var record = Assert.Single(records);
        Assert.Equal(LogLevel.Error, record.Level);
        Assert.Equal(Secret, record.Message);
        Assert.Equal(Secret, record.Attr("exception.message"));
        Assert.Equal("System.InvalidOperationException", record.Attr("exception.type"));
        Assert.Contains("InvalidOperationException", record.Attr("exception.stacktrace"));
        Assert.Equal("500", record.Attr("error.type"));
        Assert.Equal("GET", record.Attr("http.request.method"));
        Assert.Equal("/boom/{id}", record.Attr("http.route"));
        Assert.Equal(500, record.Attributes["http.response.status_code"]);
        Assert.Equal(server.TraceId.ToHexString(), record.Attr("trace_id"));
        Assert.Equal(server.SpanId.ToHexString(), record.Attr("span_id"));
        Assert.DoesNotContain(record.Attributes.Keys, k => k.StartsWith("url.", StringComparison.Ordinal));
    }

    [Fact]
    public async Task An_Unsampled_Request_Still_Writes_The_Record_In_Its_Trace()
    {
        await using var web = await StartAsync(app => app.MapGet("/boom", () => { throw new InvalidOperationException(Secret); }));
        var trace = ActivityTraceId.CreateRandom();
        Assert.Equal(500, await GetAsync(web.Port, "/boom", $"00-{trace.ToHexString()}-{ActivitySpanId.CreateRandom().ToHexString()}-00"));
        var record = Assert.Single(await Settled(() => web.Logs.Records(), r => r.Count == 1));

        Assert.Empty(web.ServerSpans());
        Assert.Equal(trace.ToHexString(), record.Attr("trace_id"));
        Assert.Equal("00", record.Attr(DbExceptionLog.TraceFlagsKey));
        Assert.Equal("500", record.Attr("error.type"));
        Assert.Equal(Secret, record.Message);
        Assert.Equal("GET", record.Attr("http.request.method"));
        Assert.Equal("/boom", record.Attr("http.route"));
    }

    [Fact]
    public async Task An_Exception_Handler_Answering_4xx_Writes_No_Record()
    {
        await using var web = await StartAsync(app =>
        {
            app.UseExceptionHandler(new ExceptionHandlerOptions
            {
                ExceptionHandler = ctx =>
                {
                    ctx.Response.StatusCode = 400;
                    return Task.CompletedTask;
                },
            });
            app.MapGet("/bad", () => { throw new ArgumentException(Secret); });
        });
        Assert.Equal(400, await GetAsync(web.Port, "/bad"));
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        AssertNoDetail(server);
        Assert.Empty(web.Logs.Records());
    }

    [Fact]
    public async Task An_Exception_Handler_Answering_500_Writes_One_Record()
    {
        await using var web = await StartAsync(app =>
        {
            app.UseExceptionHandler(new ExceptionHandlerOptions { ExceptionHandler = _ => Task.CompletedTask });
            app.MapGet("/handled", () => { throw new BoomException(Secret); });
        });
        Assert.Equal(500, await GetAsync(web.Port, "/handled"));
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        var record = Assert.Single(await Settled(() => web.Logs.Records(), r => r.Count == 1));
        AssertNoDetail(server);
        Assert.Equal("500", record.Attr("error.type"));
        Assert.Equal(typeof(BoomException).FullName, record.Attr("exception.type"));
        Assert.Equal(server.SpanId.ToHexString(), record.Attr("span_id"));
    }

    [Fact]
    public async Task A_Cancellation_Keeps_Its_Type_Only_Event_And_Writes_No_Record()
    {
        await using var web = await StartAsync(app => app.MapGet("/cancel", () => { throw new OperationCanceledException(Secret); }));
        await GetAsync(web.Port, "/cancel");
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        AssertNoDetail(server);
        Assert.Equal("System.OperationCanceledException", Assert.Single(server.Events).Tags.Single().Value);
        Assert.Empty(web.Logs.Records());
    }

    [Fact]
    public async Task A_5xx_Without_An_Exception_Writes_No_Record()
    {
        await using var web = await StartAsync(app => app.MapGet("/five", () => Results.StatusCode(503)));
        Assert.Equal(503, await GetAsync(web.Port, "/five"));
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        Assert.Equal(ActivityStatusCode.Error, server.Status);
        Assert.Empty(server.Events);
        Assert.Empty(web.Logs.Records());
    }

    [Fact]
    public async Task An_Exception_After_A_2xx_Response_Started_Keeps_That_Status_And_Gets_Its_Type()
    {
        await using var web = await StartAsync(app => app.MapGet("/late", async (HttpContext ctx) =>
        {
            await ctx.Response.WriteAsync("partial");
            await ctx.Response.Body.FlushAsync();
            throw new BoomException(Secret);
        }));
        Assert.Equal(200, await GetAsync(web.Port, "/late"));
        var record = Assert.Single(await Settled(() => web.Logs.Records(), r => r.Count == 1));
        Assert.Equal(typeof(BoomException).FullName, record.Attr("error.type"));
        Assert.Equal(200, record.Attributes["http.response.status_code"]);
    }

    [Fact]
    public async Task The_Error_Type_Override_Names_The_Record_And_The_Event()
    {
        await using var web = await StartAsync(app => app.MapGet("/override", () =>
        {
            var e = new InvalidOperationException(Secret);
            e.Data[Failures.ErrorTypeKey] = "OrderRejectedError";
            throw e;
        }));
        await GetAsync(web.Port, "/override");
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        var record = Assert.Single(await Settled(() => web.Logs.Records(), r => r.Count == 1));
        Assert.Equal("OrderRejectedError", record.Attr("exception.type"));
        Assert.Equal("500", record.Attr("error.type"));
        Assert.Equal("OrderRejectedError", Assert.Single(server.Events).Tags.Single().Value);
    }

    [Fact]
    public async Task An_Application_Turning_RecordException_Back_On_Still_Gets_No_Detail_And_One_Record()
    {
        await using var web = await StartAsync(app => app.MapGet("/boom", () => { throw new InvalidOperationException(Secret); }),
            after: s => s.Configure<AspNetCoreTraceInstrumentationOptions>(o => o.RecordException = true));
        await GetAsync(web.Port, "/boom");
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        AssertNoDetail(server);
        Assert.Single(server.Events);
        Assert.Single(await Settled(() => web.Logs.Records(), r => r.Count == 1));
    }

    [Fact]
    public async Task Two_Hosts_In_One_Process_Each_Record_Only_Their_Own_Requests()
    {
        await using var a = await StartAsync(app => app.MapGet("/ok", () => "ok"));
        await using var b = await StartAsync(app => app.MapGet("/boom", () => { throw new InvalidOperationException(Secret); }));
        Assert.Equal(500, await GetAsync(b.Port, "/boom"));
        var server = Assert.Single(await Settled(b.ServerSpans, s => s.Count == 1));
        var record = Assert.Single(await Settled(() => b.Logs.Records(), r => r.Count == 1));
        Assert.Equal(server.SpanId.ToHexString(), record.Attr("span_id"));
        Assert.Single(server.Events);
        Assert.Empty(a.Logs.Records());
    }

    [Fact]
    public async Task A_Middleware_Child_Activity_Does_Not_Hide_The_Server_Span()
    {
        using var source = new ActivitySource("c20-middleware");
        await using var web = await StartAsync(app =>
        {
            app.Use(async (ctx, next) =>
            {
                using var child = source.StartActivity("mw");
                await next(ctx);
            });
            app.UseDeveloperExceptionPage();
            app.MapGet("/boom", () => { throw new InvalidOperationException(Secret); });
        }, after: s => s.ConfigureOpenTelemetryTracerProvider(b => b.AddSource("c20-middleware")));
        Assert.Equal(500, await GetAsync(web.Port, "/boom"));
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        var record = Assert.Single(await Settled(() => web.Logs.Records(), r => r.Count == 1));
        Assert.Equal(server.SpanId.ToHexString(), record.Attr("span_id"));
        Assert.Single(server.Events);
        Assert.DoesNotContain(web.Spans.Ended(), s => s.DisplayName == "mw" && s.Events.Any());
    }

    [Fact]
    public async Task Kestrel_Writes_Its_Own_Correlated_Error_Log_Documented_Not_Removed()
    {
        await using var web = await StartAsync(app => app.MapGet("/boom", () => { throw new InvalidOperationException(Secret); }));
        await GetAsync(web.Port, "/boom");
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        await Settled(() => web.Logs.Records(), r => r.Count == 1);
        Assert.Contains(web.Logs.Records("Microsoft.AspNetCore.Server.Kestrel"), r => r.Level == LogLevel.Error);
        Assert.Equal(ActivityStatusCode.Error, server.Status);
    }

    // ── gRPC (C21) ──────────────────────────────────────────────────────

    private static async Task<Grpc.Core.StatusCode> CallAsync(Web web, Method<byte[], byte[]> method)
    {
        using var channel = GrpcChannel.ForAddress($"http://127.0.0.1:{web.Port}");
        try
        {
            await channel.CreateCallInvoker().AsyncUnaryCall(method, null, default, Array.Empty<byte>()).ResponseAsync;
            return Grpc.Core.StatusCode.OK;
        }
        catch (RpcException e)
        {
            return e.StatusCode;
        }
    }

    [Fact]
    public async Task A_Grpc_Handler_Exception_Never_Reaches_AspNetCore_So_No_Helper_Record_And_No_Detail()
    {
        Environment.SetEnvironmentVariable(GrpcServerTracingCheck.GrpcInstrumentationKey, "true");
        await using var web = await StartAsync(_ => { }, grpc: true);
        Assert.Equal(Grpc.Core.StatusCode.Unknown, await CallAsync(web, ThrowingGrpcMethods.Throw));
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        var client = Assert.Single(web.Spans.Ended(), a => a.Kind == ActivityKind.Client && a.TraceId == server.TraceId);

        Assert.Equal(ActivityStatusCode.Error, server.Status);
        Assert.Equal("UNKNOWN", server.GetTagItem("error.type"));
        Assert.Empty(server.Events);
        AssertNoDetail(server);
        Assert.Equal(ActivityStatusCode.Error, client.Status);
        AssertNoDetail(client);
        Assert.Empty(web.Logs.Records());

        // The framework's own correlated ERROR log carries the detail (documented, D-NET18).
        Assert.Contains(web.Logs.Records("Grpc.AspNetCore.Server.ServerCallHandler"), r => r.Level == LogLevel.Error);
    }

    [Fact]
    public async Task A_Grpc_Status_Message_Never_Reaches_The_Client_Or_Server_Description()
    {
        Environment.SetEnvironmentVariable(GrpcServerTracingCheck.GrpcInstrumentationKey, "true");
        await using var web = await StartAsync(_ => { }, grpc: true);
        Assert.Equal(Grpc.Core.StatusCode.Internal, await CallAsync(web, ThrowingGrpcMethods.Internal));
        var server = Assert.Single(await Settled(web.ServerSpans, s => s.Count == 1));
        var client = Assert.Single(web.Spans.Ended(), a => a.Kind == ActivityKind.Client && a.TraceId == server.TraceId);
        Assert.Equal("INTERNAL", client.GetTagItem("error.type"));
        AssertNoDetail(client);
        AssertNoDetail(server);
        Assert.Empty(web.Logs.Records());
    }

    // ── HttpClient CLIENT spans (C20) ───────────────────────────────────

    [Theory]
    [InlineData("enricher-before")]
    [InlineData("enricher-after")]
    [InlineData("record-exception-on")]
    public async Task An_HttpClient_Failure_Gives_One_Type_Only_Event_And_No_Record(string variant)
    {
        var capture = new Capture();
        var logs = new FailureHelperTests.RecordProvider();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddLogging(b => b.AddProvider(logs));
        void Enricher() => services.Configure<HttpClientTraceInstrumentationOptions>(o => o.EnrichWithException = (a, _) => a.SetTag("app.enriched", true));
        if (variant == "enricher-before")
        {
            Enricher();
        }

        services.AddOtelHelper(o => { TestDiagnostics.Identified(o); o.ServiceName = "c20-client"; o.PrometheusMetricsPort = 0; });
        if (variant == "enricher-after")
        {
            Enricher();
        }

        if (variant == "record-exception-on")
        {
            services.Configure<HttpClientTraceInstrumentationOptions>(o => o.RecordException = true);
        }

        services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(capture));
        using var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();

        var port = TestPorts.FreeTcpPort();
        using (var http = new HttpClient())
        {
            await Assert.ThrowsAsync<HttpRequestException>(() => http.GetAsync($"http://127.0.0.1:{port}/x?{Secret}"));
        }

        var client = Assert.Single(await Settled(() => capture.Ended().Where(a => a.Kind == ActivityKind.Client && Equals(a.GetTagItem("server.port"), port)).ToList(), c => c.Count == 1));
        Assert.Equal(ActivityStatusCode.Error, client.Status);
        Assert.Null(client.StatusDescription);
        var e = Assert.Single(client.Events);
        Assert.Equal("exception", e.Name);
        Assert.Equal("System.Net.Http.HttpRequestException", Assert.Single(e.Tags).Value);
        Assert.Equal(variant != "record-exception-on" ? true : null, client.GetTagItem("app.enriched"));
        Assert.Empty(logs.Records());
    }

    // ── units: the sanitizer backstop and the observer ──────────────────

    private static Activity Started(ActivitySource source, string operation, ActivityKind kind)
    {
        var activity = source.StartActivity(operation, kind)!;
        Assert.NotNull(activity);
        return activity;
    }

    private static ActivityEvent Detailed(string message) => new("exception", tags: new ActivityTagsCollection
    {
        { "exception.type", "System.InvalidOperationException" },
        { "exception.message", message },
        { "exception.stacktrace", "System.InvalidOperationException: " + message },
    });

    private static ActivityListener Listen(ActivitySource source)
    {
        var listener = new ActivityListener
        {
            ShouldListenTo = s => ReferenceEquals(s, source),
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        return listener;
    }

    [Theory]
    [InlineData(HttpExceptionDetail.HttpClientOperation, ActivityKind.Client)]
    [InlineData(HttpExceptionDetail.GrpcClientOperation, ActivityKind.Client)]
    [InlineData(HttpExceptionDetail.ServerOperation, ActivityKind.Server)]
    public void The_Backstop_Clears_Descriptions_And_Rewrites_Detailed_Events(string operation, ActivityKind kind)
    {
        using var source = new ActivitySource("c20-unit");
        using var listener = Listen(source);
        var logs = new FailureHelperTests.RecordProvider();
        using var activity = Started(source, operation, kind);
        activity.SetStatus(ActivityStatusCode.Error, "Task Canceled " + Secret);
        activity.AddEvent(Detailed(Secret));
        activity.SetTag("http.response.status_code", 500);

        Assert.Equal(DbExceptionEvents.Outcome.Rewritten, HttpExceptionDetail.Apply(activity, DbExceptionEvents.ActivityEventsField, () => logs.CreateLogger(FailureLog.Category)));
        Assert.Equal(DbExceptionEvents.Outcome.None, HttpExceptionDetail.Apply(activity, DbExceptionEvents.ActivityEventsField, () => logs.CreateLogger(FailureLog.Category)));

        AssertNoDetail(activity);
        Assert.Equal(ActivityStatusCode.Error, activity.Status);
        var records = logs.Records();
        if (kind == ActivityKind.Server)
        {
            var record = Assert.Single(records);
            Assert.Equal(Secret, record.Message);
            Assert.Equal(activity.SpanId.ToHexString(), record.Attr("span_id"));
            Assert.Equal(500, record.Attributes["http.response.status_code"]);
        }
        else
        {
            Assert.Empty(records);
        }
    }

    [Fact]
    public void The_Backstop_Writes_No_Record_For_A_Recorded_Or_Successful_Server_Span_Or_Without_A_Logger()
    {
        using var source = new ActivitySource("c20-unit-2");
        using var listener = Listen(source);
        var logs = new FailureHelperTests.RecordProvider();

        using var recorded = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        recorded.SetStatus(ActivityStatusCode.Error);
        recorded.SetCustomProperty(ServerFailures.RecordedKey, true);
        recorded.AddEvent(Detailed(Secret));
        HttpExceptionDetail.Apply(recorded, DbExceptionEvents.ActivityEventsField, () => logs.CreateLogger(FailureLog.Category));

        using var ok = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        ok.SetTag("http.response.status_code", 200);
        ok.AddEvent(Detailed(Secret));
        HttpExceptionDetail.Apply(ok, DbExceptionEvents.ActivityEventsField, () => logs.CreateLogger(FailureLog.Category));

        using var noLogger = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        noLogger.SetStatus(ActivityStatusCode.Error);
        noLogger.AddEvent(Detailed(Secret));
        HttpExceptionDetail.Apply(noLogger, DbExceptionEvents.ActivityEventsField, () => null);

        using var unsupported = Started(source, HttpExceptionDetail.HttpClientOperation, ActivityKind.Client);
        unsupported.AddEvent(Detailed(Secret));
        Assert.Equal(DbExceptionEvents.Outcome.Unsupported, HttpExceptionDetail.Apply(unsupported, null, () => null));

        AssertNoDetail(recorded);
        AssertNoDetail(ok);
        AssertNoDetail(noLogger);
        Assert.Empty(logs.Records());
        Assert.True(HttpExceptionDetail.Applies(recorded));
        using var other = Started(source, "orders.place", ActivityKind.Internal);
        Assert.False(HttpExceptionDetail.Applies(other));
    }

    [Fact]
    public void The_Sanitizing_Processor_Reports_An_Unsupported_Runtime_Once()
    {
        using var source = new ActivitySource("c20-unit-3");
        using var listener = Listen(source);
        var diagnostics = new TestDiagnostics();
        var processor = new SanitizingProcessor(diagnostics.Sink) { EventsField = null };
        for (var i = 0; i < 2; i++)
        {
            using var activity = Started(source, HttpExceptionDetail.HttpClientOperation, ActivityKind.Client);
            activity.AddEvent(Detailed(Secret));
            activity.Stop();
            processor.OnEnd(activity);
        }

        Assert.Single(diagnostics.Lines, l => l.Contains("HTTP or gRPC exception event", StringComparison.Ordinal));
    }

    [Fact]
    public void The_Observer_Reads_Payloads_Methods_And_Names()
    {
        var e = new InvalidOperationException();
        var context = new DefaultHttpContext();
        Assert.Equal((context, e), ServerFailures.Payload(new { httpContext = context, exception = e }));
        Assert.Equal((null, null), ServerFailures.Payload(new { other = 1 }));
        Assert.Equal((null, null), ServerFailures.Payload(null));

        var known = ServerFailures.KnownMethods(null, 8);
        context.Request.Method = "PURGE";
        Assert.Equal("_OTHER", ServerFailures.Method(context, known));
        context.Request.Method = "patch";
        Assert.Equal("PATCH", ServerFailures.Method(context, known));
        context.Request.Method = "QUERY";
        Assert.Equal("QUERY", ServerFailures.Method(context, known));
        Assert.Equal("_OTHER", ServerFailures.Method(context, ServerFailures.KnownMethods(null, 9)));
        Assert.Null(ServerFailures.Method(null, known));

        // OTEL_INSTRUMENTATION_HTTP_KNOWN_METHODS replaces the list, as upstream (entries as written).
        var custom = ServerFailures.KnownMethods("Purge,,GET", 8);
        context.Request.Method = "PURGE";
        Assert.Equal("Purge", ServerFailures.Method(context, custom));
        context.Request.Method = "POST";
        Assert.Equal("_OTHER", ServerFailures.Method(context, custom));
        Assert.Equal(10, ServerFailures.KnownMethods(",", 8).Count);

        Assert.True(ServerFailures.IsEnabled(ServerFailures.HostingUnhandled));
        Assert.True(ServerFailures.IsEnabled(ServerFailures.HostingStop));
        Assert.False(ServerFailures.IsEnabled("Microsoft.AspNetCore.Hosting.HttpRequestIn"));
        Assert.False(ServerFailures.IsEnabled("Microsoft.AspNetCore.Hosting.HttpRequestIn.Start"));
    }

    private static ServerFailures Observer(FailureChannel channel, DiagnosticListener? listener = null, bool recordException = false)
        => new(channel, listener, () => recordException, ServerFailures.KnownMethods(null, 8));

    [Fact]
    public void The_Observer_Ignores_Non_Server_Activities_And_Stops_Without_State()
    {
        using var source = new ActivitySource("c20-unit-4");
        using var listener = Listen(source);
        using var services = new ServiceCollection().BuildServiceProvider();
        using var channel = new FailureChannel(services);
        using var observer = Observer(channel);
        using var client = Started(source, "x", ActivityKind.Client);
        observer.OnException(client, escaped: true, new InvalidOperationException());
        observer.OnException(null, escaped: true, new InvalidOperationException());
        observer.OnStop(client, null);
        observer.OnStop(null, null);
        Assert.Empty(client.Events);
    }

    [Fact]
    public void The_Observer_Subscribes_Only_To_Its_Own_AspNetCore_Listener()
    {
        using var services = new ServiceCollection().BuildServiceProvider();
        using var channel = new FailureChannel(services);
        using var none = Observer(channel);
        Assert.False(none.Start());
        using var other = new DiagnosticListener("Not.AspNetCore");
        using var wrongName = Observer(channel, other);
        Assert.False(wrongName.Start());

        using var own = new DiagnosticListener(ServerFailures.ListenerName);
        var observer = Observer(channel, own);
        Assert.True(observer.Start());
        Assert.True(observer.Start());
        Assert.True(own.IsEnabled(ServerFailures.HostingStop));
        Assert.False(own.IsEnabled("Microsoft.AspNetCore.Hosting.HttpRequestIn"));
        observer.Dispose();
        Assert.False(own.IsEnabled(ServerFailures.HostingStop));
        Assert.False(observer.Start());
        observer.Dispose();
    }

    [Fact]
    public void A_Server_Without_The_Listener_Warns_Once()
    {
        var diagnostics = new TestDiagnostics();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        using var provider = services.BuildServiceProvider();
        using var channel = new FailureChannel(provider);
        using var withServer = new ServerFailures(channel, null, () => false, ServerFailures.KnownMethods(null, 8), hasServer: true);
        Assert.False(withServer.Start());
        Assert.False(withServer.Start());
        Assert.Single(diagnostics.Lines, l => l.Contains("no Microsoft.AspNetCore DiagnosticListener", StringComparison.Ordinal));

        var quiet = new TestDiagnostics();
        var services2 = new ServiceCollection();
        services2.AddSingleton<IOtelHelperDiagnostics>(quiet.Sink);
        using var provider2 = services2.BuildServiceProvider();
        using var channel2 = new FailureChannel(provider2);
        using var noServer = new ServerFailures(channel2, provider2);
        Assert.False(noServer.Start());
        Assert.Empty(quiet.Lines);
    }

    [Fact]
    public async Task An_HttpClient_Timeout_Gives_At_Most_One_Type_Only_Event()
    {
        var capture = new Capture();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddLogging();
        services.AddOtelHelper(o => { TestDiagnostics.Identified(o); o.ServiceName = "c20-timeout"; o.PrometheusMetricsPort = 0; });
        services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(capture));
        using var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();

        // A listener that accepts and never answers: the client times out.
        var silent = new TcpListener(IPAddress.Loopback, 0);
        silent.Start();
        var port = ((IPEndPoint)silent.LocalEndpoint).Port;
        try
        {
            using var http = new HttpClient { Timeout = TimeSpan.FromMilliseconds(300) };
            await Assert.ThrowsAsync<TaskCanceledException>(() => http.GetAsync($"http://127.0.0.1:{port}/slow"));
        }
        finally
        {
            silent.Stop();
        }

        var client = Assert.Single(await Settled(() => capture.Ended().Where(a => a.Kind == ActivityKind.Client && Equals(a.GetTagItem("server.port"), port)).ToList(), c => c.Count == 1));
        Assert.True(client.Events.Count() <= 1, "events: " + string.Join(";", client.Events.Select(e => string.Join(",", e.Tags.Select(t => t.Key + "=" + t.Value)))));
        AssertNoDetail(client);
    }

    [Fact]
    public void The_Client_Event_Names_The_Thrown_Type_And_Defers_To_An_Existing_Event()
    {
        using var source = new ActivitySource("c20-unit-9");
        using var listener = Listen(source);
        using var client = Started(source, HttpExceptionDetail.HttpClientOperation, ActivityKind.Client);
        var timeout = new TaskCanceledException("t", new TimeoutException());
        ServerFailures.AddClientTypeOnlyEvent(client, timeout);
        ServerFailures.AddClientTypeOnlyEvent(client, timeout);
        Assert.Equal("System.Threading.Tasks.TaskCanceledException", Assert.Single(Assert.Single(client.Events).Tags).Value);
    }

    [Fact]
    public void A_Cancellation_First_Does_Not_Hide_A_Later_Failure()
    {
        using var source = new ActivitySource("c20-unit-5");
        using var listener = Listen(source);
        var logs = new FailureHelperTests.RecordProvider();
        var services = new ServiceCollection();
        services.AddLogging(b => b.AddProvider(logs));
        using var provider = services.BuildServiceProvider();
        using var channel = new FailureChannel(provider);
        using var observer = Observer(channel);

        using var server = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        observer.OnException(server, escaped: false, new OperationCanceledException());
        observer.OnException(server, escaped: true, new BoomException(Secret));
        observer.OnStop(server, new DefaultHttpContext());
        var record = Assert.Single(logs.Records());
        Assert.Equal(typeof(BoomException).FullName, record.Attr("exception.type"));
        Assert.Equal(2, server.Events.Count());

        using var onlyCancelled = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        observer.OnException(onlyCancelled, escaped: true, new OperationCanceledException());
        observer.OnStop(onlyCancelled, new DefaultHttpContext());
        Assert.Single(logs.Records());
    }

    [Fact]
    public void Without_A_Context_The_Record_Takes_The_Status_From_The_Span_Or_Omits_It()
    {
        using var source = new ActivitySource("c20-unit-10");
        using var listener = Listen(source);
        var logs = new FailureHelperTests.RecordProvider();
        var services = new ServiceCollection();
        services.AddLogging(b => b.AddProvider(logs));
        using var provider = services.BuildServiceProvider();
        using var channel = new FailureChannel(provider);
        using var observer = Observer(channel);

        using var bare = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        observer.OnException(bare, escaped: true, new BoomException(Secret));
        observer.OnStop(bare, null);
        var first = Assert.Single(logs.Records());
        Assert.False(first.Attributes.ContainsKey("http.response.status_code"));
        Assert.Equal(typeof(BoomException).FullName, first.Attr("error.type"));

        using var tagged = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        tagged.SetTag("http.response.status_code", 502);
        tagged.SetTag("rpc.system.name", "grpc");
        tagged.SetTag("rpc.response.status_code", "UNKNOWN"); // what the instrumentation writes before the span ends
        observer.OnException(tagged, escaped: false, new BoomException(Secret));
        observer.OnStop(tagged, null);
        var second = logs.Records()[1];
        Assert.Equal(502, second.Attributes["http.response.status_code"]);
        Assert.Equal("502", second.Attr("error.type"));
        Assert.Equal("grpc", second.Attr("rpc.system.name"));
        Assert.Equal("UNKNOWN", second.Attr("rpc.status_code"));
        Assert.False(second.Attributes.ContainsKey("rpc.response.status_code"));
        Assert.False(first.Attributes.ContainsKey("rpc.status_code"));
    }

    [Fact]
    public void The_Backstop_Record_Copies_The_Rpc_Keys_Too()
    {
        using var source = new ActivitySource("c20-unit-11");
        using var listener = Listen(source);
        var logs = new FailureHelperTests.RecordProvider();
        using var server = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        server.SetStatus(ActivityStatusCode.Error);
        server.SetTag("rpc.system.name", "grpc");
        server.SetTag("rpc.method", "Throw");
        server.SetTag("rpc.status_code", "INTERNAL");
        server.AddEvent(Detailed(Secret));
        HttpExceptionDetail.Apply(server, DbExceptionEvents.ActivityEventsField, () => logs.CreateLogger(FailureLog.Category));
        var record = Assert.Single(logs.Records());
        Assert.Equal("grpc", record.Attr("rpc.system.name"));
        Assert.Equal("Throw", record.Attr("rpc.method"));
        Assert.Equal("INTERNAL", record.Attr("rpc.status_code"));
    }

    [Fact]
    public void With_RecordException_Back_On_The_Observer_Adds_No_Event()
    {
        using var source = new ActivitySource("c20-unit-6");
        using var listener = Listen(source);
        using var services = new ServiceCollection().BuildServiceProvider();
        using var channel = new FailureChannel(services);
        using var observer = Observer(channel, recordException: true);
        using var server = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        observer.OnException(server, escaped: true, new BoomException(Secret));
        Assert.Empty(server.Events);
    }

    [Fact]
    public void Repeated_Type_Only_Events_On_A_Client_Span_Collapse_To_One_Per_Type()
    {
        using var source = new ActivitySource("c20-unit-8");
        using var listener = Listen(source);
        using var client = Started(source, HttpExceptionDetail.HttpClientOperation, ActivityKind.Client);
        client.AddEvent(Detailed(Secret));
        client.AddEvent(new ActivityEvent("exception", tags: new ActivityTagsCollection { { "exception.type", "System.InvalidOperationException" } }));
        client.AddEvent(new ActivityEvent("exception", tags: new ActivityTagsCollection { { "exception.type", "System.TimeoutException" } }));
        client.AddEvent(new ActivityEvent("retry"));
        HttpExceptionDetail.Apply(client, DbExceptionEvents.ActivityEventsField, () => null);
        Assert.Equal(new[] { "exception:System.InvalidOperationException", "exception:System.TimeoutException", "retry:" },
            client.Events.Select(e => e.Name + ":" + string.Join(",", e.Tags.Select(t => t.Value))).ToArray());

        // Nothing repeated: unchanged.
        using var single = Started(source, HttpExceptionDetail.HttpClientOperation, ActivityKind.Client);
        single.AddEvent(new ActivityEvent("exception", tags: new ActivityTagsCollection { { "exception.type", "A" }, { "other", 1 } }));
        HttpExceptionDetail.DropRepeatedTypeOnlyEvents(single, DbExceptionEvents.ActivityEventsField!);
        Assert.Single(single.Events);
    }

    [Theory]
    [InlineData(500, "500")]
    [InlineData(503, "503")]
    [InlineData(404, "System.InvalidOperationException")]
    public void A_5xx_Server_Span_Gets_The_Status_Code_As_Error_Type(int status, string expected)
    {
        using var source = new ActivitySource("c20-unit-7");
        using var listener = Listen(source);
        using var server = Started(source, HttpExceptionDetail.ServerOperation, ActivityKind.Server);
        server.SetTag("error.type", "System.InvalidOperationException");
        server.SetTag("http.response.status_code", status);
        HttpExceptionDetail.Apply(server, DbExceptionEvents.ActivityEventsField, () => null);
        Assert.Equal(expected, server.GetTagItem("error.type"));

        using var client = Started(source, HttpExceptionDetail.HttpClientOperation, ActivityKind.Client);
        client.SetTag("http.response.status_code", 503);
        HttpExceptionDetail.Apply(client, DbExceptionEvents.ActivityEventsField, () => null);
        Assert.Null(client.GetTagItem("error.type"));
    }
}
