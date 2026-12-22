/**
 * One span per ioredis command, ended when the application's promise settles
 * (contract design D16, amendment of 2026-12-08).
 *
 * The contrib starts a span in `Redis#sendCommand` and ends it on the first
 * `resolve` or `reject` of the command. That is too early or never when the
 * command goes on or is rejected at once:
 *
 * - ioredis sends a queued command again when the connection is ready, and a
 *   command on a closed connection is rejected before the contrib listens;
 * - a Cluster client follows `MOVED`, `ASK`, `TRYAGAIN` and a lost node itself,
 *   for one command in its own `reject`, for a pipeline after all replies.
 *
 * So the contrib gets a command whose `resolve` and `reject` do nothing and
 * only starts the span; {@link Call} then ends it with the contrib's own
 * functions. The seams: the contrib's `_traceSendCommand`, and ioredis's public
 * `Cluster#sendCommand`, `Pipeline#sendCommand` and `Pipeline#exec`. Without the first the instance is
 * returned as it is and the tests fail.
 */
import { context } from '@opentelemetry/api';
import { reportContained } from '@staffops/otel-helper/internal/contrib';
import type { Instrumentation } from '@opentelemetry/instrumentation';
import { deferringFor, isIgnored, isOwnConnect, settleConnectionSpans, withIgnored } from './connection-spans';
import { extendDefinition, wrapMethod, type Definition } from './definitions';

type Settle = (value: unknown) => unknown;
type SendCommand = (this: unknown, ...args: unknown[]) => unknown;

export interface Command {
  readonly name?: unknown;
  readonly args?: unknown;
  /** A new one when a pipeline is sent again. */
  readonly promise?: unknown;
  resolve?: Settle;
  reject?: Settle;
}

interface Pipeline {
  readonly isCluster?: unknown;
  resolve?: Settle;
  reject?: Settle;
}

const isCommand = (value: unknown): value is Command => typeof value === 'object' && value !== null;
const nothing = (): undefined => undefined;

/** The span of one command. */
class Call {
  ended = false;
  /** The last error of a command in a Cluster pipeline, which may be sent again; the pipeline ends the call. */
  pending: { readonly err: unknown } | undefined;
  private watched: { readonly promise: unknown } | undefined;

  /** `client`: the connection the command was sent on, whose deferred connection spans it decides (SV12, Q16). */
  constructor(private readonly end: Settle, private readonly fail: Settle, private readonly ownWork: boolean, private readonly client?: unknown) {}

  succeed(value: unknown): void {
    this.pending = undefined;
    if (this.ended) return;
    this.ended = true;
    this.end(value);
    if (!this.ownWork) settleConnectionSpans(this.client, false);
  }

  /** `quiet`: another command of the same call has the record. */
  failed(command: Command, err: unknown, quiet = false): void {
    if (this.ended) return;
    this.ended = true;
    // The connection spans first: they started before the command and end before it.
    if (!this.ownWork) settleConnectionSpans(this.client, true);
    withIgnored(quiet || this.ownWork && ignoredByIoredis(command, err), () => this.fail(err));
  }

  /**
   * Listens to `command`, again only when ioredis gave it a new promise (a
   * pipeline that is sent again). For the same promise ioredis may have put its
   * own `reject` around ours, which goes on after some errors (HIMPORT).
   */
  watch(command: Command): void {
    if (this.watched !== undefined && this.watched.promise === command.promise) return;
    this.watched = { promise: command.promise };
    const { resolve, reject } = command;
    command.resolve = (value) => {
      this.succeed(value);
      return resolve?.call(command, value);
    };
    // A Cluster client's reject may try another node: clusterCommand() listens to the command's own.
    if (!clusterCommands.has(command)) {
      command.reject = (err) => {
        if (pipelines.has(command)) this.pending = { err };
        else this.failed(command, err);
        return reject?.call(command, err);
      };
    }
  }
}

const calls = new WeakMap<Command, Call>();
/** Commands a Cluster client sent, outside a pipeline. */
const clusterCommands = new WeakSet<Command>();
/** Commands added to a Cluster pipeline; it may send them later than in `exec` (a script that is loaded first). */
const pipelines = new WeakSet<Command>();
/**
 * The commands of a Cluster pipeline: the application's in the order of the
 * results (one that is sent again is the same object), then the `ASKING`s
 * ioredis adds when it sends it again, which have no result.
 */
const commandsOf = new WeakMap<Pipeline, Set<Command>>();
/** Cluster pipelines whose `resolve` and `reject` the helper listens to. */
const executed = new WeakSet<Pipeline>();

/** Whether the contrib is ending the span of a command whose failure ioredis ignores: no record (`connection-spans.ts`). */
export { isIgnored };

/**
 * Whether ioredis goes on after `err` to a command it sent itself, so a healthy
 * application must not log an error: what it sends to a new connection (the
 * handlers in its `redis/event_handler.js`, `_readyCheck`), and a Cluster
 * client's questions about the topology, which it asks the next node.
 */
export function ignoredByIoredis(command: Command, err: unknown): boolean {
  const text = err instanceof Error ? err.message : '';
  switch (String(command.name).toLowerCase()) {
    case 'client':
    case 'readonly':
    case 'cluster':
    case 'asking':
      return true;
    case 'info':
      return text.includes('NOPERM');
    case 'hello':
      return /NOPROTO|unknown command/i.test(text) || IGNORED_AUTH.test(text);
    case 'auth':
      return IGNORED_AUTH.test(text);
    default:
      return false;
  }
}
const IGNORED_AUTH = /no password is set|without any password configured for the default user|wrong number of arguments for 'auth' command/;
const OWN_WORK = /^(?:client|readonly|cluster|asking|info|hello|auth)$/i;
/** The commands of {@link OWN_WORK} that ioredis sends to a new connection (its handshake and ready check). */
const CONNECTION_WORK = /^(?:client|readonly|info|hello|auth|select)$/i;
/** ioredis's own functions that send them, in the stack of `sendCommand`. Not found (a bundle): a record is written. */
const IOREDIS = String.raw`[^\n]*[\\/]ioredis[\\/]built[\\/]`;
const OWN_CALLER = new RegExp(String.raw`${IOREDIS}redis[\\/]event_handler\.js|\.(?:_readyCheck|readyCheck|getInfoFromNode) \(${IOREDIS}`);
const ASKING_CALLER = new RegExp(String.raw`tryConnection \(${IOREDIS}cluster[\\/]`);
/** Frames read for it: more than V8's default of 10, which a stack through `standard-as-callback` fills. */
const CALLER_FRAMES = 25;

/** Whether ioredis itself sends `command`, not the application: only then its failure can be ignored. */
function isOwnWork(command: Command): boolean {
  const name = String(command.name);
  if (!OWN_WORK.test(name)) return false;
  const limit = Error.stackTraceLimit;
  let stack: unknown;
  try {
    Reflect.set(Error, 'stackTraceLimit', CALLER_FRAMES);
    stack = new Error().stack;
  } catch {
    // The application's Error.prepareStackTrace threw: not known, so a record is written.
  } finally {
    Reflect.set(Error, 'stackTraceLimit', limit);
  }
  // Every command of a Cluster client passes tryConnection: only its ASKING is its own.
  return typeof stack === 'string' && (name.toLowerCase() === 'asking' ? ASKING_CALLER : OWN_CALLER).test(stack);
}

interface TraceSendCommand {
  _traceSendCommand?: (original: SendCommand, moduleVersion: string | undefined) => SendCommand;
  _traceConnection?: (original: SendCommand) => SendCommand;
}

/** Wraps the contrib's patch factory of `Redis#sendCommand` (see the top of this file). */
export function oneSpanPerCommand<I extends Instrumentation>(instrumentation: I): I {
  const target = instrumentation as I & TraceSendCommand;
  const traceSendCommand = target._traceSendCommand;
  if (typeof traceSendCommand !== 'function') return instrumentation;
  target._traceSendCommand = function patchFactory(this: unknown, original, moduleVersion) {
    const startSpan = traceSendCommand.call(target, nothing, moduleVersion);
    return function sendCommand(this: unknown, ...args: unknown[]): unknown {
      const command = args[0];
      if (!isCommand(command) || typeof command.resolve !== 'function' || typeof command.reject !== 'function') return original.apply(this, args);
      let call = calls.get(command);
      if (call === undefined) {
        const { resolve, reject } = command;
        const ownWork = isOwnWork(command);
        command.resolve = nothing;
        command.reject = nothing;
        let end: Settle;
        let fail: Settle;
        try {
          // ioredis's own commands to a new connection: deferred until the next command decides (SV12, Q16).
          // A Cluster client's topology questions and ASKING are not connection work: exported as before.
          if (ownWork && CONNECTION_WORK.test(String(command.name))) deferringFor(this, () => startSpan.apply(this, args));
          else startSpan.apply(this, args);
        } finally {
          // The contrib's functions: they end the span and call the ones above.
          end = command.resolve;
          fail = command.reject;
          command.resolve = resolve;
          command.reject = reject;
        }
        call = new Call(end, fail, ownWork, this);
        calls.set(command, call);
      }
      call.watch(command);
      try {
        return original.apply(this, args);
      } catch (err) {
        call.failed(command, err);
        throw err;
      }
    };
  };
  // The connects ioredis makes itself (constructor, lazy connect, reconnect): deferred (SV12, Q16). An
  // explicit client.connect() of the application keeps its span.
  const traceConnection = target._traceConnection;
  if (typeof traceConnection === 'function') {
    target._traceConnection = function patchConnection(this: unknown, original) {
      const traced = traceConnection.call(target, original);
      return function connect(this: unknown, ...args: unknown[]): unknown {
        return isOwnConnect() ? deferringFor(this, () => traced.apply(this, args)) : traced.apply(this, args);
      };
    };
  }
  return instrumentation;
}

/** `report` in the context of the application's call: ioredis rejects in that of its connection. */
const inCallerContext = (report: (err: unknown) => void): ((err: unknown) => void) => context.bind(context.active(), report);

/** `Cluster#sendCommand`: the command's own `reject` is the result of the call; the client replaces it by one that retries. */
function clusterCommand(withoutSpan: (err: unknown) => void): (original: SendCommand) => SendCommand {
  return (original) =>
    function sendCommand(this: unknown, ...args: unknown[]): unknown {
      const [command] = args;
      if (isCommand(command) && typeof command.reject === 'function' && !pipelines.has(command) && !clusterCommands.has(command)) {
        clusterCommands.add(command);
        const { reject } = command;
        const report = inCallerContext(withoutSpan);
        command.reject = (err) => {
          const call = calls.get(command);
          if (call === undefined) report(err);
          else call.failed(command, err);
          return reject.call(command, err);
        };
      }
      return original.apply(this, args);
    };
}

/** `Pipeline#sendCommand`, which adds a command to the pipeline. */
function clusterPipelineCommand(original: SendCommand): SendCommand {
  return function sendCommand(this: unknown, ...args: unknown[]): unknown {
    const pipeline = this as Pipeline;
    const [command] = args;
    if (pipeline.isCluster === true && isCommand(command)) {
      pipelines.add(command);
      commandsOf.set(pipeline, (commandsOf.get(pipeline) ?? new Set()).add(command));
    }
    return original.apply(this, args);
  };
}

/** The errors of a pipeline's result, `[error, value]` per command. Never throws. */
export function pipelineErrors(result: unknown): readonly unknown[] {
  try {
    return (result as readonly (readonly unknown[])[]).map((entry) => entry[0]);
  } catch (cause) {
    reportContained(RESULT_KEY, cause, '@staffops/otel-helper-redis: the result of an ioredis Cluster pipeline could not be read; its log records may have an earlier error');
    return [];
  }
}
const RESULT_KEY = '@staffops/otel-helper-redis:ioredis-pipeline-result';

/** `Pipeline#exec`, which a Cluster pipeline calls again after a redirect: its commands end when its own promise settles. */
function clusterPipeline(withoutSpan: (err: unknown) => void): (original: SendCommand) => SendCommand {
  return (original) =>
    function exec(this: unknown, ...args: unknown[]): unknown {
      const pipeline = this as Pipeline;
      if (pipeline.isCluster !== true) return original.apply(this, args);
      if (!executed.has(pipeline)) {
        executed.add(pipeline);
        const { resolve, reject } = pipeline;
        const commands = (): Command[] => [...(commandsOf.get(pipeline) ?? [])];
        const report = inCallerContext(withoutSpan);
        pipeline.resolve = (value) => {
          const errors = pipelineErrors(value);
          commands().forEach((command, i) => {
            const call = calls.get(command);
            // Not the last reply: ioredis may have closed the client before it sent the command again.
            if (call?.pending !== undefined) call.failed(command, errors[i] ?? call.pending.err);
          });
          const first = errors.find((err) => err !== undefined && err !== null);
          if (first !== undefined && !commands().some((command) => calls.has(command))) report(first);
          return resolve?.call(pipeline, value);
        };
        // The application gets this one error, also when its commands were sent and redirected before: one record.
        pipeline.reject = (err) => {
          const waiting = commands().filter((command) => calls.get(command)?.pending !== undefined);
          if (waiting.length === 0) report(err);
          waiting.forEach((command, i) => {
            calls.get(command)?.failed(command, err, i > 0);
          });
          return reject?.call(pipeline, err);
        };
      }
      return original.apply(this, args);
    };
}

/** Patches the three public methods; `withoutSpan` gets the error of a call that reached no node. Returns whether ioredis is covered. */
export function settleClusterCalls(definitions: readonly Definition[], withoutSpan: (err: unknown) => void): boolean {
  return extendDefinition(definitions, (name) => name === 'ioredis', (exports) => {
    const redis = (exports[Symbol.toStringTag as unknown as string] === 'Module' ? exports.default : exports) as Record<string, { readonly prototype?: object } | undefined>;
    return [
      wrapMethod(redis.Cluster?.prototype, 'sendCommand', clusterCommand(withoutSpan)),
      wrapMethod(redis.Pipeline?.prototype, 'sendCommand', clusterPipelineCommand),
      wrapMethod(redis.Pipeline?.prototype, 'exec', clusterPipeline(withoutSpan)),
    ];
  });
}
