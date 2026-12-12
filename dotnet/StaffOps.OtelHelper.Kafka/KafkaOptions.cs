using System.Diagnostics;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// Options of a producer or consumer built by <see cref="OtelHelperProducerBuilder{TKey, TValue}"/> /
    /// <see cref="OtelHelperConsumerBuilder{TKey, TValue}"/> (specs/messaging-instrumentation design MQ-D3,
    /// MQ-D8, MQ-D15). The builder copies them at construction; later changes do not reach the client.
    /// </summary>
    public sealed class KafkaOptions
    {
        /// <summary>
        /// Whether send and process spans carry <c>kafka.message.key</c> (default <c>false</c>, MQ15): a
        /// <see cref="string"/> key, or a <c>byte[]</c> key that is valid UTF-8, cut to its first 256 code
        /// points. Other key types, a null key and bytes that are not UTF-8 leave it unset. Never on metrics or
        /// failure records.
        /// </summary>
        public bool RecordMessageKey { get; set; }

        /// <summary>
        /// The default link mode of the consumer's process spans (MQ7): <c>false</c> (default) makes the
        /// process span a child of the producer's context and links it; <c>true</c> keeps the ambient span (or
        /// a root) as the parent and only links the producer's context. A per-call
        /// <see cref="KafkaProcessOptions.LinkOnly"/> wins.
        /// </summary>
        public bool LinkOnly { get; set; }

        /// <summary>
        /// A destination template per topic (MQ3, MQ-D6): a non-empty result replaces the topic in the span
        /// name and on the metrics, and is recorded as <c>messaging.destination.template</c>; the spans keep the
        /// topic in <c>messaging.destination.name</c>. Null or an empty result: the topic. An exception from the
        /// function is contained (one diagnostics line) and the topic is used.
        /// </summary>
        public Func<string, string?>? DestinationTemplate { get; set; }

        internal KafkaOptions Copy() => new() { RecordMessageKey = RecordMessageKey, LinkOnly = LinkOnly, DestinationTemplate = DestinationTemplate };

        /// <summary>The destination of a span name and metric point: the template when one applies, else the topic.</summary>
        internal (string? Destination, bool IsTemplate) Destination(string? topic)
        {
            if (DestinationTemplate is null || topic is null)
            {
                return (topic, false);
            }

            try
            {
                var template = DestinationTemplate(topic);
                return string.IsNullOrEmpty(template) ? (topic, false) : (template, true);
            }
            catch (Exception e)
            {
                KafkaTelemetry.Contained("destination-template", e);
                return (topic, false);
            }
        }
    }

    /// <summary>Per-call options of a process span (MQ7, MQ9).</summary>
    public sealed class KafkaProcessOptions
    {
        /// <summary>The link mode of this call; null takes the consumer's <see cref="KafkaOptions.LinkOnly"/>.</summary>
        public bool? LinkOnly { get; set; }

        /// <summary>
        /// Extra links, added at span start after the producer's context and the ambient span (MQ9). A link
        /// whose context has no trace id or span id is dropped.
        /// </summary>
        public IEnumerable<ActivityLink>? Links { get; set; }
    }

    /// <summary>
    /// What the spans and points take from a client's configuration (MQ4, MQ-D6): <c>client.id</c> when the
    /// application set one (librdkafka's default <c>rdkafka</c> is not "configured"), <c>group.id</c>, the first
    /// entry of <c>bootstrap.servers</c> (else <c>metadata.broker.list</c>) as the configured broker address, and
    /// the producer's delivery-report setting (MQ-D24).
    /// </summary>
    internal sealed class KafkaClientInfo
    {
        internal const string BootstrapServers = "bootstrap.servers";
        internal const string MetadataBrokerList = "metadata.broker.list";
        internal const string ClientIdKey = "client.id";
        internal const string GroupIdKey = "group.id";
        internal const string DeliveryReportsKey = "dotnet.producer.enable.delivery.reports";

        /// <summary>No configuration: no client id, group or address (a process call without a helper consumer).</summary>
        internal static readonly KafkaClientInfo None = new(null, null, null, 0, true);

        internal KafkaClientInfo(string? clientId, string? group, string? host, int port, bool deliveryReports)
        {
            ClientId = string.IsNullOrEmpty(clientId) ? null : clientId;
            Group = string.IsNullOrEmpty(group) ? null : group;
            Host = string.IsNullOrEmpty(host) ? null : host;
            Port = port;
            DeliveryReports = deliveryReports;
        }

        internal string? ClientId { get; }

        internal string? Group { get; }

        internal string? Host { get; }

        internal int Port { get; }

        /// <summary><c>dotnet.producer.enable.delivery.reports</c> (default true; a value that is not a boolean counts as true: the client then refuses it at build).</summary>
        internal bool DeliveryReports { get; }

        /// <summary>The settings of <paramref name="config"/> (the last value of a repeated key, as the client reads a dictionary).</summary>
        internal static KafkaClientInfo From(IEnumerable<KeyValuePair<string, string>>? config)
        {
            string? Value(string key)
            {
                string? found = null;
                foreach (var pair in config ?? Array.Empty<KeyValuePair<string, string>>())
                {
                    if (pair.Key == key)
                    {
                        found = pair.Value;
                    }
                }

                return found;
            }

            var servers = Value(BootstrapServers);
            if (string.IsNullOrWhiteSpace(servers))
            {
                servers = Value(MetadataBrokerList);
            }

            var (host, port) = ParseBootstrap(servers);
            var reports = !(bool.TryParse(Value(DeliveryReportsKey)?.Trim(), out var enabled) && !enabled);
            return new KafkaClientInfo(Value(ClientIdKey), Value(GroupIdKey), host, port, reports);
        }

        /// <summary>
        /// The host and port of the first entry of a bootstrap list, as librdkafka reads it:
        /// <c>[proto://]host[:port]</c>, an IPv6 host in brackets, port 9092 when absent; anything up to a last
        /// <c>@</c> is dropped, so user information never becomes <c>server.address</c> (MQ18). (null, 0) when
        /// the entry cannot be read.
        /// </summary>
        internal static (string? Host, int Port) ParseBootstrap(string? servers)
        {
            if (string.IsNullOrWhiteSpace(servers))
            {
                return (null, 0);
            }

            var entry = servers.Split(',', 2)[0].Trim();
            var scheme = entry.IndexOf("://", StringComparison.Ordinal);
            if (scheme >= 0)
            {
                entry = entry[(scheme + 3)..];
            }

            var at = entry.LastIndexOf('@');
            if (at >= 0)
            {
                entry = entry[(at + 1)..];
            }

            entry = entry.Trim().TrimEnd('/');
            if (entry.Length == 0)
            {
                return (null, 0);
            }

            if (entry[0] == '[')
            {
                var end = entry.IndexOf(']');
                if (end <= 1)
                {
                    return (null, 0);
                }

                var host = entry[1..end];
                var rest = entry[(end + 1)..];
                if (rest.Length == 0)
                {
                    return (host, KafkaTelemetry.DefaultPort);
                }

                return rest[0] == ':' && ParsePort(rest[1..]) is { } bracketPort ? (host, bracketPort) : (null, 0);
            }

            var colons = entry.Count(c => c == ':');
            if (colons > 1)
            {
                return (entry, KafkaTelemetry.DefaultPort); // an IPv6 literal without brackets
            }

            if (colons == 0)
            {
                return (entry, KafkaTelemetry.DefaultPort);
            }

            var colon = entry.IndexOf(':');
            var name = entry[..colon];
            return name.Length > 0 && ParsePort(entry[(colon + 1)..]) is { } port ? (name, port) : (null, 0);
        }

        private static int? ParsePort(string text)
        {
            if (text.Length == 0 || !text.All(char.IsAsciiDigit) || text.Length > 5)
            {
                return null;
            }

            var value = int.Parse(text, System.Globalization.CultureInfo.InvariantCulture);
            return value is >= 1 and <= 65535 ? value : null;
        }
    }
}
