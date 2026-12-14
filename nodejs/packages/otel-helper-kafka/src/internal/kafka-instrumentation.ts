/**
 * The `Instrumentation` returned by `kafkaInstrumentation()` and the
 * per-process state it shares, on the core `internal/contrib` registry (the
 * `-mongo` model): one instance per process, enables counted, the scope
 * `StaffOps.OtelHelper.Kafka` on its tracer and meter with the semconv 1.45
 * schema URL on both (MQ3, MQ16), the core instrumentations built first (task
 * A41), and the `kafkajs` entry the app loaded before the hooks existed
 * required again on the first enable.
 *
 * The instrumentation is the package's own `InstrumentationBase` (official
 * `@opentelemetry/instrumentation`); contrib `instrumentation-kafkajs` is not
 * used (design MQ-D2). It patches, in the `kafkajs` entry (KJS 2.0.0 to 2.2.4,
 * read 2026-12-12):
 *
 * - the exported `Kafka` class, replaced by a subclass that records the
 *   constructor's `brokers` and `clientId` (the brokers live in a closure,
 *   KJS/src/index.js, review M2): the configured address of MQ-D6;
 * - `Kafka.prototype.producer`: the producer's `send` / `sendBatch` and those
 *   of every `transaction()` it returns get a send span;
 * - `Kafka.prototype.consumer`: `run()` wraps an `eachMessage` handler in the
 *   automatic process span (an `eachBatch` handler uses `withProcessSpan`).
 *
 * A prototype method already wrapped by another instrumentation (shimmer
 * `__wrapped`, e.g. contrib `instrumentation-kafkajs` set up outside the
 * helper) is not patched: one diagnostics line names it (MQ17). Outside the
 * tested versions: one diagnostics line and nothing patched.
 */
import { ValueType, type Counter, type Histogram, type TracerOptions, type TracerProvider } from '@opentelemetry/api';
import { InstrumentationBase, InstrumentationNodeModuleDefinition, isWrapped } from '@opentelemetry/instrumentation';
import { contribRegistry, reportContained, reportOnce } from '@staffops/otel-helper/internal/contrib';
import { SCHEMA_URL } from '@staffops/otel-helper/internal/db';
import {
  BUCKETS, CONSUMED_MESSAGES, KAFKA_SCOPE, OPERATION_DURATION, PROCESS_DURATION, read, SENT_MESSAGES,
} from './names';
import { wrapEachMessage } from './process';
import { wrapSend, type Callable } from './send';
import { bindingOf, bindTelemetry, rememberChild, rememberClient, settings, type Binding, type Instruments } from './state';
import { SUPPORTED_TEXT, supportedVersion } from './version';

export const NAME = '@staffops/otel-helper-kafka';
/** Version of this package; a test keeps it equal to package.json `version`. */
export const VERSION = '0.3.0-rc.2';

/** The one library of this package. */
export const LIBRARIES = ['kafkajs'] as const;
export type Library = (typeof LIBRARIES)[number];

/** Marks the package's own wrappers (a wrapped target without it belongs to another instrumentation). */
const OWN = Symbol.for('@staffops/otel-helper-kafka wrapper');

/** The prototype methods patched (MQ-D2). */
export const METHODS = ['producer', 'consumer'] as const;

/** One line per process for a kafkajs outside the tested range. */
export function reportUnsupported(version: unknown): void {
  reportOnce(
    'kafka:unsupported-version',
    `${NAME}: Kafka is not instrumented: kafkajs ${typeof version === 'string' ? version : '(unknown version)'} is outside the tested versions ${SUPPORTED_TEXT}; the application is not affected`,
  );
}

function own<T extends object>(wrapper: T): T {
  Object.defineProperty(wrapper, OWN, { value: true });
  return wrapper;
}

function isOwn(value: unknown): boolean {
  return read(value, OWN) === true;
}

/** `wrapper` around a producer's or a transaction's own `send` / `sendBatch` (plain object properties). */
function instrumentSends(target: unknown, binding: Binding): void {
  if (typeof target !== 'object' || target === null) return;
  const holder = target as Record<string, unknown>;
  for (const kind of ['send', 'sendBatch'] as const) {
    const original = holder[kind];
    if (typeof original === 'function' && !isOwn(original)) holder[kind] = own(wrapSend(original as Callable, kind, binding));
  }
}

/** A producer of `client`: send spans on it and on every transaction it starts. */
function instrumentProducer(producer: unknown, client: unknown): void {
  if (typeof producer !== 'object' || producer === null) return;
  const binding = rememberChild(producer, client, undefined);
  instrumentSends(producer, binding);
  const holder = producer as Record<string, unknown>;
  const transaction = holder.transaction;
  if (typeof transaction !== 'function' || isOwn(transaction)) return;
  holder.transaction = own(function transactionWithSpans(this: unknown, ...args: unknown[]): unknown {
    const result = (transaction as Callable).apply(this, args);
    if (typeof read(result, 'then') !== 'function') return result;
    return (result as Promise<unknown>).then((tx) => {
      try {
        instrumentSends(tx, binding);
      } catch (err) {
        reportContained('kafka:transaction', err, `${NAME}: a Kafka transaction is not traced because a span rule failed; it is not affected`);
      }
      return tx;
    });
  });
}

/** A consumer of `client` (group `groupId`): `run()` wraps `eachMessage` in the automatic process span. */
function instrumentConsumer(consumer: unknown, client: unknown, groupId: unknown): void {
  if (typeof consumer !== 'object' || consumer === null) return;
  const binding = rememberChild(consumer, client, groupId);
  const holder = consumer as Record<string, unknown>;
  const run = holder.run;
  if (typeof run !== 'function' || isOwn(run)) return;
  holder.run = own(function runWithSpans(this: unknown, ...args: unknown[]): unknown {
    const [config] = args;
    const handler = read(config, 'eachMessage');
    if (typeof handler !== 'function' || typeof config !== 'object' || config === null) return (run as Callable).apply(this, args);
    const wrapped = wrapEachMessage(handler as (payload: unknown) => unknown, () => ({ binding, linkOnly: settings.linkOnly, links: [] }));
    return (run as Callable).apply(this, [{ ...(config as Record<string, unknown>), eachMessage: wrapped }, ...args.slice(1)]);
  });
}

/**
 * `Kafka.prototype.producer` / `consumer` wrappers: the returned object is
 * instrumented; a helper failure never reaches the app. When another
 * instrumentation wrapped the method after this package (the outermost
 * wrapper is not this one), the object is left to it: one line (MQ17).
 */
function wrapFactory(method: (typeof METHODS)[number]) {
  return (original: Callable): Callable => own(function kafkaFactory(this: unknown, ...args: unknown[]): unknown {
    const created = original.apply(this, args);
    try {
      const outer = read(this, method);
      if (outer !== kafkaFactory && isWrapped(outer) && !isOwn(outer)) {
        reportForeign(method);
      } else if (method === 'producer') {
        instrumentProducer(created, this);
      } else {
        instrumentConsumer(created, this, read(args[0], 'groupId'));
      }
    } catch (err) {
      reportContained(`kafka:${method}`, err, `${NAME}: a Kafka ${method} is not traced because a span rule failed; it is not affected`);
    }
    return created;
  });
}

/** One line per process: a kafkajs method is wrapped by another instrumentation (MQ17). */
function reportForeign(method: string): void {
  reportOnce(
    'kafka:foreign-wrap',
    `${NAME}: Kafka is not instrumented: Kafka.prototype.${method} is wrapped by another instrumentation (contrib @opentelemetry/instrumentation-kafkajs?); remove it to get the helper's spans`,
  );
}

type Constructor = new (...args: unknown[]) => Record<string, unknown>;

/** The `Kafka` class of the entry, replaced by a subclass that records each client's configuration. */
function wrapClass(original: Constructor): Constructor {
  const Kafka = class Kafka extends original {
    constructor(...args: unknown[]) {
      super(...args);
      try {
        rememberClient(this, args[0]);
      } catch (err) {
        reportContained('kafka:client', err, `${NAME}: a Kafka client's address is not recorded; it is not affected`);
      }
    }
  };
  return own(Kafka);
}

/** A tracer provider whose tracers carry the semconv 1.45 schema URL (MQ3). */
export function schemaTracerProvider(provider: TracerProvider): TracerProvider {
  return new Proxy(provider, {
    get(target, prop) {
      if (prop === 'getTracer') {
        return (name: string, version?: string, options?: TracerOptions) => target.getTracer(name, version, { ...options, schemaUrl: SCHEMA_URL });
      }
      const value: unknown = Reflect.get(target, prop, target);
      return typeof value === 'function' ? (value as (...a: unknown[]) => unknown).bind(target) : value;
    },
  });
}

/** The package's own instrumentation of `kafkajs`. */
export class KafkaJsInstrumentation extends InstrumentationBase {
  // `declare`: no class field, so the value `_updateMetricInstruments` sets during `super()` is kept.
  private declare instrumentsValue: Instruments | undefined;

  constructor() {
    super(NAME, VERSION, { enabled: true });
    bindTelemetry({
      enabled: () => this.isEnabled(),
      tracer: () => this.tracer,
      instruments: () => this.instrumentsValue,
    });
  }

  protected override init(): InstrumentationNodeModuleDefinition {
    return new InstrumentationNodeModuleDefinition(
      'kafkajs',
      ['*'],
      (moduleExports: unknown, version?: string) => this.patchEntry(moduleExports, version),
      (moduleExports?: unknown) => {
        this.unpatchEntry(moduleExports);
      },
    );
  }

  /**
   * Patches the `kafkajs` entry when the version is in range and the targets
   * have the expected shape. Runs inside the application's `require()`: a
   * throw here is reported once (type only), what was wrapped is restored and
   * the module is returned unpatched.
   */
  patchEntry(moduleExports: unknown, version: string | undefined): unknown {
    try {
      if (!supportedVersion(version)) {
        reportUnsupported(version);
        return moduleExports;
      }
      const original = read(moduleExports, 'Kafka');
      const proto = read(original, 'prototype');
      if (typeof original !== 'function' || METHODS.some((m) => typeof read(proto, m) !== 'function')) {
        reportOnce('kafka:missing-target', `${NAME}: Kafka is not instrumented: the kafkajs entry has no Kafka class of the expected shape; the application is not affected`);
        return moduleExports;
      }
      const foreign = METHODS.find((m) => isWrapped(read(proto, m)) && !isOwn(read(proto, m)));
      if (foreign !== undefined) {
        reportForeign(foreign);
        return moduleExports;
      }
      const holder = proto as Record<string, Callable>;
      for (const method of METHODS) if (!isOwn(holder[method])) this._wrap(holder, method, wrapFactory(method));
      if (!isOwn(original)) this._wrap(moduleExports as Record<string, Constructor>, 'Kafka', wrapClass);
    } catch (err) {
      reportContained('kafka:patch', err, `${NAME}: Kafka is not instrumented: the kafkajs entry could not be patched; the application is not affected`);
      this.unpatchEntry(moduleExports);
    }
    return moduleExports;
  }

  /** Restores every wrapped target; a throw is reported once (type only), never into the caller. */
  unpatchEntry(moduleExports: unknown): void {
    try {
      const current = read(moduleExports, 'Kafka');
      if (isWrapped(current) && isOwn(current)) this._unwrap(moduleExports as Record<string, Constructor>, 'Kafka');
      const proto = read(read(moduleExports, 'Kafka'), 'prototype');
      for (const method of METHODS) {
        const value = read(proto, method);
        if (isWrapped(value) && isOwn(value)) this._unwrap(proto as Record<string, Callable>, method);
      }
    } catch (err) {
      reportContained('kafka:unpatch', err, `${NAME}: a kafkajs function could not be restored; the application is not affected`);
    }
  }

  protected override _updateMetricInstruments(): void {
    const operationDuration: Histogram = this.meter.createHistogram(OPERATION_DURATION, {
      unit: 's',
      description: 'Duration of messaging operation initiated by a producer or consumer client.',
      advice: { explicitBucketBoundaries: [...BUCKETS] },
    });
    // semconv v1.45: the two counters are int instruments (MX14).
    const sentMessages: Counter = this.meter.createCounter(SENT_MESSAGES, {
      unit: '{message}',
      description: 'Number of messages producer attempted to send to the broker.',
      valueType: ValueType.INT,
    });
    const consumedMessages: Counter = this.meter.createCounter(CONSUMED_MESSAGES, {
      unit: '{message}',
      description: 'Number of messages that were delivered to the application.',
      valueType: ValueType.INT,
    });
    const processDuration: Histogram = this.meter.createHistogram(PROCESS_DURATION, {
      unit: 's',
      description: 'Duration of processing operation.',
      advice: { explicitBucketBoundaries: [...BUCKETS] },
    });
    this.instrumentsValue = { operationDuration, sentMessages, consumedMessages, processDuration };
  }
}

/** The per-process state: the shared instance, counted enables, the bindings and the re-require of a cached entry. */
export const registry = contribRegistry<Library>({
  name: NAME,
  version: VERSION,
  scope: KAFKA_SCOPE,
  meterSchemaUrl: SCHEMA_URL,
  libraries: LIBRARIES,
  // The covered name: setup() rejects contrib instrumentation-kafkajs passed next to this package (MQ17).
  contrib: { kafkajs: '@opentelemetry/instrumentation-kafkajs' },
  packages: { kafkajs: ['kafkajs'] },
  build: () => new KafkaJsInstrumentation(),
  patchedFiles: { kafkajs: [['kafkajs', '']] },
  tracerProvider: (_library, provider) => schemaTracerProvider(provider),
  meterProvider: (_library, provider) => provider,
});

export { bindingOf };
