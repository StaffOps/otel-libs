using System.Diagnostics;
using System.Reflection;
using StaffOps.OtelHelper.Logging;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// The sanitizing processor's rule for HTTP and gRPC spans (task C20/C21, design D-NET18; contract
    /// design D15, amendment of 2026-11-19): a 5xx ASP.NET Core SERVER span gets the status code as
    /// <c>error.type</c> (contract A42); on ASP.NET Core SERVER, HttpClient CLIENT and gRPC CLIENT
    /// spans an ERROR description is cleared, and a detailed <c>exception</c> event (an application that
    /// turned <c>RecordException</c> back on, or called <c>AddException</c> itself) is rewritten to
    /// type-only with the C14a mechanism (<see cref="DbExceptionEvents"/>). A failed SERVER span that got
    /// no record from <see cref="ServerFailures"/> gets one from its first detailed event, so the detail
    /// is moved, not lost; CLIENT spans write none. Idempotent.
    /// </summary>
    internal static class HttpExceptionDetail
    {
        internal const string ServerOperation = "Microsoft.AspNetCore.Hosting.HttpRequestIn";
        internal const string HttpClientOperation = "System.Net.Http.HttpRequestOut";
        internal const string GrpcClientOperation = "Grpc.Net.Client.GrpcOut";

        /// <summary>Whether the rule covers <paramref name="activity"/>.</summary>
        internal static bool Applies(Activity activity)
            => activity.OperationName is ServerOperation or HttpClientOperation or GrpcClientOperation;

        /// <summary>
        /// Applies the rule. <paramref name="logger"/> gives the failure record logger (null: no record).
        /// Returns <see cref="DbExceptionEvents.Outcome.Unsupported"/> when a detailed event cannot be
        /// rewritten on this runtime (the caller reports it).
        /// </summary>
        internal static DbExceptionEvents.Outcome Apply(Activity activity, FieldInfo? eventsField, Func<Microsoft.Extensions.Logging.ILogger?> logger)
        {
            if (activity.Status == ActivityStatusCode.Error && !string.IsNullOrEmpty(activity.StatusDescription))
            {
                activity.SetStatus(ActivityStatusCode.Error);
            }

            var server = activity.OperationName == ServerOperation;

            // Contract A42 (owner, cross-language parity, 2026-11-27; ruled in 2026-11-30): a 5xx SERVER span
            // gets the status code as error.type, as Go, Python and Node.js, not upstream's exception type.
            if (server && activity.GetTagItem("http.response.status_code") is int code && code >= 500)
            {
                var text = code.ToString(System.Globalization.CultureInfo.InvariantCulture);
                if (!Equals(activity.GetTagItem("error.type"), text))
                {
                    activity.SetTag("error.type", text);
                }
            }

            var written = false;
            var outcome = DbExceptionEvents.Handle(activity, eventsField, (span, e) =>
            {
                if (!server || written || span.GetCustomProperty(ServerFailures.RecordedKey) is true || !Failed(span))
                {
                    return;
                }

                written = true;
                span.SetCustomProperty(ServerFailures.RecordedKey, true);
                if (logger() is not { } log)
                {
                    return;
                }

                var type = DbExceptionEvents.Tag(e, DbExceptionEvents.TypeKey) ?? "System.Exception";
                var message = DbExceptionEvents.Tag(e, DbExceptionEvents.MessageKey) ?? string.Empty;
                var extra = new List<KeyValuePair<string, object?>>();
                if (span.GetTagItem("error.type") is { } errorType)
                {
                    extra.Add(new("error.type", errorType));
                }

                foreach (var key in ServerFailures.RecordSpanKeys)
                {
                    if (span.GetTagItem(key) is { } value)
                    {
                        extra.Add(new(key, value));
                    }
                }

                FailureLog.Write(log, span, type, message, DbExceptionEvents.Tag(e, DbExceptionEvents.StackTraceKey), extra);
            });

            if (!server && outcome != DbExceptionEvents.Outcome.Unsupported && eventsField is not null)
            {
                DropRepeatedTypeOnlyEvents(activity, eventsField);
            }

            return outcome;
        }

        /// <summary>
        /// On a CLIENT span, keeps one type-only <c>exception</c> event per <c>exception.type</c>: on the
        /// .NET 9+ runtime <c>System.Net.Http</c> records its own exception event next to the helper's
        /// (measured 2026-11-30 on runtime 10.0.15), and after the rewrite both read the same. Order, names,
        /// timestamps and every other event are kept. A span with fewer than two exception events returns
        /// before allocating; the second sanitizer pass (exporter) finds nothing left to change.
        /// </summary>
        internal static void DropRepeatedTypeOnlyEvents(Activity activity, FieldInfo eventsField)
        {
            var exceptionEvents = 0;
            foreach (ref readonly var e in activity.EnumerateEvents())
            {
                if (e.Name == DbExceptionEvents.EventName)
                {
                    exceptionEvents++;
                }
            }

            if (exceptionEvents < 2)
            {
                return;
            }

            // The same lock as the C14a rewrite (DbExceptionEvents.Handle): copy, clear and re-add together.
            lock (DbExceptionEvents.Gate)
            {
                var events = new List<ActivityEvent>();
                foreach (ref readonly var e in activity.EnumerateEvents())
                {
                    events.Add(e);
                }

                var seen = new HashSet<string>(StringComparer.Ordinal);
                var kept = events.Where(e => !IsTypeOnly(e, out var type) || seen.Add(type)).ToList();
                if (kept.Count == events.Count)
                {
                    return;
                }

                eventsField.SetValue(activity, null);
                foreach (var e in kept)
                {
                    activity.AddEvent(e);
                }
            }
        }

        private static bool IsTypeOnly(in ActivityEvent e, out string type)
        {
            type = string.Empty;
            if (e.Name != DbExceptionEvents.EventName)
            {
                return false;
            }

            var tags = e.Tags.ToList();
            if (tags.Count != 1 || tags[0].Key != DbExceptionEvents.TypeKey)
            {
                return false;
            }

            type = tags[0].Value?.ToString() ?? string.Empty;
            return true;
        }

        /// <summary>A SERVER span that failed: status ERROR, or a 5xx response.</summary>
        private static bool Failed(Activity span)
            => span.Status == ActivityStatusCode.Error
               || span.GetTagItem("http.response.status_code") is int status && status >= 500;
    }
}
