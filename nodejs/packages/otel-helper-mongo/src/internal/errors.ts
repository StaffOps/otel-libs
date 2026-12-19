/**
 * The failure of an operation (design MG-D5, Node.js): which error it is,
 * its server code and its record text.
 *
 * - **Unwrapping**: the driver wraps any error of a collection-bulk batch in a
 *   `MongoBulkWriteError` (`lib/bulk/common.js` `executeCommands`); the
 *   original is its `errorResponse` (the `MongoServerError` constructor keeps
 *   the value it was built from). When that is an `Error`, every rule here,
 *   cancellation included, applies to it: a network error inside a bulk reads
 *   `MongoNetworkError`.
 * - **Code**: a positive integer only (`0` is not a server code), from a driver
 *   error (`name` starting with `Mongo`, so a `DOMException`'s own `code` never
 *   counts). `MongoBulkWriteError`: the write error with the lowest `index`,
 *   then the write-concern error (`err`), then its own code.
 *   `MongoClientBulkWriteError`: the lowest key of the `writeErrors` map, then
 *   `writeConcernErrors[0]`, then its `cause` (the rules again). Any other
 *   driver error: its `code`, else `errorResponse.code` (a server reply kept on
 *   a driver error, as Go's `mongo.ErrorCodes` and Python's `NotPrimaryError`).
 *   The lowest-index entry without a code goes to the next rule, never to a
 *   later request (Python `_first_code`).
 * - **Type**: the code as text, else the core D15 rule (`errorTypeOf`: `name`,
 *   else `constructor.name`).
 * - **Record text**: server messages only, never a document, `errInfo`,
 *   `keyValue` or the whole error (MT4/MT5 review rule): a bulk error gives the
 *   lowest-index write error's `errmsg`, else the write-concern error's, else the
 *   client bulk's `cause` text; any other error its `message` (a driver error's
 *   message is the server's `errmsg` or the driver's own text). Then the core's
 *   credential masking and bound (`safeText`).
 */
import { errorTypeOf, safeText } from '@staffops/otel-helper/internal/db';
import { read, readText } from './read';

const BULK_ERROR = 'MongoBulkWriteError';
const CLIENT_BULK_ERROR = 'MongoClientBulkWriteError';
const MAX_DEPTH = 4;

/** `error.name` (a getter on the driver's classes), or undefined. */
function nameOf(error: unknown): string | undefined {
  return readText(error, 'name');
}

function isDriverError(error: unknown): boolean {
  return nameOf(error)?.startsWith('Mongo') ?? false;
}

/** A positive integer as a decimal string, else undefined (MG4: `0` is not a server code). */
export function positiveCode(value: unknown): string | undefined {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? String(value) : undefined;
}

/**
 * The error the rules apply to: the `errorResponse` of a `MongoBulkWriteError`
 * when that is an `Error` (a driver error of one batch), else `error` itself.
 */
export function unwrapped(error: unknown): unknown {
  if (nameOf(error) !== BULK_ERROR) return error;
  const inner = read(error, 'errorResponse');
  return inner instanceof Error ? inner : error;
}

/** The entries of a list (sorted by `index`) or of a map (by key), lowest first. */
function lowestFirst(entries: unknown): unknown[] {
  if (entries instanceof Map) {
    const keys = [...(entries as Map<unknown, unknown>).keys()].sort((a, b) => Number(a) - Number(b));
    return keys.map((k) => (entries as Map<unknown, unknown>).get(k));
  }
  if (!Array.isArray(entries)) return [];
  const indexOf = (entry: unknown): number => {
    const index = read(entry, 'index');
    return typeof index === 'number' ? index : Number.MAX_SAFE_INTEGER;
  };
  return [...(entries as unknown[])].sort((a, b) => indexOf(a) - indexOf(b));
}

/** The code of the lowest entry; undefined when it has none (the next rule applies). */
function lowestCode(entries: unknown): string | undefined {
  const [first] = lowestFirst(entries);
  return first === undefined ? undefined : positiveCode(read(first, 'code'));
}

/** The server text of the lowest entry (`errmsg`, else `message`). */
function lowestText(entries: unknown): string | undefined {
  const [first] = lowestFirst(entries);
  return first === undefined ? undefined : (readText(first, 'errmsg') ?? readText(first, 'message'));
}

/** `db.response.status_code` / `error.type` of a failure (already unwrapped). */
export interface FailureKeys {
  readonly code: string | undefined;
  readonly type: string;
}

/** The server code of `error`, or undefined. */
function serverCode(error: unknown, depth: number): string | undefined {
  if (!isDriverError(error)) return undefined;
  const name = nameOf(error);
  if (name === BULK_ERROR) {
    const writeErrors = read(error, 'writeErrors');
    if (Array.isArray(writeErrors) && writeErrors.length > 0) return lowestCode(writeErrors);
    return positiveCode(read(read(error, 'err'), 'code')) ?? positiveCode(read(error, 'code'));
  }
  if (name === CLIENT_BULK_ERROR) {
    const writeErrors = read(error, 'writeErrors');
    if (writeErrors instanceof Map && writeErrors.size > 0) return lowestCode(writeErrors);
    const concern = read(error, 'writeConcernErrors');
    if (Array.isArray(concern) && concern.length > 0) return positiveCode(read((concern as unknown[])[0], 'code'));
    const cause = read(error, 'cause');
    return cause !== undefined && depth < MAX_DEPTH ? serverCode(cause, depth + 1) : undefined;
  }
  return positiveCode(read(error, 'code')) ?? positiveCode(read(read(error, 'errorResponse'), 'code'));
}

/** The client bulk's `cause` that has no code: its D15 type is the span's (Python: the inner exception's name). */
function typeSource(error: unknown, depth: number): unknown {
  if (nameOf(error) !== CLIENT_BULK_ERROR || depth >= MAX_DEPTH) return error;
  const writeErrors = read(error, 'writeErrors');
  const concern = read(error, 'writeConcernErrors');
  if ((writeErrors instanceof Map && writeErrors.size > 0) || (Array.isArray(concern) && concern.length > 0)) return error;
  const cause = read(error, 'cause');
  return cause instanceof Error ? typeSource(cause, depth + 1) : error;
}

/** `db.response.status_code` (when the server sent a code) and `error.type` of an unwrapped failure. */
export function failureKeys(error: unknown): FailureKeys {
  const code = serverCode(error, 0);
  return code === undefined ? { code: undefined, type: errorTypeOf(typeSource(error, 0)) } : { code, type: code };
}

/** The record text of an unwrapped failure: server messages only (see the module comment), masked and bounded. */
export function recordText(error: unknown, depth = 0): string {
  const name = nameOf(error);
  let text: string | undefined;
  if (name === BULK_ERROR) {
    text = lowestText(read(error, 'writeErrors')) ?? readText(read(error, 'err'), 'errmsg') ?? readText(error, 'message');
  } else if (name === CLIENT_BULK_ERROR) {
    const writeErrors = read(error, 'writeErrors');
    const concern = read(error, 'writeConcernErrors');
    const cause = read(error, 'cause');
    text = writeErrors instanceof Map && writeErrors.size > 0
      ? lowestText(writeErrors)
      : Array.isArray(concern) && concern.length > 0
        ? (readText((concern as unknown[])[0], 'message') ?? readText((concern as unknown[])[0], 'errmsg'))
        : cause instanceof Error && depth < MAX_DEPTH ? recordText(cause, depth + 1) : readText(error, 'message');
  } else {
    text = readText(error, 'message');
    if (text === undefined && !(error instanceof Error) && (typeof error === 'string' || typeof error === 'number')) text = String(error);
  }
  return safeText(text ?? '');
}
