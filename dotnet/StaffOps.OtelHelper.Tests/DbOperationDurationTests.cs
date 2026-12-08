using System.Collections.Concurrent;
using System.Diagnostics;
using System.Diagnostics.Metrics;
using Microsoft.Extensions.DependencyInjection;
using OpenTelemetry;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Metrics;
using StaffOps.OtelHelper.Sql;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Contract task A55 (design amendment 2026-12-01): the helper's <c>db.client.operation.duration</c>
/// for Npgsql and MySqlConnector, recorded from the driver's command activity, sampled or not, and
/// the views on the driver and SqlClient instruments. Activities come from test sources named
/// after the drivers; the real drivers run in <see cref="SqlDriverIntegrationTests"/>. In the
/// <c>EnvVarTests</c> collection: no other test listens to these names while one runs.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class DbOperationDurationTests : IDisposable
{
    private static readonly string[] Variables = { "OTEL_TRACES_SAMPLER", "OTEL_TRACES_EXPORTER", "OTEL_METRICS_EXPORTER" };

    public DbOperationDurationTests() => Clear();

    public void Dispose() => Clear();

    private static void Clear()
    {
        foreach (var variable in Variables)
        {
            Environment.SetEnvironmentVariable(variable, null);
        }
    }

    /// <summary>Every measurement of the helper's instrument, with its tags.</summary>
    private sealed class Points : IDisposable
    {
        private readonly MeterListener _listener = new();

        public Points()
        {
            _listener.InstrumentPublished = (instrument, listener) =>
            {
                if (instrument.Meter.Name == DbOperationDuration.MeterName && instrument.Name == DbOperationDuration.InstrumentName)
                {
                    listener.EnableMeasurementEvents(instrument);
                }
            };
            _listener.SetMeasurementEventCallback<double>((_, value, tags, _) =>
                All.Enqueue((value, tags.ToArray().ToDictionary(t => t.Key, t => t.Value))));
            _listener.Start();
        }

        public ConcurrentQueue<(double Value, Dictionary<string, object?> Tags)> All { get; } = new();

        public void Dispose() => _listener.Dispose();
    }

    private static Activity Start(ActivitySource source, string name, params (string Key, object? Value)[] tags)
    {
        var activity = source.StartActivity(name, ActivityKind.Client);
        Assert.NotNull(activity);
        foreach (var (key, value) in tags)
        {
            activity!.SetTag(key, value);
        }

        return activity!;
    }

    private static ActivityListener RecordAll(string sourceName)
    {
        var listener = new ActivityListener
        {
            ShouldListenTo = s => s.Name == sourceName,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        return listener;
    }

    // ── attributes ─────────────────────────────────────────────────────────

    [Fact]
    public void Npgsql_Success_Point_Has_The_Connection_Keys_And_No_Operation_Or_Text()
    {
        using var points = new Points();
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        var activity = Start(source, "postgresql",
            ("db.query.text", "SELECT 1"), ("db.system.name", "postgresql"), ("db.namespace", "orders"),
            ("server.address", "db.local"), ("server.port", 6432), ("db.operation.name", "SELECT"), ("db.query.summary", "SELECT"));
        activity.Stop();

        var point = Assert.Single(points.All);
        Assert.Equal(activity.Duration.TotalSeconds, point.Value);
        Assert.Equal(new Dictionary<string, object?>
        {
            ["db.system.name"] = "postgresql", ["db.namespace"] = "orders", ["server.address"] = "db.local", ["server.port"] = 6432,
        }, point.Tags);
    }

    [Theory]
    [InlineData("db.local", 5432)]
    [InlineData("10.0.0.1", 5432)]
    [InlineData("/var/run/postgresql", null)]
    [InlineData("@abstract", null)]
    public void Npgsql_Default_Port_Is_Filled_On_Tcp_Only(string address, int? port)
    {
        using var source = new ActivitySource("a55-ports");
        using var listener = RecordAll("a55-ports");
        using var activity = Start(source, "x", ("db.system.name", "postgresql"), ("server.address", address));

        var tags = DbOperationDuration.Tags(activity).ToArray().ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal(port, tags.TryGetValue("server.port", out var value) ? value : null);
    }

    [Theory]
    [InlineData(null, 3306)]
    [InlineData("ip_tcp", 3306)]
    [InlineData("unix", null)]
    [InlineData("pipe", null)]
    public void MySql_Default_Port_Follows_The_Transport(string? transport, int? port)
    {
        AssertMySqlPort("net.transport", transport, port);
    }

    [Theory]
    [InlineData("tcp", 3306)]
    [InlineData("unix", null)]
    public void MySql_Default_Port_Reads_The_Stable_Transport_Key(string transport, int? port)
    {
        AssertMySqlPort("network.transport", transport, port);
    }

    private static void AssertMySqlPort(string transportKey, string? transport, int? port)
    {
        using var source = new ActivitySource("a55-mysql-ports");
        using var listener = RecordAll("a55-mysql-ports");
        using var activity = Start(source, "Execute", ("db.system", "mysql"), ("net.peer.name", "db"), (transportKey, transport));

        var tags = DbOperationDuration.Tags(activity).ToArray().ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal(port, tags.TryGetValue("server.port", out var value) ? value : null);
        Assert.Equal("mysql", tags["db.system.name"]);
        Assert.Equal("db", tags["server.address"]);
    }

    [Fact]
    public void Legacy_Keys_Map_To_The_Stable_Ones_And_Port_Types_Are_Read()
    {
        using var source = new ActivitySource("a55-legacy");
        using var listener = RecordAll("a55-legacy");
        using var activity = Start(source, "Execute",
            ("db.system", "mysql"), ("db.name", "shop"), ("net.peer.name", "db"), ("net.peer.port", 3307u));

        var tags = DbOperationDuration.Tags(activity).ToArray().ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal(new Dictionary<string, object?>
        {
            ["db.system.name"] = "mysql", ["db.namespace"] = "shop", ["server.address"] = "db", ["server.port"] = 3307,
        }, tags);
        Assert.DoesNotContain("db.system", tags.Keys);
        Assert.DoesNotContain("db.name", tags.Keys);

        activity.SetTag("net.peer.port", 70000L);
        Assert.Equal(3306, DbOperationDuration.Tags(activity).ToArray().ToDictionary(t => t.Key, t => t.Value)["server.port"]);
        activity.SetTag("net.peer.port", "3308");
        Assert.Equal(3308, DbOperationDuration.Tags(activity).ToArray().ToDictionary(t => t.Key, t => t.Value)["server.port"]);
        activity.SetTag("net.peer.port", 3309L);
        Assert.Equal(3309, DbOperationDuration.Tags(activity).ToArray().ToDictionary(t => t.Key, t => t.Value)["server.port"]);
        // Out of 1-65535 in any type: ignored, the default applies.
        foreach (object bad in new object[] { 0, 70000, 0u, "0", "70000", -1L })
        {
            activity.SetTag("net.peer.port", bad);
            Assert.Equal(3306, DbOperationDuration.Tags(activity).ToArray().ToDictionary(t => t.Key, t => t.Value)["server.port"]);
        }
    }

    [Fact]
    public void Failure_Carries_The_Drivers_Error_Type_And_Status_Code_Or_Other()
    {
        using var source = new ActivitySource("a55-failure");
        using var listener = RecordAll("a55-failure");

        using var withCode = Start(source, "x", ("db.system.name", "postgresql"), ("error.type", "22P02"), ("db.response.status_code", "22P02"));
        withCode.SetStatus(ActivityStatusCode.Error);
        var tags = DbOperationDuration.Tags(withCode).ToArray().ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal("22P02", tags["error.type"]);
        Assert.Equal("22P02", tags["db.response.status_code"]);

        // MySqlConnector 2.6's legacy mode writes an int code and the exception type: the number is the
        // error.type, as in 3.0 and in the other languages (owner, Q6, 2026-12-07).
        using var intCode = Start(source, "x", ("db.system", "mysql"), ("error.type", "MySqlConnector.MySqlException"), ("db.response.status_code", 1146));
        tags = DbOperationDuration.Tags(intCode).ToArray().ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal("1146", tags["error.type"]);
        Assert.Equal("1146", tags["db.response.status_code"]);

        using var timeout = Start(source, "x", ("db.system", "mysql"), ("error.type", "MySqlConnector.MySqlException"), ("db.response.status_code", -1));
        tags = DbOperationDuration.Tags(timeout).ToArray().ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal("timeout", tags["error.type"]);
        Assert.DoesNotContain("db.response.status_code", tags.Keys);

        using var bare = Start(source, "x", ("db.system.name", "postgresql"), ("error.type", ""));
        bare.SetStatus(ActivityStatusCode.Error);
        tags = DbOperationDuration.Tags(bare).ToArray().ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal("_OTHER", tags["error.type"]);
        Assert.DoesNotContain("db.response.status_code", tags.Keys);

        using var ok = Start(source, "x", ("db.system.name", "postgresql"), ("db.response.status_code", "00000"));
        tags = DbOperationDuration.Tags(ok).ToArray().ToDictionary(t => t.Key, t => t.Value);
        Assert.DoesNotContain("error.type", tags.Keys);
        Assert.DoesNotContain("db.response.status_code", tags.Keys);
    }

    [Fact]
    public void Only_Command_Activities_Are_Operations()
    {
        using var npgsql = new ActivitySource(DbMetricViews.NpgsqlMeter);
        using var mysql = new ActivitySource(DbMetricViews.MySqlConnectorMeter);
        using var other = new ActivitySource("a55-other");
        using var l1 = RecordAll(DbMetricViews.NpgsqlMeter);
        using var l2 = RecordAll(DbMetricViews.MySqlConnectorMeter);
        using var l3 = RecordAll("a55-other");

        bool IsCommand(ActivitySource source, string name, params (string Key, object? Value)[] tags)
        {
            using var activity = Start(source, name, tags);
            return DbOperationDuration.IsCommand(activity);
        }

        Assert.True(IsCommand(npgsql, "postgresql", ("db.query.text", "SELECT 1")));
        Assert.True(IsCommand(npgsql, "COPY", ("db.operation.name", "COPY")));
        Assert.False(IsCommand(npgsql, "CONNECT orders", ("db.system.name", "postgresql")));
        Assert.True(IsCommand(mysql, "Execute"));
        Assert.False(IsCommand(mysql, "Open"));
        Assert.False(IsCommand(other, "Execute", ("db.query.text", "SELECT 1")));
    }

    // ── sampling independence ──────────────────────────────────────────────

    [Fact]
    public void An_Activity_Nobody_Sampled_Is_Created_With_All_Data_Unrecorded_And_Marked()
    {
        using var points = new Points();
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        var activity = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.system.name", "postgresql"));
        Assert.True(activity.IsAllDataRequested);
        Assert.False(activity.Recorded);
        Assert.True(DbOperationDuration.IsForced(activity));
        activity.Stop();

        Assert.Single(points.All);
    }

    [Fact]
    public void A_Sampled_Activity_Is_Not_Marked()
    {
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var recorder = lease.Recorder;
        using var listener = RecordAll(DbMetricViews.NpgsqlMeter);
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        using var activity = Start(source, "postgresql");
        Assert.True(activity.Recorded);
        Assert.False(DbOperationDuration.IsForced(activity));
    }

    [Fact]
    public void Suppressed_Instrumentation_Creates_No_Activity()
    {
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        using (SuppressInstrumentationScope.Begin())
        {
            Assert.Null(source.StartActivity("suppressed"));
        }

        using var parentId = source.StartActivity("with-parent-id", ActivityKind.Client, "00-0123456789abcdef0123456789abcdef-0123456789abcdef-00");
        Assert.NotNull(parentId);
    }

    [Fact]
    public void Other_Sources_Are_Not_Listened_To()
    {
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);

        Assert.Null(source.StartActivity("not-listened"));
    }

    [Fact]
    public void A_Forced_Failed_Span_Is_Sanitized_But_Writes_No_Exception_Record()
    {
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
        var records = new List<string>();
        var logger = new RecordingLogger(records);
        var processor = new SanitizingProcessor(new TestDiagnostics().Sink) { ExceptionLogger = () => logger };

        var activity = Start(source, "postgresql", ("db.query.text", "SELECT 'a55-secret'"));
        try
        {
            throw new InvalidOperationException("a55-secret text");
        }
        catch (InvalidOperationException e)
        {
            activity.AddException(e);
        }

        activity.SetStatus(ActivityStatusCode.Error, "a55-secret text");
        activity.Stop();
        processor.OnEnd(activity);

        Assert.Empty(records);
        Assert.Null(activity.StatusDescription);
        Assert.Equal("SELECT ?", activity.GetTagItem("db.query.text"));
        Assert.DoesNotContain(activity.Events.SelectMany(e => e.Tags), t => t.Key == "exception.message");
        // No summary and no rename for a span that is never exported (the per-command parse).
        Assert.Null(activity.GetTagItem("db.query.summary"));
        Assert.Equal("postgresql", activity.DisplayName);
    }

    [Fact]
    public void The_Debug_Marker_Skips_A_Forced_Root()
    {
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
        using var forced = Start(source, "postgresql");
        Assert.True(DbOperationDuration.IsForced(forced));

        new DebugMarkerProcessor().OnStart(forced);

        Assert.Null(forced.GetTagItem("debug"));
    }

    private sealed class RecordingLogger : Microsoft.Extensions.Logging.ILogger
    {
        private readonly List<string> _records;

        public RecordingLogger(List<string> records) => _records = records;

        public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;

        public bool IsEnabled(Microsoft.Extensions.Logging.LogLevel logLevel) => true;

        public void Log<TState>(Microsoft.Extensions.Logging.LogLevel logLevel, Microsoft.Extensions.Logging.EventId eventId, TState state, Exception? exception, Func<TState, Exception?, string> formatter)
            => _records.Add(formatter(state, exception));
    }

    // ── MySqlConnector's late failure tags ─────────────────────────────────

    [Fact]
    public void MySql_Success_Is_Deferred_Past_The_Grace_And_A_Late_Failure_Is_Seen()
    {
        long now = 0;
        using var points = new Points();
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter }, () => now);
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);

        var late = Start(source, "Execute", ("db.system.name", "mysql"), ("server.address", "db"));
        late.Stop();
        // As MySqlConnector 2.6: the catch tags the stopped activity (CommandExecutor).
        late.SetTag("error.type", "1146").SetTag("db.response.status_code", "1146").SetStatus(ActivityStatusCode.Error);
        var ok = Start(source, "Execute", ("db.system.name", "mysql"), ("server.address", "db"));
        ok.Stop();

        Assert.Equal(2, recorder.PendingCount);
        recorder.Drain(force: false);
        Assert.Empty(points.All);

        now += (long)(DbOperationDuration.Grace.TotalSeconds * Stopwatch.Frequency);
        recorder.Drain(force: false);
        Assert.Equal(0, recorder.PendingCount);
        var all = points.All.ToList();
        Assert.Equal(2, all.Count);
        Assert.Equal("1146", all[0].Tags["error.type"]);
        Assert.Equal("1146", all[0].Tags["db.response.status_code"]);
        Assert.DoesNotContain("error.type", all[1].Tags.Keys);
    }

    [Fact]
    public void MySql_Failure_Tagged_Before_The_Stop_Is_Recorded_At_Once()
    {
        using var points = new Points();
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter }, () => 0);
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);

        var failed = Start(source, "Execute", ("db.system.name", "mysql"));
        failed.SetTag("error.type", "1062").SetStatus(ActivityStatusCode.Error);
        failed.Stop();

        Assert.Equal(0, recorder.PendingCount);
        Assert.Equal("1062", Assert.Single(points.All).Tags["error.type"]);
        var open = Start(source, "Open");
        open.Stop();
        Assert.Equal(0, recorder.PendingCount);
    }

    [Fact]
    public void Dispose_Records_Every_Pending_Activity_And_Stops_Listening()
    {
        using var points = new Points();
        var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter }, () => 0);
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);
        Start(source, "Execute", ("db.system.name", "mysql")).Stop();
        Assert.Equal(1, recorder.PendingCount);

        lease.Dispose();
        lease.Dispose();
        Assert.Null(DbOperationDuration.Current);

        Assert.Single(points.All);
        Assert.Null(source.StartActivity("after-dispose"));
    }

    [Fact]
    public void The_Timer_Stops_When_Nothing_Is_Pending_And_Restarts()
    {
        long now = 0;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter }, () => now);
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);
        Assert.False(recorder.TimerRunning);

        Start(source, "Execute").Stop();
        Assert.True(recorder.TimerRunning);
        recorder.Drain(force: false);
        Assert.True(recorder.TimerRunning); // still pending (inside the grace)
        now += (long)(DbOperationDuration.Grace.TotalSeconds * Stopwatch.Frequency);
        recorder.Drain(force: false);
        Assert.False(recorder.TimerRunning);

        Start(source, "Execute").Stop();
        Assert.True(recorder.TimerRunning);
    }

    [Fact]
    public void A_Deferred_Point_Has_Its_Own_Commands_Exemplar_Not_The_Timers()
    {
        // A60: each deferred point is recorded inside its own command's start context; the timer
        // (created while the first command was current) never lends its context to another point.
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter });
        using var listener = RecordAll(DbMetricViews.MySqlConnectorMeter);
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);

        var first = Start(source, "Execute", ("db.namespace", "first"));
        Assert.True(first.Recorded);
        first.Stop();
        var second = Start(source, "Execute", ("db.namespace", "second"));
        second.Stop();
        Assert.Equal(2, lease.Recorder.PendingCount);

        var deadline = DateTime.UtcNow.AddSeconds(5);
        while (lease.Recorder.PendingCount > 0 && DateTime.UtcNow < deadline)
        {
            Thread.Sleep(20);
        }

        meterProvider.ForceFlush();
        var spans = ExemplarSpans(exported);
        Assert.Equal(new[] { first.SpanId }, spans["first"]);
        Assert.Equal(new[] { second.SpanId }, spans["second"]);
        Assert.Equal(first.TraceId, ExemplarTraceIds(exported)["first"].Single());
    }

    [Fact]
    public void A_Command_Started_And_Stopped_Under_SuppressFlow_Names_Its_Span_And_Starts_The_Timer()
    {
        // The minimal context is built inside ExecutionContext.Run, which works under a suppressed
        // flow; the deferred stop creates the timer under that suppressed flow too (it threw there
        // before the A60 fix round, a false "point dropped" warning).
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter, DbMetricViews.MySqlConnectorMeter });
        using var npgsqlListener = RecordAll(DbMetricViews.NpgsqlMeter);
        using var mysqlListener = RecordAll(DbMetricViews.MySqlConnectorMeter);
        using var parentSource = new ActivitySource("a60-parent-suppressed");
        using var parentListener = RecordAll("a60-parent-suppressed");
        using var npgsql = new ActivitySource(DbMetricViews.NpgsqlMeter);
        using var mysql = new ActivitySource(DbMetricViews.MySqlConnectorMeter);
        DbOperationDuration.ReportFailure(new TestDiagnostics().Sink); // a leftover of another test

        using var parent = parentSource.StartActivity("parent")!;
        Activity immediate;
        Activity deferred;
        using (ExecutionContext.SuppressFlow())
        {
            immediate = Start(npgsql, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "immediate"));
            Assert.IsType<ExecutionContext>(immediate.GetCustomProperty(DbOperationDuration.ContextProperty));
            Activity.Current = parent;
            immediate.Stop();
            deferred = Start(mysql, "Execute", ("db.namespace", "deferred"));
            Activity.Current = parent;
            deferred.Stop();
            Assert.True(lease.Recorder.TimerRunning);
        }

        Assert.False(DbOperationDuration.ReportFailure(new TestDiagnostics().Sink));
        var deadline = DateTime.UtcNow.AddSeconds(5);
        while (lease.Recorder.PendingCount > 0 && DateTime.UtcNow < deadline)
        {
            Thread.Sleep(20);
        }

        Assert.Equal(0, lease.Recorder.PendingCount);
        meterProvider.ForceFlush();
        var spans = ExemplarSpans(exported);
        Assert.Equal(new[] { immediate.SpanId }, spans["immediate"]);
        Assert.Equal(new[] { deferred.SpanId }, spans["deferred"]);
        Assert.False(DbOperationDuration.ReportFailure(new TestDiagnostics().Sink));
    }

    [Fact]
    public void A_Point_Whose_Start_The_Listener_Did_Not_See_Falls_Back()
    {
        // Each activity starts while its driver is not yet recorded (no context kept), and stops
        // after a second lease made it recorded: the immediate point uses the caller's context,
        // the deferred one none.
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var npgsqlListener = RecordAll(DbMetricViews.NpgsqlMeter);
        using var mysqlListener = RecordAll(DbMetricViews.MySqlConnectorMeter);
        using var parentSource = new ActivitySource("a60-parent-unseen");
        using var parentListener = RecordAll("a60-parent-unseen");
        using var npgsql = new ActivitySource(DbMetricViews.NpgsqlMeter);
        using var mysql = new ActivitySource(DbMetricViews.MySqlConnectorMeter);

        using var parent = parentSource.StartActivity("parent")!;
        using var first = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter });
        var immediate = Start(npgsql, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "immediate"));
        Assert.Null(immediate.GetCustomProperty(DbOperationDuration.ContextProperty));
        using var second = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        Activity.Current = parent;
        immediate.Stop();

        using var third = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        first.Dispose();
        var deferred = Start(mysql, "Execute", ("db.namespace", "deferred"));
        Assert.Null(deferred.GetCustomProperty(DbOperationDuration.ContextProperty));
        using var fourth = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter });
        Activity.Current = parent;
        deferred.Stop();
        fourth.Recorder.Drain(force: true);

        meterProvider.ForceFlush();
        var spans = ExemplarSpans(exported);
        Assert.Equal(new[] { parent.SpanId }, spans["immediate"]);
        Assert.Empty(spans["deferred"]);
    }

    [Fact]
    public void The_Context_Kept_On_An_Open_Activity_Holds_No_Async_Local_Of_The_Caller()
    {
        // Retention (A60 fix round): a full captured context pinned every async-local value of the
        // command's flow (an HttpContext, a DI scope) for as long as a reader stays open.
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
        var marker = new AsyncLocal<object?>();

        var (command, weak) = StartUnderMarker(source, marker);
        marker.Value = null;
        Activity.Current = null;
        for (var i = 0; i < 3; i++)
        {
            GC.Collect();
            GC.WaitForPendingFinalizers();
        }

        Assert.False(command.IsStopped);
        Assert.False(weak.IsAlive);
        var context = Assert.IsType<ExecutionContext>(command.GetCustomProperty(DbOperationDuration.ContextProperty));
        object? seen = "unset";
        Activity? current = null;
        ExecutionContext.Run(context, _ => { seen = marker.Value; current = Activity.Current; }, null);
        Assert.Null(seen);
        Assert.Same(command, current);
        command.Stop();
    }

    [Fact]
    public void A_Throwing_CurrentChanged_Handler_Never_Reaches_The_Driver_And_The_Point_Falls_Back()
    {
        // Building the minimal context sets Activity.Current once (previous null, current the
        // command), which raises CurrentChanged; a handler that throws there must not escape into
        // the driver's StartActivity. The point then uses the caller's context (the parent).
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        using var listener = RecordAll(DbMetricViews.NpgsqlMeter);
        using var parentSource = new ActivitySource("a60-parent-throwing");
        using var parentListener = RecordAll("a60-parent-throwing");
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
        var diagnostics = new TestDiagnostics();
        DbOperationDuration.ReportFailure(diagnostics.Sink); // a leftover of another test
        var thrown = 0;
        void Throwing(object? sender, ActivityChangedEventArgs e)
        {
            if (e.Previous is null && e.Current?.Source.Name == DbMetricViews.NpgsqlMeter)
            {
                thrown++;
                throw new InvalidOperationException("a60-handler-secret");
            }
        }

        using var parent = parentSource.StartActivity("parent")!;
        Activity command;
        Activity.CurrentChanged += Throwing;
        try
        {
            command = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "throwing"));
            Assert.Null(command.GetCustomProperty(DbOperationDuration.ContextProperty));
            Assert.Same(command, Activity.Current);
            Activity.Current = parent;
            command.Stop();
        }
        finally
        {
            Activity.CurrentChanged -= Throwing;
        }

        Assert.Equal(1, thrown);
        meterProvider.ForceFlush();
        Assert.Equal(new[] { parent.SpanId }, ExemplarSpans(exported)["throwing"]);
        Assert.True(DbOperationDuration.ReportFailure(diagnostics.Sink));
        Assert.False(DbOperationDuration.ReportFailure(diagnostics.Sink));
        var line = Assert.Single(diagnostics.Lines);
        Assert.Contains("InvalidOperationException", line, StringComparison.Ordinal);
        Assert.Contains("without its exemplar", line, StringComparison.Ordinal);
        Assert.DoesNotContain("a60-handler-secret", diagnostics.Text, StringComparison.Ordinal);
    }

    [Fact]
    public void When_The_Clean_Context_Cannot_Be_Built_Points_Use_The_Callers_Context()
    {
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        using var listener = RecordAll(DbMetricViews.NpgsqlMeter);
        using var parentSource = new ActivitySource("a60-parent-noclean");
        using var parentListener = RecordAll("a60-parent-noclean");
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
        DbOperationDuration.ReportFailure(new TestDiagnostics().Sink);
        var factory = DbOperationDuration.CleanFactory;
        DbOperationDuration.CleanFactory = () => throw new NotSupportedException("a60-no-thread");
        DbOperationDuration.ResetCleanContext();
        try
        {
            using var parent = parentSource.StartActivity("parent")!;
            for (var i = 0; i < 2; i++)
            {
                var command = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "noclean"));
                Assert.Null(command.GetCustomProperty(DbOperationDuration.ContextProperty));
                Activity.Current = parent;
                command.Stop();
            }

            Assert.Null(DbOperationDuration.CleanContext());
            meterProvider.ForceFlush();
            Assert.Equal(new[] { parent.SpanId }, ExemplarSpans(exported)["noclean"]);
            var diagnostics = new TestDiagnostics();
            Assert.True(DbOperationDuration.ReportFailure(diagnostics.Sink));
            Assert.Contains("NotSupportedException", diagnostics.Text, StringComparison.Ordinal);
            Assert.False(DbOperationDuration.ReportFailure(diagnostics.Sink)); // built (and reported) once
        }
        finally
        {
            DbOperationDuration.CleanFactory = factory;
            DbOperationDuration.ResetCleanContext();
        }

        Assert.NotNull(DbOperationDuration.CleanContext());
    }

    [Fact]
    public void A_MySqlConnector_Activity_That_Is_Not_A_Command_Keeps_No_Context()
    {
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter });
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);

        var open = Start(source, "Open");
        Assert.Null(open.GetCustomProperty(DbOperationDuration.ContextProperty));
        open.Stop();
        var execute = Start(source, "Execute");
        Assert.IsType<ExecutionContext>(execute.GetCustomProperty(DbOperationDuration.ContextProperty));
        execute.Stop();
        Assert.Null(execute.GetCustomProperty(DbOperationDuration.ContextProperty));
        lease.Recorder.Drain(force: true);
    }

    [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
    private static (Activity Command, WeakReference Weak) StartUnderMarker(ActivitySource source, AsyncLocal<object?> marker)
    {
        var value = new byte[1024 * 1024];
        marker.Value = value;
        var command = Start(source, "postgresql", ("db.query.text", "SELECT 1"));
        return (command, new WeakReference(value));
    }

    private sealed class Throwing
    {
        public override string ToString() => throw new InvalidOperationException("a55-secret-text");
    }

    [Fact]
    public void A_Lost_Point_Is_Reported_Once_Without_The_Exception_Text()
    {
        var diagnostics = new TestDiagnostics();
        using (var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter }, diagnostics.Sink))
        {
            using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
            var activity = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.system.name", new Throwing()));
            activity.Stop(); // the tag read throws inside the listener: the driver's call is not affected
            Assert.Empty(diagnostics.Lines);
        }

        var line = Assert.Single(diagnostics.Lines);
        Assert.StartsWith("otelhelper: WARN database duration:", line, StringComparison.Ordinal);
        Assert.Contains("InvalidOperationException", line, StringComparison.Ordinal);
        Assert.DoesNotContain("a55-secret-text", line, StringComparison.Ordinal);
        Assert.False(DbOperationDuration.ReportFailure(diagnostics.Sink)); // reported once
    }

    [Fact]
    public void A_Failure_Is_Reported_At_The_Next_Acquire()
    {
        DbOperationDuration.MarkFailed(new FormatException());
        Assert.False(DbOperationDuration.ReportFailure(null)); // no sink: kept for the next one
        var diagnostics = new TestDiagnostics();
        using (DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter }, diagnostics.Sink))
        {
            Assert.Contains("FormatException", Assert.Single(diagnostics.Lines), StringComparison.Ordinal);
        }
    }

    [Fact]
    public void The_Recorder_Is_Process_Wide_And_Reference_Counted()
    {
        var a = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var b = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter });
        Assert.Same(a.Recorder, b.Recorder);
        Assert.Equal(new[] { "MySqlConnector", "Npgsql" }, a.Recorder.ActiveDrivers.OrderBy(d => d, StringComparer.Ordinal));
        using var npgsql = new ActivitySource(DbMetricViews.NpgsqlMeter);
        using var mysql = new ActivitySource(DbMetricViews.MySqlConnectorMeter);

        a.Dispose();
        Assert.Same(b.Recorder, DbOperationDuration.Current);
        Assert.Null(npgsql.StartActivity("released"));
        using (var still = mysql.StartActivity("Execute"))
        {
            Assert.NotNull(still);
        }

        b.Dispose();
        Assert.Null(DbOperationDuration.Current);
        Assert.Null(mysql.StartActivity("gone"));
        DbOperationDuration.DrainAll(); // nothing held: no-op
    }

    [Fact]
    public void Two_Providers_In_One_Process_Count_Each_Command_Once_Each()
    {
        var (first, exported1) = Build(sql: true);
        var (second, exported2) = Build(sql: true);
        using (second)
        {
            using (first)
            {
                EmitNpgsqlCommand();
                first.GetRequiredService<MeterProvider>().ForceFlush();
                second.GetRequiredService<MeterProvider>().ForceFlush();
                Assert.Equal(1, Count(exported1));
                Assert.Equal(1, Count(exported2));
            }

            EmitNpgsqlCommand();
            second.GetRequiredService<MeterProvider>().ForceFlush();
            Assert.Equal(2, Count(exported2)); // cumulative: one more, not two
        }

        Assert.Null(DbOperationDuration.Current);
    }

    private static long Count(List<MetricSnapshot> exported)
    {
        var last = exported.Last(m => m.MeterName == DbOperationDuration.MeterName && m.Name == DbOperationDuration.InstrumentName);
        return last.MetricPoints.Sum(p => p.GetHistogramCount());
    }

    [Fact]
    public void ForceFlushOtelHelper_Records_The_Pending_Points()
    {
        var (provider, _) = Build(sql: true);
        using (provider)
        {
            using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);
            Start(source, "Execute", ("db.system", "mysql")).Stop();
            Assert.Equal(1, DbOperationDuration.Current!.PendingCount);

            provider.ForceFlushOtelHelper(2000);

            Assert.Equal(0, DbOperationDuration.Current!.PendingCount);
        }
    }

    [Fact]
    public void Always_Off_Exports_No_Driver_Span()
    {
        Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", "always_off");
        var spans = new List<Activity>();
        var (provider, exported) = Build(sql: true, after: s => s.ConfigureOpenTelemetryTracerProvider(b => b.AddInMemoryExporter(spans)));
        using (provider)
        {
            EmitNpgsqlCommand();
            provider.GetRequiredService<TracerProvider>().ForceFlush();
            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }

        Assert.Empty(spans);
        Assert.Equal(1, Count(exported));
    }

    [Fact]
    public void The_Timer_Records_Deferred_Activities()
    {
        using var points = new Points();
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter });
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);
        Start(source, "Execute", ("db.system.name", "mysql")).Stop();

        var deadline = DateTime.UtcNow.AddSeconds(5);
        while (points.All.IsEmpty && DateTime.UtcNow < deadline)
        {
            Thread.Sleep(20);
        }

        Assert.Single(points.All);
        Assert.Equal(0, recorder.PendingCount);
    }

    [Fact]
    public void Pending_Activities_Are_Bounded()
    {
        using var points = new Points();
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.MySqlConnectorMeter }, () => 0);
        var recorder = lease.Recorder;
        using var source = new ActivitySource(DbMetricViews.MySqlConnectorMeter);
        for (var i = 0; i < DbOperationDuration.MaxPending + 3; i++)
        {
            Start(source, "Execute").Stop();
        }

        Assert.Equal(DbOperationDuration.MaxPending, recorder.PendingCount);
        Assert.Equal(3, points.All.Count);
    }

    // ── exemplars (A43) ────────────────────────────────────────────────────

    [Fact]
    public void Exemplar_Is_The_Command_Span_Wherever_The_Driver_Stops_Its_Activity()
    {
        var exported = new List<Metric>();
        using var meterProvider = Sdk.CreateMeterProviderBuilder()
            .AddMeter(DbOperationDuration.MeterName)
            .SetExemplarFilter(ExemplarFilterType.TraceBased)
            .AddInMemoryExporter(exported)
            .Build();
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var recorder = lease.Recorder;
        using var listener = RecordAll(DbMetricViews.NpgsqlMeter);
        using var parentSource = new ActivitySource("a55-parent");
        using var parentListener = RecordAll("a55-parent");
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        using var parent = parentSource.StartActivity("parent")!;
        // Stopped where it is current (Npgsql's failure path): the exemplar is the DB span.
        var inFlow = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "a"));
        inFlow.Stop();
        // Stopped after the current activity went back to the parent (Npgsql's success path):
        // still the DB span since A60 (it was the parent before).
        var outOfFlow = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "b"));
        Activity.Current = parent;
        outOfFlow.Stop();
        meterProvider.ForceFlush();

        var metric = Assert.Single(exported, m => m.Name == DbOperationDuration.InstrumentName);
        var spans = new Dictionary<string, ActivitySpanId>();
        foreach (ref readonly var point in metric.GetMetricPoints())
        {
            string? ns = null;
            foreach (var tag in point.Tags)
            {
                if (tag.Key == "db.namespace")
                {
                    ns = (string?)tag.Value;
                }
            }

            Assert.True(point.TryGetExemplars(out var exemplars));
            foreach (ref readonly var exemplar in exemplars)
            {
                spans[ns!] = exemplar.SpanId;
            }
        }

        Assert.Equal(inFlow.SpanId, spans["a"]);
        Assert.Equal(outOfFlow.SpanId, spans["b"]);
        Assert.Equal(new[] { 0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10 }, DbOperationDuration.Buckets);
    }

    [Fact]
    public async Task Npgsql_Success_Stopped_After_An_Await_Has_The_Command_Span_As_Exemplar()
    {
        // A60, the measured defect: Npgsql starts the command activity inside its async
        // ExecuteReader and stops it from the reader in the caller's flow, where Activity.Current
        // is the parent again. Before A60 the point's exemplar was the parent span.
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        using var listener = RecordAll(DbMetricViews.NpgsqlMeter);
        using var parentSource = new ActivitySource("a60-parent");
        using var parentListener = RecordAll("a60-parent");
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        using var parent = parentSource.StartActivity("demo.order.process", ActivityKind.Internal)!;
        async Task<Activity> ExecuteReaderAsync()
        {
            await Task.Yield();
            return Start(source, "INSERT orders", ("db.query.text", "INSERT INTO orders VALUES (1)"), ("db.namespace", "orders"));
        }

        var command = await ExecuteReaderAsync();
        Assert.Same(parent, Activity.Current);
        Assert.Equal(parent.SpanId, command.ParentSpanId);
        command.Stop();
        Assert.Same(parent, Activity.Current);
        meterProvider.ForceFlush();

        var spans = ExemplarSpans(exported);
        Assert.Equal(new[] { command.SpanId }, spans["orders"]);
        Assert.Equal(command.TraceId, ExemplarTraceIds(exported)["orders"].Single());
    }

    [Fact]
    public void The_Captured_Context_Is_Not_Kept_After_The_Stop()
    {
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        using var points = new Points();
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        var command = Start(source, "postgresql", ("db.query.text", "SELECT 1"));
        Assert.IsType<ExecutionContext>(command.GetCustomProperty(DbOperationDuration.ContextProperty));
        command.Stop();
        Assert.Null(command.GetCustomProperty(DbOperationDuration.ContextProperty));

        // Not a command (Npgsql's CONNECT activity): no point, and the context is dropped too.
        var connect = Start(source, "CONNECT");
        connect.Stop();
        Assert.Null(connect.GetCustomProperty(DbOperationDuration.ContextProperty));
        Assert.Single(points.All);
        Assert.True(DbOperationDuration.IsForced(command));
    }

    [Fact]
    public void An_Unsampled_Command_Has_No_Exemplar_Under_The_Trace_Based_Filter()
    {
        // The trace-based filter now follows the command's own Recorded flag: an unrecorded
        // (forced) command span is never exported, so its point names no span, even when a
        // recorded parent is current where the driver stops it.
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        using var parentSource = new ActivitySource("a60-parent-unsampled");
        using var parentListener = RecordAll("a60-parent-unsampled");
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        using var parent = parentSource.StartActivity("parent")!;
        // Started as a root: under a recorded in-process parent a propagation-only child inherits
        // the parent's Recorded flag.
        Activity.Current = null;
        var command = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "unsampled"));
        Assert.False(command.Recorded);
        Activity.Current = parent;
        command.Stop();
        meterProvider.ForceFlush();

        Assert.Empty(ExemplarSpans(exported)["unsampled"]);
    }

    [Fact]
    public void An_Unsampled_Command_Under_A_Recorded_Parent_Is_Unrecorded_And_Has_No_Exemplar()
    {
        // A forced activity under a recorded in-process parent inherited the parent's Recorded
        // flag at start (runtime Activity.Start); the helper clears it as the SDK does for a span
        // it drops, so the point names no span and no exporter takes the activity.
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        using var parentSource = new ActivitySource("a60-parent-inherit");
        using var parentListener = RecordAll("a60-parent-inherit");
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        using var parent = parentSource.StartActivity("parent")!;
        Assert.True(parent.Recorded);
        var command = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "inherited"));
        Assert.True(DbOperationDuration.IsForced(command));
        Assert.False(command.Recorded);
        Assert.Equal(parent.SpanId, command.ParentSpanId);
        command.Stop();
        meterProvider.ForceFlush();

        Assert.Empty(ExemplarSpans(exported)["inherited"]);
    }

    private sealed class DropByName : Sampler
    {
        private readonly string _name;

        public DropByName(string name) => _name = name;

        public override SamplingResult ShouldSample(in SamplingParameters samplingParameters)
            => new(samplingParameters.Name == _name ? SamplingDecision.Drop : SamplingDecision.RecordAndSample);
    }

    [Fact]
    public void A_Command_The_Sampler_Drops_Under_A_Recorded_Parent_Is_Not_Exported_And_Has_No_Exemplar()
    {
        var (meterProvider, exported) = ExemplarProvider();
        using var _ = meterProvider;
        using var lease = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter });
        var spans = new List<Activity>();
        using var tracerProvider = Sdk.CreateTracerProviderBuilder()
            .AddSource("a60-tp-parent", DbMetricViews.NpgsqlMeter)
            .SetSampler(new DropByName("postgresql"))
            .AddInMemoryExporter(spans)
            .Build();
        using var parentSource = new ActivitySource("a60-tp-parent");
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);

        Activity command;
        using (var parent = parentSource.StartActivity("parent")!)
        {
            Assert.True(parent.Recorded);
            command = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.namespace", "dropped"));
            Assert.False(command.Recorded);
            command.Stop();
        }

        tracerProvider!.ForceFlush();
        meterProvider.ForceFlush();
        Assert.DoesNotContain(spans, s => s.Source.Name == DbMetricViews.NpgsqlMeter);
        Assert.Contains(spans, s => s.DisplayName == "parent");
        Assert.Empty(ExemplarSpans(exported)["dropped"]);
    }

    private static (MeterProvider Provider, List<Metric> Exported) ExemplarProvider()
    {
        var exported = new List<Metric>();
        var provider = Sdk.CreateMeterProviderBuilder()
            .AddMeter(DbOperationDuration.MeterName)
            .SetExemplarFilter(ExemplarFilterType.TraceBased)
            .AddInMemoryExporter(exported)
            .Build();
        return (provider, exported);
    }

    /// <summary>The exemplar span ids of the helper's points, by <c>db.namespace</c>.</summary>
    private static Dictionary<string, List<ActivitySpanId>> ExemplarSpans(List<Metric> exported)
        => Exemplars(exported, e => e.SpanId);

    private static Dictionary<string, List<ActivityTraceId>> ExemplarTraceIds(List<Metric> exported)
        => Exemplars(exported, e => e.TraceId);

    private static Dictionary<string, List<T>> Exemplars<T>(List<Metric> exported, Func<Exemplar, T> select)
    {
        var metric = Assert.Single(exported, m => m.Name == DbOperationDuration.InstrumentName);
        var result = new Dictionary<string, List<T>>();
        foreach (ref readonly var point in metric.GetMetricPoints())
        {
            string? ns = null;
            foreach (var tag in point.Tags)
            {
                if (tag.Key == "db.namespace")
                {
                    ns = (string?)tag.Value;
                }
            }

            var list = result[ns!] = new List<T>();
            if (point.TryGetExemplars(out var exemplars))
            {
                foreach (ref readonly var exemplar in exemplars)
                {
                    list.Add(select(exemplar));
                }
            }
        }

        return result;
    }

    // ── views ──────────────────────────────────────────────────────────────

    [Fact]
    public void Views_Keep_The_SqlClient_Keys_And_Drop_A_Driver_Duration_The_Helper_Records()
    {
        using var sqlClient = new Meter(DbMetricViews.SqlClientMeter);
        using var npgsql = new Meter(DbMetricViews.NpgsqlMeter);
        var sqlDuration = sqlClient.CreateHistogram<double>(DbOperationDuration.InstrumentName);
        var sqlOther = sqlClient.CreateCounter<long>("a55.other");
        var npgsqlDuration = npgsql.CreateHistogram<double>(DbOperationDuration.InstrumentName);
        var npgsqlCount = npgsql.CreateCounter<long>("db.client.connection.count");
        Func<Instrument, bool> none = _ => false;

        Assert.Equal(DbMetricViews.SqlClientKeys, DbMetricViews.View(sqlDuration, none)!.TagKeys);
        Assert.DoesNotContain("db.query.summary", DbMetricViews.SqlClientKeys);
        Assert.DoesNotContain("db.operation.name", DbMetricViews.SqlClientKeys);
        Assert.Null(DbMetricViews.View(sqlOther, none));
        Assert.Same(MetricStreamConfiguration.Drop, DbMetricViews.View(sqlDuration, _ => true));

        Assert.Equal(DbMetricViews.NpgsqlKeys, DbMetricViews.View(npgsqlDuration, none)!.TagKeys);
        Assert.Same(MetricStreamConfiguration.Drop, DbMetricViews.View(npgsqlDuration, none, new[] { DbMetricViews.NpgsqlMeter }));
        Assert.Equal(DbMetricViews.NpgsqlKeys, DbMetricViews.View(npgsqlDuration, none, new[] { DbMetricViews.MySqlConnectorMeter })!.TagKeys);
        Assert.Equal(DbMetricViews.NpgsqlKeys, DbMetricViews.View(npgsqlCount, none, new[] { DbMetricViews.NpgsqlMeter })!.TagKeys);
    }

    /// <summary>SV4 / SV-D5: Npgsql's pool limit gets the v1.45 name; only on the Npgsql meter, and MySqlConnector's pre-stable family is kept.</summary>
    [Fact]
    public void Npgsql_Pool_Limit_Is_Renamed_And_Disabled_By_Either_Name()
    {
        using var npgsql = new Meter(DbMetricViews.NpgsqlMeter);
        using var mysql = new Meter(DbMetricViews.MySqlConnectorMeter);
        using var app = new Meter("sm6-app");
        var max = npgsql.CreateUpDownCounter<int>("db.client.connection.max");
        var limit = npgsql.CreateUpDownCounter<int>("db.client.connection.limit");
        var count = npgsql.CreateUpDownCounter<int>("db.client.connection.count");
        var mysqlMax = mysql.CreateUpDownCounter<int>("db.client.connections.max");
        var mysqlOther = mysql.CreateUpDownCounter<int>("db.client.connection.max");
        var appMax = app.CreateUpDownCounter<int>("db.client.connection.max");
        Func<Instrument, bool> none = _ => false;

        Assert.Equal("db.client.connection.limit", DbMetricViews.View(max, none)!.Name);
        Assert.Equal("db.client.connection.limit", DbMetricViews.View(limit, none)!.Name);
        Assert.Equal(DbMetricViews.NpgsqlKeys, DbMetricViews.View(max, none)!.TagKeys);
        Assert.Null(DbMetricViews.View(count, none)!.Name);
        Assert.Null(DbMetricViews.View(mysqlMax, none)!.Name);
        Assert.Null(DbMetricViews.View(appMax, none));

        foreach (var pattern in new[] { "db.client.connection.max", "db.client.connection.limit" })
        {
            Assert.True(DbMetricViews.Matches(max, n => n == pattern));
            Assert.True(DbMetricViews.Matches(limit, n => n == pattern));
            Assert.False(DbMetricViews.Matches(count, n => n == pattern));
            Assert.Equal(pattern == mysqlOther.Name, DbMetricViews.Matches(mysqlOther, n => n == pattern));
            Assert.Equal(pattern == appMax.Name, DbMetricViews.Matches(appMax, n => n == pattern));
        }
    }

    [Theory]
    [InlineData(null, "db.client.connection.limit", "db.client.connection.count")]
    [InlineData("db.client.connection.max", "db.client.connection.count")]
    [InlineData("db.client.connection.limit", "db.client.connection.count")]
    [InlineData("*.connection.max", "db.client.connection.count")]
    [InlineData("*.l?mit", "db.client.connection.count")]
    [InlineData("db.client.connection.*")]
    public void Npgsql_Pool_Metrics_Through_AddOtelHelper(string? disabled, params string[] exported)
    {
        var metrics = new List<MetricSnapshot>();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.OtelCollectorEndpoint = "http://127.0.0.1:1";
            o.PrometheusMetricsPort = 0;
            o.DisabledMetrics = disabled;
        });
        services.AddOtelHelperSql();
        services.ConfigureOpenTelemetryMeterProvider(b => b.AddInMemoryExporter(metrics));
        using var provider = services.BuildServiceProvider();
        var meterProvider = provider.GetRequiredService<MeterProvider>();
        using var npgsql = new Meter(DbMetricViews.NpgsqlMeter);
        npgsql.CreateUpDownCounter<int>("db.client.connection.max").Add(100, new KeyValuePair<string, object?>("db.client.connection.pool.name", "Host=h;SSL Password=x"));
        npgsql.CreateUpDownCounter<int>("db.client.connection.count").Add(1);
        meterProvider.ForceFlush();

        Assert.Equal(exported.Order(), metrics.Where(m => m.MeterName == DbMetricViews.NpgsqlMeter).Select(m => m.Name).Distinct().Order());
    }

    // ── through AddOtelHelper ──────────────────────────────────────────────

    private static (ServiceProvider Provider, List<MetricSnapshot> Exported) Build(bool sql, Action<TelemetryOptions>? configure = null, Action<IServiceCollection>? after = null)
    {
        var exported = new List<MetricSnapshot>();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "a55-sql";
            o.OtelCollectorEndpoint = "http://localhost:4317";
            o.PrometheusMetricsPort = 0;
            configure?.Invoke(o);
        });
        if (sql)
        {
            services.AddOtelHelperSql();
        }

        after?.Invoke(services);
        services.ConfigureOpenTelemetryMeterProvider(b => b.AddInMemoryExporter(exported));
        var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();
        provider.GetRequiredService<MeterProvider>();
        return (provider, exported);
    }

    private static void EmitNpgsqlCommand()
    {
        using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
        using var driverMeter = new Meter(DbMetricViews.NpgsqlMeter);
        driverMeter.CreateHistogram<double>(DbOperationDuration.InstrumentName).Record(0.25, new KeyValuePair<string, object?>("db.system.name", "postgresql"));
        var activity = Start(source, "postgresql", ("db.query.text", "SELECT 1"), ("db.system.name", "postgresql"), ("db.namespace", "orders"), ("server.address", "db"));
        activity.Stop();
    }

    [Theory]
    [InlineData(null)]
    [InlineData("always_off")]
    public void With_The_Sql_Package_The_Helper_Records_The_Duration_Sampled_Or_Not(string? sampler)
    {
        Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", sampler);
        var (provider, exported) = Build(sql: true);
        using (provider)
        {
            EmitNpgsqlCommand();
            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }

        // One snapshot from ForceFlush, one from the provider's final collection.
        var helper = exported.Last(m => m.MeterName == DbOperationDuration.MeterName && m.Name == DbOperationDuration.InstrumentName);
        Assert.Single(helper.MetricPoints);
        var tags = new Dictionary<string, object?>();
        foreach (var point in helper.MetricPoints)
        {
            foreach (var tag in point.Tags)
            {
                tags[tag.Key] = tag.Value;
            }
        }

        Assert.Equal("orders", tags["db.namespace"]);
        Assert.Equal(5432, tags["server.port"]);
        Assert.DoesNotContain(exported, m => m.MeterName == DbMetricViews.NpgsqlMeter && m.Name == DbOperationDuration.InstrumentName);
    }

    [Fact]
    public void Without_The_Sql_Package_The_Drivers_Own_Duration_Stays()
    {
        var (provider, exported) = Build(sql: false, after: s => s.ConfigureOpenTelemetryMeterProvider(b => b.AddMeter(DbMetricViews.NpgsqlMeter)));
        using (provider)
        {
            using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
            Assert.Null(source.StartActivity("no-recorder"));
            EmitNpgsqlCommandMetricOnly();
            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }

        Assert.DoesNotContain(exported, m => m.MeterName == DbOperationDuration.MeterName);
        Assert.Contains(exported, m => m.MeterName == DbMetricViews.NpgsqlMeter && m.Name == DbOperationDuration.InstrumentName);
    }

    private static void EmitNpgsqlCommandMetricOnly()
    {
        using var driverMeter = new Meter(DbMetricViews.NpgsqlMeter);
        driverMeter.CreateHistogram<double>(DbOperationDuration.InstrumentName).Record(0.25, new KeyValuePair<string, object?>("db.system.name", "postgresql"));
    }

    [Fact]
    public void No_Recorder_When_The_Helper_Exports_No_Metrics()
    {
        Environment.SetEnvironmentVariable("OTEL_METRICS_EXPORTER", "none");
        var (provider, exported) = Build(sql: true);
        using (provider)
        {
            using var source = new ActivitySource(DbMetricViews.NpgsqlMeter);
            // The tracer provider still subscribes the source; the helper's listener is absent.
            using var activity = source.StartActivity("traced-only");
            Assert.True(activity is null || !DbOperationDuration.IsForced(activity));
            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }

        Assert.DoesNotContain(exported, m => m.MeterName == DbOperationDuration.MeterName);
    }

    [Fact]
    public void A_Disabled_Metric_Pattern_Drops_The_Helpers_Duration_Too()
    {
        var (provider, exported) = Build(sql: true, o => o.DisabledMetrics = "db.client.operation.*");
        using (provider)
        {
            EmitNpgsqlCommand();
            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }

        Assert.DoesNotContain(exported, m => m.Name == DbOperationDuration.InstrumentName);
    }
}
