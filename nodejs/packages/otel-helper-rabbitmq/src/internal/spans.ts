/**
 * The send and process spans and their points (MQ2, MQ3, MQ5–MQ7, MQ10–MQ13;
 * design MQ-D6–MQ-D12, MQ-D14, MQ-D24), as Go `go/ext/otelrabbitmq` and
 * Python `staffops_otel_helper.ext.rabbitmq` write them.
 *
 * - Send: PRODUCER `publish {template}` (the template is the send template of
 *   the scope, else the exchange; for the default exchange the routing key,
 *   `amq.default` for an empty, `amq.gen-*` or reply-to key: owner ruling
 *   2026-12-14),
 *   started in the active context (or under the outbox's stored context), with
 *   the outbox relay link and the send links; the propagator's fields of a copy
 *   of the headers are replaced by what it injects from the send span (and the
 *   outbox's stored baggage). It ends Unset, or ERROR with `error.type` and no
 *   record (MQ12: the error is the caller's); the duration and sent count are
 *   recorded with the span in the context passed.
 * - Process: CONSUMER `process {queue}` (plain `process` for a server-named,
 *   temporary or unknown queue), a child of the creation context extracted
 *   from the headers and linked to it (and to a different ambient span), or,
 *   link-only, a child of the ambient context linked to it. The handler runs
 *   with the span and the extracted baggage current; a throw or a rejection
 *   ends it ERROR with the D15 `error.type` and one ERROR record in its context
 *   (a cancellation leaves it Unset); a nack or reject inside sets the
 *   settlement attributes (`state.ts`).
 *
 * Every metric point carries `messaging.destination.template` = the template,
 * else the exchange (`amq.default`), never the composite destination or the
 * routing key (design MQ-D14, corrected 2026-12-12 MX6).
 */
import {
  context, isSpanContextValid, propagation, ROOT_CONTEXT, SpanKind, SpanStatusCode, trace,
  type Attributes, type Context, type Link, type Span, type TextMapGetter,
} from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';
import { emitScopedFailureRecord, errorTypeOf, framedStack, isCancellation, safeText } from '@staffops/otel-helper/internal/db';
import {
  DEFAULT_EXCHANGE, K_CONVERSATION_ID, K_DELIVERY_TAG, K_DESTINATION_ANONYMOUS, K_DESTINATION_NAME, K_DESTINATION_TEMPLATE,
  K_DESTINATION_TEMPORARY, K_ERROR_TYPE, K_MESSAGE_ID, K_OPERATION_NAME, K_OPERATION_TYPE, K_ROUTING_KEY, K_SERVER_ADDRESS,
  K_SERVER_PORT, K_SYSTEM, NAME, PROCESS, PUBLISH, RABBITMQ_SCOPE, REPLY_TO, SEND, SERVER_NAMED, SYSTEM,
} from './keys';
import { isKey, isThenable, read, readString, readText } from './read';
import { outboxOf, sendLinksOf, templateOf, validLinks } from './scopes';
import {
  activeFor, addresses, declaredFlags, messageChannels, messageQueues, PROCESS_KEY, ProcessState, registerActive, unregisterActive,
  type Address, type Telemetry,
} from './state';

function contained(site: string, err: unknown, what: string): void {
  reportContained(`rabbitmq:${site}`, err, `${NAME}: ${what}; the application is not affected`);
}

/** `messaging.destination.name` of a publish (MQ5): `{exchange}:{routing key}`, else the one set, else `amq.default`. */
export function sendDestination(exchange: string, routingKey: string): string {
  if (exchange !== '' && routingKey !== '') return `${exchange}:${routingKey}`;
  if (exchange !== '') return exchange;
  return routingKey !== '' ? routingKey : DEFAULT_EXCHANGE;
}

/**
 * The default `messaging.destination.template` of a publish (MQ5, owner ruling 2026-12-14): the exchange; for
 * the default exchange the routing key, which names the target queue, unless it is empty, server-named
 * (`amq.gen-*`) or the direct reply-to pseudo-queue (`amq.rabbitmq.reply-to*`): then `amq.default`.
 */
export function defaultSendTemplate(exchange: string, routingKey: string): string {
  if (exchange !== '') return exchange;
  if (routingKey === '' || routingKey.startsWith(SERVER_NAMED) || routingKey.startsWith(REPLY_TO)) return DEFAULT_EXCHANGE;
  return routingKey;
}

/**
 * `messaging.destination.name` of a process span (MQ5): `{exchange}:{routing key}:{queue}`, empty parts left
 * out, the queue left out when `queuePart` is empty (unknown, anonymous or temporary), the routing key left out
 * only when it equals the queue part emitted (MX14 H1: a reply to an anonymous queue on the default exchange
 * keeps its routing key, so the name is never empty).
 */
export function processDestination(exchange: string, routingKey: string, queuePart: string): string {
  return [exchange, routingKey !== queuePart ? routingKey : '', queuePart].filter((part) => part !== '').join(':');
}

/** The template of a metric point (design MQ-D14): the template, else the exchange, else `amq.default`. */
export function metricDestination(template: string | undefined, exchange: string): string {
  if (template !== undefined && template !== '') return template;
  return exchange !== '' ? exchange : DEFAULT_EXCHANGE;
}

/** `server.address` / `server.port` of a configured address (design MQ-D6); none without one. */
export function serverAttributes(address: Address | undefined): Attributes {
  if (address === undefined) return {};
  return address.port === undefined ? { [K_SERVER_ADDRESS]: address.host } : { [K_SERVER_ADDRESS]: address.host, [K_SERVER_PORT]: address.port };
}

/** The configured address of a channel's connection (`connect()` seen by the package), if any. */
export function channelAddress(channel: unknown): Address | undefined {
  const connection = read(channel, 'connection');
  return isKey(connection) ? addresses.get(connection) : undefined;
}

/** Elapsed seconds since `start` (a `performance.now()` value). */
function secondsSince(start: number): number {
  return Math.max(0, performance.now() - start) / 1000;
}

/**
 * A copy of `headers` (own and inherited enumerable keys, as amqplib encodes them) without the propagator's
 * fields, into which the propagator injects from `ctx` (MQ6: no stale `traceparent` left, other headers kept,
 * the caller's object untouched). Undefined when `headers` was not an object and nothing was injected.
 */
export function injectHeaders(ctx: Context, headers: unknown): Record<string, unknown> | undefined {
  const fields = new Set(propagation.fields());
  const out: Record<string, unknown> = {};
  if (isKey(headers)) {
    for (const key in headers) if (!fields.has(key)) out[key] = read(headers, key);
  }
  propagation.inject(ctx, out);
  return !isKey(headers) && Object.keys(out).length === 0 ? undefined : out;
}

/** `options` with `headers` replaced (an object inheriting the others; the caller's object untouched). */
export function withHeaders(options: unknown, headers: Record<string, unknown> | undefined): unknown {
  if (headers === undefined) return options;
  const next: object = isKey(options) ? Object.create(options) as object : {};
  Object.defineProperty(next, 'headers', { value: headers, enumerable: true, writable: true, configurable: true });
  return next;
}

/** One send span between its start and its end. */
export class Send {
  #done = false;
  readonly #start = performance.now();

  constructor(
    private readonly telemetry: Telemetry,
    readonly span: Span,
    private readonly parent: Context,
    private readonly template: string,
    private readonly address: Address | undefined,
  ) {}

  /** Ends the span: Unset, or ERROR with `error.type` = `failure` (never a record, MQ12); then the two points. Never throws. */
  finish(failure: string | undefined): void {
    if (this.#done) return;
    this.#done = true;
    try {
      if (failure !== undefined) {
        this.span.setAttribute(K_ERROR_TYPE, failure);
        this.span.setStatus({ code: SpanStatusCode.ERROR });
      }
      this.span.end();
      const tail: Attributes = { [K_DESTINATION_TEMPLATE]: this.template, ...serverAttributes(this.address) };
      if (failure !== undefined) tail[K_ERROR_TYPE] = failure;
      const instruments = this.telemetry.instruments();
      const ctx = trace.setSpan(this.parent, this.span);
      instruments?.operationDuration.record(secondsSince(this.#start), { [K_SYSTEM]: SYSTEM, [K_OPERATION_NAME]: PUBLISH, [K_OPERATION_TYPE]: SEND, ...tail }, ctx);
      instruments?.sent.add(1, { [K_SYSTEM]: SYSTEM, [K_OPERATION_NAME]: PUBLISH, ...tail }, ctx);
    } catch (err) {
      contained('send-end', err, 'a RabbitMQ send span or point was not completed');
    }
  }
}

/** A started send and the options to publish with (a copy carrying the injected headers). */
export interface StartedSend {
  readonly send: Send;
  readonly options: unknown;
}

/** Starts the send span of a publish on `channel` and injects into a copy of the options' headers. */
export function startSend(telemetry: Telemetry, channel: unknown, exchangeValue: unknown, routingKeyValue: unknown, options: unknown): StartedSend {
  const exchange = typeof exchangeValue === 'string' ? exchangeValue : '';
  const routingKey = typeof routingKeyValue === 'string' ? routingKeyValue : '';
  const active = context.active();
  const template = templateOf(active) ?? defaultSendTemplate(exchange, routingKey);
  let parent = active;
  let baggage = propagation.getBaggage(active);
  const links: Link[] = [];
  const scope = outboxOf(active);
  if (scope !== undefined) {
    if (scope.relay !== undefined && isSpanContextValid(scope.relay)) links.push({ context: scope.relay });
    if (scope.stored !== undefined) parent = trace.setSpanContext(active, scope.stored);
    baggage = scope.baggage;
  }
  links.push(...sendLinksOf(active));
  const address = channelAddress(channel);
  const attributes: Attributes = {
    [K_SYSTEM]: SYSTEM,
    [K_OPERATION_NAME]: PUBLISH,
    [K_OPERATION_TYPE]: SEND,
    [K_DESTINATION_NAME]: sendDestination(exchange, routingKey),
    [K_DESTINATION_TEMPLATE]: template,
  };
  if (routingKey !== '') attributes[K_ROUTING_KEY] = routingKey;
  const messageId = readText(options, 'messageId');
  if (messageId !== undefined) attributes[K_MESSAGE_ID] = messageId;
  const correlationId = readText(options, 'correlationId');
  if (correlationId !== undefined) attributes[K_CONVERSATION_ID] = correlationId;
  Object.assign(attributes, serverAttributes(address));
  const span = telemetry.tracer().startSpan(`${PUBLISH} ${template}`, { kind: SpanKind.PRODUCER, attributes, links }, parent);
  const spanContext = trace.setSpan(parent, span);
  const injectContext = baggage === undefined ? propagation.deleteBaggage(spanContext) : propagation.setBaggage(spanContext, baggage);
  return { send: new Send(telemetry, span, parent, template, address), options: withHeaders(options, injectHeaders(injectContext, read(options, 'headers'))) };
}

/** Header carrier of a delivery (design MQ-D7): string or Buffer values; an object holds one value per key. */
const GETTER: TextMapGetter<unknown> = {
  keys(carrier: unknown): string[] {
    return isKey(carrier) ? Object.keys(carrier) : [];
  },
  get(carrier: unknown, key: string): string | undefined {
    const value = read(carrier, key);
    const text = typeof value === 'string' ? value : Buffer.isBuffer(value) ? value.toString('utf8') : '';
    return text === '' ? undefined : text;
  },
};

/** The options of a process span (`withProcessSpan()`, and the queue the consume wrapper knows). */
export interface ProcessOptions {
  readonly queue?: string | undefined;
  readonly linkOnly?: boolean | undefined;
  readonly links?: readonly unknown[] | undefined;
  readonly template?: string | undefined;
  readonly anonymous?: boolean | undefined;
  readonly temporary?: boolean | undefined;
}

/** What a process span reads from one delivery and its options. */
interface ProcessFacts {
  readonly exchange: string;
  readonly routingKey: string;
  readonly tag: number | undefined;
  readonly headers: unknown;
  readonly messageId: string | undefined;
  readonly correlationId: string | undefined;
  readonly channel: object | undefined;
  readonly address: Address | undefined;
  readonly anonymous: boolean;
  readonly temporary: boolean;
  readonly destination: string;
  readonly template: string | undefined;
}

function facts(message: object, channelValue: unknown, options: ProcessOptions): ProcessFacts {
  const fields = read(message, 'fields');
  const properties = read(message, 'properties');
  const channel = isKey(channelValue) ? channelValue : messageChannels.get(message);
  const connection = read(channel, 'connection');
  const exchange = readString(fields, 'exchange');
  const routingKey = readString(fields, 'routingKey');
  const tagValue = read(fields, 'deliveryTag');
  const known = options.queue ?? messageQueues.get(message);
  let anonymous = options.anonymous === true;
  let temporary = options.temporary === true;
  if (known !== undefined) {
    const declared = declaredFlags(connection, known);
    if (declared !== undefined) {
      anonymous ||= declared.anonymous;
      temporary ||= declared.temporary;
    }
    anonymous ||= known === '' || known.startsWith(SERVER_NAMED);
  }
  const queue = known ?? '';
  const queuePart = anonymous || temporary ? '' : queue;
  const template = options.template ?? (queuePart !== '' ? queuePart : undefined);
  return {
    exchange,
    routingKey,
    tag: typeof tagValue === 'number' ? tagValue : undefined,
    headers: read(properties, 'headers'),
    messageId: readText(properties, 'messageId'),
    correlationId: readText(properties, 'correlationId'),
    channel,
    address: isKey(connection) ? addresses.get(connection) : undefined,
    anonymous,
    temporary,
    destination: processDestination(exchange, routingKey, queuePart),
    template,
  };
}

/** One process span from its start to its end. */
class ProcessCall {
  #done = false;
  readonly #start = performance.now();

  constructor(
    private readonly telemetry: Telemetry,
    private readonly facts: ProcessFacts,
    readonly span: Span,
    readonly state: ProcessState,
    readonly recordContext: Context,
  ) {}

  /** Ends the span with the handler's outcome (MQ11), writes the record (MQ12) and the two points (MQ10). Never throws. */
  finish(failed: boolean, error: unknown): void {
    if (this.#done) return;
    this.#done = true;
    try {
      unregisterActive(this.state);
      let failure: string | undefined;
      if (failed && !isCancellation(error)) {
        failure = errorTypeOf(error);
        this.span.setAttribute(K_ERROR_TYPE, failure);
        this.span.setStatus({ code: SpanStatusCode.ERROR });
        this.record(error, failure);
      }
      this.span.end();
      const attributes: Attributes = {
        [K_SYSTEM]: SYSTEM,
        [K_OPERATION_NAME]: PROCESS,
        [K_DESTINATION_TEMPLATE]: metricDestination(this.facts.template, this.facts.exchange),
        ...serverAttributes(this.facts.address),
      };
      // A separate object for the duration: the SDK keeps the caller's attributes object of a recorded point.
      const durationAttributes: Attributes = failure === undefined ? attributes : { ...attributes, [K_ERROR_TYPE]: failure };
      const instruments = this.telemetry.instruments();
      instruments?.consumed.add(1, attributes, this.recordContext);
      instruments?.processDuration.record(secondsSince(this.#start), durationAttributes, this.recordContext);
    } catch (err) {
      contained('process-end', err, 'a RabbitMQ process span or point was not completed');
    }
  }

  /** The ERROR record of a failed handler, in the span's context (ADR-014; MQ12). */
  private record(error: unknown, failure: string): void {
    const type = errorTypeOf(error);
    const text = safeText(messageOf(error));
    const attributes: Record<string, string> = { 'exception.type': type, 'exception.message': text };
    const stack = framedStack(error, `${type}: ${text}`);
    if (stack !== undefined) attributes['exception.stacktrace'] = stack;
    attributes[K_SYSTEM] = SYSTEM;
    if (this.facts.destination !== '') attributes[K_DESTINATION_NAME] = this.facts.destination;
    attributes[K_OPERATION_NAME] = PROCESS;
    attributes[K_ERROR_TYPE] = failure;
    emitScopedFailureRecord(RABBITMQ_SCOPE, text, attributes, this.recordContext);
  }
}

/** The message text of a thrown value (`message` of an Error, a primitive's text), else `''`. */
function messageOf(error: unknown): string {
  const message = read(error, 'message');
  if (typeof message === 'string') return message;
  if (typeof error === 'string') return error;
  if (typeof error === 'number' || typeof error === 'boolean' || typeof error === 'bigint') return String(error);
  return '';
}

/** Starts the process span of `message` (MQ2, MQ5, MQ7; design MQ-D8). */
function startProcess(telemetry: Telemetry, message: object, channel: unknown, options: ProcessOptions, linkOnlyDefault: boolean): { readonly call: ProcessCall; readonly handlerContext: Context } {
  const f = facts(message, channel, options);
  const ambient = context.active();
  const extracted = propagation.extract(ROOT_CONTEXT, f.headers, GETTER);
  const creation = trace.getSpanContext(extracted);
  const ambientSpan = trace.getSpanContext(ambient);
  const baggage = propagation.getBaggage(extracted);
  const base = baggage === undefined ? ambient : propagation.setBaggage(ambient, baggage);
  const linkOnly = options.linkOnly ?? linkOnlyDefault;
  let startContext = base;
  const links: Link[] = [];
  if (creation !== undefined && isSpanContextValid(creation)) {
    links.push({ context: creation });
    if (!linkOnly) {
      startContext = trace.setSpanContext(base, creation);
      if (ambientSpan !== undefined && isSpanContextValid(ambientSpan) && (ambientSpan.traceId !== creation.traceId || ambientSpan.spanId !== creation.spanId)) {
        links.push({ context: ambientSpan });
      }
    }
  }
  links.push(...validLinks(options.links ?? []));
  const attributes: Attributes = { [K_SYSTEM]: SYSTEM, [K_OPERATION_NAME]: PROCESS, [K_OPERATION_TYPE]: PROCESS };
  if (f.destination !== '') attributes[K_DESTINATION_NAME] = f.destination;
  if (f.template !== undefined) attributes[K_DESTINATION_TEMPLATE] = f.template;
  if (f.anonymous) attributes[K_DESTINATION_ANONYMOUS] = true;
  if (f.temporary) attributes[K_DESTINATION_TEMPORARY] = true;
  if (f.routingKey !== '') attributes[K_ROUTING_KEY] = f.routingKey;
  if (f.tag !== undefined) attributes[K_DELIVERY_TAG] = f.tag;
  if (f.messageId !== undefined) attributes[K_MESSAGE_ID] = f.messageId;
  if (f.correlationId !== undefined) attributes[K_CONVERSATION_ID] = f.correlationId;
  Object.assign(attributes, serverAttributes(f.address));
  const name = f.template === undefined ? PROCESS : `${PROCESS} ${f.template}`;
  const span = telemetry.tracer().startSpan(name, { kind: SpanKind.CONSUMER, attributes, links }, startContext);
  const state = new ProcessState(span, message, f.channel, f.tag);
  registerActive(state);
  const recordContext = trace.setSpan(base, span);
  return { call: new ProcessCall(telemetry, f, span, state, recordContext), handlerContext: recordContext.setValue(PROCESS_KEY, state) };
}

/**
 * Runs `fn` as the handling of `message` inside its process span; the span ends when `fn` returns, throws, or
 * the promise it returns settles (never at a later ack). Inside an active process span of the same delivery
 * no second span is made (MQ17). A helper failure never reaches `fn` or its result.
 */
export function runProcess(telemetry: Telemetry, message: object, channel: unknown, options: ProcessOptions, linkOnlyDefault: boolean, fn: () => unknown): unknown {
  const current = context.active().getValue(PROCESS_KEY);
  if (current instanceof ProcessState && current.active && current.message === message) return fn();
  if (activeFor(message) !== undefined) return fn();
  let started: { readonly call: ProcessCall; readonly handlerContext: Context };
  try {
    started = startProcess(telemetry, message, channel, options, linkOnlyDefault);
  } catch (err) {
    contained('process-start', err, 'a RabbitMQ process span was not started');
    return fn();
  }
  const { call, handlerContext } = started;
  let result: unknown;
  try {
    result = context.with(handlerContext, fn);
  } catch (err) {
    call.finish(true, err);
    throw err;
  }
  if (!isThenable(result)) {
    call.finish(false, undefined);
    return result;
  }
  return Promise.resolve(result).then(
    (value: unknown) => {
      call.finish(false, undefined);
      return value;
    },
    (err: unknown) => {
      call.finish(true, err);
      throw err;
    },
  );
}
