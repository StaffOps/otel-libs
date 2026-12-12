using System.Diagnostics;
using Confluent.Kafka;
using OpenTelemetry;
using OpenTelemetry.Context.Propagation;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// The outbox and send-links scopes of the helper's Kafka producers, and the process span for a consumed
    /// message without a helper consumer (specs/messaging-instrumentation MQ7–MQ9; design MQ-D8–MQ-D10).
    /// </summary>
    public static class KafkaMessaging
    {
        private static readonly AsyncLocal<OutboxScope?> CurrentOutbox = new();
        private static readonly AsyncLocal<ActivityLink[]?> CurrentSendLinks = new();

        /// <summary>
        /// The current context as a string map (<c>traceparent</c>, and <c>tracestate</c> and <c>baggage</c> when
        /// not empty), written by the global propagator from <see cref="Activity.Current"/> and
        /// <see cref="Baggage.Current"/>, for storage with an outbox row (MQ8). Empty when there is nothing to
        /// propagate or <c>OTEL_PROPAGATORS=none</c>.
        /// </summary>
        public static IReadOnlyDictionary<string, string> StoreContext()
            => KafkaHeaders.InjectToMap(new PropagationContext(Activity.Current?.Context ?? default, Baggage.Current));

        /// <summary>
        /// Declares <paramref name="stored"/> (a map from <see cref="StoreContext"/>) for every send of a helper
        /// producer made inside the returned scope, until it is disposed (MQ8, design MQ-D9): the send span is a
        /// child of the stored context, links to the span current here (the relay's span, when valid), injects its
        /// own context and the stored baggage. When the map holds no valid trace context the send span is a child
        /// of the current context, keeps the relay link, and one diagnostics line names the reason
        /// (<c>missing traceparent</c> / <c>malformed traceparent</c>): at once the first time in the process,
        /// then at most once per reason every five minutes with the count since the last line. The map's values
        /// are never printed. Dispose the scope on the flow that created it (a <c>using</c>).
        /// </summary>
        /// <param name="stored">The stored map; null is a map without a trace context.</param>
        /// <returns>The scope; disposing it restores the previous outbox scope.</returns>
        public static IDisposable BeginOutbox(IReadOnlyDictionary<string, string>? stored)
        {
            var extracted = KafkaHeaders.ExtractMap(stored);
            var relay = Activity.Current?.Context ?? default;
            var scope = new OutboxScope(extracted.ActivityContext, extracted.Baggage, relay);
            if (!IsValid(extracted.ActivityContext) && KafkaHeaders.ReadsTraceparent())
            {
                var traceparent = stored is not null && stored.TryGetValue("traceparent", out var value) ? value : null;
                KafkaOutboxDiagnostics.Note(string.IsNullOrWhiteSpace(traceparent)
                    ? KafkaOutboxDiagnostics.MissingTraceparent
                    : KafkaOutboxDiagnostics.MalformedTraceparent);
            }

            var previous = CurrentOutbox.Value;
            CurrentOutbox.Value = scope;
            return new Restore(() => CurrentOutbox.Value = previous);
        }

        /// <summary>
        /// Adds <paramref name="links"/> to every send span of a helper producer started inside the returned
        /// scope, at span start, after the outbox relay link (MQ9, design MQ-D10). A link whose context has no
        /// trace id or span id is dropped; null adds none; nested scopes add up.
        /// </summary>
        /// <param name="links">The links.</param>
        /// <returns>The scope; disposing it restores the previous links.</returns>
        public static IDisposable BeginSendLinks(IEnumerable<ActivityLink>? links)
        {
            var previous = CurrentSendLinks.Value;
            CurrentSendLinks.Value = (previous ?? Array.Empty<ActivityLink>()).Concat(ValidLinks(links)).ToArray();
            return new Restore(() => CurrentSendLinks.Value = previous);
        }

        /// <summary>The <c>params</c> form of the send-links scope (the same API as the RabbitMQ package's).</summary>
        /// <param name="links">The links; null adds none.</param>
        /// <returns>The scope; disposing it restores the previous links.</returns>
        public static IDisposable BeginSendLinks(params ActivityLink[]? links) => BeginSendLinks((IEnumerable<ActivityLink>?)links);

        /// <summary>
        /// Runs <paramref name="handler"/> for <paramref name="result"/> inside a CONSUMER span
        /// <c>process {topic}</c>, without a helper consumer: the span has no consumer group, client id or
        /// <c>server.*</c>, and the default link mode (see
        /// <see cref="OtelKafkaExtensions.ProcessAsync{TKey, TValue}"/>
        /// for the rest of the contract).
        /// </summary>
        /// <typeparam name="TKey">The message key type.</typeparam>
        /// <typeparam name="TValue">The message value type.</typeparam>
        /// <param name="result">The consumed message.</param>
        /// <param name="handler">The application's handler.</param>
        /// <param name="options">Per-call link mode and extra links.</param>
        /// <param name="cancellationToken">The caller's token, passed to the handler.</param>
        /// <returns>The handler's task; its exception is rethrown unchanged.</returns>
        public static Task ProcessAsync<TKey, TValue>(ConsumeResult<TKey, TValue> result,
            Func<ConsumeResult<TKey, TValue>, CancellationToken, Task> handler,
            KafkaProcessOptions? options = null, CancellationToken cancellationToken = default)
            => KafkaProcess.RunAsync(KafkaClientInfo.None, null, result, handler, options, cancellationToken);

        /// <summary>The synchronous form of <see cref="ProcessAsync{TKey, TValue}"/>.</summary>
        /// <typeparam name="TKey">The message key type.</typeparam>
        /// <typeparam name="TValue">The message value type.</typeparam>
        /// <param name="result">The consumed message.</param>
        /// <param name="handler">The application's handler.</param>
        /// <param name="options">Per-call link mode and extra links.</param>
        public static void Process<TKey, TValue>(ConsumeResult<TKey, TValue> result, Action<ConsumeResult<TKey, TValue>> handler,
            KafkaProcessOptions? options = null)
            => KafkaProcess.Run(KafkaClientInfo.None, null, result, handler, options);

        /// <summary>The outbox scope current on this flow, or null.</summary>
        internal static OutboxScope? Outbox => CurrentOutbox.Value;

        /// <summary>The send links current on this flow (never null).</summary>
        internal static ActivityLink[] SendLinks => CurrentSendLinks.Value ?? Array.Empty<ActivityLink>();

        /// <summary>A context with a trace id and a span id.</summary>
        internal static bool IsValid(ActivityContext context)
            => context.TraceId != default && context.SpanId != default;

        /// <summary>The links whose context is valid, in order.</summary>
        internal static IEnumerable<ActivityLink> ValidLinks(IEnumerable<ActivityLink>? links)
            => (links ?? Array.Empty<ActivityLink>()).Where(l => IsValid(l.Context));

        /// <summary>A stored context declared for the sends of a scope (design MQ-D9).</summary>
        internal sealed class OutboxScope
        {
            internal OutboxScope(ActivityContext stored, Baggage baggage, ActivityContext relay)
            {
                Stored = stored;
                Baggage = baggage;
                Relay = relay;
            }

            internal ActivityContext Stored { get; }

            internal Baggage Baggage { get; }

            internal ActivityContext Relay { get; }
        }

        private sealed class Restore : IDisposable
        {
            private Action? _restore;

            internal Restore(Action restore) => _restore = restore;

            public void Dispose() => Interlocked.Exchange(ref _restore, null)?.Invoke();
        }
    }
}
