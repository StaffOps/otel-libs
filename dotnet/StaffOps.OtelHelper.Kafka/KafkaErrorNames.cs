using Confluent.Kafka;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// The <c>error.type</c> of a failed send (specs/messaging-instrumentation design MQ-D11 item 2), the same
    /// values as Go, Python and Node.js: the Apache Kafka protocol error name of a broker code (franz-go
    /// <c>kerr</c> names at FRANZ v1.22.4, codes 1-136, <c>NOT_LEADER_FOR_PARTITION</c> for 6; 10 is
    /// <c>MESSAGE_TOO_LARGE</c>, not the .NET enum name <c>MsgSizeTooLarge</c>), <c>UNKNOWN_SERVER_ERROR</c> for
    /// -1, librdkafka's own name of a local code (-199 to -137, <c>_MSG_TIMED_OUT</c>; read in
    /// <c>src/rdkafka.h</c> of librdkafka v2.11.0 and v2.16.0, identical), <c>_OTHER</c> for 0 or a code
    /// outside both tables. An exception that is not a <see cref="KafkaException"/> has its D15 type.
    /// </summary>
    internal static class KafkaErrorNames
    {
        internal const string Other = "_OTHER";

        internal const string UnknownServerError = "UNKNOWN_SERVER_ERROR";

        /// <summary>The name of a Kafka error code (protocol or librdkafka local).</summary>
        internal static string Of(int code)
        {
            if (code > 0 && code < ProtocolNames.Length)
            {
                return ProtocolNames[code];
            }

            if (code == -1)
            {
                return UnknownServerError;
            }

            return LocalNames.TryGetValue(code, out var local) ? local : Other;
        }

        /// <summary>The name of <paramref name="error"/>'s code; <c>_OTHER</c> without one.</summary>
        internal static string Of(Error? error) => error is null ? Other : Of((int)error.Code);

        /// <summary>
        /// The <c>error.type</c> of an exception a send threw: a <see cref="KafkaException"/> (its
        /// <see cref="ProduceException{TKey, TValue}"/> included) by its code, anything else by the D15 rule
        /// (the <c>otel.error_type</c> override, else the full type name).
        /// </summary>
        internal static string Of(Exception exception)
        {
            try
            {
                return exception is KafkaException kafka ? Of(kafka.Error) : Failures.ErrorTypeOf(exception);
            }
            catch (Exception)
            {
                return Other;
            }
        }

        /// <summary>Apache Kafka protocol error names by code (index 0 is <c>NONE</c>, never used).</summary>
        private static readonly string[] ProtocolNames =
        {
            "NONE", "OFFSET_OUT_OF_RANGE", "CORRUPT_MESSAGE", "UNKNOWN_TOPIC_OR_PARTITION",
            "INVALID_FETCH_SIZE", "LEADER_NOT_AVAILABLE", "NOT_LEADER_FOR_PARTITION", "REQUEST_TIMED_OUT",
            "BROKER_NOT_AVAILABLE", "REPLICA_NOT_AVAILABLE", "MESSAGE_TOO_LARGE", "STALE_CONTROLLER_EPOCH",
            "OFFSET_METADATA_TOO_LARGE", "NETWORK_EXCEPTION", "COORDINATOR_LOAD_IN_PROGRESS", "COORDINATOR_NOT_AVAILABLE",
            "NOT_COORDINATOR", "INVALID_TOPIC_EXCEPTION", "RECORD_LIST_TOO_LARGE", "NOT_ENOUGH_REPLICAS",
            "NOT_ENOUGH_REPLICAS_AFTER_APPEND", "INVALID_REQUIRED_ACKS", "ILLEGAL_GENERATION", "INCONSISTENT_GROUP_PROTOCOL",
            "INVALID_GROUP_ID", "UNKNOWN_MEMBER_ID", "INVALID_SESSION_TIMEOUT", "REBALANCE_IN_PROGRESS",
            "INVALID_COMMIT_OFFSET_SIZE", "TOPIC_AUTHORIZATION_FAILED", "GROUP_AUTHORIZATION_FAILED", "CLUSTER_AUTHORIZATION_FAILED",
            "INVALID_TIMESTAMP", "UNSUPPORTED_SASL_MECHANISM", "ILLEGAL_SASL_STATE", "UNSUPPORTED_VERSION",
            "TOPIC_ALREADY_EXISTS", "INVALID_PARTITIONS", "INVALID_REPLICATION_FACTOR", "INVALID_REPLICA_ASSIGNMENT",
            "INVALID_CONFIG", "NOT_CONTROLLER", "INVALID_REQUEST", "UNSUPPORTED_FOR_MESSAGE_FORMAT",
            "POLICY_VIOLATION", "OUT_OF_ORDER_SEQUENCE_NUMBER", "DUPLICATE_SEQUENCE_NUMBER", "INVALID_PRODUCER_EPOCH",
            "INVALID_TXN_STATE", "INVALID_PRODUCER_ID_MAPPING", "INVALID_TRANSACTION_TIMEOUT", "CONCURRENT_TRANSACTIONS",
            "TRANSACTION_COORDINATOR_FENCED", "TRANSACTIONAL_ID_AUTHORIZATION_FAILED", "SECURITY_DISABLED", "OPERATION_NOT_ATTEMPTED",
            "KAFKA_STORAGE_ERROR", "LOG_DIR_NOT_FOUND", "SASL_AUTHENTICATION_FAILED", "UNKNOWN_PRODUCER_ID",
            "REASSIGNMENT_IN_PROGRESS", "DELEGATION_TOKEN_AUTH_DISABLED", "DELEGATION_TOKEN_NOT_FOUND", "DELEGATION_TOKEN_OWNER_MISMATCH",
            "DELEGATION_TOKEN_REQUEST_NOT_ALLOWED", "DELEGATION_TOKEN_AUTHORIZATION_FAILED", "DELEGATION_TOKEN_EXPIRED", "INVALID_PRINCIPAL_TYPE",
            "NON_EMPTY_GROUP", "GROUP_ID_NOT_FOUND", "FETCH_SESSION_ID_NOT_FOUND", "INVALID_FETCH_SESSION_EPOCH",
            "LISTENER_NOT_FOUND", "TOPIC_DELETION_DISABLED", "FENCED_LEADER_EPOCH", "UNKNOWN_LEADER_EPOCH",
            "UNSUPPORTED_COMPRESSION_TYPE", "STALE_BROKER_EPOCH", "OFFSET_NOT_AVAILABLE", "MEMBER_ID_REQUIRED",
            "PREFERRED_LEADER_NOT_AVAILABLE", "GROUP_MAX_SIZE_REACHED", "FENCED_INSTANCE_ID", "ELIGIBLE_LEADERS_NOT_AVAILABLE",
            "ELECTION_NOT_NEEDED", "NO_REASSIGNMENT_IN_PROGRESS", "GROUP_SUBSCRIBED_TO_TOPIC", "INVALID_RECORD",
            "UNSTABLE_OFFSET_COMMIT", "THROTTLING_QUOTA_EXCEEDED", "PRODUCER_FENCED", "RESOURCE_NOT_FOUND",
            "DUPLICATE_RESOURCE", "UNACCEPTABLE_CREDENTIAL", "INCONSISTENT_VOTER_SET", "INVALID_UPDATE_VERSION",
            "FEATURE_UPDATE_FAILED", "PRINCIPAL_DESERIALIZATION_FAILURE", "SNAPSHOT_NOT_FOUND", "POSITION_OUT_OF_RANGE",
            "UNKNOWN_TOPIC_ID", "DUPLICATE_BROKER_REGISTRATION", "BROKER_ID_NOT_REGISTERED", "INCONSISTENT_TOPIC_ID",
            "INCONSISTENT_CLUSTER_ID", "TRANSACTIONAL_ID_NOT_FOUND", "FETCH_SESSION_TOPIC_ID_ERROR", "INELIGIBLE_REPLICA",
            "NEW_LEADER_ELECTED", "OFFSET_MOVED_TO_TIERED_STORAGE", "FENCED_MEMBER_EPOCH", "UNRELEASED_INSTANCE_ID",
            "UNSUPPORTED_ASSIGNOR", "STALE_MEMBER_EPOCH", "MISMATCHED_ENDPOINT_TYPE", "UNSUPPORTED_ENDPOINT_TYPE",
            "UNKNOWN_CONTROLLER_ID", "UNKNOWN_SUBSCRIPTION_ID", "TELEMETRY_TOO_LARGE", "INVALID_REGISTRATION",
            "TRANSACTION_ABORTABLE", "INVALID_RECORD_STATE", "SHARE_SESSION_NOT_FOUND", "INVALID_SHARE_SESSION_EPOCH",
            "FENCED_STATE_EPOCH", "INVALID_VOTER_KEY", "DUPLICATE_VOTER", "VOTER_NOT_FOUND",
            "INVALID_REGULAR_EXPRESSION", "REBOOTSTRAP_REQUIRED", "STREAMS_INVALID_TOPOLOGY", "STREAMS_INVALID_TOPOLOGY_EPOCH",
            "STREAMS_TOPOLOGY_FENCED", "SHARE_SESSION_LIMIT_REACHED", "GROUP_DELETION_FAILED", "STREAMS_TOPOLOGY_DESCRIPTION_UPDATE_FAILED",
            "CONTROLLER_ID_NOT_REGISTERED",
        };


        /// <summary>librdkafka local error names by code (<c>RD_KAFKA_RESP_ERR__*</c>, the enum name after <c>RD_KAFKA_RESP_ERR</c>).</summary>
        private static readonly Dictionary<int, string> LocalNames = new()
        {
            [-137] = "_DESTROY_BROKER",
            [-138] = "_INVALID_DIFFERENT_RECORD",
            [-139] = "_LOG_TRUNCATION",
            [-140] = "_AUTO_OFFSET_RESET",
            [-141] = "_NOOP",
            [-142] = "_ASSIGNMENT_LOST",
            [-143] = "_APPLICATION",
            [-144] = "_FENCED",
            [-145] = "_NOT_CONFIGURED",
            [-146] = "_UNKNOWN_BROKER",
            [-147] = "_MAX_POLL_EXCEEDED",
            [-148] = "_GAPLESS_GUARANTEE",
            [-149] = "_INCONSISTENT",
            [-150] = "_FATAL",
            [-151] = "_PURGE_INFLIGHT",
            [-152] = "_PURGE_QUEUE",
            [-153] = "_RETRY",
            [-154] = "_INVALID_TYPE",
            [-155] = "_UNDERFLOW",
            [-156] = "_NOENT",
            [-157] = "_READ_ONLY",
            [-158] = "_PARTIAL",
            [-159] = "_VALUE_DESERIALIZATION",
            [-160] = "_KEY_DESERIALIZATION",
            [-161] = "_VALUE_SERIALIZATION",
            [-162] = "_KEY_SERIALIZATION",
            [-163] = "_INTR",
            [-164] = "_WAIT_CACHE",
            [-165] = "_UNSUPPORTED_FEATURE",
            [-166] = "_TIMED_OUT_QUEUE",
            [-167] = "_OUTDATED",
            [-168] = "_NO_OFFSET",
            [-169] = "_AUTHENTICATION",
            [-170] = "_NOT_IMPLEMENTED",
            [-171] = "_UNKNOWN_PROTOCOL",
            [-172] = "_STATE",
            [-173] = "_CONFLICT",
            [-174] = "_REVOKE_PARTITIONS",
            [-175] = "_ASSIGN_PARTITIONS",
            [-176] = "_EXISTING_SUBSCRIPTION",
            [-177] = "_PREV_IN_PROGRESS",
            [-178] = "_IN_PROGRESS",
            [-179] = "_UNKNOWN_GROUP",
            [-180] = "_WAIT_COORD",
            [-181] = "_SSL",
            [-182] = "_NODE_UPDATE",
            [-183] = "_ISR_INSUFF",
            [-184] = "_QUEUE_FULL",
            [-185] = "_TIMED_OUT",
            [-186] = "_INVALID_ARG",
            [-187] = "_ALL_BROKERS_DOWN",
            [-188] = "_UNKNOWN_TOPIC",
            [-189] = "_FS",
            [-190] = "_UNKNOWN_PARTITION",
            [-191] = "_PARTITION_EOF",
            [-192] = "_MSG_TIMED_OUT",
            [-193] = "_RESOLVE",
            [-194] = "_CRIT_SYS_RESOURCE",
            [-195] = "_TRANSPORT",
            [-196] = "_FAIL",
            [-197] = "_DESTROY",
            [-198] = "_BAD_COMPRESSION",
            [-199] = "_BAD_MSG",
        };
    }
}
