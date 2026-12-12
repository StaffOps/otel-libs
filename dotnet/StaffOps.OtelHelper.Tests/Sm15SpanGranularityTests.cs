using System.Collections.Concurrent;
using System.Data.Common;
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using Microsoft.Extensions.DependencyInjection;
using MySqlConnector;
using Npgsql;
using OpenTelemetry;
using OpenTelemetry.Instrumentation.StackExchangeRedis;
using OpenTelemetry.Logs;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using StackExchange.Redis;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Redis;
using StaffOps.OtelHelper.Sql;
using Xunit;
using Xunit.Abstractions;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// specs/semconv-v1.45 SM15 (design SV-D12): the exported database spans, failure records and
/// <c>db.client.operation.duration</c> points per API call of Npgsql, MySqlConnector and
/// StackExchange.Redis, against the compose databases (measured 2026-12-09). SqlClient has no server
/// in the compose file and no package in this project: not measured here.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class Sm15SpanGranularityTests
{
    private readonly ITestOutputHelper _output;

    public Sm15SpanGranularityTests(ITestOutputHelper output) => _output = output;

    private sealed class LogCapture : BaseProcessor<OpenTelemetry.Logs.LogRecord>
    {
        public ConcurrentQueue<(string? Category, ActivitySpanId SpanId)> Records { get; } = new();

        /// <summary>The trace and span ids of every record (review M2: a record must name an exported span).</summary>
        public ConcurrentQueue<(ActivityTraceId TraceId, ActivitySpanId SpanId)> Contexts { get; } = new();

        public override void OnEnd(OpenTelemetry.Logs.LogRecord data)
        {
            Records.Enqueue((data.CategoryName, data.SpanId));
            Contexts.Enqueue((data.TraceId, data.SpanId));
        }
    }

    private sealed record Measured(List<Activity> Spans, List<(string? Category, ActivitySpanId SpanId)> Records, long Points, ActivityContext Parent)
    {
        /// <summary>Exemplars and log records of the call's trace that name a span nobody exported (review M2).</summary>
        public List<string> Dangling { get; init; } = new();

        public string Names => string.Join(" ", Spans.Select(s => s.DisplayName));

        public int Failed => Spans.Count(s => s.Status == ActivityStatusCode.Error);
    }

    private const string ParentSource = "sm15-test";

    /// <summary>The instruments whose exemplars may name a dropped open (review M2, measured with Npgsql 10.0.3 and MySqlConnector 2.6.2 / 3.0.0).</summary>
    private static readonly HashSet<string> DanglingExemplarsOfAnOpen = new()
    {
        "exemplar of System.Net.NameResolution/dns.lookup.duration",
        "exemplar of Npgsql/db.client.operation.npgsql.bytes_read",
        "exemplar of Npgsql/db.client.operation.npgsql.bytes_written",
        "exemplar of MySqlConnector/db.client.connections.pending_requests",
        "exemplar of MySqlConnector/db.client.connections.wait_time",
        "exemplar of MySqlConnector/db.client.connections.create_time",
    };

    private static long DurationCount(List<MetricSnapshot> metrics)
    {
        var last = metrics.LastOrDefault(m => m.MeterName == "StaffOps.OtelHelper.Sql" && m.Name == "db.client.operation.duration");
        return last?.MetricPoints.Sum(p => p.GetHistogramCount()) ?? 0;
    }

    private static int RefusedPort()
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        var port = ((IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        return port;
    }

    private static (string Host, int Port, string User, string Password, string Database) Url(string variable)
    {
        var value = Environment.GetEnvironmentVariable(variable);
        Assert.False(string.IsNullOrEmpty(value), $"{variable} is required (SQL_TEST_REQUIRE=1)");
        var uri = new Uri(value!);
        var userInfo = uri.UserInfo.Split(':', 2);
        return (uri.Host, uri.Port, Uri.UnescapeDataString(userInfo[0]), Uri.UnescapeDataString(userInfo[1]), uri.AbsolutePath.TrimStart('/'));
    }

    /// <summary>One call inside a sampled parent: the database spans it exported, its records and points.</summary>
    private async Task<Measured> Measure(string label, ServiceProvider provider, List<Activity> exported, List<MetricSnapshot> metrics, LogCapture logs, Func<Task> call, Func<Activity, bool>? pick = null)
    {
        Flush(provider);
        var before = DurationCount(metrics);
        var firstSnapshot = metrics.Count;
        exported.Clear();
        logs.Records.Clear();
        logs.Contexts.Clear();
        using var source = new ActivitySource(ParentSource);
        ActivityContext parent;
        using (var activity = source.StartActivity("parent"))
        {
            Assert.NotNull(activity);
            parent = activity!.Context;
            try
            {
                await call();
            }
            catch (Exception e) when (e is DbException or RedisException or SocketException)
            {
                // The failure under test.
            }
        }

        Flush(provider);
        var spans = exported.Where(pick ?? (a => Tracing.DbSpanRules.IsDbSource(a.Source.Name))).ToList();
        var records = logs.Records.Where(r => r.Category == "StaffOps.OtelHelper.Database").ToList();
        var exportedIds = exported.Select(a => a.SpanId).ToHashSet();
        var dangling = new List<string>();
        foreach (var snapshot in metrics.Skip(firstSnapshot))
        {
            foreach (var point in snapshot.MetricPoints)
            {
                if (!point.TryGetExemplars(out var exemplars))
                {
                    continue;
                }

                foreach (ref readonly var exemplar in exemplars)
                {
                    if (exemplar.TraceId == parent.TraceId && !exportedIds.Contains(exemplar.SpanId))
                    {
                        dangling.Add($"exemplar of {snapshot.MeterName}/{snapshot.Name}");
                    }
                }
            }
        }

        foreach (var (traceId, spanId) in logs.Contexts)
        {
            if (traceId == parent.TraceId && !exportedIds.Contains(spanId))
            {
                dangling.Add("log record");
            }
        }

        var measured = new Measured(spans, records, DurationCount(metrics) - before, parent) { Dangling = dangling.Distinct().ToList() };
        _output.WriteLine($"SV12TABLE|{label}|spans={spans.Count} [{measured.Names}]|failed={measured.Failed}|records={records.Count}|points={measured.Points}|dangling=[{string.Join(", ", measured.Dangling)}]");
        return measured;
    }

    /// <summary>The helper's flush (MySqlConnector's deferred points and late failure records), then the in-memory readers.</summary>
    private static void Flush(ServiceProvider provider)
    {
        provider.ForceFlushOtelHelper(5000);
        provider.GetRequiredService<MeterProvider>().ForceFlush();
    }

    private static void AssertOneCall(Measured m)
    {
        // Review M2 (measured 2026-12-09): no log record names a span that was not exported; the
        // exemplars that do are the measurements a driver or the runtime records while its connection
        // open is Activity.Current (pool wait and create times, pending requests, DNS lookup, bytes
        // read during the handshake). Keeping every open they touch would keep every MySqlConnector
        // open (pending_requests and wait_time are recorded in each), so this is the documented effect.
        foreach (var item in m.Dangling)
        {
            Assert.Contains(item, DanglingExemplarsOfAnOpen);
        }
        foreach (var span in m.Spans)
        {
            Assert.Equal(m.Parent.TraceId, span.TraceId);
            Assert.Equal(m.Parent.SpanId, span.ParentSpanId);
        }

        foreach (var record in m.Records)
        {
            Assert.Contains(m.Spans, s => s.SpanId == record.SpanId);
        }
    }

    /// <summary>SV12: a connection open of Npgsql or MySqlConnector that succeeded is not exported; a failed one (status, error.type or an exception event), one with a child, a command and an application's span are.</summary>
    [Fact]
    public void SV12_A_Succeeded_Connection_Open_Is_Dropped_And_A_Failure_Is_Kept()
    {
        using var npgsql = new ActivitySource(Tracing.DbSpanRules.NpgsqlSource);
        using var mysql = new ActivitySource(Tracing.DbSpanRules.MySqlConnectorSource);
        using var app = new ActivitySource("sm15-app");
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s == npgsql || s == mysql || s == app,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);

        Activity Ended(ActivitySource source, string name, Action<Activity>? change = null)
        {
            var activity = source.StartActivity(name, ActivityKind.Client)!;
            change?.Invoke(activity);
            activity.Stop();
            Tracing.DbConnectSpans.OnEnd(activity);
            return activity;
        }

        Assert.False(Ended(npgsql, "CONNECT db").Recorded);
        Assert.False(Ended(mysql, "Open").Recorded);
        Assert.True(Ended(npgsql, "CONNECT db", a => a.SetStatus(ActivityStatusCode.Error)).Recorded);
        Assert.True(Ended(mysql, "Open", a => a.SetTag("error.type", "1045")).Recorded);
        Assert.True(Ended(mysql, "Open", a => a.AddEvent(new ActivityEvent("exception"))).Recorded);
        Assert.True(Ended(npgsql, "SELECT", a => a.SetTag("db.query.text", "SELECT 1")).Recorded);
        Assert.True(Ended(npgsql, "COPY", a => a.SetTag("db.operation.name", "COPY")).Recorded);
        Assert.True(Ended(mysql, "Execute").Recorded);
        Assert.True(Ended(app, "Open", a => a.SetTag("db.system.name", "mysql")).Recorded, "keyed on the driver's source, not on a name or an attribute");

        var open = npgsql.StartActivity("CONNECT db", ActivityKind.Client)!;
        var child = app.StartActivity("inside")!;
        child.Stop();
        Tracing.DbConnectSpans.OnEnd(child);
        open.Stop();
        Assert.False(Tracing.DbConnectSpans.OnEnd(open), "an open with a child keeps it parented");
        Assert.True(open.Recorded);
    }

    /// <summary>SV12: the rule runs in the sanitizing processor, after the other rules; an exporter added after AddOtelHelper skips a dropped open.</summary>
    [Fact]
    public void SV12_The_Sanitizing_Processor_Drops_A_Succeeded_Open_Before_The_Exporters()
    {
        using var npgsql = new ActivitySource(Tracing.DbSpanRules.NpgsqlSource);
        var exported = new List<Activity>();
        using var tracer = OpenTelemetry.Sdk.CreateTracerProviderBuilder()
            .AddSource(Tracing.DbSpanRules.NpgsqlSource)
            .AddProcessor(new Tracing.SanitizingProcessor(new TestDiagnostics().Sink))
            .AddInMemoryExporter(exported)
            .Build();
        npgsql.StartActivity("CONNECT db", ActivityKind.Client)!.Stop();
        using (var failed = npgsql.StartActivity("CONNECT db", ActivityKind.Client)!)
        {
            failed.SetStatus(ActivityStatusCode.Error);
        }

        using (var command = npgsql.StartActivity("SELECT", ActivityKind.Client)!)
        {
            command.SetTag("db.query.text", "SELECT 1");
        }

        Assert.Equal(new[] { ("CONNECT db", ActivityStatusCode.Error), ("SELECT", ActivityStatusCode.Unset) }, exported.Select(a => (a.DisplayName, a.Status)));
    }

    /// <summary>SV12 (review M1): a successful Npgsql command is classified before the rules run, so a rule that throws (and strips db.query.text) never makes it look like an open: it stays exported.</summary>
    [Fact]
    public void SV12_A_Command_Whose_Rules_Throw_Is_Not_Dropped_As_An_Open()
    {
        using var npgsql = new ActivitySource(Tracing.DbSpanRules.NpgsqlSource);
        var exported = new List<Activity>();
        using var tracer = OpenTelemetry.Sdk.CreateTracerProviderBuilder()
            .AddSource(Tracing.DbSpanRules.NpgsqlSource)
            .AddProcessor(new Tracing.SanitizingProcessor(new TestDiagnostics().Sink) { Rules = _ => throw new InvalidOperationException("sm15") })
            .AddInMemoryExporter(exported)
            .Build();
        Activity command;
        using (command = npgsql.StartActivity("SELECT", ActivityKind.Client)!)
        {
            command.SetTag("db.query.text", "SELECT 1");
        }

        Assert.Null(command.GetTagItem("db.query.text")); // stripped by the failed rules
        Assert.True(command.Recorded);
        Assert.Equal(new[] { command.SpanId }, exported.Select(a => a.SpanId));
    }

    /// <summary>SV12: Npgsql exports one span per command; opening a connection (new or pooled) exports none; a failed open keeps one ERROR span and one record.</summary>
    [DatabaseFact("SQL_TEST_POSTGRES")]
    public async Task SV12_Npgsql_One_Span_Per_Command_And_A_Failed_Open_Is_Kept()
    {
        var (host, port, user, password, database) = Url("SQL_TEST_POSTGRES");
        using var pipeline = BuildPipeline(out var exported, out var metrics, out var logs);
        await using var dataSource = NpgsqlDataSource.Create(new NpgsqlConnectionStringBuilder { Host = host, Port = port, Username = user, Password = password, Database = database, Timeout = 10 });
        async Task Select(string sql)
        {
            await using var connection = await dataSource.OpenConnectionAsync();
            await using var command = new NpgsqlCommand(sql, connection);
            await command.ExecuteScalarAsync();
        }

        var first = await Measure("dotnet Npgsql|first open + SELECT 1", pipeline, exported, metrics, logs, () => Select("SELECT 1"));
        var pooled = await Measure("dotnet Npgsql|pooled open + SELECT 1", pipeline, exported, metrics, logs, () => Select("SELECT 1"));
        var failed = await Measure("dotnet Npgsql|failed command", pipeline, exported, metrics, logs, () => Select("SELECT * FROM sm15_no_such_table"));
        await using var refusedSource = NpgsqlDataSource.Create(new NpgsqlConnectionStringBuilder { Host = "127.0.0.1", Port = RefusedPort(), Username = user, Password = password, Database = database, Timeout = 5 });
        var refused = await Measure("dotnet Npgsql|refused open", pipeline, exported, metrics, logs, async () =>
        {
            await using var connection = await refusedSource.OpenConnectionAsync();
        });
        await using var wrongSource = NpgsqlDataSource.Create(new NpgsqlConnectionStringBuilder { Host = host, Port = port, Username = user, Password = "sm15-wrong", Database = database, Timeout = 5 });
        var wrong = await Measure("dotnet Npgsql|open with a wrong password", pipeline, exported, metrics, logs, async () =>
        {
            await using var connection = await wrongSource.OpenConnectionAsync();
        });

        foreach (var m in new[] { first, pooled })
        {
            Assert.Equal(("SELECT", 0, 0, 1L), (m.Names, m.Failed, m.Records.Count, m.Points));
            AssertOneCall(m);
        }

        Assert.Equal((1, 1, 1, 1L), (failed.Spans.Count, failed.Failed, failed.Records.Count, failed.Points));
        AssertOneCall(failed);
        foreach (var m in new[] { refused, wrong })
        {
            // The failed open keeps its span (CONNECT <database>), ERROR, error.type and one record.
            Assert.Equal(($"CONNECT {database}", 1, 1, 0L), (m.Names, m.Failed, m.Records.Count, m.Points));
            Assert.NotNull(m.Spans[0].GetTagItem("error.type"));
            AssertOneCall(m);
        }

        Assert.Equal("28P01", wrong.Spans[0].GetTagItem("error.type"));
    }

    /// <summary>SV12: MySqlConnector exports one span per command; a successful open exports none; a failed open keeps one ERROR span and one record.</summary>
    [DatabaseFact("SQL_TEST_MYSQL")]
    public async Task SV12_MySqlConnector_One_Span_Per_Command_And_A_Failed_Open_Is_Kept()
    {
        var (host, port, user, password, database) = Url("SQL_TEST_MYSQL");
        using var pipeline = BuildPipeline(out var exported, out var metrics, out var logs);
        var cs = new MySqlConnectionStringBuilder { Server = host, Port = (uint)port, UserID = user, Password = password, Database = database, ConnectionTimeout = 10 }.ConnectionString;
        async Task Select(string connectionString, string sql)
        {
            await using var connection = new MySqlConnection(connectionString);
            await connection.OpenAsync();
            await using var command = new MySqlCommand(sql, connection);
            await command.ExecuteScalarAsync();
        }

        var first = await Measure("dotnet MySqlConnector|first open + SELECT 1", pipeline, exported, metrics, logs, () => Select(cs, "SELECT 1"));
        var pooled = await Measure("dotnet MySqlConnector|pooled open + SELECT 1", pipeline, exported, metrics, logs, () => Select(cs, "SELECT 1"));
        var failed = await Measure("dotnet MySqlConnector|failed command", pipeline, exported, metrics, logs, () => Select(cs, "SELECT * FROM sm15_no_such_table"));
        var refusedCs = new MySqlConnectionStringBuilder { Server = "127.0.0.1", Port = (uint)RefusedPort(), UserID = user, Password = password, Database = database, ConnectionTimeout = 5 }.ConnectionString;
        var refused = await Measure("dotnet MySqlConnector|refused open", pipeline, exported, metrics, logs, async () =>
        {
            await using var connection = new MySqlConnection(refusedCs);
            await connection.OpenAsync();
        });
        var wrongCs = new MySqlConnectionStringBuilder { Server = host, Port = (uint)port, UserID = user, Password = "sm15-wrong", Database = database, ConnectionTimeout = 5 }.ConnectionString;
        var wrong = await Measure("dotnet MySqlConnector|open with a wrong password", pipeline, exported, metrics, logs, async () =>
        {
            await using var connection = new MySqlConnection(wrongCs);
            await connection.OpenAsync();
        });

        foreach (var m in new[] { first, pooled })
        {
            Assert.Equal(("SELECT", 0, 0, 1L), (m.Names, m.Failed, m.Records.Count, m.Points));
            AssertOneCall(m);
        }

        Assert.Equal((1, 1, 1, 1L), (failed.Spans.Count, failed.Failed, failed.Records.Count, failed.Points));
        AssertOneCall(failed);
        foreach (var m in new[] { refused, wrong })
        {
            // The failed open keeps its span (Open), ERROR, error.type and one record.
            Assert.Equal(("Open", 1, 1, 0L), (m.Names, m.Failed, m.Records.Count, m.Points));
            Assert.NotNull(m.Spans[0].GetTagItem("error.type"));
            AssertOneCall(m);
        }

        Assert.Equal("1045", wrong.Spans[0].GetTagItem("error.type"));
    }

    /// <summary>SV12: StackExchange.Redis exports one span per command (success and failure).</summary>
    [RedisFact]
    public async Task SV12_StackExchangeRedis_One_Span_Per_Command()
    {
        var value = Environment.GetEnvironmentVariable(RedisFactAttribute.Variable);
        Assert.False(string.IsNullOrEmpty(value));
        var uri = new Uri(value!);
        var options = new ConfigurationOptions { AbortOnConnectFail = true, ConnectTimeout = 10000 };
        options.EndPoints.Add(uri.Host, uri.Port);
        options.Password = Uri.UnescapeDataString(uri.UserInfo.Split(':', 2)[1]);
        using var multiplexer = await ConnectionMultiplexer.ConnectAsync(options);
        using var pipeline = BuildPipeline(out var exported, out var metrics, out var logs, services =>
        {
            services.AddSingleton<IConnectionMultiplexer>(multiplexer);
            services.AddOtelHelperRedis();
            services.Configure<StackExchangeRedisInstrumentationOptions>(o => o.FlushInterval = TimeSpan.FromMilliseconds(50));
        });
        var db = multiplexer.GetDatabase();
        var key = $"sm15:{Guid.NewGuid():N}";
        await db.ListLeftPushAsync(key + ":list", "x");
        await Task.Delay(500);
        async Task Settled(Func<Task> call)
        {
            try
            {
                await call();
            }
            finally
            {
                // The instrumentation drains profiled commands on its own thread (FlushInterval).
                var deadline = DateTime.UtcNow.AddSeconds(10);
                while (DateTime.UtcNow < deadline && !exported.Any(a => a.Source.Name == Tracing.DbSpanRules.StackExchangeRedisSource))
                {
                    await Task.Delay(100);
                }

                await Task.Delay(300);
            }
        }

        var ok = await Measure("dotnet StackExchange.Redis|GET success", pipeline, exported, metrics, logs, () => Settled(() => db.StringGetAsync(key)));
        var failed = await Measure("dotnet StackExchange.Redis|GET failed (WRONGTYPE)", pipeline, exported, metrics, logs, () => Settled(() => db.StringGetAsync(key + ":list")));
        Assert.Equal("GET", ok.Names);
        // Upstream marks no Redis failure (the documented gap): one span, Unset, no record.
        Assert.Equal(("GET", 0, 0), (failed.Names, failed.Failed, failed.Records.Count));
    }

    private static ServiceProvider BuildPipeline(out List<Activity> exported, out List<MetricSnapshot> metrics, out LogCapture logs, Action<IServiceCollection>? extra = null)
    {
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "sm15";
            o.OtelCollectorEndpoint = "http://localhost:4317";
            o.PrometheusMetricsPort = 0;
        });
        services.AddOtelHelperSql();
        extra?.Invoke(services);
        var spans = new List<Activity>();
        var points = new List<MetricSnapshot>();
        var records = new LogCapture();
        services.ConfigureOpenTelemetryTracerProvider(b => b.AddSource(ParentSource).AddInMemoryExporter(spans));
        services.ConfigureOpenTelemetryMeterProvider(b => b.AddInMemoryExporter(points));
        services.ConfigureOpenTelemetryLoggerProvider(b => b.AddProcessor(records));
        var provider = services.BuildServiceProvider();
        provider.GetRequiredService<Microsoft.Extensions.Logging.ILoggerFactory>();
        provider.GetRequiredService<TracerProvider>();
        provider.GetRequiredService<MeterProvider>();
        exported = spans;
        metrics = points;
        logs = records;
        return provider;
    }
}
