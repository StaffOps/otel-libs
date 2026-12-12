/**
 * The row-value rule (`row-values.ts`) for pg: which rejected queries failed
 * only because a type parser threw. pg hands the instrumentation that error like
 * any other, and upstream hands the helper no error at all, so two seams are
 * needed, each behind a check that falls back to upstream's behaviour (an ERROR
 * span) with one WARN line:
 *
 * - `Query.prototype` of the application's pg (`Client.Query`): the type parsers
 *   of a result are watched, so only what a parser threw counts, never an error
 *   of the protocol; and the query is `converted` only when `ReadyForQuery` ends
 *   it. pg reports the parser's error also when the server or the connection
 *   failed after it: that is `incomplete`.
 * - instrumentation-pg's private `_getClientQueryPatch`: the callback or the
 *   promise of a query gets the verdict on that query before upstream ends its span.
 *   The same seam keeps the query's error object (`QueryCall.error`): upstream
 *   records only a sanitized text, and the A36 record takes its stack from the
 *   object (`duration.ts`, SM10 follow-up 2026-12-10).
 *
 * The methods stay patched when the instrumentation is disabled: they then only
 * pass on what they are given.
 */
import { reportOnce } from '@staffops/otel-helper/internal/contrib';
import { takeCall } from './calls';
import type { RowValue } from './row-values';

type Method = (this: PgQuery, ...args: unknown[]) => unknown;
type Parser = (value: unknown) => unknown;

/** The internals of pg's `Query` the rule reads ({@link behaves} checks them). */
interface PgQuery {
  readonly _canceledDueToError?: unknown;
  readonly _result?: { _parsers?: unknown };
  handleRowDescription: Method;
  handleDataRow: Method;
  handleReadyForQuery: Method;
  handleError: Method;
}
type PgQueryClass = new (config: unknown, values?: unknown, callback?: unknown) => PgQuery;

/** What a type parser of the query threw. */
const thrown = new WeakMap<PgQuery, { readonly error: unknown }>();
/** The verdict on the query whose callback pg is calling; that callback takes it. */
let settling: RowValue | undefined;
/** Verdicts of promise queries, in the order they were rejected: the handler on the promise runs later. */
const unread: { readonly error: unknown; readonly row: RowValue }[] = [];
/** Promise queries whose handler has not run: there are never more verdicts than that to keep. */
let outstanding = 0;

/** Test seam: how many verdicts wait for a promise handler. */
export const unreadForTests = (): number => unread.length;

function takeSettling(): RowValue | undefined {
  const row = settling;
  settling = undefined;
  return row;
}

function takeUnread(error: unknown): RowValue | undefined {
  const at = unread.findIndex((entry) => entry.error === error);
  return at < 0 ? undefined : unread.splice(at, 1)[0]?.row;
}

function settle(query: PgQuery, row: RowValue, run: () => unknown): unknown {
  const rejected = thrown.get(query);
  // pg clears `_canceledDueToError` when it reports the error.
  if (rejected === undefined || query._canceledDueToError !== rejected.error) return run();
  thrown.delete(query);
  const previous = settling;
  settling = row;
  try {
    return run();
  } finally {
    // Not taken by a callback: for the promise.
    if (takeSettling() !== undefined && outstanding > 0) {
      unread.push({ error: rejected.error, row });
      if (unread.length > outstanding) unread.shift();
    }
    settling = previous;
  }
}

function watchParsers(query: PgQuery): void {
  const parsers = query._result?._parsers;
  if (!Array.isArray(parsers)) return; // a result without columns
  parsers.forEach((parse: unknown, i) => {
    if (typeof parse !== 'function') return;
    parsers[i] = (value: unknown): unknown => {
      try {
        return (parse as Parser)(value);
      } catch (error) {
        thrown.set(query, { error });
        throw error;
      }
    };
  });
}

/** Whether a query of `Query` with a type parser that throws reports that error as {@link settle} expects (nothing is sent). */
function behaves(Query: PgQueryClass): boolean {
  for (const ending of ['handleReadyForQuery', 'handleError'] as const) {
    const error = new Error('rejected');
    const types = {
      getTypeParser: () => () => {
        throw error;
      },
    };
    const seen: unknown[] = [];
    const query = new Query({ text: '', types }, undefined, (err: unknown) => seen.push(err, takeSettling()));
    query.handleRowDescription({ fields: [{ name: 'v', dataTypeID: 25, format: 'text' }] });
    query.handleDataRow({ fields: ['x'] });
    query[ending](ending === 'handleError' ? new Error('connection') : {}, { sync: () => undefined });
    if (seen.length !== 2 || seen[0] !== error || seen[1] !== (ending === 'handleError' ? 'incomplete' : 'converted')) return false;
  }
  return true;
}

const METHODS = ['handleRowDescription', 'handleReadyForQuery', 'handleError'] as const;
const watchedClasses = new WeakSet();

/** Watches the queries of one copy of pg, once. Never throws. */
function watchQueries(Query: unknown): void {
  if (typeof Query !== 'function' || typeof Query.prototype !== 'object') {
    unsupported();
    return;
  }
  if (watchedClasses.has(Query)) return;
  watchedClasses.add(Query);
  const proto = Query.prototype as PgQuery;
  const { handleRowDescription, handleReadyForQuery, handleError } = proto;
  try {
    if (METHODS.some((name) => typeof proto[name] !== 'function')) throw new TypeError('unknown pg');
    // Inside handleReadyForQuery, pg reports the error through handleError: the verdict is already given.
    proto.handleRowDescription = function watched(...args) {
      const result = handleRowDescription.apply(this, args);
      watchParsers(this);
      return result;
    };
    proto.handleReadyForQuery = function watched(...args) {
      return settle(this, 'converted', () => handleReadyForQuery.apply(this, args));
    };
    proto.handleError = function watched(...args) {
      return settle(this, 'incomplete', () => handleError.apply(this, args));
    };
    if (!behaves(Query as PgQueryClass)) throw new TypeError('unknown pg');
  } catch {
    const originals = { handleRowDescription, handleReadyForQuery, handleError };
    // A read-only method was never replaced, and assigning it would throw.
    for (const name of METHODS) if (proto[name] !== originals[name]) proto[name] = originals[name];
    unsupported();
  }
}

function unsupported(): void {
  reportOnce(
    'sv8:pg-row-values',
    '@staffops/otel-helper-sql: this pg (its native client, or an unknown version) does not show which errors come from a type parser; a row value that a type parser rejects is reported as a failed query',
  );
}

function promiseRead(): void {
  outstanding -= 1;
  if (unread.length > outstanding) unread.splice(0, unread.length - outstanding);
}

type Callback = (this: unknown, ...args: unknown[]) => unknown;

interface Config {
  callback?: unknown;
  readonly submit?: unknown;
}

/** The config object in `args` whose `callback` pg calls, if there is one. */
function configWithCallback(args: readonly unknown[]): Config | undefined {
  const config = args[0] as Config | null | undefined;
  return typeof config === 'object' && config !== null && typeof config.callback === 'function' ? config : undefined;
}

/** Wraps the callback pg will call: the last argument, or `callback` of the config. */
function wrapCallback(args: unknown[], wrap: (callback: Callback) => Callback): void {
  const last = args.at(-1);
  const config = configWithCallback(args);
  if (typeof last === 'function') args[args.length - 1] = wrap(last as Callback);
  else if (config !== undefined) config.callback = wrap(config.callback as Callback);
}

/**
 * Runs `query` and puts the application's `callback` back into its config object:
 * pg has read it by then, and the wrappers (instrumentation-pg's and the one
 * above) would otherwise be there when the object is used again, and end the
 * span of the earlier query. A `Query` object (`submit`) is the query itself.
 */
function keepingCallback(args: readonly unknown[], query: () => unknown): unknown {
  const config = configWithCallback(args);
  if (config === undefined || typeof config.submit === 'function') return query();
  const { callback } = config;
  try {
    return query();
  } finally {
    if (config.callback !== callback) config.callback = callback;
  }
}

/** Overrides `instance._getClientQueryPatch` (see the module comment). Returns whether the seam was found. */
export function watchPgRows(instance: object): boolean {
  const target = instance as { _getClientQueryPatch?: unknown };
  const original = target._getClientQueryPatch;
  if (typeof original !== 'function') {
    unsupported();
    return false;
  }
  type Query = (this: unknown, ...args: unknown[]) => unknown;
  target._getClientQueryPatch = function getClientQueryPatch(this: unknown): (query: Query) => Query {
    const patch = (original as (this: unknown) => (query: Query) => Query).call(this);
    return (query) => {
      const patched = patch(function watched(this: unknown, ...args: unknown[]): unknown {
        // With instrumentation-pg's `enableTraceContextPropagation`, upstream first sends a
        // `SET application_name` query through this same function (instrumentation.cjs:219-227 in 0.77), which
        // takes the slot: the real query then has no call (no row verdict, no record stack).
        // The helper never sets that option (review L4, 2026-12-10).
        const call = takeCall();
        if (call === undefined) return query.apply(this, args);
        watchQueries((this as { readonly constructor?: { readonly Query?: unknown } }).constructor?.Query);
        wrapCallback(args, (callback) =>
          function settled(this: unknown, ...results: unknown[]): unknown {
            call.row = takeSettling();
            if (results[0] !== undefined && results[0] !== null) call.error = results[0];
            return callback.apply(this, results);
          });
        let result: unknown;
        try {
          result = query.apply(this, args);
        } catch (err) {
          call.error = err;
          throw err;
        }
        // Before upstream's own handlers on the same promise; the rejection still reaches the application.
        if (result instanceof Promise) {
          outstanding += 1;
          result.then(
            () => {
              promiseRead();
            },
            (err: unknown) => {
              call.row = takeUnread(err);
              call.error = err;
              promiseRead();
            },
          );
        }
        return result;
      });
      return function restoring(this: unknown, ...args: unknown[]): unknown {
        return keepingCallback(args, () => patched.apply(this, args));
      };
    };
  };
  return true;
}
