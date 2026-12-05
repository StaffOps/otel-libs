using System.Collections;
using System.Diagnostics;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;

namespace StaffOps.OtelHelper
{
    /// <summary>
    /// The failure rule of application spans (contract R11, design D15, ADR-016; .NET task C23, design
    /// D-NET17): a failure marks the span with status ERROR without a description and
    /// <c>error.type</c>, adds no <c>exception</c> event, and writes one ERROR log record with the
    /// message and stack trace in that span's context (ADR-014). A cancellation is not a failure. The
    /// helper never sets Ok. The span function is <see cref="ActivitySourceExtensions.WithSpan(ActivitySource, string, Action{Activity?}, ActivityKind, bool, IEnumerable{KeyValuePair{string, object?}}?, IEnumerable{ActivityLink}?)"/>
    /// and its overloads; this class holds the record function.
    /// </summary>
    public static class Failures
    {
        /// <summary>
        /// The <see cref="Exception.Data"/> key of the <c>error.type</c> override: a non-empty
        /// <see cref="string"/> stored under it wins over the default (<c>GetType().FullName</c>).
        /// Per error, so it works for exceptions the application does not own; namespaced, so other
        /// <c>Data</c> entries are never read.
        /// </summary>
        public const string ErrorTypeKey = "otel.error_type";

        /// <summary>The record category (<c>StaffOps.OtelHelper.Failure</c>); filter it like any category.</summary>
        public const string LogCategory = FailureLog.Category;

        private const int MaxNodes = 256;

        /// <summary>
        /// Marks a failure the application handles itself (a caught exception, a business outcome it
        /// wants counted): <paramref name="activity"/> (default: <see cref="Activity.Current"/>) gets
        /// status ERROR without a description (unless it is already Ok, which is final) and
        /// <c>error.type</c>, and one ERROR record carries the message and stack trace in that activity's
        /// context, also when it is not current or not recorded. The activity is not stopped. It marks
        /// whatever it is given, a cancellation included, and always writes a record. With no activity at
        /// all, only the record is written, in the current context.
        /// </summary>
        /// <param name="exception">The failure.</param>
        /// <param name="activity">The span to mark; null means <see cref="Activity.Current"/>.</param>
        /// <exception cref="ArgumentNullException"><paramref name="exception"/> is null.</exception>
        public static void RecordFailure(Exception exception, Activity? activity = null)
        {
            ArgumentNullException.ThrowIfNull(exception);
            Mark(exception, activity ?? Activity.Current, markingStack: true);
        }

        /// <summary>
        /// Applies the rule to <paramref name="activity"/> (when there is one), then writes the record.
        /// Each step is guarded on its own: span marking never depends on the log pipeline, and nothing
        /// here replaces the application's own exception. Never throws.
        /// </summary>
        internal static void Mark(Exception exception, Activity? activity, bool markingStack)
        {
            var type = SafeErrorType(exception);
            if (activity is not null)
            {
                try
                {
                    if (activity.Status != ActivityStatusCode.Ok)
                    {
                        activity.SetStatus(ActivityStatusCode.Error);
                    }

                    activity.SetTag("error.type", type);
                }
                catch (Exception e)
                {
                    Internal(null, e);
                }
            }

            WriteRecord(exception, type, activity, markingStack, null);
        }

        /// <summary>Writes the failure record on the process's channel; reports (once) when there is none.</summary>
        internal static void WriteRecord(Exception exception, string type, Activity? activity, bool markingStack,
            IEnumerable<KeyValuePair<string, object?>>? extra, FailureChannel? channel = null)
        {
            channel ??= FailureChannel.Current;
            try
            {
                if (channel?.Logger is not { } logger)
                {
                    OtelHelperDiagnostics.Fallback.ReportOnce("failure-record-no-channel", DiagnosticLevel.Warn,
                        "a failure record was dropped: no active OtelHelper container in this process (none has built its logger or tracer provider yet, or all were disposed); the span is still marked");
                    return;
                }

                FailureLog.Write(logger, activity, type, FailureLog.SafeMessage(exception), FailureLog.StackTraceOf(exception, markingStack), extra);
            }
            catch (Exception e)
            {
                Internal(channel, e);
            }
        }

        /// <summary>One warning per process for a swallowed internal error, naming only its type.</summary>
        internal static void Internal(FailureChannel? channel, Exception e)
            => (channel?.Diagnostics ?? OtelHelperDiagnostics.Fallback).ReportOnce("failure-internal", DiagnosticLevel.Warn,
                "the failure rule hit an internal error; a span mark or a failure record may be missing", ("error", e.GetType().Name));

        /// <summary>
        /// The <c>error.type</c> of a failure (also the record's <c>exception.type</c>): the
        /// <see cref="ErrorTypeKey"/> override; <c>System.TimeoutException</c> for a cancellation caused
        /// by a timeout (the <c>HttpClient</c> timeout form); else <c>GetType().FullName</c>.
        /// </summary>
        internal static string ErrorTypeOf(Exception exception)
        {
            if (Override(exception) is { } overridden)
            {
                return overridden;
            }

            if (exception is OperationCanceledException && HasTimeoutCause(exception))
            {
                return typeof(TimeoutException).FullName!;
            }

            var t = exception.GetType();
            return t.FullName ?? t.Name;
        }

        private static string SafeErrorType(Exception exception)
        {
            try
            {
                return ErrorTypeOf(exception);
            }
            catch (Exception)
            {
                var t = exception.GetType();
                return t.FullName ?? t.Name;
            }
        }

        private static string? Override(Exception exception)
        {
            try
            {
                IDictionary? data = exception.Data;
                return data is not null && data.Contains(ErrorTypeKey) && data[ErrorTypeKey] is string { Length: > 0 } s ? s : null;
            }
            catch (Exception)
            {
                return null;
            }
        }

        /// <summary>A <see cref="TimeoutException"/> in the <see cref="Exception.InnerException"/> chain (bounded).</summary>
        private static bool HasTimeoutCause(Exception exception)
        {
            var inner = exception.InnerException;
            for (var i = 0; inner is not null && i < MaxNodes; i++, inner = inner.InnerException)
            {
                if (inner is TimeoutException)
                {
                    return true;
                }
            }

            return false;
        }

        /// <summary>
        /// A cancellation, which leaves the span Unset with no record: an
        /// <see cref="OperationCanceledException"/> without a <see cref="TimeoutException"/> cause; an
        /// <see cref="AggregateException"/> whose every leaf is one (bounded at 256 nodes); a gRPC
        /// <c>Grpc.Core.RpcException</c> with status <c>Cancelled</c> (read by reflection: the core takes no
        /// gRPC dependency; any reflection error means "not cancelled"). A wrapped cancellation (another
        /// exception whose inner one is a cancellation) is a failure.
        /// </summary>
        internal static bool IsCancellation(Exception exception)
        {
            var budget = MaxNodes;
            try
            {
                return IsCancellation(exception, ref budget);
            }
            catch (Exception)
            {
                return false;
            }
        }

        private static bool IsCancellation(Exception exception, ref int budget)
        {
            if (--budget < 0)
            {
                return false;
            }

            switch (exception)
            {
                case OperationCanceledException:
                    return !HasTimeoutCause(exception);
                case AggregateException aggregate:
                    if (aggregate.InnerExceptions.Count == 0)
                    {
                        return false;
                    }

                    foreach (var inner in aggregate.InnerExceptions)
                    {
                        if (inner is null || !IsCancellation(inner, ref budget))
                        {
                            return false;
                        }
                    }

                    return true;
                default:
                    return IsGrpcCancelled(exception);
            }
        }

        private static bool IsGrpcCancelled(Exception exception)
        {
            for (var t = exception.GetType(); t is not null; t = t.BaseType)
            {
                if (t.FullName == "Grpc.Core.RpcException")
                {
                    return t.GetProperty("StatusCode")?.GetValue(exception)?.ToString() == "Cancelled";
                }
            }

            return false;
        }
    }
}
