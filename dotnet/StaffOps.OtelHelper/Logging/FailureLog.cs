using System.Diagnostics;
using System.Globalization;
using Microsoft.Extensions.Logging;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.Logging
{
    /// <summary>
    /// The failure records of contract design D15 (task C23, <see cref="Failures"/>) and of failed
    /// ASP.NET Core SERVER spans (task C20, design D-NET18): category <see cref="Category"/>, level
    /// Error, the exception's message as the body, attributes <c>exception.type</c>,
    /// <c>exception.message</c>, <c>exception.stacktrace</c> and any extra ones. The marked activity's
    /// ids travel as the transport attributes of <see cref="DbExceptionLog"/>, so the OTLP record and
    /// the stdout line name that activity even when it is not current (or not recorded).
    /// </summary>
    internal static class FailureLog
    {
        /// <summary>The logger category of the failure records (filter it like any category).</summary>
        internal const string Category = "StaffOps.OtelHelper.Failure";

        /// <summary>
        /// Writes one record to <paramref name="logger"/>. <paramref name="activity"/> null: the record
        /// carries no transport ids and takes the current context. Never throws to the caller's code path
        /// beyond what the logger throws (callers guard it).
        /// </summary>
        internal static void Write(
            ILogger logger,
            Activity? activity,
            string type,
            string message,
            string? stackTrace,
            IEnumerable<KeyValuePair<string, object?>>? extra = null)
        {
            if (!logger.IsEnabled(LogLevel.Error))
            {
                return;
            }

            var state = new List<KeyValuePair<string, object?>>();
            if (extra is not null)
            {
                state.AddRange(extra);
            }

            // Every failure record of this category passes here (task A71): 4096 code units of text, 12 KiB of stack.
            stackTrace = FailureText.Stack(stackTrace, message);
            message = FailureText.Cut(message) ?? string.Empty;
            state.Add(new(Tracing.DbExceptionEvents.TypeKey, type));
            state.Add(new(Tracing.DbExceptionEvents.MessageKey, message));
            if (stackTrace is not null)
            {
                state.Add(new(Tracing.DbExceptionEvents.StackTraceKey, stackTrace));
            }

            if (activity is not null && activity.TraceId != default && activity.SpanId != default)
            {
                state.Add(new(DbExceptionLog.TraceIdKey, activity.TraceId.ToHexString()));
                state.Add(new(DbExceptionLog.SpanIdKey, activity.SpanId.ToHexString()));
                state.Add(new(DbExceptionLog.EventTimeKey, DateTime.UtcNow.ToString("O", CultureInfo.InvariantCulture)));
                state.Add(new(DbExceptionLog.TraceFlagsKey, DbExceptionLog.FlagsOf(activity)));
            }

            logger.Log(LogLevel.Error, default, state, null, (_, _) => message);
        }

        /// <summary>
        /// The <c>exception.stacktrace</c> of <paramref name="exception"/>: <see cref="Exception.ToString"/>
        /// (the .NET semconv form). An exception that was never thrown has no stack, so with
        /// <paramref name="markingStack"/> the marking call's stack is appended, without the helper's own
        /// leading frames (as Go takes its stack at the marking call).
        /// </summary>
        internal static string StackTraceOf(Exception exception, bool markingStack)
        {
            var text = SafeToString(exception);
            if (markingStack && exception.StackTrace is null && MarkingStack() is { Length: > 0 } stack)
            {
                text += Environment.NewLine + stack;
            }

            return text;
        }

        /// <summary>The current stack from the first frame outside the helper assembly, one <c>   at</c> line per frame.</summary>
        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
        internal static string MarkingStack()
        {
            var helper = typeof(FailureLog).Assembly;
            var lines = new List<string>();
            var leading = true;
            foreach (var frame in new StackTrace(1, false).GetFrames())
            {
                var method = frame.GetMethod();
                if (leading && method?.Module.Assembly == helper)
                {
                    continue;
                }

                leading = false;
                if (method is not null)
                {
                    lines.Add("   at " + (method.DeclaringType?.FullName is { } type ? type + "." : string.Empty) + method.Name);
                }
            }

            return string.Join(Environment.NewLine, lines);
        }

        /// <summary><see cref="Exception.Message"/>, or empty when an override throws.</summary>
        internal static string SafeMessage(Exception exception)
        {
            try
            {
                return exception.Message ?? string.Empty;
            }
            catch (Exception)
            {
                return string.Empty;
            }
        }

        private static string SafeToString(Exception exception)
        {
            try
            {
                return exception.ToString();
            }
            catch (Exception)
            {
                return exception.GetType().FullName ?? exception.GetType().Name;
            }
        }
    }

    /// <summary>
    /// The log channel of the failure records: the <see cref="ILoggerFactory"/> of the container that
    /// built the helper's tracer provider, registered per container (a singleton disposed with it).
    /// The last activated, still alive, is the process's channel (<see cref="Current"/>), because the
    /// public failure API is static (as <c>StartRootActivity</c>'s fallback sink): one channel per
    /// process. Two containers whose tracer providers are built concurrently race for it (the last
    /// <see cref="Activate"/> wins); a container that is disposed, or collected without being disposed
    /// (weak references), stops being a candidate.
    /// </summary>
    internal sealed class FailureChannel : IDisposable
    {
        private static readonly object Gate = new();
        private static readonly List<WeakReference<FailureChannel>> Active = new();

        private readonly IServiceProvider _services;
        private ILogger? _logger;

        /// <summary>A channel over <paramref name="services"/> (resolved on first record).</summary>
        public FailureChannel(IServiceProvider services)
        {
            _services = services;
            Diagnostics = services.GetService(typeof(IOtelHelperDiagnostics)) as IOtelHelperDiagnostics ?? OtelHelperDiagnostics.Fallback;
        }

        /// <summary>The container's diagnostics sink (the fallback sink without one).</summary>
        internal IOtelHelperDiagnostics Diagnostics { get; }

        /// <summary>
        /// The record logger, or null when it cannot be created now (the container is gone, or the
        /// factory threw). Only a created logger is cached, so a transient failure is retried.
        /// </summary>
        internal ILogger? Logger
        {
            get
            {
                if (_logger is { } cached)
                {
                    return cached;
                }

                try
                {
                    return _logger = Tracing.TracerSetup.ExceptionLogger(_services, FailureLog.Category);
                }
                catch (Exception)
                {
                    return null;
                }
            }
        }

        /// <summary>The process's channel: the last one activated and still alive, or null.</summary>
        internal static FailureChannel? Current
        {
            get
            {
                lock (Gate)
                {
                    for (var i = Active.Count - 1; i >= 0; i--)
                    {
                        if (Active[i].TryGetTarget(out var channel))
                        {
                            return channel;
                        }

                        Active.RemoveAt(i);
                    }

                    return null;
                }
            }
        }

        /// <summary>Makes this channel the process's channel (idempotent).</summary>
        internal void Activate()
        {
            lock (Gate)
            {
                Remove();
                Active.Add(new WeakReference<FailureChannel>(this));
            }
        }

        public void Dispose()
        {
            lock (Gate)
            {
                Remove();
            }
        }

        /// <summary>Removes this channel and every collected one (caller holds <see cref="Gate"/>).</summary>
        private void Remove()
            => Active.RemoveAll(r => !r.TryGetTarget(out var c) || ReferenceEquals(c, this));
    }
}
