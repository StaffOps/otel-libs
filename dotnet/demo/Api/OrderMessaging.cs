using System.Diagnostics;
using System.Text;
using RabbitMQ.Client;
using StaffOps.OtelHelper.RabbitMQ;
using StaffOps.OtelLibs.Demo.Messaging;
using Null = Confluent.Kafka.Null;
using Error = Confluent.Kafka.Error;
using KafkaException = Confluent.Kafka.KafkaException;
using Acks = Confluent.Kafka.Acks;

namespace StaffOps.OtelLibs.Demo.Api;

/// <summary>The Kafka send of an accepted order.</summary>
public interface IKafkaOrderSender
{
    /// <summary>Sends <paramref name="payload"/> and completes with the broker's acknowledgement.</summary>
    Task SendAsync(string payload, CancellationToken cancellationToken);
}

/// <summary>The RabbitMQ publish of an accepted order.</summary>
public interface IRabbitOrderPublisher
{
    /// <summary>Publishes <paramref name="body"/> and completes with the broker's confirmation.</summary>
    Task PublishAsync(ReadOnlyMemory<byte> body, CancellationToken cancellationToken);
}

/// <summary>
/// The api's Kafka and RabbitMQ sends of an <c>ok</c> order (messaging design MQ-D25 item 4), made
/// while <c>demo.order.accept</c> is current:
/// <list type="bullet">
/// <item>Kafka: a plain send; the helper's PRODUCER span is a child of <c>demo.order.accept</c>;</item>
/// <item>RabbitMQ through the outbox: the context of <c>demo.order.accept</c> is stored (a variable,
/// not a table), then the INTERNAL span <c>demo.outbox.relay</c> enters the outbox scope with the
/// stored map and publishes, so the send span is a child of <c>demo.order.accept</c> and links to
/// <c>demo.outbox.relay</c>.</item>
/// </list>
/// Both run at once under one bound (<see cref="DefaultBound"/>, 2 s). A failure, a returned message or
/// the bound is one WARN record per failed hop (<c>order event not published</c>, with
/// <c>messaging.system.name</c> and <c>error.type</c>); the order is answered 201 all the same. The relay
/// span stays Unset; the helper's send span carries the error. A send still running at the
/// bound is not cancelled: its span ends with its real outcome.
/// </summary>
public sealed class OrderMessaging(IKafkaOrderSender kafka, IRabbitOrderPublisher rabbit, ILogger<OrderMessaging> logger, TimeSpan? bound = null)
{
    /// <summary>The one bound of both sends.</summary>
    public static readonly TimeSpan DefaultBound = TimeSpan.FromSeconds(2);

    private readonly TimeSpan _bound = bound ?? DefaultBound;

    /// <summary>Sends the order event of <paramref name="orderId"/> to both brokers.</summary>
    public async Task SendAsync(string orderId, string scenario)
    {
        var payload = OrderPayload.Encode(orderId, scenario);
        // The outbox row's context: demo.order.accept, current here.
        var stored = RabbitMQMessaging.StoreContext();
        var sends = new (string System, Task Send)[]
        {
            ("kafka", Start(() => kafka.SendAsync(payload, CancellationToken.None))),
            ("rabbitmq", RelayAsync(stored, Encoding.UTF8.GetBytes(payload))),
        };

        var failed = await WaitAsync(_bound, sends);
        foreach (var (system, error) in failed)
        {
            // One record per failed hop, error.type as on the helper's send span; at the bound TimeoutException
            // and no exception attached.
            DemoLog.Write(logger, LogLevel.Warning, "order event not published", error is TimeoutException ? null : error,
                ("messaging.system.name", system), ("error.type", SendErrorTypes.Of(error)), ("demo.scenario", scenario));
        }
    }

    /// <summary>
    /// Waits for <paramref name="sends"/> at most <paramref name="bound"/> together; returns the systems
    /// that failed (their exception) or are still running (a <see cref="TimeoutException"/>), in order.
    /// </summary>
    public static async Task<List<(string System, Exception Error)>> WaitAsync(TimeSpan bound, params (string System, Task Send)[] sends)
    {
        ArgumentNullException.ThrowIfNull(sends);
        var all = Task.WhenAll(sends.Select(s => s.Send));
        try
        {
            await all.WaitAsync(bound);
        }
        catch (Exception)
        {
            // Each send is inspected below.
        }

        var failed = new List<(string System, Exception Error)>();
        foreach (var (system, send) in sends)
        {
            if (send.IsCompletedSuccessfully)
            {
                continue;
            }

            if (send.IsCompleted)
            {
                failed.Add((system, send.Exception?.GetBaseException() ?? new OperationCanceledException()));
                continue;
            }

            _ = send.ContinueWith(static t => _ = t.Exception, CancellationToken.None,
                TaskContinuationOptions.OnlyOnFaulted | TaskContinuationOptions.ExecuteSynchronously, TaskScheduler.Default);
            failed.Add((system, new TimeoutException($"{system} send still running at the bound")));
        }

        return failed;
    }

    // The relay of the outbox: its own INTERNAL span, the stored context as the send span's parent.
    private async Task RelayAsync(IReadOnlyDictionary<string, string> stored, byte[] body)
    {
        using var relay = DemoTelemetry.Source.StartActivity("demo.outbox.relay", ActivityKind.Internal);
        using (RabbitMQMessaging.BeginOutbox(stored))
        {
            await rabbit.PublishAsync(body, CancellationToken.None);
        }
    }

    // A send that throws before its first await still becomes a failed task.
    private static Task Start(Func<Task> send)
    {
        try
        {
            return send();
        }
        catch (Exception ex)
        {
            return Task.FromException(ex);
        }
    }
}

/// <summary>
/// The Kafka send through a helper producer (<c>OtelHelperProducerBuilder</c>, <c>ProduceAsync</c>,
/// <c>Acks.All</c>). An unknown topic asks the declaration loop to declare again.
/// </summary>
public sealed class KafkaOrderSender(Confluent.Kafka.IProducer<Null, string> producer, Action requestRedeclare) : IKafkaOrderSender
{
    /// <inheritdoc />
    public async Task SendAsync(string payload, CancellationToken cancellationToken)
    {
        try
        {
            await producer.ProduceAsync(MessagingNames.KafkaTopic, new Confluent.Kafka.Message<Null, string> { Value = payload }, cancellationToken);
        }
        catch (KafkaException ex) when (KafkaTopology.IsUnknownTopic(ex.Error))
        {
            requestRedeclare();
            throw;
        }
    }
}

/// <summary>
/// The RabbitMQ publish through the helper (<c>PublishAsync</c> on a confirm channel with tracking,
/// mandatory). A 404 or a returned message asks the declaration loop to declare again; the exception
/// still reaches the caller (a send failure).
/// </summary>
public sealed class RabbitOrderPublisher(Func<CancellationToken, Task<IChannel>> channel, Action requestRedeclare) : IRabbitOrderPublisher
{
    /// <summary>The properties of one publish: JSON, and an opaque message id (random hex, no business data).</summary>
    public static BasicProperties Properties() => new() { ContentType = "application/json", MessageId = Guid.NewGuid().ToString("N") };

    /// <inheritdoc />
    public async Task PublishAsync(ReadOnlyMemory<byte> body, CancellationToken cancellationToken)
    {
        var target = await channel(cancellationToken);
        try
        {
            await target.PublishAsync(MessagingNames.RabbitExchange, MessagingNames.RabbitRoutingKey, true, Properties(), body, cancellationToken);
        }
        catch (Exception ex) when (RabbitTopology.NeedsRedeclare(ex))
        {
            requestRedeclare();
            throw;
        }
    }
}
