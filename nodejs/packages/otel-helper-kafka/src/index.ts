/**
 * `@staffops/otel-helper-kafka` — Kafka (kafkajs 2.x) instrumentation for
 * `@staffops/otel-helper` (opt-in; specs/messaging-instrumentation, task MX9).
 * Go `ext/otelkafka`, Python `staffops_otel_helper.ext.kafka`.
 *
 * ```js
 * const { setup } = require('@staffops/otel-helper');
 * const { kafkaInstrumentation, withProcessSpan } = require('@staffops/otel-helper-kafka');
 * setup({ instrumentations: [kafkaInstrumentation()] });
 * const { Kafka } = require('kafkajs'); // after setup(): the constructor records the brokers
 * ```
 *
 * Under the scope `StaffOps.OtelHelper.Kafka` (schema URL 1.45.0): one
 * PRODUCER span per `send()` / `sendBatch()` (also of a transaction), ended
 * when its promise settles, with the context injected into a copy of every
 * message's headers; one CONSUMER span per message given to an `eachMessage`
 * handler (automatic) or to {@link withProcessSpan} (an `eachBatch` handler).
 * The process span is a child of the creation context and links to it
 * (link-only option). Keys: semantic conventions v1.45 only. The four
 * messaging metrics, sampled or not (no exemplars in Node.js). A send failure
 * marks its span (`error.type` = the Kafka protocol name); a handler failure
 * also writes one ERROR record. Outbox and extra links: {@link storeContext},
 * {@link withOutbox}, {@link withSendLinks}.
 */
import { context, type Link, type Span, type SpanContext } from '@opentelemetry/api';
import type { Instrumentation } from '@opentelemetry/instrumentation';
import { bindingOf, registry } from './internal/kafka-instrumentation';
import { runProcess } from './internal/process';
import { currentContextMap, enterOutbox, storedEntries, validLinks, withLinks } from './internal/propagation';
import { settings } from './internal/state';

export { VERSION } from './internal/kafka-instrumentation';

/** Options of {@link kafkaInstrumentation}. */
export interface KafkaInstrumentationOptions {
  /**
   * `true` records `kafka.message.key` on send and process spans (a key that
   * decodes as UTF-8, cut to 256 code points); never on metrics or records.
   * Default `false` (keys often carry business identifiers).
   */
  readonly recordMessageKey?: boolean | undefined;
  /** `true` makes every process span link-only by default (parent: the ambient context, a link to the creation context). */
  readonly linkOnly?: boolean | undefined;
  /** The destination of span names and metrics, from the topic (a low-cardinality template); the span keeps the topic. */
  readonly destinationTemplate?: ((topic: string) => string) | undefined;
}

/** What {@link kafkaInstrumentation} returns. */
export interface KafkaInstrumentation extends Instrumentation {
  /** The libraries this instance instruments (`kafkajs`). */
  readonly libraries: readonly string[];
  /** The instrumentation names it covers (`setup()` rejects contrib `instrumentation-kafkajs` next to it). */
  readonly coveredInstrumentations: readonly string[];
}

/** A link of {@link withSendLinks} and {@link ProcessOptions.links}: an API `Link`, or a bare `SpanContext`. */
export type LinkInput = Link | SpanContext;

/** Options of {@link withProcessSpan}. */
export interface ProcessOptions {
  /**
   * The kafkajs consumer the message came from (built after `setup()`): its
   * group, client id and configured address go on the span and metrics.
   * Without it the span has none of them.
   */
  readonly consumer?: unknown;
  /** Link-only for this call; default: the factory's `linkOnly`. */
  readonly linkOnly?: boolean | undefined;
  /** Extra links, added at span start; an invalid span context is dropped. */
  readonly links?: readonly LinkInput[] | undefined;
}

/** The message `withProcessSpan` processes: kafkajs's `EachMessagePayload` shape (an `eachBatch` caller builds it). */
export interface MessagePayload {
  readonly topic: string;
  readonly partition: number;
  readonly message: unknown;
}

const OPTION_KEYS = new Set(['recordMessageKey', 'linkOnly', 'destinationTemplate']);
const PROCESS_KEYS = new Set(['consumer', 'linkOnly', 'links']);

function typeName(value: unknown): string {
  if (value === null) return 'null';
  if (Array.isArray(value)) return 'array';
  return typeof value;
}

/** `options` as a plain object of known keys, or a TypeError naming the problem (contract R8). */
function plainOptions(where: string, options: unknown, keys: ReadonlySet<string>): Readonly<Record<string, unknown>> {
  if (options === undefined) return {};
  const proto: unknown = typeof options === 'object' && options !== null && !Array.isArray(options) ? Object.getPrototypeOf(options) : undefined;
  if (proto !== Object.prototype && proto !== null) throw new TypeError(`${where}: options must be an object, got ${typeName(options)}`);
  const o = options as Record<string, unknown>;
  const extra = Object.keys(o).filter((k) => o[k] !== undefined && !keys.has(k));
  if (extra.length > 0) throw new TypeError(`${where}: options has unknown key(s) ${extra.sort().join(', ')}`);
  return o;
}

function optionalBoolean(where: string, name: string, value: unknown): boolean | undefined {
  if (value === undefined || typeof value === 'boolean') return value;
  throw new TypeError(`${where}: ${name} must be a boolean, got ${typeName(value)}`);
}

function checkFunction(where: string, fn: unknown): void {
  if (typeof fn !== 'function') throw new TypeError(`${where}: fn must be a function, got ${typeName(fn)}`);
}

function linkList(where: string, value: unknown): ReturnType<typeof validLinks> {
  if (value === undefined) return [];
  if (!Array.isArray(value)) throw new TypeError(`${where}: links must be an array, got ${typeName(value)}`);
  return validLinks(value);
}

/**
 * Kafka instrumentation for `setup({ instrumentations: [kafkaInstrumentation()] })`.
 * Create it (and call `setup()`) before the app requires `kafkajs`: the
 * patched `Kafka` constructor records each client's configured address
 * (`server.address`) and client id. One per process: every call returns an
 * instrumentation of the same shared state, and the last call's options apply.
 *
 * @throws TypeError on invalid options (contract R8).
 */
export function kafkaInstrumentation(options?: KafkaInstrumentationOptions): KafkaInstrumentation {
  const where = 'kafkaInstrumentation()';
  const o = plainOptions(where, options, OPTION_KEYS);
  const recordMessageKey = optionalBoolean(where, 'recordMessageKey', o.recordMessageKey);
  const linkOnly = optionalBoolean(where, 'linkOnly', o.linkOnly);
  const template = o.destinationTemplate;
  if (template !== undefined && typeof template !== 'function') throw new TypeError(`${where}: destinationTemplate must be a function (topic => template), got ${typeName(template)}`);
  settings.recordMessageKey = recordMessageKey ?? false;
  settings.linkOnly = linkOnly ?? false;
  settings.destinationTemplate = template as ((topic: string) => string) | undefined;
  return registry.instrument({});
}

/**
 * Runs `fn(span)` inside the process span of one message (`{ topic,
 * partition, message }`, as an `eachBatch` handler has it); returns `fn`'s
 * result (a promise: the span ends when it settles). Inside the automatic
 * span of an `eachMessage` handler for the same message, the call reuses that
 * span (no second span). Untraced before `setup()` enabled the package.
 *
 * @throws TypeError when `payload` is not an object, `fn` is not a function, or on invalid options (contract R8).
 */
export function withProcessSpan<T>(payload: MessagePayload, fn: (span: Span) => T, options?: ProcessOptions): T {
  const where = 'withProcessSpan()';
  const message: unknown = payload;
  if (typeof message !== 'object' || message === null || Array.isArray(message)) throw new TypeError(`${where}: payload must be the { topic, partition, message } object, got ${typeName(message)}`);
  checkFunction(where, fn);
  const o = plainOptions(where, options, PROCESS_KEYS);
  const linkOnly = optionalBoolean(where, 'linkOnly', o.linkOnly);
  const links = linkList(where, o.links);
  return runProcess(payload, fn, { binding: bindingOf(o.consumer), linkOnly: linkOnly ?? settings.linkOnly, links });
}

/**
 * The current context as a string map (`traceparent`, and `tracestate` /
 * `baggage` when not empty) written by the global propagator, for storage
 * with an outbox row (MQ8).
 */
export function storeContext(): Record<string, string> {
  return currentContextMap();
}

/**
 * Runs `fn` in an outbox scope of `stored` (a map from {@link storeContext}):
 * every send inside it is a child of the stored context, links to the span
 * current here (the relay's span), injects its own context and the stored
 * baggage. A map without a valid trace context: the sends are children of the
 * current context and keep the relay link, and one diagnostics line names the
 * reason (`missing traceparent` / `malformed traceparent`; the first at once,
 * then at most one per reason every five minutes with a count); the map's
 * values are never printed. This deviates from semconv's custom creation
 * context (the send span is a child of it; design MQ-D9).
 *
 * @throws TypeError when `stored` is not an object (contract R8).
 */
export function withOutbox<T>(stored: Readonly<Record<string, string>>, fn: () => T): T {
  const where = 'withOutbox()';
  const map: unknown = stored;
  if (typeof map !== 'object' || map === null || Array.isArray(map)) throw new TypeError(`${where}: stored must be the object storeContext() returned, got ${typeName(map)}`);
  checkFunction(where, fn);
  return context.with(enterOutbox(context.active(), storedEntries(map)), fn);
}

/**
 * Runs `fn` with `links` added, at span start, to every send span made inside
 * it (after the outbox relay link; nested scopes add up). An invalid span
 * context is dropped.
 *
 * @throws TypeError when `links` is not an array (contract R8).
 */
export function withSendLinks<T>(links: readonly LinkInput[], fn: () => T): T {
  const where = 'withSendLinks()';
  const valid = linkList(where, links);
  checkFunction(where, fn);
  return context.with(withLinks(context.active(), valid), fn);
}
