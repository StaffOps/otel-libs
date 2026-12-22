using System.Text;
using Confluent.Kafka;
using OpenTelemetry;
using OpenTelemetry.Context.Propagation;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// The header carrier of Confluent.Kafka <see cref="Headers"/> (specs/messaging-instrumentation MQ6, design
    /// MQ-D7): reads take the <b>last</b> header of a key, decoded as UTF-8; writes go into a copy, never into
    /// the caller's <see cref="Headers"/>. Only the global propagator (<c>OTEL_PROPAGATORS</c>) reads and writes.
    /// </summary>
    internal static class KafkaHeaders
    {
        private static readonly Func<Headers?, string, IEnumerable<string>?> Getter = Get;

        private static readonly Action<Dictionary<string, string>, string, string> Setter = (carrier, key, value) => carrier[key] = value;

        /// <summary>The value of the last header named <paramref name="key"/>; null without one (or with a null value).</summary>
        internal static IEnumerable<string>? Get(Headers? headers, string key)
        {
            if (headers is null)
            {
                return null;
            }

            byte[]? last = null;
            var found = false;
            foreach (var header in headers)
            {
                if (header is not null && header.Key == key)
                {
                    last = header.GetValueBytes();
                    found = true;
                }
            }

            return found && last is not null ? new[] { Encoding.UTF8.GetString(last) } : null;
        }

        /// <summary>The creation context and baggage of <paramref name="headers"/> (the global propagator).</summary>
        internal static PropagationContext Extract(Headers? headers)
            => Propagators.DefaultTextMapPropagator.Extract(default, headers, Getter);

        /// <summary>The fields the global propagator writes, as a string map (the outbox store, MQ8).</summary>
        internal static Dictionary<string, string> InjectToMap(PropagationContext context)
        {
            var carrier = new Dictionary<string, string>(StringComparer.Ordinal);
            Propagators.DefaultTextMapPropagator.Inject(context, carrier, Setter);
            return carrier;
        }

        /// <summary>The context of a stored outbox map (the global propagator, nothing ambient).</summary>
        internal static PropagationContext ExtractMap(IReadOnlyDictionary<string, string>? stored)
            => Propagators.DefaultTextMapPropagator.Extract(default, stored, static (map, key) =>
                map is not null && map.TryGetValue(key, out var value) ? new[] { value } : null);

        /// <summary>Whether the global propagator reads <c>traceparent</c> (not with <c>OTEL_PROPAGATORS=none</c>).</summary>
        internal static bool ReadsTraceparent()
            => Propagators.DefaultTextMapPropagator.Fields?.Contains("traceparent") ?? false;

        /// <summary>
        /// The headers to send: a new <see cref="Headers"/> with the caller's headers in order, minus every
        /// header whose key the propagator owns (its fields and what it wrote: a stale <c>tracestate</c> goes
        /// too), then the injected keys in ordinal order. The caller's <paramref name="original"/> is returned
        /// unchanged when the propagator writes nothing.
        /// </summary>
        internal static Headers? Inject(PropagationContext context, Headers? original)
        {
            var injected = InjectToMap(context);
            if (injected.Count == 0)
            {
                return original;
            }

            var owned = new HashSet<string>(injected.Keys, StringComparer.Ordinal);
            if (Propagators.DefaultTextMapPropagator.Fields is { } fields)
            {
                owned.UnionWith(fields);
            }

            var copy = new Headers();
            if (original is not null)
            {
                foreach (var header in original)
                {
                    if (header is not null && !owned.Contains(header.Key))
                    {
                        copy.Add(header.Key, header.GetValueBytes());
                    }
                }
            }

            foreach (var key in injected.Keys.OrderBy(k => k, StringComparer.Ordinal))
            {
                copy.Add(key, Encoding.UTF8.GetBytes(injected[key]));
            }

            return copy;
        }
    }
}
