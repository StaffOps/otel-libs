/**
 * What a span is named after (design MG-D2): the command name of the call
 * (`db.operation.name`, the shared table of the parity fixture), its database
 * (`db.namespace`) and, for a collection command, its collection.
 *
 * Read from the driver's operation object before server selection: every
 * operation's `commandName` "must match the first key of the command object
 * sent to the server" (mongodb 7.x `src/operations/operation.ts`), except
 * `runCommand`, whose command is `operation.command` (its first key is the
 * name). The namespace is `operation.ns.db`; the collection comes from the
 * fields each operation class keeps (`ns.collection`, `collectionName`,
 * `collection.collectionName`, `collectionNamespace.collection`, an aggregate's
 * `target`, a create or drop's `name`), only for the commands whose first value
 * names a collection, as Python (`createUser`'s value is a user name).
 */
import { firstKey, read, readText } from './read';

/** Commands whose first value names the collection (any other command: no `db.collection.name`), lower case. */
export const COLLECTION_COMMANDS: ReadonlySet<string> = new Set([
  'find', 'insert', 'update', 'delete', 'findandmodify', 'aggregate', 'count', 'distinct', 'createindexes',
  'dropindexes', 'listindexes', 'create', 'drop', 'collmod', 'validate', 'createsearchindexes',
  'dropsearchindex', 'updatesearchindex', 'mapreduce', 'getmore',
]);

/** MongoDB command logging and monitoring specification, "Security" (design MG-D4): no failure text, lower case. */
export const SENSITIVE: ReadonlySet<string> = new Set([
  'authenticate', 'saslstart', 'saslcontinue', 'getnonce', 'createuser', 'updateuser', 'copydbgetnonce', 'copydbsaslstart', 'copydb',
]);

/** Commands a new connection sends (handshake, authentication): never the operation's command, lower case. */
export const HANDSHAKE: ReadonlySet<string> = new Set(['hello', 'ismaster', 'saslstart', 'saslcontinue', 'authenticate', 'getnonce']);

/** Internal cleanup: no span, and their command events touch no span (MG-D2), lower case. */
export const CLEANUP: ReadonlySet<string> = new Set(['killcursors', 'endsessions']);

/** The facts of one driver operation. */
export interface OperationFacts {
  readonly name: string;
  readonly namespace: string | undefined;
  readonly collection: string | undefined;
}

const COMMAND_COLLECTION = '$cmd';

function collectionText(value: unknown): string | undefined {
  return typeof value === 'string' && value !== '' && value !== COMMAND_COLLECTION ? value : undefined;
}

/** The collection a collection command names, from the operation's own fields. */
function operationCollection(operation: unknown, lower: string, command: unknown): string | undefined {
  if (command !== undefined) return collectionText(read(command, firstKey(command) ?? ''));
  return collectionText(read(read(operation, 'ns'), 'collection'))
    ?? collectionText(read(operation, 'collectionName'))
    ?? collectionText(read(read(operation, 'collection'), 'collectionName'))
    ?? collectionText(read(read(operation, 'collectionNamespace'), 'collection'))
    ?? (lower === 'aggregate' ? collectionText(read(operation, 'target')) : undefined)
    ?? (lower === 'create' || lower === 'drop' ? collectionText(read(operation, 'name')) : undefined);
}

/**
 * The facts of `operation` (the second argument of `executeOperation`), or
 * undefined when it is not an operation this package knows (no string
 * `commandName`): such a call runs untraced.
 */
export function operationFacts(operation: unknown): OperationFacts | undefined {
  const commandName = readText(operation, 'commandName');
  if (commandName === undefined) return undefined;
  let name = commandName;
  let command: unknown;
  if (commandName === 'runCommand') {
    command = read(operation, 'command');
    name = firstKey(command) ?? commandName;
  }
  const lower = name.toLowerCase();
  return {
    name,
    namespace: readText(read(operation, 'ns'), 'db'),
    collection: COLLECTION_COMMANDS.has(lower) ? operationCollection(operation, lower, command) : undefined,
  };
}

/** The collection a command document names (a command-started event), for a collection command only. */
export function commandCollection(name: string, command: unknown): string | undefined {
  const lower = name.toLowerCase();
  if (lower === 'getmore') return collectionText(read(command, 'collection'));
  return COLLECTION_COMMANDS.has(lower) ? collectionText(read(command, name)) : undefined;
}

/** The six request types of .NET's native rule (MG-D2 "one request type") and their command. */
const TYPE_NAMES: Readonly<Record<string, string>> = {
  InsertOne: 'insert',
  UpdateOne: 'update',
  UpdateMany: 'update',
  ReplaceOne: 'update',
  DeleteOne: 'delete',
  DeleteMany: 'delete',
};

/** `BatchType` of `lib/bulk/common.js` (`INSERT: 1, UPDATE: 2, DELETE: 3`). */
const INSERT = 1;
const UPDATE = 2;
const DELETE = 3;

/**
 * The model type of one queued statement of a batch: an update whose `u` is a
 * pipeline or starts with a `$` key is an update (`multi` separates One from
 * Many), else a replacement; a delete's `limit` 0 is Many. The driver validates
 * the update and replacement documents when the request is queued
 * (`lib/bulk/common.js` `raw`).
 */
export function requestType(batchType: unknown, statement: unknown): string | undefined {
  if (batchType === INSERT) return 'InsertOne';
  if (batchType === UPDATE) {
    const u = read(statement, 'u');
    const modifier = Array.isArray(u) || (firstKey(u)?.startsWith('$') ?? false);
    if (!modifier) return 'ReplaceOne';
    return read(statement, 'multi') === true ? 'UpdateMany' : 'UpdateOne';
  }
  if (batchType === DELETE) return read(statement, 'limit') === 0 ? 'DeleteMany' : 'DeleteOne';
  return undefined;
}

/** The requests of a collection bulk (`bulk.batches`) and its `db.operation.name`. */
export function bulkFacts(batches: unknown): { readonly name: string; readonly count: number } {
  const types = new Set<string | undefined>();
  let count = 0;
  if (Array.isArray(batches)) {
    for (const batch of batches as unknown[]) {
      const batchType = read(batch, 'batchType');
      const operations = read(batch, 'operations');
      if (!Array.isArray(operations)) {
        types.add(undefined);
        continue;
      }
      for (const statement of operations as unknown[]) {
        count += 1;
        types.add(requestType(batchType, statement));
      }
    }
  }
  const [only] = types;
  const name = types.size === 1 && only !== undefined ? (TYPE_NAMES[only] ?? 'bulkWrite') : 'bulkWrite';
  return { name, count };
}
