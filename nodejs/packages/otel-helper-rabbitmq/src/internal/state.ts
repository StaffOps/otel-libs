/**
 * The per-process state of the package: the telemetry the instrumentation is
 * bound to, the factory's options, the private context keys (outbox, send
 * links, send template, the active process span) and the weak registries the
 * patches fill: the configured broker address and virtual host of a
 * connection, the queues declared on it (anonymous / temporary flags), the
 * queue and channel of a delivery, the close reason of a channel, and the
 * active process spans for the settlement attributes (MQ13).
 */
import { createContextKey, type Context, type Counter, type Histogram, type MeterProvider, type Span, type Tracer } from '@opentelemetry/api';
import { K_REQUEUE, K_SETTLEMENT, REGISTRY_MAX } from './keys';
import { read } from './read';

/** The four messaging instruments of MQ10 on the bound meter. */
export interface Instruments {
  readonly operationDuration: Histogram;
  readonly processDuration: Histogram;
  readonly sent: Counter;
  readonly consumed: Counter;
}

/** What the patches record with, from the bound instrumentation. */
export interface Telemetry {
  /** Whether the instrumentation is enabled. */
  enabled(): boolean;
  tracer(): Tracer;
  /** The instruments; undefined before the first meter bind. */
  instruments(): Instruments | undefined;
  /** The MeterProvider `setup()` bound (re-scoped), for the queue-depth gauge; undefined before. */
  meterProvider(): MeterProvider | undefined;
}

let bound: Telemetry | undefined;

/** Binds the telemetry the patches use (the instrumentation; tests bind their own) and returns the previous one. */
export function bindTelemetry(telemetry: Telemetry | undefined): Telemetry | undefined {
  const previous = bound;
  bound = telemetry;
  return previous;
}

/** The bound telemetry when it is enabled, else undefined (the patched calls run untraced). */
export function activeTelemetry(): Telemetry | undefined {
  return bound?.enabled() === true ? bound : undefined;
}

/** The bound telemetry, enabled or not (the gauge's default MeterProvider). */
export function boundTelemetry(): Telemetry | undefined {
  return bound;
}

/** The factory's options, for the whole process: a later `rabbitmqInstrumentation()` replaces them (as Python). */
export const settings: { linkOnly: boolean } = { linkOnly: false };

/** The outbox scope of `withOutbox()` (MQ8, design MQ-D9). */
export const OUTBOX_KEY = createContextKey('@staffops/otel-helper-rabbitmq outbox');
/** The links of `withSendLinks()` (MQ9, design MQ-D10). */
export const SEND_LINKS_KEY = createContextKey('@staffops/otel-helper-rabbitmq send links');
/** The template of `withSendTemplate()` (MQ3, design MQ-D6). */
export const TEMPLATE_KEY = createContextKey('@staffops/otel-helper-rabbitmq send template');
/** The active process span (MQ17: an inner `withProcessSpan()` of the same delivery makes no second span). */
export const PROCESS_KEY = createContextKey('@staffops/otel-helper-rabbitmq process');
/**
 * `@opentelemetry/core`'s suppression key (`suppressTracing()`): `createContextKey` is `Symbol.for` of the
 * description, so this is the same key without depending on `@opentelemetry/core`.
 */
const SUPPRESS_TRACING_KEY = createContextKey('OpenTelemetry SDK Context Key SUPPRESS_TRACING');

/** Whether `ctx` carries `suppressTracing()`: a publish made there gets no span, no injection and no point. */
export function tracingSuppressed(ctx: Context): boolean {
  return ctx.getValue(SUPPRESS_TRACING_KEY) === true;
}

/** The configured broker of a connection: host and port from the `connect()` argument (design MQ-D6). */
export interface Address {
  readonly host: string;
  readonly port: number | undefined;
}

/** Connection (amqplib `lib/connection.js` `Connection`) -> its configured address. */
export const addresses = new WeakMap<object, Address>();
/** Connection -> the virtual host it opened (the queue-depth gauge's attribute only, MQ18). */
export const vhosts = new WeakMap<object, string>();

/** What the helper knows of a queue: a server-named or temporary queue is left out of names (MQ5). */
export interface QueueFlags {
  readonly anonymous: boolean;
  readonly temporary: boolean;
}

/** Connection -> queue name -> flags of the non-passive declares seen by `assertQueue` (at most REGISTRY_MAX each). */
const declared = new WeakMap<object, Map<string, QueueFlags>>();

/** Remembers a declare of `queue` on `connection`. */
export function rememberQueue(connection: unknown, queue: string, flags: QueueFlags): void {
  if ((typeof connection !== 'object' && typeof connection !== 'function') || connection === null) return;
  let queues = declared.get(connection);
  if (queues === undefined) {
    queues = new Map();
    declared.set(connection, queues);
  }
  queues.delete(queue);
  queues.set(queue, flags);
  while (queues.size > REGISTRY_MAX) {
    const [oldest] = queues.keys();
    if (oldest === undefined) break;
    queues.delete(oldest);
  }
}

/** The flags of a declared `queue` on `connection`, if seen. */
export function declaredFlags(connection: unknown, queue: string): QueueFlags | undefined {
  if ((typeof connection !== 'object' && typeof connection !== 'function') || connection === null) return undefined;
  return declared.get(connection)?.get(queue);
}

/** Delivery (an amqplib message object) -> the queue of the consume that delivered it. */
export const messageQueues = new WeakMap<object, string>();
/** Delivery -> the channel it arrived on (consume and get), for `multiple` settlements. */
export const messageChannels = new WeakMap<object, object>();

/** Channel -> the reply code of the `Channel.Close` the broker sent. */
export const serverCodes = new WeakMap<object, number>();
/** Connection -> the `error.type` of the way it closed (MQ-D11: a confirm lost to a close is never `broker-nack`). */
export const connectionReasons = new WeakMap<object, string>();
/** Channel -> the `error.type` of the way it closed, set before its pending confirms are failed. */
export const closeReasons = new WeakMap<object, string>();

/** One active process span: the settlement attributes go on it while it is active (MQ13). */
export class ProcessState {
  active = true;

  constructor(
    readonly span: Span,
    readonly message: object,
    readonly channel: object | undefined,
    readonly tag: number | undefined,
  ) {}

  /** Sets `otelhelper.messaging.settlement` / `requeue` while the span is active; the status is never changed. */
  settle(settlement: string, requeue: boolean): void {
    if (this.active) this.span.setAttributes({ [K_SETTLEMENT]: settlement, [K_REQUEUE]: requeue });
  }
}

const byMessage = new WeakMap<object, ProcessState>();
const byChannel = new WeakMap<object, Map<number, ProcessState>>();

/** Registers an active process span for the settlement interception. */
export function registerActive(state: ProcessState): void {
  byMessage.set(state.message, state);
  if (state.channel === undefined || state.tag === undefined) return;
  let spans = byChannel.get(state.channel);
  if (spans === undefined) {
    spans = new Map();
    byChannel.set(state.channel, spans);
  }
  spans.set(state.tag, state);
}

/** Marks the span ended (no later attribute) and forgets it. */
export function unregisterActive(state: ProcessState): void {
  state.active = false;
  if (byMessage.get(state.message) === state) byMessage.delete(state.message);
  if (state.channel === undefined || state.tag === undefined) return;
  const spans = byChannel.get(state.channel);
  if (spans?.get(state.tag) === state) spans.delete(state.tag);
}

/** The active process state of `message`, if any. */
export function activeFor(message: unknown): ProcessState | undefined {
  if ((typeof message !== 'object' && typeof message !== 'function') || message === null) return undefined;
  const state = byMessage.get(message);
  return state?.active === true ? state : undefined;
}

/**
 * Records a nack / reject made on `channel` (MQ13, design MQ-D12): on the active span of `message` (or of its
 * delivery tag on the channel); with `multiple` on every active span of the channel whose tag is <= the tag,
 * every one for tag 0 (AMQP's "all outstanding", `nackAll`). Spans that already ended are not changed.
 */
export function settleOn(channel: unknown, message: unknown, multiple: boolean, settlement: string, requeue: boolean): void {
  const tagValue = read(read(message, 'fields'), 'deliveryTag');
  const tag = typeof tagValue === 'number' ? tagValue : message === undefined ? 0 : undefined;
  const own = activeFor(message);
  own?.settle(settlement, requeue);
  if ((typeof channel !== 'object' && typeof channel !== 'function') || channel === null || tag === undefined) return;
  const spans = byChannel.get(channel);
  if (spans === undefined) return;
  for (const [stateTag, state] of [...spans]) {
    if (state === own) continue;
    if (stateTag === tag || (multiple && (tag === 0 || stateTag <= tag))) state.settle(settlement, requeue);
  }
}
