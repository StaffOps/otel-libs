using System.Diagnostics;
using RabbitMQ.Client;
using RabbitMQ.Client.Events;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// Options of <c>AddOtelHelperRabbitMQ</c>. They are process-wide: the extension methods of this package are
    /// static, so the last call's options apply (specs/messaging-instrumentation design MQ-D3).
    /// </summary>
    public sealed class RabbitMQOptions
    {
        /// <summary>
        /// The default of <see cref="RabbitMQProcessOptions.LinkOnly"/> (default <c>false</c>, design MQ-D8): when
        /// <c>true</c> a process span is a child of the span current at the call (a root without one) and only
        /// links to the message's creation context.
        /// </summary>
        public bool LinkOnly { get; set; }
    }

    /// <summary>Per-call options of a process span (<c>ProcessAsync</c> and <see cref="OtelHelperAsyncConsumer"/>).</summary>
    public sealed class RabbitMQProcessOptions
    {
        /// <summary>
        /// The queue the delivery came from (<see cref="OtelHelperAsyncConsumer"/> sets it). A delivery carries no
        /// queue in AMQP 0-9-1; without one the queue part is left out of the span name, the destination and the
        /// template (MQ5).
        /// </summary>
        public string? Queue { get; set; }

        /// <summary>Link-only for this call (MQ7); null takes <see cref="RabbitMQOptions.LinkOnly"/>.</summary>
        public bool? LinkOnly { get; set; }

        /// <summary>Extra links, added when the span starts (MQ9); invalid span contexts are dropped.</summary>
        public IEnumerable<ActivityLink>? Links { get; set; }

        /// <summary>
        /// The application's destination template (MQ3): it replaces the queue in the span name and on the metrics.
        /// Null = the queue; an empty or blank value is an <see cref="ArgumentException"/> at the call.
        /// </summary>
        public string? Template { get; set; }

        /// <summary>The queue is server-named (also detected from an <c>amq.gen-</c> name): <c>messaging.destination.anonymous</c>.</summary>
        public bool Anonymous { get; set; }

        /// <summary>The queue is exclusive or auto-delete: <c>messaging.destination.temporary</c>, and the queue part is left out.</summary>
        public bool Temporary { get; set; }

        internal RabbitMQProcessOptions WithQueue(string queue) => new()
        {
            Queue = queue,
            LinkOnly = LinkOnly,
            Links = Links,
            Template = Template,
            Anonymous = Anonymous,
            Temporary = Temporary,
        };
    }

    /// <summary>
    /// One delivery handed to a process span: what the span reads of a <c>basic.deliver</c> or a <c>basic.get</c>
    /// result (the queue is not part of it, see <see cref="RabbitMQProcessOptions.Queue"/>).
    /// </summary>
    public readonly struct RabbitMQDelivery
    {
        private readonly string? _exchange;
        private readonly string? _routingKey;

        /// <summary>A delivery from its parts.</summary>
        /// <param name="deliveryTag">The channel's delivery tag.</param>
        /// <param name="exchange">The exchange the message was published to (empty for the default exchange).</param>
        /// <param name="routingKey">The routing key it was published with.</param>
        /// <param name="properties">Its properties (headers, message and correlation ids); null = none.</param>
        public RabbitMQDelivery(ulong deliveryTag, string exchange, string routingKey, IReadOnlyBasicProperties? properties)
        {
            DeliveryTag = deliveryTag;
            _exchange = exchange;
            _routingKey = routingKey;
            Properties = properties;
        }

        /// <summary>The channel's delivery tag.</summary>
        public ulong DeliveryTag { get; }

        /// <summary>The exchange (empty for the default exchange).</summary>
        public string Exchange => _exchange ?? string.Empty;

        /// <summary>The routing key.</summary>
        public string RoutingKey => _routingKey ?? string.Empty;

        /// <summary>The message properties, or null.</summary>
        public IReadOnlyBasicProperties? Properties { get; }

        /// <summary>The delivery of a <c>BasicGetAsync</c> result.</summary>
        /// <exception cref="ArgumentNullException"><paramref name="result"/> is null.</exception>
        public static RabbitMQDelivery FromGet(BasicGetResult result)
        {
            ArgumentNullException.ThrowIfNull(result);
            return new RabbitMQDelivery(result.DeliveryTag, result.Exchange, result.RoutingKey, result.BasicProperties);
        }

        /// <summary>The delivery of a consumer's <c>basic.deliver</c> event.</summary>
        /// <exception cref="ArgumentNullException"><paramref name="delivery"/> is null.</exception>
        public static RabbitMQDelivery FromDeliver(BasicDeliverEventArgs delivery)
        {
            ArgumentNullException.ThrowIfNull(delivery);
            return new RabbitMQDelivery(delivery.DeliveryTag, delivery.Exchange, delivery.RoutingKey, delivery.BasicProperties);
        }
    }
}
