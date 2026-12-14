using System.Diagnostics;
using System.Diagnostics.Metrics;
using System.Globalization;
using System.Text;
using OpenTelemetry.Context.Propagation;
using RabbitMQ.Client;
using RabbitMQ.Client.Exceptions;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// The package's scope, its <see cref="ActivitySource"/> and <see cref="Meter"/>, the four messaging
    /// instruments, the semantic-convention keys (v1.45, specs/messaging-instrumentation MQ2, MQ3, MQ5, MQ10,
    /// MQ16; design MQ-D4, MQ-D6, MQ-D14, MQ-D16) and the <c>error.type</c> table of design MQ-D11. The keys are
    /// local constants: no semantic-conventions package is referenced and no pre-v1.45 key exists here.
    /// </summary>
    internal static class RabbitMQTelemetry
    {
        internal const string ScopeName = "StaffOps.OtelHelper.RabbitMQ";
        internal const string SchemaUrl = "https://opentelemetry.io/schemas/1.45.0";

        internal const string SystemName = "messaging.system.name";
        internal const string OperationName = "messaging.operation.name";
        internal const string OperationType = "messaging.operation.type";
        internal const string DestinationName = "messaging.destination.name";
        internal const string DestinationTemplate = "messaging.destination.template";
        internal const string DestinationAnonymous = "messaging.destination.anonymous";
        internal const string DestinationTemporary = "messaging.destination.temporary";
        internal const string MessageId = "messaging.message.id";
        internal const string ConversationId = "messaging.message.conversation_id";
        internal const string RoutingKey = "rabbitmq.destination.routing_key";
        internal const string DeliveryTag = "rabbitmq.message.delivery_tag";
        internal const string ServerAddressKey = "server.address";
        internal const string ServerPortKey = "server.port";
        internal const string ErrorType = "error.type";
        internal const string Settlement = "otelhelper.messaging.settlement";
        internal const string Requeue = "otelhelper.messaging.requeue";
        internal const string GaugeQueueName = "otelhelper.rabbitmq.queue.name";
        internal const string GaugeVhostName = "otelhelper.rabbitmq.vhost.name";

        internal const string OperationDurationName = "messaging.client.operation.duration";
        internal const string SentMessagesName = "messaging.client.sent.messages";
        internal const string ConsumedMessagesName = "messaging.client.consumed.messages";
        internal const string ProcessDurationName = "messaging.process.duration";
        internal const string QueueMessagesName = "otelhelper.rabbitmq.queue.messages";

        internal const string SystemRabbitMQ = "rabbitmq";
        internal const string Publish = "publish";
        internal const string Send = "send";
        internal const string Process = "process";
        internal const string DefaultExchange = "amq.default";
        internal const string Nack = "nack";
        internal const string Reject = "reject";

        internal const string BrokerNack = "broker-nack";
        internal const string ChannelError = "channel-error";
        internal const string NoRoute = "no-route";
        internal const string Other = "_OTHER";

        /// <summary>The package version (the scope version), without build metadata.</summary>
        internal static readonly string? Version = HelperVersion.Of(typeof(RabbitMQTelemetry).Assembly);

        /// <summary>The semconv advisory buckets of the two duration histograms (SC45/messaging-metrics.md).</summary>
        internal static readonly double[] Buckets = { 0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10 };

        /// <summary>The source of every publish and process span (MQ16): name, package version and schema URL.</summary>
        internal static readonly ActivitySource Source = new(new ActivitySourceOptions(ScopeName) { Version = Version, TelemetrySchemaUrl = SchemaUrl });

        /// <summary>The meter of the four messaging instruments and of the queue-depth gauge.</summary>
        internal static readonly Meter Meter = new(new MeterOptions(ScopeName) { Version = Version, TelemetrySchemaUrl = SchemaUrl });

        internal static readonly Histogram<double> OperationDuration = Meter.CreateHistogram<double>(OperationDurationName, "s",
            "Duration of messaging operation initiated by a producer or consumer client.", null,
            new InstrumentAdvice<double> { HistogramBucketBoundaries = Buckets });

        internal static readonly Counter<long> SentMessages = Meter.CreateCounter<long>(SentMessagesName, "{message}",
            "Number of messages producer attempted to send to the broker.");

        internal static readonly Counter<long> ConsumedMessages = Meter.CreateCounter<long>(ConsumedMessagesName, "{message}",
            "Number of messages that were delivered to the application.");

        internal static readonly Histogram<double> ProcessDuration = Meter.CreateHistogram<double>(ProcessDurationName, "s",
            "Duration of processing operation.", null,
            new InstrumentAdvice<double> { HistogramBucketBoundaries = Buckets });

        /// <summary>
        /// The AMQP 0-9-1 reply codes of channel and connection exceptions, as their constant names in
        /// lower-hyphen form, the style of the semconv examples (SC45/rabbitmq.md:77; design MQ-D11 item 2). The
        /// same table as Go's <c>amqpReplyNames</c>.
        /// </summary>
        internal static readonly IReadOnlyDictionary<int, string> ReplyNames = new Dictionary<int, string>
        {
            [311] = "content-too-large",
            [312] = "no-route",
            [313] = "no-consumers",
            [320] = "connection-forced",
            [402] = "invalid-path",
            [403] = "access-refused",
            [404] = "not-found",
            [405] = "resource-locked",
            [406] = "precondition-failed",
            [501] = "frame-error",
            [502] = "syntax-error",
            [503] = "command-invalid",
            [504] = "channel-error",
            [505] = "unexpected-frame",
            [506] = "resource-error",
            [530] = "not-allowed",
            [540] = "not-implemented",
            [541] = "internal-error",
        };

        /// <summary>Test seam: a sink that replaces the process's one.</summary>
        internal static IOtelHelperDiagnostics? SinkOverride { get; set; }

        /// <summary>Test seam: the failure channel of the records (null = the process's, <c>FailureChannel.Current</c>).</summary>
        internal static FailureChannel? ChannelOverride { get; set; }

        /// <summary>The container's diagnostics sink (the process's failure channel), else the fallback sink.</summary>
        internal static IOtelHelperDiagnostics Sink => SinkOverride ?? FailureChannel.Current?.Diagnostics ?? OtelHelperDiagnostics.Fallback;

        /// <summary>The link-only default of the process spans (<see cref="RabbitMQOptions.LinkOnly"/>), process-wide.</summary>
        internal static bool LinkOnly { get; set; }

        /// <summary>"{operation} {destination}", or the operation alone without a destination (MQ-D6).</summary>
        internal static string SpanName(string operation, string? destination)
            => string.IsNullOrEmpty(destination) ? operation : operation + " " + destination;

        /// <summary>
        /// <c>messaging.destination.name</c> of a publish (MQ5): "{exchange}:{routing key}" when both are set,
        /// else the one that is, else <c>amq.default</c>.
        /// </summary>
        internal static string SendDestination(string exchange, string routingKey)
        {
            if (exchange.Length > 0 && routingKey.Length > 0)
            {
                return exchange + ":" + routingKey;
            }

            if (exchange.Length > 0)
            {
                return exchange;
            }

            return routingKey.Length > 0 ? routingKey : DefaultExchange;
        }

        /// <summary>
        /// The default template of a publish (design MQ-D6, owner ruling 2026-12-14, MX14): the exchange; for the
        /// default exchange the routing key, which is the target queue, except a server-named queue
        /// (<c>amq.gen-</c>), the direct reply-to pseudo-queue (<c>amq.rabbitmq.reply-to</c>) and an empty key,
        /// which keep <c>amq.default</c>.
        /// </summary>
        internal static string SendTemplate(string exchange, string routingKey)
        {
            if (exchange.Length > 0)
            {
                return exchange;
            }

            if (routingKey.Length == 0 || IsServerNamed(routingKey)
                || routingKey.StartsWith("amq.rabbitmq.reply-to", StringComparison.Ordinal))
            {
                return DefaultExchange;
            }

            return routingKey;
        }

        /// <summary>
        /// <c>messaging.destination.name</c> of a process span (MQ5): "{exchange}:{routing key}:{queue}", empty
        /// parts left out, the queue left out when it is unknown, anonymous or temporary
        /// (<paramref name="queuePart"/> empty), the routing key left out only when it equals the queue part
        /// actually emitted. So the reply of an RPC on the default exchange (routing key = an anonymous queue) keeps
        /// its routing key as the name (SC45/rabbitmq.md:324; MX14 review H1).
        /// </summary>
        internal static string ProcessDestination(string exchange, string routingKey, string queuePart)
        {
            var parts = new List<string>(3);
            if (exchange.Length > 0)
            {
                parts.Add(exchange);
            }

            if (routingKey.Length > 0 && routingKey != queuePart)
            {
                parts.Add(routingKey);
            }

            if (queuePart.Length > 0)
            {
                parts.Add(queuePart);
            }

            return string.Join(":", parts);
        }

        /// <summary>A server-named queue (design MQ-D6).</summary>
        internal static bool IsServerNamed(string queue) => queue.StartsWith("amq.gen-", StringComparison.Ordinal);

        /// <summary>
        /// The destination of a metric point (design MQ-D14, corrected 2026-12-12 MX6):
        /// <c>messaging.destination.template</c>, the template when one applies, else the exchange
        /// (<c>amq.default</c> for the default exchange). Never the composite destination name or the routing key.
        /// </summary>
        internal static string MetricDestination(string? template, string exchange)
            => !string.IsNullOrEmpty(template) ? template : exchange.Length > 0 ? exchange : DefaultExchange;

        /// <summary>A valid span context: non-zero trace and span ids.</summary>
        internal static bool IsValid(ActivityContext context) => context.TraceId != default && context.SpanId != default;

        /// <summary>The valid ones of <paramref name="links"/> (MQ9: an invalid span context is dropped).</summary>
        internal static IEnumerable<ActivityLink> ValidLinks(IEnumerable<ActivityLink>? links)
            => links is null ? Enumerable.Empty<ActivityLink>() : links.Where(l => IsValid(l.Context));

        /// <summary>Whether the global propagator reads a <c>traceparent</c> (none with <c>OTEL_PROPAGATORS=none</c>).</summary>
        internal static bool ReadsTraceparent()
        {
            try
            {
                return Propagators.DefaultTextMapPropagator.Fields?.Contains("traceparent") == true;
            }
            catch (Exception)
            {
                return false;
            }
        }

        /// <summary>
        /// The header getter of the global propagator (design MQ-D7): a <see cref="string"/> value, or a
        /// <see cref="byte"/> array (how RabbitMQ.Client delivers an AMQP long string) read as UTF-8. A dictionary
        /// holds one value per key, so a repeated key cannot occur.
        /// </summary>
        internal static IEnumerable<string>? GetHeader(IDictionary<string, object?> headers, string key)
        {
            if (!headers.TryGetValue(key, out var value))
            {
                return null;
            }

            return value switch
            {
                string s => new[] { s },
                byte[] bytes => new[] { Encoding.UTF8.GetString(bytes) },
                ReadOnlyMemory<byte> memory => new[] { Encoding.UTF8.GetString(memory.Span) },
                _ => null,
            };
        }

        /// <summary>The header setter of the global propagator: a <see cref="string"/> value (an AMQP long string).</summary>
        internal static void SetHeader(IDictionary<string, object?> headers, string key, string value) => headers[key] = value;

        /// <summary>
        /// <c>error.type</c> of a failed publish (design MQ-D11 item 2), checked at RabbitMQ.Client 7.3.0:
        /// <list type="bullet">
        /// <item>a <c>basic.return</c> of a mandatory message (<c>PublishReturnException</c>, raised with publisher
        /// confirmation tracking on): the AMQP name of its reply code, 312 = <c>no-route</c>, the Python rule;</item>
        /// <item>a confirm nack (<c>PublishException</c> with <c>IsReturn == false</c>): <c>broker-nack</c>;</item>
        /// <item>a publish or confirm lost to a closed channel or connection (<c>OperationInterruptedException</c>
        /// and its subclass <c>AlreadyClosedException</c>, which RabbitMQ.Client gives every pending confirm at a
        /// channel shutdown): the AMQP name of the close's reply code, <c>channel-error</c> for a normal close
        /// (200: the application closed the channel or connection, as Go's <c>ErrClosed</c>);</item>
        /// <item>anything else: the D15 type (<c>Failures.ErrorTypeOf</c>), never empty.</item>
        /// </list>
        /// </summary>
        internal static string SendErrorType(Exception exception)
        {
            switch (exception)
            {
                case PublishReturnException returned:
                    return ReplyNames.TryGetValue(returned.ReplyCode, out var returnName) ? returnName : Other;
                case PublishException published:
                    return published.IsReturn ? NoRoute : BrokerNack;
                case OperationInterruptedException { ShutdownReason: { } reason }:
                    if (reason.ReplyCode == 200)
                    {
                        return ChannelError;
                    }

                    return ReplyNames.TryGetValue(reason.ReplyCode, out var closeName) ? closeName : D15Type(exception);
                default:
                    return D15Type(exception);
            }
        }

        /// <summary>The D15 type of <paramref name="exception"/> (the override, else the type's full name); never throws.</summary>
        internal static string D15Type(Exception exception)
        {
            try
            {
                var type = Failures.ErrorTypeOf(exception);
                return string.IsNullOrEmpty(type) ? Other : type;
            }
            catch (Exception)
            {
                return exception.GetType().FullName ?? Other;
            }
        }

        /// <summary>
        /// A cancellation by the caller (design MQ-D11 item 1): an <see cref="OperationCanceledException"/> (or a
        /// tree of them, <c>Failures.IsCancellation</c>) while the caller's token is cancelled.
        /// RabbitMQ.Client surfaces its own <c>ContinuationTimeout</c> as an <see cref="OperationCanceledException"/>
        /// too, with the caller's token not cancelled: that is a failure.
        /// </summary>
        internal static bool IsCallerCancellation(Exception exception, CancellationToken callerToken)
            => callerToken.IsCancellationRequested && Failures.IsCancellation(exception);

        /// <summary>
        /// Reports, once per sink and site, that the package contained an exception of its own and wrote less
        /// telemetry. Only the exception's type is printed.
        /// </summary>
        internal static void Contained(string site, Exception exception)
        {
            try
            {
                Sink.ReportOnce("rabbitmq-contained:" + site, DiagnosticLevel.Warn,
                    "RabbitMQ: the helper's instrumentation contained a failure and wrote less telemetry",
                    ("site", site), ("error", exception.GetType().Name));
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }

        internal static string Text(long value) => value.ToString(CultureInfo.InvariantCulture);
    }

    /// <summary>
    /// The configured broker address of a channel (design MQ-D6): the host name and port of the connection's
    /// endpoint as given to the factory (not the resolved IP), never the user, password or virtual host.
    /// </summary>
    internal sealed record ServerAddress(string Host, int Port)
    {
        /// <summary>The address of <paramref name="endpoint"/>; null without a host name. IPv6 brackets are dropped.</summary>
        internal static ServerAddress? From(AmqpTcpEndpoint? endpoint)
        {
            if (endpoint is null)
            {
                return null;
            }

            var host = endpoint.HostName;
            if (string.IsNullOrEmpty(host))
            {
                return null;
            }

            if (host.Length > 2 && host[0] == '[' && host[^1] == ']')
            {
                host = host[1..^1];
            }

            // AmqpTcpEndpoint.Port resolves the default port (5672, 5671 with TLS) itself.
            return new ServerAddress(host, endpoint.Port);
        }

        /// <summary>Adds <c>server.address</c> and (when known) <c>server.port</c> to <paramref name="tags"/>.</summary>
        internal void AddTo(ref TagList tags)
        {
            tags.Add(RabbitMQTelemetry.ServerAddressKey, Host);
            if (Port > 0)
            {
                tags.Add(RabbitMQTelemetry.ServerPortKey, Port);
            }
        }

        /// <summary>Adds <c>server.address</c> and (when known) <c>server.port</c> to <paramref name="tags"/>.</summary>
        internal void AddTo(List<KeyValuePair<string, object?>> tags)
        {
            tags.Add(new(RabbitMQTelemetry.ServerAddressKey, Host));
            if (Port > 0)
            {
                tags.Add(new(RabbitMQTelemetry.ServerPortKey, Port));
            }
        }
    }

    /// <summary>
    /// The diagnostics line of an outbox scope entered with a stored map that holds no valid trace context
    /// (MQ8; design MQ-D9 item 4, owner ruling 2026-12-12): the first occurrence of a reason writes its line at
    /// once; later ones are counted and written at most once per reason every five minutes, with the count since
    /// the last line. The map's values are never printed. Process-wide, as in Go, Python and Node.js.
    /// </summary>
    internal static class RabbitMQOutboxDiagnostics
    {
        internal const string MissingTraceparent = "missing traceparent";
        internal const string MalformedTraceparent = "malformed traceparent";

        internal static readonly TimeSpan Interval = TimeSpan.FromMinutes(5);

        private static readonly object Gate = new();
        private static readonly Dictionary<string, State> States = new(StringComparer.Ordinal);

        /// <summary>The clock of the lines (tests replace it).</summary>
        internal static TimeProvider Clock { get; set; } = TimeProvider.System;

        /// <summary>Counts one occurrence of <paramref name="reason"/> and writes a line when one is due.</summary>
        internal static void Note(string reason)
        {
            long count;
            bool first;
            lock (Gate)
            {
                var now = Clock.GetUtcNow();
                if (!States.TryGetValue(reason, out var state))
                {
                    States[reason] = new State { Last = now };
                    count = 1;
                    first = true;
                }
                else
                {
                    state.Pending++;
                    if (now - state.Last < Interval)
                    {
                        return;
                    }

                    count = state.Pending;
                    state.Pending = 0;
                    state.Last = now;
                    first = false;
                }
            }

            try
            {
                var when = first ? "(first occurrence)" : "(" + RabbitMQTelemetry.Text(count) + " since the last line)";
                RabbitMQTelemetry.Sink.Report(DiagnosticLevel.Warn,
                    "RabbitMQ: an outbox stored context has no valid trace context (" + reason + ") " + when
                    + "; the send spans of the scope use the current context",
                    ("reason", reason), ("count", RabbitMQTelemetry.Text(count)));
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }

        /// <summary>Forgets every reason (tests).</summary>
        internal static void ResetForTests()
        {
            lock (Gate)
            {
                States.Clear();
            }

            Clock = TimeProvider.System;
        }

        private sealed class State
        {
            public DateTimeOffset Last;
            public long Pending;
        }
    }
}
