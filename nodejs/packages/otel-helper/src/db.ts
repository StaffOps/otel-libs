/**
 * `@staffops/otel-helper/internal/db` — NOT public API (Node design D-JS9).
 * The database-span rules the opt-in instrumentation
 * packages `@staffops/otel-helper-sql` and `@staffops/otel-helper-redis`
 * share — and `@staffops/otel-helper-aws`, whose DynamoDB
 * spans are database spans and whose ERROR status follows the same rule — so
 * the rules have one implementation and not a copy per package. Those packages peer-depend on
 * the core at the same version; this entry may change in any release, so
 * applications must not import it.
 *
 * - {@link dbTracerProvider}: the TracerProvider each contrib DB
 *   instrumentation is bound to. An ERROR status keeps its code and drops the
 *   description (contract D1 row "DB error status": the description is
 *   the server's error text, which can quote a value); when the span has no
 *   `error.type`, the response status code from the optional hooks
 *   (`-redis` the reply code, `-sql` the SQLSTATE / MySQL error number,
 *   design D16) becomes `db.response.status_code` and `error.type`, else
 *   `error.type` is `_OTHER`; the legacy `db.system` on the span-start
 *   attributes; an optional span-name rule; an optional attribute sanitizer
 *   (`-aws`); optionally (`-sql`, ADR-014, task A36) a type-only
 *   `exception` event and one correlated ERROR record on the helper's log
 *   channel per failed span.
 * - {@link dbMeterProvider}: the legacy key on synchronous measurements, the
 *   semconv v1.45 name of a renamed pool metric, and a generation guard (an
 *   instrument created before the latest bind records nothing;
 *   instrumentation-pg moves its pool max between instrument generations on
 *   every re-bind).
 * - {@link legacyKeysMode}: `OTEL_SEMCONV_STABILITY_OPT_IN` database mode,
 *   read once per process by the first DB instrumentation factory call.
 *
 * Members the wrappers do not change (`forceFlush`, `getDelegate`, anything a
 * later API adds) are forwarded to the wrapped object.
 *
 * @internal
 * @packageDocumentation
 */
import { context as apiContext, SpanStatusCode, trace, type Attributes, type SpanKind, type Context, type Meter, type MeterProvider, type Span, type SpanOptions, type SpanStatus, type Tracer, type TracerProvider } from '@opentelemetry/api';
import { errorTypeOf, exceptionRecord, FAILURE_LOGGER } from './internal/failure';
import { reportOnce } from './internal/diagnostics';
import { emitFailureRecord } from './internal/logging';
import { RENAMED_METRICS } from './internal/metrics-endpoint';
import { ENV_SEMCONV_OPT_IN } from './internal/semconv';
import { originalSpan, ownSpan } from './internal/spans';

/** @internal */
export { ENV_SEMCONV_OPT_IN, optInMode, type OptInMode } from './internal/semconv';
/** @internal */
export { isRecording } from './internal/spans';
/** @internal */
export const ATTR_DB_SYSTEM_NAME = 'db.system.name';
/** @internal */
export const ATTR_DB_SYSTEM = 'db.system';

/**
 * `db.system.name` (semconv v1.45) → legacy `db.system` (v1.26) for the
 * systems the opt-in packages instrument. The values are identical (Go maps
 * the same pairs: `ext/otelsql` `systemAttributes`, redisotel `db.system`);
 * an unknown value is copied as it is.
 *
 * @internal
 */
export const LEGACY_DB_SYSTEM: Readonly<Record<string, string>> = Object.freeze({
  postgresql: 'postgresql',
  mysql: 'mysql',
  redis: 'redis',
  // A30: semconv v1.45 `db.system.name` aws.dynamodb is the legacy `db.system` dynamodb.
  'aws.dynamodb': 'dynamodb',
});

const ATTR_DB_QUERY_TEXT = 'db.query.text';
const ATTR_DB_OPERATION_NAME = 'db.operation.name';
const ATTR_DB_STATEMENT = 'db.statement';

// The contract trim set (design D1 "Trimmed character set") and ASCII-only
// case folding (D1 "ASCII case folding"), as the core resolver.
const LEADING = /^[ \t\n\r\v\f]+/;
const TRAILING = /[ \t\n\r\v\f]+$/;

function token(raw: string): string {
  return raw.replace(LEADING, '').replace(TRAILING, '').replace(/[A-Z]+/g, (m) => m.toLowerCase());
}

/**
 * Whether the legacy `db.system` key is emitted: yes unless the value holds
 * `database` without `database/dup` (Go `legacyKeysEnabled`, Python). Unset, empty or without database tokens: yes (the helper default is
 * `http,database/dup`).
 *
 * @internal
 */
export function legacyKeysEnabled(value: string | undefined = process.env[ENV_SEMCONV_OPT_IN]): boolean {
  if (value === undefined) return true;
  const tokens = new Set(value.split(',').map(token));
  return tokens.has('database/dup') || !tokens.has('database');
}

let legacyKeys: boolean | undefined;

/**
 * The database mode, read once per process by the first caller (the first
 * `sqlInstrumentation()` or `redisInstrumentation()`, as Go reads it at its
 * first `otelsql.Open`).
 *
 * @internal
 */
export function legacyKeysMode(): boolean {
  legacyKeys ??= legacyKeysEnabled();
  return legacyKeys;
}

/**
 * `attributes` plus the legacy `db.system` when they carry `db.system.name`
 * and no `db.system`.
 *
 * @internal
 */
export function withLegacyKey<A extends Attributes | undefined>(attributes: A): A;
export function withLegacyKey(attributes: Attributes | undefined): Attributes | undefined {
  if (attributes === undefined) return undefined;
  const name = attributes[ATTR_DB_SYSTEM_NAME];
  if (typeof name !== 'string' || attributes[ATTR_DB_SYSTEM] !== undefined) return attributes;
  return { ...attributes, [ATTR_DB_SYSTEM]: LEGACY_DB_SYSTEM[name] ?? name };
}

/** `attributes` plus the legacy `db.statement` (a copy of `db.query.text`) when it has none. */
function withLegacyStatement(attributes: Attributes): Attributes {
  const text = attributes[ATTR_DB_QUERY_TEXT];
  if (text === undefined || attributes[ATTR_DB_STATEMENT] !== undefined) return attributes;
  return { ...attributes, [ATTR_DB_STATEMENT]: text };
}

/** Forwards every member of `target` not in `own`; methods are bound to `target`. */
function forwarding<T extends object>(target: T, own: Partial<T>): T {
  return new Proxy(target, {
    get(t, prop) {
      if (Object.prototype.hasOwnProperty.call(own, prop)) return own[prop as keyof T];
      const value: unknown = Reflect.get(t, prop, t);
      return typeof value === 'function' ? (value as (...a: unknown[]) => unknown).bind(t) : value;
    },
  });
}

/**
 * Options of {@link dbTracerProvider}.
 *
 * @internal
 */
export interface DbTracerOptions {
  /** Copy `db.system.name` into the legacy `db.system` at span start. */
  readonly legacyKeys: boolean;
  /**
   * With `legacyKeys`, also copy `db.query.text` into the legacy
   * `db.statement`, at span start and on a later `setAttribute`/`setAttributes`
   * (instrumentation-pg sets it after start) — `-redis` and `-sql`, contract
   * D1 "Redis legacy keys in dup mode" (A30) and its 2026-11-06 extension to
   * SQL: Python contrib writes both in `database/dup`.
   */
  readonly legacyStatement?: boolean | undefined;
  /**
   * The span kind from the requested one and the span-start attributes
   * (`-aws`: every AWS SDK call span is CLIENT, contract D1 "AWS service
   * attribute values", 2026-11-06). Default: unchanged.
   */
  readonly spanKind?: ((requested: SpanKind | undefined, attributes: Attributes | undefined) => SpanKind | undefined) | undefined;
  /** The span name from the requested one and the span-start attributes (default: unchanged). */
  readonly spanName?: ((requested: string, attributes: Attributes | undefined) => string) | undefined;
  /**
   * The response status code in a dropped ERROR description (`-redis`: the
   * reply's leading code, `WRONGTYPE`): set as `db.response.status_code` and
   * `error.type`. Unset (`-sql`) or none found: `error.type`
   * `_OTHER`.
   */
  readonly responseStatusCode?: ((description: string) => string | undefined) | undefined;
  /**
   * The accepted response status code carried by a recorded exception (`-sql`
   * pg: instrumentation-pg's sanitized message `... (code: <SQLSTATE>)`,
   * always recorded before `setStatus`; contract design D16, task A44). Read
   * in `recordException`; the first code found is kept for the span's ERROR
   * status. Must return only an accepted code (the attribute is bounded) and
   * never throw (a throw counts as no code).
   */
  readonly exceptionStatusCode?: ((exception: unknown) => string | undefined) | undefined;
  /**
   * The accepted response status code of the failure being recorded right
   * now (`-sql` mysql2: the error object held while upstream ends the span;
   * D16, A44). Read once per `setStatus(ERROR)`, after
   * {@link exceptionStatusCode}'s code and before {@link responseStatusCode}.
   * Same rules as {@link exceptionStatusCode}.
   */
  readonly pendingStatusCode?: (() => string | undefined) | undefined;
  /**
   * When a failed span already carries `db.response.status_code` and no
   * `error.type`, copy it into `error.type` (`String(value)`, as Python) and
   * look up no code of its own (`-sql`, design D16: semconv's DB `error.type`
   * SHOULD match the status code). Unset (`-redis`, A26; `-aws`): the hooks
   * decide, as before.
   */
  readonly copyPresetStatusCode?: boolean | undefined;
  /**
   * The attributes actually recorded (`-aws`): applied to
   * the span-start attributes (after the legacy key) and to every
   * `setAttribute`/`setAttributes`, so a value it removes never reaches the
   * span, its processors or its exporter. Applied once to each batch. `present`: the attributes already on
   * the span, `undefined` at its start. Unset: attributes unchanged.
   */
  readonly sanitizeAttributes?: ((attributes: Attributes, present?: Attributes) => Attributes) | undefined;
  /**
   * ADR-014 (task A36, `-sql`): a recorded exception becomes an `exception`
   * event with `exception.type` only, and the first `setStatus(ERROR)` hands
   * one ERROR record to the helper's log channel (design D15 "Channel":
   * logger `otel-helper`), in the span's context (recording or not): the
   * detail of the recorded exception object, else of {@link pendingError},
   * else the status message as body. Unset (`-redis`, `-aws`): unchanged.
   */
  readonly exceptionRecords?: boolean | undefined;
  /**
   * With {@link exceptionRecords}: the `exception.type` of a recorded
   * exception (`-sql` pg: the name in instrumentation-pg's sanitized text).
   * Undefined or a throw: the D15 rule (`errorTypeOf`).
   */
  readonly exceptionType?: ((exception: unknown) => string | undefined) | undefined;
  /**
   * With {@link exceptionRecords}: the error object of the failure being
   * recorded now (`-sql` mysql2: the held error), read in `setStatus(ERROR)`
   * before {@link pendingStatusCode} clears it. Never throws (a throw counts
   * as none).
   */
  readonly pendingError?: (() => unknown) | undefined;
}

/** `read()`, or undefined when it throws (a status-code getter never breaks the instrumented call). */
function safeCode(read: () => string | undefined): string | undefined {
  try {
    const code = read();
    return typeof code === 'string' ? code : undefined;
  } catch {
    return undefined;
  }
}

/**
 * `span.setStatus` keeps an ERROR code and drops its description. When the
 * span has no `error.type` it gets one (only if absent, contract design D16):
 * with `copyPresetStatusCode` (set by `-sql` only), a `db.response.status_code`
 * already on the span is copied (semconv: the DB `error.type` SHOULD match it);
 * else the first accepted code of
 * `exceptionStatusCode`, `pendingStatusCode` or `responseStatusCode` becomes
 * both `db.response.status_code` and `error.type`; else `_OTHER` (semconv: the
 * fallback value when no specific type is known), so the failure stays
 * classifiable (2026-11-03, N1).
 * With `sanitizeAttributes`, `setAttribute`/`setAttributes` record only what it returns.
 * Returns the span to use: an unsampled one is left as it is (it may be shared,
 * `internal/spans.ts`) or, with `exceptionRecords`, replaced by a span of this
 * call with the same context.
 */
function wrapSpan(started: Span, opts: DbTracerOptions, startSystem?: unknown): Span {
  const own = ownSpan(started, opts.exceptionRecords === true);
  if (own === undefined) return originalSpan(started);
  const span = own;
  const original = span.setStatus.bind(span);
  const statusCode = opts.responseStatusCode;
  const exceptionCode = opts.exceptionStatusCode;
  const pendingCode = opts.pendingStatusCode;
  const copyPreset = opts.copyPresetStatusCode === true;
  // The code a recorded exception carried (pg records it before setStatus).
  let captured: string | undefined;
  const records = opts.exceptionRecords === true;
  // A36: the recorded exception (its type, and the object when it is not a string), and whether the record was written.
  let recorded: { readonly type: string; readonly error: unknown } | undefined;
  let written = false;
  try {
    // The status wrapper first: the description drop (A25) never depends on recordException.
    span.setStatus = (status: SpanStatus): Span => {
      if (status.code !== SpanStatusCode.ERROR) {
        original(status);
        return span;
      }
      original({ code: SpanStatusCode.ERROR });
      const record = records && !written;
      // The held error before pendingStatusCode clears its slot (A36).
      const held = record ? readPending(opts.pendingError) : undefined;
      // Read once per ERROR status, whether or not it is used (the slot behind it is per call).
      const pending = pendingCode === undefined ? undefined : safeCode(pendingCode);
      const attributes = (span as { readonly attributes?: Attributes }).attributes;
      // What the span gets (an unsampled span keeps none, so the record is given these values).
      let statusValue = attrText(attributes?.['db.response.status_code']);
      let typeValue = attrText(attributes?.['error.type']);
      if (attributes?.['error.type'] === undefined) {
        const preset = copyPreset ? attributes?.['db.response.status_code'] : undefined;
        if (preset !== undefined) {
          typeValue = attrText(preset) ?? '_OTHER';
          span.setAttribute('error.type', typeValue);
        } else {
          const code = captured ?? pending ?? (statusCode === undefined ? undefined : safeCode(() => statusCode(status.message ?? '')));
          if (code !== undefined) span.setAttribute('db.response.status_code', code);
          span.setAttribute('error.type', code ?? '_OTHER');
          statusValue = code;
          typeValue = code ?? '_OTHER';
        }
      }
      if (record) {
        written = true;
        const db: Record<string, string> = {};
        const system = attributes?.[ATTR_DB_SYSTEM_NAME] ?? startSystem;
        if (typeof system === 'string') db[ATTR_DB_SYSTEM_NAME] = system;
        if (statusValue !== undefined) db['db.response.status_code'] = statusValue;
        if (typeValue !== undefined) db['error.type'] = typeValue;
        writeRecord(span, status, recorded, held, db);
      }
      return span;
    };
    const typeOnly = records && typeof span.addEvent === 'function';
    if ((exceptionCode !== undefined || typeOnly) && typeof span.recordException === 'function') {
      const recordException = span.recordException.bind(span);
      const addEvent = typeOnly ? span.addEvent.bind(span) : undefined;
      span.recordException = (exception: Parameters<Span['recordException']>[0], time?: Parameters<Span['recordException']>[1]): void => {
        if (exceptionCode !== undefined) captured ??= safeCode(() => exceptionCode(exception));
        if (addEvent === undefined) {
          recordException(exception, time);
          return;
        }
        // ADR-014 (A36): the type only; the detail goes to the record at setStatus(ERROR).
        const type = recordedType(exception, opts.exceptionType);
        recorded ??= { type, error: typeof exception === 'string' ? undefined : exception };
        try {
          addEvent('exception', { 'exception.type': type }, time);
        } catch {
          // Never into the instrumented call.
        }
      };
    }
    const statement = opts.legacyKeys && opts.legacyStatement === true;
    if (opts.sanitizeAttributes !== undefined || statement) {
      const setAttribute = span.setAttribute.bind(span);
      const record = (attributes: Attributes): Span => {
        let batch = attributes;
        if (statement && batch[ATTR_DB_QUERY_TEXT] !== undefined && (span as { readonly attributes?: Attributes }).attributes?.[ATTR_DB_STATEMENT] === undefined) {
          batch = withLegacyStatement(batch);
        }
        batch = sanitized(opts, batch, (span as { readonly attributes?: Attributes }).attributes);
        for (const [k, v] of Object.entries(batch)) if (v !== undefined) setAttribute(k, v);
        return span;
      };
      span.setAttribute = (key: string, value: Parameters<Span['setAttribute']>[1]): Span => record({ [key]: value });
      // The sanitized batch, attribute by attribute (each once, through the original setAttribute).
      span.setAttributes = record;
    }
  } catch {
    // A frozen span: left as it is.
  }
  return span;
}

/** `rule()`; when it throws, `fallback` and one line per process and `what` (the error's type only): never into the instrumented call. */
function contained<T>(what: string, fallback: T, rule: () => T): T {
  try {
    return rule();
  } catch (err) {
    reportOnce(`db:contained:${what}`, `a span rule failed on an instrumented call: ${what}. The calls are not affected`, { reason: err instanceof Error ? err.name : typeof err });
    return fallback;
  }
}

/** The sanitized batch; nothing when the rule fails: what it did not check may be data. */
function sanitized(opts: DbTracerOptions, batch: Attributes, present?: Attributes): Attributes {
  const sanitize = opts.sanitizeAttributes;
  return sanitize === undefined ? batch : contained('span attributes are missing', {}, () => sanitize(batch, present));
}

/** The `exception.type` of a recorded exception: the hook's value, else the D15 rule. */
function recordedType(exception: unknown, hook: DbTracerOptions['exceptionType']): string {
  if (hook !== undefined) {
    const type = safeCode(() => hook(exception));
    if (type !== undefined && type !== '') return type;
  }
  return errorTypeOf(exception);
}

/** A scalar attribute value as text (`String(value)`, as Python), else undefined. */
function attrText(value: unknown): string | undefined {
  return typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean' ? String(value) : undefined;
}

/** `pendingError()`, or undefined when there is none or it throws. */
function readPending(pendingError: DbTracerOptions['pendingError']): unknown {
  if (pendingError === undefined) return undefined;
  try {
    return pendingError();
  } catch {
    return undefined;
  }
}

/**
 * The A36 record of a failed DB span (ADR-014), in its context: the recorded
 * exception object, else the held error, gives the body, the D15 type and
 * the stack; else the status message is the body (with the recorded type,
 * or `Error`) and there is no stack. `db` (`db.system.name`, and the
 * span's `db.response.status_code` / `error.type`) is added, so DB records
 * can be told apart. No error and no message: no record. Never throws.
 */
function writeRecord(span: Span, status: SpanStatus, recorded: { readonly type: string; readonly error: unknown } | undefined, held: unknown, db: Readonly<Record<string, string>>): void {
  try {
    const error = recorded?.error ?? held;
    let body: string;
    let attributes: Record<string, string>;
    if (error !== undefined && error !== null) {
      ({ body, attributes } = exceptionRecord(error, recorded?.type ?? errorTypeOf(error)));
    } else {
      if (typeof status.message !== 'string' || status.message === '') return;
      body = status.message;
      attributes = { 'exception.type': recorded?.type ?? 'Error', 'exception.message': body };
    }
    emitFailureRecord(FAILURE_LOGGER, body, { ...attributes, ...db }, trace.setSpan(apiContext.active(), span));
  } catch {
    // Never into the instrumented call (emitFailureRecord reports its own failures).
  }
}

function spanOptions(options: SpanOptions | undefined, opts: DbTracerOptions): SpanOptions | undefined {
  if (options?.attributes === undefined) return options;
  let attributes = opts.legacyKeys ? withLegacyKey(options.attributes) : options.attributes;
  if (opts.legacyKeys && opts.legacyStatement === true) attributes = withLegacyStatement(attributes);
  attributes = sanitized(opts, attributes);
  const { spanKind } = opts;
  const kind = spanKind === undefined ? options.kind : contained('the span kind is the instrumentation\'s', options.kind, () => spanKind(options.kind, options.attributes));
  if (attributes === options.attributes && kind === options.kind) return options;
  return { ...options, attributes, ...(kind === undefined ? {} : { kind }) };
}

function dbTracer(tracer: Tracer, opts: DbTracerOptions): Tracer {
  const { spanName: rename } = opts;
  const name = (requested: string, options: SpanOptions | undefined): string =>
    rename === undefined ? requested : contained('the span name is the instrumentation\'s', requested, () => rename(requested, options?.attributes));
  const startSpan = (spanName: string, options?: SpanOptions, context?: Context): Span =>
    wrapSpan(tracer.startSpan(name(spanName, options), spanOptions(options, opts), context), opts, options?.attributes?.[ATTR_DB_SYSTEM_NAME]);
  const startActiveSpan = (spanName: string, ...rest: unknown[]): unknown => {
    // (name, fn) | (name, options, fn) | (name, options, context, fn).
    const fn = rest.pop() as (span: Span) => unknown;
    const options = rest[0] as SpanOptions | undefined;
    const next: unknown[] = rest.length > 0 ? [spanOptions(options, opts), ...rest.slice(1)] : [];
    const start = tracer as unknown as { startActiveSpan(...args: unknown[]): unknown };
    return start.startActiveSpan(name(spanName, options), ...next, (span: Span) => fn(wrapSpan(span, opts, options?.attributes?.[ATTR_DB_SYSTEM_NAME])));
  };
  return forwarding(tracer, { startSpan, startActiveSpan });
}

/**
 * A TracerProvider whose tracers apply {@link DbTracerOptions} and drop ERROR descriptions.
 *
 * @internal
 */
export function dbTracerProvider(provider: TracerProvider, opts: DbTracerOptions): TracerProvider {
  const getTracer = (...args: Parameters<TracerProvider['getTracer']>): Tracer => dbTracer(provider.getTracer(...args), opts);
  return forwarding(provider, { getTracer });
}

/**
 * Options of {@link dbMeterProvider}.
 *
 * @internal
 */
export interface DbMeterOptions {
  /** Copy `db.system.name` into the legacy `db.system` on every synchronous measurement. */
  readonly legacyKeys: boolean;
  /** False once a newer bind replaced this one: its instruments then record nothing. */
  readonly current: () => boolean;
  /**
   * Instrument names whose measurements lose `db.operation.name` (owner ruling
   * R1 of 2026-12-01: no derived operation name on the SQL
   * `db.client.operation.duration`; instrumentation-pg copies the first word of
   * the text). Unset: kept (Redis: its command name is not derived from a text).
   */
  readonly withoutOperationName?: readonly string[] | undefined;
}

type Recorder = (value: number, attributes?: Attributes, context?: Context) => void;

/** `attributes` without `db.operation.name` (the same object when it has none). */
function withoutOperationName(attributes: Attributes | undefined): Attributes | undefined {
  if (attributes === undefined || !(ATTR_DB_OPERATION_NAME in attributes)) return attributes;
  return Object.fromEntries(Object.entries(attributes).filter(([key]) => key !== ATTR_DB_OPERATION_NAME));
}

function guarded(record: Recorder, opts: DbMeterOptions, dropOperationName: boolean): Recorder {
  return (value, attributes, context) => {
    if (!opts.current()) return;
    const kept = dropOperationName ? withoutOperationName(attributes) : attributes;
    record(value, opts.legacyKeys ? withLegacyKey(kept) : kept, context);
  };
}

function dbMeter(meter: Meter, opts: DbMeterOptions): Meter {
  const sync = <I extends object>(instrument: I, method: 'add' | 'record', name: string): I => {
    const original = (instrument as Record<string, Recorder | undefined>)[method];
    if (original === undefined) return instrument;
    const dropOperationName = opts.withoutOperationName?.includes(name) === true;
    return forwarding(instrument, { [method]: guarded(original.bind(instrument), opts, dropOperationName) } as Partial<I>);
  };
  // Observable instruments report through callbacks the instrumentation
  // registers itself: passed through (none of the wrapped contribs uses them).
  return forwarding(meter, {
    createCounter: (n, o) => sync(meter.createCounter(n, o), 'add', n),
    createUpDownCounter: (n, o) => sync(meter.createUpDownCounter(RENAMED_METRICS.get(n) ?? n, o), 'add', n),
    createHistogram: (n, o) => sync(meter.createHistogram(n, o), 'record', n),
    createGauge: (n, o) => sync(meter.createGauge(n, o), 'record', n),
  });
}

/**
 * A MeterProvider whose meters apply {@link DbMeterOptions}.
 *
 * @internal
 */
export function dbMeterProvider(provider: MeterProvider, opts: DbMeterOptions): MeterProvider {
  const getMeter = (...args: Parameters<MeterProvider['getMeter']>): Meter => dbMeter(provider.getMeter(...args), opts);
  return forwarding(provider, { getMeter });
}
