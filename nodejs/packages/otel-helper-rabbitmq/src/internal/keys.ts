/**
 * Keys, names and values of the package (specs/messaging-instrumentation):
 * semantic conventions v1.45.0 as local constants (design MQ-D4: no older key
 * generation in any `OTEL_SEMCONV_STABILITY_OPT_IN` mode), the helper's own
 * settlement and gauge keys (MQ13, MQ14) and the instruments of MQ10.
 * The same strings as Go `go/ext/otelrabbitmq/keys.go` and Python
 * `staffops_otel_helper/ext/rabbitmq.py`.
 */

/** Package name: the prefix of its diagnostics lines and the instrumentation name. */
export const NAME = '@staffops/otel-helper-rabbitmq';
/** Instrumentation scope of every span, metric and record (MQ16, design MQ-D16). */
export const RABBITMQ_SCOPE = 'StaffOps.OtelHelper.RabbitMQ';
/** Schema URL of the tracer and the meter (MQ3, design MQ-D4). */
export const SCHEMA_URL = 'https://opentelemetry.io/schemas/1.45.0';

export const K_SYSTEM = 'messaging.system.name';
export const K_OPERATION_NAME = 'messaging.operation.name';
export const K_OPERATION_TYPE = 'messaging.operation.type';
export const K_DESTINATION_NAME = 'messaging.destination.name';
export const K_DESTINATION_TEMPLATE = 'messaging.destination.template';
export const K_DESTINATION_ANONYMOUS = 'messaging.destination.anonymous';
export const K_DESTINATION_TEMPORARY = 'messaging.destination.temporary';
export const K_MESSAGE_ID = 'messaging.message.id';
export const K_CONVERSATION_ID = 'messaging.message.conversation_id';
export const K_ROUTING_KEY = 'rabbitmq.destination.routing_key';
export const K_DELIVERY_TAG = 'rabbitmq.message.delivery_tag';
export const K_ERROR_TYPE = 'error.type';
export const K_SERVER_ADDRESS = 'server.address';
export const K_SERVER_PORT = 'server.port';
export const K_SETTLEMENT = 'otelhelper.messaging.settlement';
export const K_REQUEUE = 'otelhelper.messaging.requeue';
export const K_GAUGE_QUEUE = 'otelhelper.rabbitmq.queue.name';
export const K_GAUGE_VHOST = 'otelhelper.rabbitmq.vhost.name';

export const M_OPERATION_DURATION = 'messaging.client.operation.duration';
export const M_SENT = 'messaging.client.sent.messages';
export const M_CONSUMED = 'messaging.client.consumed.messages';
export const M_PROCESS_DURATION = 'messaging.process.duration';
export const M_QUEUE_MESSAGES = 'otelhelper.rabbitmq.queue.messages';

/** semconv advisory buckets of the two histograms (SC45/messaging-metrics.md; design MQ-D14). */
export const BUCKETS: readonly number[] = Object.freeze([0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]);

export const SYSTEM = 'rabbitmq';
export const PUBLISH = 'publish';
export const PROCESS = 'process';
export const SEND = 'send';
export const DEFAULT_EXCHANGE = 'amq.default';
export const SERVER_NAMED = 'amq.gen-';
/** The direct reply-to pseudo-queue: a per-channel name, like a server-named queue (owner ruling 2026-12-14). */
export const REPLY_TO = 'amq.rabbitmq.reply-to';
export const BROKER_NACK = 'broker-nack';
export const CHANNEL_ERROR = 'channel-error';
export const OTHER = '_OTHER';

/** AMQP 0-9-1 reply codes -> lower-hyphen constant names (semconv style; design MQ-D11 item 2), as Go and Python. */
export const AMQP_REPLY_NAMES: ReadonlyMap<number, string> = new Map([
  [311, 'content-too-large'],
  [312, 'no-route'],
  [313, 'no-consumers'],
  [320, 'connection-forced'],
  [402, 'invalid-path'],
  [403, 'access-refused'],
  [404, 'not-found'],
  [405, 'resource-locked'],
  [406, 'precondition-failed'],
  [501, 'frame-error'],
  [502, 'syntax-error'],
  [503, 'command-invalid'],
  [504, 'channel-error'],
  [505, 'unexpected-frame'],
  [506, 'resource-error'],
  [530, 'not-allowed'],
  [540, 'not-implemented'],
  [541, 'internal-error'],
]);

/** The AMQP name of a reply code, else undefined. */
export function amqpName(code: unknown): string | undefined {
  return typeof code === 'number' ? AMQP_REPLY_NAMES.get(code) : undefined;
}

/** Outbox diagnostics reasons (MQ8; parity/README.md "Messaging cases"): the line names the reason, never a value. */
export const REASON_MISSING = 'missing traceparent';
export const REASON_MALFORMED = 'malformed traceparent';

/** Gauge failure kinds (design MQ-D13): the diagnostics lines name the queue and the kind, never credentials. */
export const KIND_MISSING_QUEUE = 'missing queue';
export const KIND_ACCESS_REFUSED = 'access refused';
export const KIND_TIMEOUT = 'timeout';
export const KIND_CONNECTION_LOST = 'connection lost';
export const KIND_READ_FAILED = 'read failed';

/** Default bound of one queue-depth collection, in milliseconds (a chosen value, not measured; design MQ-D13). */
export const DEFAULT_QUEUE_DEPTH_TIMEOUT_MS = 2000;
/** The outbox diagnostics interval per reason (MQ8, owner ruling 2026-12-12). */
export const OUTBOX_DIAG_INTERVAL_MS = 300_000;
/** Bound of the per-channel and per-connection registries (oldest leave first), as Python. */
export const REGISTRY_MAX = 1024;
