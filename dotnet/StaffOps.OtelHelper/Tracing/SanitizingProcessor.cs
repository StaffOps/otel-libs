using System.Diagnostics;
using System.Reflection;
using Microsoft.Extensions.Logging;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// The helper's one sanitizing processor (design D-NET14, DN9): added by <c>AddOtelHelper</c>
    /// when the tracer provider is built, before the helper's export processors, so every processor
    /// registered after <c>AddOtelHelper</c> sees the sanitized span. It is added also when the
    /// helper exports no traces, for an exporter the application adds itself. The helper's own
    /// exporters run the same rules again on each batch (<see cref="Sanitize"/>): a driver can change
    /// a span after it ended — MySqlConnector 2.6 sets the status and <c>error.type</c> of a failed
    /// command after stopping its activity (<c>MySqlDataReader.Dispose</c>, then
    /// <c>CommandExecutor</c>'s catch) — which no processor sees. Rules: <see cref="DbSpanRules"/>
    /// (task C14a), <see cref="AwsSpanRules"/> and <see cref="UrlQueryRedaction"/> (task C14c) and
    /// <see cref="GrpcSpanRules"/> (semantic conventions v1.45, task SM6); they are idempotent. When a span ends, a
    /// database connection open that succeeded is dropped from export (<see cref="DbConnectSpans"/>, SV12). A rule that throws never lets the raw values through: the span's sensitive
    /// attributes are removed and one warning names the exception type.
    /// </summary>
    internal sealed class SanitizingProcessor : BaseProcessor<Activity>
    {
        private readonly IOtelHelperDiagnostics _diagnostics;

        /// <summary>A processor for <paramref name="diagnostics"/>; the semantic-convention key modes are read from the environment now.</summary>
        internal SanitizingProcessor(IOtelHelperDiagnostics diagnostics)
            : this(diagnostics, Environment.GetEnvironmentVariable(SemconvOptIn.Variable))
        {
        }

        internal SanitizingProcessor(IOtelHelperDiagnostics diagnostics, bool legacyDbKeys)
            : this(diagnostics, legacyDbKeys ? null : "database")
        {
        }

        /// <summary>A processor with the key modes of <paramref name="optIn"/> (a value of <c>OTEL_SEMCONV_STABILITY_OPT_IN</c>).</summary>
        internal SanitizingProcessor(IOtelHelperDiagnostics diagnostics, string? optIn)
        {
            _diagnostics = diagnostics;
            LegacyDbKeys = DbSpanRules.LegacyKeysEnabled(optIn);
            AwsKeys = AwsSpanRules.KeyModes.From(optIn);
        }

        /// <summary>Whether the legacy database keys are emitted (<see cref="DbSpanRules.LegacyKeysEnabled"/>), read once when the provider is built.</summary>
        internal bool LegacyDbKeys { get; }

        /// <summary>Which generations of the RPC, messaging and database keys an AWS SDK span carries, read once when the provider is built.</summary>
        internal AwsSpanRules.KeyModes AwsKeys { get; }

        /// <summary>Whether ASP.NET Core traces gRPC server calls as RPC spans (<see cref="GrpcServerTracingCheck.GrpcInstrumentationKey"/>).</summary>
        internal bool GrpcServerSpans { get; init; }

        /// <summary>Test seam: replaces the rules (null = <see cref="DbSpanRules.Apply(Activity, bool, bool)"/> with <see cref="LegacyDbKeys"/>).</summary>
        internal Action<Activity>? Rules { get; init; }

        /// <summary>The logger of the ADR-014 records (<see cref="Logging.DbExceptionLog.Category"/>), resolved on first use; null = no record.</summary>
        internal Func<ILogger?> ExceptionLogger { get; init; } = () => null;

        /// <summary>The logger of the ADR-014 records of AWS SDK spans (<see cref="Logging.DbExceptionLog.AwsCategory"/>, task C14c), resolved on first use; null = no record.</summary>
        internal Func<ILogger?> AwsExceptionLogger { get; init; } = () => null;

        /// <summary>Whether the <c>StaffOps.OtelHelper.Mongo</c> package is installed (<see cref="MongoRulesMarker"/>): only then are the MongoDB rules applied (review M3).</summary>
        internal bool MongoRules { get; init; }

        /// <summary>Test seam: the MongoDB start step (default <see cref="MongoSpanRules.Start(Activity)"/>).</summary>
        internal Func<Activity, MongoActivityState?> MongoStart { get; init; } = MongoSpanRules.Start;

        /// <summary>The logger of the ADR-014 records of MongoDB operations (<see cref="Logging.DbExceptionLog.MongoCategory"/>, task MT9a, owner Q14), resolved on first use; null = no record.</summary>
        internal Func<ILogger?> MongoExceptionLogger { get; init; } = () => null;

        /// <summary>The logger of the failure records (<see cref="Logging.FailureLog.Category"/>, tasks C20/C23) for the HTTP backstop (<see cref="HttpExceptionDetail"/>); null = no record.</summary>
        internal Func<ILogger?> FailureLogger { get; init; } = () => null;

        /// <summary>Test seam: the private event list of <see cref="Activity"/> (null = this runtime has none).</summary>
        internal FieldInfo? EventsField { get; init; } = DbExceptionEvents.ActivityEventsField;

        /// <summary>
        /// The MongoDB start step (MG-D7 item 0): run here or by the duration listener, whichever
        /// comes first. The SDK calls <c>OnStart</c> only for an activity that has all data requested
        /// when its listener runs, so an unsampled call reaches it only through the listener.
        /// </summary>
        public override void OnStart(Activity data)
        {
            if (!MongoRules || data.Source.Name != MongoSpanRules.Source)
            {
                return;
            }

            try
            {
                MongoStart(data);
            }
            catch (Exception e)
            {
                // Fail closed (review M1): a command span the rules could not classify is not exported.
                if (data.GetTagItem("db.command.name") is not null)
                {
                    data.ActivityTraceFlags &= ~ActivityTraceFlags.Recorded;
                }

                ReportMongoRuleFailed(e);
            }
        }

        private void ReportMongoRuleFailed(Exception e)
            => _diagnostics.ReportOnce("mongo-span-rule-failed", DiagnosticLevel.Warn,
                "a MongoDB span could not be classified; its attempt events, address and error code may be missing", ("error", e.GetType().Name));

        public override void OnEnd(Activity data)
        {
            if (data.IsAllDataRequested)
            {
                // Classified before the rules: a rule that throws strips db.query.text (DbSpanRules.Strip),
                // after which a command would look like an open (review M1).
                bool? open = null;
                try
                {
                    open = DbConnectSpans.IsConnectionOpen(data);
                }
                catch (Exception e)
                {
                    ReportConnectRuleFailed(e);
                }

                Apply(data);
                if (open is { } isOpen)
                {
                    try
                    {
                        // SV12 (SM15): a connection open that succeeded is not exported (DbConnectSpans).
                        DbConnectSpans.OnEnd(data, isOpen);
                    }
                    catch (Exception e)
                    {
                        ReportConnectRuleFailed(e);
                    }
                }
            }
        }

        private void ReportConnectRuleFailed(Exception e)
            => _diagnostics.ReportOnce("db-connect-span-rule-failed", DiagnosticLevel.Warn,
                "a database connection-open span could not be checked; it is exported", ("error", e.GetType().Name));

        /// <summary>The batch an exporter gets: the same spans, each sanitized again (read once: a batch of a batch processor drains its queue).</summary>
        internal Batch<Activity> Sanitize(in Batch<Activity> batch)
        {
            var items = new List<Activity>();
            foreach (var activity in batch)
            {
                Apply(activity);
                items.Add(activity);
            }

            return new Batch<Activity>(items.ToArray(), items.Count);
        }

        private void Apply(Activity data)
        {
            try
            {
                // Before the rules clear it; written after them (fail closed, as for the events).
                var description = DbSpanRules.TakeDescription(data);
                if (Rules is { } rules)
                {
                    rules(data);
                }
                else
                {
                    DbSpanRules.Apply(data, LegacyDbKeys, MongoRules);
                    AwsSpanRules.Apply(data, AwsKeys);
                    AwsSpanRules.ApplyToChild(data);
                    UrlQueryRedaction.Apply(data);
                    GrpcSpanRules.Apply(data, GrpcServerSpans);
                }

                if (HttpExceptionDetail.Applies(data)
                    && HttpExceptionDetail.Apply(data, EventsField, FailureLogger) == DbExceptionEvents.Outcome.Unsupported)
                {
                    _diagnostics.ReportOnce("http-exception-events-unsupported", DiagnosticLevel.Warn,
                        "cannot rewrite span events on this runtime (System.Diagnostics.Activity has no _events field); an HTTP or gRPC exception event keeps its message and stack trace (ADR-014)");
                }

                if (description is { } detail)
                {
                    Log(aws: false, data, detail);
                }

                if (data.Source.Name == MongoSpanRules.Source)
                {
                    // The driver records no exception event; the record comes from the harvested state,
                    // sampled or not (MG-D7 item 6), exactly once. Without the package: nothing (review M3).
                    if (MongoRules)
                    {
                        LogMongo(data);
                    }

                    return;
                }

                var aws = AwsSpanRules.IsAwsSource(data.Source.Name);
                if ((aws || DbSpanRules.IsDbSource(data.Source.Name))
                    && DbExceptionEvents.Handle(data, EventsField, (span, e) => LogEvent(aws, span, e)) == DbExceptionEvents.Outcome.Unsupported)
                {
                    _diagnostics.ReportOnce("exception-events-unsupported", DiagnosticLevel.Warn,
                        "cannot rewrite span events on this runtime (System.Diagnostics.Activity has no _events field); database and AWS exception events keep their message and stack trace (ADR-014)");
                }
            }
            catch (Exception e)
            {
                DbSpanRules.Strip(data);
                try
                {
                    // Fail closed: the exception detail leaves the span even without its log record.
                    DbExceptionEvents.Handle(data, EventsField, (_, _) => { });
                }
                catch (Exception)
                {
                    // Nothing more can be removed; the warning below is written either way.
                }

                _diagnostics.ReportOnce("sanitizer-failed", DiagnosticLevel.Warn,
                    "span sanitizer failed; the span's status description, query text, connection, URL and AWS payload attributes were removed",
                    ("source", data.Source.Name), ("error", e.GetType().Name));
            }
        }

        /// <summary>The MongoDB record of a failed operation and the diagnostics lines of a missing configured address (MG-D7 items 4, 6).</summary>
        private void LogMongo(Activity data)
        {
            if (MongoSpanRules.KindSetter is null && MongoSpanRules.StateOf(data) is { Kind: MongoSpanKind.Transaction })
            {
                // The fallback of the owner ruling of 2026-12-11 (MongoSpanRules.ApplyTransaction): fail loud.
                _diagnostics.ReportOnce("mongo-transaction-not-exported", DiagnosticLevel.Warn,
                    "cannot set an activity's kind on this runtime (System.Diagnostics.Activity.Kind has no setter); MongoDB transaction spans are not exported and the operations inside a transaction have a parent span that was never exported");
            }

            if (MongoSpanRules.StateOf(data)?.Final is { } final)
            {
                if (final.ClientWithoutExtension)
                {
                    _diagnostics.ReportOnce("mongo-client-without-extension", DiagnosticLevel.Warn,
                        "a MongoDB client is not configured through the StaffOps.OtelHelper.Mongo settings extension: its spans have no server.address, no write-error codes and no attempt events between write batches");
                }
                else if (final.AddressUnknown)
                {
                    _diagnostics.ReportOnce("mongo-address-unknown", DiagnosticLevel.Info,
                        "a MongoDB call sent no command and not exactly one client is configured through the settings extension: its span has no server.address");
                }
                else if (final.AmbiguousClientOptions)
                {
                    _diagnostics.ReportOnce("mongo-client-options-ambiguous", DiagnosticLevel.Info,
                        "a MongoDB call sent no command and clients with the same address have different settings-extension options: its metric point uses the defaults");
                }
            }

            MongoCommandEvents.ReportFailures(_diagnostics);

            if (MongoSpanRules.TakeRecord(data) is { } record && MongoExceptionLogger() is { } logger)
            {
                Logging.DbExceptionLog.WriteMongo(logger, data, record);
            }
        }

        /// <summary>The record of an event; none when the span's status description already gave one.</summary>
        private void LogEvent(bool aws, Activity span, ActivityEvent e)
        {
            if (!DbSpanRules.IsDescriptionLogged(span))
            {
                Log(aws, span, e);
            }
        }

        private void Log(bool aws, Activity span, ActivityEvent e)
        {
            // A span nobody sampled, asked all data for only by the database duration listener
            // (task A55), is never exported: its exception detail gets no record either.
            if (Metrics.DbOperationDuration.IsForced(span))
            {
                return;
            }

            if ((aws ? AwsExceptionLogger() : ExceptionLogger()) is { } logger)
            {
                Logging.DbExceptionLog.Write(logger, span, e, aws ? Logging.DbExceptionLog.AwsFallbackBody : Logging.DbExceptionLog.DbFallbackBody);
            }
        }
    }

    /// <summary>The helper's OTLP trace exporter: each batch through <see cref="SanitizingProcessor.Sanitize"/> first.</summary>
    internal sealed class SanitizingOtlpTraceExporter : OtlpTraceExporter
    {
        private readonly SanitizingProcessor _sanitizer;

        internal SanitizingOtlpTraceExporter(OtlpExporterOptions options, SanitizingProcessor sanitizer)
            : base(options)
        {
            _sanitizer = sanitizer;
        }

        public override ExportResult Export(in Batch<Activity> activityBatch) => base.Export(_sanitizer.Sanitize(activityBatch));
    }

    /// <summary>The helper's console trace exporter: each batch through <see cref="SanitizingProcessor.Sanitize"/> first.</summary>
    internal sealed class SanitizingConsoleActivityExporter : ConsoleActivityExporter
    {
        private readonly SanitizingProcessor _sanitizer;

        internal SanitizingConsoleActivityExporter(ConsoleExporterOptions options, SanitizingProcessor sanitizer)
            : base(options)
        {
            _sanitizer = sanitizer;
        }

        public override ExportResult Export(in Batch<Activity> batch) => base.Export(_sanitizer.Sanitize(batch));
    }
}
