/**
 * The wrappers of the amqplib patch points (specs/messaging-instrumentation
 * MX10; design MQ-D2 row "Node.js RabbitMQ"). Every wrapper passes the call's
 * `this` and arguments on (a copy of the publish options carrying the
 * injected headers excepted), runs the call untraced when the package is
 * disabled, and never lets a helper failure reach the call.
 *
 * - `lib/connect.js` `connect(url, socketOptions, openCallback)`: the
 *   configured address of the connection it opens (design MQ-D6). The API
 *   entry points (`connect` of the promise and callback APIs) record it too,
 *   for an amqplib loaded before `setup()`, whose `lib/connect.js` they hold
 *   unpatched.
 * - `Connection.prototype.open`: the virtual host (the gauge's attribute).
 * - `Connection.prototype.toClosed` / `Channel.prototype.accept` /
 *   `Channel.prototype.toClosed` (`lib/connection.js`, `lib/channel.js`): how a
 *   channel closed, before its pending confirms fail, so a confirm lost to a
 *   close carries the close reason and never `broker-nack` (design MQ-D11).
 * - `Channel.prototype.publish` (also `sendToQueue`, which calls it): the send
 *   span, ended when the call returns. `ConfirmChannel.prototype.publish`: the
 *   send span, ended by the broker's confirm (ack: Unset; nack:
 *   `broker-nack`; lost to a close: the close reason; design MQ-D24). A
 *   mandatory message the broker returns ends ERROR with the reply code's name
 *   (`no-route`, design MQ-D11, MX22): one `'return'` listener per confirm
 *   channel marks the in-flight send whose span id is in the returned
 *   message's `traceparent`; amqplib emits `return` before it runs the confirm
 *   callback of the same message (frames are accepted in order, each event
 *   emitted synchronously).
 * - `Channel.prototype.consume`: an automatic process span around the
 *   application's callback, ended when it returns, throws or its promise
 *   settles (MQ2).
 * - `Channel.prototype.get`: the queue and channel of the delivery, for
 *   `withProcessSpan()` and `multiple` settlements.
 * - `Channel.prototype.nack` / `nackAll` / `reject`: the settlement
 *   attributes (MQ13, design MQ-D12), set before the client call.
 * - `Channel.prototype.assertQueue`: server-named, exclusive and auto-delete
 *   queues, for the anonymous / temporary flags (MQ5).
 */
import { context, isSpanContextValid } from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';
import { errorTypeOf } from '@staffops/otel-helper/internal/db';
import { addressOf } from './address';
import { amqpName, BROKER_NACK, CHANNEL_ERROR, NAME, OTHER } from './keys';
import { isKey, isThenable, read } from './read';
import { runProcess, startSend, type Send, type StartedSend } from './spans';
import {
  activeTelemetry, addresses, closeReasons, connectionReasons, messageChannels, messageQueues, rememberQueue, serverCodes, settings, settleOn,
  tracingSuppressed, vhosts, type Address, type Telemetry,
} from './state';

/** Any function amqplib exports (called with its own `this` and arguments). */
export type Callable = (this: unknown, ...args: unknown[]) => unknown;

/** The `Channel.Close` method id ((20 << 16) | 40, amqplib `lib/defs.js` `ChannelClose`). */
export const CHANNEL_CLOSE = 1310760;

/** The wrappers this package made: a target already wrapped by one of them is not wrapped again. */
export const OWN_WRAPPERS = new WeakSet<object>();

function own(wrapper: Callable): Callable {
  OWN_WRAPPERS.add(wrapper);
  return wrapper;
}

function contained(site: string, err: unknown): void {
  reportContained(`rabbitmq:${site}`, err, `${NAME}: a RabbitMQ call is not fully traced because a span rule failed; the call is not affected`);
}

/** Runs `fn`, reporting a throw once (type only); never into the caller. */
function guarded(site: string, fn: () => void): void {
  try {
    fn();
  } catch (err) {
    contained(site, err);
  }
}

/** Whether `err` is amqplib's `IllegalOperationError` (`lib/error.js`: its name is on the prototype). */
function isIllegalOperation(err: unknown): boolean {
  return read(err, 'name') === 'IllegalOperationError' || read(read(err, 'constructor'), 'name') === 'IllegalOperationError';
}

/**
 * The `error.type` of a publish that threw (design MQ-D11 item 2): the AMQP name of its code; for amqplib's
 * `IllegalOperationError` (a publish on a closed channel) the channel's recorded close reason, else
 * `channel-error` (MX14 M1, as Go's `ErrClosed`); else the D15 type.
 */
export function sendErrorType(err: unknown, channel?: unknown): string {
  const named = amqpName(read(err, 'code'));
  if (named !== undefined) return named;
  if (isIllegalOperation(err)) return (isKey(channel) ? closeReasons.get(channel) : undefined) ?? CHANNEL_ERROR;
  return errorTypeOf(err);
}

/** The `error.type` of a confirm that failed on `channel`: the close reason when it closed, else `broker-nack`. */
export function confirmFailure(channel: unknown): string {
  return isKey(channel) ? (closeReasons.get(channel) ?? BROKER_NACK) : BROKER_NACK;
}

/**
 * The `error.type` of a failed confirm of a send whose message may have come back: the close reason when the
 * channel closed, else the return's reply-code name (checked before `broker-nack`, as Python and Go), else
 * `broker-nack`.
 */
function confirmOutcome(channel: unknown, returned: string | undefined): string {
  if (returned === undefined) return confirmFailure(channel);
  return (isKey(channel) ? closeReasons.get(channel) : undefined) ?? returned;
}

/** An in-flight mandatory send on a confirm channel: its trace id, and the `error.type` of a return of its message. */
interface InFlightSend {
  readonly traceId: string;
  returned?: string;
}

/** Confirm channels that carry the package's `'return'` listener (one per channel, never removed by the package). */
const RETURN_LISTENERS = new WeakSet<object>();
/** Confirm channel -> its in-flight mandatory sends, by span id (MX22). */
const inFlightSends = new WeakMap<object, Map<string, InFlightSend>>();

/** The number of in-flight mandatory sends the package tracks on `channel` (tests: nothing is left behind). */
export function inFlightSendCount(channel: unknown): number {
  return isKey(channel) ? (inFlightSends.get(channel)?.size ?? 0) : 0;
}

/** The W3C `traceparent` shape: version, trace id, span id, flags. */
const TRACEPARENT = /^[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}/;

/** The trace and span ids of a returned message's `traceparent` header (a string or a Buffer), if any. */
function returnedIds(message: unknown): { readonly traceId: string; readonly spanId: string } | undefined {
  const value = read(read(read(message, 'properties'), 'headers'), 'traceparent');
  const text = typeof value === 'string' ? value : Buffer.isBuffer(value) ? value.toString('utf8') : undefined;
  const match = text === undefined ? null : TRACEPARENT.exec(text.trim());
  const traceId = match?.[1];
  const spanId = match?.[2];
  return traceId === undefined || spanId === undefined ? undefined : { traceId, spanId };
}

/** The `'return'` listener of `channel`: marks the in-flight send of the returned message with its reply code's name. */
function markReturn(channel: object, message: unknown): void {
  guarded('return', () => {
    const ids = returnedIds(message);
    if (ids === undefined) return;
    const entry = inFlightSends.get(channel)?.get(ids.spanId);
    if (entry === undefined || entry.traceId !== ids.traceId) return;
    entry.returned = amqpName(read(read(message, 'fields'), 'replyCode')) ?? OTHER;
  });
}

/**
 * Tracks a mandatory send on a confirm channel until its confirm (MX22): adds the channel's `'return'` listener
 * once, and returns the function the confirm calls, which forgets the send and gives the `error.type` of a return
 * of its message, if one came. Undefined for a publish that is not mandatory, or a span without a valid context.
 */
function trackReturn(channel: unknown, options: unknown, send: Send): (() => string | undefined) | undefined {
  try {
    if (!isKey(channel) || !read(options, 'mandatory')) return undefined;
    const spanContext = send.span.spanContext();
    if (!isSpanContextValid(spanContext)) return undefined;
    if (!RETURN_LISTENERS.has(channel)) {
      const on = read(channel, 'on');
      if (typeof on !== 'function') return undefined;
      (on as Callable).call(channel, 'return', function returned(message: unknown): void {
        markReturn(channel, message);
      });
      RETURN_LISTENERS.add(channel);
    }
    let sends = inFlightSends.get(channel);
    if (sends === undefined) {
      sends = new Map<string, InFlightSend>();
      inFlightSends.set(channel, sends);
    }
    const tracked = sends;
    const id = spanContext.spanId;
    const entry: InFlightSend = { traceId: spanContext.traceId };
    tracked.set(id, entry);
    return () => {
      if (tracked.get(id) === entry) tracked.delete(id);
      return entry.returned;
    };
  } catch (err) {
    contained('return', err);
    return undefined;
  }
}

/** Records `address` on `connection` unless one is known. */
function rememberAddress(connection: unknown, address: Address | undefined): void {
  if (address !== undefined && isKey(connection) && !addresses.has(connection)) addresses.set(connection, address);
}

/** `lib/connect.js` `connect(url, socketOptions, openCallback)`: the opened connection's configured address. */
export function wrapConnect(original: Callable): Callable {
  return own(function connect(this: unknown, ...args: unknown[]): unknown {
    const [url, , openCallback] = args;
    if (typeof openCallback === 'function') {
      let address: Address | undefined;
      guarded('connect', () => {
        address = addressOf(url);
      });
      args[2] = function opened(this: unknown, ...result: unknown[]): unknown {
        if (result[0] === null) guarded('connect', () => {
          rememberAddress(result[1], address);
        });
        return (openCallback as Callable).apply(this, result);
      };
    }
    return original.apply(this, args);
  });
}

/** Records the address on the model a promise-API `connect(url, options)` resolves to. */
export function wrapPromiseConnect(original: Callable): Callable {
  return own(function connect(this: unknown, ...args: unknown[]): unknown {
    const result = original.apply(this, args);
    if (isThenable(result)) {
      let address: Address | undefined;
      guarded('connect', () => {
        address = addressOf(args[0]);
      });
      result.then((model: unknown) => {
        guarded('connect', () => {
          rememberAddress(read(model, 'connection'), address);
        });
      }, () => undefined);
    }
    return result;
  });
}

/** Records the address on the model a callback-API `connect([url, [options,]] callback)` gives its callback. */
export function wrapCallbackConnect(original: Callable): Callable {
  return own(function connect(this: unknown, ...args: unknown[]): unknown {
    const index = args.findIndex((arg) => typeof arg === 'function');
    if (index >= 0) {
      const callback = args[index] as Callable;
      let address: Address | undefined;
      guarded('connect', () => {
        address = addressOf(index === 0 ? undefined : args[0]);
      });
      args[index] = function connected(this: unknown, ...result: unknown[]): unknown {
        if (result[0] === null) guarded('connect', () => {
          rememberAddress(read(result[1], 'connection'), address);
        });
        return callback.apply(this, result);
      };
    }
    return original.apply(this, args);
  });
}

/** `Connection.prototype.open(allFields, callback)`: the virtual host it opens. */
export function wrapOpen(original: Callable): Callable {
  return own(function open(this: unknown, ...args: unknown[]): unknown {
    rememberVhost(this, args[0]);
    return original.apply(this, args);
  });
}

function rememberVhost(connection: unknown, fields: unknown): void {
  const vhost = read(fields, 'virtualHost');
  if (typeof vhost === 'string' && isKey(connection)) vhosts.set(connection, vhost);
}

/** `Connection.prototype.toClosed(capturedStack, maybeErr)`: how the connection closed, before its channels close. */
export function wrapConnectionToClosed(original: Callable): Callable {
  return own(function toClosed(this: unknown, ...args: unknown[]): unknown {
    rememberConnectionClose(this, args[1]);
    return original.apply(this, args);
  });
}

function rememberConnectionClose(connection: unknown, error: unknown): void {
  guarded('close', () => {
    if (!isKey(connection) || connectionReasons.has(connection)) return;
    connectionReasons.set(connection, error === undefined || error === null ? CHANNEL_ERROR : (amqpName(read(error, 'code')) ?? errorTypeOf(error)));
  });
}

/** `Channel.prototype.accept(frame)`: the reply code of a `Channel.Close` the broker sends. */
export function wrapAccept(original: Callable): Callable {
  return own(function accept(this: unknown, ...args: unknown[]): unknown {
    rememberServerClose(this, args[0]);
    return original.apply(this, args);
  });
}

function rememberServerClose(channel: unknown, frame: unknown): void {
  if (read(frame, 'id') !== CHANNEL_CLOSE || !isKey(channel)) return;
  const code = read(read(frame, 'fields'), 'replyCode');
  if (typeof code === 'number') serverCodes.set(channel, code);
}

/**
 * `Channel.prototype.toClosed(capturedStack)`: the close reason of the channel, set before amqplib fails its
 * pending confirms: the broker's reply code, else the connection's close reason, else `channel-error` (the
 * application closed it, as Go's `ErrClosed`).
 */
export function wrapChannelToClosed(original: Callable): Callable {
  return own(function toClosed(this: unknown, ...args: unknown[]): unknown {
    rememberChannelClose(this);
    return original.apply(this, args);
  });
}

function rememberChannelClose(channel: unknown): void {
  guarded('close', () => {
    if (!isKey(channel) || closeReasons.has(channel)) return;
    const code = serverCodes.get(channel);
    const connection = read(channel, 'connection');
    const fromConnection = isKey(connection) ? connectionReasons.get(connection) : undefined;
    closeReasons.set(channel, code !== undefined ? (amqpName(code) ?? OTHER) : (fromConnection ?? CHANNEL_ERROR));
  });
}

/** The telemetry a publish records with: enabled, and not under `suppressTracing()`. */
function sendTelemetry(): Telemetry | undefined {
  const telemetry = activeTelemetry();
  return telemetry !== undefined && !tracingSuppressed(context.active()) ? telemetry : undefined;
}

/** Depth of the confirm-channel publishes in progress: the plain publish they call makes no second span. */
let confirmDepth = 0;

function begin(channel: unknown, args: readonly unknown[], telemetry: Telemetry): StartedSend | undefined {
  try {
    return startSend(telemetry, channel, args[0], args[1], args[3]);
  } catch (err) {
    contained('send-start', err);
    return undefined;
  }
}

/** `Channel.prototype.publish(exchange, routingKey, content, options)`: a send span ended when it returns. */
export function wrapPublish(original: Callable): Callable {
  return own(function publish(this: unknown, ...args: unknown[]): unknown {
    const telemetry = confirmDepth > 0 ? undefined : sendTelemetry();
    const started = telemetry === undefined ? undefined : begin(this, args, telemetry);
    if (started === undefined) return original.apply(this, args);
    const callArgs = [...args];
    callArgs[3] = started.options;
    let result: unknown;
    try {
      result = original.apply(this, callArgs);
    } catch (err) {
      started.send.finish(sendErrorType(err, this));
      throw err;
    }
    started.send.finish(undefined);
    return result;
  });
}

/**
 * `ConfirmChannel.prototype.publish(exchange, routingKey, content, options, callback)`: a send span ended by
 * the confirm. The package's callback always takes the confirm (amqplib calls it as it would the
 * application's), ends the span, then calls the application's callback, if any, with the same arguments.
 */
export function wrapConfirmPublish(original: Callable): Callable {
  return own(function publish(this: unknown, ...args: unknown[]): unknown {
    return confirmPublish(original, this, args);
  });
}

function confirmPublish(original: Callable, channel: unknown, args: unknown[]): unknown {
  const telemetry = confirmDepth > 0 ? undefined : sendTelemetry();
  const started = telemetry === undefined ? undefined : begin(channel, args, telemetry);
  if (started === undefined) return original.apply(channel, args);
  const callback = args[4];
  const callArgs = [...args];
  callArgs.length = Math.max(callArgs.length, 5);
  callArgs[3] = started.options;
  const settle = trackReturn(channel, args[3], started.send);
  callArgs[4] = function confirmed(this: unknown, ...outcome: unknown[]): unknown {
    const [err] = outcome;
    const returned = settle?.();
    started.send.finish(err === null || err === undefined ? returned : confirmOutcome(channel, returned));
    return typeof callback === 'function' ? (callback as Callable).apply(this, outcome) : undefined;
  };
  confirmDepth += 1;
  try {
    return original.apply(channel, callArgs);
  } catch (err) {
    settle?.();
    started.send.finish(sendErrorType(err, channel));
    throw err;
  } finally {
    confirmDepth -= 1;
  }
}

/** `Channel.prototype.consume(queue, callback, ...)`: an automatic process span around the callback (MQ2). */
export function wrapConsume(original: Callable): Callable {
  return own(function consume(this: unknown, ...args: unknown[]): unknown {
    const [queue, callback] = args;
    if (typeof callback === 'function') args[1] = deliveryCallback(this, typeof queue === 'string' ? queue : undefined, callback as Callable);
    return original.apply(this, args);
  });
}

/** The application's consume callback inside a process span; a cancel notification (`null`) passes through. */
function deliveryCallback(channel: unknown, queue: string | undefined, callback: Callable): Callable {
  return function delivered(this: unknown, ...args: unknown[]): unknown {
    const [message] = args;
    if (!isKey(message)) return callback.apply(this, args);
    guarded('consume', () => {
      if (isKey(channel)) messageChannels.set(message, channel);
      if (queue !== undefined) messageQueues.set(message, queue);
    });
    const telemetry = activeTelemetry();
    if (telemetry === undefined) return callback.apply(this, args);
    return runProcess(telemetry, message, channel, { queue }, settings.linkOnly, () => callback.apply(this, args));
  };
}

/** Records the queue and channel of a delivery `get` returned. */
function rememberDelivery(channel: unknown, queue: unknown, message: unknown): void {
  guarded('get', () => {
    if (!isKey(message)) return;
    if (isKey(channel)) messageChannels.set(message, channel);
    if (typeof queue === 'string') messageQueues.set(message, queue);
  });
}

/** `Channel.prototype.get(queue, options[, callback])`: the queue and channel of the delivery (no span). */
export function wrapGet(original: Callable): Callable {
  return own(function get(this: unknown, ...args: unknown[]): unknown {
    return getWith(original, this, args);
  });
}

function getWith(original: Callable, channel: unknown, args: unknown[]): unknown {
  const [queue, , callback] = args;
  if (typeof callback === 'function') {
    args[2] = function got(this: unknown, ...result: unknown[]): unknown {
      if (result[0] === null) rememberDelivery(channel, queue, result[1]);
      return (callback as Callable).apply(this, result);
    };
  }
  const result = original.apply(channel, args);
  if (typeof callback !== 'function' && isThenable(result)) {
    result.then((message: unknown) => {
      rememberDelivery(channel, queue, message);
    }, () => undefined);
  }
  return result;
}

/** `Channel.prototype.assertQueue(queue, options[, callback])`: a server-named, exclusive or auto-delete queue. */
export function wrapAssertQueue(original: Callable): Callable {
  return own(function assertQueue(this: unknown, ...args: unknown[]): unknown {
    const [queue, options, callback] = args;
    const connection = read(this, 'connection');
    const declared = (ok: unknown): void => {
      guarded('declare', () => {
        const name = read(ok, 'queue');
        if (typeof name !== 'string' || name === '') return;
        rememberQueue(connection, name, {
          anonymous: typeof queue !== 'string' || queue === '',
          temporary: read(options, 'exclusive') === true || read(options, 'autoDelete') === true,
        });
      });
    };
    if (typeof callback === 'function') {
      args[2] = function asserted(this: unknown, ...result: unknown[]): unknown {
        if (result[0] === null) declared(result[1]);
        return (callback as Callable).apply(this, result);
      };
    }
    const result = original.apply(this, args);
    if (typeof callback !== 'function' && isThenable(result)) result.then(declared, () => undefined);
    return result;
  });
}

/** Records a settlement (amqplib's default `requeue` is true); never into the caller. */
function settle(channel: unknown, message: unknown, multiple: boolean, settlement: string, requeue: unknown): void {
  guarded('settle', () => {
    settleOn(channel, message, multiple, settlement, requeue === undefined ? true : Boolean(requeue));
  });
}

/** `Channel.prototype.nack(message, allUpTo, requeue)`: the settlement attributes, then the call. */
export function wrapNack(original: Callable): Callable {
  return own(function nack(this: unknown, ...args: unknown[]): unknown {
    const [message, allUpTo, requeue] = args;
    settle(this, message, Boolean(allUpTo), 'nack', requeue);
    return original.apply(this, args);
  });
}

/** `Channel.prototype.nackAll(requeue)`: every active process span of the channel. */
export function wrapNackAll(original: Callable): Callable {
  return own(function nackAll(this: unknown, ...args: unknown[]): unknown {
    const [requeue] = args;
    settle(this, undefined, true, 'nack', requeue);
    return original.apply(this, args);
  });
}

/** `Channel.prototype.reject(message, requeue)`. */
export function wrapReject(original: Callable): Callable {
  return own(function reject(this: unknown, ...args: unknown[]): unknown {
    const [message, requeue] = args;
    settle(this, message, false, 'reject', requeue);
    return original.apply(this, args);
  });
}
