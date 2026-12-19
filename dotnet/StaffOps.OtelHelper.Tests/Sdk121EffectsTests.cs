using System.Collections.Concurrent;
using System.Diagnostics;
using System.Diagnostics.Metrics;
using System.Net;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using OpenTelemetry;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Exporters;
using StaffOps.OtelHelper.Metrics;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// What OpenTelemetry .NET 1.21 changed for an application of the helper (specs/semconv-v1.45 SV-D1
/// ".NET effects", B31 to B33, task SM2): provider start, flush deadlines, metric batches, the
/// Prometheus listener, the route fix and the <c>traceparent</c> flags. Each test failed, or gave the
/// other result its comment names, on 1.20.1.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class Sdk121EffectsTests : IDisposable
{
    private const string MaxBatch = "OTEL_METRIC_EXPORT_MAX_BATCH_SIZE";
    private const string Histogram = "OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION";

    public void Dispose()
    {
        Environment.SetEnvironmentVariable(MaxBatch, null);
        Environment.SetEnvironmentVariable(Histogram, null);
    }

    private sealed class Capture : BaseProcessor<Activity>
    {
        public ConcurrentQueue<Activity> Ended { get; } = new();

        public override void OnEnd(Activity data) => Ended.Enqueue(data);
    }

    /// <summary>An OTLP/HTTP receiver that answers 200, after <paramref name="delay"/>; it counts the requests per path.</summary>
    private sealed class Receiver : IDisposable
    {
        private readonly HttpListener _listener = new();

        public Receiver(TimeSpan delay = default)
        {
            Port = TestPorts.FreeTcpPort();
            _listener.Prefixes.Add($"http://127.0.0.1:{Port}/");
            _listener.Start();
            _ = Task.Run(async () =>
            {
                while (_listener.IsListening)
                {
                    HttpListenerContext context;
                    try
                    {
                        context = await _listener.GetContextAsync();
                    }
                    catch (Exception)
                    {
                        return;
                    }

                    // Read the body first: closing with it unread ends the connection under the next request.
                    await context.Request.InputStream.CopyToAsync(Stream.Null);
                    Paths.Enqueue(context.Request.Url!.AbsolutePath);
                    _ = Task.Run(async () =>
                    {
                        await Task.Delay(delay);
                        try
                        {
                            context.Response.Close();
                        }
                        catch (Exception)
                        {
                            // The client has gone.
                        }
                    });
                }
            });
        }

        public int Port { get; }

        public ConcurrentQueue<string> Paths { get; } = new();

        public void Dispose() => _listener.Close();
    }

    private static Action<TelemetryOptions> Otlp(int port, string service) => o =>
    {
        TestDiagnostics.Identified(o);
        o.ServiceName = service;
        o.OtelCollectorEndpoint = $"http://127.0.0.1:{port}";
        o.OtlpProtocol = TelemetryOptions.ProtocolHttpProtobuf;
        o.PrometheusMetricsPort = 0;
        o.DisabledMetrics = "dotnet.*,http.*,process.*";
    };

    // ── start (B32) ────────────────────────────────────────────────────────

    private sealed class EarlyService : IHostedLifecycleService
    {
        internal const string Source = "sdk121-early";
        private readonly ActivitySource _source = new(Source);

        private Task Emit(string name)
        {
            _source.StartActivity(name)?.Dispose();
            return Task.CompletedTask;
        }

        public Task StartingAsync(CancellationToken cancellationToken) => Emit("StartingAsync");

        public Task StartAsync(CancellationToken cancellationToken) => Emit("StartAsync");

        public Task StartedAsync(CancellationToken cancellationToken) => Task.CompletedTask;

        public Task StoppingAsync(CancellationToken cancellationToken) => Task.CompletedTask;

        public Task StopAsync(CancellationToken cancellationToken) => Task.CompletedTask;

        public Task StoppedAsync(CancellationToken cancellationToken) => Task.CompletedTask;
    }

    /// <summary>1.20.1: the span of <c>StartingAsync</c> was lost in both registration orders.</summary>
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task Spans_Of_A_Hosted_Services_StartingAsync_Are_Captured(bool registeredBeforeTheHelper)
    {
        var capture = new Capture();
        var builder = Host.CreateApplicationBuilder();
        builder.Logging.ClearProviders();
        builder.Services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        if (registeredBeforeTheHelper)
        {
            builder.Services.AddHostedService<EarlyService>();
        }

        builder.Services.AddOtelHelper(Otlp(1, EarlyService.Source));
        if (!registeredBeforeTheHelper)
        {
            builder.Services.AddHostedService<EarlyService>();
        }

        builder.Services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(capture));
        using var host = builder.Build();
        await host.StartAsync();

        Assert.Equal(new[] { "StartingAsync", "StartAsync" }, capture.Ended.Where(a => a.Source.Name == EarlyService.Source).Select(a => a.DisplayName));
        await host.StopAsync();
    }

    // ── flush deadline (B32) ───────────────────────────────────────────────

    /// <summary>
    /// 1.20.1: <c>MeterProvider.ForceFlush(500)</c> waited for the answer (3 s) and returned true. The
    /// request now ends at the caller's timeout, through the helper's own <c>HttpClient</c> (ADR-013).
    /// </summary>
    [Fact]
    public void A_Metric_Flush_Ends_At_Its_Timeout_And_Cancels_The_Request()
    {
        using var receiver = new Receiver(TimeSpan.FromSeconds(8));
        var diagnostics = new TestDiagnostics();
        using var sp = TestPipelines.Build(Otlp(receiver.Port, "sdk121-flush"), diagnostics);
        using var meter = new Meter("sdk121-flush");
        meter.CreateCounter<long>("flushed").Add(1);

        var watch = Stopwatch.StartNew();
        var ok = sp.GetRequiredService<MeterProvider>().ForceFlush(500);

        Assert.False(ok);
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(6), $"the flush took {watch.Elapsed}");
        Assert.Contains("/v1/metrics", receiver.Paths);
        // Loud (principle 8): the cancelled export is reported.
        Assert.Contains(diagnostics.Lines, l => l.Contains("/v1/metrics timed out", StringComparison.Ordinal));
    }

    // ── metric batches ─────────────────────────────────────────────────────

    [Theory]
    [InlineData(null, 1)]
    [InlineData("4", 3)]
    [InlineData("0", 1)]  // invalid: warned by the SDK, no limit
    [InlineData("x", 1)]
    public void Max_Batch_Size_Splits_The_Metric_Export(string? value, int requests)
    {
        Environment.SetEnvironmentVariable(MaxBatch, value);
        using var receiver = new Receiver();
        var diagnostics = new TestDiagnostics();
        using var sp = TestPipelines.Build(Otlp(receiver.Port, "sdk121-batch"), diagnostics);
        using var meter = new Meter("sdk121-batch");
        var counter = meter.CreateCounter<long>("points");
        for (var i = 0; i < 10; i++)
        {
            counter.Add(1, new KeyValuePair<string, object?>("i", i));
        }

        Assert.True(sp.ForceFlushOtelHelper(10_000));

        Assert.Equal(requests, receiver.Paths.Count(p => p == "/v1/metrics"));
        Assert.Equal(value is "0" or "x", diagnostics.Lines.Any(l => l.Contains(MaxBatch, StringComparison.Ordinal)));
    }

    [Fact]
    public void Max_Batch_Size_Reaches_Every_Reader_And_Code_Wins()
    {
        Environment.SetEnvironmentVariable(MaxBatch, "4");
        Environment.SetEnvironmentVariable(Histogram, "base2_exponential_bucket_histogram");
        var services = new ServiceCollection();
        var diagnostics = new TestDiagnostics();
        services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        services.AddOtelHelper(Otlp(1, "sdk121-readers"));
        using (var sp = services.BuildServiceProvider())
        {
            var resolved = sp.GetRequiredService<ResolvedTelemetry>();
            using var otlp = MetricsSetup.CreateOtlpReader(sp, resolved, OtlpExporters.OptionsFor("metrics", resolved, diagnostics.Sink)!);
            using var console = MetricsSetup.CreateConsoleReader(sp, resolved);
            Assert.Equal(4, otlp.MaxExportBatchSize);
            Assert.Equal(4, console.MaxExportBatchSize);
        }

        services.Configure<MetricReaderOptions>(o => o.PeriodicExportingMetricReaderOptions.MaxExportBatchSize = 7);
        using (var sp = services.BuildServiceProvider())
        {
            var resolved = sp.GetRequiredService<ResolvedTelemetry>();
            using var otlp = MetricsSetup.CreateOtlpReader(sp, resolved, OtlpExporters.OptionsFor("metrics", resolved, diagnostics.Sink)!);
            Assert.Equal(7, otlp.MaxExportBatchSize);
            // The exponential-histogram path: the SDK builds the reader from the named options.
            var named = sp.GetRequiredService<Microsoft.Extensions.Options.IOptionsMonitor<MetricReaderOptions>>().Get(MetricsSetup.HistogramPathName);
            Assert.Equal(7, named.PeriodicExportingMetricReaderOptions.MaxExportBatchSize);
        }
    }

    // ── Prometheus listener (B33) ──────────────────────────────────────────

    /// <summary>
    /// 1.20.1: both samples of the duplicate were written (a scraper rejects the whole response), the
    /// <c># UNIT</c> line of a name that does not end in its unit was too, and an array was
    /// <c>System.Int32[]</c>.
    /// </summary>
    [Fact]
    public async Task Scrape_Drops_A_Duplicate_Series_And_A_Unit_The_Name_Does_Not_End_In()
    {
        var port = TestPorts.FreeTcpPort();
        var diagnostics = new TestDiagnostics();
        using var sp = TestPipelines.Build(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "sdk121-scrape";
            o.MetricExporters = "prometheus";
            o.PrometheusMetricsPort = port;
        }, diagnostics);
        using var meter = new Meter("sdk121-scrape");
        meter.CreateCounter<long>("dup.name").Add(1);
        meter.CreateCounter<long>("dup_name").Add(5);
        meter.CreateCounter<long>("auth.failedlogins", "logins").Add(1);
        meter.CreateCounter<long>("job.run", "s").Add(1, new KeyValuePair<string, object?>("ids", new[] { 1, 2 }));

        using var http = new HttpClient();
        var text = string.Empty;
        for (var i = 0; i < 3; i++)
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, $"http://127.0.0.1:{port}/metrics");
            request.Headers.TryAddWithoutValidation("Accept", "application/openmetrics-text; version=1.0.0");
            using var response = await http.SendAsync(request);
            text = await response.Content.ReadAsStringAsync();
        }

        var lines = text.Split('\n');
        Assert.Single(lines, l => l.StartsWith("dup_name_total{", StringComparison.Ordinal));
        Assert.Contains(lines, l => l.StartsWith("auth_failedlogins_total{", StringComparison.Ordinal));
        Assert.DoesNotContain(lines, l => l.StartsWith("# UNIT auth_failedlogins", StringComparison.Ordinal));
        Assert.Contains("# UNIT job_run_seconds seconds", lines);
        Assert.Contains(lines, l => l.StartsWith("job_run_seconds_total{", StringComparison.Ordinal) && l.Contains("ids=\"[1,2]\"", StringComparison.Ordinal));
        // Once, not once per scrape (the next one after ten minutes); which of the two names is kept is upstream's choice.
        Assert.Single(diagnostics.Lines, l => l.Contains("Dropped 1 series from the scrape response", StringComparison.Ordinal));
    }

    /// <summary>1.20.1 wrote both families; the up-down counter disappears from the response, with a line.</summary>
    [Fact]
    public async Task Scrape_Drops_A_Metric_Named_As_A_Sample_Of_Another_One()
    {
        var (text, lines) = await ScrapeAsync("sdk121-sample", m =>
        {
            m.CreateHistogram<double>("aa.hist").Record(1);
            m.CreateUpDownCounter<long>("aa.hist.sum").Add(42);
        });
        Assert.Equal(1, text.Split('\n').Count(l => l.StartsWith("aa_hist_sum", StringComparison.Ordinal)));
        Assert.DoesNotContain(" 42", text.Split('\n').Single(l => l.StartsWith("aa_hist_sum", StringComparison.Ordinal)), StringComparison.Ordinal);
        Assert.Single(lines, l => l.Contains("Dropping metric family 'aa_hist_sum'", StringComparison.Ordinal));
    }

    /// <summary>Metadata conflicts repeat on every scrape upstream: one line each here.</summary>
    [Fact]
    public async Task Scrape_Metadata_Conflicts_Are_Not_Reported_On_Every_Scrape()
    {
        var (_, lines) = await ScrapeAsync("sdk121-help", m =>
        {
            m.CreateCounter<long>("hh.name", null, "help one").Add(1, new KeyValuePair<string, object?>("k", 1));
            m.CreateCounter<long>("hh_name", null, "help two").Add(1, new KeyValuePair<string, object?>("k", 2));
        });
        Assert.Single(lines, l => l.Contains("Dropping duplicate HELP metadata", StringComparison.Ordinal));
    }

    /// <summary>A second collision while the first one lasts: upstream still names the first metric, only the total grows. It is reported at the next scrape.</summary>
    [Fact]
    public async Task A_Second_Collision_Is_Reported_While_The_First_Persists()
    {
        var port = TestPorts.FreeTcpPort();
        var diagnostics = new TestDiagnostics();
        using var sp = TestPipelines.Build(Prometheus(port, "sdk121-two"), diagnostics);
        using var meter = new Meter("sdk121-two");
        using var http = new HttpClient();
        string[] Dropped() => diagnostics.Lines.Where(l => l.Contains("series from the scrape response", StringComparison.Ordinal)).ToArray();

        meter.CreateCounter<long>("aa.name").Add(1);
        meter.CreateCounter<long>("aa_name").Add(5);
        await Scrapes(http, port, 3);
        Assert.Contains("Dropped 1 series", Assert.Single(Dropped()));

        meter.CreateCounter<long>("bb.name").Add(1);
        meter.CreateCounter<long>("bb_name").Add(7);
        var text = await Scrapes(http, port, 3);
        Assert.Single(text.Split('\n'), l => l.StartsWith("bb_name_total{", StringComparison.Ordinal));
        Assert.Equal(2, Dropped().Length);
        Assert.Contains("Dropped 2 series", Dropped()[1]);
    }

    private static Action<TelemetryOptions> Prometheus(int port, string service) => o =>
    {
        TestDiagnostics.Identified(o);
        o.ServiceName = service;
        o.MetricExporters = "prometheus";
        o.PrometheusMetricsPort = port;
    };

    private static async Task<string> Scrapes(HttpClient http, int port, int times)
    {
        var text = string.Empty;
        for (var i = 0; i < times; i++)
        {
            text = await http.GetStringAsync($"http://127.0.0.1:{port}/metrics");
        }

        return text;
    }

    private static async Task<(string Text, string[] Lines)> ScrapeAsync(string service, Action<Meter> record)
    {
        var port = TestPorts.FreeTcpPort();
        var diagnostics = new TestDiagnostics();
        using var sp = TestPipelines.Build(Prometheus(port, service), diagnostics);
        using var meter = new Meter(service);
        record(meter);
        using var http = new HttpClient();
        return (await Scrapes(http, port, 3), diagnostics.Lines);
    }

    private const string PrometheusEvents = SdkTextSanitizer.PrometheusSource;

    private static string DroppedLine(long count, string metric = "a") => $"Dropped {count} series from the scrape response, such as those of metric '{metric}', because x";

    [Fact]
    public void Repeated_Lines_Are_Keyed_By_What_Is_Lost_And_Counted()
    {
        var one = SdkTextSanitizer.Repeated(PrometheusEvents, DroppedLine(1))!.Value;
        var seven = SdkTextSanitizer.Repeated(PrometheusEvents, DroppedLine(7))!.Value;
        Assert.Equal(one.Key, seven.Key);
        Assert.Equal((1L, 7L), (one.Count, seven.Count)); // the same condition, a larger loss
        Assert.NotEqual(one.Key, SdkTextSanitizer.Repeated(PrometheusEvents, DroppedLine(1, "b"))!.Value.Key);
        foreach (var text in new[] { "Dropping metric family 'a' because", "Dropping duplicate HELP metadata for", "Dropping duplicate UNIT metadata for", "Unsupported attribute type 'X' for 'k'." })
        {
            Assert.Equal(new RepeatedLine(text, 0), SdkTextSanitizer.Repeated(PrometheusEvents, text));
            Assert.Null(SdkTextSanitizer.Repeated("OpenTelemetry-Sdk", text));
        }

        Assert.Null(SdkTextSanitizer.Repeated(PrometheusEvents, "Dropped 3 items from the queue"));
        Assert.Null(SdkTextSanitizer.Repeated(PrometheusEvents, "Dropped x series from the scrape response"));
        Assert.Null(SdkTextSanitizer.Repeated(PrometheusEvents, "Failed to export metrics."));
    }

    private sealed class FakeTime : TimeProvider
    {
        public TimeSpan Now { get; set; }

        public override long TimestampFrequency => TimeSpan.TicksPerSecond;

        public override long GetTimestamp() => Now.Ticks;
    }

    /// <summary>Scrapes every 15 s for <paramref name="duration"/>; returns when a line was written and with which count.</summary>
    private static List<(double Minutes, long Count)> Written(TimeSpan duration, Func<TimeSpan, long> count)
    {
        var time = new FakeTime();
        var written = new List<(double, long)>();
        var current = 0L;
        var sink = new OtelHelperDiagnostics(() => TextWriter.Null, time) { Observer = r => written.Add((time.Now.TotalMinutes, current)) };
        for (; time.Now < duration; time.Now += TimeSpan.FromSeconds(15))
        {
            current = count(time.Now);
            var text = DroppedLine(current);
            sink.ReportSdk(DiagnosticLevel.Warn, PrometheusEvents, text, null, SdkTextSanitizer.Repeated(PrometheusEvents, text));
        }

        return written;
    }

    [Fact]
    public void A_Steady_Loss_Is_Repeated_Every_Ten_Minutes_With_Its_Current_Count()
        => Assert.Equal(new[] { (0d, 3L), (10d, 3L), (20d, 2L), (30d, 2L) }, Written(TimeSpan.FromMinutes(35), t => t.TotalMinutes < 15 ? 3 : 2));

    [Fact]
    public void A_Larger_Loss_Is_Written_At_Once_And_A_Smaller_One_Waits()
        => Assert.Equal(new[] { (0d, 1L), (2d, 2L), (4d, 9L) }, Written(TimeSpan.FromMinutes(13), t => t.TotalMinutes < 2 ? 1 : t.TotalMinutes < 4 ? 2 : t.TotalMinutes < 5 ? 9 : 5));

    /// <summary>A count that grows on every scrape: a burst, then one line per ten minutes, each with the current count; never silent for longer.</summary>
    [Fact]
    public void A_Growing_Loss_Cannot_Flood_And_Is_Never_Hidden()
    {
        var written = Written(TimeSpan.FromHours(3), t => 1 + (long)(t.TotalSeconds / 15));
        Assert.Equal(12, written.Count(w => w.Minutes <= 60));
        Assert.Equal(6, written.Count(w => w.Minutes is > 60 and <= 120));
        for (var i = 1; i < written.Count; i++)
        {
            Assert.True(written[i].Count > written[i - 1].Count);
            Assert.InRange(written[i].Minutes - written[i - 1].Minutes, 0.25, 10.25);
        }
    }

    [Fact]
    public void The_Number_Of_Repeated_Keys_Is_Bounded()
    {
        var limiter = new RepeatLimiter(new FakeTime());
        var written = Enumerable.Range(0, RepeatLimiter.MaxKeys + 500).Count(i => limiter.ShouldWrite(new RepeatedLine("k" + i, 0)));
        Assert.Equal(RepeatLimiter.MaxKeys + 1, written);
        Assert.False(limiter.ShouldWrite(new RepeatedLine("k0", 0)));
    }

    // ── GHSA-6xq4-gr25-qg2x ────────────────────────────────────────────────

    /// <summary>1.20.1: the span was named <c>GET users/…/RESETTOKEN</c> and <c>http.route</c> held the same text.</summary>
    [Fact]
    public async Task A_Page_Route_Value_From_The_Path_Is_Neither_Route_Nor_Span_Name()
    {
        var capture = new Capture();
        var builder = WebApplication.CreateBuilder();
        builder.Logging.ClearProviders();
        builder.WebHost.UseUrls("http://127.0.0.1:0");
        builder.Services.AddControllers().AddApplicationPart(typeof(Sdk121FallbackController).Assembly);
        builder.Services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        builder.Services.AddOtelHelper(Otlp(1, "sdk121-route"));
        builder.Services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(capture));
        await using var app = builder.Build();
        app.MapFallbackToController("{**page}", nameof(Sdk121FallbackController.Any), "Sdk121Fallback");
        await app.StartAsync();
        using var http = new HttpClient();

        Assert.Equal("ok", await http.GetStringAsync(app.Urls.First() + "/users/alice/reset/RESETTOKEN"));

        var watch = Stopwatch.StartNew();
        while (!capture.Ended.Any(a => a.Kind == ActivityKind.Server) && watch.ElapsedMilliseconds < 5_000)
        {
            await Task.Delay(10);
        }

        var server = Assert.Single(capture.Ended, a => a.Kind == ActivityKind.Server);
        Assert.DoesNotContain("RESETTOKEN", server.DisplayName, StringComparison.Ordinal);
        Assert.DoesNotContain("RESETTOKEN", server.GetTagItem("http.route") as string ?? string.Empty, StringComparison.Ordinal);
    }

    // ── traceparent flags (B31) ────────────────────────────────────────────

    /// <summary>
    /// The flags the helper sends, which decide whether an older Go service continues the trace
    /// (<c>dotnet/README.md</c> "Upgrade order"): 03 or 02 on a trace started here (1.20.1: 01 or 00); a
    /// continued trace keeps its caller's, so 01 stays 01. The helper does not change the propagator
    /// (owner, 2026-12-07).
    /// </summary>
    [Theory]
    [InlineData("always_on", null, "03")]
    [InlineData("always_off", null, "02")]
    [InlineData("parentbased_always_on", ActivityTraceFlags.Recorded, "01")]
    [InlineData("parentbased_always_on", ActivityTraceFlags.None, "00")]
    [InlineData("parentbased_always_on", ActivityTraceFlags.Recorded | ActivityTraceFlags.RandomTraceId, "03")]
    public async Task Outbound_Traceparent_Flags(string sampler, ActivityTraceFlags? inbound, string expected)
    {
        using var target = new HttpListener();
        var port = TestPorts.FreeTcpPort();
        target.Prefixes.Add($"http://127.0.0.1:{port}/");
        target.Start();
        Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", sampler);
        try
        {
            using var sp = TestPipelines.Build(Otlp(1, "sdk121-flags"));
            using var source = new ActivitySource("sdk121-flags");
            var parent = inbound is { } flags
                ? new ActivityContext(ActivityTraceId.CreateRandom(), ActivitySpanId.CreateRandom(), flags, isRemote: true)
                : default;
            using var activity = source.StartActivity("call", ActivityKind.Internal, parent);
            using var http = new HttpClient();
            var call = http.GetAsync($"http://127.0.0.1:{port}/");
            var context = await target.GetContextAsync();
            var header = context.Request.Headers["traceparent"];
            context.Response.Close();
            using var response = await call;

            Assert.NotNull(header);
            Assert.Equal(expected, header![^2..]);
            if (inbound is not null)
            {
                Assert.Contains(parent.TraceId.ToHexString(), header, StringComparison.Ordinal);
            }
        }
        finally
        {
            Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", null);
        }
    }
}

/// <summary>A controller whose action has a route value named <c>page</c> (top level: MVC does not discover nested controllers).</summary>
public sealed class Sdk121FallbackController : ControllerBase
{
    public string Any(string page) => page.Length > 0 ? "ok" : "none";
}
