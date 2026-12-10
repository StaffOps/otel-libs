/**
 * The TracerProvider and MeterProvider `@staffops/otel-helper-sql` binds each
 * contrib instrumentation to.
 *
 * The wrappers themselves live in the core's internal entry
 * `@staffops/otel-helper/internal/db` (shared with `-redis`): an ERROR status keeps its code and drops the description
 * (contract D1 row "DB error status": the database's error text can quote
 * a statement value; Go XSAM otelsql sets an empty description, Python's
 * `ext.sql` drops it the same way; the `exception` event is semconv-defined
 * and kept), `error.type` `_OTHER` when absent, the legacy `db.system`
 * (design D-JS9), and the meter generation guard (an instrument created
 * before the latest bind records nothing: instrumentation-pg re-creates its
 * instruments on every `setMeterProvider` and moves the pool `max` between
 * them, which through the helper's forwarding MeterProvider read 0 after a
 * re-setup). This module adds the query span names (`querySpanTracerProvider`,
 * design D16, task A57) and the response status codes of failed queries (`status-codes.ts`, design
 * D16, task A44: pg through the recorded exception, mysql2 through the held
 * error), and the ADR-014 exception records (task A36: pg's event keeps the
 * type from its sanitized text, the record's body is the status message —
 * instrumentation-pg hands the span no error object, so no stack trace;
 * mysql2's record is the held error's message, type and stack), and
 * the duration points (`duration.ts`, specs/semconv-v1.45 SV8).
 */
import { context as apiContext, trace as apiTrace, type Attributes, type Context, type Span, type SpanOptions, type Tracer, type TracerProvider } from '@opentelemetry/api';
import { reportOnce } from '@staffops/otel-helper/internal/contrib';
import { ATTR_DB_SYSTEM_NAME, dbTracerProvider as coreDbTracerProvider, isRecording } from '@staffops/otel-helper/internal/db';
import { forwarding } from './forwarding';
import { durationTracerProvider, isQuerySpan } from './duration';
import type { Library } from './libraries';
import { mysql2PendingError, mysql2PendingStatusCode, pgExceptionType, pgPendingError, pgStatusCode } from './status-codes';
import { querySpanName, querySummary } from './summary';

export { dbMeterProvider, type DbMeterOptions } from '@staffops/otel-helper/internal/db';

/** Which contrib instrumentation's spans {@link querySpanTracerProvider} names. */
export type QuerySpans = 'pg' | 'mysql2';

/** The summary (or '') and the name of a query span from its start attributes (design D16, A57). */
function queryName(requested: string, attributes: Attributes | undefined): { readonly name: string; readonly summary: string } {
  const summary = querySummary(attributes?.['db.query.text'], attributes?.[ATTR_DB_SYSTEM_NAME]);
  return { name: summary === '' ? querySpanName(attributes) || requested : summary, summary };
}

/**
 * Names query spans per semconv v1.45 (contract design D16, amendment of
 * 2026-12-01, task A57): `db.query.summary` (from `db.query.text`,
 * {@link querySummary}) as the name, else {@link querySpanName}. mysql2 starts
 * every span (all are queries) with the text; instrumentation-pg starts its
 * query spans as `pg.query:<first word> <db>` and sets the text right after
 * (`handleConfigQuery`), so those start with the fallback name and are
 * renamed when `db.query.text` arrives. `pg.connect` and `pg-pool.connect`
 * keep their names. Sits under the core wrapper, so it sees the attributes
 * after the legacy-key copies.
 */
export function querySpanTracerProvider(provider: TracerProvider, spans: QuerySpans): TracerProvider {
  const wrapTracer = (tracer: Tracer): Tracer => {
    const startSpan = (name: string, options?: SpanOptions, context?: Context): Span => {
      if (!isQuerySpan(spans, name)) return tracer.startSpan(name, options, context);
      let named: ReturnType<typeof queryName>;
      let start: SpanOptions | undefined;
      try {
        named = queryName(name, options?.attributes);
        start = named.summary === '' ? options : { ...options, attributes: { ...options?.attributes, 'db.query.summary': named.summary } };
      } catch (err) {
        namingFailed(err);
        return tracer.startSpan(name, options, context); // never into the instrumented call
      }
      const span = tracer.startSpan(named.name, start, context);
      // An unsampled span has no name to change, and the object may be shared (core `internal/spans.ts`).
      if (named.summary === '' && isRecording(span)) watchText(span, spans === 'pg' ? 'postgresql' : 'mysql');
      return span;
    };
    // (name, fn) | (name, options, fn) | (name, options, context, fn): started through startSpan, so named the same way.
    const startActiveSpan = ((name: string, ...rest: unknown[]): unknown => {
      const fn = rest.pop() as (span: Span) => unknown;
      const options = rest[0] as SpanOptions | undefined;
      const parent = (rest[1] as Context | undefined) ?? apiContext.active();
      const span = startSpan(name, options, parent);
      return apiContext.with(apiTrace.setSpan(parent, span), fn, undefined, span);
    }) as Tracer['startActiveSpan'];
    return forwarding(tracer, { startSpan, startActiveSpan });
  };
  return forwarding(provider, { getTracer: (...args: Parameters<TracerProvider['getTracer']>): Tracer => wrapTracer(provider.getTracer(...args)) });
}

/** Failures must be loud: one report per process when a query span cannot be named (A57). */
function namingFailed(err: unknown): void {
  reportOnce('a57:span-name', '@staffops/otel-helper-sql: a SQL query span could not be named from its statement; it keeps the instrumentation\'s name', {
    reason: err instanceof Error ? err.name : typeof err,
  });
}

/** Renames `span` by the summary of the first `db.query.text` set on it after the start (`system`: when the span has none). */
function watchText(span: Span, system: string): void {
  try {
    const setAttribute = span.setAttribute.bind(span);
    const setAttributes = span.setAttributes.bind(span);
    let done = false;
    const seen = (attributes: Attributes): void => {
      if (done || attributes['db.query.text'] === undefined) return;
      done = true;
      try {
        const own = (span as { readonly attributes?: Attributes }).attributes;
        const summary = querySummary(attributes['db.query.text'], own?.[ATTR_DB_SYSTEM_NAME] ?? system);
        if (summary === '') return;
        setAttribute('db.query.summary', summary);
        span.updateName(summary);
      } catch (err) {
        namingFailed(err); // never into the instrumented call
      }
    };
    span.setAttribute = (key: string, value: Parameters<Span['setAttribute']>[1]): Span => {
      setAttribute(key, value);
      seen({ [key]: value });
      return span;
    };
    span.setAttributes = (attributes: Attributes): Span => {
      setAttributes(attributes);
      seen(attributes);
      return span;
    };
  } catch {
    // A frozen span: left as it is.
  }
}

/** Options of {@link dbTracerProvider}. */
export interface DbTracerOptions {
  /** Copy `db.system.name` into the legacy `db.system` at span start. */
  readonly legacyKeys: boolean;
  /** Name the query spans of this instrumentation ({@link querySpanTracerProvider}); unset: names unchanged. */
  readonly querySpans?: QuerySpans | undefined;
  /**
   * Where a failed query's response status code is read (D16, A44): `pg` from
   * the recorded exception, `mysql2` from the held error. Unset: none
   * (`error.type=_OTHER`).
   */
  readonly statusCodes?: 'pg' | 'mysql2' | undefined;
  /** Record `db.client.operation.duration` when a query span of this instrumentation ends (`duration.ts`). */
  readonly duration?: Library | undefined;
}

/** A TracerProvider whose tracers apply {@link DbTracerOptions} and drop ERROR descriptions (core `internal/db`). */
export function dbTracerProvider(provider: TracerProvider, opts: DbTracerOptions): TracerProvider {
  const inner = opts.querySpans === undefined ? provider : querySpanTracerProvider(provider, opts.querySpans);
  const spans = coreDbTracerProvider(inner, {
    legacyKeys: opts.legacyKeys,
    // The legacy db.statement next to db.query.text in the legacy-keys mode (A30, ruling Q5, 2026-11-06).
    legacyStatement: true,
    exceptionStatusCode: opts.statusCodes === 'pg' ? pgStatusCode : undefined,
    pendingStatusCode: opts.statusCodes === 'mysql2' ? mysql2PendingStatusCode : undefined,
    // A db.response.status_code already on the span becomes its error.type (D16, as Python).
    copyPresetStatusCode: true,
    // ADR-014 (A36): type-only exception event, one correlated ERROR record per failed span.
    exceptionRecords: true,
    exceptionType: opts.statusCodes === 'pg' ? pgExceptionType : undefined,
    // The error object behind the record's stack: mysql2's held error, pg's from the query seam (SM10 follow-up).
    pendingError: opts.statusCodes === 'mysql2' ? mysql2PendingError : opts.statusCodes === 'pg' ? pgPendingError : undefined,
  });
  return opts.duration === undefined ? spans : durationTracerProvider(spans, opts.duration);
}
