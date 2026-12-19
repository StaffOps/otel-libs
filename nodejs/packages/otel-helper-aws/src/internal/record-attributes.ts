/**
 * The attributes of an AWS failure record (contract design D16, amendment of
 * 2026-12-08, task A53). Its text is the core's `safeText`: a request value the
 * service quotes stays (ADR-014: the detail is in the log).
 */
import type { Attributes } from '@opentelemetry/api';
import { awsErrorType, errorRequestId } from './attributes';

/** Start attributes of a call that its record also has. */
const RECORD_KEYS = ['rpc.system', 'rpc.system.name', 'rpc.service', 'rpc.method', 'db.system.name'] as const;
const REQUEST_ID = /^[!-~]{1,128}$/;

/**
 * What tells the record apart: `error.type`, the RPC keys, `db.system.name`
 * (DynamoDB), and of the response `http.response.status_code` and
 * `aws.request_id`. From the start attributes and the error only.
 */
export function awsRecordAttributes(err: unknown, start: Attributes): Record<string, string | number> {
  const out: Record<string, string | number> = {};
  for (const key of RECORD_KEYS) {
    const value = start[key];
    if (typeof value === 'string') out[key] = value;
  }
  out['error.type'] = awsErrorType(err);
  const status = (err as { readonly $metadata?: { readonly httpStatusCode?: unknown } } | null | undefined)?.$metadata?.httpStatusCode;
  if (typeof status === 'number' && Number.isInteger(status) && status >= 100 && status <= 599) out['http.response.status_code'] = status;
  const requestId = errorRequestId(err);
  if (requestId !== undefined && REQUEST_ID.test(requestId)) out['aws.request_id'] = requestId;
  return out;
}
