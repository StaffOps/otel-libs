/**
 * The per-process state of the package: the telemetry the instrumentation is
 * bound to, the factory's options, the private context keys (design MG-D2)
 * and the bounded map that links a `getMore` span to the span that created
 * its cursor.
 */
import { createContextKey, type Histogram, type SpanContext, type Tracer } from '@opentelemetry/api';

/** The operation the current call belongs to (MG-D2 private key): inner-span suppression and command-event target. */
export const OPERATION_KEY = createContextKey('@staffops/otel-helper-mongo operation');
/** Set by the `Collection.prototype.insertMany` wrapper for the bulk patch point (owner Q20). */
export const INSERT_MANY_KEY = createContextKey('@staffops/otel-helper-mongo insertMany');
/** Set by the `ClientSession.prototype.withTransaction` wrapper: an abort inside it ends Unset (Go rule (g) of MT4). */
export const WITH_TRANSACTION_KEY = createContextKey('@staffops/otel-helper-mongo withTransaction');

/** What the patches record with, from the bound instrumentation. */
export interface Telemetry {
  /** Whether the instrumentation is enabled (the command listeners stay on clients after a disable). */
  enabled(): boolean;
  tracer(): Tracer;
  /** The duration histogram; undefined before the first meter bind. */
  histogram(): Histogram | undefined;
}

let bound: Telemetry | undefined;

/** Binds the telemetry the patches use (the instrumentation; tests bind their own) and returns the previous one. */
export function bindTelemetry(telemetry: Telemetry | undefined): Telemetry | undefined {
  const previous = bound;
  bound = telemetry;
  return previous;
}

/** The bound telemetry when it is enabled, else undefined (the patched calls run untraced). */
export function activeTelemetry(): Telemetry | undefined {
  return bound?.enabled() === true ? bound : undefined;
}

/** The factory's options, for the whole process: a later `mongoInstrumentation()` replaces them (as Python). */
export const settings: { metricTarget: boolean; legacyKeys: boolean } = { metricTarget: true, legacyKeys: true };

/** Cursor id text -> the span context of the span that created the cursor (oldest leave first). */
const cursorLinks = new Map<string, SpanContext>();
/** Bound of {@link cursorLinks} (Python `_CURSOR_LINKS_MAX`). */
export const CURSOR_LINKS_MAX = 4096;

/** Remembers the span that created cursor `id`. */
export function rememberCursor(id: string, spanContext: SpanContext): void {
  cursorLinks.delete(id);
  cursorLinks.set(id, spanContext);
  while (cursorLinks.size > CURSOR_LINKS_MAX) {
    const [oldest] = cursorLinks.keys();
    if (oldest === undefined) break;
    cursorLinks.delete(oldest);
  }
}

/** The span that created cursor `id`, if remembered. */
export function cursorCreator(id: string): SpanContext | undefined {
  return cursorLinks.get(id);
}

/** Forgets cursor `id` (its last batch arrived). */
export function forgetCursor(id: string): void {
  cursorLinks.delete(id);
}

/** Test seam: how many cursors are remembered, and a full reset. */
export function cursorLinkCount(): number {
  return cursorLinks.size;
}

export function clearCursorLinks(): void {
  cursorLinks.clear();
}
