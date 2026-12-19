using RabbitMQ.Client;
using RabbitMQ.Client.Exceptions;

namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>The three AMQP declarations the topology needs (a channel in the apps, a recorder in tests).</summary>
public interface IAmqpDeclarer
{
    /// <summary>Declares a durable exchange of <paramref name="type"/>.</summary>
    Task ExchangeAsync(string name, string type, CancellationToken cancellationToken);

    /// <summary>Declares a durable, non-exclusive queue with <paramref name="arguments"/>.</summary>
    Task QueueAsync(string name, IDictionary<string, object?> arguments, CancellationToken cancellationToken);

    /// <summary>Binds <paramref name="queue"/> to <paramref name="exchange"/> with <paramref name="routingKey"/>.</summary>
    Task BindAsync(string queue, string exchange, string routingKey, CancellationToken cancellationToken);
}

/// <summary>
/// The RabbitMQ topology of this language (messaging design MQ-D25 items 1 and 2, r4.3 MEDIUM-3),
/// declared in full by the api and by the worker, with identical arguments: the direct exchange, the
/// queue with <c>x-dead-letter-exchange</c> = the fanout dead-letter exchange, the binding
/// <c>order</c>, the dead-letter exchange, the dead-letter queue (<c>x-max-length</c> 10) and its
/// binding. A redeclaration with identical arguments is success on the broker.
/// </summary>
public static class RabbitTopology
{
    /// <summary>The arguments of the work queue.</summary>
    public static Dictionary<string, object?> QueueArguments() => new(StringComparer.Ordinal)
    {
        ["x-dead-letter-exchange"] = MessagingNames.DeadLetter,
    };

    /// <summary>The arguments of the dead-letter queue.</summary>
    public static Dictionary<string, object?> DeadLetterArguments() => new(StringComparer.Ordinal)
    {
        ["x-max-length"] = MessagingNames.DeadLetterMaxLength,
    };

    /// <summary>Declares every object, the dead-letter side first so that no dead-lettered message is lost.</summary>
    public static async Task DeclareAsync(IAmqpDeclarer declarer, CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(declarer);
        await declarer.ExchangeAsync(MessagingNames.DeadLetter, ExchangeType.Fanout, cancellationToken);
        await declarer.QueueAsync(MessagingNames.DeadLetter, DeadLetterArguments(), cancellationToken);
        // Fanout: the binding key is ignored, and so is the dead-letter routing key.
        await declarer.BindAsync(MessagingNames.DeadLetter, MessagingNames.DeadLetter, "", cancellationToken);
        await declarer.ExchangeAsync(MessagingNames.RabbitExchange, ExchangeType.Direct, cancellationToken);
        await declarer.QueueAsync(MessagingNames.RabbitQueue, QueueArguments(), cancellationToken);
        await declarer.BindAsync(MessagingNames.RabbitQueue, MessagingNames.RabbitExchange, MessagingNames.RabbitRoutingKey, cancellationToken);
    }

    /// <summary>
    /// True for a failure after which the topology is declared again: an AMQP 404 (a channel closed
    /// with NOT_FOUND) or a returned mandatory message (no binding or queue for the routing key).
    /// </summary>
    public static bool NeedsRedeclare(Exception exception) => exception switch
    {
        OperationInterruptedException { ShutdownReason.ReplyCode: 404 } => true,
        PublishReturnException => true,
        PublishException { IsReturn: true } => true,
        _ => false,
    };
}

/// <summary>The declarations on a channel (needs a broker: exercised by the cluster run).</summary>
[System.Diagnostics.CodeAnalysis.ExcludeFromCodeCoverage(Justification = "Needs RabbitMQ: exercised by the cluster run (MX19).")]
public sealed class ChannelDeclarer(IChannel channel) : IAmqpDeclarer
{
    /// <inheritdoc />
    public Task ExchangeAsync(string name, string type, CancellationToken cancellationToken) =>
        channel.ExchangeDeclareAsync(name, type, durable: true, autoDelete: false, cancellationToken: cancellationToken);

    /// <inheritdoc />
    public Task QueueAsync(string name, IDictionary<string, object?> arguments, CancellationToken cancellationToken) =>
        channel.QueueDeclareAsync(name, durable: true, exclusive: false, autoDelete: false, arguments: arguments,
            cancellationToken: cancellationToken);

    /// <inheritdoc />
    public Task BindAsync(string queue, string exchange, string routingKey, CancellationToken cancellationToken) =>
        channel.QueueBindAsync(queue, exchange, routingKey, cancellationToken: cancellationToken);
}
