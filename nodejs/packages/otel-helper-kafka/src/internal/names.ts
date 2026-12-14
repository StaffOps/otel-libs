/**
 * The keys, values and pure rules of the package (specs/messaging-instrumentation
 * MQ2-MQ4, MQ11, MQ15; design MQ-D4, MQ-D6, MQ-D11, MQ-D15): semantic
 * conventions v1.45 constants kept local (MQ-D4: no semconv library version is
 * needed), the configured broker address, the Kafka protocol error names, the
 * message key rule. Nothing here touches OpenTelemetry state.
 */

/** semconv v1.45 keys (MQ-D4: v1.45 only, whatever `OTEL_SEMCONV_STABILITY_OPT_IN` holds). */
export const SYSTEM_NAME = 'messaging.system.name';
export const OPERATION_NAME = 'messaging.operation.name';
export const OPERATION_TYPE = 'messaging.operation.type';
export const DESTINATION_NAME = 'messaging.destination.name';
export const DESTINATION_TEMPLATE = 'messaging.destination.template';
export const PARTITION_ID = 'messaging.destination.partition.id';
export const CONSUMER_GROUP = 'messaging.consumer.group.name';
export const CLIENT_ID = 'messaging.client.id';
export const BATCH_COUNT = 'messaging.batch.message_count';
export const KAFKA_OFFSET = 'kafka.offset';
export const KAFKA_TOMBSTONE = 'kafka.message.tombstone';
export const KAFKA_KEY = 'kafka.message.key';
export const SERVER_ADDRESS = 'server.address';
export const SERVER_PORT = 'server.port';
export const ERROR_TYPE = 'error.type';

/** The four messaging metrics (MQ10, design MQ-D14). */
export const OPERATION_DURATION = 'messaging.client.operation.duration';
export const SENT_MESSAGES = 'messaging.client.sent.messages';
export const CONSUMED_MESSAGES = 'messaging.client.consumed.messages';
export const PROCESS_DURATION = 'messaging.process.duration';

/** semconv advisory buckets of the two duration histograms (SC45/messaging-metrics.md, MQ-D14). */
export const BUCKETS: readonly number[] = Object.freeze([0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]);

export const SYSTEM = 'kafka';
export const OP_SEND = 'send';
export const OP_PROCESS = 'process';
export const OTHER = '_OTHER';

/** The instrumentation scope of every span, metric and record (MQ16, design MQ-D16): the same string in the four languages. */
export const KAFKA_SCOPE = 'StaffOps.OtelHelper.Kafka';

/** kafkajs's default port of a broker given without one. */
export const DEFAULT_PORT = 9092;

/** Longest `kafka.message.key`, in Unicode code points (MQ15). */
export const MAX_KEY_CODE_POINTS = 256;

/**
 * Apache Kafka protocol error names by code (design MQ-D11 item 2): franz-go's
 * `kerr` names at FRANZ v1.22.4 (codes 1-136, `NOT_LEADER_FOR_PARTITION` for
 * 6), the table Go and Python use, so `error.type` is the same value in every
 * language. kafkajs's own `type` strings mostly agree; the table decides.
 */
export const PROTOCOL_NAMES: readonly string[] = Object.freeze((
  'NONE OFFSET_OUT_OF_RANGE CORRUPT_MESSAGE UNKNOWN_TOPIC_OR_PARTITION INVALID_FETCH_SIZE LEADER_NOT_AVAILABLE '
  + 'NOT_LEADER_FOR_PARTITION REQUEST_TIMED_OUT BROKER_NOT_AVAILABLE REPLICA_NOT_AVAILABLE MESSAGE_TOO_LARGE '
  + 'STALE_CONTROLLER_EPOCH OFFSET_METADATA_TOO_LARGE NETWORK_EXCEPTION COORDINATOR_LOAD_IN_PROGRESS '
  + 'COORDINATOR_NOT_AVAILABLE NOT_COORDINATOR INVALID_TOPIC_EXCEPTION RECORD_LIST_TOO_LARGE NOT_ENOUGH_REPLICAS '
  + 'NOT_ENOUGH_REPLICAS_AFTER_APPEND INVALID_REQUIRED_ACKS ILLEGAL_GENERATION INCONSISTENT_GROUP_PROTOCOL '
  + 'INVALID_GROUP_ID UNKNOWN_MEMBER_ID INVALID_SESSION_TIMEOUT REBALANCE_IN_PROGRESS INVALID_COMMIT_OFFSET_SIZE '
  + 'TOPIC_AUTHORIZATION_FAILED GROUP_AUTHORIZATION_FAILED CLUSTER_AUTHORIZATION_FAILED INVALID_TIMESTAMP '
  + 'UNSUPPORTED_SASL_MECHANISM ILLEGAL_SASL_STATE UNSUPPORTED_VERSION TOPIC_ALREADY_EXISTS INVALID_PARTITIONS '
  + 'INVALID_REPLICATION_FACTOR INVALID_REPLICA_ASSIGNMENT INVALID_CONFIG NOT_CONTROLLER INVALID_REQUEST '
  + 'UNSUPPORTED_FOR_MESSAGE_FORMAT POLICY_VIOLATION OUT_OF_ORDER_SEQUENCE_NUMBER DUPLICATE_SEQUENCE_NUMBER '
  + 'INVALID_PRODUCER_EPOCH INVALID_TXN_STATE INVALID_PRODUCER_ID_MAPPING INVALID_TRANSACTION_TIMEOUT '
  + 'CONCURRENT_TRANSACTIONS TRANSACTION_COORDINATOR_FENCED TRANSACTIONAL_ID_AUTHORIZATION_FAILED SECURITY_DISABLED '
  + 'OPERATION_NOT_ATTEMPTED KAFKA_STORAGE_ERROR LOG_DIR_NOT_FOUND SASL_AUTHENTICATION_FAILED UNKNOWN_PRODUCER_ID '
  + 'REASSIGNMENT_IN_PROGRESS DELEGATION_TOKEN_AUTH_DISABLED DELEGATION_TOKEN_NOT_FOUND '
  + 'DELEGATION_TOKEN_OWNER_MISMATCH DELEGATION_TOKEN_REQUEST_NOT_ALLOWED DELEGATION_TOKEN_AUTHORIZATION_FAILED '
  + 'DELEGATION_TOKEN_EXPIRED INVALID_PRINCIPAL_TYPE NON_EMPTY_GROUP GROUP_ID_NOT_FOUND FETCH_SESSION_ID_NOT_FOUND '
  + 'INVALID_FETCH_SESSION_EPOCH LISTENER_NOT_FOUND TOPIC_DELETION_DISABLED FENCED_LEADER_EPOCH '
  + 'UNKNOWN_LEADER_EPOCH UNSUPPORTED_COMPRESSION_TYPE STALE_BROKER_EPOCH OFFSET_NOT_AVAILABLE MEMBER_ID_REQUIRED '
  + 'PREFERRED_LEADER_NOT_AVAILABLE GROUP_MAX_SIZE_REACHED FENCED_INSTANCE_ID ELIGIBLE_LEADERS_NOT_AVAILABLE '
  + 'ELECTION_NOT_NEEDED NO_REASSIGNMENT_IN_PROGRESS GROUP_SUBSCRIBED_TO_TOPIC INVALID_RECORD '
  + 'UNSTABLE_OFFSET_COMMIT THROTTLING_QUOTA_EXCEEDED PRODUCER_FENCED RESOURCE_NOT_FOUND DUPLICATE_RESOURCE '
  + 'UNACCEPTABLE_CREDENTIAL INCONSISTENT_VOTER_SET INVALID_UPDATE_VERSION FEATURE_UPDATE_FAILED '
  + 'PRINCIPAL_DESERIALIZATION_FAILURE SNAPSHOT_NOT_FOUND POSITION_OUT_OF_RANGE UNKNOWN_TOPIC_ID '
  + 'DUPLICATE_BROKER_REGISTRATION BROKER_ID_NOT_REGISTERED INCONSISTENT_TOPIC_ID INCONSISTENT_CLUSTER_ID '
  + 'TRANSACTIONAL_ID_NOT_FOUND FETCH_SESSION_TOPIC_ID_ERROR INELIGIBLE_REPLICA NEW_LEADER_ELECTED '
  + 'OFFSET_MOVED_TO_TIERED_STORAGE FENCED_MEMBER_EPOCH UNRELEASED_INSTANCE_ID UNSUPPORTED_ASSIGNOR '
  + 'STALE_MEMBER_EPOCH MISMATCHED_ENDPOINT_TYPE UNSUPPORTED_ENDPOINT_TYPE UNKNOWN_CONTROLLER_ID '
  + 'UNKNOWN_SUBSCRIPTION_ID TELEMETRY_TOO_LARGE INVALID_REGISTRATION TRANSACTION_ABORTABLE INVALID_RECORD_STATE '
  + 'SHARE_SESSION_NOT_FOUND INVALID_SHARE_SESSION_EPOCH FENCED_STATE_EPOCH INVALID_VOTER_KEY DUPLICATE_VOTER '
  + 'VOTER_NOT_FOUND INVALID_REGULAR_EXPRESSION REBOOTSTRAP_REQUIRED STREAMS_INVALID_TOPOLOGY '
  + 'STREAMS_INVALID_TOPOLOGY_EPOCH STREAMS_TOPOLOGY_FENCED SHARE_SESSION_LIMIT_REACHED GROUP_DELETION_FAILED '
  + 'STREAMS_TOPOLOGY_DESCRIPTION_UPDATE_FAILED CONTROLLER_ID_NOT_REGISTERED'
).split(' '));

/** The protocol's code -1. */
export const UNKNOWN_SERVER_ERROR = 'UNKNOWN_SERVER_ERROR';

/** How deep the `.cause` chain of a send error is walked. */
const MAX_CAUSE_DEPTH = 8;

/** `value[key]` when `value` is an object or a function, else undefined; a throwing getter gives undefined. */
export function read(value: unknown, key: PropertyKey): unknown {
  if ((typeof value !== 'object' && typeof value !== 'function') || value === null) return undefined;
  try {
    return (value as Record<PropertyKey, unknown>)[key];
  } catch {
    return undefined;
  }
}

/** `read(value, key)` when it is a non-empty string, else undefined. */
export function readText(value: unknown, key: PropertyKey): string | undefined {
  const text = read(value, key);
  return typeof text === 'string' && text !== '' ? text : undefined;
}

/** A configured broker address: `server.address` and `server.port` (MQ-D6). */
export interface Address {
  readonly host: string;
  readonly port: number;
}

/** A port as kafkajs takes it: decimal digits, 1 to 65535. */
function validPort(text: string): number | undefined {
  if (!/^[0-9]{1,5}$/.test(text)) return undefined;
  const port = Number(text);
  return port >= 1 && port <= 65535 ? port : undefined;
}

/**
 * The host and port of one broker string (`host:port`, `host` = port 9092,
 * `[v6]:port`, `[v6]`, a bare IPv6 literal = port 9092). Anything up to a last
 * `@` is dropped, so user information never becomes `server.address` (MQ18).
 * Undefined for anything else.
 */
export function parseBroker(broker: unknown): Address | undefined {
  if (typeof broker !== 'string') return undefined;
  let text = broker.trim();
  const at = text.lastIndexOf('@');
  if (at >= 0) text = text.slice(at + 1);
  if (text === '' || /\s/.test(text) || text.includes('/')) return undefined;
  if (text.startsWith('[')) {
    const end = text.indexOf(']');
    if (end <= 1) return undefined;
    const host = text.slice(1, end);
    const rest = text.slice(end + 1);
    if (rest === '') return { host, port: DEFAULT_PORT };
    if (!rest.startsWith(':')) return undefined;
    const port = validPort(rest.slice(1));
    return port === undefined ? undefined : { host, port };
  }
  const colons = text.split(':').length - 1;
  if (colons === 0) return { host: text, port: DEFAULT_PORT };
  if (colons > 1) return { host: text, port: DEFAULT_PORT }; // an IPv6 literal without brackets
  const [host = '', portText = ''] = text.split(':');
  const port = validPort(portText);
  return host === '' || port === undefined ? undefined : { host, port };
}

/**
 * The configured address of a kafkajs client (MQ-D6): its first broker when
 * `brokers` is a list; a function (kafkajs `BrokersFunction`) gives none.
 */
export function configuredAddress(brokers: unknown): Address | undefined {
  if (!Array.isArray(brokers) || brokers.length === 0) return undefined;
  return parseBroker((brokers as unknown[])[0]);
}

// ignoreBOM: a leading U+FEFF is part of the key, not stripped (MX14 L2; Go, Python and .NET keep it).
const UTF8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });
// A lone surrogate is not valid UTF-8 (the string form of the MQ15 rule).
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;

/**
 * `kafka.message.key` of a key (MQ15): its first 256 code points when it is a
 * string or bytes that decode as valid UTF-8; undefined for a null key, a
 * non-UTF-8 key or any other type.
 */
export function messageKey(key: unknown): string | undefined {
  let text: string;
  if (typeof key === 'string') {
    text = key;
  } else if (key instanceof Uint8Array) {
    try {
      text = UTF8.decode(key);
    } catch {
      return undefined;
    }
  } else {
    return undefined;
  }
  if (LONE_SURROGATE.test(text)) return undefined;
  const points = Array.from(text);
  return points.length > MAX_KEY_CODE_POINTS ? points.slice(0, MAX_KEY_CODE_POINTS).join('') : text;
}

/** The name of a protocol code: the table, `UNKNOWN_SERVER_ERROR` for -1, else `_OTHER` (code 0 included). */
export function protocolName(code: number): string {
  if (code > 0 && code < PROTOCOL_NAMES.length) return PROTOCOL_NAMES[code] ?? OTHER;
  return code === -1 ? UNKNOWN_SERVER_ERROR : OTHER;
}

/** A kafkajs protocol error (`KafkaJSProtocolError` and its subclasses): an integer `code` and a string `type`. */
function protocolCode(error: unknown): number | undefined {
  const code = read(error, 'code');
  return typeof code === 'number' && Number.isInteger(code) && typeof read(error, 'type') === 'string' ? code : undefined;
}

/**
 * The protocol code of the first kafkajs protocol error in `error` or its
 * `.cause` chain, else undefined. A non-retriable broker code (10) rejects with
 * the protocol error itself (`bail`, KJS/src/producer/sendMessages.js); the
 * retrier's own paths wrap it in `KafkaJSNonRetriableError` /
 * `KafkaJSNumberOfRetriesExceeded` with a `cause` (KJS/src/retry/index.js).
 */
export function causeCode(error: unknown): number | undefined {
  const seen = new Set<unknown>();
  let current = error;
  for (let depth = 0; depth < MAX_CAUSE_DEPTH && current !== undefined && current !== null && !seen.has(current); depth += 1) {
    seen.add(current);
    const code = protocolCode(current);
    if (code !== undefined) return code;
    current = read(current, 'cause');
  }
  return undefined;
}

/** The span name `{operation} {destination}`, or the operation alone without a destination (MQ-D6). */
export function spanName(operation: string, destination: string | undefined): string {
  return destination === undefined ? operation : `${operation} ${destination}`;
}
