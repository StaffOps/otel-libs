/**
 * Disabled tracers (specs/scope-filter SF1–SF7, SF10; design SF-D4, SF-D6.c,
 * SF-D9, SF-D11; task SFT6).
 *
 * The code option `disabledTracers` lists tracer-name patterns. The helper's
 * forwarding TracerProvider (the API global, `forwarding.ts`) asks the
 * {@link TracerMatcher} of the active setup before it hands out a tracer: a
 * matching name gets {@link DISABLED_TRACER}, whose spans record nothing and
 * carry the parent's span context, so a span started under one keeps the
 * original parent, and so do an injected `traceparent` and log records (SF3).
 *
 * Matching is the contract glob of `disabledMetrics` (`globMatch`: `*` any run
 * of characters, `/` and `.` included; `?` exactly one code point; everything
 * else literal; anchored; case-sensitive) on the tracer name only. A name
 * starting with {@link PROTECTED_PREFIX} is never disabled (SF10).
 *
 * @internal
 */
import { context as contextApi, INVALID_SPAN_CONTEXT, isSpanContextValid, trace, type Context, type Span, type SpanOptions, type Tracer } from '@opentelemetry/api';
import { report } from './diagnostics';
import { trimWS, typeName } from './env';
import { globMatch } from './metrics-endpoint';

/** The helper's own instrumentation scopes (ADR-018 R9, semconv SM14): never disabled (SF10, SF-D11). */
export const PROTECTED_PREFIX = 'StaffOps.OtelHelper.';
/** The glob of the protected names, for the setup-time intersection warning. */
export const PROTECTED_PATTERN = `${PROTECTED_PREFIX}*`;

/**
 * Validates the code option `disabledTracers` (R8, SF5): an array of strings.
 * Each index is read once (a hole is `undefined`, not a string). Returns a
 * frozen copy; `undefined` when not set.
 */
export function checkCodeDisabledTracers(value: unknown): readonly string[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value)) throw new TypeError(`setup(): disabledTracers must be an array of strings, got ${typeName(value)}`);
  const list = value as unknown[];
  const copy: string[] = [];
  for (let i = 0; i < list.length; i++) {
    const item = list[i];
    if (typeof item !== 'string') throw new TypeError(`setup(): disabledTracers item #${String(i + 1)} must be a string, got ${typeName(item)}`);
    copy.push(item);
  }
  return Object.freeze(copy);
}

/** The usable patterns: trimmed with the contract set, blank items dropped, duplicates collapsed (SF5). */
export function normalizeTracerPatterns(patterns: readonly string[] | undefined): readonly string[] {
  const out: string[] = [];
  for (const raw of patterns ?? []) {
    const item = trimWS(raw);
    if (item !== '' && !out.includes(item)) out.push(item);
  }
  return Object.freeze(out);
}

/**
 * The name a pattern is matched against: a string as it is; `undefined` or
 * `null` (an untyped caller's `getTracer()`) as `''`, the scope name the OTLP
 * exporter writes for it, so `*` disables it (as Python's falsy names);
 * `undefined` (never matched) for any other value.
 */
function matchedName(name: unknown): string | undefined {
  if (typeof name === 'string') return name;
  return name === undefined || name === null ? '' : undefined;
}

/**
 * Which tracer names are disabled. Immutable, and keeps no per-name state:
 * the forwarding provider caches the decision per tracer and per setup, so
 * nothing grows with the names libraries choose.
 */
export class TracerMatcher {
  readonly patterns: readonly string[];

  constructor(patterns: readonly string[]) {
    this.patterns = Object.freeze([...patterns]);
  }

  /** A pattern matches `name` and `name` is not protected (SF2, SF10). Version, schema URL and attributes do not count. */
  disabled(name: unknown): boolean {
    const n = matchedName(name);
    if (n === undefined || n.startsWith(PROTECTED_PREFIX)) return false;
    return this.patterns.some((p) => globMatch(p, n));
  }
}

/** The matcher of `patterns`; `undefined` when no usable item is left (SF1: nothing changes then). */
export function buildTracerMatcher(patterns: readonly string[] | undefined): TracerMatcher | undefined {
  const usable = normalizeTracerPatterns(patterns);
  return usable.length === 0 ? undefined : new TracerMatcher(usable);
}

/**
 * Whether some name matches both patterns (design SF-D4): a walk over the
 * product of their automata, on code points. A state is a position in each
 * pattern; a step consumes one character both sides accept, and a `*` may also
 * be skipped. At most `(|a| + 1) * (|b| + 1)` states are visited.
 */
export function globIntersect(a: string, b: string): boolean {
  const p = Array.from(a);
  const q = Array.from(b);
  const width = q.length + 1;
  const seen = new Uint8Array((p.length + 1) * width);
  const stack = [0];
  seen[0] = 1;
  const push = (i: number, j: number): void => {
    const k = i * width + j;
    if (seen[k] === 0) {
      seen[k] = 1;
      stack.push(k);
    }
  };
  for (let k = stack.pop(); k !== undefined; k = stack.pop()) {
    const i = Math.floor(k / width);
    const j = k % width;
    if (i === p.length && j === q.length) return true;
    if (i < p.length && p[i] === '*') push(i + 1, j);
    if (j < q.length && q[j] === '*') push(i, j + 1);
    const x = p[i];
    const y = q[j];
    if (x === undefined || y === undefined) continue; // one side is at its end
    // One common character: a literal on both sides must be the same.
    if (x !== '*' && x !== '?' && y !== '*' && y !== '?' && x !== y) continue;
    push(x === '*' ? i : i + 1, y === '*' ? j : j + 1);
  }
  return false;
}

/**
 * The INFO line and the setup-time warnings of SF7 (design SF-D9; fixed
 * substrings of SF-D8), for a setup whose TracerProvider is the helper's and
 * whose traces are on. The patterns come from code and are not secrets.
 */
export function reportTracerPatterns(matcher: TracerMatcher): void {
  report(`disabled tracers: ${matcher.patterns.map((p) => JSON.stringify(p)).join(', ')}`, undefined, { origin: 'helper', level: 'info' });
  for (const pattern of matcher.patterns) {
    const text = JSON.stringify(pattern);
    if (pattern.replace(/\*/g, '') === '') {
      report(`tracer pattern ${text} disables every tracer except the helper's own ${PROTECTED_PATTERN} scopes`);
    }
    if (globIntersect(pattern, PROTECTED_PATTERN)) {
      report(`tracer pattern ${text} can match a ${PROTECTED_PATTERN} name; that helper scope stays enabled`);
    }
  }
}

/** The SF7 warning of a setup whose global TracerProvider is not the helper's: the option cannot take effect. */
export function reportForeignTracerProvider(replaceGlobals: boolean): void {
  const hint = replaceGlobals ? '' : ' (pass replaceGlobals: true to replace it)';
  report(`disabledTracers has no effect: the global TracerProvider is not the helper's${hint}`);
}

/** A new non-recording span with the parent's span context; an invalid one for a root request or no valid parent (SF3). */
function disabledSpan(options: SpanOptions | undefined, parent: Context): Span {
  // Truthy, as the SDK tracer and the API's NoopTracer read `root`.
  if (options?.root) return trace.wrapSpanContext(INVALID_SPAN_CONTEXT);
  const sc = trace.getSpanContext(parent);
  return trace.wrapSpanContext(sc !== undefined && isSpanContextValid(sc) ? sc : INVALID_SPAN_CONTEXT);
}

/**
 * The tracer of a disabled name (design SF-D6.c): the API's `NoopTracer`
 * behavior, with a new span object every time (never the parent span, so no
 * wrapper patches a span another call owns). `startActiveSpan` takes the
 * API's argument forms and activates the span over the given or active context.
 * Stateless: one instance serves every disabled name.
 */
export const DISABLED_TRACER: Tracer = Object.freeze({
  startSpan(_name: string, options?: SpanOptions, context?: Context): Span {
    return disabledSpan(options, context ?? contextApi.active());
  },
  startActiveSpan(_name: string, ...rest: unknown[]): unknown {
    // (name, fn) | (name, options, fn) | (name, options, context, fn), as the API's NoopTracer.
    let options: SpanOptions | undefined;
    let ctx: Context | undefined;
    let fn: unknown;
    if (rest.length === 1) [fn] = rest;
    else if (rest.length === 2) [options, fn] = rest as [SpanOptions | undefined, unknown];
    else if (rest.length >= 3) [options, ctx, fn] = rest as [SpanOptions | undefined, Context | undefined, unknown];
    if (typeof fn !== 'function') return undefined;
    const parent = ctx ?? contextApi.active();
    const span = disabledSpan(options, parent);
    return contextApi.with(trace.setSpan(parent, span), fn as (span: Span) => unknown, undefined, span);
  },
}) as Tracer;
