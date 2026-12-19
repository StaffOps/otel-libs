/**
 * One failure record per node-redis call (contract design D16, amendment of
 * 2026-12-08). The contrib has a span per command of a MULTI or pipeline, and
 * per node a cluster client tries: the record is the call's.
 */
import { AsyncLocalStorage } from 'node:async_hooks';
import { reportOnce } from '@staffops/otel-helper/internal/contrib';
import { extendDefinition, wrapMethod, type Definition } from './definitions';

/**
 * Whether node-redis rejected a command because the application aborted its
 * signal. Its `AbortError` has the name `Error`. (ioredis has an `AbortError`
 * too: a connection that closed, a failure.)
 */
export function nodeRedisAborted(err: unknown): boolean {
  return err instanceof Error && err.constructor.name === 'AbortError';
}

/** The errors already reported for the MULTI or pipeline whose spans the contrib is ending now. */
let batch: Set<unknown> | undefined;

/** Whether another span of the same MULTI or pipeline wrote the record of `err`. */
function inOtherSpan(err: unknown): boolean {
  if (batch === undefined) return false;
  if (batch.has(err)) return true;
  batch.add(err);
  return false;
}

/** The contrib's entries (a span and its command) of MULTIs and pipelines that ended. */
const ended = new WeakSet<object>();

/** The once-per-process key of the missing-seam warning. */
export const MISSING_SEAM_KEY = '@staffops/otel-helper-redis:redis-end-spans';

/**
 * When a whole MULTI or pipeline rejects (a lost connection, any failed command
 * of `execAsPipeline()`), the contrib ends all its spans with that one error:
 * one call, so one record ({@link inOtherSpan}), as the one pipeline span of Go
 * and Python. Wraps its `_endSpansWithRedisReplies`, which ends them in one
 * synchronous run, and which gets them twice from `exec(true)` (it calls
 * `execAsPipeline()`, wrapped too): the second time is dropped. A contrib release without it is reported once, and each span
 * then writes the record. Returns whether it was found.
 */
export function watchBatches(instrumentation: object): boolean {
  const target = (instrumentation as { instrumentationV4_V5?: { _endSpansWithRedisReplies?: unknown } }).instrumentationV4_V5;
  const original = target?._endSpansWithRedisReplies;
  if (target === undefined || typeof original !== 'function') {
    reportOnce(MISSING_SEAM_KEY, '@staffops/otel-helper-redis: @opentelemetry/instrumentation-redis has no _endSpansWithRedisReplies; a failed MULTI or pipeline writes one log record per command');
    return false;
  }
  target._endSpansWithRedisReplies = function endSpans(this: unknown, ...args: unknown[]): unknown {
    const [entries, replies] = args;
    if (entries === undefined && Array.isArray(replies) && replies.length === 0) return undefined; // an empty one
    if (Array.isArray(entries) && Array.isArray(replies) && entries.length === replies.length) {
      const open = (_: unknown, i: number): boolean => !ended.has(entries[i] as object);
      [args[0], args[1]] = [entries.filter(open), replies.filter(open)];
      for (const entry of entries as object[]) ended.add(entry);
      if ((args[0] as unknown[]).length === 0) return undefined;
    }
    const outer = batch;
    batch = new Set();
    try {
      return Reflect.apply(original, this, args) as unknown;
    } finally {
      batch = outer;
    }
  };
  return true;
}

/** The contrib's part of the cluster seams, and each method of node-redis: each loss has its own report. */
const MISSING_CLUSTER_KEY = '@staffops/otel-helper-redis:redis-cluster';
const MISSING_METHOD_KEY = '@staffops/otel-helper-redis:redis-cluster-methods';

interface Attempt {
  readonly error: unknown;
  readonly write: (final: unknown) => void;
}
/** A call of a cluster client. */
interface ClusterCall {
  readonly owner: unknown;
  readonly attempts: Attempt[];
  settled: boolean;
}
/** The call whose `_execute` or `_executeWithPolicies` runs. */
const clusterCalls = new AsyncLocalStorage<ClusterCall>();
/** The call a node is asked for: only its command is an attempt, not what else starts in the call's context (a connection's events). */
const attempting = new AsyncLocalStorage<ClusterCall>();
/** The attempts of a call that are kept: the last ones (a call follows at most 16 redirects). */
const MAX_ATTEMPTS = 64;

/** The `skipRecord` rule of node-redis: an abort, another span of the same batch, an attempt of a cluster call. */
export function skipNodeRedisRecord(error: unknown, write: (final: unknown) => void): boolean {
  if (nodeRedisAborted(error) || inOtherSpan(error)) return true;
  const call = attempting.getStore();
  if (call === undefined) return false;
  // After the call settled: another shard of a command sent to all of them. The call has reported.
  if (call.settled) return true;
  if (call.attempts.length === MAX_ATTEMPTS) call.attempts.shift();
  call.attempts.push({ error, write });
  return true;
}

/** Writes the record of a failed call in the span of the attempt that had its error, else of the last one. */
function settle(call: ClusterCall, err: unknown, withoutSpan: ((err: unknown) => void) | undefined): void {
  const { attempts } = call;
  if (nodeRedisAborted(err)) return;
  const cause: unknown = err instanceof Error ? err.cause : undefined;
  const attempt = attempts.findLast((a) => a.error === err || a.error === cause) ?? attempts.at(-1);
  if (attempt !== undefined) attempt.write(err);
  else withoutSpan?.(err);
}

interface ClusterContrib {
  readonly _modules?: readonly Definition[];
  readonly _getPatchMultiCommandsExec?: (isPipeline: boolean) => (original: Execute) => Execute;
}

type Execute = (this: unknown, ...args: unknown[]) => unknown;

/** Whether `version` is `since` or later; an unknown one counts as new. */
export function isAtLeast(version: string | undefined, since: string): boolean {
  return version === undefined || version.localeCompare(since, 'en', { numeric: true }) >= 0;
}

function clusterCall(withoutSpan: ((err: unknown) => void) | undefined): (original: Execute) => Execute {
  return (original) =>
    function execute(this: unknown, ...args: unknown[]): unknown {
      const outer = clusterCalls.getStore();
      const inside = outer !== undefined && !outer.settled && outer.owner === this;
      const call: ClusterCall = inside ? outer : { owner: this, attempts: [], settled: false };
      // `_execute(parser, isReadonly, options, attempt, …)`; `_executeWithPolicies` gets a function that makes one.
      const attempt = args[3];
      if (withoutSpan === undefined && typeof attempt === 'function') {
        args[3] = (...a: unknown[]): unknown => attempting.run(call, () => Reflect.apply(attempt, undefined, a) as unknown);
      }
      if (inside) return original.apply(this, args);
      const result = clusterCalls.run(call, () => original.apply(this, args));
      if (!(result instanceof Promise)) return result;
      return result.then(
        (value: unknown) => {
          call.settled = true;
          return value;
        },
        (err: unknown) => {
          call.settled = true;
          settle(call, err, withoutSpan);
          throw err;
        },
      );
    };
}

/**
 * The calls of a cluster client: `_execute` (`@redis/client` from 5.1.1) sends
 * to one node and follows its redirects, `_executeWithPolicies` (from 6.2.0)
 * sends to the nodes a command needs. A MULTI uses `_execute` too, but the
 * contrib ends its spans after it, with its error. Before 5.1.1 the loop is a
 * private method: not covered. Reported once each: the contrib's definitions are
 * not found, and a class of a version that should have a method does not. Returns whether the definitions were found.
 */
export function settleClusterCalls(instrumentation: object, withoutSpan: (err: unknown) => void): boolean {
  const contrib = (instrumentation as { instrumentationV4_V5?: ClusterContrib }).instrumentationV4_V5;
  const definitions = contrib?._modules ?? [];
  const inFile = (file: string) => (name: string): boolean => /^@(?:node-)?redis\/client\/dist\/lib\/cluster\/(.*)$/.exec(name.replaceAll('\\', '/'))?.[1] === file;
  const wrap = (exports: Record<string, unknown>, version: string | undefined, name: string, since: string, wrapper: (original: Execute) => Execute): (() => void) | undefined => {
    const undo = wrapMethod(prototypeOf(exports), name, wrapper);
    if (undo === undefined && isAtLeast(version, since)) {
      reportOnce(`${MISSING_METHOD_KEY}:${name}`, `@staffops/otel-helper-redis: the cluster classes of @redis/client ${version ?? '(unknown version)'} have no ${name}; a redirect that a cluster client follows may write a log record, and a failed cluster call none`);
    }
    return undo;
  };
  const prototypeOf = (exports: Record<string, unknown>): object | undefined => (exports.default as { readonly prototype?: object } | undefined)?.prototype;
  const calls = extendDefinition(definitions, inFile('index.js'), (exports, version) => [
    wrap(exports, version, '_execute', '5.1.1', clusterCall(undefined)),
    wrap(exports, version, '_executeWithPolicies', '6.2.0', clusterCall(withoutSpan)),
  ]);
  // The contrib starts the spans of a cluster pipeline and ends them in exec() only: they were never exported.
  // Its patch of this class reads the wrong argument in version 1 (redis 4) and throws into multi().set(): not applied.
  const patchExec = contrib?._getPatchMultiCommandsExec;
  const pipelines = typeof patchExec === 'function'
    && extendDefinition(definitions, inFile('multi-command.js'), (exports, version) => [wrap(exports, version, 'execAsPipeline', '5.0.0', patchExec.call(contrib, true))], (version) => isAtLeast(version, '5.0.0'));
  if (!calls || !pipelines) {
    reportOnce(MISSING_CLUSTER_KEY, '@staffops/otel-helper-redis: the cluster modules of @opentelemetry/instrumentation-redis changed; a redirect that a cluster client follows may write a log record, and a failed cluster pipeline none');
  }
  return calls && pipelines;
}
