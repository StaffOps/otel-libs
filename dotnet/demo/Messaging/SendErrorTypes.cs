using System.Reflection;
using Confluent.Kafka;
using RabbitMQ.Client.Exceptions;
using StaffOps.OtelHelper.Kafka;
using StaffOps.OtelHelper.RabbitMQ;

namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>
/// The <c>error.type</c> of the demo's WARN record for a failed send: the value the helper's send span
/// carries (messaging design MQ-D11 item 2, the same in Go), so the record and the span agree. A
/// <see cref="KafkaException"/> gets the helper's Kafka name (the protocol error name, e.g.
/// <c>UNKNOWN_TOPIC_OR_PARTITION</c>); a RabbitMQ publish or close failure the helper's AMQP name
/// (<c>no-route</c>, <c>no-consumers</c>, <c>broker-nack</c>, <c>not-found</c>, …); anything else (the
/// bound's <see cref="TimeoutException"/> included) the class name without generic arity. The helper's
/// mappings are internal, so they are bound by reflection once; if that fails the table below is used.
/// </summary>
public static class SendErrorTypes
{
    private static readonly Func<Exception, string>? KafkaNames =
        Bind(typeof(OtelKafkaExtensions).Assembly, "StaffOps.OtelHelper.Kafka.KafkaErrorNames", "Of");

    private static readonly Func<Exception, string>? RabbitNames =
        Bind(typeof(OtelRabbitMQExtensions).Assembly, "StaffOps.OtelHelper.RabbitMQ.RabbitMQTelemetry", "SendErrorType");

    /// <summary>True when the helper's mappings were found (both packages).</summary>
    public static bool UsesHelperMappings => KafkaNames is not null && RabbitNames is not null;

    /// <summary>The <c>error.type</c> of <paramref name="exception"/>.</summary>
    public static string Of(Exception exception)
    {
        ArgumentNullException.ThrowIfNull(exception);
        return exception switch
        {
            KafkaException => KafkaNames?.Invoke(exception) ?? "_OTHER",
            PublishException or OperationInterruptedException => RabbitNames?.Invoke(exception) ?? RabbitFallback(exception),
            _ => ClassName(exception),
        };
    }

    /// <summary>The class name without generic arity (<c>ProduceException`2</c> → <c>ProduceException</c>).</summary>
    public static string ClassName(Exception exception)
    {
        ArgumentNullException.ThrowIfNull(exception);
        var name = exception.GetType().Name;
        var tick = name.IndexOf('`', StringComparison.Ordinal);
        return tick < 0 ? name : name[..tick];
    }

    /// <summary>The fallback AMQP names (the helper's rule for the cases the demo meets).</summary>
    public static string RabbitFallback(Exception exception) => exception switch
    {
        PublishReturnException { ReplyCode: 312 } => "no-route",
        PublishReturnException { ReplyCode: 313 } => "no-consumers",
        PublishReturnException => "_OTHER",
        PublishException { IsReturn: true } => "no-route",
        PublishException => "broker-nack",
        OperationInterruptedException { ShutdownReason.ReplyCode: 200 } => "channel-error",
        OperationInterruptedException { ShutdownReason.ReplyCode: 404 } => "not-found",
        _ => ClassName(exception),
    };

    private static Func<Exception, string>? Bind(Assembly assembly, string typeName, string method)
    {
        try
        {
            var info = assembly.GetType(typeName)?.GetMethod(method, BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public,
                null, [typeof(Exception)], null);
            if (info is null || info.ReturnType != typeof(string))
            {
                return null;
            }

            var call = info.CreateDelegate<Func<Exception, string>>();
            return exception =>
            {
                try
                {
                    var value = call(exception);
                    return string.IsNullOrEmpty(value) ? ClassName(exception) : value;
                }
                catch (Exception)
                {
                    return ClassName(exception);
                }
            };
        }
        catch (Exception)
        {
            return null;
        }
    }
}
