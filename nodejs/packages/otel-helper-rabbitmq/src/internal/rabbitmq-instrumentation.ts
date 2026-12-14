/**
 * The `Instrumentation` returned by `rabbitmqInstrumentation()` and the
 * per-process state it shares, on the core `internal/contrib` registry (the
 * `-mongo` model): one instance per process, enables counted, the scope
 * `StaffOps.OtelHelper.RabbitMQ` on its tracer and meter with the semconv
 * v1.45 schema URL (MQ16, design MQ-D16), the core instrumentations built
 * first (task A41), and the amqplib files the app loaded before the hooks
 * existed required again on the first enable.
 *
 * The instrumentation is the package's own `InstrumentationBase` (official
 * `@opentelemetry/instrumentation`): contrib `instrumentation-amqplib` is not
 * used (design MQ-D2: it emits older keys, ends process spans at the ack and
 * keeps the user and the virtual host in `messaging.url`). Each patch checks
 * the installed amqplib version first (`version.ts`): outside the tested
 * range, one diagnostics line and nothing patched. A target already wrapped
 * by another instrumentation (shimmer `__wrapped`) leaves its file unpatched,
 * with one line (design MQ-D17).
 */
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { ValueType, type MeterProvider, type TracerOptions, type TracerProvider } from '@opentelemetry/api';
import { InstrumentationBase, InstrumentationNodeModuleDefinition, InstrumentationNodeModuleFile, isWrapped } from '@opentelemetry/instrumentation';
import { appDirectories, contribRegistry, reportContained, reportOnce } from '@staffops/otel-helper/internal/contrib';
import { VERSION_REF } from './gauge';
import { BUCKETS, M_CONSUMED, M_OPERATION_DURATION, M_PROCESS_DURATION, M_SENT, NAME, RABBITMQ_SCOPE, SCHEMA_URL } from './keys';
import {
  OWN_WRAPPERS, wrapAccept, wrapAssertQueue, wrapCallbackConnect, wrapChannelToClosed, wrapConfirmPublish, wrapConnect, wrapConnectionToClosed,
  wrapConsume, wrapGet, wrapNack, wrapNackAll, wrapOpen, wrapPromiseConnect, wrapPublish, wrapReject, type Callable,
} from './patches';
import { read } from './read';
import { bindTelemetry, type Instruments } from './state';
import { SUPPORTED_TEXT, supportedVersion } from './version';

export { NAME };
/** Version of this package; a test keeps it equal to package.json `version`. */
export const VERSION = '0.3.0-rc.2';
VERSION_REF.value = VERSION;

/** The one library of this package. */
export const LIBRARIES = ['amqplib'] as const;
export type Library = (typeof LIBRARIES)[number];

/**
 * A patch target: the file, the object holding the function (the module's exports or a class prototype), the
 * function, its wrapper. No parameter is named `exports` (the CommonJS output would read the module's own).
 */
interface Target {
  readonly file: string;
  readonly holder: (moduleExports: unknown) => unknown;
  readonly name: string;
  readonly wrap: (original: Callable) => Callable;
}

const prototypeOf = (className: string) => (moduleExports: unknown): unknown => read(read(moduleExports, className), 'prototype');
const exportsOf = (moduleExports: unknown): unknown => moduleExports;

/** The channel methods of a model file (promise API `lib/channel_model.js`, callback API `lib/callback_model.js`). */
function modelTargets(file: string): Target[] {
  const channel = prototypeOf('Channel');
  return [
    { file, holder: channel, name: 'publish', wrap: wrapPublish },
    { file, holder: channel, name: 'consume', wrap: wrapConsume },
    { file, holder: channel, name: 'get', wrap: wrapGet },
    { file, holder: channel, name: 'nack', wrap: wrapNack },
    { file, holder: channel, name: 'nackAll', wrap: wrapNackAll },
    { file, holder: channel, name: 'reject', wrap: wrapReject },
    { file, holder: channel, name: 'assertQueue', wrap: wrapAssertQueue },
    { file, holder: prototypeOf('ConfirmChannel'), name: 'publish', wrap: wrapConfirmPublish },
  ];
}

/** The patch points (version.ts lists them), by amqplib file. */
export const TARGETS: readonly Target[] = Object.freeze([
  { file: 'lib/connect.js', holder: exportsOf, name: 'connect', wrap: wrapConnect },
  { file: 'lib/connection.js', holder: prototypeOf('Connection'), name: 'open', wrap: wrapOpen },
  { file: 'lib/connection.js', holder: prototypeOf('Connection'), name: 'toClosed', wrap: wrapConnectionToClosed },
  { file: 'lib/channel.js', holder: prototypeOf('Channel'), name: 'accept', wrap: wrapAccept },
  { file: 'lib/channel.js', holder: prototypeOf('Channel'), name: 'toClosed', wrap: wrapChannelToClosed },
  ...modelTargets('lib/channel_model.js'),
  ...modelTargets('lib/callback_model.js'),
  // The callback API entry (`require('amqplib/callback_api')`): the address of an amqplib loaded before setup().
  { file: 'callback_api.js', holder: exportsOf, name: 'connect', wrap: wrapCallbackConnect },
]);

/** The files, in the order they are patched (and required again when cached). */
export const FILES: readonly string[] = Object.freeze([...new Set(TARGETS.map((t) => t.file))]);

/** The promise API entry (the package's main module): its `connect`. */
export const MAIN_TARGET: Target = Object.freeze({ file: '', holder: exportsOf, name: 'connect', wrap: wrapPromiseConnect });

/** One line per process for an amqplib outside the tested range (nothing is patched). */
export function reportUnsupported(version: unknown): void {
  reportOnce(
    'rabbitmq:unsupported-version',
    `${NAME}: RabbitMQ is not instrumented: amqplib ${typeof version === 'string' ? version : '(unknown version)'} is outside the tested versions ${SUPPORTED_TEXT}; the application is not affected`,
  );
}

function reportMissing(target: string): void {
  reportOnce(`rabbitmq:missing-target:${target}`, `${NAME}: RabbitMQ is not fully instrumented: amqplib has no ${target} of the expected shape; the application is not affected`);
}

function reportForeign(target: string): void {
  reportOnce(
    `rabbitmq:foreign-wrapper:${target}`,
    `${NAME}: RabbitMQ is not fully instrumented: amqplib ${target} is already wrapped by another instrumentation (for example @opentelemetry/instrumentation-amqplib), so the package leaves that file unpatched (no double spans or headers); remove the other instrumentation to get the package's`,
  );
}

/** Adds the semconv v1.45 schema URL to every tracer `provider` gives (MQ3; the registry re-scoped it already). */
export function withSchemaUrl(provider: TracerProvider): TracerProvider {
  const getTracer = (name: string, version?: string, options?: TracerOptions) => provider.getTracer(name, version, { ...options, schemaUrl: SCHEMA_URL });
  return new Proxy(provider, {
    get(target, prop) {
      if (prop === 'getTracer') return getTracer;
      const value: unknown = Reflect.get(target, prop, target);
      return typeof value === 'function' ? (value as (...a: unknown[]) => unknown).bind(target) : value;
    },
  });
}

/** The MeterProvider `setup()` bound last (re-scoped), for the queue-depth gauge. */
let boundMeterProvider: MeterProvider | undefined;

/** The package's own instrumentation of amqplib. */
export class RabbitMQClientInstrumentation extends InstrumentationBase {
  // `declare`: no class field, so the value `_updateMetricInstruments` sets during `super()` is kept.
  private declare instrumentsValue: Instruments | undefined;

  constructor() {
    super(NAME, VERSION, { enabled: true });
    bindTelemetry({
      enabled: () => this.isEnabled(),
      tracer: () => this.tracer,
      instruments: () => this.instrumentsValue,
      meterProvider: () => boundMeterProvider,
    });
  }

  protected override init(): InstrumentationNodeModuleDefinition {
    const files = FILES.map((file) => new InstrumentationNodeModuleFile(
      join('amqplib', ...file.split('/')),
      ['*'],
      (moduleExports: unknown, version?: string) => this.patchFile(file, moduleExports, version),
      (moduleExports?: unknown) => {
        this.unpatchFile(file, moduleExports);
      },
    ));
    return new InstrumentationNodeModuleDefinition(
      'amqplib',
      ['*'],
      (moduleExports: unknown, version?: string) => this.patchTargets('', [MAIN_TARGET], moduleExports, version),
      (moduleExports?: unknown) => {
        this.unpatchTargets([MAIN_TARGET], moduleExports);
      },
      files,
    );
  }

  /** Wraps every target of `file` (see {@link patchTargets}). */
  patchFile(file: string, moduleExports: unknown, version: string | undefined): unknown {
    return this.patchTargets(file, TARGETS.filter((t) => t.file === file), moduleExports, version);
  }

  /**
   * Wraps `targets` when amqplib is in range and the targets have the expected shape. Runs inside the
   * application's `require()`: a throw here is the helper's own failure, reported once (type only), the
   * targets already wrapped are restored, and the module is returned unpatched.
   */
  patchTargets(file: string, targets: readonly Target[], moduleExports: unknown, version: string | undefined): unknown {
    try {
      if (!supportedVersion(version)) {
        reportUnsupported(version);
        return moduleExports;
      }
      const holders = targets.map((t) => t.holder(moduleExports));
      const missing = targets.find((t, i) => typeof read(holders[i], t.name) !== 'function');
      if (missing !== undefined) {
        reportMissing(`${missing.name} in ${file === '' ? 'its main module' : file}`);
        return moduleExports;
      }
      const foreign = targets.find((t, i) => {
        const current = read(holders[i], t.name);
        return isWrapped(current) && !OWN_WRAPPERS.has(current);
      });
      if (foreign !== undefined) {
        reportForeign(`${foreign.name} in ${file === '' ? 'its main module' : file}`);
        return moduleExports;
      }
      targets.forEach((t, i) => {
        const holder = holders[i] as Record<string, Callable>;
        if (OWN_WRAPPERS.has(read(holder, t.name) as object)) return;
        this._wrap(holder, t.name, (original: Callable) => t.wrap(original));
      });
    } catch (err) {
      reportContained('rabbitmq:patch', err, `${NAME}: RabbitMQ is not instrumented: an amqplib file could not be patched; the application is not affected`, { file });
      this.unpatchTargets(targets, moduleExports);
    }
    return moduleExports;
  }

  /** Restores every wrapped target of `file`; a throw is reported once (type only), never into the caller. */
  unpatchFile(file: string, moduleExports: unknown): void {
    this.unpatchTargets(TARGETS.filter((t) => t.file === file), moduleExports);
  }

  unpatchTargets(targets: readonly Target[], moduleExports: unknown): void {
    for (const t of targets) {
      try {
        const holder = t.holder(moduleExports);
        const current = read(holder, t.name);
        if (typeof current === 'function' && isWrapped(current) && OWN_WRAPPERS.has(current)) this._unwrap(holder as Record<string, Callable>, t.name);
      } catch (err) {
        reportContained('rabbitmq:unpatch', err, `${NAME}: an amqplib function could not be restored; the application is not affected`, { file: t.file });
      }
    }
  }

  protected override _updateMetricInstruments(): void {
    this.instrumentsValue = {
      // The semconv v1.45 briefs; the counters are int instruments (MX14 L1, L2).
      operationDuration: this.meter.createHistogram(M_OPERATION_DURATION, {
        unit: 's',
        description: 'Duration of messaging operation initiated by a producer or consumer client.',
        advice: { explicitBucketBoundaries: [...BUCKETS] },
      }),
      processDuration: this.meter.createHistogram(M_PROCESS_DURATION, {
        unit: 's',
        description: 'Duration of processing operation.',
        advice: { explicitBucketBoundaries: [...BUCKETS] },
      }),
      sent: this.meter.createCounter(M_SENT, {
        unit: '{message}',
        description: 'Number of messages producer attempted to send to the broker.',
        valueType: ValueType.INT,
      }),
      consumed: this.meter.createCounter(M_CONSUMED, {
        unit: '{message}',
        description: 'Number of messages that were delivered to the application.',
        valueType: ValueType.INT,
      }),
    };
  }
}

/** The per-process state: the shared instance, counted enables, the bindings and the re-require of cached files. */
export const registry = contribRegistry<Library>({
  name: NAME,
  version: VERSION,
  scope: RABBITMQ_SCOPE,
  meterSchemaUrl: SCHEMA_URL,
  libraries: LIBRARIES,
  // The covered name: setup() rejects contrib instrumentation-amqplib passed next to this package (two span sets, MQ17).
  contrib: { amqplib: '@opentelemetry/instrumentation-amqplib' },
  packages: { amqplib: ['amqplib'] },
  build: () => new RabbitMQClientInstrumentation(),
  patchedFiles: { amqplib: [['amqplib', ''] as const, ...FILES.map((file) => ['amqplib', file] as const)] },
  tracerProvider: (_library, provider) => withSchemaUrl(provider),
  meterProvider: (_library, provider) => {
    boundMeterProvider = provider;
    return provider;
  },
});

/** The version of the `amqplib` the app resolves, or undefined (not installed, or not visible from the app's directories). */
export function installedAmqplibVersion(dirs: readonly string[] = appDirectories()): string | undefined {
  for (const dir of dirs) {
    try {
      // amqplib's `exports` has no `./package.json`: its main module (`channel_api.js`) is at the package root.
      const main = createRequire(join(dir, 'noop.js')).resolve('amqplib');
      // Read, not required: require() would cache the file for the process.
      const manifest: unknown = JSON.parse(readFileSync(join(dirname(main), 'package.json'), 'utf8'));
      const version = read(manifest, 'version');
      return typeof version === 'string' ? version : undefined;
    } catch {
      // Not from this directory.
    }
  }
  return undefined;
}
