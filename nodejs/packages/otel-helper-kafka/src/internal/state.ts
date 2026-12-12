/**
 * The per-process state of the package: the telemetry the instrumentation is
 * bound to, the factory's options, the private context keys (outbox, send
 * links, the message being processed) and what each kafkajs client, producer
 * and consumer was configured with (design MQ-D6: the configured address, the
 * client id, the consumer group).
 */
import { createContextKey, type Context, type Counter, type Histogram, type Tracer } from '@opentelemetry/api';
import { configuredAddress, type Address } from './names';

/** The outbox scope of {@link withOutbox} (design MQ-D9). */
export const OUTBOX_KEY = createContextKey('@staffops/otel-helper-kafka outbox');
/** The links of {@link withSendLinks} (design MQ-D10). */
export const SEND_LINKS_KEY = createContextKey('@staffops/otel-helper-kafka send links');
/** The message whose process span is current (MQ17: an inner wrapper reuses it). */
export const PROCESSING_KEY = createContextKey('@staffops/otel-helper-kafka processing');
/** `@opentelemetry/core`'s suppression key (`createContextKey` is `Symbol.for`, so this is the same key). */
const SUPPRESS_TRACING_KEY = createContextKey('OpenTelemetry SDK Context Key SUPPRESS_TRACING');

/** The four instruments (MQ10). */
export interface Instruments {
  readonly operationDuration: Histogram;
  readonly sentMessages: Counter;
  readonly consumedMessages: Counter;
  readonly processDuration: Histogram;
}

/** What the wrappers record with, from the bound instrumentation. */
export interface Telemetry {
  enabled(): boolean;
  tracer(): Tracer;
  /** Undefined before the first meter bind. */
  instruments(): Instruments | undefined;
}

let bound: Telemetry | undefined;

/** Binds the telemetry the wrappers use (the instrumentation; tests bind their own) and returns the previous one. */
export function bindTelemetry(telemetry: Telemetry | undefined): Telemetry | undefined {
  const previous = bound;
  bound = telemetry;
  return previous;
}

/**
 * The bound telemetry when it is enabled and `ctx` does not suppress tracing,
 * else undefined: the wrapped call then runs as without the helper (no span,
 * no header written, no point).
 */
export function activeTelemetry(ctx: Context): Telemetry | undefined {
  if (ctx.getValue(SUPPRESS_TRACING_KEY) === true) return undefined;
  return bound?.enabled() === true ? bound : undefined;
}

/** The factory's options, for the whole process: a later `kafkaInstrumentation()` replaces them. */
export interface Settings {
  recordMessageKey: boolean;
  linkOnly: boolean;
  destinationTemplate: ((topic: string) => string) | undefined;
}

export const settings: Settings = { recordMessageKey: false, linkOnly: false, destinationTemplate: undefined };

/** What a kafkajs client, producer or consumer was configured with. */
export interface Binding {
  readonly address: Address | undefined;
  readonly clientId: string | undefined;
  readonly group: string | undefined;
}

export const NO_BINDING: Binding = Object.freeze({ address: undefined, clientId: undefined, group: undefined });

const bindings = new WeakMap<object, Binding>();

/** Records the configuration of a `new Kafka(config)` (the patched constructor). */
export function rememberClient(client: object, config: unknown): void {
  const brokers = typeof config === 'object' && config !== null ? (config as { brokers?: unknown }).brokers : undefined;
  const clientId = typeof config === 'object' && config !== null ? (config as { clientId?: unknown }).clientId : undefined;
  bindings.set(client, {
    address: configuredAddress(brokers),
    clientId: typeof clientId === 'string' && clientId !== '' ? clientId : undefined,
    group: undefined,
  });
}

/** Records the binding of a producer or consumer built by `client` (a consumer adds its `groupId`). */
export function rememberChild(child: object, client: unknown, group: unknown): Binding {
  const parent = bindingOf(client);
  const binding: Binding = { ...parent, group: typeof group === 'string' && group !== '' ? group : undefined };
  bindings.set(child, binding);
  return binding;
}

/** The binding of a client, producer or consumer; the empty one when unknown (no `server.*`, client id or group). */
export function bindingOf(value: unknown): Binding {
  if ((typeof value !== 'object' && typeof value !== 'function') || value === null) return NO_BINDING;
  return bindings.get(value) ?? NO_BINDING;
}
