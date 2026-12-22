using Confluent.Kafka;
using Confluent.Kafka.Admin;

namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>
/// The Kafka topic of this language (messaging design MQ-D25 items 1 and 2; broker auto-creation is
/// off): created by the api and the worker; "already exists" is success.
/// </summary>
public static class KafkaTopology
{
    // UNKNOWN_TOPIC_ID (protocol code 100): a client can hold the id of a deleted topic.
    private const int UnknownTopicId = 100;

    /// <summary>The one topic: 1 partition, replication 1.</summary>
    public static TopicSpecification Topic() => new()
    {
        Name = MessagingNames.KafkaTopic,
        NumPartitions = 1,
        ReplicationFactor = 1,
    };

    /// <summary>Creates the topic with <paramref name="admin"/>; an existing topic is success.</summary>
    public static async Task DeclareAsync(IAdminClient admin, CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(admin);
        cancellationToken.ThrowIfCancellationRequested();
        try
        {
            await admin.CreateTopicsAsync([Topic()], new CreateTopicsOptions { RequestTimeout = MessagingSettings.KafkaAdminTimeout });
        }
        catch (CreateTopicsException ex) when (AlreadyExists(ex))
        {
            // Declared by the other process, or by an earlier declaration of this one.
        }
    }

    /// <summary>True when every result of <paramref name="exception"/> is success or "topic already exists".</summary>
    public static bool AlreadyExists(CreateTopicsException exception)
    {
        ArgumentNullException.ThrowIfNull(exception);
        return exception.Results.All(r => r.Error is null || r.Error.Code is ErrorCode.NoError or ErrorCode.TopicAlreadyExists);
    }

    /// <summary>
    /// True for an error that means the topic is gone or unknown to the client (unknown topic or
    /// partition, librdkafka's local unknown topic or partition, unknown topic id): the topology is
    /// declared again and a consumer is built again.
    /// </summary>
    public static bool IsUnknownTopic(Error? error) => error is not null
        && (error.Code is ErrorCode.UnknownTopicOrPart or ErrorCode.Local_UnknownTopic or ErrorCode.Local_UnknownPartition
            || (int)error.Code == UnknownTopicId);
}
