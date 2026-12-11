using System.Collections.Concurrent;
using System.Diagnostics;
using System.Diagnostics.Metrics;
using System.Globalization;
using OpenTelemetry;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.Metrics
{
    /// <summary>
    /// The helper's <c>db.client.operation.duration</c> for Npgsql and MySqlConnector (contract task
    /// A55, design D16 amendment of 2026-12-01): Npgsql 10's own histogram carries only
    /// <c>db.system.name</c>, <c>server.address</c> and <c>server.port</c>, and MySqlConnector 2.6 has
    /// none. Recorded once per command activity of the driver, sampled or not, on the meter
    /// <see cref="MeterName"/> with the semantic-convention buckets, from the activity's own tags:
    /// <c>db.system.name</c>, <c>db.namespace</c>, <c>server.address</c>, <c>server.port</c> (the
    /// driver's default port when it omits it on TCP), and on a failure <c>error.type</c> (the
    /// driver's value, for MySQL the error number (<see cref="Tracing.DbSpanRules.MySqlError"/>), else
    /// <c>_OTHER</c>) and <c>db.response.status_code</c>. Never
    /// <c>db.operation.name</c>, <c>db.query.summary</c> or <c>db.query.text</c> (owner rulings
    /// 2026-12-01). The driver's own duration instrument is dropped (<see cref="DbMetricViews"/>).
    /// <para>
    /// <b>One per process</b> (fix round 2026-12-01): a listener and a meter are process-wide, so
    /// every meter provider that subscribes <see cref="MeterName"/> gets each point once. Each meter
    /// provider holds a <see cref="Lease"/> (<see cref="Acquire(IEnumerable{string}, IOtelHelperDiagnostics?)"/>) for the
    /// drivers it subscribes; the listener covers their union; the last lease disposes the listener
    /// and the meter.
    /// </para>
    /// <para>
    /// <b>Sampling independence</b>: the drivers write the connection tags only on an activity with
    /// <see cref="Activity.IsAllDataRequested"/>, so the listener asks for a propagation-only activity
    /// and sets that flag on an activity nobody asked all data for, marking it
    /// (<see cref="ForcedProperty"/>). It is never exported (<see cref="Activity.Recorded"/> stays
    /// false), but the tracer provider's processors see it like a record-only span (<c>OnStart</c> /
    /// <c>OnEnd</c>, or only <c>OnEnd</c> when the tracer provider's listener runs first). The helper's
    /// sanitizing processor still sanitizes it and skips its exception log record and its query
    /// summary; the debug marker skips it. A root command with no parent becomes a propagation-only
    /// root whose trace id can appear in the driver's own logs but is never exported.
    /// </para>
    /// <para>
    /// MySqlConnector 2.6 (fixed in 3.0, which tags before it stops) sets the status and <c>error.type</c> of a command that fails while its
    /// reader starts after stopping the activity (<c>MySqlDataReader.InitAsync</c> disposes the
    /// reader, then <c>CommandExecutor</c>'s catch tags it). A MySqlConnector activity that stops
    /// without an error status is therefore recorded later (<see cref="Grace"/>) from a timer that
    /// runs without the creator's execution context. Pending points are recorded when a lease is
    /// disposed (before that meter provider's final collection) and by <see cref="DrainAll"/>
    /// (<c>ForceFlushOtelHelper</c>).
    /// </para>
    /// <para>
    /// <b>Exemplars</b> (task A60, design D16 amendment of 2026-12-02): the SDK takes the exemplar
    /// from <see cref="Activity.Current"/> at record time, and a stopped activity cannot be made
    /// current. Npgsql stops a successful command's activity in the caller's flow, where the parent
    /// is current again. So when the activity starts the listener builds a minimal execution
    /// context that holds only that activity as current (from a clean context, so no async-local
    /// value of the caller's flow is kept alive), and every point, deferred ones included, is
    /// recorded inside it: the exemplar is the command's own span. An activity whose start the
    /// listener did not see records in the caller's context (deferred: with none).
    /// </para>
    /// <para>
    /// A forced activity also has its <see cref="ActivityTraceFlags.Recorded"/> flag cleared: an
    /// activity under an in-process parent inherits the parent's flag at start whatever the
    /// sampling result, and the SDK clears it only for the sources it samples.
    /// </para>
    /// <para>
    /// <b>MongoDB</b> (specs/mongodb-instrumentation MG-D6, MG-D7 item 7, task MT9a): for the driver
    /// source <c>MongoDB.Driver</c>, leased through the meter <see cref="Tracing.MongoSpanRules.MeterName"/>
    /// (<see cref="MeterSources"/>, separate from <see cref="DbMetricViews.Drivers"/>), one point per
    /// operation span and per promoted orphan span, never per command span, on that meter, with the
    /// attributes of <see cref="Tracing.MongoSpanRules.MetricTags"/>: they come from the per-operation
    /// state the start and stop steps fill, run here or by the sanitizing processor, whichever comes
    /// first, so the listener order does not matter. The exemplar context is built as above, for
    /// operation and promoted spans only.
    /// </para>
    /// </summary>
    internal sealed class DbOperationDuration
    {
        /// <summary>The meter (instrumentation scope) of the helper's database duration.</summary>
        internal const string MeterName = "StaffOps.OtelHelper.Sql";

        internal const string InstrumentName = "db.client.operation.duration";

        /// <summary>
        /// Helper meters whose presence in <c>AdditionalMeters</c> leases the recorder for a driver
        /// source of another name (meter → source; MG-D7 item 7). Not part of
        /// <see cref="DbMetricViews.Drivers"/>, which also lists the drivers scope-filter SF-D6.d protects.
        /// </summary>
        internal static readonly IReadOnlyDictionary<string, string> MeterSources = new Dictionary<string, string>(StringComparer.Ordinal)
        {
            [Tracing.MongoSpanRules.MeterName] = Tracing.MongoSpanRules.Source,
        };

        /// <summary>The custom property that marks an activity the listener asked all data for.</summary>
        internal const string ForcedProperty = "staffops.otelhelper.db_duration_forced";

        /// <summary>The custom property that holds the minimal execution context built at the activity's start (removed at its stop).</summary>
        internal const string ContextProperty = "staffops.otelhelper.db_duration_context";

        /// <summary>How long a MySqlConnector activity that stopped without an error waits for the driver's late failure tags.</summary>
        internal static readonly TimeSpan Grace = TimeSpan.FromMilliseconds(100);

        /// <summary>The timer period of the deferred records (the timer stops when nothing is pending).</summary>
        internal static readonly TimeSpan TimerPeriod = TimeSpan.FromMilliseconds(200);

        /// <summary>Above this many deferred activities the oldest is recorded at once (memory bound).</summary>
        internal const int MaxPending = 10_000;

        /// <summary>The bucket boundaries semantic conventions advise for this histogram.</summary>
        internal static readonly double[] Buckets = { 0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10 };

        private static readonly object Forced = true;
        private static readonly object Gate = new();
        private static DbOperationDuration? s_shared;

        // A context with no async-local value (the thread runs without a flowed context), built on
        // first use; when it cannot be built the points use the caller's context (CleanContext).
        private static readonly object CleanGate = new();
        private static ExecutionContext? s_clean;
        private static bool s_cleanFailed;

        /// <summary>Builds the clean context (test seam: replaced to simulate a failure).</summary>
        internal static Func<ExecutionContext> CleanFactory = CaptureClean;

        // Inside the clean context: makes the starting activity current and keeps that context on it.
        private static readonly ContextCallback s_keepContext = static state =>
        {
            var activity = (Activity)state!;
            Activity.Current = activity;
            activity.SetCustomProperty(ContextProperty, ExecutionContext.Capture());
        };
        private static int s_failed;
        private static string s_failedType = string.Empty;

        private readonly Dictionary<string, int> _driverLeases = new(StringComparer.Ordinal);
        private volatile HashSet<string> _active = new(StringComparer.Ordinal);
        private readonly Meter _meter;
        private readonly Histogram<double> _histogram;
        private readonly Meter _mongoMeter;
        private readonly Histogram<double> _mongoHistogram;
        private readonly ActivityListener _listener;

        // The MongoDB.Driver listener (review M2): exists only while a lease names that source, so a SQL-only
        // lease never makes MongoTelemetry.ActivitySource.HasListeners() true. Guarded by Gate.
        private ActivityListener? _mongoListener;
        private readonly ConcurrentQueue<(Activity Activity, long StoppedAt, ExecutionContext? Context)> _pending = new();
        private int _pendingCount;
        private readonly object _drainLock = new();
        private readonly object _timerLock = new();
        private readonly Func<long> _now;
        private Timer? _timer;
        private bool _timerRunning;
        private int _leases;
        private volatile bool _disposed;
        private readonly ContextCallback _recordInContext;

        private DbOperationDuration(Func<long> now)
        {
            _now = now;
            _recordInContext = state => Record((Activity)state!);
            // The package version and semantic conventions 1.45.0 (specs/semconv-v1.45 SV-D11, task SM14).
            _meter = new Meter(new MeterOptions(MeterName) { Version = HelperVersion.Value, TelemetrySchemaUrl = ResourceSetup.SchemaUrl });
            _histogram = _meter.CreateHistogram<double>(
                InstrumentName,
                unit: "s",
                description: "Duration of database client operations.",
                tags: null,
                advice: new InstrumentAdvice<double> { HistogramBucketBoundaries = Buckets });
            // The MongoDB package's meter (MG-D9): the same instrument, its own scope.
            _mongoMeter = new Meter(new MeterOptions(Tracing.MongoSpanRules.MeterName) { Version = HelperVersion.Value, TelemetrySchemaUrl = ResourceSetup.SchemaUrl });
            _mongoHistogram = _mongoMeter.CreateHistogram<double>(
                InstrumentName,
                unit: "s",
                description: "Duration of database client operations.",
                tags: null,
                advice: new InstrumentAdvice<double> { HistogramBucketBoundaries = Buckets });
            _listener = new ActivityListener
            {
                ShouldListenTo = source => Array.IndexOf(DbMetricViews.Drivers, source.Name) >= 0,
                Sample = (ref ActivityCreationOptions<ActivityContext> options) => Sample(options.Source),
                SampleUsingParentId = (ref ActivityCreationOptions<string> options) => Sample(options.Source),
                ActivityStarted = OnStarted,
                ActivityStopped = OnStopped,
            };
            ActivitySource.AddActivityListener(_listener);
        }

        /// <summary>Whether the MongoDB.Driver listener exists (tests).</summary>
        internal bool ListensToMongo
        {
            get
            {
                lock (Gate)
                {
                    return _mongoListener is not null;
                }
            }
        }

        /// <summary>Creates the MongoDB.Driver listener with the first lease that names the source, disposes it with the last (under <see cref="Gate"/>).</summary>
        private void UpdateMongoListener()
        {
            var wanted = _driverLeases.ContainsKey(Tracing.MongoSpanRules.Source);
            if (wanted && _mongoListener is null)
            {
                _mongoListener = new ActivityListener
                {
                    ShouldListenTo = source => source.Name == Tracing.MongoSpanRules.Source,
                    Sample = (ref ActivityCreationOptions<ActivityContext> options) => Sample(options.Source),
                    SampleUsingParentId = (ref ActivityCreationOptions<string> options) => Sample(options.Source),
                    ActivityStarted = OnStarted,
                    ActivityStopped = OnStopped,
                };
                ActivitySource.AddActivityListener(_mongoListener);
            }
            else if (!wanted && _mongoListener is not null)
            {
                _mongoListener.Dispose();
                _mongoListener = null;
            }
        }

        /// <summary>The process-wide recorder while a lease is held (tests, <see cref="DrainAll"/>).</summary>
        internal static DbOperationDuration? Current
        {
            get
            {
                lock (Gate)
                {
                    return s_shared;
                }
            }
        }

        /// <summary>A lease on the process-wide recorder for <paramref name="drivers"/> (a subset of <see cref="DbMetricViews.Drivers"/>, and the sources of <see cref="MeterSources"/>).</summary>
        internal static Lease Acquire(IEnumerable<string> drivers, IOtelHelperDiagnostics? diagnostics = null) => Acquire(drivers, Stopwatch.GetTimestamp, diagnostics);

        /// <summary>Test seam: <paramref name="now"/> replaces <see cref="Stopwatch.GetTimestamp"/> when this call creates the recorder.</summary>
        internal static Lease Acquire(IEnumerable<string> drivers, Func<long> now, IOtelHelperDiagnostics? diagnostics = null)
        {
            ReportFailure(diagnostics);
            var list = drivers.Distinct(StringComparer.Ordinal).ToArray();
            lock (Gate)
            {
                var shared = s_shared ??= new DbOperationDuration(now);
                shared._leases++;
                foreach (var driver in list)
                {
                    shared._driverLeases[driver] = shared._driverLeases.GetValueOrDefault(driver) + 1;
                }

                shared._active = new HashSet<string>(shared._driverLeases.Keys, StringComparer.Ordinal);
                shared.UpdateMongoListener();
                return new Lease(shared, list, diagnostics);
            }
        }

        /// <summary>Records every pending activity now (<c>ForceFlushOtelHelper</c>, before the meter provider's flush).</summary>
        internal static void DrainAll() => Current?.Drain(force: true);

        /// <summary>Activities waiting for their deferred record (tests).</summary>
        internal int PendingCount => Volatile.Read(ref _pendingCount);

        /// <summary>
        /// Failures must be loud (principle 8): a point lost to an exception sets one process-wide
        /// flag (the first exception type kept, never its text), reported as one warning through
        /// the diagnostics sink at the next <see cref="Acquire(IEnumerable{string}, IOtelHelperDiagnostics?)"/>
        /// or lease disposal.
        /// </summary>
        internal static void MarkFailed(Exception e)
        {
            if (Interlocked.Exchange(ref s_failed, 1) == 0)
            {
                Volatile.Write(ref s_failedType, e.GetType().Name);
            }
        }

        /// <summary>Writes the pending failure warning, once per failure episode; true when it wrote.</summary>
        internal static bool ReportFailure(IOtelHelperDiagnostics? diagnostics)
        {
            if (diagnostics is null || Volatile.Read(ref s_failed) == 0 || Interlocked.Exchange(ref s_failed, 0) == 0)
            {
                return false;
            }

            diagnostics.Report(DiagnosticLevel.Warn,
                "database duration: a db.client.operation.duration point could not be recorded, or was recorded without its exemplar",
                ("instrument", InstrumentName), ("error", Volatile.Read(ref s_failedType)));
            return true;
        }

        /// <summary>Whether the deferred-record timer is running (tests).</summary>
        internal bool TimerRunning
        {
            get
            {
                lock (_timerLock)
                {
                    return _timerRunning;
                }
            }
        }

        /// <summary>The drivers the listener records for (the union of the leases).</summary>
        internal IReadOnlyCollection<string> ActiveDrivers => _active;

        /// <summary>Whether the listener asked all data for <paramref name="activity"/>.</summary>
        internal static bool IsForced(Activity activity) => activity.GetCustomProperty(ForcedProperty) is not null;

        // The OpenTelemetry SDK's suppression scope (the exporters' own calls) is honored, as the SDK's listener does.
        private ActivitySamplingResult Sample(ActivitySource source)
            => Sdk.SuppressInstrumentation || !_active.Contains(source.Name) ? ActivitySamplingResult.None : ActivitySamplingResult.PropagationData;

        /// <summary>
        /// Asks all data for an activity of a recorded driver no other listener did, so the driver
        /// writes its tags (never exported: <see cref="ActivityTraceFlags.Recorded"/> cleared, as the
        /// SDK does for a span it does not sample), and keeps a minimal execution context in which
        /// the activity is current (the exemplar of its point; the tags that tell a command are not
        /// written yet).
        /// </summary>
        private void OnStarted(Activity activity)
        {
            try
            {
                if (!_active.Contains(activity.Source.Name))
                {
                    return;
                }

                if (!activity.IsAllDataRequested)
                {
                    activity.IsAllDataRequested = true;
                    activity.ActivityTraceFlags &= ~ActivityTraceFlags.Recorded;
                    activity.SetCustomProperty(ForcedProperty, Forced);
                }

                // MongoDB: the start step (idempotent, shared with the sanitizing processor); only an
                // operation or a promoted span becomes a point and needs the exemplar context.
                if (activity.Source.Name == Tracing.MongoSpanRules.Source
                    && (Tracing.MongoSpanRules.Start(activity) is null || !Tracing.MongoSpanRules.IsRecordedKind(activity)))
                {
                    return;
                }

                // MySqlConnector's other activities (Open...) never become points; Npgsql's command
                // is told apart by tags written after Start, so each of its activities keeps one.
                if (activity.Source.Name == DbMetricViews.MySqlConnectorMeter && activity.OperationName != "Execute")
                {
                    return;
                }

                // The activity is started, not stopped, so it can be made current; the caller's
                // context is restored when Run returns, also under a suppressed flow.
                if (CleanContext() is { } clean)
                {
                    ExecutionContext.Run(clean, s_keepContext, activity);
                }
            }
            catch (Exception e)
            {
                // E.g. an Activity.CurrentChanged handler that throws on the context's build: never
                // into the driver's StartActivity; the point falls back to the caller's context.
                activity.SetCustomProperty(ContextProperty, null);
                if (activity.Source.Name == Tracing.MongoSpanRules.Source && activity.GetTagItem("db.command.name") is not null)
                {
                    // Fail closed (review M1): a MongoDB command span the rules could not classify is not exported.
                    activity.ActivityTraceFlags &= ~ActivityTraceFlags.Recorded;
                }

                MarkFailed(e);
            }
        }

        /// <summary>The clean context, built once; null (the caller's context is used) when it could not be built (reported once).</summary>
        internal static ExecutionContext? CleanContext()
        {
            if (Volatile.Read(ref s_clean) is { } clean)
            {
                return clean;
            }

            lock (CleanGate)
            {
                if (s_clean is null && !s_cleanFailed)
                {
                    try
                    {
                        s_clean = CleanFactory();
                    }
                    catch (Exception e)
                    {
                        s_cleanFailed = true;
                        MarkFailed(e);
                    }
                }

                return s_clean;
            }
        }

        /// <summary>Test seam: forgets the clean context (and a failure to build it).</summary>
        internal static void ResetCleanContext()
        {
            lock (CleanGate)
            {
                s_clean = null;
                s_cleanFailed = false;
            }
        }

        /// <summary>A context without async-local values: captured on a thread started without the creator's context.</summary>
        internal static ExecutionContext CaptureClean()
        {
            ExecutionContext? clean = null;
            var thread = new Thread(() => clean = ExecutionContext.Capture()) { IsBackground = true, Name = "otelhelper-db-context" };
            thread.UnsafeStart();
            thread.Join();
            return clean!;
        }

        /// <summary>Removes and returns the context captured at the start, so nothing is kept past the stop.</summary>
        private static ExecutionContext? TakeContext(Activity activity)
        {
            if (activity.GetCustomProperty(ContextProperty) is not ExecutionContext context)
            {
                return null;
            }

            activity.SetCustomProperty(ContextProperty, null);
            return context;
        }

        private void OnStopped(Activity activity)
        {
            try
            {
                var context = TakeContext(activity);
                if (!_active.Contains(activity.Source.Name))
                {
                    return;
                }

                if (activity.Source.Name == Tracing.MongoSpanRules.Source)
                {
                    // The stop step first (also for a command span: its harvest feeds the operation's point).
                    Tracing.MongoSpanRules.Stop(activity);
                    if (Tracing.MongoSpanRules.IsRecordedKind(activity))
                    {
                        Record(activity, context);
                    }

                    return;
                }

                if (!IsCommand(activity))
                {
                    return;
                }

                if (activity.Source.Name == DbMetricViews.MySqlConnectorMeter && !Failed(activity) && !_disposed)
                {
                    Defer(activity, context);
                    return;
                }

                Record(activity, context);
            }
            catch (Exception e)
            {
                // Telemetry never breaks the driver's call; the lost point is reported (MarkFailed).
                MarkFailed(e);
            }
        }

        /// <summary>
        /// Whether <paramref name="activity"/> is a command (an operation), not a connection open:
        /// Npgsql's command and COPY activities carry <c>db.query.text</c> or <c>db.operation.name</c>
        /// (its <c>CONNECT</c> activity neither); MySqlConnector names its command activity
        /// <c>Execute</c> (its connection activity <c>Open</c>).
        /// </summary>
        internal static bool IsCommand(Activity activity) => activity.Source.Name switch
        {
            DbMetricViews.NpgsqlMeter => activity.GetTagItem("db.query.text") is not null || activity.GetTagItem("db.operation.name") is not null,
            DbMetricViews.MySqlConnectorMeter => activity.OperationName == "Execute",
            _ => false,
        };

        private static bool Failed(Activity activity)
            => activity.Status == ActivityStatusCode.Error || activity.GetTagItem("error.type") is not null;

        private void Defer(Activity activity, ExecutionContext? context)
        {
            _pending.Enqueue((activity, _now(), context));
            if (Interlocked.Increment(ref _pendingCount) > MaxPending)
            {
                lock (_drainLock)
                {
                    while (Volatile.Read(ref _pendingCount) > MaxPending && _pending.TryDequeue(out var oldest))
                    {
                        Interlocked.Decrement(ref _pendingCount);
                        try
                        {
                            RecordDeferred(oldest.Activity, oldest.Context);
                        }
                        catch (Exception e)
                        {
                            // As in Drain: one lost point is reported; the new activity is still queued.
                            MarkFailed(e);
                        }
                    }
                }
            }

            // A stop that raced the last lease's final drain: record it now instead of losing it.
            if (_disposed)
            {
                Drain(force: true);
                return;
            }

            EnsureTimer();
        }

        private void EnsureTimer()
        {
            lock (_timerLock)
            {
                if (_timerRunning || _disposed)
                {
                    return;
                }

                if (_timer is null)
                {
                    // Without the creator's execution context: it would keep the first stopping
                    // activity as the timer callback's current activity (stale exemplars, a kept tree).
                    // Each deferred point enters and leaves its own command's context (RecordDeferred).
                    // SuppressFlow throws when the flow is already suppressed (a stop under SuppressFlow).
                    if (ExecutionContext.IsFlowSuppressed())
                    {
                        _timer = NewTimer();
                    }
                    else
                    {
                        using (ExecutionContext.SuppressFlow())
                        {
                            _timer = NewTimer();
                        }
                    }
                }
                else
                {
                    _timer.Change(TimerPeriod, TimerPeriod);
                }

                _timerRunning = true;
            }
        }

        private Timer NewTimer() => new(_ => Drain(force: false), null, TimerPeriod, TimerPeriod);

        /// <summary>Records the deferred activities older than <see cref="Grace"/>, or all of them when <paramref name="force"/>; stops the timer when none is left.</summary>
        internal void Drain(bool force)
        {
            lock (_drainLock)
            {
                var cutoff = _now() - (long)(Grace.TotalSeconds * Stopwatch.Frequency);
                // Peek and dequeue under the same lock (every dequeue takes it), so the entry checked is the one taken.
                while (_pending.TryPeek(out var entry) && (force || entry.StoppedAt <= cutoff) && _pending.TryDequeue(out entry))
                {
                    Interlocked.Decrement(ref _pendingCount);
                    try
                    {
                        RecordDeferred(entry.Activity, entry.Context);
                    }
                    catch (Exception e)
                    {
                        // One activity whose tags cannot be read loses its point (reported); the others are recorded.
                        MarkFailed(e);
                    }
                }
            }

            lock (_timerLock)
            {
                if (_pending.IsEmpty && _timerRunning)
                {
                    _timer?.Change(Timeout.Infinite, Timeout.Infinite);
                    _timerRunning = false;
                }
            }
        }

        /// <summary>Records one point for <paramref name="activity"/> from its tags (MongoDB: from its state), in the current context (its exemplar).</summary>
        internal void Record(Activity activity)
        {
            if (activity.Source.Name == Tracing.MongoSpanRules.Source)
            {
                if (Tracing.MongoSpanRules.MetricTags(activity) is { } mongoTags)
                {
                    _mongoHistogram.Record(activity.Duration.TotalSeconds, mongoTags);
                }

                return;
            }

            _histogram.Record(activity.Duration.TotalSeconds, Tags(activity));
        }

        /// <summary>
        /// Records inside <paramref name="context"/>, built when <paramref name="activity"/> started
        /// (its <see cref="Activity.Current"/> is the activity, so the exemplar is its span), else in
        /// the caller's context.
        /// </summary>
        private void Record(Activity activity, ExecutionContext? context)
        {
            if (context is null)
            {
                Record(activity);
                return;
            }

            ExecutionContext.Run(context, _recordInContext, activity);
        }

        /// <summary>A deferred point: inside its command's context, else with no current activity (no exemplar).</summary>
        private void RecordDeferred(Activity activity, ExecutionContext? context)
        {
            if (context is not null)
            {
                Record(activity, context);
                return;
            }

            RecordDetached(activity);
        }

        /// <summary>Records with no current activity (no exemplar): a deferred point whose start the listener did not see.</summary>
        private void RecordDetached(Activity activity)
        {
            var previous = Activity.Current;
            if (previous is null)
            {
                Record(activity);
                return;
            }

            Activity.Current = null;
            try
            {
                Record(activity);
            }
            finally
            {
                // A stopped activity cannot be made current again; inside a stop callback
                // Activity.Stop() then sets the current activity itself (to its previous one).
                if (!previous.IsStopped)
                {
                    Activity.Current = previous;
                }
            }
        }

        /// <summary>The attributes of the point (see the class summary).</summary>
        internal static TagList Tags(Activity activity)
        {
            var tags = default(TagList);
            var system = Text(activity, "db.system.name") ?? Text(activity, "db.system");
            if (system is not null)
            {
                tags.Add("db.system.name", system);
            }

            if ((Text(activity, "db.namespace") ?? Text(activity, "db.name")) is { } ns)
            {
                tags.Add("db.namespace", ns);
            }

            var address = Text(activity, "server.address") ?? Text(activity, "net.peer.name");
            if (address is not null)
            {
                tags.Add("server.address", address);
                if ((Port(activity.GetTagItem("server.port")) ?? Port(activity.GetTagItem("net.peer.port")) ?? DefaultPort(activity, system, address)) is { } port)
                {
                    tags.Add("server.port", port);
                }
            }

            if (Failed(activity))
            {
                var errorType = Text(activity, "error.type");
                var code = Text(activity, "db.response.status_code");
                // The span rule's value also here: a deferred point can be recorded before the exporter's pass.
                if (system == "mysql" && code is not null && Tracing.DbSpanRules.MySqlError(code) is var (mysqlType, mysqlCode))
                {
                    (errorType, code) = (mysqlType, mysqlCode);
                }

                tags.Add("error.type", errorType ?? "_OTHER");
                if (code is not null)
                {
                    tags.Add("db.response.status_code", code);
                }
            }

            return tags;
        }

        /// <summary>
        /// The driver's default port when it omits <c>server.port</c> (semantic conventions: only a
        /// non-default port is required): 5432 for PostgreSQL unless the host is a Unix socket path,
        /// 3306 for MySQL over TCP (<c>net.transport</c> <c>unix</c> and <c>pipe</c> have no port).
        /// Npgsql's own histogram always wrote the port, so the metric keeps one series shape.
        /// </summary>
        internal static int? DefaultPort(Activity activity, string? system, string address) => system switch
        {
            "postgresql" when !address.StartsWith('/') && !address.StartsWith('@') => 5432,
            "mysql" when (Text(activity, "network.transport") ?? Text(activity, "net.transport")) is null or "ip_tcp" or "tcp" => 3306,
            _ => null,
        };

        private static string? Text(Activity activity, string key) => activity.GetTagItem(key) switch
        {
            null => null,
            string s => s.Length == 0 ? null : s,
            IFormattable f => f.ToString(null, CultureInfo.InvariantCulture),
            var other => other.ToString(),
        };

        /// <summary>A port in 1-65535 from an <c>int</c>, <c>uint</c>, <c>long</c> or decimal string tag value, else null
        /// (also used by <c>DbSpanRules</c> for MySqlConnector 2.x's text <c>net.peer.port</c>).</summary>
        internal static int? Port(object? value) => value switch
        {
            int i when i is > 0 and <= 65535 => i,
            uint u when u is > 0 and <= 65535 => (int)u,
            long l when l is > 0 and <= 65535 => (int)l,
            string s when int.TryParse(s, NumberStyles.None, CultureInfo.InvariantCulture, out var parsed) && parsed is > 0 and <= 65535 => parsed,
            _ => null,
        };

        private void Release(string[] drivers)
        {
            // Pending points are recorded before the disposing provider's final collection.
            Drain(force: true);
            lock (Gate)
            {
                foreach (var driver in drivers)
                {
                    if (_driverLeases.TryGetValue(driver, out var count))
                    {
                        if (count <= 1)
                        {
                            _driverLeases.Remove(driver);
                        }
                        else
                        {
                            _driverLeases[driver] = count - 1;
                        }
                    }
                }

                _active = new HashSet<string>(_driverLeases.Keys, StringComparer.Ordinal);
                UpdateMongoListener();
                if (--_leases > 0)
                {
                    return;
                }

                // Inside the gate: a new Acquire cannot add a second listener while this one still records.
                _disposed = true;
                _listener.Dispose();
                _mongoListener?.Dispose();
                _mongoListener = null;
                s_shared = null;
            }

            Timer? timer;
            lock (_timerLock)
            {
                timer = _timer;
                _timer = null;
                _timerRunning = false;
            }

            if (timer is not null)
            {
                // Waits for a running callback, so no record races the meter's disposal.
                using var done = new ManualResetEvent(false);
                if (timer.Dispose(done))
                {
                    done.WaitOne(TimeSpan.FromSeconds(5));
                }
            }

            Drain(force: true);
            _meter.Dispose();
            _mongoMeter.Dispose();
        }

        /// <summary>One meter provider's hold on the process-wide recorder; disposing it records what is pending.</summary>
        internal sealed class Lease : IDisposable
        {
            private readonly string[] _drivers;
            private int _disposed;

            private readonly IOtelHelperDiagnostics? _diagnostics;

            internal Lease(DbOperationDuration recorder, string[] drivers, IOtelHelperDiagnostics? diagnostics)
            {
                Recorder = recorder;
                _drivers = drivers;
                _diagnostics = diagnostics;
            }

            /// <summary>The process-wide recorder.</summary>
            internal DbOperationDuration Recorder { get; }

            public void Dispose()
            {
                if (Interlocked.Exchange(ref _disposed, 1) == 0)
                {
                    Recorder.Release(_drivers);
                    ReportFailure(_diagnostics);
                }
            }
        }
    }
}
