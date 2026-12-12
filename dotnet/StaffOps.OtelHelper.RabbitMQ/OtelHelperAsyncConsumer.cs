using RabbitMQ.Client;
using RabbitMQ.Client.Events;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// A consumer decorator (design MQ-D2): each <c>basic.deliver</c> runs the inner consumer's
    /// <c>HandleBasicDeliverAsync</c> inside the process span of <c>ProcessAsync</c>, for the queue given here (a
    /// delivery carries no queue). Pass it to <c>BasicConsumeAsync</c> in place of the inner consumer. The other
    /// callbacks go to the inner consumer unchanged; a handler exception is recorded and rethrown to
    /// RabbitMQ.Client, which reports it through <c>CallbackExceptionAsync</c>. The caller's token is the one
    /// RabbitMQ.Client passes to the callback: a handler cancelled by it is not a failure.
    /// </summary>
    public sealed class OtelHelperAsyncConsumer : IAsyncBasicConsumer
    {
        private readonly IAsyncBasicConsumer _inner;
        private readonly RabbitMQProcessOptions _options;

        /// <summary>A decorator of <paramref name="inner"/> for the deliveries of <paramref name="queue"/>.</summary>
        /// <param name="inner">The application's consumer; its <c>Channel</c> is the channel of the deliveries.</param>
        /// <param name="queue">The queue consumed (empty when unknown); an <c>amq.gen-</c> name is anonymous.</param>
        /// <param name="options">Per-consumer process options; <see cref="RabbitMQProcessOptions.Queue"/> is replaced by <paramref name="queue"/>.</param>
        /// <exception cref="ArgumentNullException"><paramref name="inner"/> or <paramref name="queue"/> is null.</exception>
        /// <exception cref="ArgumentException">The options' template is empty or blank.</exception>
        public OtelHelperAsyncConsumer(IAsyncBasicConsumer inner, string queue, RabbitMQProcessOptions? options = null)
        {
            ArgumentNullException.ThrowIfNull(inner);
            ArgumentNullException.ThrowIfNull(queue);
            if (options?.Template is { } template && string.IsNullOrWhiteSpace(template))
            {
                throw new ArgumentException("RabbitMQProcessOptions.Template must be null or a non-blank string", nameof(options));
            }

            _inner = inner;
            _options = (options ?? new RabbitMQProcessOptions()).WithQueue(queue);
        }

        /// <summary>The decorated consumer.</summary>
        public IAsyncBasicConsumer Inner => _inner;

        /// <summary>The inner consumer's channel.</summary>
        public IChannel? Channel => _inner.Channel;

        /// <summary>Forwards to the inner consumer.</summary>
        public Task HandleBasicCancelAsync(string consumerTag, CancellationToken cancellationToken = default)
            => _inner.HandleBasicCancelAsync(consumerTag, cancellationToken);

        /// <summary>Forwards to the inner consumer.</summary>
        public Task HandleBasicCancelOkAsync(string consumerTag, CancellationToken cancellationToken = default)
            => _inner.HandleBasicCancelOkAsync(consumerTag, cancellationToken);

        /// <summary>Forwards to the inner consumer.</summary>
        public Task HandleBasicConsumeOkAsync(string consumerTag, CancellationToken cancellationToken = default)
            => _inner.HandleBasicConsumeOkAsync(consumerTag, cancellationToken);

        /// <summary>Runs the inner consumer's delivery callback inside the process span.</summary>
        public Task HandleBasicDeliverAsync(string consumerTag, ulong deliveryTag, bool redelivered, string exchange, string routingKey,
            IReadOnlyBasicProperties properties, ReadOnlyMemory<byte> body, CancellationToken cancellationToken = default)
            => ProcessOperation.RunAsync(_inner.Channel, new RabbitMQDelivery(deliveryTag, exchange, routingKey, properties),
                token => _inner.HandleBasicDeliverAsync(consumerTag, deliveryTag, redelivered, exchange, routingKey, properties, body, token),
                _options, cancellationToken);

        /// <summary>Forwards to the inner consumer.</summary>
        public Task HandleChannelShutdownAsync(object channel, ShutdownEventArgs reason)
            => _inner.HandleChannelShutdownAsync(channel, reason);
    }
}
