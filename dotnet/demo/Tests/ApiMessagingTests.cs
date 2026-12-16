using System.Diagnostics;
using System.Text;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.Logging;
using RabbitMQ.Client;
using RabbitMQ.Client.Events;
using RabbitMQ.Client.Exceptions;
using StaffOps.OtelHelper.RabbitMQ;
using StaffOps.OtelLibs.Demo.Api;
using StaffOps.OtelLibs.Demo.Messaging;
using StaffOps.OtelLibs.Demo.V1;
using Null = Confluent.Kafka.Null;
using Error = Confluent.Kafka.Error;
using ErrorCode = Confluent.Kafka.ErrorCode;
using KafkaException = Confluent.Kafka.KafkaException;

namespace StaffOps.OtelLibs.Demo.Tests;

/// <summary>Records the demo spans and the helper's RabbitMQ and Kafka spans.</summary>
internal sealed class BrokerSpanCollector : IDisposable
{
    private readonly SpanCollector _demo = new();
    private readonly ActivityListener _listener;

    public BrokerSpanCollector()
    {
        _listener = new ActivityListener
        {
            ShouldListenTo = source => source.Name is OtelRabbitMQExtensions.ScopeName or StaffOps.OtelHelper.Kafka.OtelKafkaExtensions.ScopeName,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
            ActivityStopped = activity =>
            {
                lock (Stopped)
                {
                    Stopped.Add(activity);
                }
            },
        };
        ActivitySource.AddActivityListener(_listener);
    }

    public List<Activity> Demo => _demo.Started;

    public List<Activity> Stopped { get; } = [];

    public void Dispose()
    {
        _listener.Dispose();
        _demo.Dispose();
    }
}

public sealed class ApiMessagingTests : IDisposable
{
    private readonly BrokerSpanCollector _spans = new();
    private readonly RecordingLogger<OrderMessaging> _logger = new();

    public void Dispose() => _spans.Dispose();

    private sealed class FakeKafka(Func<string, Task> send) : IKafkaOrderSender
    {
        public List<string> Payloads { get; } = [];

        public Task SendAsync(string payload, CancellationToken cancellationToken)
        {
            Payloads.Add(payload);
            return send(payload);
        }
    }

    private sealed class FakeRabbit(Func<Task> publish) : IRabbitOrderPublisher
    {
        public List<(string? Current, string Body)> Calls { get; } = [];

        public Task PublishAsync(ReadOnlyMemory<byte> body, CancellationToken cancellationToken)
        {
            Calls.Add((Activity.Current?.OperationName, Encoding.UTF8.GetString(body.Span)));
            return publish();
        }
    }

    /// <summary>A channel whose publishes are confirmed at once; records the calls.</summary>
    private static IChannel Channel(List<string> calls, Exception? publishError = null) => Fake<IChannel>.Create((m, args) =>
    {
        calls.Add(m.Name);
        if (m.Name == nameof(IChannel.BasicPublishAsync) && publishError is not null)
        {
            return ValueTask.FromException(publishError);
        }

        return Loose.Default(m);
    });

    [Fact]
    public async Task Ok_SendsBothHopsWithTheOutboxShape()
    {
        var calls = new List<string>();
        var kafka = new FakeKafka(_ => Task.CompletedTask);
        var publisher = new RabbitOrderPublisher(_ => Task.FromResult(Channel(calls)), () => calls.Add("redeclare"));
        var messaging = new OrderMessaging(kafka, publisher, _logger);

        using (var accept = DemoTelemetry.Source.StartActivity("demo.order.accept"))
        {
            await messaging.SendAsync("ok-1", Scenario.Ok);
        }

        var acceptSpan = _spans.Demo.Single(a => a.OperationName == "demo.order.accept");
        var relay = _spans.Demo.Single(a => a.OperationName == "demo.outbox.relay");
        Assert.Equal(ActivityKind.Internal, relay.Kind);
        Assert.Equal(acceptSpan.SpanId, relay.ParentSpanId);

        // The helper's send span: a child of the stored context (demo.order.accept), linked to the relay.
        var publish = Assert.Single(_spans.Stopped, a => a.Kind == ActivityKind.Producer);
        Assert.Equal("publish demo.dotnet.orders.rabbitmq", publish.DisplayName);
        Assert.Equal(acceptSpan.SpanId, publish.ParentSpanId);
        var link = Assert.Single(publish.Links);
        Assert.Equal(relay.SpanId, link.Context.SpanId);
        Assert.Equal(ActivityStatusCode.Unset, publish.Status);
        Assert.Equal(ActivityStatusCode.Unset, relay.Status);
        Assert.Contains(nameof(IChannel.BasicPublishAsync), calls);
        Assert.DoesNotContain("redeclare", calls);

        Assert.Equal([OrderPayload.Encode("ok-1", Scenario.Ok)], kafka.Payloads);
        Assert.Empty(_logger.Entries);
    }

    [Fact]
    public async Task Publish_UsesMandatoryAndAnOpaqueMessageIdPerPublish()
    {
        var first = RabbitOrderPublisher.Properties();
        var second = RabbitOrderPublisher.Properties();
        Assert.Equal("application/json", first.ContentType);
        Assert.Matches("^[0-9a-f]{32}$", first.MessageId!);
        Assert.NotEqual(first.MessageId, second.MessageId);

        var mandatory = new List<bool>();
        var channel = Fake<IChannel>.Create((m, args) =>
        {
            if (m.Name == nameof(IChannel.BasicPublishAsync))
            {
                mandatory.Add((bool)args[2]!);
            }

            return Loose.Default(m);
        });
        await new RabbitOrderPublisher(_ => Task.FromResult(channel), () => { }).PublishAsync(new byte[] { 1 }, CancellationToken.None);
        Assert.Equal([true], mandatory);
    }

    [Fact]
    public async Task AReturnOrA404_IsASendFailureAndDeclaresAgain()
    {
        var redeclared = 0;
        var returned = new PublishReturnException(1, "returned", MessagingNames.RabbitExchange, "order", 312, "NO_ROUTE");
        var publisher = new RabbitOrderPublisher(_ => Task.FromResult(Channel([], returned)), () => redeclared++);
        await Assert.ThrowsAsync<PublishReturnException>(() => publisher.PublishAsync(new byte[] { 1 }, CancellationToken.None));

        var notFound = new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 404, "NOT_FOUND"));
        publisher = new RabbitOrderPublisher(_ => Task.FromResult(Channel([], notFound)), () => redeclared++);
        await Assert.ThrowsAsync<AlreadyClosedException>(() => publisher.PublishAsync(new byte[] { 1 }, CancellationToken.None));

        var other = new InvalidOperationException("closed");
        publisher = new RabbitOrderPublisher(_ => Task.FromResult(Channel([], other)), () => redeclared++);
        await Assert.ThrowsAsync<InvalidOperationException>(() => publisher.PublishAsync(new byte[] { 1 }, CancellationToken.None));
        Assert.Equal(2, redeclared);

        // The helper's send span carries the error; the relay does not (it is not created here).
        Assert.Contains(_spans.Stopped, a => a.Kind == ActivityKind.Producer && Equals(a.GetTagItem("error.type"), "no-route"));
    }

    [Fact]
    public async Task KafkaSender_DeclaresAgainAfterAnUnknownTopic()
    {
        var redeclared = 0;
        Exception? error = null;
        var producer = Fake<Confluent.Kafka.IProducer<Null, string>>.Create((m, args) =>
        {
            if (m.Name == nameof(Confluent.Kafka.IProducer<Null, string>.ProduceAsync))
            {
                Assert.Equal(MessagingNames.KafkaTopic, args[0]);
                Assert.Equal("{}", ((Confluent.Kafka.Message<Null, string>)args[1]!).Value);
                return error is null
                    ? Task.FromResult(new Confluent.Kafka.DeliveryResult<Null, string>())
                    : Task.FromException<Confluent.Kafka.DeliveryResult<Null, string>>(error);
            }

            return Loose.Default(m);
        });
        var sender = new KafkaOrderSender(producer, () => redeclared++);

        await sender.SendAsync("{}", CancellationToken.None);
        error = new Confluent.Kafka.ProduceException<Null, string>(new Error(ErrorCode.UnknownTopicOrPart), new Confluent.Kafka.DeliveryResult<Null, string>());
        await Assert.ThrowsAsync<Confluent.Kafka.ProduceException<Null, string>>(() => sender.SendAsync("{}", CancellationToken.None));
        error = new Confluent.Kafka.ProduceException<Null, string>(new Error(ErrorCode.Local_MsgTimedOut), new Confluent.Kafka.DeliveryResult<Null, string>());
        await Assert.ThrowsAsync<Confluent.Kafka.ProduceException<Null, string>>(() => sender.SendAsync("{}", CancellationToken.None));
        Assert.Equal(1, redeclared);
    }

    [Fact]
    public async Task Failures_AreOneWarnPerHop()
    {
        var kafka = new FakeKafka(_ => throw new KafkaException(new Error(ErrorCode.Local_Transport)));
        var rabbit = new FakeRabbit(() => Task.FromException(new PublishReturnException(1, "returned", "x", "order", 312, "NO_ROUTE")));
        using (DemoTelemetry.Source.StartActivity("demo.order.accept"))
        {
            await new OrderMessaging(kafka, rabbit, _logger).SendAsync("ok-1", Scenario.Ok);
        }

        Assert.Equal(2, _logger.Entries.Count);
        Assert.All(_logger.Entries, e => Assert.Equal((LogLevel.Warning, "order event not published"), (e.Level, e.Message)));
        // error.type as on the helper's send spans: the Kafka protocol / librdkafka name, the AMQP name.
        Assert.Equal(("kafka", "_TRANSPORT"), ((string?)_logger.Entries[0].Attributes["messaging.system.name"], (string?)_logger.Entries[0].Attributes["error.type"]));
        Assert.Equal(("rabbitmq", "no-route"), ((string?)_logger.Entries[1].Attributes["messaging.system.name"], (string?)_logger.Entries[1].Attributes["error.type"]));
        Assert.NotNull(_logger.Entries[1].Exception);
        // The relay publishes inside its own span and stays Unset.
        var relay = _spans.Demo.Single(a => a.OperationName == "demo.outbox.relay");
        Assert.Equal(ActivityStatusCode.Unset, relay.Status);
        Assert.Equal("demo.outbox.relay", rabbit.Calls.Single().Current);
    }

    [Fact]
    public async Task TheBound_IsOneForBothHopsAndTheOrderIsStill201()
    {
        var hangKafka = new TaskCompletionSource();
        var hangRabbit = new TaskCompletionSource();
        var messaging = new OrderMessaging(new FakeKafka(_ => hangKafka.Task), new FakeRabbit(() => hangRabbit.Task), _logger,
            TimeSpan.FromMilliseconds(100));
        var redis = new FakeRedis();
        var endpoint = new OrderEndpoint(new OrderService.OrderServiceClient(new FakeInvoker(r =>
                new PlaceOrderResponse { OrderId = ((PlaceOrderRequest)r).OrderId, Status = "processed" })),
            redis.Multiplexer, new RecordingLogger<OrderEndpoint>(), new OrderEndpoint.Settings("r1", "demo-redis", 6379), messaging);

        var watch = Stopwatch.StartNew();
        var result = await endpoint.HandleAsync(new OrderRequest("ok-1", "alice", 1, Scenario.Ok), CancellationToken.None);
        watch.Stop();

        Assert.Equal(StatusCodes.Status201Created, Assert.IsAssignableFrom<IStatusCodeHttpResult>(result).StatusCode);
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(2), "one bound for both hops, not one each after the other");
        Assert.Equal(2, _logger.Entries.Count);
        Assert.All(_logger.Entries, e => Assert.Equal("TimeoutException", e.Attributes["error.type"]));
        Assert.All(_logger.Entries, e => Assert.Null(e.Exception));
        var accept = _spans.Demo.Single(a => a.OperationName == "demo.order.accept");
        Assert.Equal(ActivityStatusCode.Unset, accept.Status);
        Assert.All(_logger.Entries, e => Assert.Equal(accept.SpanId.ToHexString(), e.SpanId));

        // A send that completes after the bound is observed, not thrown.
        hangKafka.SetException(new InvalidOperationException("late"));
        hangRabbit.SetResult();
    }

    [Fact]
    public async Task OnlyOk_SendsMessages()
    {
        var kafka = new FakeKafka(_ => Task.CompletedTask);
        var endpoint = new OrderEndpoint(new OrderService.OrderServiceClient(new FakeInvoker(_ =>
                throw new Grpc.Core.RpcException(new Grpc.Core.Status(Grpc.Core.StatusCode.FailedPrecondition, "order rejected")))),
            new FakeRedis().Multiplexer, new RecordingLogger<OrderEndpoint>(), new OrderEndpoint.Settings("r1", "demo-redis", 6379),
            new OrderMessaging(kafka, new FakeRabbit(() => Task.CompletedTask), _logger));
        await endpoint.HandleAsync(new OrderRequest("ord-2", "bob", 5000, Scenario.BusinessError), CancellationToken.None);
        Assert.Empty(kafka.Payloads);
    }

    [Fact]
    public async Task WaitAsync_ReportsEachFailedOrRunningSend()
    {
        var cancelled = Task.FromCanceled(new CancellationToken(true));
        var failed = await OrderMessaging.WaitAsync(TimeSpan.FromMilliseconds(20),
            ("a", Task.CompletedTask), ("b", cancelled), ("c", new TaskCompletionSource().Task));
        Assert.Equal(["b", "c"], failed.Select(f => f.System));
        Assert.IsAssignableFrom<OperationCanceledException>(failed[0].Error);
        Assert.IsType<TimeoutException>(failed[1].Error);
    }

    [Fact]
    public async Task Host_IsReadyAfterBothDeclarationsAndRunsTheStopStepsInOrder()
    {
        var rabbitGate = new TaskCompletionSource();
        var logger = new RecordingLogger<TopologyKeeper>();
        var kafka = new TopologyKeeper("kafka", _ => Task.CompletedTask, logger);
        var rabbit = new TopologyKeeper("rabbitmq", ct => rabbitGate.Task.WaitAsync(ct), logger);
        var order = new List<string>();
        var hostLogger = new RecordingLogger<ApiMessaging>();
        var host = new ApiMessaging(kafka, rabbit,
        [
            new ShutdownStep("kafka producer flush", () => { order.Add("flush"); return Task.CompletedTask; }, TimeSpan.FromSeconds(1)),
            new ShutdownStep("rabbitmq channel close", () => { order.Add("channel"); return new TaskCompletionSource().Task; }, TimeSpan.FromMilliseconds(20)),
            new ShutdownStep("rabbitmq connection close", () => { order.Add("connection"); return Task.CompletedTask; }, TimeSpan.FromSeconds(1)),
        ], hostLogger);
        Assert.Same(kafka, host.Kafka);
        Assert.Same(rabbit, host.Rabbit);

        await host.StartAsync(CancellationToken.None);
        await MessagingTests.Eventually(() => kafka.Declared, "kafka declared");
        Assert.False(host.Ready);
        rabbitGate.SetResult();
        await MessagingTests.Eventually(() => host.Ready, "both declared");

        await host.StopAsync(CancellationToken.None);
        Assert.Equal(["flush", "channel", "connection"], order);
        var abandoned = Assert.Single(hostLogger.Entries);
        Assert.Equal(("shutdown step abandoned", "rabbitmq channel close"), (abandoned.Message, abandoned.Attributes["demo.shutdown.step"]));
        // Latched: still ready after the stop of the loops.
        Assert.True(host.Ready);
    }

    [Fact]
    public async Task Health_WaitsForTheFirstDeclaration()
    {
        var declared = false;
        var health = new ApiHealth(new FakeRedis().Multiplexer,
            new Grpc.Health.V1.Health.HealthClient(new FakeInvoker(_ => new Grpc.Health.V1.HealthCheckResponse
            {
                Status = Grpc.Health.V1.HealthCheckResponse.Types.ServingStatus.Serving,
            })), messagingReady: () => declared);
        Assert.False(await health.IsReadyAsync(CancellationToken.None));
        // A new instance: the first answer is cached for ApiHealth.CacheFor.
        declared = true;
        var ready = new ApiHealth(new FakeRedis().Multiplexer,
            new Grpc.Health.V1.Health.HealthClient(new FakeInvoker(_ => new Grpc.Health.V1.HealthCheckResponse
            {
                Status = Grpc.Health.V1.HealthCheckResponse.Types.ServingStatus.Serving,
            })), messagingReady: () => declared);
        Assert.True(await ready.IsReadyAsync(CancellationToken.None));
    }

    [Fact]
    public void ErrorTypes_MatchTheHelperSendSpans()
    {
        Assert.True(SendErrorTypes.UsesHelperMappings);
        Assert.Equal("no-route", SendErrorTypes.Of(new PublishReturnException(1, "r", "x", "order", 312, "NO_ROUTE")));
        Assert.Equal("no-consumers", SendErrorTypes.Of(new PublishReturnException(1, "r", "x", "order", 313, "NO_CONSUMERS")));
        Assert.Equal("_OTHER", SendErrorTypes.Of(new PublishReturnException(1, "r", "x", "order", 999, "?")));
        Assert.Equal("not-found", SendErrorTypes.Of(new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 404, "NOT_FOUND"))));
        Assert.Equal("UNKNOWN_TOPIC_OR_PARTITION", SendErrorTypes.Of(
            new Confluent.Kafka.ProduceException<Null, string>(new Error(ErrorCode.UnknownTopicOrPart), new Confluent.Kafka.DeliveryResult<Null, string>())));
        Assert.Equal("_MSG_TIMED_OUT", SendErrorTypes.Of(new KafkaException(new Error(ErrorCode.Local_MsgTimedOut))));
        Assert.Equal("TimeoutException", SendErrorTypes.Of(new TimeoutException()));
        Assert.Equal("ProduceException", SendErrorTypes.ClassName(
            new Confluent.Kafka.ProduceException<Null, string>(new Error(ErrorCode.NoError), new Confluent.Kafka.DeliveryResult<Null, string>())));
    }

    [Fact]
    public void ErrorTypes_FallbackFollowsTheSameRule()
    {
        Assert.Equal("no-route", SendErrorTypes.RabbitFallback(new PublishReturnException(1, "r", "x", "order", 312, "NO_ROUTE")));
        Assert.Equal("no-consumers", SendErrorTypes.RabbitFallback(new PublishReturnException(1, "r", "x", "order", 313, "NO_CONSUMERS")));
        Assert.Equal("_OTHER", SendErrorTypes.RabbitFallback(new PublishReturnException(1, "r", "x", "order", 999, "?")));
        Assert.Equal("not-found", SendErrorTypes.RabbitFallback(new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 404, "NOT_FOUND"))));
        Assert.Equal("channel-error", SendErrorTypes.RabbitFallback(new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Application, 200, "Goodbye"))));
        Assert.Equal("AlreadyClosedException", SendErrorTypes.RabbitFallback(new AlreadyClosedException(new ShutdownEventArgs(ShutdownInitiator.Peer, 320, "CONNECTION_FORCED"))));
        Assert.Equal("TimeoutException", SendErrorTypes.RabbitFallback(new TimeoutException()));
    }
}
