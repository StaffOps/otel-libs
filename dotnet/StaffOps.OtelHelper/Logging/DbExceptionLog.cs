using System.Diagnostics;
using Microsoft.Extensions.Logging;
using OpenTelemetry;
using OpenTelemetry.Logs;

namespace StaffOps.OtelHelper.Logging
{
    /// <summary>
    /// The correlated log record of ADR-014 (task C14a round 2): one record per detailed
    /// <c>exception</c> event of a database client span (category <see cref="Category"/>) or of an AWS
    /// SDK span (<see cref="AwsCategory"/>, task C14c), or per MySqlConnector failure without such an event
    /// (from the status description, without a stack trace), through the application's
    /// <see cref="ILogger"/> pipeline (OTLP when a logs exporter is active, else the C13 stdout line;
    /// the helper's level rules apply). Category <see cref="Category"/>, level Error, the message as
    /// the body, attributes <c>exception.type</c>, <c>exception.message</c>,
    /// <c>exception.stacktrace</c>, and on a database record the span's <c>db.system.name</c>,
    /// <c>error.type</c> and <c>db.response.status_code</c> when it has them. The span's ids travel as the attributes <c>trace_id</c> and
    /// <c>span_id</c>: <see cref="CorrelationProcessor"/> moves them into the OTLP record's trace
    /// context (the record is written after the span ended, often on the exporter's thread, where
    /// <see cref="Activity.Current"/> is not the span); the stdout line keeps them as fields.
    /// </summary>
    internal static class DbExceptionLog
    {
        /// <summary>The logger category of the records (filter it like any category).</summary>
        internal const string Category = "StaffOps.OtelHelper.Database";

        /// <summary>The logger category of the records of AWS SDK spans (task C14c; the same shape as <see cref="Category"/>).</summary>
        internal const string AwsCategory = "StaffOps.OtelHelper.Aws";

        /// <summary>
        /// The logger category of the records of MongoDB operations (specs/mongodb-instrumentation MG-D9,
        /// owner Q14: the package scope <c>StaffOps.OtelHelper.Mongo</c>, not <see cref="Category"/>).
        /// </summary>
        internal const string MongoCategory = Tracing.MongoSpanRules.MeterName;

        /// <summary>The body of a database record whose event has neither message nor type.</summary>
        internal const string DbFallbackBody = "database client exception";

        /// <summary>The body of an AWS record whose event has neither message nor type.</summary>
        internal const string AwsFallbackBody = "AWS client exception";

        /// <summary>Whether <paramref name="category"/> is one of the ADR-014 record categories (the C23 / C20 failure records included).</summary>
        internal static bool IsRecordCategory(string? category) => category is Category or AwsCategory or MongoCategory or FailureLog.Category;

        internal const string TraceIdKey = "trace_id";
        internal const string SpanIdKey = "span_id";

        /// <summary>The exception event's time (ISO 8601, UTC): the record's timestamp on OTLP and the stdout <c>time</c> (removed from the attributes).</summary>
        internal const string EventTimeKey = "otelhelper.event_time";

        /// <summary>
        /// The span's trace flags (<c>01</c> sampled, <c>00</c> not; removed from the attributes): the OTLP
        /// record's flags (fix round 2026-11-30, observability M3 — a record of an unsampled span must not
        /// claim sampled). A record without it is treated as sampled (records written before this key).
        /// </summary>
        internal const string TraceFlagsKey = "otelhelper.trace_flags";

        /// <summary>The <see cref="TraceFlagsKey"/> value of <paramref name="span"/>.</summary>
        internal static string FlagsOf(Activity span) => span.Recorded ? "01" : "00";

        /// <summary>The span attributes a database record carries when the span has them (SM11, owner ruling 2026-12-10).</summary>
        internal static readonly string[] RecordSpanKeys = { "db.system.name", "error.type", "db.response.status_code" };

        /// <summary>Writes the record for <paramref name="e"/> of <paramref name="span"/> to <paramref name="logger"/>.</summary>
        internal static void Write(ILogger logger, Activity span, in ActivityEvent e, string fallbackBody = DbFallbackBody)
        {
            if (!logger.IsEnabled(LogLevel.Error))
            {
                return;
            }

            // A database record names its system and error code as the Go, Python and Node.js records do
            // (SM11 review, owner ruling 2026-12-10): copied from the span after the DbSpanRules ran.
            List<KeyValuePair<string, object?>>? spanKeys = null;
            if (Tracing.DbSpanRules.IsDbSource(span.Source.Name))
            {
                foreach (var key in RecordSpanKeys)
                {
                    if (span.GetTagItem(key) is { } value)
                    {
                        (spanKeys ??= new()).Add(new(key, value));
                    }
                }
            }

            Write(logger, span, Tracing.DbExceptionEvents.Tag(e, Tracing.DbExceptionEvents.TypeKey),
                Tracing.DbExceptionEvents.Tag(e, Tracing.DbExceptionEvents.MessageKey),
                Tracing.DbExceptionEvents.Tag(e, Tracing.DbExceptionEvents.StackTraceKey), e.Timestamp, spanKeys, fallbackBody);
        }

        /// <summary>
        /// The record of a failed MongoDB operation from the strings harvested by
        /// <see cref="Tracing.MongoSpanRules"/> (MG-D7 item 6, owner Q14): the same shape, with
        /// <c>db.system.name=mongodb</c>, <c>error.type</c> and <c>db.response.status_code</c> from the
        /// harvested state (the span is rewritten after the driver ended it), at the span's end.
        /// </summary>
        internal static void WriteMongo(ILogger logger, Activity span, Tracing.MongoRecord record)
        {
            if (!logger.IsEnabled(LogLevel.Error))
            {
                return;
            }

            var keys = new List<KeyValuePair<string, object?>> { new("db.system.name", Tracing.MongoSpanRules.SystemName) };
            if (record.ErrorType is { } errorType)
            {
                keys.Add(new("error.type", errorType));
            }

            if (record.StatusCode is { } code)
            {
                keys.Add(new("db.response.status_code", code));
            }

            Write(logger, span, record.Type, record.Message, record.Stack, record.Time, keys, DbFallbackBody);
        }

        private static void Write(ILogger logger, Activity span, string? type, string? fullMessage, string? stack, DateTimeOffset time,
            List<KeyValuePair<string, object?>>? spanKeys, string fallbackBody)
        {
            // Every DB and AWS record passes here (task A71): 4096 code units of text, 12 KiB of stack.
            var message = Diagnostics.FailureText.Cut(fullMessage);
            var state = new List<KeyValuePair<string, object?>>
            {
                new(Tracing.DbExceptionEvents.TypeKey, type),
                new(Tracing.DbExceptionEvents.MessageKey, message),
                new(TraceIdKey, span.TraceId.ToHexString()),
                new(SpanIdKey, span.SpanId.ToHexString()),
                new(EventTimeKey, time.UtcDateTime.ToString("O", System.Globalization.CultureInfo.InvariantCulture)),
                new(TraceFlagsKey, FlagsOf(span)),
            };
            if (spanKeys is not null)
            {
                state.AddRange(spanKeys);
            }

            // None for a MySqlConnector 3.0 failure (DbSpanRules.TakeDescription).
            if (Diagnostics.FailureText.Stack(stack, fullMessage) is { } stackTrace)
            {
                state.Insert(2, new(Tracing.DbExceptionEvents.StackTraceKey, stackTrace));
            }

            var body = message ?? Diagnostics.FailureText.Cut(type) ?? fallbackBody;

            // Not under SuppressInstrumentation on the exporter path: the helper's exporters sanitize
            // before the OTLP exporter enters its suppression scope (OtlpTraceExporter.Export); pinned by
            // the test Late_Event_Record_Reaches_The_Log_Pipeline_Through_The_Helper_Exporter.
            logger.Log(LogLevel.Error, default, state, null, (_, _) => body);
        }

        /// <summary>The span context and event time a record of an ADR-014 category names, when every value is valid.</summary>
        internal static bool TryReadContext(string? category, IEnumerable<KeyValuePair<string, object?>> attributes, out ActivityTraceId traceId, out ActivitySpanId spanId, out DateTime? eventTime)
            => TryReadContext(category, attributes, out traceId, out spanId, out eventTime, out _);

        /// <summary><see cref="TryReadContext(string?, IEnumerable{KeyValuePair{string, object?}}, out ActivityTraceId, out ActivitySpanId, out DateTime?)"/> with the trace flags (<see cref="TraceFlagsKey"/>; Recorded when absent).</summary>
        internal static bool TryReadContext(string? category, IEnumerable<KeyValuePair<string, object?>> attributes, out ActivityTraceId traceId, out ActivitySpanId spanId, out DateTime? eventTime, out ActivityTraceFlags flags)
        {
            traceId = default;
            spanId = default;
            eventTime = null;
            flags = ActivityTraceFlags.Recorded;
            if (!IsRecordCategory(category))
            {
                return false;
            }

            string? trace = null, span = null, time = null, flagText = null;
            foreach (var (key, value) in attributes)
            {
                switch (key)
                {
                    case TraceIdKey:
                        trace = value as string;
                        break;
                    case SpanIdKey:
                        span = value as string;
                        break;
                    case EventTimeKey:
                        time = value as string;
                        break;
                    case TraceFlagsKey:
                        flagText = value as string;
                        break;
                }
            }

            if (flagText == "00")
            {
                flags = ActivityTraceFlags.None;
            }

            if (!IsHexId(trace, 32) || !IsHexId(span, 16))
            {
                return false;
            }

            traceId = ActivityTraceId.CreateFromString(trace!);
            spanId = ActivitySpanId.CreateFromString(span!);
            if (DateTime.TryParse(time, System.Globalization.CultureInfo.InvariantCulture, System.Globalization.DateTimeStyles.RoundtripKind, out var parsed))
            {
                eventTime = parsed.ToUniversalTime();
            }

            return true;
        }

        /// <summary>The attributes without the keys this record uses for transport.</summary>
        internal static bool IsTransportKey(string key) => key is TraceIdKey or SpanIdKey or EventTimeKey or TraceFlagsKey;

        /// <summary><paramref name="length"/> lower-case hex digits, not all zero (W3C trace context).</summary>
        internal static bool IsHexId(string? value, int length)
        {
            if (value is null || value.Length != length)
            {
                return false;
            }

            var nonZero = false;
            foreach (var c in value)
            {
                if (c is not ((>= '0' and <= '9') or (>= 'a' and <= 'f')))
                {
                    return false;
                }

                nonZero |= c != '0';
            }

            return nonZero;
        }

        /// <summary>
        /// Gives a record of an ADR-014 category the trace context and timestamp named by its
        /// transport attributes and removes them; other records, and a record whose ids are not valid
        /// lower-case non-zero hex, are left alone. Added before the helper's log exporters.
        /// </summary>
        internal sealed class CorrelationProcessor : BaseProcessor<LogRecord>
        {
            public override void OnEnd(LogRecord data)
            {
                if (data.Attributes is not { } attributes
                    || !TryReadContext(data.CategoryName, attributes, out var traceId, out var spanId, out var eventTime, out var flags))
                {
                    return;
                }

                data.TraceId = traceId;
                data.SpanId = spanId;
                data.TraceFlags = flags;
                if (eventTime is { } time)
                {
                    data.Timestamp = time;
                }

                data.Attributes = attributes.Where(a => !IsTransportKey(a.Key)).ToList();
            }
        }
    }
}
