/**
 * Which span objects the helper may change (specs/semconv-v1.45 SM5).
 *
 * The helper assigns methods on the span of one call. A recording span belongs
 * to that call. A non-recording one may not: an application's no-op
 * TracerProvider can return one shared object for every call. A method
 * assigned there stays, reaches every other user of the object and is wrapped
 * again by the next call, until the calls fail with `RangeError: Maximum call
 * stack size exceeded`.
 *
 * @internal
 */
import { INVALID_SPAN_CONTEXT, trace, type Span } from '@opentelemetry/api';

/** The API's non-recording span class (not exported): what `wrapSpanContext` returns. */
const NON_RECORDING: unknown = Object.getPrototypeOf(trace.wrapSpanContext(INVALID_SPAN_CONTEXT));

/** `span.isRecording()`; a span without the method counts as recording, one whose method throws does not. */
export function isRecording(span: Span): boolean {
  try {
    return typeof (span as Partial<Span>).isRecording !== 'function' || span.isRecording();
  } catch {
    return false; // an application's span class
  }
}

/** The span each span made here stands for. */
const ORIGINALS = new WeakMap<Span, Span>();

/**
 * `span`, or the one it stands for when it was made here for another call: an
 * application's no-op tracer can return the span of the active context. Without
 * this the objects would stack, and an inner call would end the outer one's.
 */
export function originalSpan(span: Span): Span {
  return ORIGINALS.get(span) ?? span;
}

/**
 * A span of one call over `span`, which may be shared: what is assigned to it
 * stays on it and nothing is written to `span`. Any other member is the
 * original's, methods bound to it (private fields, a second copy of the API);
 * a method that returns `span` returns the facade, so a chained call does not
 * leave it. `instanceof` and properties read through it as on the original.
 */
export function facade(span: Span): Span {
  const own = Object.create(null) as object;
  const proxy: Span = new Proxy(own, {
    get(target, prop) {
      if (Object.hasOwn(target, prop)) return Reflect.get(target, prop) as unknown;
      const value: unknown = Reflect.get(span, prop, span);
      if (typeof value !== 'function' || prop === 'constructor') return value;
      return (...args: unknown[]): unknown => {
        const result: unknown = Reflect.apply(value, span, args);
        return result === span ? proxy : result;
      };
    },
    has: (target, prop) => prop in target || prop in span,
    getPrototypeOf: () => Reflect.getPrototypeOf(span),
  }) as unknown as Span;
  return proxy;
}

/**
 * The span a rule may assign methods on: `span` when it records. Otherwise
 * `undefined` (there is nothing to write to), or with `unsampled`, for the
 * rules that also apply to an unsampled call (the correlated failure records),
 * a span of this call with the same context: a new one for the API's own
 * non-recording class, a {@link facade} for any other (an application's, or
 * that of a second copy of the API).
 */
export function ownSpan(span: Span, unsampled: boolean): Span | undefined {
  if (isRecording(span)) return span;
  if (!unsampled) return undefined;
  const original = originalSpan(span);
  const own = Object.getPrototypeOf(original) === NON_RECORDING ? trace.wrapSpanContext(original.spanContext()) : facade(original);
  ORIGINALS.set(own, original);
  return own;
}
