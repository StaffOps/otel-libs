/**
 * ioredis's own connection spans, exported only when a command of the same
 * client fails (specs/semconv-v1.45 SV12, task SM15, owner ruling Q16 of
 * 2026-12-09).
 *
 * instrumentation-ioredis starts a `connect` span for each connect ioredis
 * makes (the constructor, a lazy connect, every reconnect attempt) and a span
 * for each command ioredis sends on its own to a new connection (`HELLO`,
 * `CLIENT SETINFO`, the `INFO` of the ready check): five CLIENT spans with
 * `db.system.name=redis` next to the application's command. Here they are
 * deferred: each records what the contrib does to it (with the time), and is
 * kept in a buffer of its client, at most {@link BUFFER_MAX} ended spans (the oldest
 * leaves first). When the next command of the application on that client
 * succeeds, the buffer is dropped; when it fails, each deferred span is started
 * with its own start time and replayed (attributes, events, status, end), so
 * it shows the failure next to the command. A deferred span that fails in a way
 * ioredis does not go on after (a failure with a record) exports the buffer at
 * once: such a failure is never hidden, also with no command after it.
 *
 * Only the tracer the helper binds to instrumentation-ioredis defers, and only
 * the spans the helper's own wrappers mark (ioredis's own commands, found by its
 * frames in the stack; the connects ioredis makes itself): an application's span
 * and an explicit `client.connect()` are never deferred. The buffers are in a
 * `WeakMap` keyed by the client.
 */
import {
  context as apiContext,
  INVALID_SPAN_CONTEXT,
  trace as apiTrace,
  SpanStatusCode,
  type Attributes,
  type Context,
  type Exception,
  type Link,
  type Span,
  type SpanContext,
  type SpanOptions,
  type SpanStatus,
  type TimeInput,
  type Tracer,
  type TracerProvider,
} from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';

/** The most deferred spans one client keeps until its next command (a refused server reconnects many times). */
export const BUFFER_MAX = 16;

/** Whether the contrib is ending the span of a command whose failure ioredis ignores: no record (moved here from `ioredis.ts`). */
let ignored = false;
export const isIgnored = (): boolean => ignored;

/** Runs `fn` with {@link isIgnored} answering `flag`. */
export function withIgnored<T>(flag: boolean, fn: () => T): T {
  const previous = ignored;
  ignored = flag;
  try {
    return fn();
  } finally {
    ignored = previous;
  }
}

/** The client whose next span is deferred (set around one synchronous start by the helper's wrappers). */
let deferTo: object | undefined;

/** Runs `start` so that the first span it starts is deferred for `client`. */
export function deferringFor<T>(client: unknown, start: () => T): T {
  if (typeof client !== 'object' || client === null) return start();
  const previous = deferTo;
  deferTo = client;
  try {
    return start();
  } finally {
    deferTo = previous;
  }
}

const buffers = new WeakMap<object, DeferredSpan[]>();

/** The application's command on `client` ended: its deferred spans are exported when it `failed`, else dropped. */
export function settleConnectionSpans(client: unknown, failed: boolean): void {
  if (typeof client !== 'object' || client === null) return;
  const buffer = buffers.get(client);
  if (buffer === undefined) return;
  buffers.delete(client);
  for (const span of buffer) {
    if (failed) span.export();
    else span.drop();
  }
}

/** `provider` whose tracers defer the spans the helper marked with {@link deferringFor}. */
export function deferringTracerProvider(provider: TracerProvider): TracerProvider {
  const wrap = (tracer: Tracer): Tracer =>
    new Proxy(tracer, {
      get(target, prop) {
        if (prop === 'startSpan') {
          return (name: string, options?: SpanOptions, ctx?: Context): Span => {
            const client = deferTo;
            deferTo = undefined; // the first span only
            if (client === undefined) return target.startSpan(name, options, ctx);
            const span = new DeferredSpan(target, client, name, options, ctx ?? apiContext.active());
            const buffer = buffers.get(client) ?? [];
            buffer.push(span);
            if (buffer.length > BUFFER_MAX) {
              // The oldest span that has ended leaves; one that has not may still fail with a record (review round 2).
              const i = buffer.findIndex((held) => held.hasEnded());
              if (i >= 0) buffer.splice(i, 1)[0]?.drop();
            }
            buffers.set(client, buffer);
            return span;
          };
        }
        const value: unknown = Reflect.get(target, prop, target);
        return typeof value === 'function' ? (value as (...a: unknown[]) => unknown).bind(target) : value;
      },
    });
  return new Proxy(provider, {
    get(target, prop) {
      if (prop === 'getTracer') return (...args: Parameters<TracerProvider['getTracer']>): Tracer => wrap(target.getTracer(...args));
      const value: unknown = Reflect.get(target, prop, target);
      return typeof value === 'function' ? (value as (...a: unknown[]) => unknown).bind(target) : value;
    },
  });
}

type Op = (span: Span) => void;

/** A span of ioredis's own work until its client's next command decides. */
class DeferredSpan implements Span {
  private readonly started = Date.now();
  private readonly ops: Op[] = [];
  private real: Span | undefined;
  private state: 'pending' | 'exported' | 'dropped' = 'pending';
  private ended = false;

  constructor(
    private readonly tracer: Tracer,
    private readonly client: object,
    private readonly name: string,
    private readonly options: SpanOptions | undefined,
    private readonly parent: Context,
  ) {}

  hasEnded(): boolean {
    return this.ended;
  }

  /** Starts the real span and replays what was done to it; later calls go to it. */
  export(): void {
    if (this.state !== 'pending') return;
    this.state = 'exported';
    try {
      const real = this.tracer.startSpan(this.name, { ...this.options, startTime: this.options?.startTime ?? this.started }, this.parent);
      for (const op of this.ops) op(real);
      this.real = real;
    } catch (err) {
      reportContained('sv12:ioredis-connection-span', err, '@staffops/otel-helper-redis: a connection span of a failed ioredis command could not be exported');
    }
    this.ops.length = 0;
  }

  drop(): void {
    if (this.state === 'pending') this.state = 'dropped';
    this.ops.length = 0;
  }

  /** Records `op` while pending, applies it to the real span once exported, ignores it when dropped. */
  private apply(op: Op): this {
    if (this.state === 'pending') this.ops.push(op);
    else if (this.real !== undefined) op(this.real);
    return this;
  }

  spanContext(): SpanContext {
    return this.real?.spanContext() ?? apiTrace.getSpan(this.parent)?.spanContext() ?? INVALID_SPAN_CONTEXT;
  }

  setAttribute(key: string, value: Parameters<Span['setAttribute']>[1]): this {
    return this.apply((s) => s.setAttribute(key, value));
  }

  setAttributes(attributes: Attributes): this {
    return this.apply((s) => s.setAttributes(attributes));
  }

  addEvent(name: string, attributesOrTime?: Attributes | TimeInput, time?: TimeInput): this {
    const at = time ?? (isTime(attributesOrTime) ? attributesOrTime : Date.now());
    const attributes = isTime(attributesOrTime) ? undefined : attributesOrTime;
    return this.apply((s) => s.addEvent(name, attributes, at));
  }

  addLink(link: Link): this {
    return this.apply((s) => s.addLink(link));
  }

  addLinks(links: Link[]): this {
    return this.apply((s) => s.addLinks(links));
  }

  setStatus(status: SpanStatus): this {
    const flag = ignored;
    this.apply((s) => withIgnored(flag, () => s.setStatus(status)));
    // A failure ioredis does not go on after has a record: exported now, with the client's buffer.
    if (status.code === SpanStatusCode.ERROR && !flag && this.state === 'pending') settleConnectionSpans(this.client, true);
    return this;
  }

  updateName(name: string): this {
    return this.apply((s) => s.updateName(name));
  }

  end(endTime?: TimeInput): void {
    if (this.ended) return;
    this.ended = true;
    const at = endTime ?? Date.now();
    this.apply((s) => {
      s.end(at);
    });
  }

  isRecording(): boolean {
    return this.state === 'pending' ? !this.ended : (this.real?.isRecording() ?? false);
  }

  recordException(exception: Exception, time?: TimeInput): void {
    const flag = ignored;
    const at = time ?? Date.now();
    this.apply((s) => {
      withIgnored(flag, () => {
        s.recordException(exception, at);
      });
    });
  }
}

function isTime(value: unknown): value is TimeInput {
  return typeof value === 'number' || value instanceof Date || Array.isArray(value);
}

/** ioredis's own files: a connect called from one of them is ioredis's own (constructor, lazy connect, reconnect). */
const IOREDIS_FRAME = /[\\/]ioredis[\\/]built[\\/]/;
/** Frames between `connect` and its caller: the helper's, the contrib's, Node.js's own. */
const BETWEEN = /otel-helper-redis[\\/]|@staffops[\\/]otel-helper-redis|@opentelemetry[\\/]|\(node:internal|at node:internal|<anonymous>/;

/** Whether the `connect` being traced was called by ioredis itself; not known (a bundle, no stack): false, so the span is exported as before. */
export function isOwnConnect(): boolean {
  const limit = Error.stackTraceLimit;
  let stack: unknown;
  try {
    Reflect.set(Error, 'stackTraceLimit', 25);
    stack = new Error().stack;
  } catch {
    return false;
  } finally {
    Reflect.set(Error, 'stackTraceLimit', limit);
  }
  if (typeof stack !== 'string') return false;
  for (const line of stack.split('\n').slice(1)) {
    if (BETWEEN.test(line)) continue;
    return IOREDIS_FRAME.test(line);
  }
  return false;
}
