using System.Diagnostics;
using System.Reflection;
using Microsoft.Extensions.DependencyInjection;
using OpenTelemetry.Trace;
using RabbitMQ.Client;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// RabbitMQ instrumentation as an opt-in subpackage (specs/messaging-instrumentation, task MX12): the helper
    /// owns the publish and process spans (design MQ-D2), with the scope <c>StaffOps.OtelHelper.RabbitMQ</c> and
    /// semantic conventions 1.45, the four messaging metrics, header propagation with the global propagator,
    /// settlement attributes and a queue-depth gauge. RabbitMQ.Client's own <c>ActivitySource</c>s are not
    /// subscribed, and on a factory configured with <see cref="UseOtelHelper"/> they cannot write message headers
    /// (design MQ-D20).
    /// </summary>
    /// <remarks>
    /// Only calls made through this package are traced: a raw <c>BasicPublishAsync</c> gives no span and no
    /// propagation, a raw <c>BasicNackAsync</c> sets no settlement attribute, and a consumer that is not wrapped in
    /// <see cref="OtelHelperAsyncConsumer"/> (or a delivery not handed to <c>ProcessAsync</c>) gives no process
    /// span.
    /// <para>
    /// <b>Message and correlation ids are exported.</b> The publish and process spans carry the message's
    /// <c>MessageId</c> as <c>messaging.message.id</c> and its <c>CorrelationId</c> as
    /// <c>messaging.message.conversation_id</c> (MQ5, owner ruling Q10), never on metrics. Do not put business
    /// identifiers (customer, order or document numbers, e-mail addresses) in these properties: they would leave the
    /// process with the traces.
    /// </para>
    /// </remarks>
    public static class OtelRabbitMQExtensions
    {
        /// <summary>The scope of every span, metric and record of this package (MQ16).</summary>
        public const string ScopeName = RabbitMQTelemetry.ScopeName;

        private static readonly DistributedContextPropagator NoOutput = DistributedContextPropagator.CreateNoOutputPropagator();

        /// <summary>
        /// Adds the package's <c>ActivitySource</c> and <c>Meter</c> (<c>StaffOps.OtelHelper.RabbitMQ</c>) to
        /// <c>AddOtelHelper</c>'s additional sources and meters, so they follow its signal switches, stores the
        /// options (process-wide: the last call wins) and, when the tracer provider is built, starts the guard
        /// that warns once when another component makes RabbitMQ.Client's native spans emit (design MQ-D17). It
        /// configures no <c>ConnectionFactory</c>, connection or channel, registered or not: call
        /// <see cref="UseOtelHelper"/> on each factory.
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="services"/> is null.</exception>
        public static IServiceCollection AddOtelHelperRabbitMQ(this IServiceCollection services, Action<RabbitMQOptions>? configure = null)
        {
            ArgumentNullException.ThrowIfNull(services);
            var options = new RabbitMQOptions();
            configure?.Invoke(options);
            RabbitMQTelemetry.LinkOnly = options.LinkOnly;

            // PostConfigure: after every Configure, so an application that replaces the lists in a later
            // Configure<TelemetryOptions> does not drop the package.
            services.PostConfigure<TelemetryOptions>(telemetry =>
            {
                telemetry.AdditionalActivitySources ??= new();
                telemetry.AdditionalMeters ??= new();
                if (!telemetry.AdditionalActivitySources.Contains(ScopeName))
                {
                    telemetry.AdditionalActivitySources.Add(ScopeName);
                }

                if (!telemetry.AdditionalMeters.Contains(ScopeName))
                {
                    telemetry.AdditionalMeters.Add(ScopeName);
                }
            });
            services.ConfigureOpenTelemetryTracerProvider((_, _) => NativeSourceGuard.Start());
            return services;
        }

        /// <summary>
        /// Makes <paramref name="factory"/> helper-configured (design MQ-D20) and returns it: its
        /// <c>TracingOptions</c> become a new <c>ConnectionTracingOptions</c> that keeps the application's other
        /// members and whose <c>Propagator</c> is a no-output propagator, so RabbitMQ.Client's native spans, if
        /// another component enables them, never write message headers over the helper's. Call it before the
        /// factory's first connection: each connection copies the options when it is created, so connections made
        /// earlier keep their own; an application that assigns <c>TracingOptions</c> afterwards undoes it.
        /// Replacing a propagator the application had set writes one diagnostics line.
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="factory"/> is null.</exception>
        public static ConnectionFactory UseOtelHelper(this ConnectionFactory factory)
        {
            ArgumentNullException.ThrowIfNull(factory);
            var existing = factory.TracingOptions;
            var replacement = new ConnectionTracingOptions();
            if (existing is not null)
            {
                foreach (var property in typeof(ConnectionTracingOptions).GetProperties(BindingFlags.Public | BindingFlags.Instance))
                {
                    if (property.CanRead && property.CanWrite && property.GetIndexParameters().Length == 0
                        && property.Name != nameof(ConnectionTracingOptions.Propagator))
                    {
                        property.SetValue(replacement, property.GetValue(existing));
                    }
                }

                if (existing.Propagator is { } previous && !ReferenceEquals(previous, NoOutput))
                {
                    RabbitMQTelemetry.Sink.Report(DiagnosticLevel.Warn,
                        "RabbitMQ: UseOtelHelper() replaced the factory's ConnectionTracingOptions.Propagator with a no-output propagator: RabbitMQ.Client's native spans never write message headers, the helper's publish spans propagate the context",
                        ("propagator", previous.GetType().Name));
                }
            }

            replacement.Propagator = NoOutput;
            factory.TracingOptions = replacement;
            return factory;
        }

        /// <summary>Whether <paramref name="propagator"/> is the helper's no-output propagator (tests).</summary>
        internal static bool IsHelperPropagator(DistributedContextPropagator? propagator) => ReferenceEquals(propagator, NoOutput);

        /// <summary>
        /// Creates a channel with <c>CreateChannelAsync</c> and records its configured broker address: the
        /// <c>IConnection.Endpoint</c> the connection is using when the channel is created (the host name and port
        /// given to the factory, not the resolved IP; with a list of endpoints, the one connected). Its spans then
        /// carry <c>server.address</c> / <c>server.port</c> (design MQ-D6). It is not named <c>CreateChannelAsync</c>:
        /// C# prefers the instance method of that name.
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="connection"/> is null.</exception>
        public static async Task<IChannel> CreateOtelHelperChannelAsync(this IConnection connection, CreateChannelOptions? options = null,
            CancellationToken cancellationToken = default)
        {
            ArgumentNullException.ThrowIfNull(connection);
            var channel = await connection.CreateChannelAsync(options, cancellationToken).ConfigureAwait(false);
            try
            {
                ChannelRegistry.For(channel).Address = ServerAddress.From(connection.Endpoint);
            }
            catch (Exception ex)
            {
                RabbitMQTelemetry.Contained("channel-address", ex);
            }

            return channel;
        }

        /// <summary>
        /// Records <paramref name="host"/> and <paramref name="port"/> as the configured broker address of
        /// <paramref name="channel"/> (a channel not made by <c>CreateOtelHelperChannelAsync</c>) and returns it.
        /// A channel with no recorded address has no <c>server.*</c> attributes (design MQ-D6).
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="channel"/> is null.</exception>
        /// <exception cref="ArgumentException"><paramref name="host"/> is blank, or <paramref name="port"/> is outside 1–65535.</exception>
        public static IChannel WithServerAddress(this IChannel channel, string host, int port)
        {
            ArgumentNullException.ThrowIfNull(channel);
            if (string.IsNullOrWhiteSpace(host))
            {
                throw new ArgumentException("WithServerAddress(): the host must be a non-blank string", nameof(host));
            }

            if (port is < 1 or > 65535)
            {
                throw new ArgumentException("WithServerAddress(): the port must be in 1-65535", nameof(port));
            }

            ChannelRegistry.For(channel).Address = new ServerAddress(host, port);
            return channel;
        }

        /// <summary>
        /// Publishes <paramref name="body"/> with empty properties and <c>mandatory = false</c> inside a send span;
        /// see the overload with properties.
        /// </summary>
        public static ValueTask PublishAsync(this IChannel channel, string exchange, string routingKey, ReadOnlyMemory<byte> body,
            CancellationToken cancellationToken = default)
            => PublishAsync(channel, exchange, routingKey, false, null, body, cancellationToken);

        /// <summary>
        /// Publishes with <c>BasicPublishAsync</c> inside a PRODUCER span <c>publish {exchange}</c> (for the default
        /// exchange <c>publish {routing key}</c>, the target queue, or <c>amq.default</c> for an empty key, an
        /// <c>amq.gen-</c> queue or <c>amq.rabbitmq.reply-to</c>; or the template of a
        /// <c>RabbitMQMessaging.BeginSendTemplate</c> scope), injecting the span's context and <c>Baggage.Current</c> with the global propagator into a copy of
        /// the properties and of their headers (MQ2, MQ5, MQ6): the caller's objects are not changed. The span and
        /// <c>messaging.client.operation.duration</c> end when <c>BasicPublishAsync</c> completes, which, on a channel
        /// with publisher confirmation tracking, includes the broker's confirm (design MQ-D24). A failure ends the span
        /// ERROR with <c>error.type</c> (design MQ-D11): <c>broker-nack</c> for a confirm nack, <c>no-route</c> for a
        /// returned mandatory message, the AMQP name of a channel or connection close; the exception reaches the
        /// caller and no record is written. A cancellation by <paramref name="cancellationToken"/> leaves the span
        /// Unset; RabbitMQ.Client's continuation timeout is a failure. The span exports the properties'
        /// <c>MessageId</c> and <c>CorrelationId</c> (<c>messaging.message.id</c>,
        /// <c>messaging.message.conversation_id</c>): they must not hold business identifiers (MQ5, Q10).
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="channel"/>, <paramref name="exchange"/> or <paramref name="routingKey"/> is null.</exception>
        public static async ValueTask PublishAsync(this IChannel channel, string exchange, string routingKey, bool mandatory,
            IReadOnlyBasicProperties? basicProperties, ReadOnlyMemory<byte> body, CancellationToken cancellationToken = default)
        {
            ArgumentNullException.ThrowIfNull(channel);
            ArgumentNullException.ThrowIfNull(exchange);
            ArgumentNullException.ThrowIfNull(routingKey);
            var send = SendOperation.Start(channel, exchange, routingKey, basicProperties);
            try
            {
                await channel.BasicPublishAsync(exchange, routingKey, mandatory, send.Properties, body, cancellationToken).ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                send.Finish(ex, cancellationToken);
                throw;
            }

            send.Finish(null, cancellationToken);
        }

        /// <summary>
        /// Runs <paramref name="handler"/> for <paramref name="delivery"/> inside a CONSUMER span
        /// <c>process {queue}</c> (plain <c>process</c> without a queue, or with an anonymous or temporary one;
        /// MQ2, MQ5). By default the span is a child of the creation context extracted from the message headers
        /// with the global propagator and links to it, and to the span current here when that one is valid and
        /// different; with link-only its parent is the current span (a root without one) and it links to the
        /// creation context (MQ7, design MQ-D8). The handler runs with the span current and the extracted baggage
        /// in <c>Baggage.Current</c>. A handler exception ends the span ERROR without description, with
        /// <c>error.type</c> = the D15 type (the <c>Failures.ErrorTypeKey</c> override, else the full type name),
        /// writes one ERROR record (category <c>StaffOps.OtelHelper.Failure</c>) in the span's context, sampled or
        /// not, and is rethrown; an <c>OperationCanceledException</c> while <paramref name="cancellationToken"/> is
        /// cancelled leaves it Unset. A <c>NackAsync</c> / <c>RejectAsync</c> of this delivery inside the handler
        /// sets <c>otelhelper.messaging.settlement</c> / <c>otelhelper.messaging.requeue</c> and does not change the
        /// status (MQ13). The helper never settles the delivery. Inside a process span of the same delivery the
        /// handler runs in that span. The span exports the message's <c>MessageId</c> and <c>CorrelationId</c>
        /// (<c>messaging.message.id</c>, <c>messaging.message.conversation_id</c>): they must not hold business
        /// identifiers (MQ5, Q10).
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="channel"/> or <paramref name="handler"/> is null.</exception>
        /// <exception cref="ArgumentException"><see cref="RabbitMQProcessOptions.Template"/> is empty or blank.</exception>
        public static Task ProcessAsync(this IChannel channel, RabbitMQDelivery delivery, Func<CancellationToken, Task> handler,
            RabbitMQProcessOptions? options = null, CancellationToken cancellationToken = default)
        {
            ArgumentNullException.ThrowIfNull(channel);
            return ProcessOperation.RunAsync(channel, delivery, handler, options, cancellationToken);
        }

        /// <summary>
        /// Nacks with <c>BasicNackAsync</c>, after setting the settlement attributes (<c>nack</c>, the requeue flag)
        /// on the active process span of the delivery on this channel, or with <paramref name="multiple"/> on every
        /// active one whose tag is at most <paramref name="deliveryTag"/> (tag 0: every one) (MQ13, design MQ-D12).
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="channel"/> is null.</exception>
        public static ValueTask NackAsync(this IChannel channel, ulong deliveryTag, bool multiple, bool requeue,
            CancellationToken cancellationToken = default)
        {
            ArgumentNullException.ThrowIfNull(channel);
            Mark(channel, deliveryTag, multiple, RabbitMQTelemetry.Nack, requeue);
            return channel.BasicNackAsync(deliveryTag, multiple, requeue, cancellationToken);
        }

        /// <summary>
        /// Rejects with <c>BasicRejectAsync</c>, after setting the settlement attributes (<c>reject</c>, the requeue
        /// flag) on the active process span of the delivery on this channel (MQ13, design MQ-D12).
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="channel"/> is null.</exception>
        public static ValueTask RejectAsync(this IChannel channel, ulong deliveryTag, bool requeue,
            CancellationToken cancellationToken = default)
        {
            ArgumentNullException.ThrowIfNull(channel);
            Mark(channel, deliveryTag, false, RabbitMQTelemetry.Reject, requeue);
            return channel.BasicRejectAsync(deliveryTag, requeue, cancellationToken);
        }

        /// <summary>
        /// Marks the active spans of <paramref name="channel"/>; also the current flow's span when it was started
        /// without a channel (a consumer whose <c>Channel</c> is null). Before the client call, as Go's wrapped
        /// <c>Acknowledger</c> (<c>go/ext/otelrabbitmq/consume.go</c>), Python and Node.js do.
        /// </summary>
        private static void Mark(IChannel channel, ulong deliveryTag, bool multiple, string settlement, bool requeue)
        {
            ChannelRegistry.Find(channel)?.Mark(deliveryTag, multiple, settlement, requeue);
            if (ProcessState.Current is { Channel: null } current
                && (current.Tag == deliveryTag || (multiple && (deliveryTag == 0 || current.Tag <= deliveryTag))))
            {
                current.Settle(settlement, requeue);
            }
        }
    }
}
