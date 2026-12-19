/**
 * Header propagation and the context-carried scopes (MQ6, MQ8, MQ9; design
 * MQ-D7, MQ-D9, MQ-D10): the kafkajs header carrier (repeated key: the last
 * value wins; a Buffer decoded as UTF-8), the injection into a copy of the
 * caller's headers, the outbox scope and its diagnostics, the send-links scope.
 * Only the global propagator is used, so `OTEL_PROPAGATORS` applies to message
 * headers as it does to HTTP.
 */
import {
  context, isSpanContextValid, propagation, ROOT_CONTEXT, trace,
  type Baggage, type Context, type Link, type SpanContext, type TextMapGetter,
} from '@opentelemetry/api';
import { report } from '@staffops/otel-helper/internal/contrib';
import { read } from './names';
import { OUTBOX_KEY, SEND_LINKS_KEY } from './state';

/** kafkajs `IHeaders`: a Buffer, a string, or a list of them per key. */
export type Headers = Readonly<Record<string, unknown>>;

/** A header value as text: a string as is, a Buffer decoded as UTF-8; undefined for anything else. */
function headerText(value: unknown): string | undefined {
  if (typeof value === 'string') return value;
  if (Buffer.isBuffer(value)) return value.toString('utf8');
  return undefined;
}

/** The kafkajs header getter of the propagator: string and Buffer values, the last of a repeated key (MQ6). */
export const HEADER_GETTER: TextMapGetter<Headers> = {
  get(carrier, key) {
    const value = read(carrier, key);
    const last: unknown = Array.isArray(value) ? (value as unknown[])[value.length - 1] : value;
    return headerText(last);
  },
  keys(carrier) {
    try {
      return Object.keys(carrier);
    } catch {
      return [];
    }
  },
};

/** Whether `headers` can carry injected keys: absent, or a plain object (anything else goes to kafkajs unchanged). */
export function injectable(headers: unknown): boolean {
  if (headers === undefined || headers === null) return true;
  if (typeof headers !== 'object' || Array.isArray(headers) || Buffer.isBuffer(headers)) return false;
  const proto: unknown = Object.getPrototypeOf(headers);
  return proto === Object.prototype || proto === null;
}

/** What the global propagator writes for `ctx`, and the keys it owns (its fields and what it wrote). */
export interface Injection {
  readonly carrier: Readonly<Record<string, string>>;
  readonly owned: ReadonlySet<string>;
}

/** The global propagator's injection of `ctx`; empty with `OTEL_PROPAGATORS=none`. */
export function injection(ctx: Context): Injection {
  const carrier: Record<string, string> = {};
  propagation.inject(ctx, carrier);
  const owned = new Set<string>(Object.keys(carrier));
  for (const field of propagation.fields()) owned.add(field);
  return { carrier, owned };
}

/**
 * A copy of the caller's headers (never mutated, MQ6) without the keys the
 * propagator owns (no duplicate, no stale `tracestate`), then the injected
 * keys. The headers themselves when nothing is injected or they cannot carry
 * keys.
 */
export function injectedHeaders(headers: unknown, inj: Injection): unknown {
  const keys = Object.keys(inj.carrier);
  if (keys.length === 0 || !injectable(headers)) return headers;
  const out: Record<string, unknown> = {};
  if (headers !== undefined && headers !== null) {
    for (const [key, value] of Object.entries(headers as Record<string, unknown>)) {
      if (!inj.owned.has(key)) out[key] = value;
    }
  }
  for (const key of keys.sort()) out[key] = inj.carrier[key];
  return out;
}

/** A link item of the API (`Link`) or a bare `SpanContext`, as `Link`, when its span context is valid (MQ9). */
export function validLinks(items: unknown): Link[] {
  if (!Array.isArray(items)) return [];
  const out: Link[] = [];
  for (const item of items as unknown[]) {
    const inner = read(item, 'context');
    const isLink = typeof inner === 'object' && inner !== null;
    const spanContext = (isLink ? inner : item) as SpanContext;
    try {
      if (typeof read(spanContext, 'traceId') !== 'string' || !isSpanContextValid(spanContext)) continue;
    } catch {
      continue;
    }
    out.push(isLink ? (item as Link) : { context: spanContext });
  }
  return out;
}

// ── send links ─────────────────────────────────────────────────────────────

/** The links of the send-links scopes around `ctx`, outer first. */
export function sendLinks(ctx: Context): readonly Link[] {
  const links = ctx.getValue(SEND_LINKS_KEY);
  return Array.isArray(links) ? (links as Link[]) : [];
}

/** `ctx` with `links` added to its send-links scope. */
export function withLinks(ctx: Context, links: readonly Link[]): Context {
  return ctx.setValue(SEND_LINKS_KEY, [...sendLinks(ctx), ...links]);
}

// ── outbox ─────────────────────────────────────────────────────────────────

/** An entered outbox scope: the stored span context (undefined when invalid), its baggage, the relay span. */
export interface OutboxScope {
  readonly stored: SpanContext | undefined;
  readonly baggage: Baggage | undefined;
  readonly relay: SpanContext | undefined;
}

/** The outbox scope around `ctx`, if any. */
export function outboxScope(ctx: Context): OutboxScope | undefined {
  const scope = ctx.getValue(OUTBOX_KEY);
  return typeof scope === 'object' && scope !== null ? (scope as OutboxScope) : undefined;
}

/** The reasons of an invalid stored map (MQ8, design MQ-D9 item 4): shared texts of the four languages. */
export const REASON_MISSING = 'missing traceparent';
export const REASON_MALFORMED = 'malformed traceparent';

/** The shortest time between two lines for one reason (requirements MQ8, owner ruling 2026-12-12). */
export const OUTBOX_DIAG_INTERVAL_MS = 5 * 60 * 1000;

interface ReasonState {
  count: number;
  last: number | undefined;
}

const reasons = new Map<string, ReasonState>();
let clock: () => number = Date.now;

/** Test seam: the clock of the outbox lines (returns the previous one) and a reset of the counters. */
export function setDiagnosticClock(next: () => number): () => number {
  const previous = clock;
  clock = next;
  return previous;
}

export function resetOutboxDiagnostics(): void {
  reasons.clear();
}

/**
 * Counts one outbox scope entered with an invalid stored map and writes a
 * line when one is due: the first occurrence of a reason at once, then at
 * most one per reason every five minutes, with the count since the last line.
 * The map's values are never printed.
 */
export function noteInvalidOutbox(reason: string): void {
  let state = reasons.get(reason);
  if (state === undefined) {
    state = { count: 0, last: undefined };
    reasons.set(reason, state);
  }
  state.count += 1;
  const now = clock();
  if (state.last !== undefined && now - state.last < OUTBOX_DIAG_INTERVAL_MS) return;
  const { count } = state;
  const first = state.last === undefined;
  state.count = 0;
  state.last = now;
  report(
    `@staffops/otel-helper-kafka: an outbox scope's stored map holds no valid trace context; its sends are children of the current context (${first ? 'first occurrence' : 'occurrences since the last line'})`,
    { reason, count },
  );
}

/** Why `stored` gave no trace context, or undefined when the propagator reads no `traceparent`. */
export function invalidReason(stored: Readonly<Record<string, string>>): string | undefined {
  if (!propagation.fields().includes('traceparent')) return undefined;
  const value = stored.traceparent;
  return value === undefined || value.trim() === '' ? REASON_MISSING : REASON_MALFORMED;
}

/** The string entries of an outbox map (other values are ignored). */
export function storedEntries(stored: object): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(stored)) if (typeof value === 'string') out[key] = value;
  return out;
}

/** `ctx` inside an outbox scope of `stored` (already the string entries). */
export function enterOutbox(ctx: Context, stored: Readonly<Record<string, string>>): Context {
  const extracted = propagation.extract(ROOT_CONTEXT, stored);
  const storedContext = trace.getSpanContext(extracted);
  const valid = storedContext !== undefined && isSpanContextValid(storedContext);
  if (!valid) {
    const reason = invalidReason(stored);
    if (reason !== undefined) noteInvalidOutbox(reason);
  }
  const relay = trace.getSpanContext(ctx);
  const scope: OutboxScope = {
    stored: valid ? storedContext : undefined,
    baggage: propagation.getBaggage(extracted),
    relay: relay !== undefined && isSpanContextValid(relay) ? relay : undefined,
  };
  return ctx.setValue(OUTBOX_KEY, scope);
}

/** The current context as a string map, for storage with an outbox row (MQ8). */
export function currentContextMap(): Record<string, string> {
  const carrier: Record<string, string> = {};
  propagation.inject(context.active(), carrier);
  return carrier;
}
