namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>
/// The broker objects of this language (messaging design MQ-D25 item 1): one set per language and
/// system, so every span name, metric label and count belongs to one hop.
/// </summary>
public static class MessagingNames
{
    /// <summary>The Kafka topic (1 partition, replication 1).</summary>
    public const string KafkaTopic = "demo." + DemoSettings.Lang + ".orders.kafka";

    /// <summary>The worker's Kafka consumer group.</summary>
    public const string KafkaGroup = "demo-workers-" + DemoSettings.Lang;

    /// <summary>The RabbitMQ direct exchange, and the queue bound to it.</summary>
    public const string RabbitExchange = "demo." + DemoSettings.Lang + ".orders.rabbitmq";

    /// <summary>The queue the worker consumes (same name as the exchange).</summary>
    public const string RabbitQueue = RabbitExchange;

    /// <summary>The routing key of the binding and of every publish.</summary>
    public const string RabbitRoutingKey = "order";

    /// <summary>The dead-letter exchange (fanout) and the dead-letter queue bound to it.</summary>
    public const string DeadLetter = RabbitExchange + ".dlq";

    /// <summary>The cap of the dead-letter queue (<c>x-max-length</c>); it has no consumer.</summary>
    public const int DeadLetterMaxLength = 10;

    /// <summary>The Kafka <c>client.id</c> and the RabbitMQ connection name of <paramref name="role"/> (<c>api</c> or <c>worker</c>).</summary>
    public static string ClientId(string role) => $"demo-{DemoSettings.Lang}-{role}";
}
