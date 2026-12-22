/**
 * What `@staffops/otel-helper-aws` records on top of, or instead of, what
 * `@opentelemetry/instrumentation-aws-sdk` records (design D-JS14 rows of
 * 2026-11-03).
 */
import { SpanKind, type Attributes } from '@opentelemetry/api';
import { optInMode } from '@staffops/otel-helper/internal/db';

/**
 * Never recorded: the DynamoDB `ItemCollectionMetrics` response field holds
 * `ItemCollectionKey`, the partition-key value of the written item (data,
 * not a measurement).
 */
export const DROPPED_ATTRIBUTES: ReadonlySet<string> = new Set(['aws.dynamodb.item_collection_metrics']);

/**
 * Semconv keys copied from the contrib's own (the contrib writes
 * `aws.request.id`, `aws.request.extended_id` and `cloud.region`; semconv,
 * Go `otelaws` and Python botocore write `aws.request_id`, Go also
 * `aws.region`; semconv names the S3 host id `aws.extended_request_id`).
 * Both keys are kept.
 */
export const ALIASES: Readonly<Record<string, string>> = Object.freeze({
  'aws.request.id': 'aws.request_id',
  'aws.request.extended_id': 'aws.extended_request_id',
  'cloud.region': 'aws.region',
});

/**
 * Contrib `db.system.name` values → the semconv v1.45 registry values
 * (`registry/attributes/db.md`: `aws.dynamodb`; instrumentation-aws-sdk 0.79
 * writes `dynamodb`, `services/dynamodb.cjs:16`, `semconv.cjs:402`). Contract
 * D1 "AWS service attribute values", A30; the legacy `db.system` stays
 * `dynamodb` (core `LEGACY_DB_SYSTEM`).
 */
export const DB_SYSTEM_NAMES: Readonly<Record<string, string>> = Object.freeze({ dynamodb: 'aws.dynamodb' });

/**
 * The RPC generation of AWS spans (contract D1 "AWS RPC keys", ruled
 * 2026-11-06, A30): `legacy` (default; the contrib's `rpc.system`,
 * `rpc.service`, `rpc.method=<Operation>`), `rpc` (`rpc.system.name`,
 * `rpc.method=<Service>/<Operation>`) or `rpc/dup` (both; `rpc.method` holds
 * the current value, `rpc.service` keeps the service). `rpc/dup` wins over
 * `rpc` (semconv `rpc-spans.md`); tokens trimmed (contract set) and
 * ASCII-folded, as the database tokens. The same rule in Go and Python.
 */
export type RpcMode = 'legacy' | 'rpc' | 'rpc/dup';

export function rpcModeFrom(value: string | undefined): RpcMode {
  return ({ default: 'legacy', current: 'rpc', both: 'rpc/dup' } as const)[optInMode('rpc', value)];
}

let mode: RpcMode | undefined;
let olderMessaging: boolean | undefined;
/** {@link rpcModeFrom} of `OTEL_SEMCONV_STABILITY_OPT_IN`, read once per process (as `legacyKeysMode`). */
export function rpcMode(): RpcMode {
  mode ??= rpcModeFrom(process.env.OTEL_SEMCONV_STABILITY_OPT_IN);
  return mode;
}
/**
 * Whether the older `messaging.system` is written next to `messaging.system.name`
 * (specs/semconv-v1.45 SV3, SV-D4): unless `OTEL_SEMCONV_STABILITY_OPT_IN`
 * holds `messaging` without `messaging/dup`. Read once per process.
 */
export function olderMessagingKeys(): boolean {
  olderMessaging ??= optInMode('messaging', process.env.OTEL_SEMCONV_STABILITY_OPT_IN) !== 'current';
  return olderMessaging;
}
/** Test seam: forget the cached modes. */
export function resetRpcModeForTests(): void {
  mode = undefined;
  olderMessaging = undefined;
}

/**
 * A messaging system as any contrib version may write it (`aws_sqs` today, the
 * v1.45 `aws.sqs` later) → the v1.45 `messaging.system.name` and the v1.43
 * `messaging.system` (the maps of Go and Python).
 */
const MESSAGING_SYSTEMS: Readonly<Record<string, readonly [name: string, older: string]>> = Object.freeze({
  'aws.sqs': ['aws.sqs', 'aws_sqs'],
  aws_sqs: ['aws.sqs', 'aws_sqs'],
  'aws.sns': ['aws.sns', 'aws.sns'],
  aws_sns: ['aws.sns', 'aws.sns'],
});
const SYSTEM_NAME = 'messaging.system.name';
const OLDER_SYSTEM = 'messaging.system';
/**
 * Keys from before semconv v1.43 that the contrib writes on SNS `Publish`:
 * gone in every mode, as in Python (owner, 2026-12-08). The destination is
 * `messaging.destination.name`; the kind has no v1.45 key.
 */
const OLDER_DESTINATION = 'messaging.destination';
const DESTINATION = 'messaging.destination.name';
const REPLACED_KEYS = [OLDER_DESTINATION, 'messaging.destination_kind'] as const;
/** An SNS topic name with a letter or underscore: what the older destination key holds for a topic, never a phone number. */
const TOPIC_NAME = /^(?=.*[A-Za-z_])[A-Za-z0-9_-]{1,256}(\.fifo)?$/;

/** Whether a span with these attributes is an SNS call: the messaging system (either key) or the RPC keys of any mode. */
function isSns(attributes: Attributes): boolean {
  const method = attributes['rpc.method'];
  return messagingSystem(attributes)?.[0] === 'aws.sns' || attributes['rpc.service'] === 'SNS' || (typeof method === 'string' && method.startsWith('SNS/'));
}

/** The destination of an SNS call from the older key alone: `unknown`, an ARN or a topic name; anything else may be a phone number. */
function snsDestination(older: Attributes[string]): Attributes[string] {
  return typeof older === 'string' && (older === 'unknown' || older.startsWith('arn:') || TOPIC_NAME.test(older)) ? older : REDACTED_PHONE;
}

/** The SQS or SNS entry of {@link MESSAGING_SYSTEMS} in `attributes`, from either key. */
function messagingSystem(attributes: Attributes): readonly [string, string] | undefined {
  for (const key of [SYSTEM_NAME, OLDER_SYSTEM]) {
    const value = attributes[key];
    if (typeof value === 'string' && Object.hasOwn(MESSAGING_SYSTEMS, value)) return MESSAGING_SYSTEMS[value];
  }
  return undefined;
}

/** `<Service>` and `<Operation>` of an AWS SDK call span's start attributes (the contrib's legacy keys), if any. */
function awsCall(attributes: Attributes | undefined): readonly [string, string] | undefined {
  if (attributes?.['rpc.system'] !== 'aws-api') return undefined;
  const service = attributes['rpc.service'];
  const method = attributes['rpc.method'];
  return typeof service === 'string' && typeof method === 'string' && !method.includes('/') ? [service, method] : undefined;
}

const isGenAi = (attributes: Attributes): boolean => Object.keys(attributes).some((k) => k.startsWith('gen_ai.'));

/**
 * The span name of an AWS SDK call (contract D1 "AWS service attribute
 * values", ruled 2026-11-06, owner Q3 (b)): `<Service>.<Operation>` (semconv
 * `aws-sdk.md` `span.aws.client`), as Go and Python — the contrib names SQS
 * `<queue> send` / `<queue> receive`, SNS `<topic> send` and Lambda
 * `<function> Invoke`. Bedrock spans (`gen_ai.*`) keep their GenAI name.
 */
export function awsSpanName(requested: string, attributes: Attributes | undefined): string {
  if (attributes === undefined) return requested;
  const call = awsCall(attributes);
  return call === undefined || isGenAi(attributes) ? requested : `${call[0]}.${call[1]}`;
}

/**
 * The span kind of an AWS SDK call (contract D1 "AWS service attribute
 * values", owner amendment 2026-11-08): PRODUCER on SQS/SNS send and publish,
 * CONSUMER on SQS receive (what the contrib does, so a worker entered only by
 * polling keeps its inbound service-graph edge), CLIENT on every other call.
 */
const MESSAGING_KINDS: Readonly<Record<string, SpanKind>> = Object.freeze({
  'SQS.SendMessage': SpanKind.PRODUCER,
  'SQS.SendMessageBatch': SpanKind.PRODUCER,
  'SQS.ReceiveMessage': SpanKind.CONSUMER,
  'SNS.Publish': SpanKind.PRODUCER,
  'SNS.PublishBatch': SpanKind.PRODUCER,
});

export function awsSpanKind(requested: SpanKind | undefined, attributes: Attributes | undefined): SpanKind | undefined {
  const call = awsCall(attributes);
  return call === undefined ? requested : (MESSAGING_KINDS[`${call[0]}.${call[1]}`] ?? SpanKind.CLIENT);
}

/** The SNS destination of a `Publish` to a phone number, as Python botocore writes it (the number is PII). */
export const REDACTED_PHONE = 'phone_number:**';

/**
 * The attributes actually recorded, from those the contrib passes at span
 * start or to `setAttribute`/`setAttributes` (core `internal/db`
 * `sanitizeAttributes`). Idempotent, except for a topic name mapped from
 * `messaging.destination` alone, which a second pass would take for a phone
 * number; the core applies it once. Returns `attributes` itself when nothing changes.
 *
 * - {@link DROPPED_ATTRIBUTES} are removed;
 * - each {@link ALIASES} key with a value gets its semconv twin (unless set);
 * - `db.system.name` is mapped by {@link DB_SYSTEM_NAMES} (A30);
 * - an SQS or SNS span gets `messaging.system.name` (`aws.sqs`, `aws.sns`), and
 *   SQS the queue URL as `aws.sqs.queue.url` (the contrib writes it as
 *   `url.full` only); the older `messaging.system` stays unless {@link olderMessagingKeys} says no;
 * - {@link REPLACED_KEYS} are removed; `messaging.destination` gives
 *   `messaging.destination.name` only where there is none, in the batch or in
 *   `present` (the attributes already on the span);
 * - an SNS span whose `messaging.destination.name` is neither an ARN nor
 *   `unknown` is a `Publish` to a phone number (the contrib writes
 *   `TopicArn || TargetArn || PhoneNumber || 'unknown'`): it becomes
 *   {@link REDACTED_PHONE}. {@link isSns} reads the batch and `present`, so the
 *   order of the writes does not matter; the contrib's SNS extension sets all of
 *   them in the span-start attributes (instrumentation-aws-sdk 0.79 `services/sns`).
 */
export function sanitizeAttributes(attributes: Attributes, present: Attributes = {}): Attributes {
  let out: Attributes | undefined = Object.keys(attributes).some((key) => DROPPED_ATTRIBUTES.has(key))
    ? Object.fromEntries(Object.entries(attributes).filter(([key]) => !DROPPED_ATTRIBUTES.has(key)))
    : undefined;
  const copy = (): Attributes => (out ??= { ...attributes });
  const set = (key: string, value: string): void => {
    if (attributes[key] !== value) copy()[key] = value;
  };
  for (const [from, to] of Object.entries(ALIASES)) {
    const value = attributes[from];
    if (value !== undefined && attributes[to] === undefined) copy()[to] = value;
  }
  const call = awsCall(attributes);
  const messaging = messagingSystem(attributes);
  if (messaging !== undefined) {
    set(SYSTEM_NAME, messaging[0]);
    const queueUrl = attributes['url.full'];
    if (messaging[0] === 'aws.sqs' && typeof queueUrl === 'string' && (attributes['aws.sqs.queue.url'] ?? present['aws.sqs.queue.url']) === undefined) set('aws.sqs.queue.url', queueUrl);
    if (olderMessagingKeys()) set(OLDER_SYSTEM, messaging[1]);
    else if (OLDER_SYSTEM in attributes) Reflect.deleteProperty(copy(), OLDER_SYSTEM);
  }
  if (call !== undefined) {
    // SNS and SQS: messaging.operation.name is the AWS operation (semconv Required; A30; Go maps otelaws's publish_input).
    if (messaging !== undefined && attributes['messaging.operation.name'] === undefined) copy()['messaging.operation.name'] = call[1];
    const rpc = rpcMode();
    if (rpc !== 'legacy') {
      copy()['rpc.system.name'] = 'aws-api';
      copy()['rpc.method'] = `${call[0]}/${call[1]}`;
      if (rpc === 'rpc') {
        delete copy()['rpc.system'];
        delete copy()['rpc.service'];
      }
    }
  }
  const system = attributes['db.system.name'];
  if (typeof system === 'string' && DB_SYSTEM_NAMES[system] !== undefined) copy()['db.system.name'] = DB_SYSTEM_NAMES[system];
  const older = attributes[OLDER_DESTINATION];
  for (const key of REPLACED_KEYS) if (key in attributes) Reflect.deleteProperty(copy(), key);
  const destination = attributes[DESTINATION];
  const sns = isSns(attributes) || isSns(present);
  if (destination === undefined) {
    if (older !== undefined && present[DESTINATION] === undefined) copy()[DESTINATION] = sns ? snsDestination(older) : older;
  } else if (sns && typeof destination === 'string' && destination !== 'unknown' && destination !== REDACTED_PHONE && !destination.startsWith('arn:')) {
    copy()[DESTINATION] = REDACTED_PHONE;
  }
  return out ?? attributes;
}

/**
 * AWS error codes are a bounded set of PascalCase identifiers (`NoSuchKey`,
 * `AccessDenied`, `ThrottlingException`); anything else — a dotted query
 * code, a lower-case or over-long value — is not taken.
 */
export const AWS_ERROR_CODE = /^[A-Z][A-Za-z0-9]{1,63}$/;

/**
 * Body-less errors (S3 `HeadObject`): status code → the modeled name, Go's
 * `http.StatusText` with the spaces removed (Go 1.26) — the same fixed table
 * in Python.
 */
export const STATUS_CODES: Readonly<Record<string, string>> = Object.freeze({
   400: 'BadRequest', 401: 'Unauthorized', 402: 'PaymentRequired', 403: 'Forbidden', 404: 'NotFound', 405: 'MethodNotAllowed', 406: 'NotAcceptable',
   407: 'ProxyAuthenticationRequired', 408: 'RequestTimeout', 409: 'Conflict', 410: 'Gone', 411: 'LengthRequired', 412: 'PreconditionFailed',
   413: 'RequestEntityTooLarge', 414: 'RequestURITooLong', 415: 'UnsupportedMediaType', 416: 'RequestedRangeNotSatisfiable', 417: 'ExpectationFailed',
   421: 'MisdirectedRequest', 422: 'UnprocessableEntity', 423: 'Locked', 424: 'FailedDependency', 425: 'TooEarly', 426: 'UpgradeRequired',
   428: 'PreconditionRequired', 429: 'TooManyRequests', 431: 'RequestHeaderFieldsTooLarge', 451: 'UnavailableForLegalReasons',
   500: 'InternalServerError', 501: 'NotImplemented', 502: 'BadGateway', 503: 'ServiceUnavailable', 504: 'GatewayTimeout',
   505: 'HTTPVersionNotSupported', 506: 'VariantAlsoNegotiates', 507: 'InsufficientStorage', 508: 'LoopDetected', 510: 'NotExtended',
   511: 'NetworkAuthenticationRequired',
});

/**
 * The `error.type` of a failed call: the SDK error's `name` (an AWS service
 * exception's name is its error code), else its `Code`, when it matches
 * {@link AWS_ERROR_CODE}; a generic `Error` (a transport failure) gives its
 * Node `code` (`ECONNREFUSED`) when that matches, else `Error`; a body-less
 * service error (`name` `Unknown`, or an all-digit name) gives the
 * {@link STATUS_CODES} name of its HTTP status; otherwise `_OTHER` (semconv
 * fallback).
 */
export function awsErrorType(err: unknown): string {
  if (typeof err === 'object' && err !== null) {
    // A body-less service error (S3 HEAD 403/503): the SDK names it `Unknown`;
    // its HTTP status, through the shared table, is the modeled name.
    if ((err as { name?: unknown }).name === 'Unknown') {
      const status: unknown = (err as { $metadata?: { httpStatusCode?: unknown } }).$metadata?.httpStatusCode;
      const named = typeof status === 'number' ? STATUS_CODES[String(status)] : undefined;
      if (named !== undefined) return named;
    }
    // A generic `Error` (a transport failure) is named by its Node `code` first (ECONNREFUSED).
    const keys = (err as { name?: unknown }).name === 'Error' ? (['code', 'name'] as const) : (['name', 'Code'] as const);
    for (const key of keys) {
      const value: unknown = (err as Record<string, unknown>)[key];
      if (typeof value !== 'string') continue;
      // A body-less error is named by its status code (`403`): the table's name.
      const named = /^[0-9]+$/.test(value) ? STATUS_CODES[value] : value;
      if (named !== undefined && AWS_ERROR_CODE.test(named)) return named;
    }
  }
  return '_OTHER';
}

/** The request id of a failed call (`$metadata.requestId`, which the contrib does not read on errors), if any. */
export function errorRequestId(err: unknown): string | undefined {
  if (typeof err !== 'object' || err === null) return undefined;
  const metadata: unknown = (err as { $metadata?: unknown }).$metadata;
  const id: unknown = typeof metadata === 'object' && metadata !== null ? (metadata as { requestId?: unknown }).requestId : undefined;
  return typeof id === 'string' && id !== '' ? id : undefined;
}
