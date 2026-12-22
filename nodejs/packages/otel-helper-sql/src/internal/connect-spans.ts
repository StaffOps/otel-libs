/**
 * instrumentation-pg's connect spans, exported only when the connect fails
 * (specs/semconv-v1.45 SV12, task SM15).
 *
 * instrumentation-pg 0.77 starts `pg-pool.connect` for every `pool.connect()`
 * and every `pool.query()` (pg-pool checks a client out through `connect`), and
 * `pg.connect` for every `client.connect()` (a new connection), next to the
 * query span: two or three CLIENT spans with `db.system.name` for one call.
 * Its `ignoreConnectSpans` option drops them always, so a refused connection
 * of `pool.query()` would have no span and no record (no query span is
 * started). Here a connect span is pending until it fails: success exports
 * nothing; the first `recordException` or ERROR status starts the real span
 * (the call's start time, its parent, the instrumentation's attributes)
 * through the rest of the helper's chain, which writes the type-only event,
 * `error.type` and the one ADR-014 record as before.
 *
 * One failure, one span: `pg-pool.connect` fails with the error of the
 * `pg.connect` started inside it (pg-pool hands it on), so a pool connect
 * whose recorded exception is the one its own `pg.connect` already exported
 * (the same sanitized text) stays pending. Any other failure is exported.
 *
 * Only the tracer the helper binds to instrumentation-pg does this, and only
 * for these two names: an application's span is never affected. Nothing is
 * kept after a span ends (no set of suppressed spans).
 */
import {
  INVALID_SPAN_CONTEXT,
  context as apiContext,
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
import { reportContained, reportOnce } from '@staffops/otel-helper/internal/contrib';
import { forwarding } from './forwarding';

/** The span names of instrumentation-pg that are pending until they fail. */
export const CONNECT_SPANS: ReadonlySet<string> = new Set(['pg.connect', 'pg-pool.connect']);

/** `provider` with instrumentation-pg's connect spans pending until they fail. */
export function connectOnErrorTracerProvider(provider: TracerProvider): TracerProvider {
  const wrapTracer = (tracer: Tracer): Tracer => {
    const startSpan = (name: string, options?: SpanOptions, ctx?: Context): Span =>
      CONNECT_SPANS.has(name) ? new PendingConnect(tracer, name, options, ctx ?? apiContext.active()) : tracer.startSpan(name, options, ctx);
    return forwarding(tracer, { startSpan });
  };
  return forwarding(provider, { getTracer: (...args: Parameters<TracerProvider['getTracer']>): Tracer => wrapTracer(provider.getTracer(...args)) });
}

/**
 * A connect span until it fails. It carries its parent's span context, so a
 * span started inside the connect (the `pg.connect` of a pool connect) has the
 * caller's span as parent, and so does the real span.
 */
class PendingConnect implements Span {
  private readonly started = Date.now();
  private readonly attributes: Attributes;
  private readonly parentSpan: Span | undefined;
  private real: Span | undefined;
  private ended = false;
  /** The exception a connect started inside this one exported (pg-pool hands that error on). */
  private childFailure: string | undefined;
  /** This connect failed with that same exception: already exported. */
  private duplicate = false;

  constructor(
    private readonly tracer: Tracer,
    private readonly name: string,
    private readonly options: SpanOptions | undefined,
    private readonly parent: Context,
  ) {
    this.attributes = { ...options?.attributes };
    this.parentSpan = apiTrace.getSpan(parent);
  }

  spanContext(): SpanContext {
    return this.real?.spanContext() ?? this.parentSpan?.spanContext() ?? INVALID_SPAN_CONTEXT;
  }

  /**
   * The real span, started on the first sign of failure (`exception`: the
   * recorded one, if any); undefined when the failure is already exported.
   */
  private fail(exception?: Exception): Span | undefined {
    if (this.real !== undefined || this.duplicate) return this.real;
    if (this.ended) {
      // instrumentation-pg 0.77 reports a failure before it ends the span; one after it would be lost, so it is said (review L3).
      reportOnce('sv12:connect-late-failure', '@staffops/otel-helper-sql: a pg connect span reported a failure after it ended; that failure has no span');
      return undefined;
    }
    const text = exceptionText(exception);
    if (text !== undefined && text === this.childFailure) {
      this.duplicate = true;
      return undefined;
    }
    try {
      this.real = this.tracer.startSpan(this.name, { ...this.options, attributes: this.attributes, startTime: this.options?.startTime ?? this.started }, this.parent);
    } catch (err) {
      // Never into the instrumented call; the loss is reported (failures must be loud).
      reportContained('sv12:connect-span', err, '@staffops/otel-helper-sql: a failed pg connect has no span and no log record (the span could not be started)');
      this.duplicate = true;
    }
    // Only an exported failure stands for the pool connect's (review L1).
    if (this.real !== undefined && this.parentSpan instanceof PendingConnect && text !== undefined) this.parentSpan.childFailure = text;
    return this.real;
  }

  setAttribute(key: string, value: Parameters<Span['setAttribute']>[1]): this {
    if (this.real !== undefined) this.real.setAttribute(key, value);
    else this.attributes[key] = value;
    return this;
  }

  setAttributes(attributes: Attributes): this {
    if (this.real !== undefined) this.real.setAttributes(attributes);
    else Object.assign(this.attributes, attributes);
    return this;
  }

  addEvent(name: string, attributesOrStartTime?: Attributes | TimeInput, startTime?: TimeInput): this {
    this.real?.addEvent(name, attributesOrStartTime, startTime);
    return this;
  }

  addLink(link: Link): this {
    this.real?.addLink(link);
    return this;
  }

  addLinks(links: Link[]): this {
    this.real?.addLinks(links);
    return this;
  }

  setStatus(status: SpanStatus): this {
    (status.code === SpanStatusCode.ERROR ? this.fail() : this.real)?.setStatus(status);
    return this;
  }

  updateName(name: string): this {
    this.real?.updateName(name);
    return this;
  }

  end(endTime?: TimeInput): void {
    this.real?.end(endTime);
    this.ended = true;
  }

  isRecording(): boolean {
    return this.real?.isRecording() ?? !this.ended;
  }

  recordException(exception: Exception, time?: TimeInput): void {
    this.fail(exception)?.recordException(exception, time);
  }
}

/** The text instrumentation-pg records (its sanitized message, a string), else undefined. */
function exceptionText(exception: Exception | undefined): string | undefined {
  if (typeof exception === 'string') return exception;
  return undefined;
}
