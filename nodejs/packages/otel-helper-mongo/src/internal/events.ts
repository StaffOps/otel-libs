/**
 * Command monitoring (the MT6 spike, design MG-D3): `network.peer.*` of each
 * attempt, the attempt events, the cursor id a reply creates and the
 * collection of a call whose operation does not name it.
 *
 * The driver emits `commandStarted` / `commandSucceeded` / `commandFailed`
 * synchronously from `Connection.sendCommand`, which the attempt runs inside
 * `executeOperation`, and relays them synchronously (pool, server, topology,
 * client; mongodb 7.x `lib/cmap/connection.js`, `lib/sdam/server.js`,
 * `lib/sdam/topology.js`): the listener runs in the async context of the
 * operation, so the private context key finds its operation. A command
 * outside any helper operation (a heartbeat, a handshake, a `killCursors`)
 * touches no span.
 *
 * The events need `monitorCommands`, which the driver reads when it builds a
 * client's connection pools: {@link monitorClient} turns it on for a client
 * that is not connected yet (the patched `connect`, the first patched call) and
 * attaches the listeners once per client. A client connected before the
 * package was enabled keeps its pools: its spans get `network.peer.*` from the
 * selected server at the end of the call and no attempt events (one
 * diagnostics line per process).
 */
import { context, type Attributes } from '@opentelemetry/api';
import { reportContained, reportOnce } from '@staffops/otel-helper/internal/contrib';
import { peerOf } from './address';
import { failureKeys, unwrapped } from './errors';
import { CLEANUP, commandCollection, HANDSHAKE } from './names';
import { activeOperation, type Operation } from './operation';
import { forgetCursor } from './state';
import { cursorIdOf, idText, read, readText } from './read';

const NAME = '@staffops/otel-helper-mongo';

/** The operation an event belongs to and the command's name, or undefined (no live operation, an ignored command). */
function relevant(event: unknown): { readonly op: Operation; readonly name: string; readonly lower: string } | undefined {
  const op = activeOperation(context.active());
  if (op?.span === undefined) return undefined;
  const name = readText(event, 'commandName');
  if (name === undefined) return undefined;
  const lower = name.toLowerCase();
  if ((HANDSHAKE.has(lower) || CLEANUP.has(lower)) && lower !== op.name.toLowerCase()) return undefined;
  return { op, name, lower };
}

/** Runs a listener body; a failure is contained (never into the driver's emit). */
function contained(site: string, body: () => void): void {
  try {
    body();
  } catch (err) {
    reportContained(`mongo:event:${site}`, err, `${NAME}: a MongoDB command event was not recorded; the call is not affected`);
  }
}

/** `commandStarted`: the attempt event of a retried failure, the attempt's peer, the collection of the first command. */
export function onCommandStarted(event: unknown): void {
  contained('started', () => {
    const found = relevant(event);
    if (found === undefined) return;
    const { op, name } = found;
    const span = op.span;
    if (span === undefined) return;
    const command = read(event, 'command');
    op.commandStarted(name, idText(read(command, 'txnNumber')), command);
    const peer = peerOf(read(event, 'address'));
    if (Object.keys(peer).length > 0) {
      op.peerFromEvent = true;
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

/** `commandSucceeded`: the cursor a reply creates; the last `getMore` of a cursor forgets its link. */
export function onCommandSucceeded(event: unknown): void {
  contained('succeeded', () => {
    const found = relevant(event);
    if (found === undefined) return;
    const { op, lower } = found;
    const id = read(read(read(event, 'reply'), 'cursor'), 'id');
    if (lower === 'getmore') {
      if (op.cursorId !== undefined && idText(id) !== undefined && cursorIdOf(id) === undefined) forgetCursor(op.cursorId);
      return;
    }
    if (op.kind === 'single') op.createdCursor(id);
  });
}

/** `commandFailed`: remembered until the next command shows whether it was retried (MG-D2 attempt events). */
export function onCommandFailed(event: unknown): void {
  contained('failed', () => {
    const found = relevant(event);
    if (found === undefined) return;
    const { op, name } = found;
    const keys = failureKeys(unwrapped(read(event, 'failure')));
    const attributes: Attributes = { 'error.type': keys.type };
    if (keys.code !== undefined) attributes['db.response.status_code'] = keys.code;
    Object.assign(attributes, peerOf(read(event, 'address')));
    op.attemptFailed(name, attributes);
  });
}

const monitored = new WeakSet<object>();

/**
 * Turns command monitoring on for `client` (when it has no pools yet) and
 * attaches the listeners, once per client. Never throws.
 */
export function monitorClient(client: unknown): void {
  if (typeof client !== 'object' || client === null || monitored.has(client)) return;
  monitored.add(client);
  try {
    const on = read(client, 'on');
    if (typeof on !== 'function') return;
    const connected = read(client, 'topology') !== undefined && read(client, 'topology') !== null;
    if (read(client, 'monitorCommands') !== true) {
      if (connected) {
        reportOnce(
          'mongo:connected-before',
          `${NAME}: a MongoDB client connected before mongoInstrumentation() was enabled is used: its spans have network.peer.* from the selected server only and no attempt events; connect clients after setup()`,
        );
        return;
      }
      (client as { monitorCommands: boolean }).monitorCommands = true;
    }
    const subscribe = on as (this: unknown, event: string, listener: (event: unknown) => void) => unknown;
    subscribe.call(client, 'commandStarted', onCommandStarted);
    subscribe.call(client, 'commandSucceeded', onCommandSucceeded);
    subscribe.call(client, 'commandFailed', onCommandFailed);
  } catch (err) {
    reportContained('mongo:monitor', err, `${NAME}: MongoDB command monitoring could not be turned on for a client: its spans have no attempt events`);
  }
}
