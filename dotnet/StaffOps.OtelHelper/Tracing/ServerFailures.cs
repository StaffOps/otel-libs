using System.Collections.Concurrent;
using System.Diagnostics;
using System.Reflection;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Http.Features;
using Microsoft.AspNetCore.Routing;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Options;
using OpenTelemetry.Instrumentation.AspNetCore;
using StaffOps.OtelHelper.Logging;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// Exception detail of ASP.NET Core SERVER spans (task C20, design D-NET18; contract design D15,
    /// amendment of 2026-11-19, role "Server / framework"). The instrumentation runs with
    /// <c>RecordException = false</c>; this observer of the container's own <c>Microsoft.AspNetCore</c>
    /// <see cref="DiagnosticListener"/> (the one the web host registers in its container, so another host
    /// in the process is never joined) sees the exceptions the SERVER span would have recorded —
    /// <see cref="HostingUnhandled"/> (escaped the pipeline), <see cref="DiagnosticsUnhandled"/> (the
    /// developer page) and <see cref="DiagnosticsHandled"/> (an exception handler answered) — whatever the
    /// sampling decision. A recorded activity gets one type-only <c>exception</c> event per exception
    /// object (none from the helper when the application turned <c>RecordException</c> back on: upstream
    /// then records it and the sanitizing processor rewrites it); at <see cref="HostingStop"/> a failed
    /// span (a non-cancellation exception that escaped, or a 5xx with one) writes one ERROR record on the
    /// failure channel in the span's context. The enablement predicate answers only these four names, so
    /// the host never creates an activity because of it. Any internal error is swallowed (a request must
    /// never break) and reported once.
    /// </summary>
    internal sealed class ServerFailures : IObserver<KeyValuePair<string, object?>>, IDisposable
    {
        internal const string ListenerName = "Microsoft.AspNetCore";
        internal const string HostingUnhandled = "Microsoft.AspNetCore.Hosting.UnhandledException";
        internal const string DiagnosticsUnhandled = "Microsoft.AspNetCore.Diagnostics.UnhandledException";
        internal const string DiagnosticsHandled = "Microsoft.AspNetCore.Diagnostics.HandledException";
        internal const string HostingStop = "Microsoft.AspNetCore.Hosting.HttpRequestIn.Stop";

        /// <summary>The variable upstream reads for the known HTTP methods (comma-separated, case-insensitive).</summary>
        internal const string KnownMethodsVariable = "OTEL_INSTRUMENTATION_HTTP_KNOWN_METHODS";

        /// <summary>The custom property that holds a request activity's <see cref="State"/> for this container.</summary>
        internal const string StateKey = "StaffOps.OtelHelper.ServerFailure";

        /// <summary>The custom property listing the exception objects that already got an event on the activity.</summary>
        internal const string EventedKey = "StaffOps.OtelHelper.ServerFailureEvents";

        /// <summary>Set on the activity when the record was written (the sanitizing processor's backstop writes none then).</summary>
        internal const string RecordedKey = "StaffOps.OtelHelper.ServerFailureRecorded";

        /// <summary>The span keys a server record copies when present (also the sanitizing processor's backstop record).</summary>
        internal static readonly string[] RecordSpanKeys =
        {
            "http.request.method", "http.route", "http.response.status_code",
            "rpc.system", "rpc.system.name", "rpc.service", "rpc.method", "rpc.grpc.status_code", GrpcSpanRules.StatusCodeKey,
        };

        private static readonly string[] RpcKeys =
        {
            "rpc.system", "rpc.system.name", "rpc.service", "rpc.method", "rpc.grpc.status_code",
        };

        private static readonly ConcurrentDictionary<Type, (PropertyInfo? Context, PropertyInfo? Exception)> Payloads = new();

        private static readonly object StateGate = new();

        private readonly FailureChannel _channel;
        private readonly DiagnosticListener? _listener;
        private readonly Func<bool> _recordException;
        private readonly Dictionary<string, string> _knownMethods;
        private readonly object _gate = new();
        private IDisposable? _subscription;
        private bool _disposed;

        /// <summary>An observer writing on <paramref name="channel"/>, for the listener and options of <paramref name="services"/>.</summary>
        public ServerFailures(FailureChannel channel, IServiceProvider services)
            : this(channel, services.GetService<DiagnosticListener>(), RecordExceptionOf(services),
                KnownMethods(Environment.GetEnvironmentVariable(KnownMethodsVariable), Environment.Version.Major),
                HasServer(services))
        {
        }

        internal ServerFailures(FailureChannel channel, DiagnosticListener? listener, Func<bool> recordException,
            Dictionary<string, string> knownMethods, bool hasServer = false)
        {
            _channel = channel;
            _listener = listener;
            _recordException = recordException;
            _knownMethods = knownMethods;
            _hasServer = hasServer;
        }

        private readonly bool _hasServer;

        /// <summary>Whether the container registers an ASP.NET Core <c>IServer</c> (checked without creating it).</summary>
        private static bool HasServer(IServiceProvider services)
            => services.GetService<IServiceProviderIsService>()?.IsService(typeof(Microsoft.AspNetCore.Hosting.Server.IServer)) == true;

        private static Func<bool> RecordExceptionOf(IServiceProvider services)
        {
            var monitor = services.GetService<IOptionsMonitor<AspNetCoreTraceInstrumentationOptions>>();
            return () => monitor?.Get(Options.DefaultName).RecordException == true;
        }

        /// <summary>
        /// Subscribes to the container's <c>Microsoft.AspNetCore</c> listener (idempotent). A container
        /// without one hosts no ASP.NET Core application, so nothing is subscribed (another container's
        /// host is never joined: its requests belong to its own service).
        /// </summary>
        /// <returns>Whether a subscription exists.</returns>
        internal bool Start()
        {
            lock (_gate)
            {
                if (_subscription is null && !_disposed && _listener is { Name: ListenerName } listener)
                {
                    _subscription = listener.Subscribe(this, IsEnabled);
                }

                // Principle 8 (fix round 2, observability L1): a server without the listener means no records.
                if (_subscription is null && !_disposed && _hasServer)
                {
                    _channel.Diagnostics.ReportOnce("server-failures-no-listener", Diagnostics.DiagnosticLevel.Warn,
                        "an ASP.NET Core server is registered but its container has no Microsoft.AspNetCore DiagnosticListener; failed server requests write no failure record (span marking is unchanged)");
                }

                return _subscription is not null;
            }
        }

        /// <summary>The enablement predicate: only the four names this observer reads.</summary>
        internal static bool IsEnabled(string name)
            => name is HostingUnhandled or DiagnosticsUnhandled or DiagnosticsHandled or HostingStop;

        void IObserver<KeyValuePair<string, object?>>.OnNext(KeyValuePair<string, object?> value)
        {
            try
            {
                switch (value.Key)
                {
                    case HostingUnhandled:
                    case DiagnosticsUnhandled:
                    case DiagnosticsHandled:
                        var (context, exception) = Payload(value.Value);
                        OnException(ActivityOf(context), value.Key == HostingUnhandled, exception);
                        break;
                    case HostingStop:
                        var http = value.Value as HttpContext;
                        OnStop(ActivityOf(http), http);
                        break;
                }
            }
            catch (Exception e)
            {
                Failures.Internal(_channel, e);
            }
        }

        /// <summary>The request's activity: the payload's <see cref="IHttpActivityFeature"/>, else <see cref="Activity.Current"/> (a middleware's child activity may be current).</summary>
        internal static Activity? ActivityOf(HttpContext? context)
            => context?.Features.Get<IHttpActivityFeature>()?.Activity ?? Activity.Current;

        /// <summary>
        /// Keeps the first failure that is not a cancellation and whether an exception escaped (this container's
        /// state), and adds the type-only event (recorded activities, once per exception object).
        /// </summary>
        internal void OnException(Activity? activity, bool escaped, Exception? exception)
        {
            if (activity is null || exception is null || activity.Kind != ActivityKind.Server)
            {
                return;
            }

            State state;
            lock (StateGate)
            {
                state = activity.GetCustomProperty(StateKey) as State ?? new State();
                activity.SetCustomProperty(StateKey, state);
            }

            var cancellation = Failures.IsCancellation(exception);
            lock (state)
            {
                if (!cancellation)
                {
                    state.First ??= exception;
                }

                state.Escaped |= escaped;
            }

            if (!_recordException())
            {
                AddTypeOnlyEventOnce(activity, exception);
            }
        }

        /// <summary>
        /// Adds the type-only <c>exception</c> event to a recorded <paramref name="activity"/> unless this
        /// exception object already has one there (shared with the HttpClient enricher).
        /// </summary>
        internal static void AddTypeOnlyEventOnce(Activity activity, Exception exception)
        {
            List<Exception> evented;
            lock (StateGate)
            {
                evented = activity.GetCustomProperty(EventedKey) as List<Exception> ?? new List<Exception>();
                activity.SetCustomProperty(EventedKey, evented);
            }

            lock (evented)
            {
                if (evented.Any(e => ReferenceEquals(e, exception)))
                {
                    return;
                }

                evented.Add(exception);
            }

            if (activity.IsAllDataRequested)
            {
                activity.AddEvent(TypeOnlyEvent(exception));
            }
        }

        /// <summary>
        /// The HttpClient CLIENT span's type-only event (fix round 2, observability L2): none when the span
        /// already has an <c>exception</c> event (the .NET 9+ runtime records its own, rewritten to type-only
        /// by the sanitizing processor), else one naming the **thrown** type, as the runtime's event does, so
        /// the processor's per-type collapse also catches a runtime event added after it (a timeout, or a
        /// <see cref="Failures.ErrorTypeKey"/> override, would otherwise give two names for one exception).
        /// </summary>
        internal static void AddClientTypeOnlyEvent(Activity activity, Exception exception)
        {
            if (!activity.IsAllDataRequested)
            {
                return;
            }

            foreach (ref readonly var e in activity.EnumerateEvents())
            {
                if (e.Name == DbExceptionEvents.EventName)
                {
                    return;
                }
            }

            var type = exception.GetType();
            activity.AddEvent(new ActivityEvent(DbExceptionEvents.EventName,
                tags: new ActivityTagsCollection { { DbExceptionEvents.TypeKey, type.FullName ?? type.Name } }));
        }

        /// <summary>The type-only <c>exception</c> event of a span (ADR-014: no message, no stack).</summary>
        internal static ActivityEvent TypeOnlyEvent(Exception exception)
            => new(DbExceptionEvents.EventName, tags: new ActivityTagsCollection { { DbExceptionEvents.TypeKey, Failures.ErrorTypeOf(exception) } });

        /// <summary>At the request's end: writes the record of a failed span (R1, R2 of the D15 amendment).</summary>
        internal void OnStop(Activity? activity, HttpContext? context)
        {
            if (activity is null || activity.GetCustomProperty(StateKey) is not State state)
            {
                return;
            }

            activity.SetCustomProperty(StateKey, null);
            Exception? first;
            bool escaped;
            lock (state)
            {
                first = state.First;
                escaped = state.Escaped;
            }

            // Only cancellations: no record (a cancellation first never hides a later real failure).
            if (first is null)
            {
                return;
            }

            // Without a context the response is known only from the span (code-review: no status 0).
            int? knownStatus = context?.Response.StatusCode ?? activity.GetTagItem("http.response.status_code") as int?;
            var status = knownStatus ?? 0;
            var started = context?.Response.HasStarted ?? true;
            if (!escaped && status < 500)
            {
                return;
            }

            // R2: the record's error.type does not depend on sampling.
            var unanswered = escaped && status < 500 && !started;
            var errorType = status >= 500 ? status.ToString(System.Globalization.CultureInfo.InvariantCulture)
                : unanswered ? "500"
                : Failures.ErrorTypeOf(first);

            var extra = new List<KeyValuePair<string, object?>> { new("error.type", errorType) };
            if ((activity.GetTagItem("http.request.method") ?? Method(context, _knownMethods)) is { } method)
            {
                extra.Add(new("http.request.method", method));
            }

            if ((activity.GetTagItem("http.route") ?? Route(context)) is { } route)
            {
                extra.Add(new("http.route", route));
            }

            if (unanswered)
            {
                extra.Add(new("http.response.status_code", 500));
            }
            else if (activity.GetTagItem("http.response.status_code") is { } tagged)
            {
                extra.Add(new("http.response.status_code", tagged));
            }
            else if (knownStatus is { } answered)
            {
                extra.Add(new("http.response.status_code", answered));
            }

            foreach (var key in RpcKeys)
            {
                if (activity.GetTagItem(key) is { } value)
                {
                    extra.Add(new(key, value));
                }
            }

            // The span may still carry the instrumentation's older status key here: the sanitizing
            // processor renames it when the span ends (specs/semconv-v1.45 SV-D3).
            if (GrpcSpanRules.StatusCode(activity) is { } rpcStatus)
            {
                extra.Add(new(GrpcSpanRules.StatusCodeKey, rpcStatus));
            }

            activity.SetCustomProperty(RecordedKey, true);
            Failures.WriteRecord(first, Failures.ErrorTypeOf(first), activity, markingStack: false, extra, _channel);
        }

        /// <summary>
        /// The known methods as upstream builds them (<c>RequestDataHelper</c>, Instrumentation.AspNetCore
        /// 1.21.0): the variable's comma-separated entries (empty entries dropped, case-insensitive, the
        /// entry as written is the normalized form) when it has any, else the nine semconv methods plus
        /// <c>QUERY</c> on runtimes other than .NET 9.
        /// </summary>
        internal static Dictionary<string, string> KnownMethods(string? variable, int runtimeMajor)
        {
            var supplied = variable?.Split(',', StringSplitOptions.RemoveEmptyEntries);
            var set = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            if (supplied is { Length: > 0 })
            {
                foreach (var m in supplied)
                {
                    set[m] = m;
                }

                return set;
            }

            foreach (var m in new[] { "GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS", "TRACE", "PATCH", "CONNECT" })
            {
                set[m] = m;
            }

            if (runtimeMajor != 9)
            {
                set["QUERY"] = "QUERY";
            }

            return set;
        }

        /// <summary>The semconv method of an unsampled request: its known form, else <c>_OTHER</c>.</summary>
        internal static string? Method(HttpContext? context, Dictionary<string, string> knownMethods)
        {
            var method = context?.Request.Method;
            if (method is null)
            {
                return null;
            }

            return knownMethods.TryGetValue(method, out var known) ? known : "_OTHER";
        }

        private static string? Route(HttpContext? context)
            => (context?.GetEndpoint() as RouteEndpoint)?.RoutePattern.RawText;

        /// <summary>The <c>httpContext</c> and <c>exception</c> properties of an unhandled-exception payload (an anonymous type).</summary>
        internal static (HttpContext? Context, Exception? Exception) Payload(object? payload)
        {
            if (payload is null)
            {
                return (null, null);
            }

            var (context, exception) = Payloads.GetOrAdd(payload.GetType(), static t => (
                t.GetProperty("httpContext", BindingFlags.Public | BindingFlags.Instance | BindingFlags.IgnoreCase),
                t.GetProperty("exception", BindingFlags.Public | BindingFlags.Instance | BindingFlags.IgnoreCase)));
            return (context?.GetValue(payload) as HttpContext, exception?.GetValue(payload) as Exception);
        }

        void IObserver<KeyValuePair<string, object?>>.OnCompleted()
        {
        }

        void IObserver<KeyValuePair<string, object?>>.OnError(Exception error)
        {
        }

        public void Dispose()
        {
            IDisposable? subscription;
            lock (_gate)
            {
                _disposed = true;
                subscription = _subscription;
                _subscription = null;
            }

            subscription?.Dispose();
        }

        /// <summary>What the request's activity saw (this container).</summary>
        internal sealed class State
        {
            /// <summary>The first exception that is not a cancellation.</summary>
            public Exception? First { get; set; }

            public bool Escaped { get; set; }
        }
    }
}
