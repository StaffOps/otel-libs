/**
 * `db.client.operation.duration` of pg and mysql2 (specs/semconv-v1.45 SV8,
 * SV-D10): one point when upstream ends a query span, sampled or not, in that
 * span's context. instrumentation-mysql2 records no metric; instrumentation-pg's
 * histogram is muted, because it is recorded in the caller's context, counts a
 * rejected promise query as a success and has no `db.response.status_code`
 * (owner ruling, 2026-12-08).
 *
 * - Name, unit, description and buckets are instrumentation-pg's. The labels
 *   are the contract's SQL set: the span-start `db.system.name`,
 *   `db.namespace`, `server.address` and `server.port` (and the legacy
 *   `db.system` of `dbMeterProvider`); on a failure `error.type` and, with a
 *   code of the server, `db.response.status_code`, as on the span.
 * - What ended and how is read from upstream's own calls on a span of this
 *   call (the core's `facade`), never from the span's attributes or status,
 *   which a span processor of the application may also set. Nothing is written
 *   to the span, so a shared no-op span collects no wrappers.
 * - No span end, no point: the event forms of both drivers can leave their span
 *   open (nodejs/HOW-TO.md, "SQL").
 */
import { context, SpanStatusCode, trace, ValueType, type Attributes, type Histogram, type Meter, type MeterProvider, type MetricOptions, type Span, type TracerProvider } from '@opentelemetry/api';
import { reportOnce, SQL_SCOPE } from '@staffops/otel-helper/internal/contrib';
import { ATTR_DB_SYSTEM_NAME, errorTypeOf, facade, SCHEMA_URL } from '@staffops/otel-helper/internal/db';
import { withSocketAddress } from './address';
import { startedCall, type QueryCall } from './calls';
import { forwarding } from './forwarding';
import type { Library } from './libraries';
import { ROW_VALUE_MESSAGE, withoutText } from './row-values';
import { holdingPgError, mysql2PendingError, mysqlStatusCode, pgExceptionType, pgStatusCode } from './status-codes';

export const OPERATION_DURATION = 'db.client.operation.duration';
/** The scope of the instruments this package owns (SV-D11). */
export const SCOPE = SQL_SCOPE;

/** As instrumentation-pg creates it (a test compares the two). */
const DURATION_OPTIONS: MetricOptions = {
  description: 'Duration of database client operations.',
  unit: 's',
  valueType: ValueType.DOUBLE,
  advice: { explicitBucketBoundaries: [0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10] },
};

/** The span-start attributes that are labels. */
const LABELS = [ATTR_DB_SYSTEM_NAME, 'db.namespace', 'server.address', 'server.port'] as const;

/** The instrument of the latest meter bind of each library (per process, as the contrib instances). */
const durations = new Map<Library, Histogram>();

/**
 * Creates the instrument on every meter bind of `instance`, after upstream's
 * own: a bind that throws keeps the previous instrument, as the registry keeps
 * its generation. An upstream instrument of the same name is never recorded
 * on, so there is one point per query; upstream's others (pg's pool) are.
 */
export function ownDuration(library: Library, instance: { setMeterProvider(provider: MeterProvider): void }, version: string): void {
  const bind = instance.setMeterProvider.bind(instance);
  instance.setMeterProvider = (provider: MeterProvider): void => {
    bind(withoutDuration(provider));
    durations.set(library, provider.getMeter(SCOPE, version, { schemaUrl: SCHEMA_URL }).createHistogram(OPERATION_DURATION, DURATION_OPTIONS));
  };
}

/** `provider` with a {@link OPERATION_DURATION} histogram that records nothing. */
function withoutDuration(provider: MeterProvider): MeterProvider {
  const getMeter = (...args: Parameters<MeterProvider['getMeter']>): Meter => {
    const meter = provider.getMeter(...args);
    return forwarding(meter, {
      createHistogram: (name, options) => (name === OPERATION_DURATION ? { record: () => undefined } : meter.createHistogram(name, options)),
    });
  };
  return forwarding(provider, { getMeter });
}

/** Whether upstream starts a query span with `name`: every span of mysql2, `pg.query*` of pg (not its connect spans). */
export function isQuerySpan(library: Library, name: string): boolean {
  return library === 'mysql2' || name.startsWith('pg.query');
}

/**
 * `provider` (the one with every other span rule) whose `startSpan` times the
 * query and writes the address of a Unix socket. Both instrumentations start
 * every span through `startSpan`.
 */
export function durationTracerProvider(provider: TracerProvider, library: Library): TracerProvider {
  return forwarding(provider, {
    getTracer: (...args) => {
      const tracer = provider.getTracer(...args);
      return forwarding(tracer, {
        startSpan: (name, options, ctx) => {
          const start = performance.now();
          const addressed = withSocketAddress(library, options);
          const span = tracer.startSpan(name, addressed, ctx);
          return isQuerySpan(library, name) ? timed(library, span, addressed?.attributes, start) : span;
        },
      });
    },
  });
}

/** A span of this call over `span` that records the point, once, when the query ends. */
function timed(library: Library, span: Span, startAttributes: Attributes | undefined, start: number): Span {
  const own = facade(span);
  const call: QueryCall = { span: own, callbackOnly: false, settling: false, deferred: false, row: undefined };
  let failure: Attributes | undefined;
  let pgCode: string | undefined;
  let ended = false;
  own.recordException = (exception, time) => {
    if (ended || call.row === 'converted') return;
    // The type only: the `code` of an error the application threw is no SQLSTATE.
    const reported = call.row === 'incomplete' ? `PostgreSQL error of type '${pgExceptionType(exception) ?? 'Error'}' occurred (code: UNKNOWN)` : exception;
    pgCode ??= pgStatusCode(reported);
    span.recordException(reported, time);
  };
  own.setStatus = (status) => {
    if (ended) return own; // a failure reported now belongs to another query
    if (status.code !== SpanStatusCode.ERROR) {
      span.setStatus(status);
      return own;
    }
    if (call.row === 'converted') return own;
    // The held mysql2 error before the core's setStatus clears its slot.
    failure ??= failureLabels(library === 'pg' ? pgCode : mysqlStatusCode(mysql2PendingError()));
    const forwarded = call.row === 'incomplete' ? { ...status, message: ROW_VALUE_MESSAGE } : status;
    // pg: the query's error object for the core's A36 record (its stack), held while the status goes on.
    if (library === 'pg') holdingPgError(pgRecordError(call), () => span.setStatus(forwarded));
    else span.setStatus(forwarded);
    return own;
  };
  own.end = (...args) => {
    // mysql2 pool queries: upstream also ends the span on the first OK packet, the callback comes after the last.
    if (call.callbackOnly && !call.settling && failure === undefined) {
      call.deferred = true;
      return;
    }
    if (!ended) {
      ended = true;
      record(library, span, (performance.now() - start) / 1000, startAttributes, failure);
    }
    span.end(...args);
  };
  startedCall(call);
  return own;
}

/**
 * The error object of a failed pg query for its record: as pg gave it, or,
 * when a rejected row value came first (`incomplete`), a copy without its text
 * (`withoutText`: the message is {@link ROW_VALUE_MESSAGE}, the frames are kept).
 */
function pgRecordError(call: QueryCall): unknown {
  const { error } = call;
  if (error === undefined || error === null) return undefined;
  return call.row === 'incomplete' ? withoutText(Object(error) as object) : error;
}

function failureLabels(code: string | undefined): Attributes {
  return code === undefined ? { 'error.type': '_OTHER' } : { 'error.type': code, 'db.response.status_code': code };
}

/** Never throws into the query: a lost point is reported. */
function record(library: Library, span: Span, seconds: number, startAttributes: Attributes | undefined, failure: Attributes | undefined): void {
  try {
    const labels: Attributes = {};
    for (const key of LABELS) {
      const value = startAttributes?.[key];
      if (value !== undefined) labels[key] = value;
    }
    durations.get(library)?.record(seconds, { ...labels, ...failure }, trace.setSpan(context.active(), span));
  } catch (err) {
    pointLost(library, errorTypeOf(err));
  }
}

/** Error types reported apart; a further one shares a key, so the once-keys stay bounded. */
const MAX_REASONS = 64;
const reasons = new Set<string>();

function pointLost(library: Library, reason: string): void {
  if (reasons.size < MAX_REASONS) reasons.add(reason);
  reportOnce(
    `sv8:duration:${library}:${reasons.has(reason) ? reason : '*'}`,
    `@staffops/otel-helper-sql: a ${OPERATION_DURATION} point of a ${library} query could not be recorded; the queries are not affected`,
    { reason },
  );
}
