/**
 * The helper's logger (spec JS6, design D-JS6; contract R4 and design D6).
 *
 * Per record, a logger created by {@link createLogger} writes through the
 * OpenTelemetry Logs API of the active setup while it has a logs exporter
 * (OTLP and/or `OTEL_LOGS_EXPORTER=console`, the SDK console exporter), and
 * otherwise — before `setup()`, after `shutdown()`, without an endpoint,
 * with `OTEL_LOGS_EXPORTER=none`, under `OTEL_SDK_DISABLED=true` — writes one
 * JSON line to stdout, never both (D6: no double ingestion). Records are
 * never handed to a provider without a processor, which would drop them.
 *
 * The stdout line has the shape of the Go and Python fallbacks: `time` (RFC
 * 3339, milliseconds, UTC `Z`), `level` (`DEBUG`/`INFO`/`WARN`/`ERROR`),
 * `msg`, `logger` (the name, as Python), `trace_id` and `span_id` when the
 * record is written in a valid span context (contract A23 amendment of
 * 2026-11-11; an attribute of either name is then left out), the record
 * attributes, and `exception` for the first `Error`-valued attribute. Both
 * paths drop records below the level (R4).
 */
import { context as apiContext, isSpanContextValid, SeverityNumber, trace, type AnyValue, type Attributes, type Context, type SpanContext } from '@opentelemetry/api';
import { reportContained } from './diagnostics';
import { typeName } from './env';
import { LOG_LEVELS, type LogLevel } from './log-level';
import { logDestination } from './setup';
import { boundStack, cutText, MAX_STACK, MAX_TEXT } from './text-bound';

/** Attribute values a record may carry; anything else is rendered as text. */
export type LogAttributes = Readonly<Record<string, unknown>>;

/** Options of {@link createLogger}. */
export interface LoggerOptions {
  /** Logger name: the `logger` field on stdout and the instrumentation scope on the OTel path. */
  readonly name: string;
  /**
   * Minimum level. Default: the level the last successful `setup()` resolved
   * (`minimumLogLevel`, else `defaultLogLevel(environment, debug)`; `info`
   * before the first setup), read per record.
   */
  readonly level?: LogLevel | undefined;
}

/** The helper's logger (spec JS6). Its methods never throw. */
export interface Logger {
  readonly name: string;
  debug(message: string, attributes?: LogAttributes): void;
  info(message: string, attributes?: LogAttributes): void;
  warn(message: string, attributes?: LogAttributes): void;
  error(message: string, attributes?: LogAttributes): void;
}

/**
 * Level of a record written through the helper: the logger's four levels plus
 * `trace` (below `debug`) and `fatal` (above `error`), which the pino and
 * winston packages receive. `trace` is below every minimum level, so it
 * is always dropped (Go `NewSlogHandler` drops levels below Debug; Python
 * drops levels below DEBUG by default); `fatal` always passes.
 */
export type RecordLevel = 'trace' | LogLevel | 'fatal';

interface Severity {
  readonly number: SeverityNumber;
  readonly text: string;
  /** The level written on the stdout line (Python `_slog_level`: below INFO DEBUG, CRITICAL ERROR). */
  readonly stdout: LogLevel;
  /** Position against {@link LOG_LEVELS}. */
  readonly rank: number;
}

const SEVERITY: Readonly<Record<RecordLevel, Severity>> = {
  trace: { number: SeverityNumber.TRACE, text: 'TRACE', stdout: 'debug', rank: -1 },
  debug: { number: SeverityNumber.DEBUG, text: 'DEBUG', stdout: 'debug', rank: 0 },
  info: { number: SeverityNumber.INFO, text: 'INFO', stdout: 'info', rank: 1 },
  warn: { number: SeverityNumber.WARN, text: 'WARN', stdout: 'warn', rank: 2 },
  error: { number: SeverityNumber.ERROR, text: 'ERROR', stdout: 'error', rank: 3 },
  fatal: { number: SeverityNumber.FATAL, text: 'FATAL', stdout: 'error', rank: 4 },
};

/** The stdout `level` text of each logger level. */
const STDOUT_TEXT: Readonly<Record<LogLevel, string>> = { debug: 'DEBUG', info: 'INFO', warn: 'WARN', error: 'ERROR' };

/** Keys of the stdout line that record attributes cannot replace (Python: skipped). */
const RESERVED = new Set(['time', 'level', 'msg', 'logger']);
const EXCEPTION = 'exception';
const TRACE_ID = 'trace_id';
const SPAN_ID = 'span_id';

function fail(option: string, why: string): never {
  throw new TypeError(`createLogger(): ${option} ${why}`);
}

/**
 * Creates a logger. Invalid options throw a `TypeError` naming the option
 * (R8: code values fail fast). The logger can be created before `setup()`:
 * destination and default level are read per record.
 */
export function createLogger(options: LoggerOptions): Logger {
  // Typed for callers, checked as unknown (JavaScript callers pass anything).
  const o: unknown = options;
  if (typeof o !== 'object' || o === null) fail('options', `must be an object, got ${typeName(o)}`);
  const { name, level } = o as { name?: unknown; level?: unknown };
  if (typeof name !== 'string' || name.trim() === '') {
    fail('name', `must be a non-empty string, got ${typeof name === 'string' ? JSON.stringify(name) : typeName(name)}`);
  }
  if (level !== undefined && !LOG_LEVELS.includes(level as LogLevel)) {
    fail('level', `must be one of ${LOG_LEVELS.join(', ')}, got ${typeof level === 'string' ? JSON.stringify(level) : typeName(level)}`);
  }
  const fixed = level as LogLevel | undefined;
  const log = (recordLevel: LogLevel) => (message: string, attributes?: LogAttributes): void => {
    emitRecord(name, fixed, recordLevel, message, attributes);
  };
  return Object.freeze({ name, debug: log('debug'), info: log('info'), warn: log('warn'), error: log('error') });
}

function enabled(min: LogLevel, level: RecordLevel): boolean {
  return SEVERITY[level].rank >= LOG_LEVELS.indexOf(min);
}

/**
 * Whether a record at `level` would be written now: `minimum` is a fixed
 * level, `undefined` = the installed one (read per call, as the record is).
 * Lets a bridge skip building a record that would be dropped.
 *
 * @internal For `@staffops/otel-helper-pino` / `-winston` only.
 */
export function recordEnabled(minimum: LogLevel | undefined, level: RecordLevel): boolean {
  return enabled(minimum ?? logDestination().level, level);
}

/**
 * One record handed to {@link emitBridgeRecord} by the pino and winston packages.
 *
 * @internal Not public API: may change in any release.
 */
export interface BridgeRecord {
  /** Logger name: the stdout `logger` field and the instrumentation scope. */
  readonly logger: string;
  /** Fixed minimum level; `undefined` = the installed one. */
  readonly minimum?: LogLevel | undefined;
  readonly level: RecordLevel;
  /** OTel `severityText` (the source's level name); default the level's own text. */
  readonly severityText?: string | undefined;
  /**
   * The body. A string as it is; `undefined`: no OTel body and `msg` `""` on
   * stdout; anything else through the attribute converter — an OTel AnyValue
   * (a map for an object) and its JSON text as the stdout `msg`.
   */
  readonly message: unknown;
  readonly attributes?: LogAttributes | null | undefined;
  /**
   * The record's own error, ahead of the attributes: it is the `exception`
   * (stdout) and the record exception (OTel); `Error` attributes are then
   * written as their stack text under their own key, and an attribute named
   * `exception` is left out on both paths.
   */
  readonly error?: Error | undefined;
  /** Record time (stdout `time`, OTel timestamp): the logging call's, when the bridge captured it; default now. */
  readonly time?: Date | undefined;
  /**
   * The logging call's context (trace correlation). `undefined`: the context
   * active when the record is written (pino writes inside the call); a bridge
   * that may deliver later passes the captured one, else `ROOT_CONTEXT`.
   */
  readonly context?: Context | undefined;
}

/**
 * Writes one bridged record by the per-record rule of {@link emitRecord}
 * (D6): the active setup's Logs API while it has a logs exporter, else one
 * stdout JSON line of the core shape. Never throws.
 *
 * @internal For `@staffops/otel-helper-pino` / `-winston` only.
 */
export function emitBridgeRecord(record: BridgeRecord): void {
  try {
    const { logger, minimum, level, severityText, message, attributes, error, time, context } = record;
    write(logger, minimum, level, severityText, bridgeBody(message), attributes, error, time, context);
  } catch (err) {
    reportEmitFailed(err);
  }
}

/**
 * One record, by the per-record rule (D6). `fixed` is the logger's own level;
 * `undefined` = the installed one. Never throws: a logging call must not
 * break the caller.
 */
export function emitRecord(name: string, fixed: LogLevel | undefined, level: LogLevel, message: unknown, attributes?: LogAttributes | null): void {
  try {
    // The level first: a dropped record's message is never converted (fix round 2, 2026-11-03).
    if (!recordEnabled(fixed, level)) return;
    const text = typeof message === 'string' ? message : safeText(message);
    write(name, fixed, level, undefined, { stdout: text, otel: text }, attributes, undefined, undefined, undefined);
  } catch (err) {
    reportEmitFailed(err);
  }
}

/** A record body: the stdout `msg` text and the OTel body (`undefined` = none). */
interface Body {
  readonly stdout: string;
  /** `AnyValue` admits `undefined`: no body. */
  readonly otel: AnyValue;
}

/** The body of a bridged record (see {@link BridgeRecord.message}). */
function bridgeBody(message: unknown): Body {
  if (typeof message === 'string') return { stdout: message, otel: message };
  if (message === undefined) return { stdout: '', otel: undefined };
  const json = jsonValue(message);
  return { stdout: typeof json === 'string' ? json : JSON.stringify(json), otel: otelValue(message) };
}

function write(
  name: string,
  fixed: LogLevel | undefined,
  level: RecordLevel,
  severityText: string | undefined,
  body: Body,
  attributes: LogAttributes | null | undefined,
  leading: Error | undefined,
  time: Date | undefined,
  context: Context | undefined,
  eventName?: string,
): void {
  const destination = logDestination();
  if (!enabled(fixed ?? destination.level, level)) return;
  const severity = SEVERITY[level];
  const toStdout = (): void => {
    const ids = spanIds(context ?? apiContext.active());
    process.stdout.write(`${stdoutLine(name, severity.stdout, body.stdout, attributes, time ?? new Date(), leading, ids)}\n`);
  };
  if (destination.provider !== undefined) {
    const { attrs, exception } = otelAttributes(attributes, leading);
    let plain: ReturnType<typeof plainException> | undefined;
    try {
      plain = exception === undefined ? undefined : plainException(exception);
    } catch {
      // Unreachable in practice (plainException reads through read()); stdout keeps the record.
      toStdout();
      return;
    }
    destination.provider.getLogger(name).emit({
      severityNumber: severity.number,
      severityText: severityText ?? severity.text,
      ...(eventName === undefined ? {} : { eventName }),
      ...(body.otel === undefined ? {} : { body: body.otel }),
      attributes: attrs,
      ...(time === undefined ? {} : { timestamp: time }),
      ...(plain === undefined ? {} : { exception: plain }),
      ...(context === undefined ? {} : { context }),
    });
    return;
  }
  toStdout();
}

/** The stdout `trace_id` / `span_id` of a record (contract A23 amendment of 2026-11-11). */
export interface StdoutSpanIds {
  readonly traceId: string;
  readonly spanId: string;
}

/** The ids of the span in `ctx` when its span context is valid (recording or not), else `undefined`. */
export function spanIds(ctx: Context): StdoutSpanIds | undefined {
  let spanContext: SpanContext | undefined;
  try {
    spanContext = trace.getSpanContext(ctx);
  } catch {
    return undefined; // a span object whose spanContext() throws: the record is kept, without ids
  }
  if (spanContext === undefined || !isSpanContextValid(spanContext)) return undefined;
  return { traceId: spanContext.traceId, spanId: spanContext.spanId };
}

/**
 * The record of an application span failure (contract design D15, ADR-016
 * and ADR-014): severity ERROR, event name `exception`, `body` as the body,
 * the three `exception.*` attributes set explicitly (sdk-logs would prefer
 * an error's `code` for `exception.type`), in `ctx` (the marked span's
 * context, so the record carries its ids). Same per-record rule as every
 * helper record (D6). Never throws.
 *
 * @internal
 */
export function emitFailureRecord(name: string, body: string, attributes: Readonly<Record<string, string | number | boolean>>, ctx: Context): void {
  try {
    // Every failure record passes here: the body and exception.message have at most 4096 characters
    // (design D15, amendment 2026-12-09, task A71); an A52 text is kept as it is.
    const text = cutText(body);
    const message = attributes['exception.message'];
    const stack = attributes['exception.stacktrace'];
    let bounded = attributes;
    if (typeof message === 'string' && message.length > MAX_TEXT) bounded = { ...bounded, 'exception.message': cutText(message) };
    // A stack an extension adds (recordAttributes, review L6); the helper's own are bounded already and
    // stay below this ceiling (header of at most 4096 + marker, 8 KiB of frames).
    if (typeof stack === 'string' && stack.length > MAX_STACK + MAX_TEXT) bounded = { ...bounded, 'exception.stacktrace': boundStack(stack, typeof message === 'string' ? message : '') };
    write(name, undefined, 'error', undefined, { stdout: text, otel: text }, bounded, undefined, undefined, ctx, 'exception');
  } catch (err) {
    reportEmitFailed(err);
  }
}

/**
 * The helper's own error for attributes that cannot be listed: its fixed text
 * (written by the helper, never an application value) is the only reason an
 * emit failure prints (task A70 rule 1).
 */
class UnlistableAttributes extends TypeError {
  constructor() {
    super('the attributes cannot be listed');
    this.name = 'TypeError';
  }
}

/**
 * Never into the caller: an attribute object that cannot even be listed (a
 * Proxy whose ownKeys trap throws), an SDK error, a synchronous write error.
 * Reported once per error type, with `error_type`; never the error's own text
 * (task A70 rule 1). The helper's fixed reason for unlistable attributes stays.
 */
function reportEmitFailed(err: unknown): void {
  reportContained(
    'logging:emit-failed',
    err,
    'a helper log record could not be written and was dropped',
    err instanceof UnlistableAttributes ? { reason: err.message } : undefined,
  );
}

/** `typeName(value)`, `object` when even that throws (`Array.isArray` of a revoked Proxy). */
function safeTypeName(value: unknown): string {
  try {
    return typeName(value);
  } catch {
    return 'object';
  }
}

/** `value instanceof Error`, false when the prototype lookup throws (a Proxy trap, a revoked Proxy). */
function isError(value: unknown): value is Error {
  try {
    return value instanceof Error;
  } catch {
    return false;
  }
}

/**
 * The record exception handed to the SDK: a plain `{name, message, stack}`
 * (plus a string or number `code`, which the SDK uses as `exception.type`)
 * read through {@link read}, so a hostile getter on the app's Error never
 * runs inside the SDK (its message would reach the emit-failed report).
 */
function plainException(err: Error): { name?: string; message?: string; stack?: string; code?: string | number } {
  const out: { name?: string; message?: string; stack?: string; code?: string | number } = {};
  for (const key of ['name', 'message', 'stack'] as const) {
    const value = read(err, key);
    if (typeof value === 'string') out[key] = value;
  }
  const code = read(err, 'code');
  if (typeof code === 'string' || typeof code === 'number') out.code = code;
  return out;
}

/** `String(value)` that never throws. */
function safeText(value: unknown): string {
  try {
    return String(value);
  } catch {
    return `[${safeTypeName(value)}]`;
  }
}

/** The stdout `exception` text: the stack (Python writes the traceback), else `Name: message`. */
export function errorText(err: Error): string {
  try {
    if (typeof err.stack === 'string' && err.stack !== '') return err.stack;
    return `${safeText(err.name)}: ${safeText(err.message)}`;
  } catch {
    return safeText(err);
  }
}

/** `[Function: name]` (`[Function: anonymous]` without a name), as `util.inspect` writes it. */
function functionText(fn: (...args: never[]) => unknown): string {
  let name = '';
  try {
    name = typeof fn.name === 'string' ? fn.name : '';
  } catch {
    // An exotic name accessor.
  }
  return `[Function: ${name === '' ? 'anonymous' : name}]`;
}

/** Marker for a value whose read or conversion threw. */
function unreadable(kind: string): string {
  return `[unreadable ${kind}]`;
}

/** Returned by {@link read} when the read threw. */
const UNREADABLE: unique symbol = Symbol('unreadable');
const UNREADABLE_ACCESSOR = '[unreadable accessor]';

/** `holder[key]`, or {@link UNREADABLE} when a getter or Proxy trap throws. */
function read(holder: object, key: PropertyKey): unknown {
  try {
    return (holder as Record<PropertyKey, unknown>)[key];
  } catch {
    return UNREADABLE;
  }
}

/** Own enumerable string keys, or `undefined` when listing them throws. */
function keysOf(value: object): string[] | undefined {
  try {
    return Object.keys(value);
  } catch {
    return undefined;
  }
}

/** Nesting limit of a converted attribute value, and its marker (as Go otelslog `convert.go`). */
const MAX_DEPTH = 100;
const MAX_DEPTH_EXCEEDED = '<max-depth-exceeded>';
const CIRCULAR = '[Circular]';

function isPlainObject(value: object): boolean {
  const proto: unknown = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

/** Sets an own data property; `__proto__` is defined, never sent to the prototype setter. */
function define(target: Record<string, unknown>, key: string, value: unknown): void {
  if (key === '__proto__') Object.defineProperty(target, key, { value, enumerable: true, writable: true, configurable: true });
  else target[key] = value;
}

type Mode = 'json' | 'otel';

/**
 * Converts one attribute value for the stdout JSON line (`json`) or an OTLP
 * attribute (`otel`). Shared rules (contract D1 row "Stdout fallback fields"
 * and D-JS14 row "Helper log attribute values", 2026-11-02): an `Error` as its
 * stack, a function as `[Function: name]`, bigint and symbols as text, a
 * `Map` as an object/map with string keys, a `Set` as an array, a cycle as
 * `[Circular]`, nesting deeper than 100 as `<max-depth-exceeded>`, a value
 * whose read throws as `[unreadable …]`. `json`: NaN and ±Infinity as text,
 * other objects by their `toJSON` or own enumerable properties (what
 * `JSON.stringify` writes). `otel`: numbers as they are, `Uint8Array` as
 * bytes, `Date` as ISO 8601 text, plain objects and arrays as maps and
 * arrays, other objects as their JSON text. `ancestors` is the path from the
 * root (push/pop), so a repeated sibling reference is not a cycle.
 */
function convert(value: unknown, mode: Mode, ancestors: object[]): unknown {
  switch (typeof value) {
    case 'string':
    case 'boolean':
      return value;
    case 'number':
      return mode === 'json' && !Number.isFinite(value) ? String(value) : value;
    case 'undefined':
      return null;
    case 'bigint':
    case 'symbol':
      return safeText(value);
    case 'function':
      return functionText(value as (...args: never[]) => unknown);
    default:
      break;
  }
  if (value === null) return null;
  const obj = value as object;
  try {
    if (isError(obj)) return errorText(obj);
    if (mode === 'otel') {
      if (obj instanceof Uint8Array) return obj;
      if (obj instanceof Date) return Number.isNaN(obj.getTime()) ? safeText(obj) : obj.toISOString();
    }
    if (ancestors.includes(obj)) return CIRCULAR;
    if (ancestors.length >= MAX_DEPTH) return MAX_DEPTH_EXCEEDED;
    ancestors.push(obj);
    try {
      return convertObject(obj, mode, ancestors);
    } finally {
      ancestors.pop();
    }
  } catch {
    return unreadable(safeTypeName(value));
  }
}

function convertObject(obj: object, mode: Mode, ancestors: object[]): unknown {
  if (Array.isArray(obj) || obj instanceof Set) {
    const items: unknown[] = Array.isArray(obj) ? (obj as unknown[]) : [...(obj as Set<unknown>)];
    const out: unknown[] = [];
    for (let i = 0; i < items.length; i++) {
      const item = read(items, i);
      out.push(item === UNREADABLE ? UNREADABLE_ACCESSOR : convert(item, mode, ancestors));
    }
    return out;
  }
  const map: Record<string, unknown> = {};
  if (obj instanceof Map) {
    for (const [k, v] of obj as Map<unknown, unknown>) define(map, typeof k === 'string' ? k : safeText(k), convert(v, mode, ancestors));
    return map;
  }
  if (mode === 'otel' && !isPlainObject(obj)) {
    // Go: a struct as `%+v` text; Python: `str()`. Node: its JSON text.
    const json = convert(obj, 'json', ancestors.slice(0, -1));
    return typeof json === 'string' ? json : JSON.stringify(json);
  }
  if (mode === 'json') {
    const toJSON = read(obj, 'toJSON');
    if (toJSON === UNREADABLE) return UNREADABLE_ACCESSOR;
    if (typeof toJSON === 'function') {
      // As JSON.stringify: the toJSON result replaces the value (a throw: caught by convert);
      // a toJSON returning the object itself lists its own keys below.
      const replaced = (toJSON as (key: string) => unknown).call(obj, '');
      if (replaced !== obj) return convert(replaced, mode, ancestors);
    }
  }
  const keys = keysOf(obj);
  if (keys === undefined) return unreadable(safeTypeName(obj));
  for (const key of keys) {
    const item = read(obj, key);
    if (item === undefined && mode === 'json') continue; // JSON.stringify leaves undefined members out
    define(map, key, item === UNREADABLE ? UNREADABLE_ACCESSOR : convert(item, mode, ancestors));
  }
  return map;
}

/** Finite numbers, strings, booleans and null as they are; everything else through {@link convert}. */
function jsonValue(value: unknown): unknown {
  if (typeof value === 'string' || typeof value === 'boolean' || value === null) return value;
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  return convert(value, 'json', []);
}

/** The stdout JSON line of one record (design D6 "Stdout fallback shape"). */
export function stdoutLine(
  name: string,
  level: LogLevel,
  message: string,
  attributes: LogAttributes | null | undefined,
  now: Date,
  leading?: Error,
  ids?: StdoutSpanIds,
): string {
  // `define` keeps a `__proto__` attribute an ordinary field.
  const entry: Record<string, unknown> = { time: now.toISOString(), level: STDOUT_TEXT[level], msg: message, logger: name };
  // Right after `logger` (A23 amendment); an attribute of either name is then left out.
  if (ids !== undefined) {
    entry[TRACE_ID] = ids.traceId;
    entry[SPAN_ID] = ids.spanId;
  }
  // A bridged record's own error (B10d) is the exception; an `exception` attribute is then left out.
  let exception: string | undefined = leading === undefined ? undefined : errorText(leading);
  if (attributes !== undefined && attributes !== null) {
    const keys = keysOf(attributes);
    if (keys === undefined) throw new UnlistableAttributes();
    // Go: an attribute already named `exception` is kept and no error is renamed.
    const renameError = leading === undefined && !keys.includes(EXCEPTION);
    for (const key of keys) {
      const value = read(attributes, key);
      // The first Error is renamed even under a reserved key (A23 fix round, as Go).
      if (renameError && exception === undefined && isError(value)) {
        exception = errorText(value);
        continue;
      }
      if (RESERVED.has(key) || (leading !== undefined && key === EXCEPTION)) continue;
      if (ids !== undefined && (key === TRACE_ID || key === SPAN_ID)) continue;
      define(entry, key, value === UNREADABLE ? UNREADABLE_ACCESSOR : jsonValue(value));
    }
  }
  if (exception !== undefined) define(entry, EXCEPTION, exception);
  return JSON.stringify(entry);
}

/** An OTel attribute value (D-JS14 row "Helper log attribute values", ruled 2026-11-02). */
function otelValue(value: unknown): AnyValue {
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return value;
  return convert(value, 'otel', []);
}

/**
 * The record attributes for the Logs API: the first `Error`-valued attribute
 * becomes the record's `exception` (the SDK writes `exception.type`,
 * `exception.message`, `exception.stacktrace`); `null`/`undefined` are left out.
 * With a `leading` error (a bridged record's own) that one is the
 * exception and `Error` attributes are written as their stack text.
 */
export function otelAttributes(attributes: LogAttributes | null | undefined, leading?: Error): { attrs: Attributes; exception: Error | undefined } {
  const attrs: Attributes = {};
  let exception: Error | undefined = leading;
  if (attributes === undefined || attributes === null) return { attrs, exception };
  const keys = keysOf(attributes);
  if (keys === undefined) throw new UnlistableAttributes();
  for (const key of keys) {
    // A leading error is the exception; an `exception` attribute is then left out (as on stdout).
    if (leading !== undefined && key === EXCEPTION) continue;
    const value = read(attributes, key);
    if (value === UNREADABLE) {
      define(attrs, key, UNREADABLE_ACCESSOR);
      continue;
    }
    if (value === undefined || value === null) continue;
    if (exception === undefined && isError(value)) {
      exception = value;
      continue;
    }
    define(attrs, key, otelValue(value));
  }
  return { attrs, exception };
}
