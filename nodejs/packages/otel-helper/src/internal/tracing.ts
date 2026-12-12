/**
 * Sampling, propagation and the debug marker (contract R6, R7, R8,
 * R9; contract design D1 rows "Sampler" and "Propagators", D3, D5, ADR-002,
 * ADR-006; Node design D-JS3, D-JS7). Same rules as the Go helper
 * (`go/tracing.go` buildSampler, `go/health.go`, `go/config.go`
 * parsePropagators, `go/processors.go`) and the Python helper
 * (`tracing.py`, `_propagators.py`, `processors.py`).
 *
 * The helper parses `OTEL_TRACES_SAMPLER` / `_ARG`, the deprecated
 * `OTEL_HELPER_SAMPLE_RATIO` and `OTEL_PROPAGATORS` itself (ADR-001 owned
 * inputs): the sampler must be an object the helper holds, so the health
 * sampler can wrap it. Env values warn and fall back; code values fail fast
 * (R8). Sampler and propagator names are never secrets, so they are echoed
 * (truncated).
 */
import { SpanKind, SpanStatusCode, isSpanContextValid, trace, type Attributes, type Context, type Link, type TextMapPropagator, type Tracer, type TracerProvider } from '@opentelemetry/api';
import { CompositePropagator, W3CBaggagePropagator, W3CTraceContextPropagator } from '@opentelemetry/core';
import {
  AlwaysOffSampler,
  AlwaysOnSampler,
  ParentBasedSampler,
  SamplingDecision,
  TraceIdRatioBasedSampler,
  type Sampler,
  type SamplingResult,
  type Span,
  type SpanProcessor,
} from '@opentelemetry/sdk-trace';
import { reportOnce, truncateValue } from './diagnostics';
import { asciiLower, envValue, PLAIN_DECIMAL, trimWS, typeName, type Warn } from './env';

export const ENV_TRACES_SAMPLER = 'OTEL_TRACES_SAMPLER';
export const ENV_TRACES_SAMPLER_ARG = 'OTEL_TRACES_SAMPLER_ARG';
export const ENV_SAMPLE_RATIO = 'OTEL_HELPER_SAMPLE_RATIO';
export const ENV_PROPAGATORS = 'OTEL_PROPAGATORS';

/** The six sampler names of the OTel SDK environment spec the helper builds. */
export type SamplerName =
  | 'always_on'
  | 'always_off'
  | 'traceidratio'
  | 'parentbased_always_on'
  | 'parentbased_always_off'
  | 'parentbased_traceidratio';

/** The resolved sampler: its name and, for the ratio samplers, the ratio. */
export interface SamplerConfig {
  readonly name: SamplerName;
  /** In [0, 1] for `traceidratio` / `parentbased_traceidratio`; `undefined` otherwise. */
  readonly ratio: number | undefined;
}

/** Propagators the helper links (contract D1 row "Propagators"). */
export type PropagatorName = 'tracecontext' | 'baggage';

export const DEFAULT_SAMPLER: SamplerConfig = Object.freeze({ name: 'parentbased_always_on', ratio: undefined });
const SAMPLER_NAMES: readonly SamplerName[] = [
  'always_on',
  'always_off',
  'traceidratio',
  'parentbased_always_on',
  'parentbased_always_off',
  'parentbased_traceidratio',
];
// Listed by the spec but needing contrib samplers the helper doesn't ship.
const UNSUPPORTED_SAMPLERS: ReadonlySet<string> = new Set(['jaeger_remote', 'parentbased_jaeger_remote', 'xray']);
// Spec propagators the helper does not link (warned as "not supported", not "unknown").
const UNSUPPORTED_PROPAGATORS: ReadonlySet<string> = new Set(['b3', 'b3multi', 'jaeger', 'xray', 'ottrace']);
const DEFAULT_PROPAGATORS: readonly PropagatorName[] = Object.freeze(['tracecontext', 'baggage']);

/** HTTP paths whose server spans are dropped unless `healthPaths` replaces the list (R7, contract D5). */
export const DEFAULT_HEALTH_PATHS: readonly string[] = Object.freeze([
  '/health',
  '/healthz',
  '/ready',
  '/readyz',
  '/live',
  '/livez',
  '/ping',
  '/metrics',
]);

/** A plain decimal in [0, 1] (contract D3); `undefined` otherwise. */
export function parseRatio(raw: string): number | undefined {
  if (!PLAIN_DECIMAL.test(raw)) return undefined;
  const ratio = Number(raw);
  return Number.isFinite(ratio) && ratio <= 1 ? ratio : undefined;
}

/** Code options this module reads (type-checked by {@link checkCodeTracing}). */
export interface TracingCodeOptions {
  readonly sampleRatio?: number | undefined;
  readonly healthPaths?: readonly string[] | undefined;
}

/**
 * Validates the code options of this module (R8: fail fast, naming the
 * option) and returns the normalized values. `sampleRatio`: a number in
 * [0, 1] (NaN rejected). `healthPaths`: an array of ASCII paths starting with
 * `/`, without query, fragment or comma (the Go and Python rule); `[]` traces
 * every path.
 */
export function checkCodeTracing(code: Readonly<Record<string, unknown>>): Partial<Record<keyof TracingCodeOptions, unknown>> {
  const out: Partial<Record<keyof TracingCodeOptions, unknown>> = {};
  const ratio = code.sampleRatio;
  if (ratio !== undefined) {
    if (typeof ratio !== 'number') throw new TypeError(`setup(): sampleRatio must be a number in [0, 1], got ${typeName(ratio)}`);
    if (Number.isNaN(ratio) || ratio < 0 || ratio > 1) throw new TypeError(`setup(): sampleRatio must be a number in [0, 1], got ${String(ratio)}`);
    out.sampleRatio = ratio;
  }
  if (code.healthPaths !== undefined) {
    const paths = code.healthPaths;
    if (!Array.isArray(paths)) throw new TypeError(`setup(): healthPaths must be an array of strings, got ${typeName(paths)}`);
    const list = [...(paths as unknown[])];
    list.forEach((p, i) => {
      if (typeof p !== 'string') throw new TypeError(`setup(): healthPaths item #${String(i + 1)} must be a string, got ${typeName(p)}`);
      // eslint-disable-next-line no-control-regex
      if (!p.startsWith('/') || /[?#,]/.test(p) || !/^[\x00-\x7f]*$/.test(p)) {
        throw new TypeError(
          `setup(): healthPaths item #${String(i + 1)} (${JSON.stringify(p)}) must be ASCII, start with "/" and have no query, fragment or comma`,
        );
      }
    });
    out.healthPaths = Object.freeze(list);
  }
  return out;
}

/**
 * The sampler (R6, contract D3, ADR-002). Precedence: a code `sampleRatio`
 * (any value, 1.0 included — a D1 ruling) → `parentbased_traceidratio`;
 * else `OTEL_TRACES_SAMPLER` / `_ARG`; else, while `OTEL_TRACES_SAMPLER` is
 * unset, the deprecated `OTEL_HELPER_SAMPLE_RATIO` → `parentbased_traceidratio`;
 * else `parentbased_always_on`. Names are trimmed and case-insensitive; an
 * unknown or unsupported name warns and uses the default; an invalid `_ARG`
 * warns and uses 1.0; an invalid alias warns and is ignored.
 */
export function resolveSampler(code: TracingCodeOptions, warn: Warn): SamplerConfig {
  if (code.sampleRatio !== undefined) return Object.freeze({ name: 'parentbased_traceidratio', ratio: code.sampleRatio });
  const raw = envValue(ENV_TRACES_SAMPLER);
  if (raw === undefined) {
    const alias = envValue(ENV_SAMPLE_RATIO);
    if (alias === undefined) return DEFAULT_SAMPLER;
    const ratio = parseRatio(alias);
    if (ratio === undefined) {
      warn('sample ratio is not a number in [0, 1]', { variable: ENV_SAMPLE_RATIO, value: truncateValue(alias), using: 'parentbased_always_on' });
      return DEFAULT_SAMPLER;
    }
    return Object.freeze({ name: 'parentbased_traceidratio', ratio });
  }
  const name = asciiLower(raw);
  if (UNSUPPORTED_SAMPLERS.has(name)) {
    warn('sampler is unsupported by this helper', { variable: ENV_TRACES_SAMPLER, value: truncateValue(raw), using: 'parentbased_always_on' });
    return DEFAULT_SAMPLER;
  }
  const known = SAMPLER_NAMES.find((n) => n === name);
  if (known === undefined) {
    warn(`unknown sampler (valid: ${SAMPLER_NAMES.join(', ')})`, {
      variable: ENV_TRACES_SAMPLER,
      value: truncateValue(raw),
      using: 'parentbased_always_on',
    });
    return DEFAULT_SAMPLER;
  }
  if (known !== 'traceidratio' && known !== 'parentbased_traceidratio') return Object.freeze({ name: known, ratio: undefined });
  return Object.freeze({ name: known, ratio: samplerRatioArg(known, warn) });
}

/** `OTEL_TRACES_SAMPLER_ARG` of a ratio sampler: unset or blank → 1.0; invalid → warning, 1.0. */
function samplerRatioArg(sampler: string, warn: Warn): number {
  const raw = envValue(ENV_TRACES_SAMPLER_ARG);
  if (raw === undefined) return 1;
  const ratio = parseRatio(raw);
  if (ratio === undefined) {
    warn(`sampler argument is not a number in [0, 1] for ${sampler}`, { variable: ENV_TRACES_SAMPLER_ARG, value: truncateValue(raw), using: '1.0' });
    return 1;
  }
  return ratio;
}

/** The SDK sampler of a {@link SamplerConfig} (before the health wrapper). */
export function buildSampler(config: SamplerConfig): Sampler {
  const ratio = (): Sampler => new TraceIdRatioBasedSampler(config.ratio ?? 1);
  switch (config.name) {
    case 'always_on':
      return new AlwaysOnSampler();
    case 'always_off':
      return new AlwaysOffSampler();
    case 'traceidratio':
      return ratio();
    case 'parentbased_always_off':
      return new ParentBasedSampler({ root: new AlwaysOffSampler() });
    case 'parentbased_traceidratio':
      return new ParentBasedSampler({ root: ratio() });
    case 'parentbased_always_on':
      return new ParentBasedSampler({ root: new AlwaysOnSampler() });
  }
}

/**
 * `OTEL_PROPAGATORS` (R8, contract D1 rows "Propagators", "casing / empty
 * tokens" and "Propagator diagnostics"): comma-separated, trimmed, ASCII
 * case-insensitive, empty tokens and duplicates dropped; every token is
 * scanned. `tracecontext` and `baggage` are linked; `none` disables
 * propagation; spec values the helper does not link warn as "not supported",
 * anything else as "unknown", one warning per token; when nothing supported
 * is left the W3C default applies; `none` with other values warns. Every
 * warning names the effective list as `using`. Returns `[]` for `none`.
 */
export function resolvePropagators(warn: Warn): readonly PropagatorName[] {
  const raw = envValue(ENV_PROPAGATORS);
  if (raw === undefined) return DEFAULT_PROPAGATORS;
  const linked: PropagatorName[] = [];
  const skipped: string[] = [];
  let none = false;
  const seen = new Set<string>();
  for (const part of raw.split(',')) {
    const value = asciiLower(trimWS(part));
    if (value === '' || seen.has(value)) continue;
    seen.add(value);
    if (value === 'tracecontext' || value === 'baggage') linked.push(value);
    else if (value === 'none') none = true;
    else skipped.push(value);
  }
  const effective: readonly PropagatorName[] = none ? Object.freeze([]) : linked.length === 0 ? DEFAULT_PROPAGATORS : Object.freeze(linked);
  const using = effective.length === 0 ? 'none' : effective.join(', ');
  for (const value of skipped) {
    const message = UNSUPPORTED_PROPAGATORS.has(value) ? 'propagator not supported by the Node.js helper, ignored' : 'unknown propagator, ignored';
    warn(message, { variable: ENV_PROPAGATORS, value: truncateValue(value), using });
  }
  if (none && (linked.length > 0 || skipped.length > 0)) {
    warn('"none" combined with other propagators; propagation disabled', { variable: ENV_PROPAGATORS, value: truncateValue(raw), using: 'none' });
  }
  return effective;
}

/** The global propagator of the resolved names (`[]`: one that injects and extracts nothing). */
export function buildPropagator(names: readonly PropagatorName[]): TextMapPropagator {
  return new CompositePropagator({
    propagators: names.map((n) => (n === 'tracecontext' ? new W3CTraceContextPropagator() : new W3CBaggagePropagator())),
  });
}

function cutQuery(path: string): string {
  const cut = path.search(/[?#]/);
  return cut >= 0 ? path.slice(0, cut) : path;
}

/**
 * Strips the query and fragment, percent-decodes, lowercases and drops
 * trailing slashes (`/` stays `/`). Decoding follows Go, whose sampler sees
 * the decoded `req.URL.Path` (contract design D1 row "Percent-encoded health
 * paths"): `/%68ealth` and `/health%2F` are health paths. A
 * malformed escape keeps the raw path (Go's server rejects such a request).
 * The decoded path is cut again, as Go's normalization of a decoded `?` does.
 */
export function normalizeHealthPath(path: string): string {
  let p = cutQuery(path);
  if (p.includes('%')) {
    try {
      p = cutQuery(decodeURIComponent(p));
    } catch {
      // Malformed escape: matched as written.
    }
  }
  // ASCII only (contract design D1 row "ASCII case folding", A20).
  p = asciiLower(p);
  while (p.length > 1 && p.endsWith('/')) p = p.slice(0, -1);
  return p;
}

const GRPC_HEALTH_SERVICE = 'grpc.health.v1.Health/';
// instrumentation-grpc 0.300 names spans `grpc.<service>/<method>`
// (`instrumentation.cjs:60, 158, 181`); the helper starts them as
// `<service>/<method>` (contract D1 "gRPC span names", A30).
const UPSTREAM_GRPC_PREFIX = 'grpc.';
// instrumentation-grpc registered outside the helper keeps upstream's name (review L2, 2026-11-08).
const UPSTREAM_GRPC_HEALTH_SERVICE = `${UPSTREAM_GRPC_PREFIX}${GRPC_HEALTH_SERVICE}`;

/**
 * Whether a span name is the gRPC span name of a `grpc.health.v1.Health`
 * method (the whole service: Check, Watch, List): `grpc.health.v1.Health/<method>`,
 * the semconv name the helper gives instrumentation-grpc's spans (contract D1
 * "gRPC span names", A30; the same prefix as Go and Python). A user service in
 * package `health.v1` (span `health.v1.Health/<method>`) is not health.
 * The upstream name `grpc.grpc.health.v1.Health/<method>` still matches: an
 * instrumentation-grpc registered outside the helper keeps it (2026-11-08).
 */
export function isGrpcHealthSpanName(name: string): boolean {
  return name.startsWith(GRPC_HEALTH_SERVICE) || name.startsWith(UPSTREAM_GRPC_HEALTH_SERVICE);
}

/**
 * The semconv name of an instrumentation-grpc span (contract D1 "gRPC span
 * names", A30): semconv v1.45 names an RPC span `{rpc.method}`, the
 * fully-qualified `<package.Service>/<Method>` (`docs/rpc/rpc-spans.md`), as
 * Go otelgrpc and Python do. instrumentation-grpc names it `grpc.` + the
 * path without its leading `/`, so the prefix is removed when the rest is
 * `<service>/<method>`; any other name is returned unchanged.
 */
export function grpcSemconvSpanName(name: string): string {
  if (!name.startsWith(UPSTREAM_GRPC_PREFIX)) return name;
  const rest = name.slice(UPSTREAM_GRPC_PREFIX.length);
  const slash = rest.indexOf('/');
  return slash > 0 && slash < rest.length - 1 ? rest : name;
}

/**
 * A TracerProvider for instrumentation-grpc only: its tracers start every
 * span under {@link grpcSemconvSpanName}, so the sampler, every processor and
 * every exporter see the semconv name (instrumentation-grpc sets `rpc.*`
 * after `startSpan`, so a processor could only rename it in `onEnding`, after
 * the sampler and the processors' `onStart`). Applied to the helper's
 * providers and to a foreign global one alike (the wrapper is bound to the
 * instrumentation). Everything else is forwarded.
 */
export function grpcNamingTracerProvider(provider: TracerProvider): TracerProvider {
  const wrapTracer = (tracer: Tracer): Tracer =>
    new Proxy(tracer, {
      get(target, prop) {
        if (prop === 'startSpan') {
          return (name: string, ...rest: unknown[]): unknown =>
            (target.startSpan as (...a: unknown[]) => unknown).call(target, grpcSemconvSpanName(name), ...rest);
        }
        if (prop === 'startActiveSpan') {
          return (name: string, ...rest: unknown[]): unknown =>
            (target.startActiveSpan as (...a: unknown[]) => unknown).call(target, grpcSemconvSpanName(name), ...rest);
        }
        const value: unknown = Reflect.get(target, prop, target);
        return typeof value === 'function' ? (value as (...a: unknown[]) => unknown).bind(target) : value;
      },
    });
  return new Proxy(provider, {
    get(target, prop) {
      if (prop === 'getTracer') {
        return (...args: Parameters<TracerProvider['getTracer']>): Tracer => wrapTracer(target.getTracer(...args));
      }
      const value: unknown = Reflect.get(target, prop, target);
      return typeof value === 'function' ? (value as (...a: unknown[]) => unknown).bind(target) : value;
    },
  });
}

const ATTR_URL_PATH = 'url.path';
// instrumentation-http 0.300 never sets it; kept as the Go/Python fallback (old HTTP semconv).
const ATTR_HTTP_TARGET = 'http.target';

/**
 * Drops health-check spans and defers everything else to `inner` (contract
 * D5, design D-JS7), wrapping the whole resolved sampler — outside
 * ParentBased, as Go's `healthSampler`. It decides from what the span carries
 * at start: SERVER spans with no parent or a remote one (a probe carrying a
 * sampled `traceparent` is still a probe) whose `url.path` (else
 * `http.target`) is a health path — exact, case-insensitive, trailing slash
 * and query ignored — or whose name is the instrumentation's span name of a
 * `grpc.health.v1.Health` method (`grpc.health.v1.Health/<method>`, the
 * name the helper starts instrumentation-grpc's spans with, A30;
 * instrumentation-grpc sets `rpc.*` only after start, so the name is all the
 * sampler sees); and CLIENT spans of that gRPC service with any parent. A drop keeps the parent's tracestate. Children of a dropped
 * span follow it through ParentBased (the default); a sampler that ignores
 * the parent (`always_on`, `traceidratio`) samples them again. The
 * instrumentation still runs, so the requests stay counted in metrics.
 */
export class HealthCheckSampler implements Sampler {
  private readonly paths: ReadonlySet<string>;

  constructor(
    private readonly inner: Sampler,
    paths: readonly string[] = DEFAULT_HEALTH_PATHS,
  ) {
    this.paths = new Set(paths.map(normalizeHealthPath));
  }

  /** Whether `path` (raw, as received) is one of this sampler's health paths. */
  isHealthPath(path: string): boolean {
    return this.paths.has(normalizeHealthPath(path));
  }

  shouldSample(ctx: Context, traceId: string, spanName: string, spanKind: SpanKind, attributes: Attributes, links: Link[]): SamplingResult {
    const parent = trace.getSpanContext(ctx);
    const valid = parent !== undefined && isSpanContextValid(parent);
    const entry = !valid || parent.isRemote === true;
    const drop =
      (spanKind === SpanKind.SERVER && entry && this.isHealth(spanName, attributes)) ||
      (spanKind === SpanKind.CLIENT && isGrpcHealthSpanName(spanName));
    if (drop) {
      // The parent's tracestate is kept (contract D5); without one the SDK keeps none either.
      return valid && parent.traceState !== undefined
        ? { decision: SamplingDecision.NOT_RECORD, traceState: parent.traceState }
        : { decision: SamplingDecision.NOT_RECORD };
    }
    return this.inner.shouldSample(ctx, traceId, spanName, spanKind, attributes, links);
  }

  private isHealth(name: string, attributes: Attributes): boolean {
    if (isGrpcHealthSpanName(name)) return true;
    const path = attributes[ATTR_URL_PATH] ?? attributes[ATTR_HTTP_TARGET];
    return typeof path === 'string' && this.isHealthPath(path);
  }

  toString(): string {
    return `HealthCheckExcluding{${this.inner.toString()}}`;
  }
}

/**
 * Marks the service's entry spans (no parent, or a remote one) with
 * `debug="true"` (R9, ADR-006) so the Collector's tail sampler keeps the
 * trace. Installed only when debug mode is on in local config (`debug` /
 * `OTEL_HELPER_DEBUG_LEVEL`): the marker is never derived from inbound
 * tracestate or baggage, and the processor never writes tracestate.
 */
export class DebugMarkerProcessor implements SpanProcessor {
  onStart(span: Span): void {
    const parent = span.parentSpanContext;
    if (parent === undefined || parent.isRemote === true) span.setAttribute('debug', 'true');
  }

  onEnd(): void {
    // Nothing to do at end: the attribute is set at start.
  }

  forceFlush(): Promise<void> {
    return Promise.resolve();
  }

  shutdown(): Promise<void> {
    return Promise.resolve();
  }
}

/** The stable status key (semantic conventions v1.45): the canonical name of the code. */
export const ATTR_RPC_STATUS_CODE = 'rpc.status_code';
export const ATTR_RPC_SYSTEM_NAME = 'rpc.system.name';
export const ATTR_RPC_SYSTEM = 'rpc.system';
/** instrumentation-grpc's integer status key, deprecated. */
export const ATTR_GRPC_CODE = 'rpc.grpc.status_code';

/**
 * gRPC statuses that make a SERVER span an error: the RPC semconv server rule
 * (v1.45 `docs/rpc/grpc.md`), as Go otelgrpc (`serverStatus`) and Python
 * (`_utilities.py`) apply it.
 */
export const GRPC_SERVER_ERROR_NAMES: ReadonlySet<string> = new Set(['UNKNOWN', 'DEADLINE_EXCEEDED', 'UNIMPLEMENTED', 'INTERNAL', 'UNAVAILABLE', 'DATA_LOSS']);

/**
 * The canonical gRPC status code names by code, 0 to 16 (`rpc.status_code`, and
 * `error.type` of a failed gRPC span, contract design D16, task A46; the names
 * .NET emits). A static table: `@grpc/grpc-js` is never required here (task A39).
 */
const GRPC_CODE_NAMES: readonly string[] = Object.freeze([
  'OK',
  'CANCELLED',
  'UNKNOWN',
  'INVALID_ARGUMENT',
  'DEADLINE_EXCEEDED',
  'NOT_FOUND',
  'ALREADY_EXISTS',
  'PERMISSION_DENIED',
  'RESOURCE_EXHAUSTED',
  'FAILED_PRECONDITION',
  'ABORTED',
  'OUT_OF_RANGE',
  'UNIMPLEMENTED',
  'INTERNAL',
  'UNAVAILABLE',
  'DATA_LOSS',
  'UNAUTHENTICATED',
]);

/** The `rpc.status_code` of an integer code: the canonical name, a code above 16 as text (as Python and .NET); else undefined. */
export function grpcStatusName(code: unknown): string | undefined {
  return typeof code === 'number' && Number.isInteger(code) && code >= 0 ? (GRPC_CODE_NAMES[code] ?? String(code)) : undefined;
}

/** The `error.type` of a failed call from its status (the name or the code): the canonical name, `_OTHER` for none, `OK` or a code above 16. */
export function grpcErrorType(status: unknown): string {
  const name = typeof status === 'string' ? status : grpcStatusName(status);
  return name !== undefined && name !== 'OK' && GRPC_CODE_NAMES.includes(name) ? name : '_OTHER';
}

/**
 * The status name of a gRPC span: `rpc.status_code`, else from the deprecated
 * integer (SV2). Only a text the helper itself would write counts (a canonical
 * name, a code above 16): an application's own spelling (`Internal`, `13`)
 * says nothing about the status and must not clear its ERROR.
 */
function grpcSpanStatus(attributes: Attributes): string | undefined {
  const name = attributes[ATTR_RPC_STATUS_CODE];
  if (typeof name === 'string' && (GRPC_CODE_NAMES.includes(name) || (/^[1-9][0-9]*$/.test(name) && Number(name) >= GRPC_CODE_NAMES.length))) return name;
  return grpcStatusName(attributes[ATTR_GRPC_CODE]);
}

/** The writable status of an SDK span in `onEnding` (`setStatus` refuses UNSET). */
interface MutableStatus {
  status: { code: SpanStatusCode; message?: string };
}

/**
 * Normalizes gRPC SERVER span status before the span ends (contract D1,
 * 2026-11-02): instrumentation-grpc 0.300 marks every non-OK status
 * ERROR, Go and Python only the six of {@link GRPC_SERVER_ERROR_NAMES}.
 * A gRPC SERVER span (`rpc.system` or `rpc.system.name`) with another status
 * (NOT_FOUND, INVALID_ARGUMENT, …: the client's fault) ends with status
 * UNSET. The status is `rpc.status_code`, which the helper writes just before
 * (`grpc-call.ts`), else the name of `rpc.grpc.status_code` (semconv v1.45
 * SV2). Runs in `onEnding`, so every later processor and exporter (the
 * app's own `spanProcessors` too) sees the same status; an exporter wrapper
 * would leave those processors with the upstream ERROR. The span's
 * attributes are kept.
 *
 * Then a gRPC CLIENT or SERVER span still ERROR gets `error.type`
 * = {@link grpcErrorType} of that status, only when it has none
 * (design D16, R12, task A46); a SERVER span without a status gets
 * `UNKNOWN`, the status grpc-js sends, and keeps its ERROR. instrumentation-grpc sets no status on a
 * callback-form (unary, client-streaming) error without a code, on either
 * side: the helper makes the SERVER span ERROR before this runs
 * (`exception-detail.ts`, task A68); the CLIENT span stays Unset, without
 * `error.type` (documented gap).
 */
export class GrpcServerStatusProcessor implements SpanProcessor {
  onStart(): void {
    // Decided at end, from the status code the instrumentation set.
  }

  onEnding(span: Span): void {
    // Runs inside span.end() on the app's RPC path: never throws.
    try {
      if (span.status.code !== SpanStatusCode.ERROR || (span.kind !== SpanKind.SERVER && span.kind !== SpanKind.CLIENT)) return;
      const attrs = span.attributes;
      if (attrs[ATTR_RPC_SYSTEM] !== 'grpc' && attrs[ATTR_RPC_SYSTEM_NAME] !== 'grpc') return;
      const status = grpcSpanStatus(attrs);
      const server = span.kind === SpanKind.SERVER;
      if (server && status !== undefined && !GRPC_SERVER_ERROR_NAMES.has(status)) {
        // Also clears an app's own setStatus(ERROR) on such a span (contract D1 row "gRPC server span status").
        (span as unknown as MutableStatus).status = { code: SpanStatusCode.UNSET };
        return;
      }
      if (attrs['error.type'] !== undefined) return;
      // A SERVER span still ERROR without a status: the handler failed without a code, and
      // grpc-js sends UNKNOWN (serverErrorToStatus), as Go records it. `_OTHER` for a status text that is none.
      const codeless = server && status === undefined && attrs[ATTR_RPC_STATUS_CODE] === undefined;
      span.setAttribute('error.type', codeless ? 'UNKNOWN' : grpcErrorType(status));
    } catch (err) {
      // A frozen or exotic span keeps its status and attributes.
      reportOnce('grpc:status-processor', 'the status and error.type of a gRPC span could not be set; such spans keep what the instrumentation wrote. The calls are not affected', {
        reason: err instanceof Error ? err.name : typeof err,
      });
    }
  }

  onEnd(): void {
    // Nothing to do: the status is fixed in onEnding.
  }

  forceFlush(): Promise<void> {
    return Promise.resolve();
  }

  shutdown(): Promise<void> {
    return Promise.resolve();
  }
}
