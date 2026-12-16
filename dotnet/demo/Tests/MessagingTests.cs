using Confluent.Kafka.Admin;
using Microsoft.Extensions.Logging;
using RabbitMQ.Client;
using RabbitMQ.Client.Events;
using RabbitMQ.Client.Exceptions;
using StaffOps.OtelLibs.Demo.Messaging;
using Error = Confluent.Kafka.Error;
using ErrorCode = Confluent.Kafka.ErrorCode;
using KafkaException = Confluent.Kafka.KafkaException;
using Acks = Confluent.Kafka.Acks;
using AutoOffsetReset = Confluent.Kafka.AutoOffsetReset;
using IAdminClient = Confluent.Kafka.IAdminClient;

namespace StaffOps.OtelLibs.Demo.Tests;

public class MessagingTests
{
    internal static async Task Eventually(Func<bool> condition, string what)
    {
        for (var i = 0; i < 500 && !condition(); i++)
        {
            await Task.Delay(10);
        }

        Assert.True(condition(), what);
    }

    [Fact]
    public void Names_ArePerLanguageAndSystem()
    {
        Assert.Equal("demo.dotnet.orders.kafka", MessagingNames.KafkaTopic);
        Assert.Equal("demo-workers-dotnet", MessagingNames.KafkaGroup);
        Assert.Equal("demo.dotnet.orders.rabbitmq", MessagingNames.RabbitExchange);
        Assert.Equal(MessagingNames.RabbitExchange, MessagingNames.RabbitQueue);
        Assert.Equal("order", MessagingNames.RabbitRoutingKey);
        Assert.Equal("demo.dotnet.orders.rabbitmq.dlq", MessagingNames.DeadLetter);
        Assert.Equal(10, MessagingNames.DeadLetterMaxLength);
        Assert.Equal(("demo-dotnet-api", "demo-dotnet-worker"), (MessagingNames.ClientId("api"), MessagingNames.ClientId("worker")));
    }

    [Fact]
    public void Settings_DefaultsAndEnvironment()
    {
        var defaults = MessagingSettings.FromEnvironment(_ => null);
        Assert.Equal(new MessagingSettings("demo-kafka:9092", "demo-rabbitmq", 5672, "demo"), defaults);

        var env = new Dictionary<string, string>
        {
            ["DEMO_KAFKA_BOOTSTRAP"] = "k:1",
            ["DEMO_RABBITMQ_HOST"] = "r",
            ["DEMO_RABBITMQ_PORT_AMQP"] = "5673",
            ["DEMO_RABBITMQ_USER"] = "u",
            // Service-link variables are never read.
            ["DEMO_RABBITMQ_PORT"] = "tcp://10.0.0.1:5672",
        };
        Assert.Equal(new MessagingSettings("k:1", "r", 5673, "u"), MessagingSettings.FromEnvironment(env.GetValueOrDefault));
    }

    [Fact]
    public void Settings_KafkaClients()
    {
        var settings = new MessagingSettings("k:9092", "r", 5672, "u");
        var producer = settings.KafkaProducer("api");
        Assert.Equal("k:9092", producer.BootstrapServers);
        Assert.Equal("demo-dotnet-api", producer.ClientId);
        Assert.Equal(Acks.All, producer.Acks);
        Assert.Equal(10000, producer.MessageTimeoutMs);

        var consumer = settings.KafkaConsumer();
        Assert.Equal("demo-dotnet-worker", consumer.ClientId);
        Assert.Equal("demo-workers-dotnet", consumer.GroupId);
        Assert.Equal(AutoOffsetReset.Earliest, consumer.AutoOffsetReset);
        Assert.False(consumer.EnableAutoCommit);

        Assert.Equal("demo-dotnet-worker-admin", settings.KafkaAdmin("worker").ClientId);
    }

    [Fact]
    public void Settings_RabbitFactory()
    {
        var factory = new MessagingSettings("k", "r", 5673, "u").RabbitFactory("worker", "pw");
        Assert.Equal(("r", 5673, "u", "pw", "/", "demo-dotnet-worker"),
            (factory.HostName, factory.Port, factory.UserName, factory.Password, factory.VirtualHost, factory.ClientProvidedName));
        Assert.True(factory.AutomaticRecoveryEnabled);
        Assert.True(factory.TopologyRecoveryEnabled);
    }

    [Fact]
    public void RabbitPassword_ReadsTheFileNamedByTheVariable()
    {
        var path = Path.GetTempFileName();
        try
        {
            File.WriteAllText(path, "secret\n");
            Assert.Equal("secret", MessagingSettings.RabbitPassword(n => n == "DEMO_RABBITMQ_PASSWORD_FILE" ? path : null));
            Assert.Throws<InvalidOperationException>(() => MessagingSettings.RabbitPassword(_ => null));
        }
        finally
        {
            File.Delete(path);
        }
    }

    [Fact]
    public void Payload_RoundTripsTheOrderId()
    {
        var text = OrderPayload.Encode("ok-7", "ok");
        Assert.Equal("{\"order_id\":\"ok-7\",\"scenario\":\"ok\"}", text);
        Assert.Equal("ok-7", OrderPayload.OrderId(text));
        Assert.Equal("ok-7", OrderPayload.OrderId(OrderPayload.EncodeBytes("ok-7", "ok").AsSpan()));
        Assert.Null(OrderPayload.OrderId("not json"));
        Assert.Null(OrderPayload.OrderId("[1]"));
        Assert.Null(OrderPayload.OrderId("{\"order_id\":1}"));
        Assert.Null(OrderPayload.OrderId((string?)null));
    }

    private sealed class RecordingDeclarer : IAmqpDeclarer
    {
        public List<string> Calls { get; } = [];

        public Task ExchangeAsync(string name, string type, CancellationToken cancellationToken)
        {
            Calls.Add($"exchange {name} {type}");
            return Task.CompletedTask;
        }

        public Task QueueAsync(string name, IDictionary<string, object?> arguments, CancellationToken cancellationToken)
        {
            Calls.Add($"queue {name} {string.Join(",", arguments.Select(a => $"{a.Key}={a.Value}"))}");
            return Task.CompletedTask;
        }

        public Task BindAsync(string queue, string exchange, string routingKey, CancellationToken cancellationToken)
        {
            Calls.Add($"bind {queue} {exchange} {routingKey}");
            return Task.CompletedTask;
        }
    }

    [Fact]
    public async Task RabbitTopology_DeclaresEveryObjectWithIdenticalArgumentsEachTime()
    {
        var declarer = new RecordingDeclarer();
        await RabbitTopology.DeclareAsync(declarer, CancellationToken.None);
        string[] expected =
        [
            "exchange demo.dotnet.orders.rabbitmq.dlq fanout",
            "queue demo.dotnet.orders.rabbitmq.dlq x-max-length=10",
            "bind demo.dotnet.orders.rabbitmq.dlq demo.dotnet.orders.rabbitmq.dlq ",
            "exchange demo.dotnet.orders.rabbitmq direct",
            "queue demo.dotnet.orders.rabbitmq x-dead-letter-exchange=demo.dotnet.orders.rabbitmq.dlq",
            "bind demo.dotnet.orders.rabbitmq demo.dotnet.orders.rabbitmq order",
        ];
        Assert.Equal(expected, declarer.Calls);

        // Idempotent: a second declaration (the other app, or after a reconnect) sends the same.
        await RabbitTopology.DeclareAsync(declarer, CancellationToken.None);
        Assert.Equal(expected.Concat(expected), declarer.Calls);
    }

    [Fact]
    public void RabbitTopology_RedeclaresAfterA404OrAReturn()
    {
        Assert.True(RabbitTopology.NeedsRedeclare(new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 404, "NOT_FOUND"))));
        Assert.True(RabbitTopology.NeedsRedeclare(new PublishReturnException(1, "returned", MessagingNames.RabbitExchange, "order", 312, "NO_ROUTE")));
        Assert.False(RabbitTopology.NeedsRedeclare(new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 320, "CONNECTION_FORCED"))));
        Assert.False(RabbitTopology.NeedsRedeclare(new TimeoutException()));
    }

    private static IAdminClient Admin(Func<object?> answer, List<TopicSpecification> created) => Fake<IAdminClient>.Create((m, args) =>
    {
        if (m.Name == nameof(IAdminClient.CreateTopicsAsync))
        {
            created.AddRange((IEnumerable<TopicSpecification>)args[0]!);
            return answer();
        }

        return Loose.Default(m);
    });

    [Fact]
    public async Task KafkaTopology_CreatesTheTopicAndTreatsAnExistingOneAsSuccess()
    {
        var created = new List<TopicSpecification>();
        await KafkaTopology.DeclareAsync(Admin(() => Task.CompletedTask, created), CancellationToken.None);
        var topic = Assert.Single(created);
        Assert.Equal(("demo.dotnet.orders.kafka", 1, (short)1), (topic.Name, topic.NumPartitions, topic.ReplicationFactor));

        var exists = new CreateTopicsException([new CreateTopicReport { Topic = MessagingNames.KafkaTopic, Error = new Error(ErrorCode.TopicAlreadyExists) }]);
        Assert.True(KafkaTopology.AlreadyExists(exists));
        await KafkaTopology.DeclareAsync(Admin(() => Task.FromException(exists), created), CancellationToken.None);

        var refused = new CreateTopicsException([new CreateTopicReport { Topic = MessagingNames.KafkaTopic, Error = new Error(ErrorCode.TopicAuthorizationFailed) }]);
        Assert.False(KafkaTopology.AlreadyExists(refused));
        await Assert.ThrowsAsync<CreateTopicsException>(() => KafkaTopology.DeclareAsync(Admin(() => Task.FromException(refused), created), CancellationToken.None));
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => KafkaTopology.DeclareAsync(Admin(() => Task.CompletedTask, created), new CancellationToken(true)));
    }

    [Theory]
    [InlineData(ErrorCode.UnknownTopicOrPart, true)]
    [InlineData(ErrorCode.Local_UnknownTopic, true)]
    [InlineData(ErrorCode.Local_UnknownPartition, true)]
    [InlineData((ErrorCode)100, true)]
    [InlineData(ErrorCode.Local_MsgTimedOut, false)]
    [InlineData(ErrorCode.NoError, false)]
    public void KafkaTopology_UnknownTopicErrors(ErrorCode code, bool unknown) =>
        Assert.Equal(unknown, KafkaTopology.IsUnknownTopic(new Error(code)));

    [Fact]
    public void KafkaTopology_NoErrorIsNotUnknown() => Assert.False(KafkaTopology.IsUnknownTopic(null));

    [Fact]
    public async Task Keeper_DeclaresAtStartAgainOnRequestAndIsLatched()
    {
        var logger = new RecordingLogger<TopologyKeeper>();
        var calls = 0;
        var fail = false;
        var keeper = new TopologyKeeper("kafka", _ =>
        {
            Interlocked.Increment(ref calls);
            return Volatile.Read(ref fail) ? Task.FromException(new KafkaException(new Error(ErrorCode.Local_Transport))) : Task.CompletedTask;
        }, logger, TimeSpan.FromMilliseconds(1), TimeSpan.FromMilliseconds(4));
        Assert.False(keeper.Declared);
        Assert.Equal("kafka", keeper.SystemName);

        using var cts = new CancellationTokenSource();
        var loop = keeper.RunAsync(cts.Token);
        await Eventually(() => keeper.Declared, "declared at start");
        Assert.Equal(1, keeper.Declarations);

        // After an unknown topic: declared again.
        keeper.RequestRedeclare();
        await Eventually(() => keeper.Declarations == 2, "declared again");

        // A broker outage: failures retry with backoff, one WARN for the series, Declared stays true.
        Volatile.Write(ref fail, true);
        keeper.RequestRedeclare();
        await Eventually(() => Volatile.Read(ref calls) >= 5, "retried with backoff");
        Assert.True(keeper.Declared);
        Volatile.Write(ref fail, false);
        await Eventually(() => keeper.Declarations == 3, "declared after the outage");

        Assert.Single(logger.Entries, e => e.Level == LogLevel.Warning && e.Message == "messaging topology not declared, retrying");
        var last = logger.Entries.Last(e => e.Message == "messaging topology declared");
        Assert.Equal("kafka", last.Attributes["messaging.system.name"]);
        Assert.True((int)last.Attributes["demo.attempt"]! > 1);

        await cts.CancelAsync();
        await loop;
    }

    [Fact]
    public void Keeper_RejectsMissingArguments()
    {
        var logger = new RecordingLogger<TopologyKeeper>();
        Assert.Throws<ArgumentException>(() => new TopologyKeeper(" ", _ => Task.CompletedTask, logger));
        Assert.Throws<ArgumentNullException>(() => new TopologyKeeper("kafka", null!, logger));
        Assert.Throws<ArgumentNullException>(() => new TopologyKeeper("kafka", _ => Task.CompletedTask, null!));
    }

    [Fact]
    public async Task ShutdownSteps_BoundEachStep()
    {
        var logger = new RecordingLogger<MessagingTests>();
        Assert.True(await ShutdownSteps.RunAsync("ok", () => Task.CompletedTask, TimeSpan.FromSeconds(1), logger));
        Assert.True(await ShutdownSteps.RunBlockingAsync("blocking", () => { }, TimeSpan.FromSeconds(1), logger));
        Assert.Empty(logger.Entries);

        Assert.False(await ShutdownSteps.RunAsync("sync throw", () => throw new InvalidOperationException("x"), TimeSpan.FromSeconds(1), logger));
        Assert.False(await ShutdownSteps.RunAsync("async throw", () => Task.FromException(new InvalidOperationException("y")), TimeSpan.FromSeconds(1), logger));
        var never = new TaskCompletionSource();
        Assert.False(await ShutdownSteps.RunAsync("hang", () => never.Task, TimeSpan.FromMilliseconds(20), logger));
        never.SetException(new InvalidOperationException("late"));

        Assert.Equal(["shutdown step failed", "shutdown step failed", "shutdown step abandoned"], logger.Entries.Select(e => e.Message));
        Assert.All(logger.Entries, e => Assert.Equal(LogLevel.Warning, e.Level));
        Assert.Equal("hang", logger.Entries[2].Attributes["demo.shutdown.step"]);
        Assert.Equal(20L, logger.Entries[2].Attributes["demo.timeout_ms"]);
    }

    [Fact]
    public void ShutdownBudget_MessagingStepsFitOneAndAHalfSeconds()
    {
        Assert.Equal(TimeSpan.FromSeconds(1.5), MessagingShutdown.Budget);
        Assert.True(MessagingShutdown.Api <= MessagingShutdown.Budget);
        Assert.True(MessagingShutdown.Worker <= MessagingShutdown.Budget);
    }
}
