/**
 * The `Instrumentation` returned by `mongoInstrumentation()` and the
 * per-process state it shares, on the core `internal/contrib` registry (the
 * `-sql` / `-redis` model): one instance per process, enables counted, the
 * scope `StaffOps.OtelHelper.Mongo` on its tracer and meter (design MG-D9),
 * the core instrumentations built first (task A41), and the driver files the
 * app loaded before the hooks existed required again on the first enable.
 *
 * The instrumentation is the package's own `InstrumentationBase` (official
 * `@opentelemetry/instrumentation`): contrib `instrumentation-mongodb` is not
 * used (owner Q18; it makes one span per command). It patches six driver
 * files with `InstrumentationNodeModuleFile` (`patches.ts`, `events.ts`); each patch checks
 * the installed driver version first (`version.ts`): outside the tested
 * range, one diagnostics line and nothing patched.
 */
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import type { Histogram } from '@opentelemetry/api';
import { InstrumentationBase, InstrumentationNodeModuleDefinition, InstrumentationNodeModuleFile, isWrapped } from '@opentelemetry/instrumentation';
import { appDirectories, contribRegistry, MONGO_SCOPE, reportContained, reportOnce } from '@staffops/otel-helper/internal/contrib';
import { legacyKeysMode, SCHEMA_URL } from '@staffops/otel-helper/internal/db';
import { wrapConnectionCommand } from './events';
import { wrapBulkExecute, wrapClientBulkExecute, wrapExecuteOperation, wrapInsertMany, wrapSessionCall, wrapWithTransaction, type Callable } from './patches';
import { read } from './read';
import { bindTelemetry } from './state';
import { SUPPORTED_TEXT, supportedVersion } from './version';

export const NAME = '@staffops/otel-helper-mongo';
/** Version of this package; a test keeps it equal to package.json `version`. */
export const VERSION = '0.3.0-rc.2';

/** The one library of this package. */
export const LIBRARIES = ['mongodb'] as const;
export type Library = (typeof LIBRARIES)[number];

/** semconv v1.45 advice for `db.client.operation.duration` (as Go, Python and the SQL path). */
export const BUCKETS: readonly number[] = Object.freeze([0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10]);
export const METRIC_NAME = 'db.client.operation.duration';

/**
 * A patch target: the file, the object holding the function (the module's exports or a class prototype), the
 * function, its wrapper. No parameter is named `exports`: in the CommonJS output `exports.TARGETS` would then
 * read the driver module's exports (CI on 3a4de20: `TypeError: Cannot read properties of undefined (reading 'filter')`).
 */
interface Target {
  readonly file: string;
  readonly holder: (moduleExports: unknown) => unknown;
  readonly name: string;
  readonly wrap: (original: Callable) => Callable;
}

const prototypeOf = (className: string) => (moduleExports: unknown): unknown => read(read(moduleExports, className), 'prototype');

/** The patch points (MG-D3) and the span-less wrappers, by driver file. */
export const TARGETS: readonly Target[] = Object.freeze([
  { file: 'lib/operations/execute_operation.js', holder: (moduleExports: unknown) => moduleExports, name: 'executeOperation', wrap: wrapExecuteOperation },
  { file: 'lib/bulk/common.js', holder: prototypeOf('BulkOperationBase'), name: 'execute', wrap: wrapBulkExecute },
  { file: 'lib/operations/client_bulk_write/executor.js', holder: prototypeOf('ClientBulkWriteExecutor'), name: 'execute', wrap: wrapClientBulkExecute },
  { file: 'lib/sessions.js', holder: prototypeOf('ClientSession'), name: 'commitTransaction', wrap: (o: Callable) => wrapSessionCall('commitTransaction', o) },
  { file: 'lib/sessions.js', holder: prototypeOf('ClientSession'), name: 'abortTransaction', wrap: (o: Callable) => wrapSessionCall('abortTransaction', o) },
  { file: 'lib/sessions.js', holder: prototypeOf('ClientSession'), name: 'withTransaction', wrap: wrapWithTransaction },
  { file: 'lib/collection.js', holder: prototypeOf('Collection'), name: 'insertMany', wrap: wrapInsertMany },
  // The commands of an operation (owner ruling 2026-12-10: no command monitoring).
  { file: 'lib/cmap/connection.js', holder: prototypeOf('Connection'), name: 'command', wrap: wrapConnectionCommand },
]);

/** The files, in the order they are patched (and required again when cached). */
export const FILES: readonly string[] = Object.freeze([...new Set(TARGETS.map((t) => t.file))]);

/** One line per process for a driver outside the tested range (MG-D3 safeguard). */
export function reportUnsupported(version: unknown): void {
  reportOnce(
    'mongo:unsupported-version',
    `${NAME}: MongoDB is not instrumented: the mongodb driver ${typeof version === 'string' ? version : '(unknown version)'} is outside the tested versions ${SUPPORTED_TEXT}; the application is not affected`,
  );
}

/** One line per process for a driver whose patch target has another shape (nothing of that file is patched). */
function reportMissing(target: string): void {
  reportOnce(`mongo:missing-target:${target}`, `${NAME}: MongoDB is not fully instrumented: the mongodb driver has no ${target} of the expected shape; the application is not affected`);
}

/** The package's own instrumentation of the `mongodb` driver. */
export class MongoDriverInstrumentation extends InstrumentationBase {
  // `declare`: no class field, so the value `_updateMetricInstruments` sets during `super()` is kept.
  private declare histogramValue: Histogram | undefined;

  constructor() {
    super(NAME, VERSION, { enabled: true });
    bindTelemetry({
      enabled: () => this.isEnabled(),
      tracer: () => this.tracer,
      histogram: () => this.histogramValue,
    });
  }

  protected override init(): InstrumentationNodeModuleDefinition {
    const files = FILES.map((file) => new InstrumentationNodeModuleFile(
      join('mongodb', ...file.split('/')),
      ['*'],
      (moduleExports: unknown, version?: string) => this.patchFile(file, moduleExports, version),
      (moduleExports?: unknown) => {
        this.unpatchFile(file, moduleExports);
      },
    ));
    return new InstrumentationNodeModuleDefinition('mongodb', ['*'], undefined, undefined, files);
  }

  /**
   * Wraps every target of `file` when the driver is in range and the targets have the expected shape.
   * Runs inside the application's `require()` (require-in-the-middle): a throw here is the helper's own
   * failure (AGENTS.md principle 8), so it is reported once (type only), the targets of the file already
   * wrapped are restored, and the module is returned unpatched (MT6 follow-up, 2026-12-10: the api-range
   * install test crashed `require('mongodb')` on 3a4de20).
   */
  patchFile(file: string, moduleExports: unknown, version: string | undefined): unknown {
    try {
      if (!supportedVersion(version)) {
        reportUnsupported(version);
        return moduleExports;
      }
      const targets = TARGETS.filter((t) => t.file === file);
      const holders = targets.map((t) => t.holder(moduleExports));
      const missing = targets.find((t, i) => typeof read(holders[i], t.name) !== 'function');
      if (missing !== undefined) {
        reportMissing(`${missing.name} in ${file}`);
        return moduleExports;
      }
      targets.forEach((t, i) => {
        this._wrap(holders[i] as Record<string, Callable>, t.name, (original: Callable) => t.wrap(original));
      });
    } catch (err) {
      reportContained('mongo:patch', err, `${NAME}: MongoDB is not instrumented: a driver file could not be patched; the application is not affected`, { file });
      this.unpatchFile(file, moduleExports);
    }
    return moduleExports;
  }

  /** Restores every wrapped target of `file`; a throw is reported once (type only), never into the caller. */
  unpatchFile(file: string, moduleExports: unknown): void {
    for (const t of TARGETS.filter((target) => target.file === file)) {
      try {
        const holder = t.holder(moduleExports);
        const current = read(holder, t.name);
        if (typeof current === 'function' && isWrapped(current)) this._unwrap(holder as Record<string, Callable>, t.name);
      } catch (err) {
        reportContained('mongo:unpatch', err, `${NAME}: a MongoDB driver function could not be restored; the application is not affected`, { file });
      }
    }
  }

  protected override _updateMetricInstruments(): void {
    this.histogramValue = this.meter.createHistogram(METRIC_NAME, {
      unit: 's',
      description: 'Duration of database client operations.',
      advice: { explicitBucketBoundaries: [...BUCKETS] },
    });
  }
}

/** The per-process state: the shared instance, counted enables, the bindings and the re-require of cached driver files. */
export const registry = contribRegistry<Library>({
  name: NAME,
  version: VERSION,
  scope: MONGO_SCOPE,
  meterSchemaUrl: SCHEMA_URL,
  libraries: LIBRARIES,
  // The covered name: setup() rejects contrib instrumentation-mongodb passed next to this package (two span sets).
  contrib: { mongodb: '@opentelemetry/instrumentation-mongodb' },
  packages: { mongodb: ['mongodb'] },
  build: () => new MongoDriverInstrumentation(),
  patchedFiles: { mongodb: FILES.map((file) => ['mongodb', file] as const) },
  tracerProvider: (_library, provider) => provider,
  meterProvider: (_library, provider) => provider,
});

export { legacyKeysMode };

/** The version of the `mongodb` the app resolves, or undefined (not installed, or not visible from the app's directories). */
export function installedDriverVersion(dirs: readonly string[] = appDirectories()): string | undefined {
  for (const dir of dirs) {
    try {
      const file = createRequire(join(dir, 'noop.js')).resolve('mongodb/package.json');
      // Read, not required: require() would cache the file for the process.
      const manifest: unknown = JSON.parse(readFileSync(file, 'utf8'));
      const version = read(manifest, 'version');
      return typeof version === 'string' ? version : undefined;
    } catch {
      // Not from this directory.
    }
  }
  return undefined;
}

