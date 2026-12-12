/**
 * A mysql2 `pool.query()` / `pool.execute()` whose pool cannot open a
 * connection (specs/semconv-v1.45 SV12, task SM15, owner ruling Q17 of
 * 2026-12-09).
 *
 * The pool hands the connect error to the callback without a connection, so
 * instrumentation-mysql2, which traces `Connection#query` and `#execute`, sees
 * no query: no span, no record, no point (measured 2026-12-09). The helper
 * wraps `Pool#query` and `Pool#execute` (the promise pool calls them too) and,
 * only for the `getConnection` they make themselves, the callback: when it gets
 * an error and no connection, one CLIENT span is started through the tracer the
 * helper binds to instrumentation-mysql2 — named, timed, coded, recorded and
 * measured like any other mysql2 query span (the call's start time, its
 * context, `db.system.name=mysql`, `db.namespace`, `server.address`,
 * `server.port`, the statement as written) — and failed with the error. When
 * the pool did get a connection the query is upstream's, with its own span:
 * never two. A callback the pool passes to `getConnection` again (it retries an
 * invalid connection) is wrapped once.
 */
import { context as apiContext, SpanKind, SpanStatusCode, type Attributes, type Context, type Tracer } from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';

type Fn = (this: unknown, ...args: unknown[]) => unknown;
type Wrap = (target: unknown, name: string, wrapper: (original: Fn) => Fn) => unknown;
type Unwrap = (target: unknown, name: string) => unknown;

interface PoolCall {
  readonly sql: unknown;
  readonly started: number;
  readonly context: Context;
  readonly pool: unknown;
}

/** The `pool.query()` / `pool.execute()` running now, whose own `getConnection` call is watched. */
let current: PoolCall | undefined;
/** Callbacks already watched (the pool passes one to `getConnection` again after an invalid connection). */
const watched = new WeakSet<object>();

/** Wraps `Pool#query`, `Pool#execute` and `Pool#getConnection` of `prototype`; `tracer` gives the bound tracer at call time. */
export function watchPoolFailures(prototype: unknown, wrap: Wrap, tracer: () => Tracer): void {
  if (typeof prototype !== 'object' || prototype === null) return;
  for (const name of ['query', 'execute']) {
    if (typeof (prototype as Record<string, unknown>)[name] !== 'function') continue;
    wrap(prototype, name, (original) =>
      function poolCall(this: unknown, ...args: unknown[]): unknown {
        const previous = current;
        current = { sql: args[0], started: Date.now(), context: apiContext.active(), pool: this };
        try {
          return original.apply(this, args);
        } finally {
          current = previous;
        }
      });
  }
  if (typeof (prototype as Record<string, unknown>).getConnection !== 'function') return;
  wrap(prototype, 'getConnection', (original) =>
    function getConnection(this: unknown, ...args: unknown[]): unknown {
      const call = current;
      current = undefined; // the call's own getConnection only
      const [cb] = args;
      if (call === undefined || call.pool !== this || typeof cb !== 'function' || watched.has(cb)) return original.apply(this, args);
      const watchedCb = function watchedCallback(this: unknown, err: unknown, connection: unknown, ...rest: unknown[]): unknown {
        if (err !== undefined && err !== null && (connection === undefined || connection === null)) failed(tracer, call, err);
        return (cb as Fn).call(this, err, connection, ...rest);
      };
      watched.add(watchedCb);
      return original.apply(this, [watchedCb, ...args.slice(1)]);
    });
}

/** Undoes {@link watchPoolFailures}. */
export function unwatchPoolFailures(prototype: unknown, unwrap: Unwrap): void {
  if (typeof prototype !== 'object' || prototype === null) return;
  for (const name of ['query', 'execute', 'getConnection']) unwrap(prototype, name);
}

/** The span of a pool call that got no connection. Never throws into the call. */
function failed(tracer: () => Tracer, call: PoolCall, err: unknown): void {
  try {
    const span = tracer().startSpan('mysql', { kind: SpanKind.CLIENT, attributes: attributesOf(call), startTime: call.started }, call.context);
    if (err instanceof Error) span.recordException(err);
    span.setStatus({ code: SpanStatusCode.ERROR, message: err instanceof Error ? err.message : String(err) });
    span.end();
  } catch (cause) {
    reportContained('sv12:mysql2-pool-failure', cause, '@staffops/otel-helper-sql: a mysql2 pool query that got no connection has no span, record or point');
  }
}

function attributesOf(call: PoolCall): Attributes {
  const config = (call.pool as { readonly config?: { readonly connectionConfig?: Record<string, unknown> } }).config?.connectionConfig ?? {};
  const attributes: Attributes = { 'db.system.name': 'mysql' };
  const text = typeof call.sql === 'string' ? call.sql : (call.sql as { readonly sql?: unknown } | null)?.sql;
  if (typeof text === 'string') attributes['db.query.text'] = text;
  if (typeof config.database === 'string' && config.database !== '') attributes['db.namespace'] = config.database;
  if (typeof config.socketPath === 'string' && config.socketPath !== '') {
    attributes['server.address'] = config.socketPath;
  } else {
    attributes['server.address'] = typeof config.host === 'string' && config.host !== '' ? config.host : 'localhost';
    attributes['server.port'] = typeof config.port === 'number' ? config.port : 3306;
  }
  return attributes;
}
