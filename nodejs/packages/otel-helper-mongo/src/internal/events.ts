/**
 * The commands of an operation (design MG-D3, owner ruling 2026-12-10): the
 * patched `Connection.prototype.command(ns, cmd, options, responseType)`
 * gives `network.peer.*` of each attempt, the attempt events, the cursor id a
 * reply creates and the collection of a call whose operation does not name it.
 *
 * `network.peer.*` is the topology address of the attempt's server (MG-D2,
 * corrected 2026-12-11, owner ruling): the driver operation's
 * `server.description.address`, which `executeOperation` sets before each
 * attempt (7.0.0 `lib/operations/execute_operation.js:208`, 7.10.0 `:214`).
 * Never the connection's `address`: that is the socket's remote IP and port
 * (`streamIdentifier` in `lib/cmap/connection.js`).
 *
 * `command` is async in every 7.x release (7.0.0 `lib/cmap/connection.js:341`,
 * 7.10.0 `:346`) and the attempt that `executeOperation` runs awaits it
 * (`lib/sdam/server.js`), so it runs in the operation's async context and the
 * private context key finds its operation. A command outside any helper
 * operation (a heartbeat, a handshake, a `killCursors`) touches no span; the
 * handshake and authentication commands and the cleanup commands are filtered
 * by name. `CryptoConnection.prototype.command` calls `super.command`, so an
 * encrypted command is seen once, after encryption.
 *
 * Command monitoring (`monitorCommands`) is never turned on: with it the driver
 * deserializes every reply a second time to build its events (owner ruling
 * 2026-12-10). Nothing here reads a reply beyond what the driver reads itself:
 * only the cursor id of a cursor command (`CursorResponse.id`, which the
 * cursor reads too).
 */
import { context, type Attributes } from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';
import { peerOf } from './address';
import { failureKeys, unwrapped } from './errors';
import { CLEANUP, commandCollection, HANDSHAKE } from './names';
import { activeOperation, type Operation } from './operation';
import { activeTelemetry, forgetCursor } from './state';
import { cursorIdOf, firstKey, idText, read } from './read';

const NAME = '@staffops/otel-helper-mongo';
/** The commands whose reply creates a cursor the package links `getMore` spans to, lower case. */
const CURSOR_CREATORS: ReadonlySet<string> = new Set(['find', 'aggregate', 'listindexes', 'listcollections']);

/** A command of a live operation: the operation, the command's name and the attempt server's topology address. */
export interface Command {
  readonly op: Operation;
  readonly name: string;
  readonly lower: string;
  readonly command: unknown;
  readonly address: unknown;
}

/** The live operation a command belongs to, or undefined (no live operation, an ignored command). */
export function commandOf(command: unknown): Command | undefined {
  const op = activeOperation(context.active());
  if (op?.span === undefined) return undefined;
  const name = firstKey(command);
  if (name === undefined) return undefined;
  const lower = name.toLowerCase();
  if ((HANDSHAKE.has(lower) || CLEANUP.has(lower)) && lower !== op.name.toLowerCase()) return undefined;
  return { op, name, lower, command, address: op.attemptAddress() };
}

/** Runs a rule; a failure is contained (never into the driver's call). */
function contained(site: string, body: () => void): void {
  try {
    body();
  } catch (err) {
    reportContained(`mongo:command:${site}`, err, `${NAME}: a MongoDB command was not recorded; the call is not affected`);
  }
}

/** Before the command: the attempt event of a retried failure, the attempt's peer, the collection of the first command. */
export function commandStarted(c: Command): void {
  contained('started', () => {
    const { op, name, command } = c;
    const span = op.span;
    if (span === undefined) return;
    op.commandStarted(name, idText(read(command, 'txnNumber')), command);
    const peer = peerOf(c.address);
    if (Object.keys(peer).length > 0) {
      op.peerFromCommand = true;
      span.setAttributes(peer);
    }
    if (!op.named) {
      op.named = true;
      if (op.kind === 'single' && op.collection === undefined) {
        const collection = commandCollection(name, command);
        if (collection !== undefined) {
          op.collection = collection;
          span.setAttribute('db.collection.name', collection);
          span.updateName(op.spanName());
        }
      }
    }
  });
}

/** The reply's cursor id (`CursorResponse.id`, or a plain reply's `cursor.id`). */
function replyCursorId(reply: unknown): unknown {
  return read(reply, 'id') ?? read(read(reply, 'cursor'), 'id');
}

/** After a reply: the cursor a cursor command creates; the last `getMore` of a cursor forgets its link. */
export function commandSucceeded(c: Command, reply: unknown): void {
  contained('succeeded', () => {
    const { op, lower } = c;
    if (lower === 'getmore') {
      if (op.cursorId === undefined) return;
      const id = replyCursorId(reply);
      if (idText(id) !== undefined && cursorIdOf(id) === undefined) forgetCursor(op.cursorId);
      return;
    }
    if (op.kind === 'single' && op.cursorId === undefined && CURSOR_CREATORS.has(lower)) op.createdCursor(replyCursorId(reply));
  });
}

/** After a failure: remembered until the next command shows whether it was retried (MG-D2 attempt events). */
export function commandFailed(c: Command, error: unknown): void {
  contained('failed', () => {
    const keys = failureKeys(unwrapped(error));
    const attributes: Attributes = { 'error.type': keys.type };
    if (keys.code !== undefined) attributes['db.response.status_code'] = keys.code;
    Object.assign(attributes, peerOf(c.address));
    c.op.attemptFailed(c.name, attributes);
  });
}

/** Any function the driver exports (called with its own `this` and arguments). */
type Callable = (this: unknown, ...args: unknown[]) => unknown;

/** `Connection.prototype.command(ns, cmd, options, responseType)`: argument-agnostic, `cmd` read by position. */
export function wrapConnectionCommand(original: Callable): Callable {
  return function command(this: unknown, ...args: unknown[]): unknown {
    let found: Command | undefined;
    try {
      if (activeTelemetry() !== undefined) found = commandOf(args[1]);
    } catch (err) {
      reportContained('mongo:command:of', err, `${NAME}: a MongoDB command was not recorded; the call is not affected`);
      found = undefined;
    }
    if (found === undefined) return original.apply(this, args);
    return recorded(found, () => original.apply(this, args));
  };
}

async function recorded(c: Command, call: () => unknown): Promise<unknown> {
  commandStarted(c);
  let reply: unknown;
  try {
    reply = await call();
  } catch (error) {
    commandFailed(c, error);
    throw error;
  }
  commandSucceeded(c, reply);
  return reply;
}
