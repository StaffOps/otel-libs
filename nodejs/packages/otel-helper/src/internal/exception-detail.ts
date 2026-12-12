/**
 * Exception detail of HTTP, gRPC and framework spans (ADR-014 decision 4,
 * contract task A37, design D15 amendment of 2026-11-19, coordinator rulings
 * R1 and R2).
 *
 * `bindProviders` hands each core instrumentation a forwarding
 * TracerProvider whose spans — recording or not: the instrumentations call
 * the span API without checking — keep status ERROR without a description
 * and an `exception` event with `exception.type` only (at most one per
 * exception object per span); `grpc.error_message` is never written. Two
 * roles:
 *
 * - server — instrumentation-http and instrumentation-grpc SERVER spans,
 *   every instrumentation-express span: at `end()`, one ERROR record on the
 *   helper's log channel (logger `otel-helper`, design D15 "Channel") in the
 *   span's context, **only for a failed span** (R1): HTTP and express — the
 *   span was set ERROR, and for express the error carries no 4xx
 *   `status` / `statusCode`; gRPC — the status is one of the six
 *   server-error ones, `UNKNOWN` for a handler that failed without a code or
 *   threw (task A68).
 *   The first recorded exception's message, type and stack
 *   (else the dropped description, or instrumentation-grpc's
 *   `grpc.error_message` / `grpc.error_name`, without a stack), a
 *   deterministic `error.type` (R2, review N6: HTTP the 5xx status when
 *   known, else the span's `error.type`, else the exception's type; gRPC the
 *   D16 code name, `UNKNOWN` without a code) and the
 *   span's `http.*` / `rpc.*` attributes; none for a cancellation;
 * - client — instrumentation-http and instrumentation-grpc CLIENT spans,
 *   instrumentation-undici: no record (the server explains the failure).
 *
 * instrumentation-grpc's spans also get the semconv v1.45 RPC keys here
 * (`grpc-call.ts`): the record and the span then agree on the status in every
 * `rpc` mode.
 *
 * @internal
 */

import { context as apiContext, SpanKind, SpanStatusCode, trace, type Attributes, type Span, type SpanOptions, type SpanStatus, type Tracer, type TracerProvider } from '@opentelemetry/api';
import { reportContained, reportOnce } from './diagnostics';
import { errorTypeOf, exceptionRecord, FAILURE_LOGGER, isCancellation } from './failure';
import { emitFailureRecord } from './logging';
import { CALLS, GRPC_ERROR_MESSAGE, GRPC_ERROR_NAME, GrpcCall } from './grpc-call';
import { optInMode, type OptInMode } from './semconv';
import { originalSpan, ownSpan } from './spans';
import { ATTR_GRPC_CODE, ATTR_RPC_STATUS_CODE, grpcErrorType, GRPC_SERVER_ERROR_NAMES } from './tracing';

/** How an instrumentation's spans get the server role: by SERVER kind, always (a framework), or never. */
type ServerRole = 'kind' | 'always' | 'never';
/** The instrumentation family of a span: its server rule, and the RPC keys of `grpc`. */
type ServerKind = 'http' | 'express' | 'grpc';

const ROLES: Readonly<Record<string, readonly [ServerRole, ServerKind]>> = {
  '@opentelemetry/instrumentation-http': ['kind', 'http'],
  '@opentelemetry/instrumentation-grpc': ['kind', 'grpc'],
  '@opentelemetry/instrumentation-express': ['always', 'express'],
  '@opentelemetry/instrumentation-undici': ['never', 'http'],
};

/** Span and start attributes copied to a server record (never URL or query keys). */
export const RECORD_KEYS: readonly string[] = [
  'error.type',
  'http.request.method',
  'http.route',
  'http.response.status_code',
  'http.method',
  'http.status_code',
  'rpc.system',
  'rpc.system.name',
  'rpc.service',
  'rpc.method',
  ATTR_RPC_STATUS_CODE,
  ATTR_GRPC_CODE,
  'rpc.response.status_code',
];
const RECORDED = new Set(RECORD_KEYS);
const HTTP_STATUS_KEYS = ['http.response.status_code', 'http.status_code'];
/** Distinct exception values remembered per span (the dedupe of the type-only event). */
const MAX_SEEN = 16;

/** The server role of an instrumentation, or undefined when it is not covered. */
export function serverRole(instrumentationName: string): ServerRole | undefined {
  return Object.prototype.hasOwnProperty.call(ROLES, instrumentationName) ? ROLES[instrumentationName]?.[0] : undefined;
}

type Scalar = string | number | boolean;

function scalar(value: unknown): Scalar | undefined {
  return typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean' ? value : undefined;
}

function int(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isInteger(value) ? value : undefined;
}

/** The integer `status` / `statusCode` an error carries (express / http-errors), else undefined. */
function errorStatus(error: unknown): number | undefined {
  if (typeof error !== 'object' || error === null) return undefined;
  try {
    const holder = error as { status?: unknown; statusCode?: unknown };
    return int(holder.status) ?? int(holder.statusCode);
  } catch {
    return undefined;
  }
}

/** Failures must be loud: once per process and `what`, the type only (an error's text may quote the call). */
function internalFailure(what: string, err: unknown): void {
  let type = 'unknown';
  try {
    type = err instanceof Error ? err.name : typeof err;
  } catch {
    // a hostile value: its type stays unknown
  }
  reportOnce(`a37:${what}`, `could not ${what} on an HTTP or gRPC span`, { reason: type });
}

/** `attributes` with the RPC keys of a gRPC call; as given for another span and when the rule fails. */
function rpcKeys(call: GrpcCall | undefined, attributes: Attributes, start = false): Attributes {
  if (call === undefined) return attributes;
  try {
    return call.map(attributes, start);
  } catch (err) {
    internalFailure('write the semantic-conventions v1.45 RPC keys', err);
    return attributes;
  }
}

/**
 * Applies the A37 rule, and the RPC keys when `call` is given; `server` selects
 * the record rule (undefined: the client rule). Returns the span to use:
 * `span` itself, patched, when it records; for an unsampled server call a span
 * of this call with the same context, because the given one may be shared
 * (`spans.ts`); any other span as it is. Never throws (a frozen span is left
 * as it is).
 */
export function applyExceptionDetail(started: Span, server: ServerKind | undefined, startAttributes?: Attributes, call?: GrpcCall): Span {
  // Nothing is written to an unsampled span, and only a server call writes a record.
  const own = ownSpan(started, server !== undefined);
  if (own === undefined) return originalSpan(started);
  const span = own;
  if (call !== undefined) CALLS.set(span, call);
  const known: Record<string, Scalar> = {};
  const keep = (key: string, value: unknown): void => {
    if (!RECORDED.has(key)) return;
    const v = scalar(value);
    if (v !== undefined) known[key] = v;
  };
  // rpc.grpc.status_code is never taken from the start attributes: a placeholder there, not the call's code.
  for (const [k, v] of Object.entries(startAttributes ?? {})) if (k !== ATTR_GRPC_CODE) keep(k, v);
  const seen: unknown[] = [];
  let failure: { readonly error: unknown } | undefined;
  let dropped: string | undefined;
  let grpcMessage: string | undefined;
  let grpcName: string | undefined;
  let errored = false;
  let cancelled = false;
  let written = false;
  let ended = false;
  let threw = false;
  try {
    const setStatus = span.setStatus.bind(span);
    const setAttribute = span.setAttribute.bind(span);
    const addEvent = span.addEvent.bind(span);
    const end = span.end.bind(span);

    const httpStatus = (): number | undefined => {
      for (const key of HTTP_STATUS_KEYS) {
        const status = int(known[key]);
        if (status !== undefined) return status;
      }
      return undefined;
    };
    const failed = (): boolean => {
      if (server === 'grpc') {
        const status = call?.status();
        if (status !== undefined) return GRPC_SERVER_ERROR_NAMES.has(status);
        return failure !== undefined || grpcMessage !== undefined || errored;
      }
      if (!errored) return false;
      const status = server === 'express' && failure !== undefined ? errorStatus(failure.error) : undefined;
      return !(status !== undefined && status >= 400 && status < 500);
    };
    const recordErrorType = (): string => {
      if (server === 'grpc') {
        const status = call?.status();
        return status === undefined ? 'UNKNOWN' : grpcErrorType(status);
      }
      // Review N6: the 5xx status when known, else the span's error.type, else the exception's type.
      const status = httpStatus() ?? (failure === undefined ? undefined : errorStatus(failure.error));
      if (status !== undefined && status >= 500) return String(status);
      const spanType = known['error.type'];
      if (typeof spanType === 'string' && spanType !== '') return spanType;
      return failure === undefined ? '_OTHER' : errorTypeOf(failure.error);
    };

    /**
     * The status of the call is a fact of the call: it replaces a value the application wrote, and makes a server
     * span ERROR (D16) where instrumentation-grpc sets nothing: a callback error without a code, a handler that threw.
     */
    const writeStatus = (): void => {
      try {
        const status = call?.status();
        if (status === undefined) return;
        setAttribute(ATTR_RPC_STATUS_CODE, status);
        if (server === 'grpc' && !errored && GRPC_SERVER_ERROR_NAMES.has(status)) setStatus({ code: SpanStatusCode.ERROR });
      } catch (err) {
        internalFailure('write rpc.status_code', err);
      }
    };

    const write = (): void => {
      if (written || server === undefined || cancelled) return;
      try {
        if (!failed()) return;
        written = true;
        let body: string;
        let attributes: Record<string, Scalar>;
        if (failure !== undefined) {
          ({ body, attributes } = exceptionRecord(failure.error, errorTypeOf(failure.error)));
        } else {
          const message = dropped ?? grpcMessage;
          if (message === undefined || message === '') return;
          body = message;
          attributes = { 'exception.type': grpcName ?? 'Error', 'exception.message': message };
        }
        const status = call?.status();
        if (status !== undefined) known[ATTR_RPC_STATUS_CODE] = status;
        emitFailureRecord(FAILURE_LOGGER, body, { ...attributes, ...known, 'error.type': recordErrorType() }, trace.setSpan(apiContext.active(), span));
      } catch (err) {
        internalFailure('write an exception record', err);
      }
    };

    span.setStatus = (status: SpanStatus): Span => {
      if (threw) return span;
      if (status.code !== SpanStatusCode.ERROR) {
        setStatus(status);
        return span;
      }
      errored = true;
      if (dropped === undefined && typeof status.message === 'string' && status.message !== '') dropped = status.message;
      setStatus({ code: SpanStatusCode.ERROR });
      return span;
    };
    span.recordException = (exception: Parameters<Span['recordException']>[0], time?: Parameters<Span['recordException']>[1]): void => {
      try {
        if (seen.includes(exception)) return;
        if (seen.length < MAX_SEEN) seen.push(exception);
        if (isCancellation(exception)) cancelled = true;
        else failure ??= { error: exception };
        addEvent('exception', { 'exception.type': errorTypeOf(exception) }, time);
      } catch (err) {
        internalFailure('record an exception event', err);
      }
    };
    // Attribute by attribute: the SDK's setAttributes would call the setAttribute assigned here again.
    const record = (attributes: Attributes): Span => {
      if (threw) return span;
      for (const [key, value] of Object.entries(rpcKeys(call, attributes))) {
        if (key === GRPC_ERROR_MESSAGE) {
          const text = scalar(value);
          if (text !== undefined) grpcMessage = String(text);
          continue;
        }
        if (key === GRPC_ERROR_NAME && scalar(value) !== undefined) grpcName = String(value);
        keep(key, value);
        if (value !== undefined) setAttribute(key, value);
      }
      return span;
    };
    span.setAttribute = (key: string, value: Parameters<Span['setAttribute']>[1]): Span => record({ [key]: value });
    span.setAttributes = record;
    span.end = (endTime?: Parameters<Span['end']>[0]): void => {
      if (threw) return;
      if (!ended) writeStatus();
      ended = true;
      write();
      seen.length = 0;
      failure = undefined;
      end(endTime);
    };
    if (call !== undefined && server === 'grpc') {
      call.threw = (error) => {
        if (ended) return; // it had already answered
        try {
          call.answer({}); // an error without a code: UNKNOWN, what grpc-js sends whatever the error's own code
          span.recordException(error as Parameters<Span['recordException']>[0]);
          span.end();
        } catch (err) {
          internalFailure('end the span of a handler that threw', err);
        }
        threw = true; // what the handler still does with the call (a later callback or end()) comes after the span
      };
    }
  } catch (err) {
    // A frozen span: left as it is, and reported (task A70).
    reportContained('a37:patch', err, 'an HTTP or gRPC span could not be patched: its status code, ERROR status and exception record follow the instrumentation alone');
  }
  return span;
}

/**
 * Forwards every member of `target` not in `own`; methods are bound to
 * `target`, except `constructor` (callers read `tracer.constructor.name`).
 */
export function forwardingProxy<T extends object>(target: T, own: Partial<T>): T {
  return new Proxy(target, {
    get(t, prop) {
      if (Object.prototype.hasOwnProperty.call(own, prop)) return own[prop as keyof T];
      const value: unknown = Reflect.get(t, prop, t);
      return typeof value === 'function' && prop !== 'constructor' ? (value as (...a: unknown[]) => unknown).bind(t) : value;
    },
  });
}

function detailTracer(tracer: Tracer, role: ServerRole, kind: ServerKind, mode: OptInMode): Tracer {
  /** The options to start with, and the rule for the span they start. */
  const prepare = (options: SpanOptions | undefined): readonly [SpanOptions | undefined, (span: Span) => Span] => {
    const isServer = role === 'always' || (role === 'kind' && options?.kind === SpanKind.SERVER);
    const call = kind === 'grpc' ? new GrpcCall(isServer, mode) : undefined;
    const attributes = options?.attributes;
    const start = call === undefined || attributes === undefined ? options : { ...options, attributes: rpcKeys(call, attributes, true) };
    return [start, (span) => applyExceptionDetail(span, isServer ? kind : undefined, start?.attributes, call)];
  };
  const startSpan = (name: string, options?: SpanOptions, ctx?: Parameters<Tracer['startSpan']>[2]): Span => {
    const [start, apply] = prepare(options);
    return apply(tracer.startSpan(name, start, ctx));
  };
  const startActiveSpan = (name: string, ...rest: unknown[]): unknown => {
    // (name, fn) | (name, options, fn) | (name, options, context, fn).
    const fn = rest.pop() as (span: Span) => unknown;
    const [start, apply] = prepare(rest[0] as SpanOptions | undefined);
    const next = rest.length > 0 ? [start, ...rest.slice(1)] : [];
    const target = tracer as unknown as { startActiveSpan(...args: unknown[]): unknown };
    return target.startActiveSpan(name, ...next, (span: Span) => fn(apply(span)));
  };
  return forwardingProxy(tracer, { startSpan, startActiveSpan });
}

/**
 * `provider` for one core instrumentation: the tracers of a covered
 * instrumentation (http, undici, express, grpc) apply the A37 rule; any
 * other name gets `provider` itself. `mode`: the `rpc` mode of gRPC spans.
 */
export function exceptionDetailTracerProvider(provider: TracerProvider, instrumentationName: string, mode: OptInMode = optInMode('rpc')): TracerProvider {
  const entry = Object.prototype.hasOwnProperty.call(ROLES, instrumentationName) ? ROLES[instrumentationName] : undefined;
  if (entry === undefined) return provider;
  const [role, kind] = entry;
  const getTracer = (...args: Parameters<TracerProvider['getTracer']>): Tracer => detailTracer(provider.getTracer(...args), role, kind, mode);
  return forwardingProxy(provider, { getTracer });
}
