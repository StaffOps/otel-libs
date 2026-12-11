/**
 * One operation span (design MG-D2): created by a patch point, written by the
 * commands of its own call only, ended with the outcome of the call
 * (MG-D5), with its record (ADR-014, MG5) and its duration point (MG-D6).
 */
import { performance } from 'node:perf_hooks';
import { SpanKind, SpanStatusCode, trace, type Attributes, type Context, type Link, type Span } from '@opentelemetry/api';
import { MONGO_SCOPE, reportContained } from '@staffops/otel-helper/internal/contrib';
import { emitScopedFailureRecord, errorTypeOf, framedStack, isCancellation } from '@staffops/otel-helper/internal/db';
import { configuredAddress, peerOf, type ServerAddress } from './address';
import { failureKeys, recordText, unwrapped, type FailureKeys } from './errors';
import { SENSITIVE, type OperationFacts } from './names';
import { cursorIdOf, read } from './read';
import { activeTelemetry, cursorCreator, OPERATION_KEY, rememberCursor, settings, type Telemetry } from './state';

const SYSTEM = 'mongodb';
/** The span event of a failed attempt that was retried (owner Q16 and Q19, design MG-D2). */
export const ATTEMPT_EVENT = 'otelhelper.db.attempt_failed';
/** The commands whose reply creates a cursor this package links `getMore` spans to. */
const CURSOR_CREATORS: ReadonlySet<string> = new Set(['find', 'aggregate', 'listindexes', 'listcollections']);

/**
 * Who owns the span: one `executeOperation` (`single`); a collection bulk
 * (`bulk`) or a client bulk (`clientBulk`), whose inner calls start no span;
 * a commit or an abort (`session`), whose span starts at the first inner call
 * (an empty transaction sends nothing: no span).
 */
export type OperationKind = 'single' | 'bulk' | 'clientBulk' | 'session';

/** A failed command waiting to see whether the next command retries it. */
interface PendingAttempt {
  readonly name: string;
  readonly txn: string | undefined;
  readonly attributes: Attributes;
  readonly time: number;
}

/** One operation of a patched call. */
export class Operation {
  readonly kind: OperationKind;
  readonly name: string;
  readonly namespace: string | undefined;
  collection: string | undefined;
  readonly batch: number;
  readonly server: ServerAddress;
  readonly sensitive: boolean;
  /** The context of the call (the span's parent). */
  readonly base: Context;
  /** An abort inside `withTransaction` (always Unset). */
  readonly unsetAbort: boolean;
  readonly telemetry: Telemetry;
  span: Span | undefined;
  /** The context the patched call runs in: the span current and this operation under the private key. */
  context: Context;
  private started = 0;
  done = false;
  /** The first command was seen (its collection may name the span). */
  named = false;
  /** `network.peer.*` came from a patched command (else from the operation's server at the end). */
  peerFromCommand = false;
  /**
   * The driver operation of the call running now: this call's own, or the
   * inner call of an owner (a bulk batch, a commit or abort attempt). Its
   * `server` is the attempt's server (`executeOperation` sets it before each
   * attempt), read by {@link attemptAddress}.
   */
  driverOperation: unknown;
  pending: PendingAttempt | undefined;
  /** `txnNumber` of the last command started. */
  txn: string | undefined;
  cursorId: string | undefined;

  constructor(kind: OperationKind, facts: OperationFacts, client: unknown, base: Context, telemetry: Telemetry, batch = 0, unsetAbort = false) {
    this.kind = kind;
    this.name = facts.name;
    this.namespace = facts.namespace;
    this.collection = facts.collection;
    this.batch = batch;
    this.server = configuredAddress(client);
    this.sensitive = SENSITIVE.has(facts.name.toLowerCase());
    this.base = base;
    this.unsetAbort = unsetAbort;
    this.telemetry = telemetry;
    this.context = base.setValue(OPERATION_KEY, this);
  }

  /** semconv v1.45 span name: {op} {collection} -> {op} {namespace} -> {op} {server.address[:port]} -> {op}. */
  spanName(): string {
    let target = this.collection ?? this.namespace;
    if (target === undefined && this.server.address !== undefined) {
      target = this.server.port === undefined ? this.server.address : `${this.server.address}:${String(this.server.port)}`;
    }
    return target === undefined ? this.name : `${this.name} ${target}`;
  }

  private serverAttributes(out: Attributes): void {
    if (this.server.address === undefined) return;
    out['server.address'] = this.server.address;
    if (this.server.port !== undefined) out['server.port'] = this.server.port;
  }

  /** Starts the span (now), with an optional cursor id and creator link (a `getMore`). */
  start(cursor?: { readonly text: string; readonly value: number }): void {
    const attributes: Attributes = { 'db.system.name': SYSTEM };
    if (settings.legacyKeys) attributes['db.system'] = SYSTEM;
    if (this.namespace !== undefined) attributes['db.namespace'] = this.namespace;
    if (this.collection !== undefined) attributes['db.collection.name'] = this.collection;
    attributes['db.operation.name'] = this.name;
    if (this.batch >= 2) attributes['db.operation.batch.size'] = this.batch;
    this.serverAttributes(attributes);
    const links: Link[] = [];
    if (cursor !== undefined) {
      this.cursorId = cursor.text;
      attributes['db.mongodb.cursor_id'] = cursor.value;
      const creator = cursorCreator(cursor.text);
      if (creator !== undefined) links.push({ context: creator });
    }
    this.started = performance.now();
    const span = this.telemetry.tracer().startSpan(this.spanName(), { kind: SpanKind.CLIENT, attributes, links }, this.base);
    this.span = span;
    this.context = trace.setSpan(this.base, span).setValue(OPERATION_KEY, this);
  }

  /** Records the cursor this operation created (attribute and link target). */
  createdCursor(value: unknown): void {
    if (this.cursorId !== undefined || this.span === undefined) return;
    const cursor = cursorIdOf(value);
    if (cursor === undefined) return;
    this.cursorId = cursor.text;
    this.span.setAttribute('db.mongodb.cursor_id', cursor.value);
    const spanContext = this.span.spanContext();
    if (trace.isSpanContextValid(spanContext)) rememberCursor(cursor.text, spanContext);
  }

  /** The cursor id of a cursor-creating call's result (`CursorResponse.id`), when no command reply gave it. */
  resultCursor(result: unknown): void {
    if (this.kind === 'single' && CURSOR_CREATORS.has(this.name.toLowerCase())) this.createdCursor(read(result, 'id'));
  }

  /**
   * The topology address (`host:port` of the server description) of the
   * server the driver selected for the current attempt (MG-D2, corrected
   * 2026-12-11): never the socket's remote IP (`Connection.address`).
   */
  attemptAddress(): unknown {
    return serverAddressOf(this.driverOperation);
  }

  /** `network.peer.*` from the operation's last server, when no command gave them. */
  serverPeer(operation: unknown): void {
    if (this.peerFromCommand || this.span === undefined) return;
    const peer = peerOf(serverAddressOf(operation));
    if (Object.keys(peer).length > 0) this.span.setAttributes(peer);
  }

  /** In a bulk a command after a failed one is a retry only with the same `txnNumber`, outside a transaction (MG-D2). */
  isRetry(failedTxn: string | undefined, txn: string | undefined, command: unknown): boolean {
    if (this.kind === 'single' || this.kind === 'session') return true;
    return txn !== undefined && failedTxn !== undefined && txn === failedTxn && read(command, 'autocommit') === undefined;
  }

  /** Remembers a failed command for {@link isRetry}. */
  attemptFailed(name: string, attributes: Attributes): void {
    this.pending = { name, txn: this.txn, attributes, time: Date.now() };
  }

  /** Adds the attempt event of a pending failure that `name` retries. */
  commandStarted(name: string, txn: string | undefined, command: unknown): void {
    const pending = this.pending;
    this.pending = undefined;
    if (pending?.name === name && this.isRetry(pending.txn, txn, command)) {
      this.span?.addEvent(ATTEMPT_EVENT, pending.attributes, pending.time);
    }
    this.txn = txn;
  }

  /**
   * Ends the span with the outcome of the call (MG-D5): a failure the caller
   * receives is ERROR without a description, with the code twice (or the D15
   * type), a type-only `exception` event and one record; the caller's
   * cancellation, a swallowed or `withTransaction` abort, and success are
   * Unset. Then the duration point, in the span's context. Never throws.
   */
  end(failed: boolean, error: unknown): void {
    this.done = true;
    const span = this.span;
    if (span === undefined) return;
    try {
      const seconds = Math.max(0, performance.now() - this.started) / 1000;
      let failure: FailureKeys | undefined;
      const target = failed ? unwrapped(error) : undefined;
      if (failed && !this.unsetAbort && !isCancellation(error) && !isCancellation(target)) {
        failure = failureKeys(target);
        const keys: Attributes = { 'error.type': failure.type };
        if (failure.code !== undefined) keys['db.response.status_code'] = failure.code;
        span.setAttributes(keys);
        span.setStatus({ code: SpanStatusCode.ERROR });
        span.addEvent('exception', { 'exception.type': errorTypeOf(target) });
        this.record(target, failure);
      }
      span.end();
      this.telemetry.histogram()?.record(seconds, this.metricAttributes(failure), this.context);
    } catch (err) {
      reportContained('mongo:end', err, 'a MongoDB span, record or duration point was not completed; the call is not affected');
    }
  }

  /** MG6: never `network.peer.*`, cursor ids or the legacy key; namespace and collection unless the metric target is off. */
  metricAttributes(failure: FailureKeys | undefined): Attributes {
    const out: Attributes = { 'db.system.name': SYSTEM };
    if (settings.metricTarget) {
      if (this.namespace !== undefined) out['db.namespace'] = this.namespace;
      if (this.collection !== undefined) out['db.collection.name'] = this.collection;
    }
    out['db.operation.name'] = this.name;
    this.serverAttributes(out);
    if (failure !== undefined) {
      out['error.type'] = failure.type;
      if (failure.code !== undefined) out['db.response.status_code'] = failure.code;
    }
    return out;
  }

  /** One ERROR record in the span's context (ADR-014, MG5); a sensitive command records no text and no message in the stack (MG3). */
  private record(error: unknown, failure: FailureKeys): void {
    const type = errorTypeOf(error);
    const text = this.sensitive ? '' : recordText(error);
    const attributes: Record<string, string> = { 'exception.type': type, 'exception.message': text };
    const stack = framedStack(error, this.sensitive ? type : `${type}: ${text}`);
    if (stack !== undefined) attributes['exception.stacktrace'] = stack;
    attributes['db.system.name'] = SYSTEM;
    attributes['error.type'] = failure.type;
    if (failure.code !== undefined) attributes['db.response.status_code'] = failure.code;
    emitScopedFailureRecord(MONGO_SCOPE, text, attributes, this.context);
  }
}

/** `operation.server.description.address`: the topology address `executeOperation` selected (mongodb 7.x). */
function serverAddressOf(operation: unknown): unknown {
  return read(read(read(operation, 'server'), 'description'), 'address');
}

/** The operation of the current call, when it has not ended (a context copied from an ended call starts its own). */
export function activeOperation(ctx: Context): Operation | undefined {
  const value = ctx.getValue(OPERATION_KEY);
  return value instanceof Operation && !value.done ? value : undefined;
}

/** A new operation, or undefined when the package is not enabled. */
export function newOperation(kind: OperationKind, facts: OperationFacts, client: unknown, base: Context, batch = 0, unsetAbort = false): Operation | undefined {
  const telemetry = activeTelemetry();
  return telemetry === undefined ? undefined : new Operation(kind, facts, client, base, telemetry, batch, unsetAbort);
}
