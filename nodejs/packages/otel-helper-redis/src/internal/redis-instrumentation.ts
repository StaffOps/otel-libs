/**
 * The `Instrumentation` returned by `redisInstrumentation()` and the
 * per-process state it shares (the `-sql` model, on the core
 * `internal/contrib` registry).
 *
 * One per process: the contrib instrumentations are built once and shared by
 * every result, and so are their enable state and bindings. Several results
 * enable a contrib instrumentation once (a count per child); the last one
 * disabled turns it off. Pass one `redisInstrumentation()` to each `setup()`.
 */
import { join } from 'node:path';
import type { Instrumentation } from '@opentelemetry/instrumentation';
import type * as IORedis from '@opentelemetry/instrumentation-ioredis';
import type * as Redis from '@opentelemetry/instrumentation-redis';
import { contribRegistry, REDIS_SCOPE } from '@staffops/otel-helper/internal/contrib';
import { dbMeterProvider, dbTracerProvider, legacyKeysMode, recordFailureWithoutSpan, SCHEMA_URL, type DbTracerOptions } from '@staffops/otel-helper/internal/db';
import { deferringTracerProvider } from './connection-spans';
import type { Definition } from './definitions';
import { isIgnored, oneSpanPerCommand, settleClusterCalls as settleIoredisCluster } from './ioredis';
import { instrumentationLoadError, LIBRARIES, PACKAGES, type Library } from './libraries';
import { nodeRedisAborted, settleClusterCalls as settleNodeRedisCluster, skipNodeRedisRecord, watchBatches } from './node-redis';
import { safeRedisText } from './record-text';
import { commandSpanName, redisResponseCode, sanitizedStatement } from './statement';

export const NAME = '@staffops/otel-helper-redis';
/** Version of this package; a test keeps it equal to package.json `version`. */
export const VERSION = '0.3.0-rc.2';

/** The contrib module and its `instrumentationName` per library. */
export const CONTRIB: Readonly<Record<Library, string>> = Object.freeze({
  redis: '@opentelemetry/instrumentation-redis',
  ioredis: '@opentelemetry/instrumentation-ioredis',
});

/* eslint-disable @typescript-eslint/no-require-imports -- loaded on demand, so a failure is reported in D14 words */
const LOADERS: Readonly<Record<Library, () => unknown>> = {
  redis: () => require('@opentelemetry/instrumentation-redis') as typeof Redis,
  ioredis: () => require('@opentelemetry/instrumentation-ioredis') as typeof IORedis,
};
/* eslint-enable @typescript-eslint/no-require-imports */

const NODE_REDIS_FILES = ['commander.js', 'client/index.js', 'client/multi-command.js', 'cluster/index.js', 'cluster/multi-command.js'].map((f) => join('dist', 'lib', ...f.split('/')));

/**
 * Files each library's instrumentation patches, required again on the first
 * enable when they are cached (core `internal/contrib`): [package, file inside
 * it, '' = its main entry]. node-redis 4+ is patched in `@redis/client`
 * (`@node-redis/client` for 4.0 pre-releases), node-redis 2–3 in `redis`.
 */
const PATCHED_FILES: Readonly<Record<Library, readonly (readonly [string, string])[]>> = {
  redis: [...['@redis/client', '@node-redis/client'].flatMap((pkg) => NODE_REDIS_FILES.map((file) => [pkg, file] as const)), ['redis', '']],
  ioredis: [['ioredis', '']],
};

export { legacyKeysMode };

function build(library: Library): Instrumentation {
  // Not `exports`: in the CommonJS output that would shadow the module's own.
  let loaded: unknown;
  try {
    loaded = LOADERS[library]();
  } catch (err) {
    throw instrumentationLoadError(CONTRIB[library], err);
  }
  // Both contribs: arguments never recorded (`sanitizedStatement`), and a
  // span without a parent too, as Go and Python (ioredis defaults
  // `requireParentSpan` to true, instrumentation-redis to false). No request
  // or response hook: nothing reads command values.
  if (library === 'redis') {
    const { RedisInstrumentation } = loaded as typeof Redis;
    const instrumentation = new RedisInstrumentation({ requireParentSpan: false, dbStatementSerializer: sanitizedStatement });
    watchBatches(instrumentation);
    settleNodeRedisCluster(instrumentation, withoutSpan(library));
    return instrumentation;
  }
  const { IORedisInstrumentation } = loaded as typeof IORedis;
  class Instrumented extends IORedisInstrumentation {
    override init(): ReturnType<IORedis.IORedisInstrumentation['init']> {
      const definitions = super.init();
      settleIoredisCluster(definitions as unknown as readonly Definition[], withoutSpan(library));
      return definitions;
    }
  }
  return oneSpanPerCommand(new Instrumented({ requireParentSpan: false, dbStatementSerializer: sanitizedStatement }));
}

/** What the spans and records of each library get (contract D1 "DB error status", D16). */
function tracerOptions(library: Library): DbTracerOptions {
  return {
    legacyKeys: legacyKeysMode(),
    legacyStatement: true,
    spanName: commandSpanName,
    responseStatusCode: redisResponseCode,
    // ADR-014 (A52): type-only exception event, one correlated ERROR record per failed call.
    exceptionRecords: true,
    cleanText: safeRedisText,
    skipRecord: library === 'redis' ? skipNodeRedisRecord : isIgnored,
  };
}

const withoutSpan = (library: Library) => (err: unknown): void => {
  if (library !== 'redis' || !nodeRedisAborted(err)) recordFailureWithoutSpan(err, tracerOptions(library), 'redis');
};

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
  scope: REDIS_SCOPE,
  meterSchemaUrl: SCHEMA_URL,
  libraries: LIBRARIES,
  contrib: CONTRIB,
  packages: PACKAGES,
  build,
  patchedFiles: PATCHED_FILES,
  tracerProvider: (library, provider) => {
    const spans = dbTracerProvider(provider, tracerOptions(library));
    // ioredis's own connection spans only when a command fails (specs/semconv-v1.45 SV12, Q16; `connection-spans.ts`).
    return library === 'ioredis' ? deferringTracerProvider(spans) : spans;
  },
  // Neither contrib records metrics today (design D-JS14); bound through the
  // same wrapper as `-sql` so a contrib release that adds them gets the
  // legacy key and the generation guard without a change here.
  meterProvider: (_library, provider, current) => dbMeterProvider(provider, { legacyKeys: legacyKeysMode(), current }),
});

/** Test seam: the contrib instrumentations of a result (never part of the API). */
export const childrenForTests = (instrumentation: unknown): readonly Instrumentation[] => registry.children(instrumentation);
