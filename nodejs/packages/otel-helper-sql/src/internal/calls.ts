/**
 * The query whose span upstream has just started. Both instrumentations start
 * the span and then, in the same synchronous step, reach the seam that needs to
 * know it (`_patchCallbackQuery` of mysql2, the original `query` of pg), so one
 * slot is enough.
 */
import type { Span } from '@opentelemetry/api';
import type { RowValue } from './row-values';

/** One query span and what its driver's seams know about it. */
export interface QueryCall {
  /** The span upstream holds. */
  readonly span: Span;
  /** mysql2: the query has a callback, which comes after its last result; an earlier end of the span does not count. */
  callbackOnly: boolean;
  /** mysql2: the callback is ending the span. */
  settling: boolean;
  /** mysql2: upstream ended the span before the callback. */
  deferred: boolean;
  /** pg: what the rejection of this query is, set before upstream sees it; undefined: not a row value. */
  row: RowValue | undefined;
  /**
   * pg: the error object of a failed query, set before upstream sees it
   * (instrumentation-pg hands the span only its text): the A36 record's stack.
   */
  error?: unknown;
}

let started: QueryCall | undefined;

export function startedCall(call: QueryCall): void {
  started = call;
}

/** The query whose span was started last, once. */
export function takeCall(): QueryCall | undefined {
  const call = started;
  started = undefined;
  return call;
}
