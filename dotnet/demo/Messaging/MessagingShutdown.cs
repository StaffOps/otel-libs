namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>
/// The per-call timeouts of the messaging shutdown (messaging design MQ-D25 item 5, r4.3 MEDIUM-5):
/// each flush or close has its own, and together they stay within <see cref="Budget"/> in each app.
/// An overrun abandons that call and the shutdown goes on (a redelivery is allowed).
/// </summary>
public static class MessagingShutdown
{
    /// <summary>The flush plus close budget of one app.</summary>
    public static readonly TimeSpan Budget = TimeSpan.FromSeconds(1.5);

    /// <summary>Api: the Kafka producer's flush step.</summary>
    public static readonly TimeSpan ApiKafkaFlush = TimeSpan.FromMilliseconds(500);

    /// <summary>Api: the timeout passed to the producer's <c>Flush</c>, inside its step.</summary>
    public static readonly TimeSpan ApiKafkaFlushCall = TimeSpan.FromMilliseconds(400);

    /// <summary>Api: the Kafka producer's and admin client's disposal.</summary>
    public static readonly TimeSpan ApiKafkaClose = TimeSpan.FromMilliseconds(250);

    /// <summary>Api: the publish channel's close.</summary>
    public static readonly TimeSpan ApiRabbitChannelClose = TimeSpan.FromMilliseconds(250);

    /// <summary>Api: the RabbitMQ connection's close.</summary>
    public static readonly TimeSpan ApiRabbitConnectionClose = TimeSpan.FromMilliseconds(500);

    /// <summary>
    /// Worker: the longest wait of one Kafka <c>Consume</c> call. The consumer sees the stop only between
    /// calls, so its stop can wait this long before the steps below start (not a flush or close).
    /// </summary>
    public static readonly TimeSpan WorkerKafkaPoll = TimeSpan.FromMilliseconds(500);

    /// <summary>
    /// Worker: the timeout of the idle consumer's high-watermark query (one partition), on the consume
    /// thread, so a stop can also wait this long before the steps below start (not a flush or close).
    /// </summary>
    public static readonly TimeSpan WorkerKafkaStallCheck = TimeSpan.FromSeconds(1);

    /// <summary>Worker: the Kafka consumer's last commit.</summary>
    public static readonly TimeSpan WorkerKafkaCommit = TimeSpan.FromMilliseconds(200);

    /// <summary>Worker: the Kafka consumer's close (leaves the group).</summary>
    public static readonly TimeSpan WorkerKafkaClose = TimeSpan.FromMilliseconds(400);

    /// <summary>Worker: the Kafka admin client's disposal.</summary>
    public static readonly TimeSpan WorkerKafkaAdminClose = TimeSpan.FromMilliseconds(100);

    /// <summary>Worker: the RabbitMQ consumer's cancel (the message in progress finishes first).</summary>
    public static readonly TimeSpan WorkerRabbitCancel = TimeSpan.FromMilliseconds(200);

    /// <summary>Worker: the consumer channel's close.</summary>
    public static readonly TimeSpan WorkerRabbitChannelClose = TimeSpan.FromMilliseconds(200);

    /// <summary>Worker: the RabbitMQ connection's close.</summary>
    public static readonly TimeSpan WorkerRabbitConnectionClose = TimeSpan.FromMilliseconds(400);

    /// <summary>The api's steps together (each step as used by the api's stop).</summary>
    public static TimeSpan Api => ApiKafkaFlush + ApiKafkaClose + ApiRabbitChannelClose + ApiRabbitConnectionClose;

    /// <summary>The worker's consumers' whole stop: the last poll or watermark query, then the steps (concurrent with the drive grace).</summary>
    public static TimeSpan WorkerStop => WorkerKafkaPoll + WorkerKafkaStallCheck + Worker;

    /// <summary>The worker's steps together (each step as used by the worker's two consumers).</summary>
    public static TimeSpan Worker => WorkerKafkaCommit + WorkerKafkaClose + WorkerKafkaAdminClose + WorkerRabbitCancel + WorkerRabbitChannelClose + WorkerRabbitConnectionClose;
}
