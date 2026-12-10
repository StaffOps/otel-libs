/**
 * `@staffops/otel-helper-mongo` — MongoDB instrumentation for
 * `@staffops/otel-helper` (opt-in; specs/mongodb-instrumentation, task MT6).
 * Go `ext/otelmongo`, Python `staffops_otel_helper.ext.mongo`.
 *
 * ```js
 * const { setup } = require('@staffops/otel-helper');
 * const { mongoInstrumentation } = require('@staffops/otel-helper-mongo');
 * setup({ instrumentations: [mongoInstrumentation()] });
 * const { MongoClient } = require('mongodb'); // the driver, 7.0 to 7.10
 * ```
 *
 * One CLIENT span per API call (design MG-D2) under the scope
 * `StaffOps.OtelHelper.Mongo`: server selection, pool checkout and retries
 * are inside it; a bulk write split into several server batches is one span;
 * a cursor batch the caller asks for (`getMore`) is its own span, with the
 * cursor id and a link to the span that created the cursor; `killCursors` and
 * `endSessions` have no span. Keys (semconv v1.45): `db.system.name=mongodb`
 * (and the legacy `db.system` by `OTEL_SEMCONV_STABILITY_OPT_IN`),
 * `db.namespace`, `db.collection.name`, `db.operation.name` (the command
 * name), `db.operation.batch.size` (a `bulkWrite` of two or more requests,
 * never `insertMany`), `server.address` (the client's configured address),
 * `network.peer.*` (the last attempt's server). No query text.
 *
 * A failed call ends ERROR without a description, with
 * `db.response.status_code` and `error.type` = the server code (else the
 * error's type name), a type-only `exception` event and one ERROR record in
 * the span's context (server text and stack; none for a sensitive command).
 * The caller's cancellation (`AbortError`) and a swallowed abort are not
 * failures. `db.client.operation.duration` once per call (no exemplars in
 * Node.js).
 *
 * The package patches internal driver functions (the driver has no operation
 * hook): the installed `mongodb` must be in the tested range, else one
 * diagnostics line and nothing is patched. The commands of an operation
 * (attempts, `network.peer.*`, cursor ids) come from the patched
 * `Connection.prototype.command`; command monitoring is never turned on.
 */
import type { Instrumentation } from '@opentelemetry/instrumentation';
import { installedDriverVersion, legacyKeysMode, registry, reportUnsupported } from './internal/mongo-instrumentation';
import { settings } from './internal/state';
import { supportedVersion } from './internal/version';

export { VERSION } from './internal/mongo-instrumentation';

/** Options of {@link mongoInstrumentation}. */
export interface MongoInstrumentationOptions {
  /**
   * `false` drops `db.namespace` and `db.collection.name` from
   * `db.client.operation.duration` (spans keep them), for a database- or
   * collection-per-tenant schema. Default `true`.
   */
  readonly metricTarget?: boolean | undefined;
}

/** What {@link mongoInstrumentation} returns. */
export interface MongoInstrumentation extends Instrumentation {
  /** The libraries this instance instruments (`mongodb`). */
  readonly libraries: readonly string[];
  /** The instrumentation names it covers (`setup()` rejects contrib `instrumentation-mongodb` next to it). */
  readonly coveredInstrumentations: readonly string[];
}

function typeName(value: unknown): string {
  if (value === null) return 'null';
  if (Array.isArray(value)) return 'array';
  return typeof value;
}

function checkOptions(options: unknown): MongoInstrumentationOptions {
  if (options === undefined) return {};
  const proto: unknown = typeof options === 'object' && options !== null && !Array.isArray(options) ? Object.getPrototypeOf(options) : undefined;
  if (proto !== Object.prototype && proto !== null) throw new TypeError(`mongoInstrumentation(): options must be an object, got ${typeName(options)}`);
  const o = options as Record<string, unknown>;
  const extra = Object.keys(o).filter((k) => o[k] !== undefined && k !== 'metricTarget');
  if (extra.length > 0) throw new TypeError(`mongoInstrumentation(): options has unknown key(s) ${extra.sort().join(', ')}`);
  const { metricTarget } = o;
  if (metricTarget !== undefined && typeof metricTarget !== 'boolean') throw new TypeError(`mongoInstrumentation(): metricTarget must be a boolean, got ${typeName(metricTarget)}`);
  return metricTarget === undefined ? {} : { metricTarget };
}

/**
 * MongoDB instrumentation for `setup({ instrumentations: [mongoInstrumentation()] })`.
 * Create it (and call `setup()`) before the app requires `mongodb`, and before it
 * connects its clients. (A driver required earlier is patched on the first
 * enable only when no other instrumentation existed when it was loaded: the
 * shared require hook caches a file it saw unpatched, silently.) One
 * per process: every call returns an instrumentation of the same shared
 * state, and the last call's options apply. The first call of this or another
 * database factory reads `OTEL_SEMCONV_STABILITY_OPT_IN` for the process.
 *
 * @throws TypeError on invalid options (contract R8).
 */
export function mongoInstrumentation(options?: MongoInstrumentationOptions): MongoInstrumentation {
  const o = checkOptions(options);
  settings.metricTarget = o.metricTarget ?? true;
  settings.legacyKeys = legacyKeysMode();
  const version = installedDriverVersion();
  if (version !== undefined && !supportedVersion(version)) reportUnsupported(version);
  return registry.instrument({});
}
