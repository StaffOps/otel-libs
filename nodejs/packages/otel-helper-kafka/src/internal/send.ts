/**
 * The send span of a kafkajs `send()` / `sendBatch()` (MQ2-MQ4, MQ6, MQ8-MQ11,
 * MQ15; design MQ-D5, MQ-D9, MQ-D11, MQ-D14, MQ-D24).
 *
 * - One PRODUCER span per call, named `send {topic}` (the template when one
 *   applies); a call over several topics is `send` without a destination. A
 *   call of several messages carries `messaging.batch.message_count` and no
 *   partition, offset, tombstone or key (a recorded difference, MQ-D5).
 * - Parent: the current context, or the stored context inside an outbox scope
 *   (with the stored baggage); links: the relay span, then the send links.
 * - Every message of the call gets the send span's context in a copy of its
 *   headers; the caller's message objects and header maps are not mutated.
 * - The span and `messaging.client.operation.duration` end when the promise
 *   settles (MQ-D24). A failure is ERROR without a description, with
 *   `error.type` = the Kafka protocol name of the kafkajs protocol error in the
 *   `.cause` chain, else the D15 type; no record (owner Q2). The caller's
 *   cancellation (`AbortError`) is not a failure.
 * - `messaging.client.sent.messages` counts every message of the call,
 *   failures included. Both points are recorded with the send span current.
 */
import { context, propagation, SpanKind, SpanStatusCode, trace, type Attributes, type Context, type Link, type Span } from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';
import { errorTypeOf, isCancellation } from '@staffops/otel-helper/internal/db';
import {
  BATCH_COUNT, causeCode, CLIENT_ID, DESTINATION_NAME, DESTINATION_TEMPLATE, ERROR_TYPE, KAFKA_KEY, KAFKA_OFFSET,
  KAFKA_TOMBSTONE, messageKey, OP_SEND, OPERATION_NAME, OPERATION_TYPE, PARTITION_ID, protocolName, read, readText,
  SERVER_ADDRESS, SERVER_PORT, spanName, SYSTEM, SYSTEM_NAME,
} from './names';
import { injectedHeaders, injection, outboxScope, sendLinks } from './propagation';
import { activeTelemetry, settings, type Binding, type Telemetry } from './state';

const NAME = '@staffops/otel-helper-kafka';

/** Any function of the client (called with its own `this` and arguments). */
export type Callable = (this: unknown, ...args: unknown[]) => unknown;

/** The destination of names and metrics (design MQ-D14): the application's template, else the topic. */
export interface Destination {
  readonly value: string | undefined;
  readonly isTemplate: boolean;
}

/** The template of `topic`, else the topic; a failing template function is reported once and the topic is used. */
export function destinationOf(topic: string | undefined): Destination {
  const template = settings.destinationTemplate;
  if (template === undefined || topic === undefined) return { value: topic, isTemplate: false };
  try {
    const value: unknown = template(topic);
    return typeof value === 'string' && value !== '' ? { value, isTemplate: true } : { value: topic, isTemplate: false };
  } catch (err) {
    reportContained('kafka:destination-template', err, `${NAME}: a Kafka destination template function failed; the topic is used`);
    return { value: topic, isTemplate: false };
  }
}

/** The destination key of a metric point: the template when one applies, else the topic. */
export function destinationAttributes(destination: Destination): Attributes {
  if (destination.value === undefined) return {};
  return { [destination.isTemplate ? DESTINATION_TEMPLATE : DESTINATION_NAME]: destination.value };
}

/** `server.address` / `server.port` of the configured address, when known. */
export function serverAttributes(binding: Binding): Attributes {
  return binding.address === undefined ? {} : { [SERVER_ADDRESS]: binding.address.host, [SERVER_PORT]: binding.address.port };
}

/** What a send span and a process span share: server, client id, tombstone, the key option (MQ4, MQ15). */
export function recordAttributes(binding: Binding, message: unknown): Attributes {
  const out: Attributes = serverAttributes(binding);
  if (binding.clientId !== undefined) out[CLIENT_ID] = binding.clientId;
  // kafkajs writes a missing value as a null one (its encoder tests `value == null`): both are tombstones (MX14 L1).
  const value = read(message, 'value');
  if (typeof message === 'object' && message !== null && (value === null || value === undefined)) out[KAFKA_TOMBSTONE] = true;
  if (settings.recordMessageKey) {
    const key = messageKey(read(message, 'key'));
    if (key !== undefined) out[KAFKA_KEY] = key;
  }
  return out;
}

/** `error.type` of a failed send (design MQ-D11 item 2). */
export function sendErrorType(error: unknown): string {
  const code = causeCode(error);
  return code === undefined ? errorTypeOf(error) : protocolName(code);
}

/** One `{ topic, messages }` group of a call. */
interface TopicMessages {
  readonly topic: string;
  readonly messages: readonly unknown[];
}

/** The topic groups of a `send()` / `sendBatch()` request, or undefined for another shape (sent untraced). */
export function topicGroups(kind: 'send' | 'sendBatch', request: unknown): TopicMessages[] | undefined {
  let groups: unknown[] = [request];
  if (kind === 'sendBatch') {
    const list = read(request, 'topicMessages');
    groups = Array.isArray(list) ? (list as unknown[]) : [];
  }
  const out: TopicMessages[] = [];
  for (const group of groups) {
    const topic = readText(group, 'topic');
    const messages = read(group, 'messages');
    if (topic === undefined || !Array.isArray(messages)) return undefined;
    out.push({ topic, messages: messages as unknown[] });
  }
  return out.length === 0 ? undefined : out;
}

/** The request with every message's headers injected (a copy of the request, its groups and its messages). */
function injectedRequest(kind: 'send' | 'sendBatch', request: unknown, inject: (message: unknown) => unknown): unknown {
  const copy = { ...(request as Record<string, unknown>) };
  if (kind === 'send') {
    copy.messages = (read(request, 'messages') as unknown[]).map(inject);
  } else {
    copy.topicMessages = (read(request, 'topicMessages') as unknown[]).map((group) => ({
      ...(group as Record<string, unknown>),
      messages: (read(group, 'messages') as unknown[]).map(inject),
    }));
  }
  return copy;
}

/** A message with headers carrying `headers` (a copy; the caller's message is not changed). */
function withHeaders(message: unknown, headers: unknown): unknown {
  if (typeof message !== 'object' || message === null) return message;
  if (headers === read(message, 'headers')) return message;
  return { ...(message as Record<string, unknown>), headers };
}

/** An open send span, ended once. */
export class Send {
  #ended = false;

  constructor(
    private readonly telemetry: Telemetry,
    readonly span: Span,
    private readonly spanContext: Context,
    private readonly started: number,
    private readonly count: number,
    private readonly single: { readonly topic: string } | undefined,
    private readonly metricAttributes: Attributes,
  ) {}

  /** Ends the span with the call's outcome and records the two send points (MQ10, MQ11). Never throws. */
  end(failed: boolean, error: unknown, result: unknown): void {
    if (this.#ended) return;
    this.#ended = true;
    try {
      const failure: Attributes = failed && !isCancellation(error) ? { [ERROR_TYPE]: sendErrorType(error) } : {};
      if (ERROR_TYPE in failure) {
        this.span.setAttributes(failure);
        this.span.setStatus({ code: SpanStatusCode.ERROR });
      } else if (!failed && this.single !== undefined) {
        this.acknowledged(this.single.topic, result);
      }
      const seconds = Math.max(0, performance.now() - this.started) / 1000;
      const attributes = { ...this.metricAttributes, ...failure };
      try {
        const instruments = this.telemetry.instruments();
        instruments?.operationDuration.record(seconds, { ...attributes, [OPERATION_TYPE]: OP_SEND }, this.spanContext);
        instruments?.sentMessages.add(this.count, attributes, this.spanContext);
      } catch (err) {
        reportContained('kafka:send-metrics', err, `${NAME}: a Kafka send point was not recorded; the send is not affected`);
      }
      this.span.end();
    } catch (err) {
      reportContained('kafka:send-end', err, `${NAME}: a Kafka send span or point was not completed; the send is not affected`);
    }
  }

  /** Partition and offset of the one message, from kafkajs's `RecordMetadata` list. */
  private acknowledged(topic: string, result: unknown): void {
    if (!Array.isArray(result)) return;
    const entry = (result as unknown[]).find((r) => read(r, 'topicName') === topic);
    const partition = read(entry, 'partition');
    if (typeof partition === 'number' && Number.isInteger(partition) && partition >= 0) this.span.setAttribute(PARTITION_ID, String(partition));
    const offsetText = read(entry, 'baseOffset');
    const offset = typeof offsetText === 'string' && /^[0-9]+$/.test(offsetText) ? Number(offsetText) : undefined;
    if (offset !== undefined && Number.isSafeInteger(offset)) this.span.setAttribute(KAFKA_OFFSET, offset);
  }
}

/**
 * The send span of one call, and the request with the injected headers; undefined runs the call untraced.
 * Exported for the package's tests only.
 *
 * @internal
 */
export function startSend(telemetry: Telemetry, kind: 'send' | 'sendBatch', request: unknown, binding: Binding, current: Context): { send: Send; request: unknown } | undefined {
  const groups = topicGroups(kind, request);
  if (groups === undefined) return undefined;
  const topics = [...new Set(groups.map((g) => g.topic))];
  const topic = topics.length === 1 ? topics[0] : undefined;
  const count = groups.reduce((n, g) => n + g.messages.length, 0);
  const firstMessage = groups.find((g) => g.messages.length > 0)?.messages[0];
  const single = count === 1 ? firstMessage : undefined;
  const destination = destinationOf(topic);

  let parent = current;
  const links: Link[] = [];
  const scope = outboxScope(current);
  if (scope !== undefined) {
    if (scope.stored !== undefined) {
      const base = scope.baggage === undefined ? propagation.deleteBaggage(current) : propagation.setBaggage(current, scope.baggage);
      parent = trace.setSpanContext(base, scope.stored);
    }
    if (scope.relay !== undefined) links.push({ context: scope.relay });
  }
  links.push(...sendLinks(current));

  const attributes: Attributes = { [SYSTEM_NAME]: SYSTEM, [OPERATION_NAME]: OP_SEND, [OPERATION_TYPE]: OP_SEND };
  if (topic !== undefined) attributes[DESTINATION_NAME] = topic;
  if (destination.isTemplate && destination.value !== undefined) attributes[DESTINATION_TEMPLATE] = destination.value;
  if (count > 1) attributes[BATCH_COUNT] = count;
  // A call of several messages: server and client id only (no tombstone or key of one message).
  Object.assign(attributes, recordAttributes(binding, single));

  const started = performance.now();
  const span = telemetry.tracer().startSpan(spanName(OP_SEND, destination.value), { kind: SpanKind.PRODUCER, attributes, links }, parent);
  const spanContext = trace.setSpan(parent, span);
  const inj = injection(spanContext);
  const inject = (message: unknown): unknown => withHeaders(message, injectedHeaders(read(message, 'headers'), inj));
  const next = injectedRequest(kind, request, inject);
  const metricAttributes: Attributes = { [SYSTEM_NAME]: SYSTEM, [OPERATION_NAME]: OP_SEND, ...destinationAttributes(destination), ...serverAttributes(binding) };
  const send = new Send(telemetry, span, spanContext, started, count, single === undefined || topic === undefined ? undefined : { topic }, metricAttributes);
  return { send, request: next };
}

/**
 * Wraps a producer's (or a transaction's) `send` / `sendBatch`. Untraced
 * when the package is disabled, the context suppresses tracing, or the
 * request has another shape (kafkajs then reports it as without the helper).
 */
export function wrapSend(original: Callable, kind: 'send' | 'sendBatch', binding: Binding): Callable {
  return function tracedSend(this: unknown, ...args: unknown[]): unknown {
    const current = context.active();
    const telemetry = activeTelemetry(current);
    if (telemetry === undefined) return original.apply(this, args);
    let started: { send: Send; request: unknown } | undefined;
    try {
      started = startSend(telemetry, kind, args[0], binding, current);
    } catch (err) {
      reportContained('kafka:send-start', err, `${NAME}: a Kafka send is not traced because a span rule failed; the send is not affected`);
      started = undefined;
    }
    if (started === undefined) return original.apply(this, args);
    const { send } = started;
    let result: unknown;
    try {
      result = original.apply(this, [started.request, ...args.slice(1)]);
    } catch (err) {
      send.end(true, err, undefined);
      throw err;
    }
    if (typeof read(result, 'then') !== 'function') {
      send.end(false, undefined, result);
      return result;
    }
    return (result as Promise<unknown>).then(
      (value) => {
        send.end(false, undefined, value);
        return value;
      },
      (err: unknown) => {
        send.end(true, err, undefined);
        throw err;
      },
    );
  };
}
