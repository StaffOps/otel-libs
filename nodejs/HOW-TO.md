# HOW-TO: Using @staffops/otel-helper (Node.js)

Practical guide for Node.js developers instrumenting a service with
`@staffops/otel-helper` 0.3. The variable reference is in
[README.md](README.md#environment-variables); runnable examples are in
[example/](example/README.md).

Prerequisites: Node.js 22.15.0+, the helper installed at an exact version (release candidate
`0.3.0-rc.2`, dist-tag `next`: see [README, Installation](README.md#installation)), and an OpenTelemetry
Collector reachable over OTLP (or none, for the Prometheus fallback).

- [1. Getting started](#1-getting-started)
- [2. HTTP servers, express and outbound HTTP](#2-http-servers-express-and-outbound-http)
- [3. gRPC](#3-grpc)
- [4. Workers and background jobs](#4-workers-and-background-jobs)
- [5. Logs](#5-logs)
- [6. Custom signals: spans, metrics, logs](#6-custom-signals-spans-metrics-logs)
- [7. Sampling](#7-sampling)
- [8. Debug mode](#8-debug-mode)
- [9. Opt-in instrumentation packages](#9-opt-in-instrumentation-packages)
- [10. Metrics without a Collector (Prometheus `/metrics`)](#10-metrics-without-a-collector-prometheus-metrics)
- [11. OTLP endpoint, protocol, TLS and exporter options](#11-otlp-endpoint-protocol-tls-and-exporter-options)
- [12. `SetupOptions` and `Resolved` reference](#12-setupoptions-and-resolved-reference)
- [13. Lifecycle: setup, shutdown, SIGTERM, cluster, worker threads](#13-lifecycle-setup-shutdown-sigterm-cluster-worker-threads)
- [14. Validation and diagnostics](#14-validation-and-diagnostics)
- [15. Testing your app](#15-testing-your-app)
- [16. Application span failures (`withSpan`, `recordFailure`)](#16-application-span-failures-withspan-recordfailure)
- [Troubleshooting](#troubleshooting)
- [FAQ](#faq)

---

## 1. Getting started

The helper patches libraries **as they load**, so it must run before your app
loads `express`, `@grpc/grpc-js` or the libraries of the opt-in packages. Pick
one of three ways.

**A. Preload from the environment** (no code change):

```bash
export OTEL_SERVICE_NAME=orders-api
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=DEV
export OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317

node --import @staffops/otel-helper/register server.mjs
```

`@staffops/otel-helper/register` installs the module hooks (ES modules and
CommonJS), then calls `setup()` with no options. `--import` and `--require`
both work for ES module and CommonJS apps (checked on Node 24 with an express
ES module app: route-named spans either way). Both also run in every
file-based worker thread; only `--require` runs in an `eval` worker
([§13](#worker-threads)). A failed `setup()` from `/register` is
reported on stderr, never thrown: a preload must not crash the app.

**B. CommonJS: `setup()` first in the entry file:**

```js
// server.js
const { setup } = require('@staffops/otel-helper');

setup(); // before anything it instruments is required

const express = require('express');
const routes = require('./routes'); // routers built after setup(): full http.route
```

**C. ES modules or code options: a preload file of your own.** `import`
statements are hoisted, so a `setup()` call in an ES module entry runs after
every import of that file — too late for `express`. Put it in a preload:

```js
// otel.mjs
import '@staffops/otel-helper/hooks';           // first: the module hooks
import { isMainThread } from 'node:worker_threads';
import { setup } from '@staffops/otel-helper';
import { sqlInstrumentation } from '@staffops/otel-helper-sql';

// A preload also runs in every worker thread: set up the main thread only.
if (isMainThread) setup({ serviceName: 'orders-api', instrumentations: [sqlInstrumentation()] });
```

```bash
node --import ./otel.mjs server.mjs
```

What runs before `setup()` matters:

- **Modules loaded before `setup()`** — the helper re-patches `express` and
  `@grpc/grpc-js` it finds in `require.cache` and reports
  `<module> was loaded before setup(); …`, but apps, routers and clients built
  before it may lack spans or have an incomplete `http.route`
  ([§2](#routes-modules-after-setup)).
- **An instrumentation built before the helper's** — one you construct
  yourself before `require('@staffops/otel-helper')` (or between it and
  `setup()` while loading modules) leaves `node:http`, express or
  `@grpc/grpc-js` loaded in that window uninstrumented, reported as
  `<module> is not instrumented: …` ([§9](#9-opt-in-instrumentation-packages)).
  The opt-in factories are safe anywhere before `setup()`.
- **An ES module process without the hooks** — `setup()` warns once:
  `setup() runs in an ES module process without the module hooks; packages imported after setup() (…) are not instrumented`.
  The check recognizes an ES module entry by `--input-type=module`, an
  `.mjs`/`.mts` file, or a `.js`/`.ts`/extensionless file in a
  `"type": "module"` package. A `.js` file that Node runs as ESM only by
  **syntax detection** (no `type` field), or a CommonJS entry that `import()`s
  ES modules later, gets no warning — use `--import` anyway.
- **Meters obtained before the first `setup()`** are permanent no-ops (the
  metrics API has no proxy): create instruments after `setup()`. Tracers and
  OpenTelemetry Logs API loggers obtained earlier join the helper once it is
  installed.

Call `setup()` once per process, at startup. In a `cluster` or pm2 app, call
it in every worker ([§13](#cluster-and-pm2)).

---

## 2. HTTP servers, express and outbound HTTP

`setup()` instruments `node:http`/`node:https` servers and clients, `fetch`
(undici) and express. Nothing to wrap:

```js
const { setup } = require('@staffops/otel-helper');
setup();

const express = require('express');
const app = express();
app.get('/orders/:id', (req, res) => res.json({ id: req.params.id }));
app.listen(8000);
```

An express request gives one SERVER span named `GET /orders/:id` and one
INTERNAL `request handler - /orders/:id` span per matched handler.

### Routes modules after `setup()`

express wires its route layers when a router is built. A router or app
created **before** `setup()` gets a truncated `http.route` (`GET /api` for
`/api/orders/:id`) or none, and may miss request-handler spans. Require the
modules that build apps and routers (and gRPC services and clients) after
`setup()`, or use a preload (§1 A or C).

### What is and is not instrumented

- `http.route` exists only with express. A plain `node:http` server has no
  route: its span is named `GET` and its `http.server.request.duration` point
  has no `http.route`.
- **`node:http2` servers and clients (h2c included) are not instrumented**:
  there is no official OpenTelemetry HTTP/2 instrumentation. Go `otelhttp` and
  Python ASGI see HTTP/2 requests; in Node.js, serve HTTP/2 behind a proxy that
  speaks HTTP/1.1 to the app, or add spans yourself.
- Fastify is not instrumented until `@fastify/otel` supports SDK 3.x.
- Two HTTP metrics only: `http.server.request.duration` and
  `http.client.request.duration` (no body sizes, no
  `http.server.active_requests`).
- `error.type` on a transport error is the JS error name (`Error`,
  `TypeError`).

### Health checks

Server spans for `/health /healthz /ready /readyz /live /livez /ping /metrics`
are dropped (exact match, case-insensitive, trailing slash and query
ignored); the requests still count in `http.server.request.duration`, so
exclude them in SLI queries. Replace the list in code:

```js
setup({ healthPaths: ['/status', '/k8s/ready'] }); // [] traces every path
```

Each path must be ASCII, start with `/` and carry no query, fragment or
comma.

### Outbound HTTP and propagation

`fetch` and `http.request` calls get CLIENT spans and the `traceparent`
header automatically.

> **Never call `propagation.inject()` into the headers of an instrumented
> `fetch`.** The undici instrumentation appends its own `traceparent`, so the
> request carries the header twice and the receiving service starts a new
> trace. The examples inject nothing by hand.

```js
// Right: the instrumentation propagates the context
const res = await fetch(`${API_URL}/notify`, { method: 'POST', body, headers: { 'content-type': 'application/json' } });
```

### Generated clients that trace on their own (Kiota): `disabledTracers`

Kiota's TypeScript runtime (`@microsoft/kiota-*`) starts a span through the
global provider for each request, middleware handler and (de)serialization
step, and makes each one the active span, with no switch to turn them off.
Under them the helper's `fetch` CLIENT span is a child of a Kiota span. Disable
the Kiota tracers instead of dropping their spans at the Collector, which would
leave the client span pointing at a parent that was never exported:

```js
// telemetry.mjs, preloaded with: node --import ./telemetry.mjs app.mjs
import '@staffops/otel-helper/hooks';
import { setup } from '@staffops/otel-helper';

setup({
  serviceName: 'orders-api',
  // @microsoft/kiota-http-fetchlibrary, @microsoft/kiota-abstractions, @microsoft/kiota-authentication-azure
  disabledTracers: ['@microsoft/kiota-*'],
});
```

The client code does not change (Kiota's default HTTP client calls the
global `fetch`, which the helper instruments):

```js
import { FetchRequestAdapter } from '@microsoft/kiota-http-fetchlibrary';

const adapter = new FetchRequestAdapter(authProvider);
const client = createOrdersClient(adapter); // your generated client
await client.orders.post(order);
```

The `fetch` span `POST` is then a child of your own span (or of the remote
parent, or a root), and the server span a child of the client span through
`traceparent`. `setup()` writes `otelhelper: disabled tracers: "@microsoft/kiota-*"`
once. The tracer names were read from the `1.0.0-preview.114` packages:
`@microsoft/kiota-http-fetchlibrary` (`observabilityOptions.js`),
`@microsoft/kiota-abstractions` (`requestInformation.js`, the serialization span
of a request body) and `@microsoft/kiota-authentication-azure`; they create no
meter and no OpenTelemetry logger. List the names one by one if you want to
keep one of them. Kiota's packages depend on `@opentelemetry/api ^1.10.0`: they
must resolve to an API copy that reads the helper's globals (one copy of
`@opentelemetry/api` in the app is the safe layout).

What a disabled tracer does:

- It records and exports nothing. `startSpan` returns a new non-recording span
  with the parent's span context (the context passed in, else the active one;
  an empty one with `root: true` or no parent); `startActiveSpan` makes it
  active. A span started under it gets the original parent, a `traceparent`
  injected under it carries the parent's span id and trace flags, and log
  records carry the parent's ids. Calls on it (`end`, attributes, status, `recordException`)
  change nothing, the parent included.
- Matching is the `disabledMetrics` glob on the tracer (scope) name: `*` any
  run of characters (`/` included), `?` one character, everything else literal,
  anchored, case-sensitive. Version and schema URL do not count. Items are
  trimmed, blank items ignored. There is no environment variable.
- Tracers obtained before `setup()` follow the list, and a setup after
  `shutdown()` applies its own list to them (Python keeps the first setup's).
- `StaffOps.OtelHelper.*` names (the opt-in packages' scopes) are never
  disabled: a pattern that can match one (`*`, `StaffOps.*`) is warned
  (`helper scope stays enabled`), and a pattern made only of `*` gets a second
  warning (`disables every tracer`). A pattern on an opt-in package's former
  upstream scope name (`@opentelemetry/instrumentation-pg`, `-mysql2`, `-redis`,
  `-ioredis`, `-aws-sdk`) has no effect on that package's spans; it still
  disables an application's own use of that instrumentation.
- The core's own instrumentation scopes are not protected: listing
  `@opentelemetry/instrumentation-undici` (or `-http`, `-express`, `-grpc`)
  disables those spans. A server failure of a listed HTTP, express or gRPC scope
  still writes its one ERROR record (the span is gone, the record is the only
  trace of the failure), in the disabled span's context: the parent's ids (the
  HTTP server span when only express is listed, the inbound remote parent when
  http or gRPC is listed). A client failure writes none, with or without the
  option.
- With the http (or gRPC) server scope listed, health requests no longer drop
  the spans started under them: the health filter drops the server span, and
  with that span gone the spans started under it (your handler's and a
  framework instrumentation's, such as express) are roots (or children of the
  inbound parent) and are recorded. List the server scope only if no span is
  started under your health requests.
- `withSpan(name, fn, { tracer })` and `recordFailure(err, span)` with a span of
  a disabled tracer still write their one record, with the parent's ids, and
  leave the parent span unmarked.
- Traces only: meters and loggers of a listed name are unaffected. With traces
  off (`disabledSignals: ['traces']`) or `OTEL_SDK_DISABLED=true` the option is
  validated and silent. With a foreign global TracerProvider (no
  `replaceGlobals`) it has no effect, and `setup()` says so.

### URLs: what is redacted

Client spans write `url.full`, server spans `url.path` and `url.query`:

- userinfo in a `node:http` client URL is written as `REDACTED:REDACTED`
  (`fetch` rejects URLs with credentials);
- the values of `sig`, `Signature`, `AWSAccessKeyId`, `X-Goog-Signature`,
  `X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`,
  `access_token`, `X-Goog-Credential` and `GoogleAccessId` are written as
  `REDACTED` in client `url.full` and server `url.query`, as in Go and
  Python. Names are matched case-sensitively (`SIG` is kept);
- every other value (`token`, `api_key`) is recorded as sent.

A recorded query has at most **2048 bytes** (the same in Go, Python and .NET; task
A69): one last `REDACTED` stands for the parameters that do not fit, so the cut is
never inside a parameter. Without this a client could send a query that grows when it
is percent-encoded, until the Collector refuses the export with other spans in it, or
one that takes `URLSearchParams` seconds to parse.

The path in `url.full`, `url.path` (and `http.url`, `http.target` with the older keys)
has at most **2048 bytes** too (task A71): a longer one keeps its first whole segments
and ends with `/REDACTED`. The span name and `http.route` do not come from it and do not
change; your handler and the server you call get the whole path. The cut runs on the value each language exports, so one request can be cut at different segments in different languages: Go and Python `url.path` are decoded (`%2F` is a `/`), Node.js keeps the raw request text, ASP.NET Core decodes all but `%2F`.

`fetch` (undici) client spans carry `http.request.method_original` only when it
differs from `http.request.method` (a method outside the standard ones, or not
in upper case), as semconv says and as `node:http` spans do; instrumentation-undici
0.34 writes it on every span.

Do not put secrets in query strings. When a listed name is present, the
recorded query is re-serialized through `URLSearchParams` for `node:http`
clients (`url.full`: duplicates collapsed, names decoded, the fragment
dropped) and for servers (`url.query`: also `;` and `=` encoded); a `fetch`
client keeps the query as written apart from the redacted values. Go, Python
and .NET rewrite only the listed values. The request itself is never changed.
So five inputs are written differently from the other languages:

| Input | Node.js | Go, Python, .NET |
|---|---|---|
| a listed name without `=`: `sig&a=1` | `sig=REDACTED&a=1` | `sig&a=1` |
| a percent-encoded listed name: `%73ig=x` | `sig=REDACTED` | `%73ig=REDACTED` |
| a raw `#` in the query: `a=1#frag&sig=x` | `a=1%23frag&sig=REDACTED` | `a=1#frag&sig=REDACTED` |
| `sig=&` repeated | `sig=REDACTED`, once | `sig=REDACTED` each time |
| a listed name repeated: `sig=1&sig=2` | `sig=REDACTED` | `sig=REDACTED&sig=REDACTED` |

If the bound itself fails, the span keeps the query the instrumentation wrote and
one diagnostics line names the error's type; the request is not affected.

### Errors on HTTP, express and gRPC spans (task A37)

The helper keeps an error's text off the spans of instrumentation-http,
-undici, -express and -grpc (ADR-014 decision 4; owner decisions of
2026-11-19), sampled or not:

| Spans | `exception` event | Status description | `grpc.error_message` | Log record |
|---|---|---|---|---|
| http SERVER, every express span (`request handler - /orders`), grpc SERVER | `exception.type` only, once per error object | dropped (ERROR kept) | dropped | one per **failed** span |
| http CLIENT, undici (`fetch`), grpc CLIENT | `exception.type` only (none where upstream records none) | dropped | dropped | none |

The record goes to the helper's log channel (logger `otel-helper`: OTLP with a
logs exporter, else a stdout JSON line with `trace_id` / `span_id`), in the
span's context, at the span's end. Body and `exception.message`: the first
recorded error's `message`; `exception.type`: the `withSpan` type rule;
`exception.stacktrace`: `err.stack`. instrumentation-grpc hands the span no
error object: a gRPC server record uses the dropped description or the
`grpc.error_message` text as body, `grpc.error_name` as type, and has no
stack, except for a handler that throws, whose error the helper sees. Failed means: http SERVER and express — the span was set ERROR, and
for express the error carries no integer `status` / `statusCode` in 400–499
(an `http-errors` 404 writes none); grpc SERVER — the status is `UNKNOWN`
(also a handler error without a code, or a throw), `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`,
`INTERNAL`, `UNAVAILABLE` or `DATA_LOSS`. `NOT_FOUND`, other
client-side codes, an exception you record on a span that ends without
ERROR or in a gRPC call that answers `OK`, and a cancellation (`AbortError`, a gRPC `CANCELLED` status) write
none. Every record carries `error.type`, the same sampled or not — HTTP the
5xx status when known, else the span's `error.type` (an http SERVER failure:
the error's `name`), else the error's type (an express error); gRPC the code
name (`UNKNOWN` without a code), also as `rpc.status_code` — and the span's `http.request.method`, `http.route`,
`http.response.status_code` and `rpc.*` keys (numbers stay numbers), never
the URL. An express error gives one record, on its `request handler` span:
the http SERVER span only sees the 500 it answered. A handler inside your own
`withSpan` gives two records, one per span. Your own `setStatus` description
on these spans is dropped too.

```json
{"time":"…","level":"ERROR","msg":"order 42 rejected","logger":"otel-helper","trace_id":"4bf9…","span_id":"00f0…","exception.type":"TypeError","exception.message":"order 42 rejected","exception.stacktrace":"TypeError: order 42 rejected\n    at …","error.type":"TypeError","http.route":"/orders/:id"}
```

Logs now carry request-derived error text: treat the log pipeline as
sensitive.

---

## 3. gRPC

`@grpc/grpc-js` clients and servers are instrumented by `setup()`; the
`traceparent` travels in the call metadata. Load `@grpc/grpc-js` (and build
services and clients) after `setup()`.

```js
const { setup } = require('@staffops/otel-helper');
setup();

const grpc = require('@grpc/grpc-js');
const server = new grpc.Server();
server.addService(service, {
  sendNotification(call, callback) {
    doWork(call.request)
      .then((reply) => callback(null, reply))
      .catch((err) => callback({ code: grpc.status.INTERNAL, message: 'delivery failed' }));
  },
});
```

- **Return errors through the callback (or `call.emit('error', err)` on a
  response stream).** A handler that throws synchronously answers `UNKNOWN`
  whatever the error's `code` (grpc-js): its SERVER span is ERROR with
  `error.type=UNKNOWN` and the `exception.type`, and the message and stack are in
  one log record (task A68; `@opentelemetry/instrumentation-grpc` alone exports no
  span). A handler that returns a **rejected promise** is worse,
  with or without the helper: grpc-js ignores the promise, the client waits for
  its deadline and Node.js reports an unhandled rejection. Catch and call back.
- Spans are named `<package.Service>/<Method>` (semconv `{rpc.method}`, as Go
  and Python; instrumentation-grpc's own `grpc.` prefix is removed since
  contract task A30). Error spans add `grpc.error_name`. No RPC metrics are
  emitted.
- **Attributes** (semantic conventions v1.45, [README table](README.md#grpc-and-aws-keys-semantic-conventions-v145)):
  `rpc.status_code` is the code name, on OK calls too (the exceptions are below), with
  `rpc.system.name=grpc`. The older `rpc.system`, `rpc.service`, `rpc.method`
  (the bare method) and `rpc.grpc.status_code` stay next to them.
  `OTEL_SEMCONV_STABILITY_OPT_IN=http,rpc` removes the older keys and makes
  `rpc.method` `pkg.Service/Method`; `http,rpc/dup` keeps them and changes
  `rpc.method` only (one key cannot hold both values). Read by `setup()`.
- **On a SERVER span `rpc.status_code` is the status the handler answered
  with**: the error's integer `code` (above 16 as text, `17`), `UNKNOWN` for an
  error whose `code` is missing, 0 or not an integer (`ENOENT`). A negative
  integer is no gRPC code: the span has no `rpc.status_code`. On a CLIENT
  span it is the status received; a local failure without a code has none. It
  replaces a `rpc.status_code` your handler writes on the span. The client can
  have seen another status than the SERVER span says:

  | Case | SERVER span | Client |
  |---|---|---|
  | the deadline passes, or the client cancels, while a unary or client-streaming handler runs | what the handler answers later (`OK`) | `DEADLINE_EXCEEDED`, `CANCELLED` |
  | the same on a response stream whose handler then calls `end()` | `OK` | `DEADLINE_EXCEEDED`, `CANCELLED` |
  | the same on a response stream that is not ended | no span | `DEADLINE_EXCEEDED`, `CANCELLED` |
  | a unary response that does not serialize | `OK` (the span ended before) | `INTERNAL` |
  | a streamed response that does not serialize | no span | `INTERNAL` |
  | a unary handler that calls back and then throws | `OK` (the span ended before; no record) | `UNKNOWN` |
  | `call.destroy(err)` on a response stream (grpc-js sends no status) | the error's code | `DEADLINE_EXCEEDED` |
  | an error with code 0 | `UNKNOWN` | `UNIMPLEMENTED` (unary), `OK` (stream) |
  | a method the server does not have | no span | `UNIMPLEMENTED` |

  On a cancelled stream, listen to `cancelled` and end the call, so the span is
  exported. To report it as cancelled, emit an error with code `CANCELLED`.
- **Trailing metadata** a unary or client-streaming handler passes as the third
  callback argument (`callback(null, reply, trailers)`) reaches the client.
  `@opentelemetry/instrumentation-grpc` drops it; the helper hands it on
  (`0.3.0-rc.1` and `0.3.0-rc.2` did not).
- A failed call's span gets `error.type` = the canonical status code name
  (`FAILED_PRECONDITION`, `ALREADY_EXISTS`, `INTERNAL`, ...; contract design
  D16, R12), as in Go, Python and .NET: a CLIENT span for every non-OK code,
  a SERVER span only while it stays ERROR (the six codes below). A streaming
  call that fails without a code (an error emitted on the call by the app or
  a library) gets `_OTHER`, and so does a code above 16. A value you set
  yourself is kept. Gaps and edge cases:
  - **A handler that fails without a `code`** (its callback, an `error` on a
    response stream, or a throw): the SERVER span is ERROR with
    `error.type=UNKNOWN`, the status grpc-js sends (as Go), and the CLIENT span
    `UNKNOWN`. Before task A68 the callback form stayed Unset.
  - A **client callback error without a `code`** (unary and client-streaming) leaves
    the CLIENT span Unset with no `error.type` (upstream instrumentation-grpc sets no
    status then); only a local or interceptor error has none (grpc-js client errors
    always carry one).
  - A raw `client.makeClientStreamRequest(path, serialize, deserialize, callback)`
    without a `Metadata` argument produces a CLIENT span that never ends
    (instrumentation-grpc 0.300 inserts its metadata after the callback);
    pass `new grpc.Metadata()` or use a generated client.
- A SERVER span is ERROR only for the server-fault codes (as the semconv gRPC
  rule): `UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`,
  `UNAVAILABLE`, `DATA_LOSS`. The rule also clears an `ERROR` status your
  handler set on a SERVER span whose code is not one of those.
- `grpc.health.v1.Health` calls (Check, Watch, List) produce no span.

---

## 4. Workers and background jobs

A worker cycle, a queue message or a cron run is its own trace. Use
`startRootSpan()`: it starts a new trace whatever span is active, makes it the
active span inside `fn`, and ends it when `fn` returns or its promise settles.

```js
const { getTracer, setup, startRootSpan } = require('@staffops/otel-helper');
setup();

const tracer = getTracer('notification-worker');

async function cycle() {
  await startRootSpan('process.queue-consume', async (span) => {
    const batch = await fetchBatch();
    span.setAttribute('batch.size', batch.length);
    for (const item of batch) await dispatch(item); // HTTP/gRPC calls are children
  }, { tracer, attributes: { 'queue.name': 'notifications' } });
}
```

- Attributes passed in `attributes` are set at span start, so the sampler
  sees them. Baggage and other context values are kept; the sampler sees no
  parent, so the root is sampled on its own.
- A throw or rejection follows the [failure rule](#16-application-span-failures-withspan-recordfailure):
  status ERROR without a description, `error.type`, no `exception` event, and
  one ERROR log record with the message and stack in the span's context; then
  the original value is rethrown. An `AbortError` (cancellation) leaves the
  span Unset. *Changed in 0.3:* the span no longer carries the message, the
  stack or the description `"<name>: <message>"`.
- `startRootSpan(name, fn, options)` is `withSpan(name, fn, { ...options, root: true })`.
- **A promise that never settles leaves the span open: it is never exported**
  (as an unclosed span in Go or Python). Give every awaited call a timeout
  (`AbortSignal.timeout()`, a gRPC deadline).
- Work `fn` starts **without awaiting it** runs under the span after it
  ended: its child spans keep the trace, but the root no longer covers them.
  Await everything that belongs to the cycle.

### Short-lived jobs and scripts

A process that **ends on its own** (the event loop empties) is flushed by the
helper: the first successful `setup()` registers one
`process.once('beforeExit')` listener that calls `shutdown()` when the app has
not (as Python's SDK does at interpreter exit). `beforeExit` is **not**
emitted on `process.exit()` or when a signal kills the process, so:

```js
await runJob();
await shutdown();       // before process.exit(), always
process.exit(code);
```

Letting the job return without `process.exit()` works too; a `SIGTERM` still
needs the handler of [§13](#shutdown-and-sigterm).

- **The automatic flush can delay the exit.** With an unreachable or
  blackholed Collector, each signal's export waits up to
  `OTEL_EXPORTER_OTLP_TIMEOUT` (10 s by default; 10 s measured), all bounded by
  the 30 s default deadline of `shutdown()`. To bound it, call
  `await shutdown(5000)` yourself at the end; the listener then does nothing.
  There is no opt-out of the listener.
- **Do not emit telemetry from your own `beforeExit` listener**, or from work
  it schedules: the helper's flush may already have run (listeners run in
  registration order, and the helper's was registered at `setup()`), so it is
  dropped. Call `await shutdown()` at the end of your own code instead.
- **Worker threads are not flushed when they end** (the listener exists in the
  main thread only): a worker that called `setup()` must
  `await shutdown()` before its last task returns.

---

## 5. Logs

```js
const { createLogger } = require('@staffops/otel-helper');

const logger = createLogger({ name: 'orders' }); // the stdout `logger` field and the OTel scope
logger.info('order processed', { 'order.id': 'ord-1', 'order.amount': 42.5 });
try {
  await charge(order);
} catch (err) {
  logger.error('order failed', { 'order.id': 'ord-3', error: err }); // the Error becomes the record exception
}
```

A logger can be created before `setup()`: its destination and default level
are read per record. Its methods never throw.

### Where records go

| Situation | Destination |
|---|---|
| A logs exporter is active (`otlp` with a logs endpoint, or `console`) | OpenTelemetry Logs API, with the active span's trace and span ids |
| No logs endpoint, `OTEL_LOGS_EXPORTER=none`, before `setup()`, after a failed one, or under another `@opentelemetry/api` version's registry | One JSON line on stdout |

Never both. The stdout line has the fields of the Go and Python fallback —
`time` (UTC, `Z`), `level`, `msg`, `logger`, `trace_id` and `span_id` (only
when the record is written in a valid span context, recording or not), your
attributes, `exception`:

```json
{"time":"2026-11-03T22:41:15.525Z","level":"ERROR","msg":"order failed","logger":"orders","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b7","order.id":"ord-3","exception":"Error: boom\n    at …"}
```

With the ids on the line, an attribute named `trace_id` or `span_id` is left
out (no duplicate key); outside a span it is written as any attribute. A
pino or winston record uses the context of its logging call.

`OTEL_LOGS_EXPORTER=console` is a **debugging format**: the SDK's console
exporter prints a multi-line `console.dir` dump of each record, which a log
pipeline cannot parse line by line. To ship logs from stdout, use the JSON
fallback (no logs exporter, or `OTEL_LOGS_EXPORTER=none`).

### Attributes and errors

- The first `Error`-valued attribute becomes the record's exception
  (`exception.type`, `exception.message`, `exception.stacktrace`) and leaves
  the attributes. `exception.type` is the error's `code` when it has one
  (`ECONNREFUSED`), else its `name`.
- On the OTel path plain objects are OTLP maps and arrays OTLP arrays; on
  stdout they are JSON. `Date` is ISO 8601 text, `bigint` text, a cycle
  `[Circular]`, nesting deeper than 100 `<max-depth-exceeded>`.

### Log level

The default level comes from the environment: `LOCAL` debug, `DEV`/`HML`
info, `PRD` warn, unset or anything else info; `OTEL_HELPER_DEBUG_LEVEL=true`
gives debug. Override it per logger (`createLogger({ name, level: 'warn' })`)
or for the process (`setup({ minimumLogLevel: 'debug' })`).
`defaultLogLevel(env, debug)` returns the same rule. The SDK's own messages
follow `OTEL_LOG_LEVEL` (default WARN), not this level.

### pino

```js
const pino = require('pino');
const { createPinoDestination } = require('@staffops/otel-helper-pino');

const log = pino({ name: 'checkout' }, createPinoDestination()); // or pino(createPinoDestination())
log.info({ order: 'o1' }, 'order received');
```

- Pass the destination explicitly: the helper never rewrites your
  destinations. **Do not** put it in a `pino.multistream` next to
  `process.stdout` — before `setup()` (or without a logs exporter) both write
  stdout, so each record appears twice.
- `pino.transport({ target: '@staffops/otel-helper-pino' })` is **not
  supported**: a transport runs in a worker thread with no helper setup; it
  fails with a clear error.
- `trace`-level records are always dropped, and the helper level applies on
  top of pino's own (`createPinoDestination({ minimumLogLevel: 'warn' })`).
- pino's `time` is not a field (the record time is the write time); `pid` and
  `hostname` are left out only when they are pino's default `base`. Keys
  produced by `formatters.level` (other than `level`) or a custom `timestamp`
  stay fields.
- `levelComparison: 'DESC'` is not supported (levels are bucketed by pino's
  ascending numbers).
- A direct non-JSON write with newlines becomes one record per line.
- `logger.flush(cb)` flushes the OTLP records too: call it before
  `process.exit()`.

### winston

```js
const winston = require('winston');
const { OtelHelperTransport } = require('@staffops/otel-helper-winston');

const log = winston.createLogger({
  format: winston.format.errors({ stack: true }), // logger level: the Error is kept as the exception
  transports: [new OtelHelperTransport({ name: 'checkout' })],
});
log.info('order received', { order: 'o2' });
```

- Add the transport explicitly; the helper never rewrites your transports.
- Correlation and time come from the logging call, also for records winston
  buffers under backpressure.
- A logger-level `format.errors({ stack: true })` is rebuilt as the record
  exception. A **transport-level** format loses `logger.error(err)`'s message
  and stack (winston copies own keys only): keep `format.errors()` on the
  logger.
- Records written **before** the transport was attached (`logger.add()`
  later) and still buffered arrive uncorrelated (root context).
- winston's `'logged'` event fires also for records the helper level drops.
- Level names map by the anchors of the logger's own level set: npm
  `verbose` is debug, cli `verbose` trace (always dropped).
- `logger.end()` flushes the OTLP records: call it before `process.exit()`.

### Overhead of the log bridges

Measured 2026-11-03 in Docker (`node:24-slim`, stdout to `/dev/null`, 50 000
records, the stdout path):

| Library | To a no-op destination | Through the helper | A record the helper level drops |
|---|---|---|---|
| pino | 2.9 µs/record | 5.3 µs/record | 1.2 µs/record |
| winston | 2.2 µs/record | 9.8 µs/record | — |

---

## 6. Custom signals: spans, metrics, logs

The complete runnable version is
[`node-custom-signals`](https://github.com/StaffOps/otel-libs/blob/main/nodejs/example/node-custom-signals/custom-signals.js)
([EXAMPLES.md](example/EXAMPLES.md#custom-signals-node-custom-signals));
the same names and trace shape as the Go and Python twins.

### Spans

```js
const { getTracer, withSpan } = require('@staffops/otel-helper');

const tracer = getTracer('orders'); // instrumentation scope: your module

function processOrder(order) {
  // A child of the active span; ended when the promise settles.
  return withSpan('order.process', async (span) => {
    span.addEvent('order.validated', { 'order.amount': order.amount });
    await charge(order); // a throw marks the span ERROR + error.type and writes one ERROR log
  }, { tracer, attributes: { 'order.id': order.id } });
}
```

`getTracer(name?, version?)` reads the global provider; the default scope is
`otel-helper` (as Go and Python). The service name comes from the resource,
not from the tracer name. `withSpan` applies the
[failure rule](#16-application-span-failures-withspan-recordfailure); a span
you start with `tracer.startActiveSpan()` keeps the SDK behavior (nothing is
set on a throw, and you end it yourself). Avoid `span.recordException(err)`:
it puts the message and stack on the span (ADR-014) and takes
`exception.type` from the error's `code`; use `recordFailure(err, span)`.

### Metrics

```js
const { ValueType } = require('@opentelemetry/api');
const { getMeter } = require('@staffops/otel-helper');

const meter = getMeter('orders');
const processed = meter.createCounter('order.processed', {
  valueType: ValueType.INT, // integer points, as Go Int64 and Python int
  unit: '{order}',
  description: 'Orders processed',
});
const duration = meter.createHistogram('order.duration', {
  unit: 's',
  advice: { explicitBucketBoundaries: [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1] },
});

processed.add(1, { 'order.type': 'standard' });
duration.record(0.042, { 'order.type': 'standard' });
```

- **Pass `valueType: ValueType.INT` on counts.** The JS API defaults to
  doubles, so a counter, up-down counter or gauge without it exports `1` as
  `Double(1)`; Go and Python export integers. The Prometheus names are the
  same either way.
- Dot-separated names, the unit in `unit` (`s` for durations), no `_total`
  suffix (the Prometheus exporter adds it). A second-based histogram needs its
  own boundaries: the SDK defaults suit milliseconds.
- Metric attributes must be low-cardinality: `order.type`, `error.type` —
  never `order.id` or a user id (put those on spans).
- Create instruments after `setup()` (§1). Observable callbacks registered on
  a meter from the global provider follow every re-setup until you remove
  them (`removeCallback`).

### Logs correlated with the trace

`createLogger()` records carry the trace and span ids of the span active when
they are emitted, on the OTel path and as `trace_id` / `span_id` on the stdout
line (see [§5](#5-logs)). Log inside the span:

```js
tracer.startActiveSpan('order.process', (span) => {
  logger.info('order processed', { 'order.id': order.id }); // trace_id/span_id of order.process
  span.end();
});
```

### Personal data

Span and log attributes are exported as written. The examples use synthetic
values (`notification.recipient`); a real e-mail address, phone number or
customer name is personal data and stays out of telemetry — record an
internal id instead.

---

## 7. Sampling

The default is `parentbased_always_on`: a root span is sampled, a child
follows its parent's decision. Tail sampling at the Collector decides what is
kept.

Head sampling, if you need it:

```bash
OTEL_TRACES_SAMPLER=parentbased_traceidratio
OTEL_TRACES_SAMPLER_ARG=0.25
```

or `setup({ sampleRatio: 0.25 })` (`ParentBased(TraceIdRatioBased(0.25))`,
wins over the variables). **With services in several languages, use
`parentbased_traceidratio`, never a bare `traceidratio`**: the SDKs derive the
ratio decision from the trace id differently, so bare ratio decisions are not
consistent across a trace, while a parent-based sampler follows the root's
decision. `OTEL_HELPER_SAMPLE_RATIO` is deprecated (same effect, warned).

---

## 8. Debug mode

`OTEL_HELPER_DEBUG_LEVEL=true` (or `setup({ debug: true })`) sets the helper
log level to debug and adds `debug="true"` to the service's **entry spans**
(no parent, or a remote parent), so a Collector tail-sampling policy can keep
those traces. The Collector policy needs an environment allow-list and a rate
limit (root README, Collector prerequisites). Do not leave it on in
production: it marks every inbound request.

---

## 9. Opt-in instrumentation packages

Databases, Redis, MongoDB and the AWS SDK are separate packages. Each exports a
factory whose result goes in `setup({ instrumentations })` (MongoDB:
`mongoInstrumentation()` of `@staffops/otel-helper-mongo`, [below](#mongodb-staffopsotel-helper-mongo)):

```js
const { setup } = require('@staffops/otel-helper');
const { sqlInstrumentation } = require('@staffops/otel-helper-sql');
const { redisInstrumentation } = require('@staffops/otel-helper-redis');
const { awsInstrumentation } = require('@staffops/otel-helper-aws');

setup({ instrumentations: [sqlInstrumentation(), redisInstrumentation(), awsInstrumentation()] });

const pg = require('pg'); // after setup()
```

Rules shared by the three:

- **One factory result per process and per `setup()`.** Every result of a
  factory shares the same contrib instrumentation; pass the same one to a
  re-setup.
- **Create it, and call `setup()`, before loading the library.** A library
  loaded earlier is still patched on the first enable (the helper re-requires
  its cached files), but load order is the reliable path. The factory may run
  anywhere before `setup()`, even before `require('@staffops/otel-helper')`:
  its first call builds the core instrumentations (http, fetch, express,
  gRPC), disabled, before its own, so express and `@grpc/grpc-js` loaded
  afterwards are still patched by `setup()`, and `node:http` is loaded by
  that call before any require hook exists (task A41; before it, a module
  loaded between the factory call and `setup()` stayed uninstrumented). Creating it inside the call,
  `setup({ instrumentations: [redisInstrumentation()] })`, stays the simplest
  form. (In `0.3.0-rc.1`, fixed by task A39, the gRPC OTLP exporters
  themselves triggered this: no http, express or gRPC spans with a factory and
  OTLP over gRPC.)
- **An instrumentation you build yourself** (any `InstrumentationBase`, not
  from these packages) installs the shared require hook when it is
  constructed. A module loaded through that hook before the helper's
  instrumentations exist (`node:http` from `require('@staffops/otel-helper')`,
  express, `@grpc/grpc-js`) is never patched for the life of the process. Require
  `@staffops/otel-helper` first and construct it inside the `setup()` call
  (`setup({ instrumentations: [new MyInstrumentation()] })`), before the app
  loads. When it happens, the first `setup()` reports each module once on
  stderr (one copy per package), for example `otelhelper: express is not instrumented: it was loaded
  after another instrumentation was built and before the helper's own, so its
  routes get no request-handler spans and no http.route — … module=express`
  (also `node:http`, `node:https`, `@grpc/grpc-js`); express and grpc-js then
  get this line instead of `was loaded before setup()`.
- Instrumentations are matched by name: passing a raw contrib instrumentation
  (`PgInstrumentation`, `IORedisInstrumentation`, `AwsInstrumentation`) next
  to the factory, or one the core already installs
  (`@opentelemetry/instrumentation-{http,undici,express,grpc}`), makes
  `setup()` throw a `TypeError` — it would patch twice and lose what the
  package masks.
- Not enabled under `OTEL_SDK_DISABLED=true` or under another
  `@opentelemetry/api` version's registry; `shutdown()` disables them.
- A failed DB or AWS call keeps status ERROR **without a description** (the
  server text can quote values), with `error.type`, and an `exception` event
  with `exception.type` only (mysql2 has no event). The text and the stack go
  to one ERROR log record in the span's context (ADR-014), sampled or not.
- `OTEL_SEMCONV_STABILITY_OPT_IN` is read once per process, when the first
  factory (`sqlInstrumentation()`, `redisInstrumentation()` or
  `awsInstrumentation()`) is **called**: `db.system.name` is always written,
  and the legacy `db.system` too unless the value holds `database` without
  `database/dup`.
- **ES module apps.** A CommonJS library is instrumented without the loader
  hooks only when the file its instrumentation patches is loaded by
  `require()` inside the package: `pg` (`lib/client.js`), node-redis
  (`@redis/client`) and the AWS SDK v3 clients work; **ioredis needs the
  hooks** (its patched file is the package entry). Use `--import` (§1) and the
  question does not arise.
- `OTEL_HELPER_EXTRA_INSTRUMENTATION` has no effect in Node.js (warned once).

### SQL (`@staffops/otel-helper-sql`)

```js
sqlInstrumentation();                              // pg and mysql2, whichever the app loads
sqlInstrumentation({ pg: true, mysql2: false });   // true: warn once when pg does not resolve
```

- A failed query's span carries the database's error code as both
  `db.response.status_code` and `error.type` (contract design D16, R12; the
  same values as Go, Python and .NET):
  - **pg**: the SQLSTATE (`23505`, `42P01`, `22P02`), read from the sanitized
    exception message instrumentation-pg records (`... (code: 23505)`), for
    callback and promise queries, pool queries included, and for `connect`. Accepted only as five
    characters of `0-9A-Z` with at least one digit, so a socket code
    (`ECONNREFUSED`, `EPIPE`) or upstream's `UNKNOWN` gives `_OTHER`.
  - **mysql2**: the server error number (`1062`, `1064`), for callback,
    promise and prepared (`execute`) queries. Accepted only as an integer
    1–65535 outside the client range 2000–2999 with a `sqlState` (pool
    queries included): a refused
    connection (a Node system error, `ECONNREFUSED`) or a client error
    (`2003`, `2013`) gives `_OTHER`. The helper reads the error through
    instrumentation-mysql2's private `_patchCallbackQuery`; if a release
    removes it, failed mysql2 spans get `_OTHER` and one WARN line says so,
    once per process. The **streaming** form (`connection.query(sql)`
    without a callback, read through its `error` event) always gets `_OTHER`.
  - No accepted code: `error.type=_OTHER`, no `db.response.status_code`. A
    value already on the span is never overwritten (a `db.response.status_code`
    set by someone else is copied into a missing `error.type`); message text
    never reaches either attribute.

  `db.client.operation.duration` has the same two values in every form of both
  drivers, unless a span processor of yours sets them on the span.
- **Exception detail in a correlated log (task A36, ADR-014).** No message or
  stack trace stays on a failed span: pg's `exception` event keeps only
  `exception.type` (the name in instrumentation-pg's sanitized text;
  pg-protocol's server error name `error` is reported as `DatabaseError`),
  mysql2 has none. At the
  span's first `setStatus(ERROR)` the helper writes one ERROR record (logger
  `otel-helper`, the `withSpan` channel: OTLP with a logs exporter, else a
  stdout JSON line with `trace_id` / `span_id`) in the span's context,
  sampled or not:
  - mysql2 callback, promise and `execute`: the error object's `message`,
    `exception.type` by the `withSpan` rule (`Error` for mysql2 errors) and
    `err.stack` (built in mysql2's packet parser on a socket event, so it
    holds no frame of your code);
  - pg queries with a callback (also `callback` in the config object) or a
    promise: pg's error object's `message` (e.g. `invalid input syntax for
    type integer: "x"`), the event's type (`DatabaseError` for a server
    error) and `err.stack`, bounded like every record's (at most 12 KiB as
    written; a longer one keeps its header and frames, cut by whole lines,
    task A71). instrumentation-pg 0.77 records only a sanitized text, so
    the helper keeps the error object where pg hands it to the callback or
    rejects the promise (the private `_getClientQueryPatch` seam it already
    uses for row values). After a rejected row value (the record's text is
    the fixed row-value message) the stack is a copy without the error's
    text: its type line and frames. *(Since 2026-12-10, SM10 follow-up:
    before, pg records had no `exception.stacktrace`.)*
  - pg connects (`pg.connect`, `pg-pool.connect`) and the mysql2 streaming
    form: the status message, the event's type (pg) or `Error`, and **no
    `exception.stacktrace`**: instrumentation-pg hands those spans no error
    object, and the streaming path ends its span from the `error` event
    (gap).

  Every record also carries `db.system.name`, `db.response.status_code` and
  `error.type` as on the span (also for an unsampled span). A failed query
  inside your own `withSpan` gives two records: the database span's and
  yours. The text can quote statement values or row data: treat the log
  pipeline as sensitive.
- A **Unix socket** is its path in `server.address`, without `server.port`, on
  spans and points (as Python): mysql2 `socketPath`
  (`/var/run/mysqld/mysqld.sock`; upstream writes `localhost` and 3306), pg
  `<host>/.s.PGSQL.<port>` when `host` is a directory (upstream writes the
  directory and the port). The `pg-pool.connect` span of a pool built from a
  connection string keeps what upstream reads from that string.
- Spans carry `db.system.name` (+ legacy `db.system` and `db.statement` = `db.query.text`, until 1.0 and unless `OTEL_SEMCONV_STABILITY_OPT_IN` holds `database` without `database/dup`; A30), `db.namespace`,
  `server.address`, `server.port` and `db.query.text` **as written**
  (placeholders kept, never the bound values; a literal you inline is kept).
  No connection string, user or password.
- Span names (contract task A57, design D16 amendment of 2026-12-01; the
  same in Go, Python and .NET): a query span (pg `pg.query*`, every mysql2
  span) carries `db.query.summary` — the statement's operations and tables
  in order, as written, at most 255 characters (`INSERT orders`,
  `SELECT orders customers`, `CREATE TABLE orders`; comments and literals
  never count) — and is named by it; without a summary (an unrecognized
  statement, a comment only) it is named after `db.namespace`, else
  `server.address:server.port`, else `db.system.name`. `pg.connect` and
  `pg-pool.connect` keep their names (spans started through `startActiveSpan`
  are named the same way). Only the first 65 536 characters are read, and a
  `'…'` string (or a MySQL `"…"` string) with a backslash ends what is read,
  in every dialect (whether the backslash escapes the quote depends on server
  settings). Before A57: `pg.query:<FIRST WORD> <database>` and the mysql2
  first word. The helper never derives `db.operation.name`
  (owner ruling of 2026-12-01): `db.client.operation.duration` has `db.system.name`,
  `db.namespace`, `server.address`, `server.port`, the legacy `db.system` and, on
  a failure, `error.type` and `db.response.status_code`. Redis keeps its command as `db.operation.name`.
- Scope (task SM14, specs/semconv-v1.45 SV11): every span and metric of
  `-sql`, `-redis` and `-aws` is under `StaffOps.OtelHelper.Sql`, `.Redis` or
  `.AWS` with the package version, the names Go and Python use; before, the
  contrib names (`@opentelemetry/instrumentation-pg`, `-mysql2`, `-redis`,
  `-ioredis`, `-aws-sdk`). The `-sql` and `-redis` meters declare schema URL
  `https://opentelemetry.io/schemas/1.45.0` (the helper rewrites their
  instruments); spans and the `-aws` meter keep the contrib's. A dashboard
  query moves with it: `db_client_connection_count{otel_scope_name="StaffOps.OtelHelper.Sql"}`.
  pg and mysql2 spans (and redis and ioredis spans) can no longer be told
  apart by scope; `db.system.name` tells pg from mysql2.
- Metrics: `db.client.operation.duration` of both drivers, recorded by the helper
  (scope `StaffOps.OtelHelper.Sql`): one point when a query span ends, in that
  span's context (Node.js exports no exemplars yet, so nothing shows it today).
  instrumentation-mysql2 has no metric; instrumentation-pg's is off, because it
  counts a rejected promise query as a success and has no
  `db.response.status_code`. The points do not depend on the spans:

  | Mode | Points |
  |---|---|
  | Unsampled, `OTEL_TRACES_EXPORTER=none`, or the application's own no-op TracerProvider | one per query |
  | `OTEL_METRICS_EXPORTER=none`, or a disabled-metrics pattern such as `db.client.*` | none |
  | `OTEL_SDK_DISABLED=true` | none (the drivers are not instrumented) |

- Pool metrics, pg only: `db.client.connection.count` (`state` `used`/`idle`),
  `db.client.connection.limit` (the pool maximum; instrumentation-pg still
  calls it `db.client.connection.max`, the name before semconv v1.45, and a
  disabled-metrics pattern on either name drops it, under the helper's scope only:
  your own pg instrumentation keeps `.max`), `db.client.connection.pending_requests`,
  labelled by `db.client.connection.pool.name` (`host:port/database`). A pool
  built from a **`connectionString`** is named
  `unknown_host:unknown_port/unknown_database`, so two such pools merge into
  one series: pass `host`/`port`/`database` options if you run several
  pools.
- **Event forms: prefer a callback or a promise.**
  - mysql2 without a callback (`.stream()` included): instrumentation-mysql2 ends
    the span, and so the point is recorded, at the **first row** (of several
    statements, at the first one that answers): the duration is the time to it,
    and a failure after it is exported as a success. The span never ends, with
    no point, when the query returns no row or is called with values
    (`connection.query(sql, values)`).
  - pg `client.query(new pg.Query(...))`, `pg-cursor` and `pg-query-stream`: the
    span never ends, with no point.
  - A mysql2 `execute()` that throws before sending (an `undefined` parameter)
    leaves its span open in every form.
- A pool that cannot connect sends no query. pg keeps one ERROR connect span
  and one record (below). mysql2: instrumentation-mysql2 starts no span for a
  `pool.query()` / `pool.execute()` (callback or promise) whose pool gets no
  connection, so the helper starts one (owner ruling Q17 of 2026-12-09): an
  ERROR CLIENT span named like the query, with `db.system.name=mysql`,
  `error.type` (`_OTHER` for a refused connection), `server.address`,
  `server.port`, `db.namespace` and the statement as written, one record and one
  point, sampled or not (before: nothing). When the pool did get a connection
  the span is upstream's: never two. A `pool.getConnection()` of yours that
  fails is not a query: no span, no record (your code gets the error). A
  `PoolCluster` query (`cluster.of(...).query()`) whose pool cannot connect is
  not covered either (no span, no record).
- **One span per call (specs/semconv-v1.45 SV12, task SM15).** A query has
  one span and one point. instrumentation-pg also starts `pg-pool.connect` for
  every `pool.connect()` and `pool.query()` and `pg.connect` for every new
  connection; the helper exports them **only when the connect fails**: until
  then they are pending (the call's start time, the caller's context, upstream's
  attributes), and a failure starts the span with them, under your span, failed
  as before (ERROR, `error.type`, a type-only event, one record, sampled or not).
  A pool connect that fails with the error of the `pg.connect` inside it
  (pg-pool hands it on; the same recorded text) is the same failure: one span,
  `pg.connect`, and one record; any other pool failure has its own
  `pg-pool.connect` span. Measured: `pool.query()` 3 CLIENT spans on a new
  connection and 2 on a pooled one before, 1 now; a refused `pool.query()` 2
  ERROR spans and 2 records before, 1 and 1 now. Only the tracer the helper
  binds to instrumentation-pg does this: a span of your own named `pg.connect`
  is exported. Upstream's `ignoreConnectSpans` is not used: it would leave a
  refused `pool.query()` with no span and no record. mysql2 starts no connect
  span: one span per query, callback, promise, `execute()` and pool alike. A
  span started inside a pg connect that then fails is not its child: it has the
  caller's span as parent (a sibling), and with no caller span it is a root of
  its own trace.
- **Row values that cannot be converted** are not a database failure (owner
  ruling of 2026-12-08): the span is Unset, the point a success, there is no
  record, and your callback or promise gets the error.
  - **pg**: an error thrown by a type parser (`types.setTypeParser`, the `types` of
    a client or a query). Checked with pg 8.0.3 to 8.23.1. When the server or the
    connection fails after it in the same call, pg still gives you the
    parser's error; the span is ERROR (`_OTHER`) and the record has the error's type
    and no text. pg (in 8.11.6 and newer, not in 8.10.0) writes a new stack on the error of a promise
    query: for a frozen error, or a thrown value that is no object, that fails,
    you get pg's own `TypeError`, and the query is a failure. A config object with
    a `callback` can be used again and shared: after each `query()` it holds your
    function, not a wrapper. `disable()` and
    `shutdown()` leave three methods of pg's `Query.prototype` patched; they then
    only pass the calls on. With pg's native client, or a pg whose internals the helper does
    not know, the query is a failure as before and one WARN line says so.
  - **mysql2** (2.2.0 or newer; older versions do not catch the error): an error
    thrown by `typeCast`, or a JSON column the driver cannot parse, in a callback,
    promise, `execute` or pool query (the driver calls `typeCast` for `execute` only
    in later 3.x versions). A row packet the driver cannot read is a
    failure, also when the error passes through `typeCast` (`field.string()`,
    `next()`). When nothing shows that the conversion failed (an error object made
    in advance, a thrown string, the driver's error in the `cause` chain or
    appended to the stack, a `cause` without a readable stack), the span is ERROR (`_OTHER`) and the record has no text.
    **Limit:** if your `typeCast` catches the driver's error and throws another one
    without it (`catch { throw new Error('...') }`), nothing is left to tell an
    unreadable packet from a rejected value, and the query is exported as a
    success. Pass the driver's error as `cause`, or do not catch it.
  - **mysql2 before 3.25.0 does not read the rest of the response.** With no query
    waiting it then closes the connection, and the next query fails. A
    query that is already waiting reads the leftover packets and fails. Later
    statements of the same text ran in every test against MySQL 8.4, but the
    driver does not report their result, so their failure is not seen.
    3.25.0 and newer read the whole response, report a later failure and keep the
    connection.
  - **Not covered (accepted gap):** the mysql2 event form. A rejected value is an
    ERROR span (`_OTHER`) and a record with the message of your error: do not put
    the value in it.
  - Cost: about 20 ns per value for pg (a wrapper around each type parser).
- Installing the package also installs `@types/pg` and `@types/pg-pool`
  (runtime dependencies of `@opentelemetry/instrumentation-pg`).

### Redis (`@staffops/otel-helper-redis`)

```js
redisInstrumentation();                              // node-redis and ioredis
redisInstrumentation({ ioredis: true, redis: false });
```

- Spans are named by the command, uppercased (`SET`; connection spans
  `connect`; as Python and Go), with `db.system.name=redis`, `db.operation.name`,
  `server.address`/`server.port` and `db.query.text` as the command and one
  `?` per argument (`SET ? ?`): **no keys, values or `AUTH` passwords**. In
  the legacy-keys mode (the default; `OTEL_SEMCONV_STABILITY_OPT_IN` without
  `database`, or with `database/dup`) the legacy `db.system` and
  `db.statement` (the same `SET ? ?`) are written too, as Python.
- `db.operation.name` is the command **as the client provides it**, not
  normalized: node-redis `SET`, `MULTI`, `PIPELINE`; ioredis `set`,
  `MULTI set`, `PIPELINE set` (Go `set`, Python `SET`; none on Go and Python
  pipeline spans). Semconv recommends
  capturing it "as provided by the application without attempting to do any
  case normalization"; group by the span name (always uppercased) or compare
  case-insensitively when one dashboard mixes both clients.
- One span per command, also for an ioredis command issued before the
  connection is `ready` (queued offline, then replayed by ioredis): the span
  starts when your code issues the command and so includes the wait for the
  connection; a command ioredis resends after a reconnect stays one span too.
- MULTI and pipelines: one span per command.
- **Connection spans (specs/semconv-v1.45 SV12, task SM15, owner ruling Q16 of
  2026-12-09):** node-redis has one `connect` span for `client.connect()`
  (ERROR with one record when it fails) and none for its reconnects. ioredis's
  own connection work — the `connect` of the constructor, a lazy connect and
  every reconnect attempt, and the commands it sends to a new connection
  (`HELLO`, `CLIENT`, the `INFO` of the ready check) — is held back until the
  client's next command of the application: dropped when it succeeds, exported
  with its start times and errors when it fails (one record, the command's).
  Before, the first command of a connection had `connect HELLO CLIENT CLIENT
  INFO` next to it; now it has its span only. A failure ioredis does not go on
  after (a wrong password: one record) is exported at once, with the spans held
  so far, also when no command follows. An explicit `client.connect()` of yours
  keeps its `connect` span. A client keeps at most 16 held spans (the oldest
  leave first: a refused server with many reconnect attempts shows the last 16;
  a held span that has not ended is never dropped). The connection work is
  shared by the commands queued on it: the first of them to end decides. The
  held spans are exported as ioredis started them, roots of their own traces
  (no caller span), not children of the command.
  The spans are recognized by the helper's wrappers (ioredis's frames in the
  stack), never by name or attributes; in a bundle without those frames a
  connect is exported as before. A Cluster client's topology questions
  (`CLUSTER SLOTS`) and its `ASKING` are not held.
- `error.type` and `db.response.status_code` are the Redis reply code
  (`WRONGTYPE`, `ERR`, `NOAUTH`); without one (`connect ECONNREFUSED`,
  `Connection is closed.`) `error.type` is `_OTHER` and
  `db.response.status_code` is absent.
- The failure record (ADR-014, A52) has `db.system.name=redis`, these two keys,
  the stack and the server's text without the arguments it quotes
  (`ERR unknown command 'X', with args beginning with: ?`) and without
  credentials, at most 4096 characters. One per failed command. node-redis only:
  when a whole `MULTI` or pipeline rejects with one error (`execAsPipeline()`
  with any failed command, a lost connection), one record, on the first span. An
  ioredis pipeline gives each command its own error, so a pipeline of 50 on a
  lost connection writes 50 records. None for a missing key and for a node-redis
  command your `abortSignal` aborted. node-redis 2 and 3: no `exception` event
  and no stack.
- No record for what ioredis sends on its own and goes on without: `HELLO`,
  `CLIENT SETINFO`, `CLIENT SETNAME`, `READONLY`, an `AUTH` the server did not
  need, the `INFO` of the ready check when the user may not run it, and a
  Cluster client's `CLUSTER SLOTS`, `CLUSTER INFO` and `ASKING`. The same command
  from your code writes one. The helper tells them apart by ioredis's frames in
  the stack; in a bundle it cannot, and writes the record.
- **Cluster clients:** one record when your call fails, with the error it
  rejects with; none when the client follows a `MOVED`, `ASK` or `TRYAGAIN` and
  the call succeeds. ioredis has one span per command, with the final result.
  node-redis has one per node attempt, and a redirected one stays ERROR with its
  event. A call that reaches no node has no span, and an ioredis pipeline then
  has one record for all its commands; it has no `db.operation.name` and is in
  the context you made the call in. A command sent to every shard (`FLUSHALL`)
  has one record, however many shards fail. Limits: `@redis/client` before 5.1.1 (`redis` 4 too) hides its redirect loop, so each redirected
  attempt writes a record, and before 6.2.0 a node-redis cluster call that
  reaches no node writes none. The commands of a cluster `multi()` of `redis` 4
  have no span and no record (the contrib's patch breaks that method, so the
  helper leaves it out). ioredis with `enableAutoPipelining`: a Cluster call
  on a client that never connected writes none, and calls ioredis put in one
  pipeline share one record when the client is closed.
- **A script that is not loaded yet** (node-redis `defineScript`): the client
  sends `EVALSHA`, gets `NOSCRIPT` and sends `EVAL`. Your call returns the value,
  but the first command failed: one ERROR span and one record per first use after
  a server restart or a failover. Recognise it by
  `db.response.status_code=NOSCRIPT`.
- An ioredis command on a closed connection, or on one that is down with
  `enableOfflineQueue: false`, has an ERROR span and a record; the contrib alone
  never ends that span.
- No Redis metrics in Node.js (Go emits pool metrics).
- **ioredis connection handshakes are root traces.** ioredis traces `connect`
  and its handshake commands (`HELLO`, `CLIENT`, `INFO`, plus `AUTH`/`SELECT`
  when configured; Cluster `CLUSTER SLOTS` refreshes, Sentinel queries) on
  every connect and reconnect, each as its own trace. While the server is
  down, each retry emits one OK `connect` root; the handshake roots are ERROR
  when the server rejects the auth or is loading. Mitigations: wrap the
  client's lifetime in a span of your own, or drop those root spans at the
  Collector (below).

A Collector filter for the ioredis handshake roots — **not part of any
shipped Collector configuration**. It matches by name on root spans, so it
also drops node-redis's root `connect` span and your own root-level `INFO`,
`CLIENT`, `SELECT` … calls made outside a request:

```yaml
processors:
  filter/ioredis-handshake:
    error_mode: ignore
    traces:
      span:
        - >-
          IsRootSpan()
          and attributes["db.system.name"] == "redis"
          and IsMatch(name, "^(connect|HELLO|CLIENT|INFO|AUTH|SELECT|READONLY|CLUSTER|SENTINEL)$")
```

Put it before tail sampling in the traces pipeline (checked 2026-11-03 with
collector-contrib 0.160.0: root `connect` and `INFO` dropped, a child `INFO`
and a root `SET` kept). `db.system.name` is on every Redis span, whatever
`OTEL_SEMCONV_STABILITY_OPT_IN` says; check the names your clients emit
first.

### AWS SDK v3 (`@staffops/otel-helper-aws`)

```js
awsInstrumentation(); // no options yet: any key throws a TypeError

const { S3Client, PutObjectCommand } = require('@aws-sdk/client-s3');
```

- One span per `send()`, retries included, named `<Service>.<Operation>` for
  every service (`SQS.SendMessage`, `SNS.Publish`, `Lambda.Invoke`; since
  contract task A30 — the contrib names messaging calls `<queue> send`;
  Bedrock GenAI spans keep their name). Kind: PRODUCER on SQS/SNS send and
  publish, CONSUMER on SQS receive, CLIENT otherwise. The legacy
  `rpc.system=aws-api`, `rpc.service`, `rpc.method` by default, as Go and
  Python (`OTEL_SEMCONV_STABILITY_OPT_IN=http,rpc`: `rpc.system.name` and
  `rpc.method=<Service>/<Operation>`; `http,rpc/dup`: both, `rpc.method`
  holding `<Service>/<Operation>`), `cloud.region`, `aws.region`,
  `aws.request_id`, and the service attributes. SQS and SNS spans carry
  `messaging.system.name` (`aws.sqs`, `aws.sns`), `messaging.operation.name` =
  the AWS operation and, on SQS, the queue URL as `aws.sqs.queue.url` (and
  `url.full`); the older `messaging.system` (`aws_sqs`, `aws.sns`) stays next to
  it unless `OTEL_SEMCONV_STABILITY_OPT_IN` holds `messaging` without
  `messaging/dup` (`http,messaging`). The destination is
  `messaging.destination.name` (the queue name, the topic ARN); the contrib's
  `messaging.destination` and `messaging.destination_kind` are never written. No
  `server.address`/`server.port` on Node.js AWS spans (the contrib does not
  see the endpoint; a documented gap).
- **No HTTP span under it**, and the SDK's own requests are not counted in
  `http.client.request.duration`.
- Never recorded: credentials, request and response bodies, DynamoDB
  `item_collection_metrics`, an SNS phone number (`phone_number:**` in the
  attributes and span name). An SNS `InvalidParameter` error quotes the
  number in its text, so it is in the failure record.
- The failure record (ADR-014, A53), one per `send()`, retries included, has
  `error.type`, the RPC keys of the span, `db.system.name` on DynamoDB,
  `http.response.status_code`, `aws.request_id`, the stack and the error text,
  at most 4096 characters. Credentials, signatures, session tokens and signed
  URL parameters in it are `REDACTED`, and a response body quoted in a parse
  error is dropped; a request value the service quotes stays: treat the log pipeline as sensitive. None for a call your
  `abortSignal` aborted; `AbortSignal.timeout()` is a failure.
- `error.type` is the AWS error code (`NoSuchKey`, `ThrottlingException`);
  a body-less service error (an S3 `HEAD` 403) gives the status name
  (`Forbidden`), a transport error its Node `code` (`ECONNREFUSED`) or `Error`,
  anything else `_OTHER`. The status has no description. A Lambda function error
  (`FunctionError: Unhandled`) is a successful AWS call: not an ERROR span.
- A client built before `setup()` is instrumented. ES module apps need no
  loader hooks for the AWS SDK.
- **A streamed S3 `Body` runs its listeners in the SDK's suppressed HTTP
  context**: a traced call made there records nothing. Save the context first:

```js
const { context } = require('@opentelemetry/api');

const { Body } = await s3.send(new GetObjectCommand({ Bucket, Key }));
const saved = context.active();
Body.on('end', () => context.with(saved, () => notifyDone())); // notifyDone()'s fetch is traced
```

- Presigning (`getSignedUrl` of `@aws-sdk/s3-request-presigner`) records a
  CLIENT span (`S3.GetObject`) with no request behind it. Drop it at the
  Collector if it matters.

### MongoDB (`@staffops/otel-helper-mongo`)

Not released yet: the package is in the tree (task MT6 of
[specs/mongodb-instrumentation](https://github.com/StaffOps/otel-libs/blob/main/specs/mongodb-instrumentation/design.md))
and ships with the next Node.js release. The driver `mongodb` 7.0 to 7.10 is
your app's dependency.

```js
const { setup } = require('@staffops/otel-helper');
const { mongoInstrumentation } = require('@staffops/otel-helper-mongo');

setup({ instrumentations: [mongoInstrumentation()] }); // { metricTarget: false } for a database-per-tenant schema

const { MongoClient } = require('mongodb');
const client = new MongoClient(process.env.MONGO_URL);
await client.db('shop').collection('orders').findOne({ _id: 1 }); // span "find orders"
```

What you get per call:

| Call | Spans | `db.operation.name` |
|---|---|---|
| `findOne`, `find().toArray()` (one batch) | 1 | `find` |
| `find().toArray()` over three batches | `find` + 2 `getMore` siblings, linked to the `find` span | `find`, `getMore` |
| `insertOne` / `insertMany` (any size, any number of server batches) | 1 | `insert` |
| `bulkWrite([insertOne, insertOne])` / `[updateOne, updateMany]` | 1 | `insert` / `bulkWrite` |
| `client.bulkWrite(models)` | 1, `bulkWrite admin` | `bulkWrite` |
| `countDocuments` / `estimatedDocumentCount` | 1 | `aggregate` / `count` |
| `db.command({ ping: 1 })` | 1 | `ping` |
| `session.commitTransaction()`, retried by the driver | 1 | `commitTransaction` |
| `watch()` then the first `tryNext()` | `aggregate` + `getMore` (the stream's first iteration sends both; `watch()` alone sends nothing) | |
| closing a cursor, ending a session or the client | 0 (`killCursors`, `endSessions`) | |

- A find recovered by a retry is **one** span, Unset, with one event
  `otelhelper.db.attempt_failed` (`error.type`, `db.response.status_code`, the
  failed attempt's `network.peer.*`). A failed call is ERROR without a
  description, `error.type` = `db.response.status_code` = the server code
  (`11000`, `2`), else the error's name; one ERROR record in the span's context
  carries the server's message and the stack (none of the documents; no text at
  all for `createUser` and the other sensitive commands).
- Cancel with an `AbortSignal` (`{ signal }`): the span ends Unset, without a
  record. A timeout is a failure: `timeoutMS` on drivers 7.0 to 7.7
  (`MongoOperationTimeoutError`; mongodb 7.8 and later ignore `timeoutMS`),
  `socketTimeoutMS` (`MongoNetworkTimeoutError`), `maxTimeMS` (code `50`).
- Find MongoDB failures in Loki with `{service_name="…"} | db_system_name="mongodb"`
  (scope `StaffOps.OtelHelper.Mongo`), and the slow calls with
  `histogram_quantile(0.99, sum by (le, db_operation_name, db_collection_name) (rate(db_client_operation_duration_seconds_bucket{db_system_name="mongodb"}[5m])))`.
  Dashboards that show `getMore` should group or exclude it: an idle change
  stream sends one per await period.
- `network.peer.*`, the attempt events and the cursor ids come from the patched
  `Connection.prototype.command`; the driver's command monitoring
  (`monitorCommands`) is left as you set it. Require the driver after `mongoInstrumentation()`: a driver
  required earlier is patched on the first enable only when no other
  instrumentation existed when it was loaded (else it stays unpatched, silently;
  the shared require hook caches the file).
- The version gate: another driver version writes
  `otelhelper: @staffops/otel-helper-mongo: MongoDB is not instrumented: the mongodb driver 6.22.0 is outside the tested versions 7.0 to 7.10; the application is not affected`
  and patches nothing.
- `server.address` is the address you configured, the same on every span of
  the client (`db.example.com`, `a.example.com,b.example.com`,
  `mongodb+srv://cluster.example.com`); the member that answered is
  `network.peer.address`. Host names are lower case (the driver lower-cases
  them; Go keeps the case).
- Gaps (recorded in the package README and the root "Known emitted-telemetry
  gaps"): no exemplars; `Collection.bulkWrite` / `insertMany` on a client that
  is not connected yet connect before the span starts; cursor ids above 2^53
  lose precision on the span (the link keeps the exact id); a bundled driver is
  not patched.

---

## 10. Metrics without a Collector (Prometheus `/metrics`)

Without a metrics endpoint the helper serves `GET`/`HEAD /metrics` on port
9464 (dual-stack `::`; `OTEL_HELPER_METRICS_PORT`). The listener does not
keep the process alive.

The standard `OTEL_EXPORTER_PROMETHEUS_PORT` beats `OTEL_HELPER_METRICS_PORT`
(`prometheusMetricsPort` still wins; `0` = no listener), and
`OTEL_EXPORTER_PROMETHEUS_HOST` sets the bind address — an IP literal or
`localhost` (`127.0.0.1`), reported as `Resolved.prometheusMetricsHost` (`''`
= every interface). Unset binds every interface, not the spec default
`localhost`, so a scraper in another pod reaches it; an invalid value is
warned and every interface is used. Neither variable turns the listener on,
and an address the host does not own is reported like a busy port (A29).

### Choosing exporters

| `OTEL_METRICS_EXPORTER` (or `metricExporters`) | Result |
|---|---|
| unset, no metrics endpoint | `prometheus` |
| unset, metrics endpoint set | `otlp` |
| `otlp,prometheus` | both |
| `console` | the SDK console exporter (debugging) |
| `none` | no metrics |

An env `otlp` without an endpoint warns and falls back; a code `otlp` without
one throws.

### Serving `/metrics` from your own server

```js
const { metricsHandler, setup } = require('@staffops/otel-helper');
setup({ prometheusMetricsPort: 0 }); // or OTEL_HELPER_METRICS_PORT=0: no helper listener

app.get('/metrics', metricsHandler()); // express; also (req, res) of node:http
```

| State | `metricsHandler()` answers |
|---|---|
| Before `setup()`, after a failed one, after `shutdown()`, or the global MeterProvider is not the helper's | 503 |
| Prometheus deliberately off (`OTEL_SDK_DISABLED=true`, or the exporters exclude `prometheus`) | 200, empty body |
| Otherwise | 200, exposition format 0.0.4 |

Attribute names that become the same label (`a.b` and `a_b`) are written as one
label, the values joined with `;` in the order of the attribute names:
`a.b="y"` and `a_b="x"` give `a_b="y;x"`, as in Go, Python and .NET. The same on
`target_info`.

A busy port does not fail `setup()`: the helper reports
`the /metrics listener could not bind port <n>; …` and the mounted handler
keeps working. Under `cluster` see [§13](#cluster-and-pm2); in a worker
thread the listener is not started ([§13](#worker-threads)).

---

## 11. OTLP endpoint, protocol, TLS and exporter options

All of these follow the shared contract; the variable table is in the
[README](README.md#otlp-export). In code:

```js
setup({
  otelEndpoint: 'https://otel-collector.example.com:4317', // all signals
  // Per-signal, wins for traces. gRPC uses only scheme://host:port (a path
  // is ignored); http/protobuf would use the whole URL as written.
  tracesEndpoint: 'https://traces.example.com:4317',
  otlpProtocol: 'grpc',            // or 'http/protobuf'
  exportTimeoutMs: 5000,           // integer in [1, 86 400 000]
  compression: 'gzip',             // or 'none'
});
```

- `http/protobuf`: `/v1/<signal>` is appended to the generic endpoint (a path
  prefix is kept, as written); per-signal endpoints are used as-is, path
  included.
- `grpc`: only `scheme://host:port` of any endpoint is used; a path (other
  than `/`) is ignored and warned once per variable, naming the variable only
  (`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://c:4317/v1/traces` exports to
  `c:4317`; contract task A29, the same warning in Go and Python).
- Headers come from `OTEL_EXPORTER_OTLP[_<SIGNAL>]_HEADERS` only (no code
  option); put credentials there, never in the URL.
- gRPC over TLS needs a DNS name on Node.js 26 (an IP literal fails the
  handshake; warned on every version).
- An endpoint answering `Retry-After: 0` makes the SDK retry print Node's
  `TimeoutNegativeWarning` (see [Troubleshooting](#troubleshooting)).
- Redirects are refused (contract task A31): an `http/protobuf` export
  answered with a `3xx` fails (the exporter's transport never follows one,
  and does not retry it), and the helper writes one ERROR per process,
  signal and status code on the diagnostics sink:
  `otelhelper: the OTLP endpoint for traces answered HTTP 307 (a redirect); redirects are not followed, so these traces are not exported: configure the final endpoint URL signal=traces status=307`.
  The `Location` value is never written. Configure the final endpoint URL.
  When the failed export is the final flush, `shutdown()` rejects, as for any
  failed flush, with an `AggregateError` such as `shutdown(): TracerProvider failed
  to shut down (first: Temporary Redirect)`; its errors carry the HTTP status as
  `code`. The response body of a `3xx` (redirectors often repeat the
  `Location` there, `Redirecting to <url>`) never reaches a caller: the
  helper replaces the error's `data` with `<response body omitted: N characters>`
  before the processor, `shutdown()` or a logger sees it.
  gRPC (task A51): `@grpc/grpc-js` never follows a redirect either; an
  HTTP/2 `3xx` answer fails the export with code 2 `UNKNOWN`
  (`Received HTTP status code 307`), not retried, and the same wrapper
  writes the same ERROR line once per process, signal and status. The
  `Location` is not in grpc-js's text and is never written. An `UNAVAILABLE`
  or any other status writes no line.

---

## 12. `SetupOptions` and `Resolved` reference

Code values win over the environment, whatever the value. An invalid value
throws a `TypeError` naming the option, before anything is installed.

| Option | Type | Environment equivalent (— = code only) |
|---|---|---|
| `serviceName` | string | `OTEL_SERVICE_NAME` |
| `environment` | string | `deployment.environment.name` in `OTEL_RESOURCE_ATTRIBUTES` |
| `resourceAttributes` | `Record<string, string>` | `OTEL_RESOURCE_ATTRIBUTES` (each key wins) |
| `otelEndpoint`, `tracesEndpoint`, `metricsEndpoint`, `logsEndpoint` | string | `OTEL_EXPORTER_OTLP[_<SIGNAL>]_ENDPOINT` |
| `otlpProtocol` | `'grpc'` \| `'http/protobuf'` | `OTEL_EXPORTER_OTLP_PROTOCOL` |
| `insecure` | boolean | `OTEL_EXPORTER_OTLP_INSECURE` |
| `exportTimeoutMs` | integer ms | `OTEL_EXPORTER_OTLP_TIMEOUT` |
| `compression` | `'gzip'` \| `'none'` | `OTEL_EXPORTER_OTLP_COMPRESSION` |
| `metricExporters` | `string[]` (`[]` or `['none']` = off) | `OTEL_METRICS_EXPORTER` |
| `exportIntervalMs` | integer ms in [1, 2^31-1] | `OTEL_METRIC_EXPORT_INTERVAL` |
| `prometheusMetricsPort` | integer in [0, 65535] (`0` = no listener) | `OTEL_HELPER_METRICS_PORT` |
| `disabledMetrics` | `string[]` of globs | `OTEL_HELPER_DISABLED_METRICS` |
| `disabledSignals` | `('traces' \| 'metrics' \| 'logs')[]` | `OTEL_HELPER_DISABLED_SIGNALS` (deprecated; prefer `OTEL_<SIGNAL>_EXPORTER=none`). `'traces'` installs a no-op tracer, unless a foreign TracerProvider is kept (`inactiveSignals` lists `traces`): roots carry no trace context, an inbound one passes on unchanged, and the app's own `spanProcessors` receive no spans; `OTEL_TRACES_EXPORTER=none` keeps an SDK provider that samples and propagates roots |
| `sampleRatio` | number in [0, 1] | `OTEL_TRACES_SAMPLER=parentbased_traceidratio` + `_ARG` |
| `healthPaths` | `string[]` | — |
| `disabledTracers` | `string[]` of tracer-name globs | — (code only; [Kiota](#generated-clients-that-trace-on-their-own-kiota-disabledtracers)) |
| `debug` | boolean | `OTEL_HELPER_DEBUG_LEVEL` |
| `minimumLogLevel` | `'debug'` \| `'info'` \| `'warn'` \| `'error'` | — |
| `installDiagLogger` | boolean (default `true`) | — (`OTEL_LOG_LEVEL` sets its level) |
| `instrumentations` | `Instrumentation[]` | — |
| `replaceGlobals` | boolean (default `false`) | — (code only; [§13](#foreign-globals-and-replaceglobals)) |
| `spanProcessors` | `SpanProcessor[]` | — (tests and advanced use: added after the helper's own) |

`setup()` returns a frozen `Resolved` with the effective values, whatever set
them: `serviceName`, `environment` (`undefined` when absent),
`serviceInstanceId`, `debug`, `logLevel`, `otlp` (endpoint per signal),
`sdkDisabled`, `tracesExporters`, `metricExporters`, `logsExporters`,
`metricExportIntervalMs`, `prometheusMetricsPort`, `disabledMetrics`,
`sampler`, `propagators`, `healthPaths` and `inactiveSignals`. Headers are
never part of it (secrets).

---

## 13. Lifecycle: setup, shutdown, SIGTERM, cluster, worker threads

### Setup

- **Synchronous**, so it works from a `--require` preload.
- **Idempotent.** While a setup is active, later calls return its result and
  ignore their options (warned when they pass any). After `/register` ran, an app's own
  `setup({...})` is ignored the same way: preload your own file instead.
- **All-or-nothing.** A failure after the options were resolved releases
  everything that call built, leaves the globals as they were and is
  **thrown**; catch it to run without telemetry, or call `setup()` again.
  `/register` reports the failure instead of throwing.

```js
try {
  setup();
} catch (err) {
  console.error('telemetry disabled:', err.message); // the app keeps running
}
```

### Shutdown and SIGTERM

`shutdown(timeoutMs = 30000)` flushes the trace, metric and log providers
concurrently under one deadline, disables the instrumentations and stops the
`/metrics` listener. The first call's promise is cached; later calls return
it. It rejects with an `AggregateError` naming the providers that failed, or
an `Error` when the deadline passed.

**The helper installs no signal handler.** Node's default `SIGTERM` action
kills the process without flushing; handle it yourself:

```js
process.once('SIGTERM', () => { shutdown().finally(() => process.exit(0)); });
```

- **Keep `process.exit()` in `.finally`.** The deadline bounds the promise,
  not the process: a provider still exporting, or any other open handle
  (a server, a timer), can keep the process alive after it settles.
- The deadline timer keeps the process alive until the promise settles, so a
  provider that hangs keeps a process **up to `timeoutMs`** (default 30 s)
  after `shutdown()` — pass a deadline inside your grace period
  (`shutdown(5000)` under `docker stop`'s 10 s).
- Stop accepting work first (close the server, stop the worker loop), then
  shut down; the examples drain for at most 4 s, then call `shutdown(5000)`.
- `process.once` on purpose: a second signal gets Node's default action and
  exits at once, without the flush.
- A process that ends on its own is flushed by the helper's `beforeExit`
  listener ([§4](#short-lived-jobs-and-scripts)); `process.exit()` and
  signals skip it, so `await shutdown()` before `process.exit()` and keep the
  SIGTERM handler.

### Setup after shutdown

`setup()` after `shutdown()` rebuilds all three signals and points the
helper's forwarding providers at the new ones: tracers, meters, instruments
and loggers obtained earlier keep working (Go keeps earlier tracers on the
old provider; Python cannot re-enable traces and metrics).

- **Await `shutdown()` before calling `setup()` again.** A re-setup in the
  same tick can find the `/metrics` port still bound (`EADDRINUSE` reported on
  stderr), and it moves the observable and batch callbacks to the new
  provider, so the old provider's final export loses them.
- After `shutdown()` the helper's forwarders stay the API globals (pointing
  at nothing). To register **your own** TracerProvider, MeterProvider,
  LoggerProvider or propagator afterwards, call `trace.disable()`,
  `metrics.disable()`, `logs.disable()` or `propagation.disable()` first: the
  OpenTelemetry API refuses a second registration (Go allows it).

### Foreign globals and `replaceGlobals`

When another SDK or library registered a global TracerProvider,
MeterProvider, LoggerProvider or propagator before `setup()`, the helper
**keeps it** and warns:

```text
otelhelper: a global TracerProvider is already registered; the helper does not replace it and its traces are inactive signal=traces
```

- `Resolved.inactiveSignals` lists `traces` / `metrics` whose global provider
  is not the helper's (Node.js only). It covers global ownership only: a
  signal whose exporter failed to build is reported on stderr, not listed. A
  foreign LoggerProvider lists nothing: `createLogger()` still exports
  through the helper.
- The instrumentations bind to the foreign provider, so the helper's health
  drop and gRPC span-status rule do not apply to their spans (the RPC keys of
  [§3](#3-grpc) do). A span of yours that does not record, such as the one
  object a no-op provider returns for every call, is never modified: the helper
  puts an object of the call in front of it, and a failed call still writes its
  record. `trace.getActiveSpan()` then returns that object, not yours; its
  members and `instanceof` work; `===` does not, nor does your own code reading
  a private field (`#x`) of it.
- `/metrics` answers 503 while the MeterProvider is foreign.
- `setup({ replaceGlobals: true })` replaces the providers and the propagator
  (one INFO line each) — **never the context manager** (your asynchronous
  context depends on it; reported once). Tracers your app took from the
  replaced provider before `setup()` stay on it.

### Observable callbacks across re-setups

Callbacks registered on a meter from the global provider (`getMeter()`) move
to every new provider until you remove them. In tests,
`@staffops/otel-helper/testing` `reset()` discards them
([§15](#15-testing-your-app)).

### cluster and pm2

Each worker is a separate process with its own SDK; the primary does no app
work.

- **Every worker calls `setup()` itself**: at the top of the worker branch,
  or with `--import`/`--require @staffops/otel-helper/register` in the
  worker's `execArgv` (pm2: `node_args`). Never rely on the primary's.
- **Do not set up in the primary.** Any preload on the primary's command line
  (`node --import …/register primary.js`, or `NODE_OPTIONS=--require …/register`)
  sets up in the primary too: it then owns the metrics port and every worker
  reports `EADDRINUSE`. Start the primary without a preload and give it to
  the workers only:
  `cluster.setupPrimary({ execArgv: ['--import', '@staffops/otel-helper/register'] })`
  (checked: the worker is set up, the primary is not).
- **Leave `service.instance.id` unset**: each worker generates its own. An
  explicit one is warned per worker, unless you give each worker a different
  value. A restarted worker is a new process with a **new
  `service.instance.id`**, so new series appear after every restart.
- **Metrics, option 1 — a per-worker port from a stable slot** owned by the
  primary, re-forked on its slot only after an unexpected exit:

```js
const cluster = require('node:cluster');
const BASE = 9464;
let shuttingDown = false;

function fork(slot) {
  const w = cluster.fork({ OTEL_HELPER_METRICS_PORT: String(BASE + slot) });
  w.on('exit', () => { if (!w.exitedAfterDisconnect && !shuttingDown) fork(slot); });
}

if (cluster.isPrimary) {
  for (let slot = 0; slot < 4; slot++) fork(slot);
  process.once('SIGTERM', () => {
    shuttingDown = true;
    for (const w of Object.values(cluster.workers)) w.disconnect();
  });
} else {
  const { setup, shutdown } = require('@staffops/otel-helper');
  setup();
  require('./server');
  // disconnect() closes the worker's servers and IPC channel but sends no
  // signal: flush then. pm2 and process-group signals (Ctrl-C) reach the
  // worker directly: flush on those too.
  const flush = () => { shutdown().finally(() => process.exit(0)); };
  process.once('disconnect', flush);
  process.once('SIGTERM', flush);
  process.once('SIGINT', flush);
}
```

  A worker with nothing else open also ends on its own after `disconnect()`
  and is flushed by the helper's `beforeExit` listener; the handlers cover a
  worker that a timer, a pool or a socket keeps alive.

  Scrape one target per slot. Under pm2 use
  `BASE + Number(process.env.NODE_APP_INSTANCE)`. **Never `BASE +
  cluster.worker.id`**: worker ids are never reused, so a restarted worker
  moves to a port nobody scrapes and its metrics are lost silently. Each
  worker still logs `cluster worker serving /metrics on port <n>: if several
  workers use this port, …` once — expected on a per-worker port.
- **Metrics, option 2 — OTLP only**: set a metrics endpoint and leave
  `prometheus` out of `OTEL_METRICS_EXPORTER`. No listener starts; the
  Collector receives every worker's series, told apart by
  `service.instance.id`.
- **Never one shared 9464**: each scrape reaches one random worker.

pm2's cluster mode is built on `node:cluster`; it is not tested in this
repository. pm2 signals the workers itself (`SIGINT`, then `SIGKILL` after
`kill_timeout`, 1600 ms by default): raise `kill_timeout` above your
`shutdown()` deadline, or the flush is killed.

### Worker threads

- A worker thread is **not flushed when it ends** (the helper's `beforeExit`
  flush is the main thread's): a worker that called `setup()` must
  `await shutdown()` before its last task returns.
- A preload runs again in every **file-based** worker thread
  (`new Worker('./job.js')`), with `--import` and `--require` alike; in an
  `eval` worker (`new Worker(code, { eval: true })`) only `--require` runs
  (checked on Node 22.15.0, 24 and 26). In a worker,
  `@staffops/otel-helper/register` installs the hooks only, silently, and
  does not call `setup()`; a custom preload must check
  `require('node:worker_threads').isMainThread` before calling `setup()`
  ([§1](#1-getting-started)).
- Each thread has its own OpenTelemetry API globals: without its own
  `setup()`, what a worker thread records goes nowhere. A worker that wants
  telemetry calls `setup()` itself. It gets its own providers and **no `/metrics` listener**
  (one line on stderr; the main thread owns the port): export its metrics
  over OTLP or mount `metricsHandler()` on a server of that thread.
- `setup()` briefly hides the helper-owned OTLP variables from `process.env`
  while it builds the exporters; a worker started with `env: SHARE_ENV`
  during that window would see them missing. Start workers after `setup()`.

---

## 14. Validation and diagnostics

| Input | On error |
|---|---|
| A `setup()` option (wrong type, `sampleRatio` outside [0, 1], port outside [0, 65535], unknown exporter or signal, `insecure` contradicting a code URL, `http/json`) | `TypeError` naming the option; nothing is installed |
| An environment variable | one line on stderr naming the variable, fallback to the next level |
| A deprecated variable | one line per process naming the replacement |
| A failure of the helper's own code that it contains (task A70): the undici URL redaction, the unpatched-module detectors, a span it cannot patch, a record it cannot write, a winston logger it cannot wrap | one WARN line per process, site and error type, `error_type=<class name>` only (never the error's text); at most 128 pairs per copy of the helper, then one line saying further ones are not reported. The application's call is unaffected. A failed URL redaction (the undici hook, or the query bound of instrumentation-http) fails closed (coordinator decision 2026-12-09): `url.full` keeps scheme, host, port and path then `?REDACTED`, `url.query` is `REDACTED`, an unreadable value `REDACTED`; the request itself is unaffected |
| An OpenTelemetry SDK message | stderr through the helper's `DiagLogger`, level `OTEL_LOG_LEVEL` (default WARN), with the redaction described below |
| An opt-in package report (`setConfig()` ignored, a library that does not load or resolve) or a `/metrics` collection error | one helper line on stderr (WARN, or ERROR for a collection error); the debug-level ones only with `OTEL_LOG_LEVEL=debug` |

Lines start with `otelhelper:` and are written to `process.stderr` directly
(never `console.*`), so an app that patches `console` does not change them.
The helper's own lines never print header values, client keys, certificate
paths or URL credentials. A forwarded SDK message (`opentelemetry diag`) is
text the helper did not write, so it is cleaned in three layers before it is
written (a message that cannot be rendered — a throwing getter or
`inspect.custom` — is written as `<diag message could not be rendered>`):
(1) the response body of an exporter error (`OTLPExporterError` `data`, a raw
response buffer) is replaced by its size — a collector or proxy that echoes
the request would otherwise print every header; (2) the values of
`OTEL_EXPORTER_OTLP_HEADERS` and `OTEL_EXPORTER_OTLP_<SIGNAL>_HEADERS`, and
each space-separated part of them (the token of `Bearer <token>`), 4
characters or more, raw and percent-decoded — plain, JSON-escaped once and
twice, HTML-escaped JSON (and that JSON-escaped again), form-encoded and
`util.inspect`-escaped — are replaced by `<redacted>` wherever they appear, in
one pass over marked spans (a value contained in, or overlapping, another
never leaves a part of it; a value `prod` also masks `prod` in a host name; a
leading `Bearer`/`Basic`/`Digest`/`Negotiate` is not masked on its own). The
values are those `setup()` built the exporters with plus the variables'
current values: deleting them after `setup()` does not unmask what is sent;
(layers (1) and (2) are the contract rule every language applies, design D1
row "SDK error text: response bodies and header values", A29; Go in its OTel
error handler, Python in a filter on the exporter loggers)
(3) URL userinfo, query and fragment, `Bearer`/`Basic`/`Digest` credentials,
whole `Cookie`/`Set-Cookie` values (up to a line end or a comma) and the
values of `name: value` / `name=value` pairs whose name contains `key`,
`token`, `secret`, `password`/`passwd`, `pwd`, `jwt`, `auth`, `cookie`,
`team`, `credential`, `session` or `signature` (plain, JSON, escaped-JSON and
`util.inspect` forms) are redacted. A status word — `(un)authenticated`,
`(un)authorized`, unquoted and followed by `:` — is never a credential name,
so the text after it is scanned like any other: `16 UNAUTHENTICATED: denied`
stays readable and `unauthorized: token=x` becomes `unauthorized:
token=<redacted>`. A credential name in value position is a name, not a
value: `Authorization: x-api-key: v` becomes `Authorization: x-api-key:
<redacted>`. A quoted value the text cuts open is redacted to the end. The text is
redacted before it is cut at 2048 characters.

What this does not cover: layer 3 is pattern-based, so a secret that is not
an OTLP header value, under a name outside that list, in some other SDK
message, is not recognised; and in a `Set-Cookie` value joined to the next
cookie by a comma, the pairs after the comma are kept unless their names are
in the list. Known pattern limits: a name right after a letter and an
escaped quote (`a\"token\":…`) is not matched; a `"` inside a secret value
ends the value there, so the rest of it is kept; escaped separators
(`token\=…`, `token\:…`) are not separators; an unquoted value ends at
whitespace, so when another `name: ` sits between a credential name and the
secret (`Authorization: x-custom: …`), the secret is kept; and a quoted value with no
closing quote is redacted to the end of the scanned text, which can remove
more than the secret (the safe direction). Exporter errors — the case that carried request headers, logged
at ERROR, so also at the default WARN — have their bodies dropped by layer 1
at every level. DEBUG and VERBOSE add SDK detail (the items being exported,
configuration objects) that only layer 3 inspects, by pattern: keep
`OTEL_LOG_LEVEL` at WARN or ERROR in production. Call `setup()` where a startup failure is visible, not lazily
inside a request. `installDiagLogger: false` leaves `diag` to your own
logger.

---

## 15. Testing your app

`@staffops/otel-helper/testing` (tests only — never in production code):

```js
const { test, beforeEach } = require('node:test');
const { setup } = require('@staffops/otel-helper');
const { reset, setDiagnosticSink, getResource } = require('@staffops/otel-helper/testing');

beforeEach(() => reset()); // forget the active setup, the globals it owns, "warned once" state and the sink

test('warns without a service name', () => {
  const lines = [];
  setDiagnosticSink((message) => lines.push(message));
  setup({ metricExporters: [] });
  // assert on lines, getResource().attributes ...
});
```

`reset()` unregisters only the globals the helper still owns and discards the
forwarding providers, so tracers, meters and callbacks of one test never
reach the next. To assert on spans, pass an in-memory exporter (SDK 3.0
processors take an options object). `@opentelemetry/sdk-trace` comes with the
helper, but require it from your tests only after adding it to your own
`devDependencies` (at the helper's `~3.0.0`), so the copy you load is one you
declared:

```js
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');

const exporter = new InMemorySpanExporter();
setup({ serviceName: 'test', metricExporters: [], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
// ... exporter.getFinishedSpans()
```

## 16. Application span failures (`withSpan`, `recordFailure`)

One rule for the spans your application creates, the same in Go and Python
(contract R11, design D15, ADR-016), so span metrics and `status = error`
searches count the same failures in every language. The exception detail
goes to a correlated log, never to the span (ADR-014).

```js
const { recordFailure, withSpan } = require('@staffops/otel-helper');

class OrderRejectedError extends Error {
  // One error.type in every language (Go ErrorType(), Python __otel_error_type__).
  static [Symbol.for('otel.error_type')] = 'OrderRejectedError';
}

// A thrown or rejected failure: the span gets ERROR + error.type; one ERROR
// record carries the message and stack; the same error is rethrown.
await withSpan('order.process', async () => {
  await reserveStock(order);
});

// A failure you handle and answer normally (a 422): mark it yourself.
await withSpan('order.validate', async (span) => {
  const result = await validate(order);
  if (!result.ok) recordFailure(new OrderRejectedError(result.reason), span);
  return result;
});
```

| Outcome | Span | Log record |
|---|---|---|
| `fn` returns or its promise fulfills | Unset (never Ok) | none |
| A throw, a rejection, a throwing `then` | ERROR, **no description**, `error.type`, **no** `exception` event | one ERROR record |
| `AbortError`, grpc-js `CANCELLED` (`code === 1` with `metadata`) | Unset | none |
| `TimeoutError` (`AbortSignal.timeout()`), an `AbortError` whose `cause` is a `TimeoutError`, any other error | ERROR | one record |
| A failure crossing several helper spans | each span ERROR + `error.type` | one record per span, in its own span context |
| `recordFailure(err, span?)` | ERROR + `error.type` on `span` (default: the active span), not ended; a cancellation is marked too | always one record |

**The record.** Severity ERROR, event name `exception` (OTLP; the stdout line
has no event name), logger name and scope `otel-helper`, body = the message
(`err.message`; the string form of a non-`Error` value), attributes
`exception.type` (= `error.type`), `exception.message` (= the body) and
`exception.stacktrace` (`err.stack`, where the error was created; a primitive
has none). The body and `exception.message` have at most 4096 characters, then
`... (cut by otel-helper)`, never inside a surrogate pair or a percent escape; a stack
above 12 KiB keeps its first line, with the message cut the same way, and at most 8 KiB
of frames (task A71: the same rule for every record the helper writes, DB, Redis, AWS
and gRPC included). V8 keeps only `Error.stackTraceLimit` frames (10 by default).
Measured on Node.js 22 after `setup()`: an error created synchronously in the
`withSpan` callback (before its first `await`) spends 8 of the 10 on the
helper and OpenTelemetry (an anonymous helper frame, `AsyncLocalStorage.run`,
`AsyncLocalStorageContextManager.with`, `ContextAPI.with`,
`Tracer.startActiveSpan`, `ForwardingTracer.startActiveSpan`, `run`,
`withSpan`), so only the error site and its direct caller remain. An error
created after an `await` holds the error site, then the callers that `await`
the `withSpan` result (V8's `async` frames, which exist only at await
points). A caller that chains `.then()` without `await` does not appear,
whatever the limit.
For deeper stacks, start the process with `NODE_OPTIONS=--stack-trace-limit=50`
(or `node --stack-trace-limit=50`, or set `Error.stackTraceLimit = 50` at
startup). The helper does not change it: it is a process-wide setting, and
deeper stacks cost time at every `new Error()`. It is written in the marked span's context, so it carries that
span's ids even when you pass a span that is not active, or the span is not
sampled. It goes where every helper record goes ([§5](#5-logs)): OTLP with a
logs exporter, else one JSON line on stdout with `trace_id` and `span_id`.
With `OTEL_LOGS_EXPORTER=none` and nothing reading stdout, the detail is kept
nowhere, but the span is still marked. Severity is always ERROR, also for a
failure a caller later handles (the helper cannot know).

**`error.type`.** A non-empty string under `Symbol.for('otel.error_type')`
wins: on the error (own, or inherited through a prototype getter) or a
`static` member of its class. Otherwise the error's `name` when it is not
`"Error"`, else `constructor.name` (`class PaymentError extends Error {}`
without `this.name` gives `PaymentError`), else `"Error"`. A non-`Error`
value (a string, a plain object, an `Error` from another realm or with a
`null` prototype) gives `"Error"`. The error's `code` is never used, and
payload fields such as `errorType` are never read. Go and Python defaults
differ (Go type names, Python `module.qualname`): set the override for a
query that groups one failure across languages.

**Cancellation.** Only an `AbortError` value or a grpc-js `ServiceError` with
status `CANCELLED` is a cancellation. An `AbortError` whose `cause` is a
`TimeoutError` is a timeout, so a failure with `error.type` `TimeoutError`
(the override still wins): Node core APIs (`timers/promises`, `fs`,
`events`, `stream`) reject that way when you pass them
`AbortSignal.timeout()`, while `fetch` rejects with the `TimeoutError`
itself. A wrapped cancellation
(`new Error('x', { cause: abortErr })`) is a failure (Go applies its rule
through `%w`; Python and Node.js do not walk the chain). The instrumentation's
gRPC CLIENT span still marks `CANCELLED` (semconv); only the helper span stays
Unset.

**One record per marked span.**
- A failure that crosses several helper spans (A calls B, B calls C, C
  throws) marks each of them ERROR with `error.type`, and each span writes
  its own record in its own span context: 3 spans give 3 records, each with
  its own `span_id`, innermost first.
- `recordFailure` always writes a record, also when the same error is later
  rethrown through a `withSpan` (which writes one more).
- There is no deduplication by error object, `cause` chain or trace (owner
  ruling 2026-11-17, design D15 "Nesting"). This deviates on purpose from
  semconv recording-errors ("recorded (or logged) once"): the helper records
  once per operation that failed, and each record names its own span.
- Control the volume: use `withSpan` only at the layers that should report,
  plain `tracer.startActiveSpan` spans elsewhere, and `recordFailure` where a
  handled failure should report.

**Counting and other behaviors.**
- An error rate per span name counts every layer a failure crosses. To count
  failures, use SERVER/CONSUMER spans, root spans, or the log records.
- A failure the outer code handles leaves the inner span ERROR and the outer
  span Unset, as semconv recording-errors says.
- If you set Ok earlier, the ERROR is ignored (Ok is final); `error.type`
  and the record are still added.
- Spans you start with the plain API (`tracer.startActiveSpan`) are outside
  the rule: nothing is set on a throw and no record is written.
- HTTP: a thrown `HttpError(404)` makes the helper span ERROR while the
  express/http SERVER span stays Unset (semconv: 4xx is Unset on SERVER). A
  500 sent without throwing leaves the helper span Unset; call
  `recordFailure` if you want it counted.
- If your code already logs the same error, you get two ERROR records: drop
  your own log line, or log at a lower level.
- A promise that never settles leaves the span open (never exported), as with
  `startRootSpan`.
- `withSpan` and `startRootSpan` throw a `TypeError` for a non-string name, a
  non-function `fn`, non-object options or a `root` that is set and not a
  boolean; `recordFailure` for an `err` that is `undefined` or `null`, or a
  `span` that is not a span (R8).

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `setup() runs in an ES module process without the module hooks` | Start with `--import @staffops/otel-helper/register`, or import `@staffops/otel-helper/hooks` first in your preload ([§1](#1-getting-started)) |
| `<module> was loaded before setup()` | `express` or `@grpc/grpc-js` was required first. Move `setup()` to a preload or the top of the entry ([§2](#routes-modules-after-setup)) |
| `<module> is not instrumented: it was loaded after another instrumentation was built …` | An instrumentation of your own was constructed before the helper's, and `node:http`, `node:https`, express or `@grpc/grpc-js` loaded in between. Require the helper first and construct it inside `setup({ instrumentations: [...] })`, or remove the other instrumentation preload (`--require`/`--import`) ([§9](#9-opt-in-instrumentation-packages)) |
| `http.route` is `/api` instead of `/api/orders/:id` | The router was built before `setup()` |
| No spans from an ioredis client in an ES module app | ioredis needs the loader hooks ([§9](#9-opt-in-instrumentation-packages)) |
| A gRPC call has no SERVER span | The handler threw, or never ended a response stream the client cancelled ([§3](#3-grpc)) |
| A worker cycle's root span never arrives | Its promise never settled ([§4](#4-workers-and-background-jobs)) |
| Two `traceparent` headers; the callee starts a new trace | `propagation.inject()` into an instrumented `fetch` ([§2](#outbound-http-and-propagation)) |
| `the /metrics listener could not bind port 9464` | Another process (or the `cluster` primary) owns it; set a per-process port or mount `metricsHandler()` with port `0` |
| `EADDRINUSE` right after a re-setup | `setup()` ran before the previous `shutdown()` settled: await it |
| `/metrics` answers 503 | No setup, a failed one, after `shutdown()`, or a foreign MeterProvider (`Resolved.inactiveSignals`) |
| `a global TracerProvider is already registered` | Another SDK registered first; remove it or pass `replaceGlobals: true` |
| gRPC export fails on Node 26 with an IP endpoint | Node refuses an IP as the TLS server name; use a DNS name |
| Nothing exported from a short-lived job | It ended with `process.exit()` (or was killed) before a flush: `await shutdown()` first. A job that just returns is flushed by the helper's `beforeExit` listener ([§4](#short-lived-jobs-and-scripts)) |
| `shutdown()` takes the whole timeout; nothing arrives | The OTLP endpoint is unreachable: at the default level the SDK's error shows on stderr as `otelhelper: opentelemetry diag level=error … UNAVAILABLE …` (gRPC). A refused connection fails fast; a blackholed one waits for each export's timeout (`OTEL_EXPORTER_OTLP_TIMEOUT`, 10 s). Check the endpoint, port and protocol (4317 gRPC, 4318 http/protobuf) and the TLS scheme; `OTEL_LOG_LEVEL=DEBUG` adds the SDK's detail |
| Process lingers after finishing | The helper's `beforeExit` flush is exporting to a slow or unreachable Collector (up to the export timeout, at most the 30 s shutdown deadline). Call `await shutdown(5000)` yourself at the end ([§4](#short-lived-jobs-and-scripts)) |
| `TimeoutNegativeWarning` on stderr | The OTLP endpoint answered `Retry-After: 0`; the SDK's retry passes a negative delay to `setTimeout` (harmless, Node clamps it to 1 ms). Fix the endpoint's rate limiting |
| The process stays up after `shutdown()` | Another handle is open, or a provider is still exporting: exit in `.finally` ([§13](#shutdown-and-sigterm)) |
| Log lines appear twice | pino destination in a `multistream` next to `process.stdout` ([§5](#pino)) |
| Counters export `Double` values | Pass `valueType: ValueType.INT` ([§6](#metrics)) |

---

## FAQ

**Why no runtime metrics (event loop, heap, GC)?** Runtime metrics are
language-specific and out of the shared contract; the helper emits none
(Go `go.*` and Python `system.*`/`process.*` come from their own
instrumentations); runtime metrics for Node.js are out of scope for the helper.

**Can I use `NodeSDK` or `@opentelemetry/auto-instrumentations-node` too?**
No: both register global providers. When they register first, the helper
keeps theirs and its own signals are inactive (`Resolved.inactiveSignals`)
unless `replaceGlobals` is set; registering after the helper is refused by
the OpenTelemetry API. Use one or the other.

**Why does `OTEL_SEMCONV_STABILITY_OPT_IN=http/dup` warn?** The Node.js HTTP
instrumentations no longer have the old conventions: they always emit the
stable ones.

**Are exemplars supported?** No: `@opentelemetry/sdk-metrics` 3.0 exports no
exemplar filter, so `OTEL_METRICS_EXEMPLAR_FILTER` is not honored.

**Does the helper read the declarative configuration file?** No:
`OTEL_CONFIG_FILE` is warned and ignored, as in Go and Python.
