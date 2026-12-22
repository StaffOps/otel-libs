/**
 * The driver versions this package patches (specs/mongodb-instrumentation
 * MG-D3, task MT6): the minors read and patched point by point, inclusive.
 * The patch points (`lib/operations/execute_operation.js` `executeOperation`,
 * `lib/bulk/common.js` `BulkOperationBase.prototype.execute`,
 * `lib/operations/client_bulk_write/executor.js`
 * `ClientBulkWriteExecutor.prototype.execute`, `lib/sessions.js` commit,
 * abort and `withTransaction`, `lib/collection.js` `insertMany`,
 * `lib/cmap/connection.js` `Connection.prototype.command`) have the same shape in every release from
 * 7.0.0 to 7.10.0 (read 2026-12-10 from the npm tarballs of the newest patch
 * of each minor). 6.x is left out: before 6.19 `executeOperation` does not
 * record the attempt's server on the operation, and 6.19 to 6.22 would add
 * four CI legs for a line in maintenance (owner choice).
 */

/** Lowest and highest supported `[major, minor]`, inclusive. */
export const SUPPORTED: readonly [readonly [number, number], readonly [number, number]] = [[7, 0], [7, 10]];

/** The range in the words of the diagnostics line and the README. */
export const SUPPORTED_TEXT = '7.0 to 7.10';

/**
 * Whether `version` (a `package.json` version) is a release in
 * {@link SUPPORTED}. A pre-release (`7.11.0-dev.…`) is not: its patch points
 * were never read.
 */
export function supportedVersion(version: unknown): boolean {
  if (typeof version !== 'string') return false;
  const match = /^(\d+)\.(\d+)\.\d+$/.exec(version);
  if (match === null) return false;
  const major = Number(match[1]);
  const minor = Number(match[2]);
  const [low, high] = SUPPORTED;
  const key = major * 1000 + minor;
  return key >= low[0] * 1000 + low[1] && key <= high[0] * 1000 + high[1];
}
