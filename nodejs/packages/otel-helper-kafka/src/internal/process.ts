/**
 * The process span of one consumed message (MQ2, MQ4, MQ6, MQ7, MQ9-MQ12,
 * MQ15, MQ17; design MQ-D8, MQ-D11, MQ-D14): the automatic span of a
 * kafkajs `eachMessage` handler and `withProcessSpan()`.
 *
 * - One CONSUMER span named `process {topic}` (the template when one
 *   applies), from the handler's start until it returns, throws or its
 *   promise settles.
 * - Parent: the creation context extracted from the headers (last value of a
 *   repeated key), linked too; the ambient span is linked when valid and
 *   different. Link-only: parent = the ambient context (a root without one),
 *   link = the creation context. Then the extra links. The handler runs with
 *   the extracted baggage.
 * - A handler failure: ERROR without a description, `error.type` = the D15
 *   type (the `Symbol.for('otel.error_type')` override honored), one ERROR
 *   record in the span's context (message, type, stack; the messaging keys);
 *   the caller's cancellation (`AbortError`) is not a failure.
 * - `messaging.client.consumed.messages` once per message and
 *   `messaging.process.duration` per span, with the span current.
 * - A wrapper inside a process span of the same message reuses it (MQ17).
 */
import { context, INVALID_SPAN_CONTEXT, isSpanContextValid, propagation, ROOT_CONTEXT, SpanKind, SpanStatusCode, trace, type Attributes, type Context, type Link, type Span } from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';
import { emitScopedFailureRecord, errorTypeOf, framedStack, isCancellation } from '@staffops/otel-helper/internal/db';
import {
  CONSUMER_GROUP, DESTINATION_NAME, DESTINATION_TEMPLATE, ERROR_TYPE, KAFKA_OFFSET, KAFKA_SCOPE, OP_PROCESS, OPERATION_NAME,
  OPERATION_TYPE, PARTITION_ID, read, readText, spanName, SYSTEM, SYSTEM_NAME,
} from './names';
import { HEADER_GETTER, type Headers } from './propagation';
import { destinationAttributes, destinationOf, recordAttributes, serverAttributes } from './send';
import { activeTelemetry, PROCESSING_KEY, type Binding, type Telemetry } from './state';

const NAME = '@staffops/otel-helper-kafka';

/** How a process span is started: the consumer's binding, the link-only option and the extra links. */
export interface ProcessCall {
  readonly binding: Binding;
  readonly linkOnly: boolean;
  readonly links: readonly Link[];
}

/** The message text of a thrown value, for the record: `message` of an Error, else its string form. */
function messageText(error: unknown): string {
  try {
    if (error instanceof Error) {
      const message = read(error, 'message');
      return typeof message === 'string' ? message : '';
    }
    return String(error);
  } catch {
    return '';
  }
}

/** One open process span. */
export class Process {
  #ended = false;

  constructor(
    private readonly telemetry: Telemetry,
    readonly span: Span,
    readonly spanContext: Context,
    private readonly started: number,
    private readonly topic: string | undefined,
    private readonly metricAttributes: Attributes,
  ) {}

  /** Ends the span with the handler's outcome, writes the record of a failure, records the duration. Never throws. */
  end(failed: boolean, error: unknown): void {
    if (this.#ended) return;
    this.#ended = true;
    try {
      let attributes = this.metricAttributes;
      if (failed && !isCancellation(error)) {
        const type = errorTypeOf(error);
        this.span.setAttribute(ERROR_TYPE, type);
        this.span.setStatus({ code: SpanStatusCode.ERROR });
        this.record(error, type);
        attributes = { ...attributes, [ERROR_TYPE]: type };
      }
      const seconds = Math.max(0, performance.now() - this.started) / 1000;
      try {
        this.telemetry.instruments()?.processDuration.record(seconds, attributes, this.spanContext);
      } catch (err) {
        reportContained('kafka:process-metrics', err, `${NAME}: a Kafka process point was not recorded; the handler is not affected`);
      }
      this.span.end();
    } catch (err) {
      reportContained('kafka:process-end', err, `${NAME}: a Kafka process span or point was not completed; the handler is not affected`);
    }
  }

  /** One ERROR record in the span's context (MQ12): never the payload, the key or a header value. */
  private record(error: unknown, type: string): void {
    const text = messageText(error);
    const attributes: Record<string, string> = {
      'exception.type': type,
      'exception.message': text,
      [SYSTEM_NAME]: SYSTEM,
      [OPERATION_NAME]: OP_PROCESS,
      [ERROR_TYPE]: type,
    };
    if (this.topic !== undefined) attributes[DESTINATION_NAME] = this.topic;
    const stack = framedStack(error, `${type}: ${text}`);
    if (stack !== undefined) attributes['exception.stacktrace'] = stack;
    emitScopedFailureRecord(KAFKA_SCOPE, text, attributes, this.spanContext);
  }
}

/** A non-negative integer offset of kafkajs's text form, else undefined. */
function offsetOf(message: unknown): number | undefined {
  const text = read(message, 'offset');
  if (typeof text !== 'string' || !/^[0-9]+$/.test(text)) return undefined;
  const offset = Number(text);
  return Number.isSafeInteger(offset) ? offset : undefined;
}

/**
 * Starts the process span of `payload` (`{ topic, partition, message }`) in `current`. Exported for the
 * package's tests only.
 *
 * @internal
 */
export function startProcess(telemetry: Telemetry, payload: unknown, call: ProcessCall, current: Context): Process {
  const message = read(payload, 'message');
  const topic = readText(payload, 'topic');
  const headers = read(message, 'headers');
  const extracted = propagation.extract(ROOT_CONTEXT, (typeof headers === 'object' && headers !== null ? headers : {}) as Headers, HEADER_GETTER);
  const creation = trace.getSpanContext(extracted);
  const validCreation = creation !== undefined && isSpanContextValid(creation) ? creation : undefined;
  let base = current;
  const baggage = propagation.getBaggage(extracted);
  if (baggage !== undefined && baggage.getAllEntries().length > 0) base = propagation.setBaggage(base, baggage);
  const ambient = trace.getSpanContext(base);
  let parent = base;
  const links: Link[] = [];
  if (validCreation !== undefined) {
    links.push({ context: validCreation });
    if (!call.linkOnly) {
      parent = trace.setSpanContext(base, validCreation);
      if (ambient !== undefined && isSpanContextValid(ambient) && (ambient.traceId !== validCreation.traceId || ambient.spanId !== validCreation.spanId)) {
        links.push({ context: ambient });
      }
    }
  }
  links.push(...call.links);

  const destination = destinationOf(topic);
  const attributes: Attributes = { [SYSTEM_NAME]: SYSTEM, [OPERATION_NAME]: OP_PROCESS, [OPERATION_TYPE]: OP_PROCESS };
  if (topic !== undefined) attributes[DESTINATION_NAME] = topic;
  if (destination.isTemplate && destination.value !== undefined) attributes[DESTINATION_TEMPLATE] = destination.value;
  if (call.binding.group !== undefined) attributes[CONSUMER_GROUP] = call.binding.group;
  const partition = read(payload, 'partition');
  if (typeof partition === 'number' && Number.isInteger(partition) && partition >= 0) attributes[PARTITION_ID] = String(partition);
  const offset = offsetOf(message);
  if (offset !== undefined) attributes[KAFKA_OFFSET] = offset;
  Object.assign(attributes, recordAttributes(call.binding, message));

  const metricAttributes: Attributes = { [SYSTEM_NAME]: SYSTEM, [OPERATION_NAME]: OP_PROCESS, ...destinationAttributes(destination) };
  if (call.binding.group !== undefined) metricAttributes[CONSUMER_GROUP] = call.binding.group;
  Object.assign(metricAttributes, serverAttributes(call.binding));

  const started = performance.now();
  const span = telemetry.tracer().startSpan(spanName(OP_PROCESS, destination.value), { kind: SpanKind.CONSUMER, attributes, links }, parent);
  const spanContext = trace.setSpan(base, span).setValue(PROCESSING_KEY, message);
  try {
    telemetry.instruments()?.consumedMessages.add(1, metricAttributes, spanContext);
  } catch (err) {
    reportContained('kafka:process-count', err, `${NAME}: a Kafka consumed-message point was not recorded; the handler is not affected`);
  }
  return new Process(telemetry, span, spanContext, started, topic, metricAttributes);
}

/** The span of `ctx`, else a non-recording invalid one (what `fn` gets when nothing is traced). */
function currentSpan(ctx: Context): Span {
  return trace.getSpan(ctx) ?? trace.wrapSpanContext(INVALID_SPAN_CONTEXT);
}

/**
 * Runs `fn(span)` inside the process span of `payload`; the span ends when
 * `fn` returns, throws or its promise settles, and the result (or the error)
 * is `fn`'s. Untraced when the package is disabled or tracing is suppressed.
 */
export function runProcess<T>(payload: unknown, fn: (span: Span) => T, call: ProcessCall): T {
  const current = context.active();
  const message = read(payload, 'message');
  // MQ17: inside the process span of the same message, reuse it.
  if (message !== undefined && current.getValue(PROCESSING_KEY) === message) return fn(currentSpan(current));
  const telemetry = activeTelemetry(current);
  let started: Process | undefined;
  if (telemetry !== undefined) {
    try {
      started = startProcess(telemetry, payload, call, current);
    } catch (err) {
      reportContained('kafka:process-start', err, `${NAME}: a Kafka message is processed untraced because a span rule failed; the handler is not affected`);
      started = undefined;
    }
  }
  if (started === undefined) return fn(currentSpan(current));
  const open = started;
  let result: T;
  try {
    result = context.with(open.spanContext, () => fn(open.span));
  } catch (err) {
    open.end(true, err);
    throw err;
  }
  if (typeof read(result, 'then') !== 'function') {
    open.end(false, undefined);
    return result;
  }
  return (result as unknown as Promise<unknown>).then(
    (value) => {
      open.end(false, undefined);
      return value;
    },
    (err: unknown) => {
      open.end(true, err);
      throw err;
    },
  ) as unknown as T;
}

/**
 * Wraps an `eachMessage` handler of `consumer.run()`: every call runs inside
 * its automatic process span (the consumer's group, client id and address),
 * started from the root context, never from the context `run()` was called in.
 */
export function wrapEachMessage(handler: (payload: unknown) => unknown, call: () => ProcessCall): (payload: unknown) => unknown {
  return function eachMessage(this: unknown, payload: unknown): unknown {
    let processCall: ProcessCall;
    try {
      processCall = call();
    } catch (err) {
      reportContained('kafka:each-message', err, `${NAME}: a Kafka message is processed untraced because a span rule failed; the handler is not affected`);
      return handler.call(this, payload);
    }
    // The handler runs in kafkajs's fetch loop, whose context is the one `consumer.run()` was called in: an
    // application span active there is not the ambient span of each message (no link, no parent with
    // link-only, no baggage of its own). Each automatic span starts from the root context (design MQ-D8).
    return context.with(ROOT_CONTEXT, () => runProcess(payload, () => handler.call(this, payload), processCall));
  };
}
