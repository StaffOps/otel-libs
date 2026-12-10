/**
 * The wrappers of the patch points (design MG-D3, Node.js). Every wrapper is
 * argument-agnostic (`...args`, passed on unchanged), reads only what it needs
 * (`client` and `operation` by position, `this` of a method), checked, and
 * runs the call untraced when the package is disabled or a value has another
 * shape. A helper failure never reaches the call.
 *
 * 1. `executeOperation(client, operation, timeoutContext?)`: one span per call
 *    (server selection and retries inside), except `killCursors` and
 *    `endSessions` (no span), and inside a live operation of patch points 2–4
 *    (no span of its own: the owner's span covers it).
 * 2. `BulkOperationBase.prototype.execute`: the span of `insertMany` and
 *    `bulkWrite` (one span for every server batch; it raises the bulk error).
 * 3. `ClientBulkWriteExecutor.prototype.execute`: the span of
 *    `MongoClient.bulkWrite` (its batches and their result-cursor `getMore`s).
 * 4. `ClientSession.prototype.commitTransaction` / `abortTransaction`: one span
 *    over both inner calls of a retry, started at the first inner call (an
 *    empty transaction sends nothing: no span); a call that fails before any
 *    command still gets one ERROR span (Go rule (c) of MT4).
 *
 * Span-less wrappers: `Collection.prototype.insertMany` sets the flag that
 * keeps `db.operation.batch.size` off an `insertMany` (owner Q20);
 * `ClientSession.prototype.withTransaction` marks its aborts (Unset whatever
 * they return); `MongoClient.prototype.connect` turns command monitoring on
 * before the pools exist.
 */
import { context } from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';
import { monitorClient } from './events';
import { bulkFacts, CLEANUP, operationFacts, type OperationFacts } from './names';
import { activeOperation, newOperation, type Operation, type OperationKind } from './operation';
import { cursorIdOf, read, readText } from './read';
import { activeTelemetry, INSERT_MANY_KEY, WITH_TRANSACTION_KEY } from './state';

/** Any function the driver exports (called with its own `this` and arguments). */
export type Callable = (this: unknown, ...args: unknown[]) => unknown;

const NAME = '@staffops/otel-helper-mongo';

function failed(site: string, err: unknown): void {
  reportContained(`mongo:${site}`, err, `${NAME}: a MongoDB call is not traced because a span rule failed; the call is not affected`);
}

/**
 * Runs `call` as `op`'s call: in its context, then ends it with the outcome.
 * `after` sees the result or the error first (fallback peer and cursor). A
 * synchronous throw is handled as a rejection.
 */
async function runAs(op: Operation, call: () => unknown, after?: (result: unknown) => void): Promise<unknown> {
  let result: unknown;
  try {
    result = await context.with(op.context, call);
  } catch (error) {
    settle(after, undefined);
    op.end(true, error);
    throw error;
  }
  settle(after, result);
  op.end(false, undefined);
  return result;
}

function settle(after: ((result: unknown) => void) | undefined, result: unknown): void {
  if (after === undefined) return;
  try {
    after(result);
  } catch (err) {
    failed('settle', err);
  }
}

/** Patch point 1. */
export function wrapExecuteOperation(original: Callable): Callable {
  return function executeOperation(this: unknown, ...args: unknown[]): unknown {
    let facts: OperationFacts | undefined;
    let owner: Operation | undefined;
    let op: Operation | undefined;
    let startedOwner = false;
    const [client, operation] = args;
    const ctx = context.active();
    try {
      if (activeTelemetry() !== undefined) facts = operationFacts(operation);
      if (facts !== undefined && !CLEANUP.has(facts.name.toLowerCase())) {
        monitorClient(client);
        owner = activeOperation(ctx);
        if (owner === undefined) {
          op = newOperation('single', facts, client, ctx);
          op?.start(facts.name === 'getMore' ? cursorIdOf(read(operation, 'cursorId')) : undefined);
        } else if (owner.span === undefined) {
          owner.start();
          startedOwner = true;
        }
      }
    } catch (err) {
      failed('execute', err);
      owner = undefined;
      op = undefined;
    }
    if (op !== undefined) {
      const own = op;
      return runAs(own, () => original.apply(this, args), (result) => {
        own.serverPeer(operation);
        own.resultCursor(result);
      });
    }
    if (owner !== undefined) {
      const inner = owner;
      const run = (): unknown => original.apply(this, args);
      // A commit or abort span started by this call becomes the current span of its inner calls.
      return innerCall(inner, operation, startedOwner ? () => context.with(inner.context, run) : run);
    }
    return original.apply(this, args);
  };
}

/** An inner call of an owner: no span; the owner's peer follows the last attempt. */
async function innerCall(owner: Operation, operation: unknown, call: () => unknown): Promise<unknown> {
  try {
    return await call();
  } finally {
    try {
      owner.serverPeer(operation);
    } catch (err) {
      failed('inner', err);
    }
  }
}

/** Starts an owner operation (patch points 2–4) unless the package is off or another operation is live. */
function ownerOperation(kind: OperationKind, facts: OperationFacts, client: unknown, batch: number, unsetAbort = false): Operation | undefined {
  try {
    const ctx = context.active();
    if (activeTelemetry() === undefined || activeOperation(ctx) !== undefined) return undefined;
    monitorClient(client);
    const op = newOperation(kind, facts, client, ctx, batch, unsetAbort);
    if (kind !== 'session') op?.start();
    return op;
  } catch (err) {
    failed(kind, err);
    return undefined;
  }
}

/** Patch point 2: `BulkOperationBase.prototype.execute`. */
export function wrapBulkExecute(original: Callable): Callable {
  return function execute(this: unknown, ...args: unknown[]): unknown {
    let op: Operation | undefined;
    try {
      const s = read(this, 's');
      // An executed or empty bulk is refused by the driver before any command: no span (MG-D2).
      if (read(s, 'executed') !== true) {
        const { name, count } = bulkFacts(read(this, 'batches'));
        if (count > 0) {
          const namespace = read(s, 'namespace');
          const collection = read(this, 'collection');
          const facts: OperationFacts = {
            name,
            namespace: readText(namespace, 'db') ?? readText(collection, 'dbName'),
            collection: readText(namespace, 'collection') ?? readText(collection, 'collectionName'),
          };
          const insertMany = context.active().getValue(INSERT_MANY_KEY) === true;
          op = ownerOperation('bulk', facts, read(collection, 'client'), insertMany ? 0 : count);
        }
      }
    } catch (err) {
      failed('bulk', err);
      op = undefined;
    }
    return op === undefined ? original.apply(this, args) : runAs(op, () => original.apply(this, args));
  };
}

/** Patch point 3: `ClientBulkWriteExecutor.prototype.execute` (`bulkWrite admin`, no collection, MG-D2). */
export function wrapClientBulkExecute(original: Callable): Callable {
  return function execute(this: unknown, ...args: unknown[]): unknown {
    let op: Operation | undefined;
    try {
      const models = read(this, 'operations');
      const count = Array.isArray(models) ? models.length : 0;
      if (count > 0) op = ownerOperation('clientBulk', { name: 'bulkWrite', namespace: 'admin', collection: undefined }, read(this, 'client'), count);
    } catch (err) {
      failed('clientBulk', err);
      op = undefined;
    }
    return op === undefined ? original.apply(this, args) : runAs(op, () => original.apply(this, args));
  };
}

/** Patch point 4: `commitTransaction` or `abortTransaction` (named by the method, never by a label). */
export function wrapSessionCall(name: 'commitTransaction' | 'abortTransaction', original: Callable): Callable {
  return function sessionCall(this: unknown, ...args: unknown[]): unknown {
    let op: Operation | undefined;
    try {
      const inWithTransaction = name === 'abortTransaction' && context.active().getValue(WITH_TRANSACTION_KEY) === true;
      op = ownerOperation('session', { name, namespace: 'admin', collection: undefined }, read(this, 'client'), 0, inWithTransaction);
    } catch (err) {
      failed('session', err);
      op = undefined;
    }
    if (op === undefined) return original.apply(this, args);
    return runSession(op, () => original.apply(this, args));
  };
}

/** A commit or abort: the span exists once an inner call started it; a failure before any command gets one. */
async function runSession(op: Operation, call: () => unknown): Promise<unknown> {
  try {
    const result = await context.with(op.context, call);
    op.end(false, undefined);
    return result;
  } catch (error) {
    try {
      if (op.span === undefined) op.start();
    } catch (err) {
      failed('session', err);
    }
    op.end(true, error);
    throw error;
  }
}

/** Runs `call` with `key` set in the context (span-less wrappers). */
function flagged(key: symbol, original: Callable): Callable {
  return function flaggedCall(this: unknown, ...args: unknown[]): unknown {
    if (activeTelemetry() === undefined) return original.apply(this, args);
    return context.with(context.active().setValue(key, true), () => original.apply(this, args));
  };
}

/** `Collection.prototype.insertMany`: the flag of owner Q20 (no batch size). */
export function wrapInsertMany(original: Callable): Callable {
  return flagged(INSERT_MANY_KEY, original);
}

/** `ClientSession.prototype.withTransaction`: its aborts end Unset. */
export function wrapWithTransaction(original: Callable): Callable {
  return flagged(WITH_TRANSACTION_KEY, original);
}

/** `MongoClient.prototype.connect`: command monitoring before the pools exist. */
export function wrapConnect(original: Callable): Callable {
  return function connect(this: unknown, ...args: unknown[]): unknown {
    if (activeTelemetry() !== undefined) monitorClient(this);
    return original.apply(this, args);
  };
}
