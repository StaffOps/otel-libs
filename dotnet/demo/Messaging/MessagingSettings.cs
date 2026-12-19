using RabbitMQ.Client;
using StaffOps.OtelHelper.RabbitMQ;
using Acks = Confluent.Kafka.Acks;
using AutoOffsetReset = Confluent.Kafka.AutoOffsetReset;
using ProducerConfig = Confluent.Kafka.ProducerConfig;
using ConsumerConfig = Confluent.Kafka.ConsumerConfig;
using AdminClientConfig = Confluent.Kafka.AdminClientConfig;

namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>
/// The broker settings of the api and the worker (messaging design MQ-D25; names of the demo
/// manifests): <c>DEMO_KAFKA_BOOTSTRAP</c> (demo-kafka:9092), <c>DEMO_RABBITMQ_HOST</c>
/// (demo-rabbitmq), <c>DEMO_RABBITMQ_PORT_AMQP</c> (5672), <c>DEMO_RABBITMQ_USER</c> (demo) and
/// <c>DEMO_RABBITMQ_PASSWORD_FILE</c> (required, read when the factory is built, never logged). The
/// Kubernetes service-link variables (<c>DEMO_KAFKA_PORT</c>, <c>DEMO_RABBITMQ_PORT</c>) are never read.
/// </summary>
/// <param name="KafkaBootstrap">The Kafka bootstrap servers.</param>
/// <param name="RabbitHost">The RabbitMQ host.</param>
/// <param name="RabbitPort">The RabbitMQ AMQP port.</param>
/// <param name="RabbitUser">The RabbitMQ user.</param>
public sealed record MessagingSettings(string KafkaBootstrap, string RabbitHost, int RabbitPort, string RabbitUser)
{
    /// <summary>How long a produced Kafka message may wait for its acknowledgement before it fails.</summary>
    public static readonly TimeSpan KafkaMessageTimeout = TimeSpan.FromSeconds(10);

    /// <summary>The request timeout of the topic creation.</summary>
    public static readonly TimeSpan KafkaAdminTimeout = TimeSpan.FromSeconds(5);

    /// <summary>The RabbitMQ connection timeout and the interval between automatic recovery attempts.</summary>
    public static readonly TimeSpan RabbitConnectTimeout = TimeSpan.FromSeconds(2);

    /// <summary>The settings of the environment (<paramref name="env"/> in tests).</summary>
    public static MessagingSettings FromEnvironment(Func<string, string?>? env = null) => new(
        DemoSettings.Get("DEMO_KAFKA_BOOTSTRAP", "demo-kafka:9092", env),
        DemoSettings.Get("DEMO_RABBITMQ_HOST", "demo-rabbitmq", env),
        DemoSettings.Port("DEMO_RABBITMQ_PORT_AMQP", 5672, env),
        DemoSettings.Get("DEMO_RABBITMQ_USER", "demo", env));

    /// <summary>The producer of <paramref name="role"/>: every send waits for all in-sync replicas.</summary>
    public ProducerConfig KafkaProducer(string role) => new()
    {
        BootstrapServers = KafkaBootstrap,
        ClientId = MessagingNames.ClientId(role),
        Acks = Acks.All,
        MessageTimeoutMs = (int)KafkaMessageTimeout.TotalMilliseconds,
    };

    /// <summary>The worker's consumer: from the earliest offset, committed by the worker after processing.</summary>
    public ConsumerConfig KafkaConsumer() => new()
    {
        BootstrapServers = KafkaBootstrap,
        ClientId = MessagingNames.ClientId("worker"),
        GroupId = MessagingNames.KafkaGroup,
        AutoOffsetReset = AutoOffsetReset.Earliest,
        EnableAutoCommit = false,
    };

    /// <summary>The admin client that creates the topic.</summary>
    public AdminClientConfig KafkaAdmin(string role) => new()
    {
        BootstrapServers = KafkaBootstrap,
        ClientId = MessagingNames.ClientId(role) + "-admin",
    };

    /// <summary>
    /// The connection factory of <paramref name="role"/>, made helper-configured (<c>UseOtelHelper</c>)
    /// with automatic recovery on. <paramref name="password"/> is the content of the password file.
    /// </summary>
    public ConnectionFactory RabbitFactory(string role, string password) => new ConnectionFactory
    {
        HostName = RabbitHost,
        Port = RabbitPort,
        UserName = RabbitUser,
        Password = password,
        VirtualHost = "/",
        ClientProvidedName = MessagingNames.ClientId(role),
        AutomaticRecoveryEnabled = true,
        TopologyRecoveryEnabled = true,
        NetworkRecoveryInterval = RabbitConnectTimeout,
        RequestedConnectionTimeout = RabbitConnectTimeout,
    }.UseOtelHelper();

    /// <summary>The RabbitMQ password from <c>DEMO_RABBITMQ_PASSWORD_FILE</c>.</summary>
    public static string RabbitPassword(Func<string, string?>? env = null) => DemoSettings.ReadSecretFile("DEMO_RABBITMQ_PASSWORD_FILE", env);
}
