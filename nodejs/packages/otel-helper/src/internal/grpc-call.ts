/**
 * The RPC keys of instrumentation-grpc's spans (semantic conventions v1.45;
 * specs/semconv-v1.45 SV2, SV-D3, task SM5), the response trailers the
 * instrumentation drops, and a handler that throws, which it does not see
 * (contract task A68).
 *
 * instrumentation-grpc 0.300 (0.302 too) writes the keys of an old convention:
 * the integer `rpc.grpc.status_code`, `rpc.system`, `rpc.service` and the bare
 * method in `rpc.method`. The spans of the helper's instrumentation also carry
 * `rpc.system.name=grpc` and, at their end, `rpc.status_code`, the canonical
 * name of the status (`OK`, `NOT_FOUND`). The `rpc` mode of
 * `OTEL_SEMCONV_STABILITY_OPT_IN` decides about the older keys: kept by
 * default; with `rpc` gone, and `rpc.method` fully qualified; with `rpc/dup`
 * kept, `rpc.method` fully qualified. The keys are rewritten on their way to
 * the span, so nothing has to be deleted from it, and only on the spans of
 * this instrumentation, never on an application's own RPC span.
 *
 * @internal
 */
import { trace, type Attributes } from '@opentelemetry/api';
import { reportOnce } from './diagnostics';
import type { OptInMode } from './semconv';
import { ATTR_GRPC_CODE, ATTR_RPC_SYSTEM, ATTR_RPC_SYSTEM_NAME, grpcStatusName } from './tracing';

/** instrumentation-grpc's message attribute: the peer's or the handler's error text, never written (ADR-014). */
export const GRPC_ERROR_MESSAGE = 'grpc.error_message';
export const GRPC_ERROR_NAME = 'grpc.error_name';

/** The keys the `rpc` mode leaves out. */
const OLDER_KEYS = [ATTR_RPC_SYSTEM, 'rpc.service', ATTR_GRPC_CODE] as const;

/**
 * How one gRPC call ended. For a unary or client-streaming handler: what it
 * gave its callback ({@link keepTrailers}). Otherwise what instrumentation-grpc
 * writes on the span, which the application can write too.
 */
export class GrpcCall {
  /** `rpc.grpc.status_code` as written: grpc-js accepts any value as an error's `code`. */
  private code: unknown;
  /** The call ended with an error object, with or without a code. */
  private failed = false;
  /** The handler's callback was called: the span's attributes no longer say anything about the status. */
  private answered = false;
  /** Ends the span of a server call whose handler threw; set with the span's rules (`exception-detail.ts`). */
  threw?: (error: unknown) => void;

  constructor(
    private readonly server: boolean,
    private readonly mode: OptInMode,
  ) {}

  /**
   * Notes what `attributes` say about the status and returns them with the keys
   * of this mode. `start`: span-start attributes, where a code is a placeholder.
   */
  map(attributes: Attributes, start = false): Attributes {
    if (!start && !this.answered) this.note(attributes);
    const starts = attributes[ATTR_RPC_SYSTEM] === 'grpc';
    if (!starts && this.mode !== 'current') return attributes;
    const out: Attributes = { ...attributes };
    if (starts) {
      out[ATTR_RPC_SYSTEM_NAME] = 'grpc';
      const { 'rpc.service': service, 'rpc.method': method } = attributes;
      if (this.mode !== 'default' && typeof service === 'string' && service !== '' && typeof method === 'string') out['rpc.method'] = `${service}/${method}`;
    }
    if (this.mode === 'current') {
      for (const key of OLDER_KEYS) Reflect.deleteProperty(out, key);
    }
    return out;
  }

  private note(attributes: Attributes): void {
    const coded = ATTR_GRPC_CODE in attributes;
    // Present on every failure, also when the error has no name or message.
    const errored = GRPC_ERROR_NAME in attributes || GRPC_ERROR_MESSAGE in attributes;
    // A stream error writes both in one batch: its code counts also when it has none.
    if (coded && (errored || attributes[ATTR_GRPC_CODE] !== undefined)) this.code = attributes[ATTR_GRPC_CODE];
    if (errored) this.failed = true;
    // The instrumentation's success write: code 0 alone.
    else if (attributes[ATTR_GRPC_CODE] === 0) this.failed = false;
  }

  /** The handler called back with `error`: grpc-js and the instrumentation take any truthy value for a failure. */
  answer(error: unknown): void {
    this.failed = Boolean(error);
    this.code = this.failed ? (error as { code?: unknown }).code : 0;
    this.answered = true;
  }

  /**
   * `rpc.status_code`. On a server, what grpc-js sends for the handler's
   * outcome: an error whose `code` is not an integer is `UNKNOWN`
   * (`serverErrorToStatus`), and so is one with code 0. The client can have
   * seen another status (a deadline, a cancel, a response that does not
   * serialize: HOW-TO section 3). On a client, the status received; a local
   * failure without a code has none (`undefined`).
   */
  status(): string | undefined {
    if (this.server && this.failed && (this.code === 0 || !Number.isInteger(this.code))) return 'UNKNOWN';
    return grpcStatusName(this.code);
  }
}

/** The call of a span of the helper's instrumentation. */
export const CALLS = new WeakMap<object, GrpcCall>();

type Respond = (error: unknown, value?: unknown, ...rest: unknown[]) => unknown;
type Handler = (this: unknown, call: object, callback: Respond) => unknown;
type Register = (this: unknown, name: string, handler: Handler, serialize: unknown, deserialize: unknown, type: string) => boolean;

/** The handler shapes that answer through a callback. */
const CALLBACK_TYPES: ReadonlySet<string> = new Set(['unary', 'clientStream', 'client_stream']);

/** The {@link GrpcCall} of the helper's span a handler runs in. */
function activeCall(): GrpcCall | undefined {
  // The instrumentation runs the handler in the context of its span.
  const span = trace.getActiveSpan();
  return span === undefined ? undefined : CALLS.get(span);
}

/**
 * `handler`, whose synchronous exception ends the span of the call:
 * grpc-js answers `UNKNOWN` and the instrumentation never ends it. The exception
 * goes on to grpc-js as it is.
 */
function endingOnThrow(handler: Handler): Handler {
  return function endingOnThrow(this: unknown, call, callback) {
    const grpcCall = activeCall();
    try {
      return handler.call(this, call, callback);
    } catch (err) {
      grpcCall?.threw?.(err);
      throw err;
    }
  };
}

/**
 * Keeps the trailers of unary and client-streaming handlers.
 * instrumentation-grpc replaces the handler's `callback(err, value, trailer,
 * flags)` and calls the real one with the first two arguments only, so the
 * trailing metadata (rich error details, for example) never reached the
 * client. Wraps the instance's private patch factory `_patchServer`: the
 * handler's other arguments are remembered by call and handed to grpc-js, and
 * the {@link GrpcCall} of the span is told the handler's answer, or that it
 * threw ({@link endingOnThrow}, every handler shape).
 * A registration grpc-js refuses (the method exists) leaves the existing
 * handler as it was: upstream would wrap it a second time.
 * Without that method (a later release) nothing changes and one line says so.
 */
export function keepTrailers<I extends object>(instrumentation: I): I {
  const target = instrumentation as I & { _patchServer?: (this: unknown) => (register: Register) => Register };
  const patchServer = target._patchServer;
  if (typeof patchServer !== 'function') {
    reportOnce(
      'grpc:trailers',
      '@opentelemetry/instrumentation-grpc has no _patchServer; trailing metadata that unary and client-streaming gRPC handlers pass to their callback may not reach the client, and a gRPC handler that throws gives no SERVER span',
    );
    return instrumentation;
  }
  target._patchServer = function patchServerKeepingTrailers(this: unknown) {
    const patch = patchServer.call(this);
    return (original) => {
      const rest = new WeakMap<object, readonly unknown[]>();
      const traced = patch(function register(this: unknown, name, handler, serialize, deserialize, type) {
        const remembering: Handler = function remembering(this: unknown, call, callback) {
          const grpcCall = activeCall();
          return handler.call(this, call, (error, value, ...more) => {
            rest.set(call, more);
            try {
              grpcCall?.answer(error);
            } catch {
              // An error whose `code` throws: the status comes from what the instrumentation writes.
            }
            return callback(error, value, ...more);
          });
        };
        return original.call(this, name, endingOnThrow(CALLBACK_TYPES.has(type) ? remembering : handler), serialize, deserialize, type);
      });
      return function register(this: unknown, name, handler, serialize, deserialize, type) {
        const { handlers } = this as { handlers?: Map<string, { func: Handler }> };
        const before = handlers?.get(name)?.func;
        const registered = traced.call(this, name, handler, serialize, deserialize, type);
        const entry = handlers?.get(name);
        if (!registered && entry !== undefined && before !== undefined) entry.func = before;
        if (!registered || entry === undefined || !CALLBACK_TYPES.has(type)) return registered;
        const { func } = entry;
        entry.func = function restoring(this: unknown, call, callback) {
          return func.call(this, call, (error, value) => callback(error, value, ...(rest.get(call) ?? [])));
        };
        return registered;
      };
    };
  };
  return instrumentation;
}
