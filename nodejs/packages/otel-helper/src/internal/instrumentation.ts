/**
 * The core instrumentations (contract R7, R10, D5; Node design
 * D-JS1, D-JS7): `@opentelemetry/instrumentation-http` (node:http/https
 * servers and clients), `-undici` (global `fetch` and undici), `-express`
 * (route and request-handler spans, middleware layers ignored) and `-grpc`
 * (`@grpc/grpc-js` servers and clients).
 *
 * Health checks (contract D5): server spans are dropped by the helper's
 * `HealthCheckSampler`, never by an instrumentation filter — an
 * `ignoreIncomingRequestHook` would drop the request from
 * `http.server.request.duration` too (Go `middleware.go`, Python
 * `instrumentation.py`). The instrumentations only have to start their spans
 * with what the sampler reads: `url.path` at start (instrumentation-http) and
 * the span name `<service>/<method>` (instrumentation-grpc's `grpc.<service>/<method>`,
 * started under the semconv name by the helper since A30), both asserted
 * by tests. Client calls are filtered like Go `NewHTTPTransport` and the Python
 * `excluded_urls`: a request to a health path gets no span and no metric. gRPC
 * client health calls are dropped by the sampler (CLIENT spans of
 * `grpc.health.v1.Health/`); instrumentation-grpc records no RPC metrics, so
 * nothing else is counted (D-JS14, as Python).
 *
 * Excluded besides: the helper's own `/metrics` listener (neither traced nor
 * counted: Go's listener has no otelhttp, Python's is an uninstrumented
 * wsgiref; design D-JS8) and the helper's OTLP/HTTP export requests. The SDK
 * exports under a suppressed-tracing context, so they get no span, but
 * instrumentation-http 0.300 records `http.client.request.duration` even then:
 * without this filter every export would count as a client request (Go's
 * exporters use an uninstrumented client; Python's instrumentation skips the
 * metric too under suppression). gRPC OTLP exports need nothing: grpc-js uses
 * http2 (not instrumented by instrumentation-http) and instrumentation-grpc
 * records no metrics.
 *
 * Lifecycle: the instrumentations are built once per process and kept on the
 * shared runtime; every `setup()` binds them to the helper's forwarding
 * providers (or to a foreign global provider), sets its exclusions and
 * enables them; `shutdown()` disables them (Python uninstruments at shutdown). `setup()` does not build them under `OTEL_SDK_DISABLED=true`
 * (Python: no instrumentation, contract D1 row "OTEL_SDK_DISABLED"); an
 * opt-in factory builds them, disabled, before its own (task A41), and under
 * that variable they are never enabled.
 */
import type * as http from 'node:http';
import type * as https from 'node:https';
import { syncBuiltinESMExports } from 'node:module';
import * as path from 'node:path';
import type { LoggerProvider, MeterProvider, TracerProvider } from '@opentelemetry/api';
import type * as InstrumentationApi from '@opentelemetry/instrumentation';
import type { Instrumentation } from '@opentelemetry/instrumentation';
import type * as Express from '@opentelemetry/instrumentation-express';
import type * as Grpc from '@opentelemetry/instrumentation-grpc';
import type * as Http from '@opentelemetry/instrumentation-http';
import type * as Undici from '@opentelemetry/instrumentation-undici';
import { redactErrorText, report, reportContained, reportOnce, truncateValue } from './diagnostics';
import { debugEnabled } from './diag-logger';
import { isHelperServer } from './metrics-endpoint';
import { getState } from './state';
import type { OtlpPlan } from './otlp';
import { grpcNamingTracerProvider, normalizeHealthPath } from './tracing';
import { exceptionDetailTracerProvider } from './exception-detail';
import { keepTrailers } from './grpc-call';
import { boundPath, boundTracerProvider, closedUrl, REDACTED, REDACTED_QUERY_PARAMS, redactQuery, takeLongQuery } from './url-query';

export { REDACTED_QUERY_PARAMS } from './url-query';

/** `instrumentationName` of instrumentation-http. */
const HTTP_INSTRUMENTATION = '@opentelemetry/instrumentation-http';

/** `instrumentationName` of instrumentation-grpc. */
const GRPC_INSTRUMENTATION = '@opentelemetry/instrumentation-grpc';

/** One OTLP/HTTP export URL, split for comparison with an outgoing request. */
export interface HttpTarget {
  readonly protocol: string;
  /** Lowercase, IPv6 brackets removed. */
  readonly hostname: string;
  /** Always explicit (the scheme default filled in). */
  readonly port: string;
  readonly pathname: string;
}

/** What the client hooks exclude, rebuilt by every `setup()`. */
export interface ClientExclusions {
  /** Normalized health paths (`normalizeHealthPath`). */
  readonly healthPaths: ReadonlySet<string>;
  /** The helper's OTLP/HTTP export URLs. */
  readonly otlpTargets: readonly HttpTarget[];
}

export const NO_EXCLUSIONS: ClientExclusions = Object.freeze({ healthPaths: new Set<string>(), otlpTargets: Object.freeze([]) });

function defaultPort(protocol: string): string {
  return protocol === 'https:' ? '443' : '80';
}

function bare(hostname: string): string {
  const h = hostname.startsWith('[') && hostname.endsWith(']') ? hostname.slice(1, -1) : hostname;
  return h.toLowerCase();
}

function targetOf(url: URL): HttpTarget {
  return { protocol: url.protocol, hostname: bare(url.hostname), port: url.port || defaultPort(url.protocol), pathname: url.pathname };
}

/**
 * The OTLP/HTTP endpoints the helper exports to: every `http/protobuf`
 * signal whose exporter list has `otlp` (`exporting`). gRPC endpoints are
 * left out (see the module comment).
 */
export function otlpTargets(otlp: OtlpPlan, exporting: Readonly<Record<keyof OtlpPlan, boolean>>): HttpTarget[] {
  const out: HttpTarget[] = [];
  for (const signal of ['traces', 'metrics', 'logs'] as const) {
    const endpoint = otlp[signal];
    if (endpoint?.protocol !== 'http/protobuf' || !exporting[signal]) continue;
    try {
      out.push(targetOf(new URL(endpoint.url)));
    } catch {
      // The plan holds validated URLs; an unparseable one is never exported to either.
    }
  }
  return out;
}

/** The exclusions of one setup: its health paths (`[]` = none) and OTLP targets. */
export function clientExclusions(healthPaths: readonly string[], targets: readonly HttpTarget[]): ClientExclusions {
  return Object.freeze({ healthPaths: new Set(healthPaths.map(normalizeHealthPath)), otlpTargets: Object.freeze([...targets]) });
}

/**
 * The path of a request target: origin-form as sent, query and fragment cut;
 * an absolute-form target (a request through a proxy, `path:
 * 'http://target/healthz'`) gives its URL pathname.
 */
function pathOnly(path: string | null | undefined): string {
  const p = path === undefined || path === null || path === '' ? '/' : path;
  if (!p.startsWith('/')) {
    try {
      return new URL(p).pathname;
    } catch {
      // Not a URL: matched as written.
    }
  }
  const cut = p.search(/[?#]/);
  return cut >= 0 ? p.slice(0, cut) : p;
}

/** Whether a request (protocol, host, port, path as sent) goes to one of `targets`. */
function matchesTarget(
  targets: readonly HttpTarget[],
  protocol: string | null | undefined,
  hostname: string,
  port: string | number | null | undefined,
  path: string,
): boolean {
  const host = bare(hostname);
  const pathname = pathOnly(path);
  return targets.some((t) => {
    if (protocol !== undefined && protocol !== null && protocol !== t.protocol) return false;
    const p = port === undefined || port === null || port === '' ? defaultPort(protocol ?? t.protocol) : String(port);
    return t.hostname === host && t.port === p && t.pathname === pathname;
  });
}

/**
 * instrumentation-http `ignoreOutgoingRequestHook`: a request to a health
 * path (D5 normalization: exact, case-insensitive, trailing slash, query and
 * fragment ignored) or to one of the helper's OTLP/HTTP endpoints. Never
 * throws (the instrumentation would report the error through `diag`).
 */
export function ignoreOutgoing(options: http.RequestOptions, exclusions: ClientExclusions): boolean {
  try {
    const path = options.path ?? '/';
    if (exclusions.healthPaths.has(normalizeHealthPath(pathOnly(path)))) return true;
    if (exclusions.otlpTargets.length === 0) return false;
    // `host` may carry no port; `hostname` wins as in node:http.
    const hostname = options.hostname ?? options.host ?? 'localhost';
    return matchesTarget(exclusions.otlpTargets, options.protocol, hostname, options.port, path);
  } catch {
    return false;
  }
}

/** The part of an undici request the hook reads. */
export interface UndiciRequestLike {
  readonly origin: string;
  readonly path: string;
  readonly method?: string;
}

/** The methods instrumentation-undici 0.34 writes as they are, upper-cased (`getRequestMethod`); any other is `_OTHER`. */
const UNDICI_KNOWN_METHODS: ReadonlySet<string> = new Set(['CONNECT', 'OPTIONS', 'HEAD', 'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'TRACE', 'QUERY']);

/** instrumentation-undici `ignoreRequestHook` (`fetch`, undici): same rules as {@link ignoreOutgoing}. */
export function ignoreUndici(request: UndiciRequestLike, exclusions: ClientExclusions): boolean {
  try {
    if (exclusions.healthPaths.has(normalizeHealthPath(pathOnly(request.path)))) return true;
    if (exclusions.otlpTargets.length === 0) return false;
    const origin = new URL(request.origin);
    return matchesTarget(exclusions.otlpTargets, origin.protocol, origin.hostname, origin.port, request.path);
  } catch {
    return false;
  }
}

/**
 * instrumentation-undici `startSpanHook`: the URL attributes it would write
 * unredacted (`url.full` with userinfo and every query value, `url.query`
 * with its leading `?`), rewritten as instrumentation-http writes them for
 * `node:http` clients — userinfo `REDACTED:REDACTED`, the values of
 * {@link REDACTED_QUERY_PARAMS} `REDACTED` (names matched case-sensitively,
 * as upstream), and no `url.query` (instrumentation-http writes it on server
 * spans only). The query
 * in `url.full` is kept as written unless a name is redacted (`node:http`
 * re-serializes it): intentional, nothing is rewritten that need not be.
 * The query is bounded (`url-query.ts`). `http.request.method_original`,
 * which instrumentation-undici 0.34 writes on every span (`undici.cjs:103`), is
 * dropped when it equals `http.request.method` (semconv: only when it differs).
 * The hook's attributes override the instrumentation's. Never throws (an empty
 * result keeps upstream's).
 */
export function undiciUrlAttributes(request: UndiciRequestLike): Record<string, string | undefined> {
  try {
    const url = new URL(request.path, request.origin);
    const query = url.search === '' ? undefined : redactQuery(url.search.slice(1));
    const auth = url.username !== '' || url.password !== '' ? `${REDACTED}:${REDACTED}@` : '';
    const full = `${url.protocol}//${auth}${url.host}${boundPath(url.pathname)}${query === undefined ? '' : `?${query}`}`;
    // No url.query on client spans: instrumentation-http sets it only on
    // incoming requests (utils.cjs:387-390) and Go writes none.
    const out: Record<string, string | undefined> = { 'url.full': full, 'url.query': undefined };
    if (typeof request.method === 'string' && UNDICI_KNOWN_METHODS.has(request.method)) out['http.request.method_original'] = undefined;
    return out;
  } catch (err) {
    // Fail closed (coordinator decision 2026-12-09, task A70): no part of the query, no userinfo.
    reportContained('undici-url', err, 'the URL of a fetch/undici span could not be redacted: its query is recorded as REDACTED');
    let full = REDACTED;
    try {
      full = closedUrl(`${request.origin}${request.path}`);
    } catch {
      // origin or path cannot even be read: the whole value
    }
    return { 'url.full': full, 'url.query': undefined };
  }
}

/** The part of an incoming request the hook reads. */
export interface IncomingLike {
  /** A `net.Socket` accepted by a server carries that server as `socket.server`. */
  readonly socket?: object | null | undefined;
}

/**
 * instrumentation-http `ignoreIncomingRequestHook`: only requests to the
 * helper's own `/metrics` listener (no span, no metric). Health requests are
 * NOT ignored here: they stay counted and the sampler drops their spans.
 */
export function ignoreIncoming(request: IncomingLike): boolean {
  try {
    const socket = request.socket as { readonly server?: unknown } | null | undefined;
    return isHelperServer(socket?.server);
  } catch {
    return false;
  }
}

/** The instrumentations of one process, re-bound by every setup. */
export interface HelperInstrumentations {
  readonly instrumentations: readonly Instrumentation[];
  /** Current client exclusions (read by the hooks on every request). */
  exclusions: ClientExclusions;
  /** Whether the first enable already re-required the packages loaded before it. */
  preloadChecked: boolean;
}

/** Third-party packages the core instrumentations patch through require-in-the-middle. */
export const INSTRUMENTED_PACKAGES: readonly string[] = Object.freeze(['express', '@grpc/grpc-js']);

// Loaded on the first build only (the first instrumenting setup(), or an opt-in factory's first call since A41): `require('@staffops/otel-helper')` stays light.
/* eslint-disable @typescript-eslint/no-require-imports */
const httpModule = (): typeof Http => require('@opentelemetry/instrumentation-http') as typeof Http;
const undiciModule = (): typeof Undici => require('@opentelemetry/instrumentation-undici') as typeof Undici;
const expressModule = (): typeof Express => require('@opentelemetry/instrumentation-express') as typeof Express;
const grpcModule = (): typeof Grpc => require('@opentelemetry/instrumentation-grpc') as typeof Grpc;
/* eslint-enable @typescript-eslint/no-require-imports */

/**
 * Builds the four core instrumentations with hooks reading
 * `holder.exclusions`, then disables them until {@link enableInstrumentations}.
 * Not `enabled: false` in their config: instrumentation-undici checks
 * `config.enabled` on every request and would ignore them all.
 */
export function createInstrumentations(): HelperInstrumentations {
  const holder: { instrumentations: Instrumentation[]; exclusions: ClientExclusions; preloadChecked: boolean } = {
    instrumentations: [],
    exclusions: NO_EXCLUSIONS,
    preloadChecked: false,
  };
  const { HttpInstrumentation } = httpModule();
  const { UndiciInstrumentation } = undiciModule();
  const { ExpressInstrumentation, ExpressLayerType } = expressModule();
  const { GrpcInstrumentation } = grpcModule();
  const factories: (() => Instrumentation)[] = [
    () =>
      new HttpInstrumentation({
        ignoreIncomingRequestHook: (req) => ignoreIncoming(req),
        ignoreOutgoingRequestHook: (options) => ignoreOutgoing(options, holder.exclusions),
        // The helper's list, upstream's default plus three names (A30); copies, as upstream mutates nothing but takes `string[]`.
        redactedQueryParams: [...REDACTED_QUERY_PARAMS],
        redactedQueryParamsServer: [...REDACTED_QUERY_PARAMS],
        // No attributes of their own: a long query is taken off the URL until the span starts (A69).
        startIncomingSpanHook: (req) => {
          takeLongQuery(req as { url?: string }, 'url');
          return {};
        },
        startOutgoingSpanHook: (options) => {
          takeLongQuery(options, 'path');
          return {};
        },
      }),
    () =>
      new UndiciInstrumentation({
        ignoreRequestHook: (req) => ignoreUndici(req, holder.exclusions),
        // Overrides url.full and drops url.query (an attribute set to undefined is dropped by the SDK).
        startSpanHook: (req) => undiciUrlAttributes(req),
      }),
    // Middleware and router layers would add one span per `app.use()` / router
    // to every request (router spans have no duration of their own); the
    // request-handler spans stay.
    () => new ExpressInstrumentation({ ignoreLayersType: [ExpressLayerType.MIDDLEWARE, ExpressLayerType.ROUTER] }),
    () => keepTrailers(new GrpcInstrumentation()),
  ];
  try {
    for (const make of factories) {
      // Disabled right away: InstrumentationBase's constructor calls enable()
      // when `config.enabled` is not false (the default), patching nothing yet
      // but registering the require/import hooks. Not `enabled: false`:
      // instrumentation-undici reads `config.enabled` on every request.
      // An upstream assumption (@opentelemetry/instrumentation 0.300,
      // `platform/node/instrumentation.cjs:24-30`): if a release stops
      // enabling in the constructor, `disable()` here is a no-op and
      // `enableInstrumentations` still enables — re-check on SDK bumps (B13).
      const instrumentation = make();
      holder.instrumentations.push(instrumentation);
      instrumentation.disable();
    }
  } catch (err) {
    // The require/import hooks the built ones registered stay registered
    // (upstream has no way to remove them) but are inert: disabled, nothing
    // patches; the next setup builds a new set (setup.ts instrumentationsOf).
    disableInstrumentations(holder);
    throw err;
  }
  return holder;
}

/**
 * The main entries of every copy of `name` with a file in `require.cache`,
 * found by their `/node_modules/<name>/` directory. A copy loaded only
 * through a deep path (`require('express/lib/express.js')`) counts too: its
 * main entry is returned when it resolves, so requiring it loads the package
 * through the hook (the deep module is the same cached object).
 */
function cachedEntries(name: string): string[] {
  const marker = `${path.sep}node_modules${path.sep}${name.split('/').join(path.sep)}${path.sep}`;
  const dirs = new Set<string>();
  for (const file of Object.keys(require.cache)) {
    const at = file.lastIndexOf(marker);
    if (at >= 0) dirs.add(file.slice(0, at + marker.length - 1));
  }
  const entries: string[] = [];
  for (const dir of dirs) {
    try {
      entries.push(require.resolve(dir));
    } catch {
      // A directory without a resolvable main entry was never required as the package.
    }
  }
  return entries;
}

/**
 * Whether a cached entry was loaded by the ESM loader (an `import` of a CJS
 * package): Node creates that `Module` without a parent, while a CJS
 * `require()` records the requiring module (checked on Node 24, 2026-11-02).
 */
function loadedThroughEsm(entry: string): boolean {
  const cached = require.cache[entry] as { readonly parent?: unknown } | undefined;
  return cached !== undefined && cached.parent === undefined;
}

/** The {@link INSTRUMENTED_PACKAGES} in `require.cache` now (taken when `setup()` starts). */
export function loadedPackages(): ReadonlySet<string> {
  return new Set(INSTRUMENTED_PACKAGES.filter((name) => cachedEntries(name).length > 0));
}

/**
 * Sets the exclusions and enables every instrumentation: the modules already
 * known to it are patched, later loads by the require/import hooks.
 *
 * Packages loaded before the first enable are unknown to require-in-the-middle
 * (it patches on `require`), so the first enable requires each instrumented
 * package's cached main entry again by path — that patches its prototypes in
 * place, so the app's copy is instrumented — and reports once per package
 * that was loaded before `setup()` started (`loadedBeforeSetup`; the gRPC
 * exporters load grpc-js inside `setup()`):
 * objects the app built before `setup()` (an express app, a gRPC client or
 * server) may keep unpatched references. `node:http` and `node:https` are
 * required again on every enable for the same reason, and
 * `module.syncBuiltinESMExports()` makes ESM named imports
 * (`import { request } from 'node:http'`) see the patched functions. A
 * module the re-require cannot patch (cached by the shared hook before the
 * core instrumentations existed, task A41) is reported as not instrumented
 * instead, once per process.
 */
export function enableInstrumentations(holder: HelperInstrumentations, exclusions: ClientExclusions, loadedBeforeSetup: ReadonlySet<string>): void {
  holder.exclusions = exclusions;
  for (const instrumentation of holder.instrumentations) instrumentation.enable();
  const first = !holder.preloadChecked;
  if (!holder.preloadChecked) {
    holder.preloadChecked = true;
    const mode = getState()?.hooks;
    const esmHooks = mode === 'sync' || mode === 'async';
    for (const name of INSTRUMENTED_PACKAGES) {
      const entries = cachedEntries(name);
      if (entries.length === 0) continue;
      // eslint-disable-next-line @typescript-eslint/no-require-imports -- re-require so the require hook patches it
      for (const entry of entries) require(entry);
      // Never seen by its instrumentation (task A41): reported as not
      // instrumented, not with the "loaded before setup()" line below.
      if (neverSeen(holder, name)) {
        reportUnpatched(name);
        continue;
      }
      // The gRPC exporters load grpc-js inside setup(): re-required, not reported.
      if (!loadedBeforeSetup.has(name)) continue;
      // Imported through ESM with the loader hooks installed: import-in-the-middle
      // already handed it to the instrumentation; only CJS cache hits are reported.
      if (esmHooks && entries.every(loadedThroughEsm)) continue;
      reportOnce(
        `preloaded:${name}`,
        `${name} was loaded before setup(); apps, routers and clients created before setup() may lack spans or have an incomplete http.route — start the process with --import @staffops/otel-helper/register (or a preload that imports @staffops/otel-helper/hooks and calls setup()) so setup() runs before the app loads`,
        { module: name },
      );
    }
  }
  /* eslint-disable @typescript-eslint/no-require-imports */
  const nodeHttp = require('node:http') as typeof http;
  const nodeHttps = require('node:https') as typeof https;
  /* eslint-enable @typescript-eslint/no-require-imports */
  syncBuiltinESMExports();
  if (first) reportUnpatchedBuiltins(holder, { 'node:http': nodeHttp, 'node:https': nodeHttps });
}

/** What a module left unpatched loses, in its report (task A41). */
const UNPATCHED_LOSS: Readonly<Record<string, string>> = Object.freeze({
  'node:http': 'HTTP servers and clients get no spans',
  'node:https': 'HTTPS servers and clients get no spans',
  express: 'its routes get no request-handler spans and no http.route',
  '@grpc/grpc-js': 'gRPC servers and clients get no spans',
});

/**
 * Reports, once per process, a module the core instrumentations never
 * patched because it was loaded through the shared require-in-the-middle hook
 * after another instrumentation was built and before the helper's own were
 * (tasks A39, A41): the hook caches it, so no re-require reaches them. Since
 * A41 an opt-in factory builds the helper's first, so the cause left is an
 * instrumentation the app builds itself.
 */
function reportUnpatched(module: string): void {
  reportOnce(
    `unpatched:${module}`,
    `${module} is not instrumented: it was loaded after another instrumentation was built and before the helper's own, so ${UNPATCHED_LOSS[module] ?? 'it gets no spans'} — require @staffops/otel-helper first and build your own instrumentations inside the setup() call (setup({ instrumentations: [new MyInstrumentation()] })), before the app loads`,
    { module },
  );
}

/** The part of `InstrumentationBase` {@link neverSeen} reads: its module definitions (protected upstream). */
interface ModuleDefinitionsHolder {
  readonly _modules?: unknown;
  readonly isEnabled?: () => boolean;
}

/** One upstream module definition, as {@link neverSeen} reads it. */
interface ModuleDefinitionLike {
  readonly name?: unknown;
}

/**
 * Whether the enabled core instrumentation of package `name` never saw it,
 * though it is in `require.cache` and was just required again: its module
 * definition has no own `moduleVersion`. upstream's `_onRequire` assigns it
 * for every copy the hook hands over — supported version or not, `undefined`
 * for a copy whose `package.json` has no version — and the definition class
 * declares no such field (`@opentelemetry/instrumentation` 0.300,
 * `dist/platform/node/instrumentation.cjs:105-106`,
 * `instrumentationNodeModuleDefinition.cjs`; ESM imports through the loader
 * hooks too), so a missing property means the require-in-the-middle cache
 * answered — the A41 cause — and not an unsupported version (left
 * unreported, as before). Reads the protected `_modules` (re-check on SDK
 * bumps, release skill): when no enabled core instrumentation exposes it as
 * an array, the detection is unavailable, said once at debug level, and
 * nothing is reported. Of several copies, one seen counts as seen (one copy
 * per package).
 *
 * @internal exported for tests
 */
export function neverSeen(holder: { readonly instrumentations: readonly Instrumentation[] }, name: string): boolean {
  try {
    let detectable = false;
    for (const instrumentation of holder.instrumentations) {
      const base = instrumentation as unknown as ModuleDefinitionsHolder;
      if (base.isEnabled?.() !== true) continue;
      const modules = base._modules;
      if (!Array.isArray(modules)) continue;
      detectable = true;
      const definitions = (modules as readonly ModuleDefinitionLike[]).filter((d) => d.name === name);
      if (definitions.length > 0) return definitions.every((d) => !Object.hasOwn(d, 'moduleVersion'));
    }
    if (!detectable && debugEnabled()) {
      reportOnce(
        'unpatched-detection-unavailable',
        'unpatched-module detection unavailable: no enabled core instrumentation exposes its module definitions (_modules), so express or @grpc/grpc-js left unpatched by the shared require hook would not be reported',
        undefined,
        { origin: 'helper', level: 'debug' },
      );
    }
  } catch (err) {
    // A diagnostic only, but its loss is reported (task A70).
    reportContained('unpatched-detection', err, 'unpatched-module detection failed: express or @grpc/grpc-js left unpatched would not be reported');
  }
  return false;
}

/**
 * Tasks A39, A41 (principle 8: failures are loud): after the first enable,
 * an enabled instrumentation-http whose `node:http` or `node:https` is still
 * unpatched. The shared require-in-the-middle hook caches every module it
 * processes, so a builtin loaded through it before the core instrumentations
 * were built never reaches instrumentation-http and the re-require above gets
 * the cached exports. Each reported once per process; never throws.
 */
function reportUnpatchedBuiltins(holder: HelperInstrumentations, modules: Readonly<Record<string, { readonly request: unknown }>>): void {
  try {
    const httpInstrumentation = holder.instrumentations.find((i) => i.instrumentationName === HTTP_INSTRUMENTATION);
    // `isEnabled()` is on InstrumentationBase, not on the Instrumentation interface.
    if ((httpInstrumentation as { isEnabled?: () => boolean } | undefined)?.isEnabled?.() !== true) return;
    // eslint-disable-next-line @typescript-eslint/no-require-imports -- loaded with the instrumentations
    const { isWrapped } = require('@opentelemetry/instrumentation') as typeof InstrumentationApi;
    for (const [module, exports] of Object.entries(modules)) {
      if (!isWrapped(exports.request)) reportUnpatched(module);
    }
  } catch (err) {
    // A diagnostic only, but its loss is reported (task A70).
    reportContained('unpatched-builtins', err, 'unpatched-module detection failed: node:http or node:https left unpatched would not be reported');
  }
}

/**
 * Binds every instrumentation to these providers (after they are built and
 * registered): the helper's forwarding providers, whose delegates every
 * setup swaps, or a foreign global provider. Explicit providers,
 * not the API proxies: the API has no proxy meter, and a proxy tracer keeps
 * the first delegate it resolved.
 */
export function bindProviders(holder: HelperInstrumentations, tracerProvider: TracerProvider, meterProvider: MeterProvider): void {
  for (const instrumentation of holder.instrumentations) {
    // HTTP, gRPC and express spans keep exception.type only; server spans write a correlated record (A37).
    // gRPC spans also get the semconv v1.45 RPC keys there (SM5).
    const name = instrumentation.instrumentationName;
    const detail = exceptionDetailTracerProvider(tracerProvider, name);
    // instrumentation-grpc starts its spans under the semconv name (A30); instrumentation-http with a bounded query (A69).
    instrumentation.setTracerProvider(name === GRPC_INSTRUMENTATION ? grpcNamingTracerProvider(detail) : name === HTTP_INSTRUMENTATION ? boundTracerProvider(detail) : detail);
    instrumentation.setMeterProvider(meterProvider);
  }
}

/**
 * Disables every instrumentation (unpatches the modules, ESM named imports of
 * the builtins included); `enable()` on the next setup patches them again.
 */
export function disableInstrumentations(holder: HelperInstrumentations | undefined): void {
  if (holder === undefined) return;
  for (const instrumentation of holder.instrumentations) {
    try {
      instrumentation.disable();
    } catch {
      // An unpatch failure leaves a patched module bound to a shut-down provider: harmless.
    }
  }
  syncBuiltinESMExports();
}

/** The providers an opt-in instrumentation is bound to (the same choice as the core ones). */
export interface OptInProviders {
  readonly tracerProvider: TracerProvider;
  readonly meterProvider: MeterProvider;
  readonly loggerProvider: LoggerProvider;
}

/**
 * Binds and enables the opt-in instrumentations of `setup({ instrumentations })`:
 * the same providers as the core ones, then `enable()`. One that
 * throws is reported, disabled again and left out (R8: telemetry failures
 * never fail `setup()`); the others carry on. Returns the enabled ones.
 */
export function enableOptIn(list: readonly Instrumentation[], providers: OptInProviders): Instrumentation[] {
  const enabled: Instrumentation[] = [];
  for (const instrumentation of list) {
    try {
      instrumentation.setTracerProvider(providers.tracerProvider);
      instrumentation.setMeterProvider(providers.meterProvider);
      instrumentation.setLoggerProvider?.(providers.loggerProvider);
      instrumentation.enable();
      enabled.push(instrumentation);
    } catch (err) {
      disableOptIn([instrumentation]);
      report('an opt-in instrumentation could not be enabled; its library is not instrumented', {
        instrumentation: truncateValue(instrumentation.instrumentationName),
        error: redactErrorText(err instanceof Error ? err.message : String(err)),
      });
    }
  }
  return enabled;
}

/** Disables opt-in instrumentations, ignoring their errors (an unpatch failure is harmless, as for the core ones). */
export function disableOptIn(list: Iterable<Instrumentation>): void {
  for (const instrumentation of list) {
    try {
      instrumentation.disable();
    } catch {
      // Left patched and bound to a shut-down provider: harmless.
    }
  }
}
