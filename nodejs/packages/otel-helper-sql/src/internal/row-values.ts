/**
 * A row value that the application or the driver could not convert is not a
 * database failure (owner ruling for every language, 2026-12-08): the span is
 * Unset, the point a success and there is no record, whose text could be the
 * value. Only positive evidence of a conversion counts; a packet the driver
 * could not read is a failure.
 */
import { reportOnce } from '@staffops/otel-helper/internal/contrib';
import { errorTypeOf } from '@staffops/otel-helper/internal/db';

/**
 * `converted`: a rejected value of a call the server completed. `incomplete`: the
 * text may be a row value, but the call failed as well, or nothing shows that a
 * conversion failed: a failure whose record has no exception text (as Python).
 */
export type RowValue = 'converted' | 'incomplete';

/** The body of the record of an `incomplete` call (the same text as Python's). */
export const ROW_VALUE_MESSAGE = 'a row value could not be converted before the call was complete';

interface Frames {
  /** The `at …` lines after the message, which can hold anything. */
  readonly lines: readonly string[];
  /** Whether the stack is that of one error: code that chains errors by hand appends the stack of another. */
  readonly single: boolean;
}

const FRAME = /^\s+at /;

/** The frames of `err.stack`; undefined when its message cannot be told apart from them. */
function frames(err: object): Frames | undefined {
  try {
    const { stack, message } = err as { readonly stack?: unknown; readonly message?: unknown };
    if (typeof stack !== 'string' || typeof message !== 'string') return undefined;
    const header = message === '' ? '' : `: ${message}`;
    const at = stack.indexOf(header);
    if (at < 0) return undefined;
    // What follows the message on its own line is the header's end (the whole header when there is no message).
    const [, ...rest] = stack.slice(at + header.length).split('\n');
    const lines = rest.filter((line) => FRAME.test(line));
    const before = stack.slice(0, at).split('\n');
    return { lines, single: !before.some((line) => FRAME.test(line)) && rest.every((line) => FRAME.test(line) || line.trim() === '') };
  } catch {
    return undefined; // a getter that throws
  }
}

/** A copy of `err` for the failure record: its type and its frames, none of its text. */
export function withoutText(err: object): Error {
  const copy = new Error(ROW_VALUE_MESSAGE);
  copy.name = errorTypeOf(err);
  copy.stack = [`${copy.name}: ${ROW_VALUE_MESSAGE}`, ...(frames(err)?.lines ?? [])].join('\n');
  return copy;
}

const DRIVER = /[\\/]mysql2[\\/]lib[\\/]/;
const READER = /[\\/]mysql2[\\/]lib[\\/]packets[\\/]/;
/** The driver's method that parses a row (`Query.row`, `Execute.row`); its file also holds others, such as the query timeout. */
const ROW = /\.row (?:\[as [^\]]+\] )?\(.*[\\/]mysql2[\\/]lib[\\/]commands[\\/]query\.js:/;

/** Made by a packet reader: the first frame of the driver is one. */
function fromReader(own: Frames): boolean {
  return own.single && READER.test(own.lines.find((line) => DRIVER.test(line)) ?? '');
}

/** Made while a row was parsed, with no packet reader anywhere. */
function fromRow(own: Frames): boolean {
  return own.single && own.lines.some((line) => ROW.test(line)) && !own.lines.some((line) => READER.test(line));
}

/** Connections on which mysql2 (before `_rowError`) stopped reading inside a result: the next command reads what is left of it. */
const outOfStep = new WeakSet();

interface Command {
  readonly _rowError?: unknown;
  readonly _localStreamError?: unknown;
  readonly _fieldCount?: unknown;
  readonly _connection?: { readonly config?: { readonly typeCast?: unknown } } | null;
  readonly options?: { readonly typeCast?: unknown };
}

/**
 * What mysql2's callback error `err` is. The driver marks every exception of its
 * row parser on the command: `_rowError` (since 3.25.0), or before that
 * `_localStreamError` (since 2.2.0), which also holds the failure of a LOCAL
 * INFILE stream, whose result has no columns. A conversion is:
 *
 * - a `SyntaxError`: the driver's `JSON.parse`, or one in `typeCast`; nothing
 *   else in the row parser throws one;
 * - with a `typeCast` function, an error made while the row was parsed
 *   (the driver's `row` method in its frames) and not in a packet reader
 *   (`packets/`), which `typeCast` reaches through `field.string()` and `next()`.
 *
 * Neither counts when a packet reader's error is in the `cause` chain. A reader
 * error that `typeCast` replaces by one without a `cause` leaves no trace and is
 * taken for a conversion (documented; `typeCast` itself is never wrapped).
 *
 * Without `typeCast`, or from a reader: undefined, a failure like any other. An
 * error that shows neither (made in advance, a deep stack, a wrapped reader
 * error, the stacks of two errors, or any on a connection that is out of step): `incomplete`. So is an
 * error of `typeCast` in a version with another mark, with one WARN line.
 */
export function mysql2RowValue(command: unknown, err: unknown): RowValue | undefined {
  if (typeof command !== 'object' || command === null || err === undefined || err === null) return undefined;
  const { _rowError: row, _localStreamError: local, _fieldCount: fields, _connection: connection, options } = command as Command;
  const typeCast = typeof options?.typeCast === 'function' || typeof connection?.config?.typeCast === 'function';
  if (row !== err) {
    if (local !== err) return unmarked(typeCast, err);
    if (typeof fields !== 'number' || fields <= 0) return undefined; // LOCAL INFILE
  }
  let inStep = true;
  if (row !== err && typeof connection === 'object' && connection !== null) {
    inStep = !outOfStep.has(connection);
    outOfStep.add(connection);
  }
  if (typeof err !== 'object') return typeCast ? 'incomplete' : undefined;
  const own = frames(err);
  const evidence = inStep && own?.single !== false && !wrapsReaderError(err);
  if (errorTypeOf(err) === 'SyntaxError') return evidence ? 'converted' : 'incomplete';
  if (!typeCast || (own !== undefined && fromReader(own))) return undefined;
  return evidence && own !== undefined && fromRow(own) ? 'converted' : 'incomplete';
}

/** An error without a mark is the server's or the connection's, unless its frames show a row being parsed for `typeCast`. */
function unmarked(typeCast: boolean, err: unknown): RowValue | undefined {
  if (!typeCast || typeof err !== 'object' || err === null) return undefined;
  const own = frames(err);
  if (own === undefined || fromReader(own) || !own.lines.some((line) => ROW.test(line))) return undefined;
  reportOnce(
    'sv8:mysql2-row-values',
    '@staffops/otel-helper-sql: this mysql2 version does not mark the errors of a typeCast function; a row value that typeCast rejects is reported as a failed query, without its text',
  );
  return 'incomplete';
}

/** Longest `cause` chain read; a longer one is no evidence. */
const MAX_CAUSES = 16;

/**
 * Whether a packet reader made, or may have made, an error in the `cause` chain
 * of `err`: one whose frames cannot be read is no evidence of a conversion. (The
 * `SyntaxError` of the reader's `JSON.parse` is one.)
 */
function wrapsReaderError(err: object): boolean {
  const seen = new Set<object>([err]);
  let current = err;
  try {
    for (let i = 0; i < MAX_CAUSES; i++) {
      const { cause } = current as { readonly cause?: unknown };
      if (typeof cause !== 'object' || cause === null || seen.has(cause)) return false;
      if (errorTypeOf(cause) !== 'SyntaxError') {
        const own = frames(cause);
        if (own === undefined || own.lines.some((line) => READER.test(line))) return true;
      }
      seen.add(cause);
      current = cause;
    }
  } catch {
    // A getter that throws.
  }
  return true;
}
