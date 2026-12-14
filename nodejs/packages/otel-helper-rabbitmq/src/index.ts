/**
 * `@staffops/otel-helper-rabbitmq` — RabbitMQ instrumentation for
 * `@staffops/otel-helper` (opt-in; specs/messaging-instrumentation, task
 * MX10). Go `ext/otelrabbitmq`, Python `staffops_otel_helper.ext.rabbitmq`.
 *
 * ```js
 * const { setup } = require('@staffops/otel-helper');
 * const { rabbitmqInstrumentation } = require('@staffops/otel-helper-rabbitmq');
 * setup({ instrumentations: [rabbitmqInstrumentation()] });
 * const amqp = require('amqplib'); // 2.2.1 to 2.4, after setup()
 * ```
 *
 * Spans (scope `StaffOps.OtelHelper.RabbitMQ`, semconv v1.45 keys only):
 * PRODUCER `publish {template | exchange | queue | amq.default}` for every
 * `publish` / `sendToQueue` (on the default exchange the routing key names it,
 * `amq.default` for an empty, `amq.gen-*` or reply-to key; a confirm channel's span ends at the broker's
 * confirm: a nack is `error.type=broker-nack`, a confirm lost to a close the
 * close reason); CONSUMER `process {queue}` around every `consume` callback,
 * ended when it returns, throws or its promise settles, and around
 * {@link withProcessSpan}. A nack, reject or `nackAll` inside sets
 * `otelhelper.messaging.settlement` / `otelhelper.messaging.requeue`, never
 * the status. The four messaging metrics, recorded sampled or not (no
 * exemplars in Node.js). The configured broker address (`connect()`'s URL
 * host and port) is `server.address` / `server.port`; never the URL, the
 * user, the password or the virtual host (MQ18).
 */
import type { Instrumentation } from '@opentelemetry/instrumentation';
import type { Link, SpanContext } from '@opentelemetry/api';
import { installedAmqplibVersion, registry, reportUnsupported } from './internal/rabbitmq-instrumentation';
import { isKey, read } from './internal/read';
import { runProcess, type ProcessOptions } from './internal/spans';
import { activeTelemetry, settings } from './internal/state';
import { supportedVersion } from './internal/version';

export { VERSION } from './internal/rabbitmq-instrumentation';
export { storeContext, withOutbox, withSendLinks, withSendTemplate } from './internal/scopes';
export { registerQueueDepth, type QueueDepth, type QueueDepthOptions } from './internal/gauge';

/** Options of {@link rabbitmqInstrumentation}. */
export interface RabbitMQInstrumentationOptions {
  /**
   * `true` makes every process span link-only: its parent is the ambient context (a root when there is
   * none) and it links to the message's creation context (design MQ-D8). Default `false`: a child of the
   * creation context, linked to it. `withProcessSpan()` can override it per call.
   */
  readonly linkOnly?: boolean | undefined;
}

/** What {@link rabbitmqInstrumentation} returns. */
export interface RabbitMQInstrumentation extends Instrumentation {
  /** The libraries this instance instruments (`amqplib`). */
  readonly libraries: readonly string[];
  /** The instrumentation names it covers (`setup()` rejects contrib `instrumentation-amqplib` next to it). */
  readonly coveredInstrumentations: readonly string[];
}

/** Options of {@link withProcessSpan}. */
export interface ProcessSpanOptions {
  /** The queue the delivery came from, when it did not come through `consume` or `get` of an instrumented channel. */
  readonly queue?: string | undefined;
  /** Link-only for this call (default: the instrumentation's `linkOnly`). */
  readonly linkOnly?: boolean | undefined;
  /** Extra links (`Link` or `SpanContext`), added at span start; invalid ones are dropped (MQ9). */
  readonly links?: readonly (Link | SpanContext)[] | undefined;
  /** `messaging.destination.template` and the span name, instead of the queue. */
  readonly template?: string | undefined;
  /** The queue is server-named: left out of the name, destination and template. */
  readonly anonymous?: boolean | undefined;
  /** The queue is exclusive or auto-delete: left out of the name, destination and template. */
  readonly temporary?: boolean | undefined;
}

function typeName(value: unknown): string {
  if (value === null) return 'null';
  if (Array.isArray(value)) return 'array';
  return typeof value;
}

function plainObject(fn: string, options: unknown, keys: readonly string[]): Record<string, unknown> {
  if (options === undefined) return {};
  const proto: unknown = typeof options === 'object' && options !== null && !Array.isArray(options) ? Object.getPrototypeOf(options) : undefined;
  if (proto !== Object.prototype && proto !== null) throw new TypeError(`${fn}(): options must be an object, got ${typeName(options)}`);
  const o = options as Record<string, unknown>;
  const extra = Object.keys(o).filter((k) => o[k] !== undefined && !keys.includes(k));
  if (extra.length > 0) throw new TypeError(`${fn}(): options has unknown key(s) ${extra.sort().join(', ')}`);
  return o;
}

function optionalBoolean(fn: string, name: string, value: unknown): boolean | undefined {
  if (value === undefined || typeof value === 'boolean') return value;
  throw new TypeError(`${fn}(): ${name} must be a boolean, got ${typeName(value)}`);
}

function optionalString(fn: string, name: string, value: unknown, nonEmpty: boolean): string | undefined {
  if (value === undefined || (typeof value === 'string' && (!nonEmpty || value !== ''))) return value;
  throw new TypeError(`${fn}(): ${name} must be a ${nonEmpty ? 'non-empty ' : ''}string, got ${typeName(value)}`);
}

/**
 * RabbitMQ instrumentation for `setup({ instrumentations: [rabbitmqInstrumentation()] })`. Create it (and call
 * `setup()`) before the app requires `amqplib` and opens its connections: a connection opened through an
 * amqplib loaded earlier is still traced, but without `server.address` / `server.port` when it was opened by
 * a recovering connection (`connect(url, { recovery })`). One per process: every call returns an
 * instrumentation of the same shared state, and the last call's options apply.
 *
 * @throws TypeError on invalid options (contract R8).
 */
export function rabbitmqInstrumentation(options?: RabbitMQInstrumentationOptions): RabbitMQInstrumentation {
  const o = plainObject('rabbitmqInstrumentation', options, ['linkOnly']);
  settings.linkOnly = optionalBoolean('rabbitmqInstrumentation', 'linkOnly', o.linkOnly) ?? false;
  const version = installedAmqplibVersion();
  if (version !== undefined && !supportedVersion(version)) reportUnsupported(version);
  return registry.instrument({});
}

/**
 * Runs `fn` as the handling of `message` (an amqplib delivery: from `get`, or handed on from a `consume`
 * callback) inside a CONSUMER process span `process {queue}` (MQ2, MQ5, MQ7; design MQ-D8), and returns what
 * `fn` returns. The span ends when `fn` returns, throws or its promise settles; a throw or a rejection ends
 * it ERROR (the D15 `error.type`) with one ERROR record in its context, a cancellation (`AbortError`) leaves
 * it Unset. Inside the automatic span of the same delivery (a `consume` callback) no second span is made.
 * Without an enabled `rabbitmqInstrumentation()` it runs `fn` untraced.
 *
 * @throws TypeError on an invalid message, function or option (contract R8).
 */
export function withProcessSpan<T>(message: object, fn: () => T, options?: ProcessSpanOptions): T {
  const delivery: unknown = message;
  if (!isKey(delivery) || !isKey(read(delivery, 'fields'))) throw new TypeError(`withProcessSpan(): message must be an amqplib delivery, got ${typeName(delivery)}`);
  const callback: unknown = fn;
  if (typeof callback !== 'function') throw new TypeError(`withProcessSpan(): fn must be a function, got ${typeName(callback)}`);
  const o = plainObject('withProcessSpan', options, ['queue', 'linkOnly', 'links', 'template', 'anonymous', 'temporary']);
  const { links } = o;
  if (links !== undefined && !Array.isArray(links)) throw new TypeError(`withProcessSpan(): links must be an array, got ${typeName(links)}`);
  const processOptions: ProcessOptions = {
    queue: optionalString('withProcessSpan', 'queue', o.queue, false),
    linkOnly: optionalBoolean('withProcessSpan', 'linkOnly', o.linkOnly),
    links: links as unknown[] | undefined,
    template: optionalString('withProcessSpan', 'template', o.template, true),
    anonymous: optionalBoolean('withProcessSpan', 'anonymous', o.anonymous),
    temporary: optionalBoolean('withProcessSpan', 'temporary', o.temporary),
  };
  const telemetry = activeTelemetry();
  if (telemetry === undefined) return fn();
  return runProcess(telemetry, delivery, undefined, processOptions, settings.linkOnly, fn) as T;
}
