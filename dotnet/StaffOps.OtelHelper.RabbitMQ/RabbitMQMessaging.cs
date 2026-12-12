using System.Collections.Immutable;
using System.Diagnostics;
using OpenTelemetry;
using OpenTelemetry.Context.Propagation;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// The scopes that shape the publish spans made inside them (specs/messaging-instrumentation MQ8, MQ9; design
    /// MQ-D9, MQ-D10): an outbox relay's stored context, extra links and a destination template. Each
    /// <c>Begin…</c> returns a scope to dispose (<c>using</c>); the scope flows with the async context, as
    /// <see cref="Activity.Current"/> does. The names carry the system (<c>RabbitMQ…</c>) so that an application
    /// that also uses the Kafka package has no ambiguous type.
    /// </summary>
    public static class RabbitMQMessaging
    {
        private static readonly AsyncLocal<OutboxScope?> Outbox = new();
        private static readonly AsyncLocal<ImmutableList<ActivityLink>?> Links = new();
        private static readonly AsyncLocal<string?> Template = new();
        private static readonly IReadOnlyDictionary<string, string> EmptyMap = new Dictionary<string, string>();

        /// <summary>
        /// The current trace context and baggage as a string map (<c>traceparent</c>, <c>tracestate</c>,
        /// <c>baggage</c>, as <c>OTEL_PROPAGATORS</c> writes them), to save with an outbox row and give to
        /// <see cref="BeginOutbox"/> in the relay (MQ8).
        /// </summary>
        public static IReadOnlyDictionary<string, string> StoreContext()
        {
            var stored = new Dictionary<string, string>(StringComparer.Ordinal);
            Propagators.DefaultTextMapPropagator.Inject(
                new PropagationContext(Activity.Current?.Context ?? default, Baggage.Current), stored, static (map, key, value) => map[key] = value);
            return stored;
        }

        /// <summary>
        /// The outbox relay scope (MQ8, design MQ-D9): every publish inside it is a send span that is a child of
        /// the stored context (a map from <see cref="StoreContext"/>), links to the span current here (the relay's
        /// span), injects its own context and the stored baggage. A map without a valid trace context leaves the
        /// send spans under the current span, with the same link, and writes one diagnostics line per reason
        /// (<c>missing traceparent</c> / <c>malformed traceparent</c>): the first occurrence at once, then at most
        /// one per reason every five minutes, with the count since the last line; never the map's values. No line
        /// when the global propagator reads no <c>traceparent</c> (<c>OTEL_PROPAGATORS=none</c>). This deviates from
        /// semantic conventions, which keep a custom creation context unchanged (owner ruling R5).
        /// </summary>
        /// <param name="stored">The stored map; null is a map without a trace context (the same API as the Kafka package's).</param>
        /// <returns>The scope; disposing it restores the previous outbox scope.</returns>
        public static IDisposable BeginOutbox(IReadOnlyDictionary<string, string>? stored)
        {
            IReadOnlyDictionary<string, string> map = stored ?? EmptyMap;
            PropagationContext extracted;
            try
            {
                extracted = Propagators.DefaultTextMapPropagator.Extract(default, map, static (carrier, key)
                    => carrier.TryGetValue(key, out var value) ? new[] { value } : Enumerable.Empty<string>());
            }
            catch (Exception ex)
            {
                RabbitMQTelemetry.Contained("outbox-extract", ex);
                extracted = default;
            }

            var scope = new OutboxScope(extracted.ActivityContext, extracted.Baggage, Activity.Current?.Context ?? default);
            if (!RabbitMQTelemetry.IsValid(scope.Stored) && RabbitMQTelemetry.ReadsTraceparent())
            {
                RabbitMQOutboxDiagnostics.Note(map.TryGetValue("traceparent", out var traceparent) && !string.IsNullOrEmpty(traceparent)
                    ? RabbitMQOutboxDiagnostics.MalformedTraceparent
                    : RabbitMQOutboxDiagnostics.MissingTraceparent);
            }

            return Scope.Set(Outbox, scope);
        }

        /// <summary>
        /// The send-links scope (MQ9, design MQ-D10): every publish inside it starts its span with these links,
        /// after the links of an enclosing scope. Invalid span contexts are dropped; null adds none.
        /// </summary>
        /// <param name="links">The links.</param>
        /// <returns>The scope; disposing it restores the previous links.</returns>
        public static IDisposable BeginSendLinks(IEnumerable<ActivityLink>? links)
        {
            var current = Links.Value ?? ImmutableList<ActivityLink>.Empty;
            return Scope.Set(Links, current.AddRange(RabbitMQTelemetry.ValidLinks(links ?? Array.Empty<ActivityLink>())));
        }

        /// <summary>The <c>params</c> form of the send-links scope (the same API as the Kafka package's).</summary>
        /// <param name="links">The links; null adds none.</param>
        /// <returns>The scope; disposing it restores the previous links.</returns>
        public static IDisposable BeginSendLinks(params ActivityLink[]? links) => BeginSendLinks((IEnumerable<ActivityLink>?)links);

        /// <summary>
        /// The send-template scope: every publish inside it uses <paramref name="template"/> as its
        /// <c>messaging.destination.template</c>, span-name destination and metric destination instead of the
        /// exchange (MQ3; Go <c>WithDestinationTemplate</c>, Python <c>send_template</c>).
        /// </summary>
        /// <exception cref="ArgumentException"><paramref name="template"/> is null, empty or blank.</exception>
        public static IDisposable BeginSendTemplate(string template)
        {
            if (string.IsNullOrWhiteSpace(template))
            {
                throw new ArgumentException("BeginSendTemplate(): the template must be a non-blank string", nameof(template));
            }

            return Scope.Set(Template, template);
        }

        /// <summary>The outbox scope of the current flow, or null.</summary>
        internal static OutboxScope? CurrentOutbox => Outbox.Value;

        /// <summary>The send links of the current flow (valid ones only).</summary>
        internal static IReadOnlyList<ActivityLink> CurrentLinks => (IReadOnlyList<ActivityLink>?)Links.Value ?? Array.Empty<ActivityLink>();

        /// <summary>The send template of the current flow, or null.</summary>
        internal static string? CurrentTemplate => Template.Value;

        /// <summary>What an outbox scope holds.</summary>
        internal sealed record OutboxScope(ActivityContext Stored, Baggage Baggage, ActivityContext Relay);

        /// <summary>A scope that restores the previous value of its <see cref="AsyncLocal{T}"/> once, when disposed.</summary>
        private sealed class Scope<T> : IDisposable
        {
            private readonly AsyncLocal<T> _local;
            private readonly T _previous;
            private int _disposed;

            internal Scope(AsyncLocal<T> local, T previous)
            {
                _local = local;
                _previous = previous;
            }

            public void Dispose()
            {
                if (Interlocked.Exchange(ref _disposed, 1) == 0)
                {
                    _local.Value = _previous;
                }
            }
        }

        private static class Scope
        {
            internal static IDisposable Set<T>(AsyncLocal<T> local, T value)
            {
                var scope = new Scope<T>(local, local.Value!); // AsyncLocal<T>.Value is T?; restored as read
                local.Value = value;
                return scope;
            }
        }
    }
}
