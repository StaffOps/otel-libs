/**
 * The `Instrumentation` returned by `sqlInstrumentation()` and the per-process
 * state it shares (on the core `internal/contrib` registry).
 *
 * One per process: the contrib instrumentations are built once and shared by
 * every result, and so are their enable state and bindings. Several results
 * enable a contrib instrumentation once (a count per child); the last one
 * disabled turns it off. Pass one `sqlInstrumentation()` to each `setup()`.
 */
import * as path from 'node:path';
import type { Tracer } from '@opentelemetry/api';
import type { Instrumentation } from '@opentelemetry/instrumentation';
import type * as Mysql2 from '@opentelemetry/instrumentation-mysql2';
import type * as Pg from '@opentelemetry/instrumentation-pg';
import { contribRegistry, reportOnce, SQL_SCOPE } from '@staffops/otel-helper/internal/contrib';
import { legacyKeysMode, SCHEMA_URL } from '@staffops/otel-helper/internal/db';
import { watchMysql2Connections } from './address';
import { connectOnErrorTracerProvider } from './connect-spans';
import { ownDuration } from './duration';
import { instrumentationLoadError, LIBRARIES, type Library } from './libraries';
import { watchPgRows } from './pg-rows';
import { unwatchPoolFailures, watchPoolFailures } from './pool-failures';
import { dbMeterProvider, dbTracerProvider } from './providers';
import { holdMysql2Errors } from './status-codes';

export const NAME = '@staffops/otel-helper-sql';
/** Version of this package; a test keeps it equal to package.json `version`. */
export const VERSION = '0.3.0-rc.2';

/** The contrib module and its `instrumentationName` per library. */
export const CONTRIB: Readonly<Record<Library, string>> = Object.freeze({
  pg: '@opentelemetry/instrumentation-pg',
  mysql2: '@opentelemetry/instrumentation-mysql2',
});

/* eslint-disable @typescript-eslint/no-require-imports -- loaded on demand, so a failure is reported in D14 words */
const LOADERS: Readonly<Record<Library, () => unknown>> = {
  pg: () => require('@opentelemetry/instrumentation-pg') as typeof Pg,
  mysql2: () => require('@opentelemetry/instrumentation-mysql2') as typeof Mysql2,
};
/* eslint-enable @typescript-eslint/no-require-imports */

/**
 * Files each library's instrumentation patches, required again on the first
 * enable when they are cached (core `internal/contrib`): [package, file inside
 * it, '' = its main entry].
 */
const PATCHED_FILES: Readonly<Record<Library, readonly (readonly [string, string])[]>> = {
  pg: [['pg', ''], ['pg', path.join('lib', 'client.js')], ['pg', path.join('lib', 'native', 'client.js')], ['pg-pool', '']],
  mysql2: [['mysql2', ''], ['mysql2', 'promise.js'], ['mysql2', path.join('lib', 'connection.js')]],
};

/**
 * `OTEL_SEMCONV_STABILITY_OPT_IN` database mode, read once per process by the
 * first `sqlInstrumentation()` or `redisInstrumentation()` (as Go's first
 * `Open`): the core's `internal/db` keeps it.
 */
export { legacyKeysMode };

function build(library: Library): Instrumentation {
  // Not `exports`: in the CommonJS output that would shadow the module's own.
  let loaded: unknown;
  try {
    loaded = LOADERS[library]();
  } catch (err) {
    throw instrumentationLoadError(CONTRIB[library], err);
  }
  if (library === 'pg') {
    const { PgInstrumentation } = loaded as typeof Pg;
    // Bound values (`db.postgresql.values`) are never recorded; nothing is added to the SQL text.
    const instrumentation = new PgInstrumentation({ enhancedDatabaseReporting: false, addSqlCommenterCommentToQueries: false });
    watchPgRows(instrumentation);
    ownDuration(library, instrumentation, VERSION);
    return instrumentation;
  }
  const { MySQL2Instrumentation } = loaded as typeof Mysql2;
  // A pool query that gets no connection has no upstream span (specs/semconv-v1.45 SV12, Q17;
  // `pool-failures.ts`): the main module's Pool is watched with upstream's definitions.
  class Instrumented extends MySQL2Instrumentation {
    override init(): ReturnType<Mysql2.MySQL2Instrumentation['init']> {
      const definitions = super.init();
      const main = (definitions as unknown as { name?: string; patch?: (e: unknown, v?: string) => unknown; unpatch?: (e: unknown, v?: string) => unknown }[]).find((d) => d.name === 'mysql2');
      if (main === undefined) {
        // Another instrumentation-mysql2 layout: said once, never skipped silently (review round 2).
        reportOnce('sv12:mysql2-pool-definition', '@staffops/otel-helper-sql: instrumentation-mysql2 has no definition for the mysql2 module; a pool query that gets no connection has no span, record or point');
      } else {
        const { patch, unpatch } = main;
        const self = this as unknown as { _wrap: Parameters<typeof watchPoolFailures>[1]; _unwrap: Parameters<typeof unwatchPoolFailures>[1]; tracer: Tracer };
        main.patch = (exports: unknown, version?: string): unknown => {
          const result = patch === undefined ? exports : patch(exports, version);
          watchPoolFailures((exports as { Pool?: { prototype?: unknown } } | undefined)?.Pool?.prototype, (...a) => self._wrap(...a), () => self.tracer);
          return result;
        };
        main.unpatch = (exports: unknown, version?: string): unknown => {
          unwatchPoolFailures((exports as { Pool?: { prototype?: unknown } } | undefined)?.Pool?.prototype, (...a) => self._unwrap(...a));
          return unpatch?.(exports, version);
        };
      }
      return definitions;
    }
  }
  // Upstream formats the bound values into `db.query.text` unless masking is
  // on; the identity mask records the statement as written (placeholders
  // kept), as Go, Python and instrumentation-pg do.
  const instrumentation = new Instrumented({ maskStatement: true, maskStatementHook: (query: string) => query, addSqlCommenterCommentToQueries: false });
  // The server error number of a failed callback or promise query (D16, A44):
  // held for the span's setStatus through upstream's private _patchCallbackQuery.
  holdMysql2Errors(instrumentation);
  watchMysql2Connections(instrumentation);
  ownDuration(library, instrumentation, VERSION);
  return instrumentation;
}

/**
 * The per-process state: shared contrib instances, counted enables, bindings,
 * the re-require of preloaded files and the one-time reports (core
 * `internal/contrib`).
 */
export const registry = contribRegistry<Library>({
  name: NAME,
  version: VERSION,
  // Every span and meter under StaffOps.OtelHelper.*; dbMeterProvider rewrites every synchronous
  // instrument, so the meters declare semconv 1.45.0 (specs/semconv-v1.45 SV-D11).
  scope: SQL_SCOPE,
  meterSchemaUrl: SCHEMA_URL,
  libraries: LIBRARIES,
  contrib: CONTRIB,
  packages: { pg: ['pg'], mysql2: ['mysql2'] },
  build,
  patchedFiles: PATCHED_FILES,
  tracerProvider: (library, provider) => {
    const spans = dbTracerProvider(provider, { legacyKeys: legacyKeysMode(), querySpans: library, statusCodes: library, duration: library });
    // pg's connect spans only when they fail (specs/semconv-v1.45 SV12, `connect-spans.ts`).
    return library === 'pg' ? connectOnErrorTracerProvider(spans) : spans;
  },
  // Always a new bind (core): instrumentation-pg re-creates its instruments
  // and moves the pool max onto them; the older instruments go quiet.
  meterProvider: (_library, provider, current) => dbMeterProvider(provider, { legacyKeys: legacyKeysMode(), current }),
});

/** Test seam: the contrib instrumentations of a result (never part of the API). */
export const childrenForTests = (instrumentation: unknown): readonly Instrumentation[] => registry.children(instrumentation);
