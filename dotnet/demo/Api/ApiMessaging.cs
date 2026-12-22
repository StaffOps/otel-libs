using Confluent.Kafka;
using StaffOps.OtelHelper.Kafka;
using StaffOps.OtelLibs.Demo.Messaging;

namespace StaffOps.OtelLibs.Demo.Api;

/// <summary>The api's messaging host and its sender (one instance per process).</summary>
/// <param name="Host">The hosted service: loops, readiness, stop steps.</param>
/// <param name="Orders">The sends of an accepted order.</param>
public sealed record ApiMessagingClients(ApiMessaging Host, OrderMessaging Orders);

/// <summary>One flush or close of the shutdown order, with its own timeout.</summary>
/// <param name="Name">The step's name in the WARN record of an overrun.</param>
/// <param name="Run">The call.</param>
/// <param name="Timeout">Its timeout.</param>
public sealed record ShutdownStep(string Name, Func<Task> Run, TimeSpan Timeout);

/// <summary>
/// The api's brokers (messaging design MQ-D25 items 2 and 5): the two declaration loops start with the
/// host, before the server listens; <see cref="Ready"/> (latched) gates <c>GET /health</c>. At stop,
/// after the server stopped, the loops end and the steps run in order (flush the producer, close the
/// clients, the RabbitMQ channel before its connection), each within its own timeout.
/// </summary>
public sealed class ApiMessaging(TopologyKeeper kafka, TopologyKeeper rabbit, IReadOnlyList<ShutdownStep> stopSteps, ILogger<ApiMessaging> logger)
    : IHostedService
{
    private readonly CancellationTokenSource _stopping = new();
    private Task _loops = Task.CompletedTask;

    /// <summary>The Kafka declaration loop.</summary>
    public TopologyKeeper Kafka => kafka;

    /// <summary>The RabbitMQ declaration loop.</summary>
    public TopologyKeeper Rabbit => rabbit;

    /// <summary>True once both topologies were declared (latched): the api may serve orders.</summary>
    public bool Ready => kafka.Declared && rabbit.Declared;

    /// <inheritdoc />
    public Task StartAsync(CancellationToken cancellationToken)
    {
        // No ambient span: the loops run on their own.
        _loops = Task.WhenAll(
            Task.Run(() => kafka.RunAsync(_stopping.Token), CancellationToken.None),
            Task.Run(() => rabbit.RunAsync(_stopping.Token), CancellationToken.None));
        return Task.CompletedTask;
    }

    /// <inheritdoc />
    public async Task StopAsync(CancellationToken cancellationToken)
    {
        await _stopping.CancelAsync();
        foreach (var step in stopSteps)
        {
            await ShutdownSteps.RunAsync(step.Name, step.Run, step.Timeout, logger);
        }

        // A declaration still waiting on a broker is not awaited: the steps above closed its clients.
        _ = _loops.ContinueWith(static t => _ = t.Exception, CancellationToken.None,
            TaskContinuationOptions.OnlyOnFaulted | TaskContinuationOptions.ExecuteSynchronously, TaskScheduler.Default);
    }

    /// <summary>
    /// Builds the api's clients from the environment: the helper producer (<c>client.id</c>
    /// <c>demo-dotnet-api</c>, <c>Acks.All</c>), the admin client that creates the topic, the RabbitMQ
    /// link, the two loops, the senders of <see cref="OrderMessaging"/> and the stop steps. The
    /// RabbitMQ password file is read here, once.
    /// </summary>
    [System.Diagnostics.CodeAnalysis.ExcludeFromCodeCoverage(Justification = "Builds broker clients: exercised by the cluster run (MX19).")]
    public static ApiMessagingClients Create(MessagingSettings settings, ILoggerFactory loggers)
    {
        ArgumentNullException.ThrowIfNull(settings);
        ArgumentNullException.ThrowIfNull(loggers);
        var admin = new AdminClientBuilder(settings.KafkaAdmin("api")).Build();
        var producer = new OtelHelperProducerBuilder<Null, string>(settings.KafkaProducer("api")).Build();
        var link = new RabbitLink(settings.RabbitFactory("api", MessagingSettings.RabbitPassword()));
        var keeperLogger = loggers.CreateLogger<TopologyKeeper>();
        var kafkaKeeper = new TopologyKeeper("kafka", ct => KafkaTopology.DeclareAsync(admin, ct), keeperLogger);
        var rabbitKeeper = new TopologyKeeper("rabbitmq", link.DeclareAsync, keeperLogger);
        link.Reconnected += rabbitKeeper.RequestRedeclare;

        var steps = new ShutdownStep[]
        {
            new("kafka producer flush", () => Task.Run(() => producer.Flush(MessagingShutdown.ApiKafkaFlushCall)), MessagingShutdown.ApiKafkaFlush),
            new("kafka clients close", () => Task.Run(() =>
            {
                producer.Dispose();
                admin.Dispose();
            }), MessagingShutdown.ApiKafkaClose),
            new("rabbitmq channel close", link.ClosePublishChannelAsync, MessagingShutdown.ApiRabbitChannelClose),
            new("rabbitmq connection close", link.CloseConnectionAsync, MessagingShutdown.ApiRabbitConnectionClose),
        };
        var host = new ApiMessaging(kafkaKeeper, rabbitKeeper, steps, loggers.CreateLogger<ApiMessaging>());
        var orders = new OrderMessaging(new KafkaOrderSender(producer, kafkaKeeper.RequestRedeclare),
            new RabbitOrderPublisher(link.PublishChannelAsync, rabbitKeeper.RequestRedeclare), loggers.CreateLogger<OrderMessaging>());
        return new ApiMessagingClients(host, orders);
    }
}
