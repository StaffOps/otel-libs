/**
 * The dead-letter queue depth gauge (MQ14, design MQ-D13): one observable
 * gauge `otelhelper.rabbitmq.queue.messages` ({message}) per MeterProvider,
 * one point per registered queue with `otelhelper.rabbitmq.queue.name` and
 * `otelhelper.rabbitmq.vhost.name`, the ready count of a passive declare
 * (amqplib `checkQueue`), on a channel of its own on the application's
 * connection (promise API). Each collection reads the queues in order, the
 * failing ones last, and is bounded by the timeout: at the deadline the read
 * is abandoned and its channel closed; the next collection opens a new one. A
 * queue that is missing (404 closes the channel: the next queue is read on a
 * new channel), refused, not read in time or not read because the connection
 * is down gets no new point in that collection, and one diagnostics line per
 * queue and change of failure kind names it (one info line when it is read
 * again). In Node.js the SDK's cumulative temporality keeps exporting the last
 * value of a queue that was read once and then stops being read (sdk-metrics
 * merges the previous accumulations and never drops an unobserved series; Go
 * drops it): the point goes stale, it does not disappear. While an abandoned
 * read is still in flight a collection sends nothing, and each queue keeps its
 * previous failure kind (`timeout` when it had none). The gauge never
 * consumes, acknowledges, purges or declares a queue.
 */
import { metrics, ValueType, type MeterProvider, type ObservableGauge, type ObservableResult } from '@opentelemetry/api';
import { report, reportContained } from '@staffops/otel-helper/internal/contrib';
import {
  DEFAULT_QUEUE_DEPTH_TIMEOUT_MS, K_GAUGE_QUEUE, K_GAUGE_VHOST, KIND_ACCESS_REFUSED, KIND_CONNECTION_LOST, KIND_MISSING_QUEUE, KIND_READ_FAILED,
  KIND_TIMEOUT, M_QUEUE_MESSAGES, NAME, RABBITMQ_SCOPE, SCHEMA_URL,
} from './keys';
import { isKey, isThenable, read } from './read';
import { boundTelemetry, vhosts } from './state';

/** Options of {@link registerQueueDepth}. */
export interface QueueDepthOptions {
  /** Bound of one collection in milliseconds (default 2000: chosen, not measured). */
  readonly timeoutMs?: number | undefined;
  /** The MeterProvider of the gauge (default: the one `setup()` bound to the package, else the global one). */
  readonly meterProvider?: MeterProvider | undefined;
  /**
   * The virtual host of `connection`, for `otelhelper.rabbitmq.vhost.name` (MQ14). Default: the one the
   * package saw when the connection opened; pass it when amqplib was loaded before `setup()` (MX14 L3).
   */
  readonly vhost?: string | undefined;
}

/** A registered queue-depth gauge. */
export interface QueueDepth {
  /** Stops the gauge: no more points from it; its channel is closed. */
  unregister(): void;
}

type Method = (this: unknown, ...args: unknown[]) => unknown;

/** The error of a read: its failure kind (design MQ-D13). */
export function failureKind(err: unknown): string {
  const code = read(err, 'code');
  if (code === 404) return KIND_MISSING_QUEUE;
  if (code === 403) return KIND_ACCESS_REFUSED;
  const name = read(err, 'name');
  const message = read(err, 'message');
  if (name === 'IllegalOperationError') return KIND_CONNECTION_LOST;
  if (typeof message === 'string' && /Connection closed|Channel ended|Channel closed/.test(message)) return KIND_CONNECTION_LOST;
  if (typeof code === 'number' && (code === 320 || code >= 500)) return KIND_CONNECTION_LOST;
  return KIND_READ_FAILED;
}

/** Whether a read was abandoned: read through a call, since an `await` can change it (no stale narrowing). */
const isAbandoned = (state: { readonly abandoned: boolean }): boolean => state.abandoned;

/**
 * The deadline of one collection and its cancel. The timer is not unref'd: the SDK awaits the collection, and
 * an unref'd deadline in front of a read that never settles let the event loop drain with the collection still
 * pending (MX10 CI run 49015212826, Node 22.15: node:test cancelled the file). It is cleared as soon as the
 * read settles, so it holds the process for at most one collection.
 */
function deadline(ms: number): { readonly expired: Promise<'timeout'>; cancel(): void } {
  let timer: NodeJS.Timeout | undefined;
  const expired = new Promise<'timeout'>((resolve) => {
    timer = setTimeout(() => {
      resolve('timeout');
    }, ms);
  });
  return {
    expired,
    cancel: () => {
      clearTimeout(timer);
    },
  };
}

/** One registration: its connection, queues and the state of its reads. */
class Gauge implements QueueDepth {
  #channel: unknown;
  #vhost: string | undefined;
  #vhostWarned = false;
  #closed = false;
  #busy = false;
  readonly #kinds = new Map<string, string>();
  readonly #failing = new Set<string>();

  constructor(
    private readonly connection: object,
    readonly queues: readonly string[],
    private readonly timeoutMs: number,
    private readonly owner: Registration,
    private readonly vhostOption: string | undefined,
  ) {}

  /** One collection: at most `timeoutMs`; the queues not read have no point (one line per change). */
  async observe(result: ObservableResult): Promise<void> {
    if (this.#closed) return;
    const order = [...this.queues.filter((q) => !this.#failing.has(q)), ...this.queues.filter((q) => this.#failing.has(q))];
    const results = new Map<string, number>();
    const failures = new Map<string, string>();
    const busy = this.#busy;
    if (!busy) {
      this.#busy = true;
      const state = { abandoned: false };
      const work = this.#read(order, results, failures, state).then(() => 'done' as const, () => 'done' as const);
      void work.then(() => {
        this.#busy = false;
      });
      const limit = deadline(this.timeoutMs);
      const outcome = await Promise.race([work, limit.expired]);
      limit.cancel();
      if (outcome === 'timeout') {
        state.abandoned = true;
        this.#drop();
      }
    }
    const snapshot = new Map(results);
    const vhost = this.vhostOption ?? this.#vhost;
    if (vhost === undefined && snapshot.size > 0) this.#warnVhost();
    for (const queue of this.queues) {
      const value = snapshot.get(queue);
      if (value === undefined) {
        // While an abandoned read is still in flight nothing is sent: a queue keeps its previous failure kind.
        this.#fail(queue, failures.get(queue) ?? (busy ? this.#kinds.get(queue) : undefined) ?? KIND_TIMEOUT);
        continue;
      }
      this.#recovered(queue);
      result.observe(value, vhost === undefined ? { [K_GAUGE_QUEUE]: queue } : { [K_GAUGE_QUEUE]: queue, [K_GAUGE_VHOST]: vhost });
    }
  }

  async #read(order: readonly string[], results: Map<string, number>, failures: Map<string, string>, state: { abandoned: boolean }): Promise<void> {
    for (const [index, queue] of order.entries()) {
      if (isAbandoned(state) || this.#isClosed()) return;
      let channel: unknown;
      try {
        channel = await this.#ensureChannel(state);
      } catch (err) {
        const kind = read(err, 'code') === 403 ? KIND_ACCESS_REFUSED : KIND_CONNECTION_LOST;
        for (const rest of order.slice(index)) failures.set(rest, kind);
        return;
      }
      try {
        const ok = await (read(channel, 'checkQueue') as Method).call(channel, queue);
        if (isAbandoned(state)) return;
        const count = read(ok, 'messageCount');
        if (typeof count === 'number') results.set(queue, count);
        else failures.set(queue, KIND_READ_FAILED);
      } catch (err) {
        if (isAbandoned(state)) return;
        const kind = failureKind(err);
        this.#drop();
        if (kind === KIND_CONNECTION_LOST) {
          for (const rest of order.slice(index)) failures.set(rest, kind);
          return;
        }
        failures.set(queue, kind);
      }
    }
  }

  /** The gauge's channel, opened on the connection when there is none (a broker-closed one was dropped). */
  async #ensureChannel(state: { abandoned: boolean }): Promise<unknown> {
    if (this.#channel !== undefined) return this.#channel;
    const create = read(this.connection, 'createChannel');
    if (typeof create !== 'function') throw new TypeError('the connection has no createChannel()');
    const pending = (create as Method).call(this.connection);
    if (!isThenable(pending)) throw new TypeError('createChannel() returned no promise');
    const channel: unknown = await pending;
    if (typeof read(channel, 'checkQueue') !== 'function') throw new TypeError('the channel has no checkQueue()');
    // Its own channel: a 404 closes it with an `error` event, which must not reach the process as unhandled.
    const on = read(channel, 'on');
    if (typeof on === 'function') {
      (on as Method).call(channel, 'error', () => undefined);
      (on as Method).call(channel, 'close', () => {
        if (this.#channel === channel) this.#channel = undefined;
      });
    }
    const vhost = vhosts.get(read(channel, 'connection') as object);
    if (vhost !== undefined) this.#vhost = vhost;
    if (isAbandoned(state) || this.#isClosed()) {
      closeQuietly(channel);
      throw new Error('abandoned');
    }
    this.#channel = channel;
    return channel;
  }

  #isClosed(): boolean {
    return this.#closed;
  }

  #drop(): void {
    const channel = this.#channel;
    this.#channel = undefined;
    if (channel !== undefined) closeQuietly(channel);
  }

  #fail(queue: string, kind: string): void {
    this.#failing.add(queue);
    if (this.#kinds.get(queue) === kind) return;
    this.#kinds.set(queue, kind);
    report(`${NAME}: queue depth not read for a queue; its point is not updated until it is read again`, { queue, kind });
  }

  /** One line per gauge: its points lack the vhost attribute MQ14 requires (the connection's `open` was not seen). */
  #warnVhost(): void {
    if (this.#vhostWarned) return;
    this.#vhostWarned = true;
    report(`${NAME}: the virtual host of a queue-depth connection is unknown (amqplib loaded before setup()); its points have no vhost attribute until registerQueueDepth() gets the vhost option`);
  }

  #recovered(queue: string): void {
    this.#failing.delete(queue);
    if (!this.#kinds.delete(queue)) return;
    report(`${NAME}: queue depth read again for a queue`, { queue }, { origin: 'helper', level: 'info' });
  }

  unregister(): void {
    if (this.#closed) return;
    this.#closed = true;
    this.owner.gauges.delete(this);
    this.#drop();
  }
}

/** Closes a channel; an error (already closed) is ignored. */
function closeQuietly(channel: unknown): void {
  try {
    const close = read(channel, 'close');
    if (typeof close !== 'function') return;
    const closing = (close as Method).call(channel);
    if (isThenable(closing)) closing.then(() => undefined, () => undefined);
  } catch {
    // Already closed.
  }
}

/** The shared instrument of one MeterProvider and the gauges it reads, one after the other. */
interface Registration {
  readonly instrument: ObservableGauge;
  readonly gauges: Set<Gauge>;
}

const registrations = new WeakMap<MeterProvider, Registration>();

function registration(provider: MeterProvider): Registration {
  let entry = registrations.get(provider);
  if (entry !== undefined) return entry;
  const meter = provider.getMeter(RABBITMQ_SCOPE, VERSION_REF.value, { schemaUrl: SCHEMA_URL });
  const instrument = meter.createObservableGauge(M_QUEUE_MESSAGES, {
    unit: '{message}',
    description: 'Messages ready in the queue, from a passive queue declare.',
    valueType: ValueType.INT,
  });
  const created: Registration = { instrument, gauges: new Set() };
  instrument.addCallback(async (result: ObservableResult) => {
    for (const gauge of [...created.gauges]) {
      try {
        await gauge.observe(result);
      } catch (err) {
        reportContained('rabbitmq:gauge', err, `${NAME}: a RabbitMQ queue depth collection failed; the application is not affected`);
      }
    }
  });
  entry = created;
  registrations.set(provider, entry);
  return entry;
}

/** The package version, set by the instrumentation module (no import cycle). */
export const VERSION_REF: { value: string } = { value: '' };

function typeName(value: unknown): string {
  if (value === null) return 'null';
  if (Array.isArray(value)) return 'array';
  return typeof value;
}

/**
 * Registers the observable gauge `otelhelper.rabbitmq.queue.messages` for `queues` (MQ14, design MQ-D13),
 * read on a channel of its own on `connection` (an amqplib promise-API connection: `connect()` of
 * `require('amqplib')`, recovering connections included). Each collection is bounded by `timeoutMs`.
 *
 * @throws TypeError on an invalid connection, queue list or option (contract R8).
 */
export function registerQueueDepth(connection: unknown, queues: readonly string[], options?: QueueDepthOptions): QueueDepth {
  const create = read(connection, 'createChannel');
  if (!isKey(connection) || typeof create !== 'function') {
    throw new TypeError(`registerQueueDepth(): connection must be an amqplib connection, got ${typeName(connection)}`);
  }
  if ((create as Method).length >= 2) {
    throw new TypeError('registerQueueDepth(): connection must be a promise-API connection (require(\'amqplib\').connect()), not a callback-API one');
  }
  const list: unknown = queues;
  if (!Array.isArray(list) || list.length === 0 || !list.every((q) => typeof q === 'string' && q !== '')) {
    throw new TypeError('registerQueueDepth(): queues must be a non-empty array of non-empty strings');
  }
  const opts: unknown = options;
  if (opts !== undefined && (typeof opts !== 'object' || opts === null || Array.isArray(opts))) {
    throw new TypeError(`registerQueueDepth(): options must be an object, got ${typeName(opts)}`);
  }
  const extra = opts === undefined ? [] : Object.keys(opts).filter((k) => (opts as Record<string, unknown>)[k] !== undefined && !['timeoutMs', 'meterProvider', 'vhost'].includes(k));
  if (extra.length > 0) throw new TypeError(`registerQueueDepth(): options has unknown key(s) ${extra.sort().join(', ')}`);
  const timeout: unknown = read(opts, 'timeoutMs');
  if (timeout !== undefined && !(typeof timeout === 'number' && Number.isFinite(timeout) && timeout > 0)) {
    throw new TypeError('registerQueueDepth(): timeoutMs must be a positive number of milliseconds');
  }
  const vhost: unknown = read(opts, 'vhost');
  if (vhost !== undefined && !(typeof vhost === 'string' && vhost !== '')) {
    throw new TypeError('registerQueueDepth(): vhost must be a non-empty string');
  }
  const meterProvider: unknown = read(opts, 'meterProvider');
  if (meterProvider !== undefined && typeof read(meterProvider, 'getMeter') !== 'function') {
    throw new TypeError('registerQueueDepth(): meterProvider must be a MeterProvider');
  }
  const provider = (meterProvider as MeterProvider | undefined) ?? boundTelemetry()?.meterProvider() ?? metrics.getMeterProvider();
  const owner = registration(provider);
  const gauge = new Gauge(connection, [...(list as string[])], timeout ?? DEFAULT_QUEUE_DEPTH_TIMEOUT_MS, owner, vhost);
  owner.gauges.add(gauge);
  return gauge;
}
