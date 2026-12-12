/**
 * The context scopes of the send path (MQ8, MQ9; design MQ-D9, MQ-D10): the
 * outbox (`storeContext()` / `withOutbox()`), the send links
 * (`withSendLinks()`) and the send template (`withSendTemplate()`). Each is a
 * value on the active OpenTelemetry context, which the automatic send path
 * reads when it starts a span.
 */
import { context, isSpanContextValid, propagation, ROOT_CONTEXT, trace, type Attributes, type Baggage, type Context, type Link, type SpanContext } from '@opentelemetry/api';
import { report } from '@staffops/otel-helper/internal/contrib';
import { NAME, OUTBOX_DIAG_INTERVAL_MS, REASON_MALFORMED, REASON_MISSING } from './keys';
import { isKey, read } from './read';
import { OUTBOX_KEY, SEND_LINKS_KEY, TEMPLATE_KEY } from './state';

/** What an outbox scope gives its sends: the stored context (when valid), its baggage, the relay's span. */
export interface OutboxScope {
  readonly stored: SpanContext | undefined;
  readonly baggage: Baggage | undefined;
  readonly relay: SpanContext | undefined;
}

/**
 * One diagnostics line when a reason first occurs, then at most one per interval with the count since the
 * last line (MQ8, owner ruling 2026-12-12; Go `rateLimitedReason`, Python `_RateLimited`).
 */
export class RateLimited {
  #last: number | undefined;
  #pending = 0;

  constructor(readonly interval: number, public clock: () => number = () => performance.now()) {}

  /** Counts one occurrence: whether a line is due, the count it carries, and whether it is the first line. */
  occur(): { readonly count: number; readonly due: boolean; readonly first: boolean } {
    const now = this.clock();
    this.#pending += 1;
    if (this.#last !== undefined && now - this.#last < this.interval) return { count: 0, due: false, first: false };
    const first = this.#last === undefined;
    const count = this.#pending;
    this.#pending = 0;
    this.#last = now;
    return { count, due: true, first };
  }
}

/** The limiter of each outbox reason (a test seam: their `clock` can be replaced). */
export const outboxReasons: ReadonlyMap<string, RateLimited> = new Map([
  [REASON_MISSING, new RateLimited(OUTBOX_DIAG_INTERVAL_MS)],
  [REASON_MALFORMED, new RateLimited(OUTBOX_DIAG_INTERVAL_MS)],
]);

function typeName(value: unknown): string {
  if (value === null) return 'null';
  if (Array.isArray(value)) return 'array';
  return typeof value;
}

function checkFunction(name: string, fn: unknown): void {
  if (typeof fn !== 'function') throw new TypeError(`${name}(): fn must be a function, got ${typeName(fn)}`);
}

/**
 * The current trace context and baggage as a string map (`traceparent`, `tracestate`, `baggage`, as
 * `OTEL_PROPAGATORS` writes them), to save with an outbox row and give to {@link withOutbox} (MQ8).
 */
export function storeContext(): Record<string, string> {
  const carrier: Record<string, unknown> = {};
  propagation.inject(context.active(), carrier);
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(carrier)) if (typeof value === 'string') out[key] = value;
  return out;
}

function outboxLine(reason: string): void {
  const limiter = outboxReasons.get(reason);
  if (limiter === undefined) return;
  const { count, due, first } = limiter.occur();
  if (!due) return;
  const tail = first ? 'first occurrence' : `${String(count)} since the last line`;
  report(`${NAME}: an outbox stored context has no valid trace context (${reason}); the send spans of the scope use the current context (${tail})`);
}

/**
 * Runs `fn` in a scope in which every publish is a send span child of `stored` (a map from
 * {@link storeContext}), linked to the span current at the call (the relay's span), injecting its own context
 * and the stored baggage (MQ8, design MQ-D9). A map without a valid trace context leaves the send spans
 * under the current context, with the same link, and writes one diagnostics line per reason: the first
 * occurrence at once, then at most one per reason every 5 minutes with the count since the last line. The
 * map's values are never printed. With a propagator that reads no `traceparent` (`OTEL_PROPAGATORS=none`)
 * no line is written.
 *
 * @throws TypeError when `stored` is not an object or `fn` is not a function (contract R8).
 */
export function withOutbox<T>(stored: Readonly<Record<string, string>>, fn: () => T): T {
  const map: unknown = stored;
  if (typeof map !== 'object' || map === null || Array.isArray(map)) {
    throw new TypeError(`withOutbox(): stored must be the object storeContext() returned, got ${typeName(map)}`);
  }
  checkFunction('withOutbox', fn);
  const carrier: Record<string, string> = {};
  for (const [key, value] of Object.entries(map as Record<string, unknown>)) if (typeof value === 'string') carrier[key] = value;
  const extracted = propagation.extract(ROOT_CONTEXT, carrier);
  const spanContext = trace.getSpanContext(extracted);
  const valid = spanContext !== undefined && isSpanContextValid(spanContext) ? spanContext : undefined;
  const active = context.active();
  const relay = trace.getSpanContext(active);
  if (valid === undefined && propagation.fields().includes('traceparent')) {
    outboxLine(carrier.traceparent === undefined || carrier.traceparent === '' ? REASON_MISSING : REASON_MALFORMED);
  }
  const scope: OutboxScope = { stored: valid, baggage: propagation.getBaggage(extracted), relay };
  return context.with(active.setValue(OUTBOX_KEY, scope), fn);
}

/** The outbox scope of `ctx`, if any. */
export function outboxOf(ctx: Context): OutboxScope | undefined {
  const value = ctx.getValue(OUTBOX_KEY);
  return isKey(value) ? (value as OutboxScope) : undefined;
}

/** A link from a `Link` or a `SpanContext`; undefined for anything else or an invalid context. */
export function validLink(item: unknown): Link | undefined {
  const nested = read(item, 'context');
  const candidate = isKey(nested) ? nested : item;
  const traceId = read(candidate, 'traceId');
  const spanId = read(candidate, 'spanId');
  const traceFlags = read(candidate, 'traceFlags');
  if (typeof traceId !== 'string' || typeof spanId !== 'string' || typeof traceFlags !== 'number') return undefined;
  const spanContext = candidate as SpanContext;
  if (!isSpanContextValid(spanContext)) return undefined;
  if (candidate === item) return { context: spanContext };
  const attributes = read(item, 'attributes');
  return isKey(attributes) ? { context: spanContext, attributes: attributes as Attributes } : { context: spanContext };
}

/** The valid links of `items`; invalid ones are dropped (MQ9). */
export function validLinks(items: readonly unknown[]): Link[] {
  const out: Link[] = [];
  for (const item of items) {
    const link = validLink(item);
    if (link !== undefined) out.push(link);
  }
  return out;
}

/**
 * Runs `fn` in a scope whose publishes start their send spans with these links (`Link` or `SpanContext`
 * items), after the links of an enclosing scope (MQ9, design MQ-D10). Invalid span contexts are dropped.
 *
 * @throws TypeError when `links` is not an array or `fn` is not a function (contract R8).
 */
export function withSendLinks<T>(links: readonly (Link | SpanContext)[], fn: () => T): T {
  const list: unknown = links;
  if (!Array.isArray(list)) throw new TypeError(`withSendLinks(): links must be an array, got ${typeName(list)}`);
  checkFunction('withSendLinks', fn);
  const active = context.active();
  return context.with(active.setValue(SEND_LINKS_KEY, [...sendLinksOf(active), ...validLinks(list as unknown[])]), fn);
}

/** The send links of `ctx`. */
export function sendLinksOf(ctx: Context): readonly Link[] {
  const value = ctx.getValue(SEND_LINKS_KEY);
  return Array.isArray(value) ? (value as Link[]) : [];
}

/**
 * Runs `fn` in a scope whose publishes use `template` as `messaging.destination.template` and in the span
 * name, instead of the exchange (MQ3, design MQ-D6; Go `WithDestinationTemplate`, Python `send_template`).
 *
 * @throws TypeError when `template` is not a non-empty string or `fn` is not a function (contract R8).
 */
export function withSendTemplate<T>(template: string, fn: () => T): T {
  const value: unknown = template;
  if (typeof value !== 'string' || value === '') throw new TypeError(`withSendTemplate(): template must be a non-empty string, got ${typeName(value)}`);
  checkFunction('withSendTemplate', fn);
  return context.with(context.active().setValue(TEMPLATE_KEY, value), fn);
}

/** The send template of `ctx`, if any. */
export function templateOf(ctx: Context): string | undefined {
  const value = ctx.getValue(TEMPLATE_KEY);
  return typeof value === 'string' && value !== '' ? value : undefined;
}
