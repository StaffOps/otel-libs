# HOW-TO: Using staffops-otel-helper (Python)

Practical guide for Python developers instrumenting a service with
`staffops-otel-helper` 0.3. The variable reference is in [README.md](README.md#environment-variables);
runnable examples are in [example/](example/README.md).

Prerequisites: Python 3.10+, the `staffops-otel-helper` wheel installed (not on PyPI —
see [CONSUMING.md](../CONSUMING.md#python-github-release-assets)), and an OpenTelemetry
Collector reachable over OTLP (or none, for the Prometheus fallback).

- [1. Getting started](#1-getting-started)
- [2. FastAPI](#2-fastapi)
- [3. Workers and background tasks](#3-workers-and-background-tasks)
- [4. gRPC](#4-grpc)
- [5. Logs](#5-logs)
- [6. Custom signals: spans, metrics, logs](#6-custom-signals-spans-metrics-logs)
- [7. Sampling](#7-sampling)
- [8. Debug mode](#8-debug-mode)
- [9. Extension modules (`staffops_otel_helper.ext`)](#9-extension-modules-staffops_otel_helperext)
- [10. Metrics without a Collector (Prometheus `/metrics`)](#10-metrics-without-a-collector-prometheus-metrics)
- [11. OTLP endpoint, protocol, TLS and exporter options](#11-otlp-endpoint-protocol-tls-and-exporter-options)
- [12. `TelemetryOptions` reference](#12-telemetryoptions-reference)
- [13. Lifecycle: setup, shutdown, SIGTERM, pre-fork servers](#13-lifecycle-setup-shutdown-sigterm-pre-fork-servers)
- [14. Validation and diagnostics](#14-validation-and-diagnostics)
- [Migrating from 0.2 to 0.3](#migrating-from-02-to-03)
- [Troubleshooting](#troubleshooting)
- [FAQ](#faq)

---

## 1. Getting started

```python
# Keep this import first: it must run before any opentelemetry.* import.
import staffops_otel_helper  # isort: skip

from staffops_otel_helper import setup_telemetry

setup_telemetry()
```

```bash
export OTEL_SERVICE_NAME=orders-api
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=DEV
export OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317
```

> **Warning — import order**: `staffops_otel_helper` must be imported before any other
> OpenTelemetry module. Unsupported `OTEL_PROPAGATORS` values (`b3`, `jaeger`,
> `xray`, `ottrace`) are then warned and skipped; if `opentelemetry.propagate`
> was imported first, the API has already parsed the variable and raises
> `ValueError` at import. isort sorts `opentelemetry` before `staffops_otel_helper`:
> mark the line `# isort: skip` (or configure `force_to_top = ["staffops_otel_helper"]`).

Call `setup_telemetry()` once, at startup, before creating the web app, gRPC
servers/channels or HTTP clients. Under a pre-fork server, call it in each
worker ([§13](#pre-fork-servers)).

---

## 2. FastAPI

```python
import staffops_otel_helper  # isort: skip

from staffops_otel_helper import setup_telemetry

setup_telemetry()

from fastapi import FastAPI  # imported after setup: the class is already patched

app = FastAPI()


@app.get("/orders/{order_id}")
async def get_order(order_id: str):
    return {"id": order_id}
```

`setup_telemetry()` patches the `fastapi.FastAPI` class, which affects apps
built afterwards. If `from fastapi import FastAPI` runs **before** setup (the
usual import order), the app is built from the unpatched class: call
`instrument_fastapi(app)` after creating it. It is idempotent.

```python
from fastapi import FastAPI
from staffops_otel_helper import setup_telemetry, instrument_fastapi

setup_telemetry()
app = FastAPI()
instrument_fastapi(app)
```

**No ASGI message spans (task A59).** contrib's ASGI instrumentation adds an
INTERNAL span per `receive()` / `send()` message under each server span
(`POST /orders http receive`, `POST /orders http send`, one per streamed
chunk); no other language's helper emits them, so the helper leaves them out
(`exclude_spans=["receive", "send"]`) in both paths. The server span, its
status, `error.type` and the HTTP server duration are unchanged. To keep
them: `setup_telemetry(TelemetryOptions(asgi_event_spans=True))`, or
`instrument_fastapi(app, asgi_event_spans=True)` (its default `None` follows
the last `setup_telemetry()`). Side effect of leaving them out (contrib): a
response with HTTP trailers ends its server span at the last body message —
as an unsampled request already did before (contrib tracks trailers only on a
recording send span).

**`server.address` is the host only** (semantic conventions v1.45; since
2026-12-10, specs/semconv-v1.45 B85). contrib ASGI writes the socket's
`host:port` there when the port is not 80 (e.g. `10.244.73.169:8080`, next
to `server.port=8080`). The helper's TracerProvider splits it at span start,
on every SERVER span: `server.address` gets the host (an IPv6 address without
its brackets, `[::1]:8080` → `::1`) and `server.port` the port as an int,
only when it is absent (a `server.port` already there is kept). A value with
no port, a bare IPv6 address (`::1`) or a port that is not 1–65535 is left as
it is; CLIENT spans and values written after the span started are not
touched. In `http/dup` mode the old `http.host` keeps `host:port` (its
definition). The HTTP server metrics are unchanged: contrib puts neither key
on `http.server.request.duration` or `http.server.active_requests`.

### Health checks

| Path | Server span | HTTP server metric |
|---|---|---|
| `/health /healthz /ready /readyz /live /livez /ping /metrics` | none (and no child spans under the default parent-based sampler) | **counted** in `http.server.request.duration` |
| anything else, e.g. `/users/ping` | traced | counted |

- Matching is exact, case-insensitive, with trailing slashes and the query
  ignored. A probe that sends a sampled `traceparent` is dropped too.
- Replace the list with `TelemetryOptions(health_paths=[...])`; `[]` traces
  every path. Paths must be ASCII without `?`, `#` or `,`.
- Probes count in the metrics so failing probes stay visible. Exclude them
  from SLI queries:
  `http_route!~"/health|/healthz|/ready.*|/live.*|/ping|/metrics"`.
- `OTEL_PYTHON_FASTAPI_EXCLUDED_URLS` / `OTEL_PYTHON_EXCLUDED_URLS` keep their
  upstream meaning: span **and** metric dropped.
- With an explicit `OTEL_TRACES_SAMPLER=always_on` or `traceidratio` (not
  parent-based), spans started inside a health handler are sampled again.

### Outbound HTTP (httpx, requests)

Calls to the same health paths (including your `health_paths`) are not traced
and not counted: upstream `excluded_urls` with anchored exact-path patterns,
merged with your `OTEL_PYTHON_HTTPX_EXCLUDED_URLS` /
`OTEL_PYTHON_REQUESTS_EXCLUDED_URLS`. httpx reads its list from the environment
only, so the helper sets it for the duration of setup and restores it: clients
instrumented later with `HTTPXClientInstrumentor.instrument_client()` do not get
the health exclusion. Every other call carries `traceparent` automatically.

`network.peer.address` and `network.peer.port` are written only when the URL's
host is an IP address (`127.0.0.1`, `::1`, `[fe80::1%eth0]`); for a host name the
span has `server.address` (and `server.port` when the URL names a port) and no
`network.peer.*` (semantic conventions v1.45: the peer address is an IP, not a
name; 2026-12-09). Clients you instrument yourself with
`HTTPXClientInstrumentor.instrument_client()` keep contrib's keys, and
`server.port` is absent when the URL has no explicit port (contrib).

### Query strings on spans

The values of `sig`, `Signature`, `AWSAccessKeyId`, `X-Goog-Signature`,
`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`, `access_token`,
`X-Goog-Credential` and `GoogleAccessId` are written as `REDACTED` in `url.full` and
`url.query` (and in `http.url` and `http.target` when the older keys are on). Every other
value is recorded as sent: do not put secrets in query strings.

A recorded query has at most **2048 bytes** (the same in Go, Node.js and .NET; task
A69): one last `REDACTED` stands for the parameters that do not fit, so the cut is
never inside a parameter. A shorter one is recorded as before. A fragment above 2048
bytes is `#REDACTED`. Without this a client could send short values that redaction
makes longer, until the Collector refuses the export with other spans in it. Your handler
and the server you call get the whole query.

The path in `url.full`, `url.path` (and `http.url`, `http.target`) has at most **2048
bytes** too (task A71): a longer one keeps its first whole segments and ends with
`/REDACTED` (`/orders/…/REDACTED`). The span name and `http.route` come from the route
and do not change; your handler gets the whole path. The bound runs in a span processor,
after the sampler: a custom sampler that reads these attributes sees the whole values.
The cut runs on the value each language exports, so one request can be cut at different segments in different languages: Go and Python `url.path` are decoded (`%2F` is a `/`), Node.js keeps the raw request text, ASP.NET Core decodes all but `%2F`.

A status description and the `exception.message` of an exception event that an
instrumentation writes on an HTTP span (one that task A37 does not cover, below) are redacted and then cut to
4096 characters with `... (cut by otel-helper)`; the stack is cut in the middle to
12 KiB.

### HTTP and gRPC exception detail (task A37)

The spans of the instrumentations the helper turns on never carry an error's
text (ADR-014 decision 4; owner decisions of 2026-11-19):

- **Every FastAPI / ASGI, requests, httpx and gRPC span** keeps status ERROR
  **without a description**, and its `exception` event (where contrib records
  one) keeps only `exception.type`, once per exception object (the gRPC aio
  server used to record an `AbortError` twice, with message and stack).
- **Server spans** (FastAPI / ASGI SERVER, gRPC SERVER, sync and aio) write
  **one** ERROR record per **failed** span on the
  `staffops_otel_helper.failure` logger (the `traced` channel: OTLP with a
  logs exporter, else stdout JSON with `trace_id` / `span_id`), in the span's
  context, also when the span is not sampled. Failed means: HTTP — a 5xx
  response or an exception that escaped the handler (Starlette answers it
  with 500); gRPC — the status code the handler or contrib set is
  `UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`
  or `DATA_LOSS`, or the handler raised without setting one (the client sees
  `UNKNOWN`). An exception you record and answer with 2xx / 4xx
  (`HTTPException(404)`), a `context.abort(NOT_FOUND, …)` and a cancellation
  (`asyncio.CancelledError`, a gRPC `CANCELLED` `RpcError`) write none.
  Body and `exception.message`: the exception's `str()` — for a gRPC abort,
  which only says `Locally aborted.`, the `<code>:<details>` text contrib put
  in the (dropped) description; `exception.type`, `exception.stacktrace` (the
  traceback, helper frames dropped); `error.type`, the same sampled or not:
  HTTP the 5xx status when one is known (the helper reads the response
  status for unsampled spans too), else the span's `error.type`, else the
  exception's qualified type — an exception escaping after a 200 started
  streaming gives its type and keeps `http.response.status_code=200`, and
  only a failure before any response gets `http.response.status_code=500`;
  gRPC the code name (`INTERNAL`; `UNKNOWN` without a code), also as
  `rpc.status_code`; and the span's
  `http.request.method`, `http.route`, `http.response.status_code` (or the
  old `http.method` / `http.status_code`) and `rpc.*` keys, with their
  integer types; never the URL or query.
- Your own `set_status(ERROR, "...")` on one of these server spans loses its
  description too (Go keeps it on an RPC span that ends OK), and the
  `attributes` you pass to `record_exception` on these spans are dropped: the
  event keeps `exception.type` only. Put your own keys on the span or in your
  own log record instead.
- An exception you record and then answer with a 5xx yourself (no escape)
  writes one record too, sampled or not.
- **Client spans** (requests, httpx, gRPC client, the ASGI `send` / `receive`
  spans) keep the type-only event and write **no** record: the server's
  record explains the failure.
- A handler wrapped in your own `traced` span gives two records, one per span
  (design D15).

```json
{"time":"…","level":"ERROR","msg":"order 42 rejected","logger":"staffops_otel_helper.failure","trace_id":"4bf9…","span_id":"00f0…","exception.type":"ValueError","exception.message":"order 42 rejected","exception.stacktrace":"Traceback (most recent call last):\n …","error.type":"500","http.request.method":"POST","http.route":"/orders/{order_id}","http.response.status_code":500}
```

Before 0.3 (contrib alone) the FastAPI middleware put the message and stack in
the event and set the description `<Type>: <message>`, but on the 500 path
contrib's own status handling replaced that description with a bare ERROR when
the 500 response was sent, so only the event held the text. Without the helper,
SDK 1.46 keeps that description (a later ERROR no longer replaces it).

**`uvicorn.error` writes a second, uncorrelated record.** uvicorn logs every
exception that leaves the ASGI app (`Exception in ASGI application`, with the
traceback) on its `uvicorn.error` logger, after the request's span context is
gone, so that record has no `trace_id`. The helper's record already carries the
traceback in the right context; drop uvicorn's copy in the application (uvicorn
0.30+ message text; not measured by the helper's tests):

```python
import logging

class DropAsgiTraceback(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not record.getMessage().startswith("Exception in ASGI application")

logging.getLogger("uvicorn.error").addFilter(DropAsgiTraceback())
```

**grpcio logs a second, uncorrelated record too.** A sync gRPC handler that
raises makes grpcio log `Exception calling application: <message>` with the
traceback on its `grpc._server` logger, after the RPC's span ended (grpcio
1.6x message text; the aio server was not checked; not measured by the helper's
tests). Drop it the same way:

```python
class DropGrpcTraceback(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not record.getMessage().startswith("Exception calling application")

logging.getLogger("grpc._server").addFilter(DropGrpcTraceback())
```

Raising the `uvicorn.error` level instead also hides uvicorn's startup errors,
and an `@app.exception_handler(Exception)` does not stop the record: Starlette's
`ServerErrorMiddleware` re-raises after calling it, so uvicorn still logs.
Logs now carry request-derived error text: treat the log pipeline as
sensitive.

---

## 3. Workers and background tasks

Each iteration of a loop should be its own trace. `start_root_span` starts a
span with no parent even when a span is current:

```python
import time

from staffops_otel_helper import setup_telemetry, get_tracer, start_root_span

setup_telemetry()
tracer = get_tracer("billing-worker")

while True:
    with start_root_span(tracer, "billing.process-batch") as span:
        span.set_attribute("batch.size", 100)
        process_items()
    time.sleep(60)
```

Without it, spans of every iteration end up in the trace that was current when
the loop started. It is the Python equivalent of .NET's `StartRootActivity`.
An exception that leaves the span marks it ERROR (no message on the span) and
writes one correlated log record, as `traced` does ([§6](#failures-in-your-own-spans-traced-and-record_failure)).
A worker is a plain process: handle SIGTERM so buffered telemetry is flushed
([§13](#shutdown-and-sigterm)).

---

## 4. gRPC

The helper instruments `grpc.aio` and the sync `grpc.server()`,
`grpc.insecure_channel()` and `grpc.secure_channel()`. No interceptors to pass:

```python
import grpc
from staffops_otel_helper import setup_telemetry

setup_telemetry()  # before creating servers or channels

# Client: traceparent is injected into the metadata
async with grpc.aio.insecure_channel("backend:50051") as channel:
    stub = MyServiceStub(channel)
    response = await stub.MyMethod(request)

# Server: the incoming context is extracted
server = grpc.aio.server()
add_MyServiceServicer_to_server(MyServicer(), server)
```

- Spans are named `<package.Service>/<Method>` (semconv, as Go and Node.js;
  contrib's leading `/` is removed since contract task A30).
- **Attributes** (semantic conventions v1.45, [README table](README.md#grpc-and-aws-keys-semantic-conventions-v145)):
  `rpc.status_code` is the code name on every span, OK included, with
  `rpc.system.name=grpc`; SERVER spans carry `network.peer.address`,
  `network.peer.port` and `user_agent.original`. contrib's older keys stay next
  to them. `OTEL_SEMCONV_STABILITY_OPT_IN=http,rpc` removes the older keys and
  makes `rpc.method` `pkg.Service/Method`; `http,rpc/dup` keeps them and changes
  `rpc.method` only (one key cannot hold both values). Read once, when
  `setup_telemetry()` instruments gRPC.
- **On a SERVER span `rpc.status_code` is the status the server ended the call
  with**, read from grpcio. A handler that raises: `UNKNOWN`; one that called
  `set_code` before it raised: that code (`set_code(OK)` and then a raise is `OK`
  on a sync server and `UNKNOWN` on `grpc.aio`, as grpcio answers);
  `context.abort_with_status(...)` (sync): its code; a cancelled response stream:
  `CANCELLED`. contrib's own `rpc.grpc.status_code` stays `0` after a raise and
  after `abort_with_status`. A `rpc.status_code` you set on the span yourself is
  kept. On a CLIENT span it is the status received, `CANCELLED` for a response
  stream you stop reading; a call that never reached gRPC (a closed channel:
  `ValueError`) has none, and its span is ERROR with `error.type=_OTHER`.
- **Known gaps of the server status:** the client can have seen another one.

  | Case | SERVER span | Client |
  |---|---|---|
  | deadline passes while a sync unary handler runs | `OK` | `DEADLINE_EXCEEDED` |
  | sync unary call cancelled by the client (`future.cancel()`) | `OK` | `CANCELLED` |
  | deadline passes in a `grpc.aio` handler | `CANCELLED` | `DEADLINE_EXCEEDED` |
  | unary response that does not serialize | `OK` (the span ended before) | `INTERNAL`, from `grpc.aio` `UNKNOWN` |
  | streamed response that does not serialize | no `rpc.status_code` | `INTERNAL`, from `grpc.aio` `UNKNOWN` |
  | sync stream that yields `None` (grpcio ends it there) | no `rpc.status_code` | `OK` |
- A `grpc.aio` unary call cancelled with `call.cancel()` exports **no CLIENT
  span** (contrib never ends it).
- A call to a method or service the server does not have creates **no SERVER
  span** (contrib wraps handlers only); the CLIENT span is `UNIMPLEMENTED`.
- The whole `grpc.health.v1.Health` service (Check, Watch, List) is not traced,
  on servers and clients. Spans your health servicer starts become roots.
- `OTEL_PYTHON_GRPC_EXCLUDED_SERVICES` works as upstream documents; the helper
  folds it into its health filter.
- The Python gRPC instrumentation emits **no RPC metrics** (spans only).
- **`error.type` on failed calls** (contract D16, task A46; contrib writes
  none): when a gRPC span ends with status ERROR and has no `error.type`, the
  helper writes the canonical name of the code contrib reported
  (`FAILED_PRECONDITION`, `ALREADY_EXISTS`, `INTERNAL`, ...; the 16
  `grpc.StatusCode` error names), as Go (.NET measured for CLIENT spans;
  Node.js: a later task of this batch):
  - CLIENT spans: every non-OK code (sync unary, `.future()`, `with_call`,
    unary-stream, client-stream (stream-unary) and bidi, `grpc.aio` alike;
    each measured by `tests/test_d16_error_type.py`). A code above 16 gives
    `error.type=_OTHER`. On a **sync** channel, a failure that is not an
    `RpcError` (the span is ERROR with contrib's initial code 0) gives
    `_OTHER` too. On a **`grpc.aio`** channel such a failure (an exception
    other than `AioRpcError`, a cancelled call included) of a
    **unary-response** call (unary-unary, stream-unary) exports **no CLIENT
    span at all**: contrib's aio interceptor starts the span with
    `end_on_exit=False` and never ends it on that path (upstream behavior,
    read from contrib `_aio_client.py`, not covered by a test).
    aio **streaming-response** calls (unary-stream, stream-stream) end the
    span on any exception, so they get `_OTHER` as sync calls do.
  - SERVER spans: only `UNKNOWN`,
    `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE` and
    `DATA_LOSS` are ERROR (semconv server rule), so only those get `error.type`.
    A handler that **raises** is `UNKNOWN` and one that calls
    `context.abort_with_status` has that code: contrib leaves both spans Unset, the
    helper marks them (task A68; contrib's `rpc.grpc.status_code` stays `0`). A
    handler that aborts with `NOT_FOUND` leaves the SERVER span Unset with
    no `error.type` while the CLIENT span carries `NOT_FOUND`.
  - A value already on the span (your handler's
    `trace.get_current_span().set_attribute("error.type", ...)`) is kept.
  - Only the helper's own instrumentation is covered: if other code
    instrumented gRPC before `setup_telemetry()`, its spans keep contrib's
    attributes (no `error.type`, no v1.45 keys).
  - contrib 0.63b0–0.67b1 ignores the `tracer_provider` given to
    `instrument()` for **sync** channels (it reads it from the
    `grpc.insecure_channel()` call), so the helper binds its own
    `wrapper_fn` on the sync client instrumentor, built from contrib's public
    `client_interceptor`. If a contrib release changes that layout, one
    warning says sync client spans carry no `error.type` and no
    `rpc.status_code`; nothing else changes.
- Upstream limitation: the aio server interceptor supports server-streaming
  handlers written as async generators (`yield`) only; a traced handler using
  `await context.write(...)` fails. Exclude such services with
  `OTEL_PYTHON_GRPC_EXCLUDED_SERVICES`.

---

## 5. Logs

Use the standard `logging` module. Records emitted inside a span carry its
`trace_id` and `span_id`.

```python
import logging

logger = logging.getLogger(__name__)


def process_order(order_id: str):
    logger.info("processing order", extra={"order.id": order_id})
```

### Where records go

| Configuration | Application records | Helper/SDK diagnostics |
|---|---|---|
| Logs exporter active (OTLP endpoint for logs, `OTEL_LOGS_EXPORTER=otlp`) | exported via OTLP; the helper adds no console output | stderr |
| `OTEL_LOGS_EXPORTER=otlp,console` | OTLP and the SDK console exporter (stdout) | stderr |
| No logs exporter (no endpoint, `OTEL_LOGS_EXPORTER=none`) | single-line JSON on stdout while the app configures no root handler | stderr |
| `OTEL_SDK_DISABLED=true` | untouched by the helper (stdlib defaults) | stderr |

- **OTLP handler.** The helper uses the `opentelemetry-instrumentation-logging`
  handler on the root logger and on uvicorn's non-propagating `uvicorn`,
  `uvicorn.error` and `uvicorn.access` loggers; each record is exported once.
  uvicorn's own console handlers keep printing (change them with uvicorn's
  `--log-config` / `--no-access-log`).
- **Kept across your config.** `logging.basicConfig()`,
  `logging.config.dictConfig()` and `fileConfig()` normally drop or skip
  existing handlers; the helper wraps them during setup so its handler stays. A
  reference captured before setup (`from logging.config import dictConfig`)
  bypasses the wrapper.
- **Stdout fallback.** Installed as `logging.lastResort`, so a later
  `logging.basicConfig()` simply takes over. One JSON object per line:
  `time` (RFC 3339, milliseconds, `Z` in UTC), `level`
  (`DEBUG/INFO/WARN/ERROR`), `msg`, `logger`, your `extra=` fields and
  `exception` (traceback). A record emitted in a valid span context also
  carries `trace_id` (32 hex) and `span_id` (16 hex) right after `logger`; an
  `extra=` field of either name is then dropped. Same shape as the Go helper,
  plus `logger`.
- **Diagnostics.** `staffops_otel_helper.*` (INFO and above; the helper sets that logger
  to INFO when you left it unset) and `opentelemetry.*` (WARNING and above)
  always reach stderr until the app configures a root handler, including with
  a logs exporter active. `opentelemetry.*` records are never exported through
  OTLP (an export failure cannot feed itself); `staffops_otel_helper.*` records are.
- **OTel Logs API.** The helper calls `set_logger_provider()`, so code using
  `opentelemetry._logs` exports too.
- **Code attributes** (`code.file.path`, `code.function.name`,
  `code.line.number`) are off by default; set `OTEL_PYTHON_LOG_CODE_ATTRIBUTES=true`.
- **`opentelemetry-instrument` / `LoggingInstrumentor().instrument()`** add a
  second OTel handler to root. The helper removes it with a warning so each
  record is exported once; set `OTEL_PYTHON_LOG_AUTO_INSTRUMENTATION=false` to
  avoid the warning.

### Log level

The helper sets the root level only when root has no handlers and is still at
the stdlib default `WARNING`, and quiets framework loggers (`urllib3`, `grpc`,
…) only when they are unset. `shutdown_telemetry()` restores what it changed.

| `deployment.environment.name` | Level |
|---|---|
| `LOCAL` | DEBUG |
| `DEV`, `HML` | INFO |
| `PRD` | WARNING |
| unset or any other value | INFO |

`OTEL_HELPER_DEBUG_LEVEL=true` forces DEBUG; `TelemetryOptions(minimum_log_level=logging.INFO)`
overrides both.

---

## 6. Custom signals: spans, metrics, logs

Automatic instrumentation covers requests, RPCs and clients. Business
operations need custom signals. The complete runnable version of this section
is `example/python-custom-signals/custom_signals.py`,
with the output it produces in [example/README.md](example/README.md#custom-signals).
It uses the same names and trace shape as the Go example, so the two can be
compared side by side.

### Spans

```python
from opentelemetry.trace import Status, StatusCode
from staffops_otel_helper import get_tracer, start_root_span

tracer = get_tracer("orders")  # instrumentation scope name, not the service name


class PaymentDeclinedError(Exception):
    pass


with start_root_span(tracer, "orders.process-batch", attributes={"batch.size": len(orders)}) as batch:
    for order in orders:
        with tracer.start_as_current_span(  # child of the batch span
            "order.process", attributes={"order.id": order.id, "order.type": order.kind},
        ) as span:
            span.add_event("order.validated", {"order.amount": order.amount})
            try:
                charge(order)
            except PaymentDeclinedError as e:  # handled: record it yourself
                span.record_exception(e)       # exception.type = __main__.PaymentDeclinedError
                span.set_status(Status(StatusCode.ERROR, "payment declined"))
                batch.set_status(Status(StatusCode.ERROR, "an order failed"))
```

- `tracer.start_as_current_span()` makes the span current, so spans and log
  records created inside become its children / carry its ids.
- An exception that **leaves** a plain SDK `start_as_current_span()` is
  recorded as an `exception` event (message and stack on the span) and sets
  status ERROR with the message as description. For your own spans prefer
  `traced` and `record_failure` (next section): they keep the message and the
  stack off the span (ADR-014).
- Attribute values: `str`, `bool`, `int`, `float` or sequences of one type.
  Never put user ids, emails or request ids in metric attributes; on spans they
  are fine when they are not secrets.
- `start_root_span(tracer, name, **kwargs)` accepts the
  `start_as_current_span()` keyword arguments (`attributes`, `kind`, `links`).

### Failures in your own spans: `traced` and `record_failure`

`traced` runs work in a span and applies one failure rule, the same in Go and
Node.js (ADR-016):

```python
import logging

from staffops_otel_helper import record_failure, traced


class OrderRejectedError(Exception):
    __otel_error_type__ = "OrderRejectedError"  # optional: one error.type value across languages


@traced("order.process", attributes={"order.id": "ord-1"})
async def process(order):            # plain and async def functions
    await charge(order)              # raises -> span ERROR, one log record, re-raised


with traced("orders.process-batch", root=True) as batch:   # context manager; root=True = new trace
    for order in orders:
        try:
            validate(order)
        except OrderRejectedError as e:   # handled: answered normally, but counted as a failure
            record_failure(e)             # marks the current span (or span=...)
```

What a failure gives:

- **Span**: status ERROR with an **empty description**, `error.type`, and no
  `exception` event. The message and the stack never go on the span.
- **`error.type`**: a non-empty `str` `__otel_error_type__` class or instance
  attribute wins; otherwise `module.qualname` (bare for built-ins and
  `__main__`). Fields such as `error_type` are never read. Contrib
  instrumentations use the bare `__qualname__` and the SDK keeps the
  `__main__.` prefix, so their values can differ from the helper's.
- **One log record per helper span that marks the failure**, at ERROR on the
  logger `staffops_otel_helper.failure`, in that span's context (its `trace_id` and `span_id`, also when the span you pass
  to `record_failure` is not current or not recording): body = `str(exc)`,
  attributes `exception.type` (= `error.type`), `exception.message` and
  `exception.stacktrace` (`traceback.format_exception`, without the helper's
  own leading frames: it runs from the frame that holds the `with traced(...)`
  block, or the decorated function, to the raise site; frames above that are
  not in a Python traceback; the helper's frames are matched by module name). It is exported through
  OTLP with a logs exporter, written as stdout JSON without one, and never to
  stderr. The span is marked even when no log pipeline keeps the record.
  The body and `exception.message` have at most 4096 characters, then
  `... (cut by otel-helper)` (never inside a percent escape); the stack, whose
  message line is cut the same way, is cut in the middle above 12 KiB (task A71,
  the same rule for every record the helper writes, DB, Redis and AWS included).
- **The exception** propagates unchanged (the same object).
- **Success** leaves the status Unset. The helper never sets Ok.
- **Cancellation is not a failure**: a `BaseException` that is not an
  `Exception` (`asyncio.CancelledError`, `KeyboardInterrupt`, `SystemExit`,
  `GeneratorExit`) and a `grpc.RpcError` whose `code()` is `CANCELLED` leave
  the span Unset with no record (the helper only checks gRPC when `grpc` is
  already imported). A `BaseExceptionGroup` (or `ExceptionGroup`) is a
  cancellation only when every leaf is one (walked through `.exceptions`, up
  to 256 groups and leaves); one failure leaf makes it a failure.
  `raise X from CancelledError()` is a failure. Timeouts
  (`TimeoutError`, `asyncio.TimeoutError`) are failures.
- `start_root_span` follows the same rule (`traced(name, tracer=tracer,
  root=True)`); in 0.2 it put the message and the stack on the span.

Rules and limits:

- **Nesting: one record per span.** A failure that crosses several helper
  spans (A calls B, B calls C, C fails) marks every one of them, and every one
  writes its own record with its own `span_id`: 3 spans give 3 records. There
  is no deduplication (no mark on the exception, no `__cause__` walk), so
  `raise ... from` at each layer and a cached exception shared by several
  traces are recorded by every span they cross. `record_failure` always
  records. Control the volume by using `traced` only at the layers that should
  report. This deviates from semconv recording-errors ("recorded once"): each
  record names the operation that failed.
- **Counting.** An error rate per span name counts every layer a failure
  crosses. Count failures on SERVER/CONSUMER or root spans, or count the log
  records.
- **Handled failures.** A failure the outer code catches leaves the inner span
  ERROR and the outer span Unset.
- **Ok is final.** If you set Ok earlier, the status stays Ok, but
  `error.type` and the record are still added.
- **Plain SDK spans are outside the rule.** A `tracer.start_as_current_span()`
  inside a helper span still writes the message on its own span, and the
  helper's nesting does not see it.
- **HTTP mapping.** A raised `HTTPException(404)` makes the helper span ERROR
  while the SERVER span stays Unset (4xx is not a server error); a 500 returned
  without raising leaves the helper span Unset.
- **Decorator.** Generator and async generator functions are rejected with
  `TypeError` (the span would end before the lazy work runs). When a plain
  function returns an awaitable or a generator (an object with `async def
  __call__`, a sync wrapper around a coroutine), the span ends when the call
  returns; the helper warns once per decorated function and returns the value.
- **Keyword arguments** go to `start_as_current_span()` (`kind`, `attributes`,
  `links`, `context`); `record_exception` and `set_status_on_exception` are
  rejected with `TypeError`. With `root=True` an explicit `context` wins.
  `tracer=None` uses `get_tracer()` at each call. `traced(name)` raises
  `TypeError` for a name that is not a `str`. One `traced(...)` object can be
  reused, nested and shared by concurrent asyncio tasks and threads: each
  `with` and each decorated call has its own span, and each exits its own
  scope (kept per context in a `contextvars.ContextVar`).
- **Already logging the error?** The helper writes its own record, so an
  application that also logs the same exception gets two ERROR records; drop
  your own.
- **Level.** While `staffops_otel_helper.failure` has no level of its own
  (`NOTSET`), the helper sets it to `DEBUG` when it writes the first record,
  so quieting the helper's diagnostics with
  `logging.getLogger("staffops_otel_helper").setLevel(...)` does not drop
  failure records. A level you set on `staffops_otel_helper.failure` itself is
  kept and applies (for example `CRITICAL` silences them; the spans are still
  marked). After `logging.config.dictConfig()` the logger is re-enabled. It
  stays a child of the `staffops_otel_helper` hierarchy: records propagate to
  it, so `propagate=False` plus handlers on `staffops_otel_helper` still
  capture them. It is routed as an application record (never to stderr).
- **Before `setup_telemetry()`** the record goes through the stdlib
  `lastResort` to stderr as plain text (Go and Node.js write stdout JSON before
  setup).
- **Severity** is always ERROR, even for an exception a caller later handles
  (the helper cannot see that).

### Metrics

```python
from opentelemetry.metrics import CallbackOptions, Observation
from staffops_otel_helper import get_meter

meter = get_meter("orders")

processed = meter.create_counter("order.processed", unit="{order}")
duration = meter.create_histogram(
    "order.duration", unit="s",
    explicit_bucket_boundaries_advisory=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1],
)
active = meter.create_up_down_counter("order.active", unit="{order}")


def observe_queue(options: CallbackOptions):
    yield Observation(queue.qsize(), {"queue.name": "orders"})


meter.create_observable_gauge("order.queue.depth", callbacks=[observe_queue], unit="{order}")

attrs = {"order.type": "express"}  # on failure add {"error.type": type(e).__name__}
active.add(1, attrs)
processed.add(1, attrs)
duration.record(0.042, attrs)
active.add(-1, attrs)
```

| Instrument | Use for | Name on the helper's `/metrics` |
|---|---|---|
| Counter | things that only go up | `order_processed_total` |
| Histogram | durations, sizes | `order_duration_seconds_bucket` / `_sum` / `_count` |
| UpDownCounter | in-flight work, pool sizes | `order_active` |
| Observable gauge | a value read at export time (queue depth, temperature) | `order_queue_depth` |

The names column is the helper's Prometheus `/metrics` endpoint. Over OTLP the
stored name depends on the backend's OTLP naming settings (suffixes, dot
translation); check your backend before writing queries.

- Name instruments with dots and put the unit in `unit=`; do not add `_total`
  (the exporter adds it to counters).
- The SDK's default histogram buckets (`0, 5, 10, … 10000`) suit
  milliseconds; give second-based histograms `explicit_bucket_boundaries_advisory`.
- Measurements made inside a sampled span get a trace exemplar automatically,
  with the default `trace_based` filter (`OTEL_METRICS_EXEMPLAR_FILTER`).
- Keep attribute values bounded (enums, status classes); every distinct set is a
  new series.
- `OTEL_HELPER_DISABLED_METRICS=orders.debug.*` drops instruments from every
  exporter. Patterns are case-sensitive globs (`*` any run of characters,
  `?` one character, `[` literal); the SDK lower-cases instrument names, so a
  pattern with an upper-case letter matches nothing (warned once) and a
  lower-case pattern also matches mixed-case instruments (`orders.*` drops
  `Orders.Total`, which Go and Node.js keep).

### Logs correlated with the trace

```python
import logging

logger = logging.getLogger("orders")

with tracer.start_as_current_span("order.process"):
    try:
        charge(order)
    except PaymentDeclinedError as e:
        # Carries this span's ids; exc_info adds exception.type/message/stacktrace.
        logger.error("order failed", exc_info=e, extra={"order.id": order.id})
```

The exported record has the `trace_id` and `span_id` of the span that is
current when it is emitted (no code needed), its `extra=` fields as attributes
and the level as severity. `exc_info` adds `exception.type` (the bare class
name, e.g. `PaymentDeclinedError`), `exception.message` and
`exception.stacktrace`. In Grafana, a derived field / "logs for this span"
link joins them. The stdout JSON fallback writes the same ids as `trace_id` and
`span_id`.

### Spans of a library you do not control: `disabled_tracers`

Some libraries trace through the global provider with no switch of their own.
Kiota's Python runtime starts a span per request, per middleware handler and
per (de)serialization step. List their tracer names and the helper hands those
libraries a disabled tracer (specs/scope-filter, task SFT5):

```python
from staffops_otel_helper import TelemetryOptions, setup_telemetry

setup_telemetry(TelemetryOptions(disabled_tracers=[
    "com.microsoft.com:microsoft-kiota-http-httpx",  # microsoft-kiota-http: request adapter and middleware
    "microsoft-python-kiota-abstractions",           # microsoft-kiota-abstractions: RequestInformation
]))
```

The two names are what `microsoft-kiota-http` and
`microsoft-kiota-abstractions` 1.18.0 pass to `trace.get_tracer(...)`
(`kiota_http/observability_options.py`, `get_tracer_instrumentation_name()`;
`kiota_abstractions/request_information.py`, `OBSERVABILITY_TRACER_NAME`). Both
are module-level tracers, so they usually exist before `setup_telemetry()`;
the helper still disables them. A glob covers several names: `*kiota*` would
match both (and any other tracer whose name contains `kiota`).

What you get for a Kiota call made inside your span:

- no Kiota span is exported;
- the helper's httpx client span is a child of **your** span, and the called
  service's server span is a child of that client span (`traceparent`);
- a log record written inside the Kiota call carries your span's ids.

Python's Kiota HTTP spans are never made current (the adapter passes contexts
explicitly), so the httpx span already had your span as parent without the
option; the option removes the extra spans.

The same works for any library: find its tracer name (the `otel_scope_name`
label, TraceQL `instrumentation:name`, or the `trace.get_tracer(...)` call in
its source). Rules, protected names and limitations:
[README, "Disabled tracers"](README.md#disabled-tracers-disabled_tracers).

---

## 7. Sampling

### Default: `parentbased_always_on`

Root spans are always sampled; a span with a parent follows the parent's
decision, so a child of a remote `traceparent` with `sampled=0` is not
recorded. Tail sampling happens at the Collector. The health filter
([§2](#health-checks)) wraps whatever sampler is configured.

### Head sampling (optional)

For volumes where you want to cut traffic before the Collector:

```bash
OTEL_TRACES_SAMPLER=parentbased_traceidratio
OTEL_TRACES_SAMPLER_ARG=0.1  # 10% of root traces
```

Or in code (any `sample_ratio`, 1.0 included, builds `ParentBased(TraceIdRatioBased(x))` and beats the env):

```python
setup_telemetry(TelemetryOptions(sample_ratio=0.5))
```

With services in several languages, use `parentbased_traceidratio`, not bare
`traceidratio`: the SDKs (Node.js and .NET in particular) derive the
ratio decision from the trace id differently, so
bare ratio decisions are not consistent across one trace; the parent-based
sampler lets the root service decide for the whole trace.

- Sampler names are the spec names, case-insensitive. `jaeger_remote`,
  `parentbased_jaeger_remote` and `xray` are not supported by the helper
  (warned, default used).
- `_ARG` and `OTEL_HELPER_SAMPLE_RATIO` accept plain decimals only (`0.25`;
  not `2.5e-1`, `.5`, `+0.5`): anything else warns and uses 1.0.
- `OTEL_HELPER_SAMPLE_RATIO` is deprecated and only used while
  `OTEL_TRACES_SAMPLER` is unset.

> **Warning**: Head sampling may drop error traces before the Collector sees them. Use it
> only when volume justifies it.

---

## 8. Debug mode

`OTEL_HELPER_DEBUG_LEVEL=true` (or `TelemetryOptions(debug_level=True)`):

- log level DEBUG;
- every extension instrumentor (SQL, Redis, AWS) is turned on, with the
  implicit-instrumentation deprecation warning;
- `debug=true` on **entry spans**: spans with no parent or a **remote** parent
  (server spans of a called service included). Spans with a local parent are
  not marked.

Debug mode comes from local configuration only: inbound tracestate or baggage
never sets the marker, and the helper writes no tracestate. A Collector
tail-sampling policy on `debug = "true"` keeps every such trace; combine it
(`and`) with an environment allow-list and a `rate_limiting` sub-policy
(design D11), because a debug service marks every inbound request.

Limit: under the default ParentBased sampler an entry span whose remote parent
is **unsampled** (`traceparent` flag `00`) is dropped before the marker runs —
debug mode cannot rescue a trace an upstream caller did not sample.

---

## 9. Extension modules (`staffops_otel_helper.ext`)

SQL (SQLAlchemy and raw drivers), Redis and botocore instrumentation are extras, not part of core:

```bash
# The wheel, not the PyPI name (not registered there; see CONSUMING.md)
pip install "staffops-otel-helper[sql] @ file://$(pwd)/staffops_otel_helper-<version>-py3-none-any.whl"   # or [redis], [aws], [all]
```

Call the `ext` functions **before** `setup_telemetry()`:

```python
from staffops_otel_helper import setup_telemetry
from staffops_otel_helper.ext.aws import instrument_aws
from staffops_otel_helper.ext.redis import instrument_redis
from staffops_otel_helper.ext.sql import instrument_sql

instrument_sql()        # all engines and installed drivers; or one engine: instrument_sql(engine=my_engine)
instrument_redis()
instrument_aws()        # boto3 / botocore

setup_telemetry()
```

| Function | Instruments | Returns |
|---|---|---|
| `staffops_otel_helper.ext.sql.instrument_sql(engine=None)` | SQLAlchemy; without `engine` also PyMySQL, mysqlclient, psycopg2, psycopg 3 | `True` active, `False` SQLAlchemy refused; without SQLAlchemy installed, `True` when a driver is instrumented |
| `staffops_otel_helper.ext.redis.instrument_redis()` | redis-py | same |
| `staffops_otel_helper.ext.aws.instrument_aws()` | botocore (S3, SQS, DynamoDB, …) | same |

- Scope (task SM14): everything these functions instrument is under
  `StaffOps.OtelHelper.Sql`, `.Redis` or `.AWS` with this distribution's
  version, not contrib's names; a dashboard query moves with it:
  `sum by (db_system_name) (rate(db_client_operation_duration_seconds_count{otel_scope_name="StaffOps.OtelHelper.Sql"}[5m]))`.
  Telling a SQLAlchemy span from a raw driver's span by scope is no longer
  possible; use the span itself (its parent, its `db.query.summary`).
- `False` means the installed contrib refused the installed library version.
  One warning on the `staffops_otel_helper` logger names the instrumentor, the contrib
  version, the installed version and the supported range (also when
  `setup_telemetry()` auto-instruments).
- **SQLAlchemy 2.1 needs contrib 0.67** (`< 2.2.0`; checked with 2.1.10).
  `opentelemetry-instrumentation-sqlalchemy` 0.63b0–0.66b3 refuses it
  (`< 2.1.0`): pin `sqlalchemy<2.1` there. 2.0.x works with every version. Redis 8.x and
  botocore 1.43 work.
- An `ImportError` from these functions says to install the staffops-otel-helper wheel
  with the `[<extra>]` extra;
  if the extra is already installed, the missing package is the library itself
  (`sqlalchemy`, `redis`, `botocore`). `instrument_sql()` raises none when a
  supported driver is installed.
- **Failed Redis and AWS calls (ADR-014, A52, A53):** the span has status ERROR
  without a description and an `exception` event with `exception.type` only. The
  text and the stack go to one ERROR record on the
  `staffops_otel_helper.failure` logger, in the span's context, sampled or not,
  retries included (the channel of SQL, below). Redis records have
  `db.system.name=redis`, `error.type` and `db.response.status_code`; AWS
  records `error.type`, the RPC keys of the span, `db.system.name` on DynamoDB,
  `http.response.status_code` and `aws.request_id`.
  - The Redis text is the server's without the arguments it quotes
    (`unknown command 'X', with args beginning with: ?`); a pipeline error keeps
    the command name (`Command # 2 (LPUSH ? ?) of pipeline caused error: …`). In
    an AWS text, credentials, signatures, tokens and signed URL parameters are
    `REDACTED` (also in XML and escaped JSON), and a response body botocore
    quotes in a parser error is dropped; a request value the service quotes
    stays, so treat the log pipeline as sensitive. At most 4096 characters. A
    linked exception (`__cause__`, `__context__`, a group member) is in the stack
    with its type and frames, without its text.
  - No record for a missing key, a `WatchError`, an `asyncio` cancellation, the
    errors `execute(raise_on_error=False)` returns, and an S3 `304`. Any other `3xx`
    error (S3 `301 PermanentRedirect`) is a failure.
  - `RedisCluster`: one record when your call fails, with the error it raises;
    none when redis-py follows a `MOVED`, `ASK` or `TRYAGAIN` and the call
    succeeds. A cluster pipeline sends a redirected command again on its own: a
    span inside the pipeline's, without a record.
  - A reply that your response callback or the decoder rejects is not a Redis
    failure: the span stays Unset and there is no record. A reply redis-py cannot
    parse (a corrupt length) is a failure. In a pipeline it stops
    the call: a failure, with a record without the error's text (not with the
    asyncio `RedisCluster`, which reads every reply first).
  - A script that is not loaded yet (`register_script`): redis-py sends
    `EVALSHA`, gets `NOSCRIPT`, loads the script and sends it again. Your call
    returns the value, but the first command failed: one ERROR span and one
    record per first use after a server restart or a failover. Recognise it by
    `db.response.status_code=NOSCRIPT`.
- **Redis and AWS values (A30):** Redis command spans carry
  `db.operation.name` (the command, `SET`; none on pipeline spans), as Go and
  Node.js. botocore SQS and SNS spans carry `messaging.system.name`
  (`aws.sqs`, `aws.sns`) and, unless `OTEL_SEMCONV_STABILITY_OPT_IN` holds
  `messaging` without `messaging/dup` (`http,messaging`), the older
  `messaging.system` (`aws_sqs`, `aws.sns`). `messaging.destination.name` is the
  queue name on SQS and the ARN on SNS; the queue URL is `aws.sqs.queue.url`,
  and, on every AWS span, the HTTP status is `http.response.status_code`.
  contrib's `messaging.url`, `messaging.destination`,
  `messaging.destination_kind`, `aws.queue_url` and `http.status_code` are no
  longer written. DynamoDB spans `db.system.name="aws.dynamodb"` next to
  the legacy `db.system="dynamodb"` (dropped when the value holds `database`
  without `database/dup`). Every botocore call span is named
  `<Service>.<Operation>` (contrib named an SNS publish `<topic> send`); SQS
  and SNS send/publish are PRODUCER, SQS receive CONSUMER (contrib's SQS spans
  were CLIENT), anything else CLIENT; SQS and SNS spans carry
  `messaging.operation.name` = the AWS operation. The RPC keys stay contrib's
  legacy `rpc.system`/`rpc.service`/`rpc.method` unless the variable holds
  `rpc` (`rpc.system.name`, `rpc.method="<Service>/<Operation>"`) or
  `rpc/dup` (both) — set `http,rpc` / `http,rpc/dup`, keeping `http`, or
  contrib falls back to the old HTTP conventions. A portless
  `http://` endpoint (LocalStack) records `server.port=80`, not 443.
- **HTTP opt-in metrics (A30):** `http.server.active_requests` and the HTTP
  body-size histograms are dropped unless `OTEL_HELPER_HTTP_OPT_IN_METRICS=true`
  or `TelemetryOptions(http_opt_in_metrics=True)`; the two durations are always
  recorded. The drop covers the contrib instrumentations the helper installs,
  so your own instrument of one of those names is kept.
- **Database attributes:** with the helper's default
  `OTEL_SEMCONV_STABILITY_OPT_IN=http,database/dup`, SQL spans carry
  `db.system.name` and the legacy `db.system`, like Go's `ext/otelsql`. Your
  value is normalized (A25): `database` → new keys only; anything without a
  database token (`http`) → both, as Go and Node.js; an empty value is unset
  (`http,database/dup`); every token is ASCII-folded (`HTTP/DUP` = `http/dup`).
  The helper writes the normalized value back to `os.environ`, so child
  processes started afterwards inherit it. A failed statement's span keeps
  status ERROR without the database error text — through `instrument_sql()`
  and the default `SQL` path of `setup_telemetry()` alike; if other code
  instrumented SQLAlchemy first, the helper keeps that and warns. In that case
  the only way to get the wrapper is to turn the deprecated default off
  (`OTEL_HELPER_EXTRA_INSTRUMENTATION=`, empty) and call `instrument_sql()`
  **before** the other code instruments SQLAlchemy. An engine created before
  `setup_telemetry()` is traced by `instrument_sql(engine)` (2026-11-03). Known
  gap: Python copies the dialect name unmapped (SQL Server → `mssql`, Go
  emits `microsoft.sql_server`); filter on both in cross-language queries.
- **Pool metric:** contrib sqlalchemy records the number of connections per
  engine, as `db.client.connections.usage` (attributes `pool.name`, `state`)
  before 0.67 and as `db.client.connection.count`
  (`db.client.connection.pool.name`, `db.client.connection.state`) from 0.67 on;
  an engine passed to `instrument_sql(engine)` uses the same name. A
  disabled-metrics pattern on either name drops it.
- **`db.client.operation.duration` (task A54):** contrib sqlalchemy records
  only the pool metric; the helper records the
  semconv operation duration (histogram, seconds, buckets `0.001 0.005 0.01
  0.05 0.1 0.5 1 5 10`, scope `StaffOps.OtelHelper.Sql` with this
  distribution's version and schema URL 1.45.0 — `staffops_otel_helper.ext.sql`
  before task SM14) once per
  statement of an engine traced through `instrument_sql()` (or the `SQL`
  path), **sampled or not**, from its own SQLAlchemy listeners. Attributes
  come from the connection: `db.system.name` (semconv value, so SQL Server is
  `microsoft.sql_server` here), `db.namespace` (not for SQLite: the file
  path), `server.address`, `server.port`, and in the default dup mode the
  legacy `db.system` and `db.name`; a failed statement adds `error.type` (the
  driver's error code — PostgreSQL SQLSTATE, MySQL error number — else
  `_OTHER`) and `db.response.status_code` (that code), the same values as its
  span. No `db.operation.name`, no `db.query.summary`, nothing from the
  statement text. A sampled statement span is the measurement's exemplar.
  One point per cursor execution, so a bulk insert split into
  `insertmanyvalues` pages records one per page, as contrib's spans. Not
  measured: connects, and a fetch that fails after its statement ended. An
  `error.type` your code sets on the span is not copied to the metric.
  `server.port` comes from the URL when it has a host (a URL without a port
  gives none), else from PostgreSQL's driver info (failed statements too, unless the driver has
  already closed the connection). A cancelled statement
  (`asyncio.CancelledError`, a client timeout) counts as `error.type=_OTHER`
  with the partial duration, as its span. A `handle_error` listener of yours
  on the `Engine` class, registered before `instrument_sql()`, that raises
  stops SQLAlchemy's listener chain: that failure then gets no point, no
  record and no span `error.type`.
- **One span per call (specs/semconv-v1.45 SV12, task SM15):** a statement
  has one span and one `db.client.operation.duration` point. Contrib's
  `connect` span (`Engine.connect()`, also under `Session` and `engine.begin()`,
  and `AsyncEngine.connect()`) is exported **only when the connect fails**: a
  pool checkout or a new connection that succeeds has no span. Until it fails
  the span is pending: it keeps the call's start time, the caller's context and
  the attributes contrib sets; a failure starts it with them, under your span,
  and it is failed as before (ERROR, `error.type`, a type-only `exception`
  event, one record, sampled or not). A span started inside a connect, failed
  or not, has your span as parent: on a failed connect it is a sibling of the
  `connect` span, and with no span of yours it is a root of its own trace. Only the helper's SQLAlchemy tracer does
  this: a `connect` span of your own, with `db.system.name` or not, is
  exported. Measured against PostgreSQL and MySQL (psycopg2, psycopg,
  PyMySQL, mysqlclient, asyncpg, aiomysql): a refused connect keeps one ERROR
  span and one record; a failed statement one span and one record. redis-py
  has one span per command, also when it retries inside `execute_command`
  (a connection the server closed, a refused connection).
- **Exception detail in a correlated log (task A36, ADR-014):** a failed
  SQLAlchemy span keeps no message or stack trace. Statement spans have no
  `exception` event (contrib records none); the `connect` span's event keeps
  only `exception.type`. A failed span writes one ERROR record on the
  `staffops_otel_helper.failure` logger (the `traced` channel: stdout JSON
  without a logs exporter, OTLP with one, never stderr), in the span's
  context, sampled or not (contrib reports nothing on an unsampled span, so
  the helper adds its own SQLAlchemy `handle_error` listener and catches
  around the `connect` span; a cancellation such as `KeyboardInterrupt`
  writes none): body and
  `exception.message` = `str(exc)` of the captured exception (on statement
  spans the DBAPI error, e.g. `sqlite3.OperationalError`; on `connect` the
  SQLAlchemy wrapper), `exception.type` = the qualified class name (or
  `__otel_error_type__`; the event gets the same value, where contrib's own
  events use the bare `__name__`), `exception.stacktrace` = the frames still
  running (your call down to the handler) above the exception's traceback,
  without the helper's and OpenTelemetry's frames, chained exceptions
  included, cut in the middle above 12 KiB; plus `db.system.name` (the
  semconv value of the dialect: `mssql` → `microsoft.sql_server`, `oracle` →
  `oracle.db`; the span keeps contrib's dialect name),
  `db.response.status_code` and `error.type` as on the span. A fetch that
  fails after its statement span ended successfully (`stream_results`,
  `yield_per`) writes no record: that span did not fail.
  Without a captured exception the dropped status description is the body
  and the only detail attribute. A failed statement inside your own `traced`
  block gives two records: the database span's and yours. The text can quote statement values (`unable to open database:
  /path/x.db`, `Duplicate entry 'x'`): treat the log pipeline as sensitive.
- **SQL error codes (contract D16, task A44):** when a SQLAlchemy span (a
  statement or the `connect` span) ends with status ERROR and has no
  `error.type` yet, the helper writes `db.response.status_code` and
  `error.type` = the driver's error code, as Go (Node.js: a later task of
  this batch; .NET measured for PostgreSQL only):

  | `db.system.name` / `db.system` | Code read | Accepted |
  |---|---|---|
  | `postgresql` | `pgcode` (psycopg2), then `sqlstate` (psycopg 3, asyncpg), then `diag.sqlstate`; on the exception, then on its `__cause__` (asyncpg through SQLAlchemy) | a SQLSTATE: `^[0-9A-Z]{5}$` with at least one digit (`23505`, `42P01`, an application `P0001`; a socket code such as `EPIPE` is rejected) |
  | `mysql`, `mariadb` | `args[0]` of a driver error (pymysql, mysqlclient), the exception or its `__cause__`; never of another exception | an `int` 1–65535 outside the client range 2000–2999 (`1062`; `2003` connection refused and `2013` server lost are client errors) |
  | anything else (`sqlite`, `mssql`, ...) | — | — |

  Without an accepted code the span gets `error.type=_OTHER` and no
  `db.response.status_code`: connection refused, and server-side connect
  errors when the driver carries no code (psycopg2 / psycopg 3; asyncpg
  `28P01` and pymysql `1045` carry their code), a client error, an `OSError`
  (its `args[0]` is an errno: aiomysql's `2013` raised from
  `ConnectionResetError(104)` gives `_OTHER`, never `104`), SQLite, another
  database. The message text never reaches these attributes, and a value
  already on the span (set by contrib, a listener or your code) is never
  overwritten; a `db.response.status_code` already there without an
  `error.type` gives `error.type` = that value (semconv: they SHOULD match). The exception is the one contrib's `handle_error`
  listener sees (taken from `sys.exc_info()` while SQLAlchemy handles it,
  only when its text equals contrib's status description), or the one the
  `connect` span records. Not covered: SQLAlchemy instrumented by other code
  first (warned, see above). **SQLite residual:** contrib writes the database
  **file path** into `db.namespace` / `db.name`; the helper leaves both as
  contrib writes them (it cannot tell a SQLite span when the keys arrive).
  Go writes no `db.namespace` for SQLite.
- **Span names (contract task A57, design D16 amendment of 2026-12-01; the
  same in Go, Node.js and .NET).** A span that carries the statement
  (`db.query.text` / `db.statement`) gets `db.query.summary` — its operations
  and tables in order, as written, at most 255 characters (`INSERT orders`,
  `SELECT orders customers`, `CREATE TABLE orders`; comments and literals never
  count; `PRAGMA`, `ATTACH`, `DETACH` give the command alone) — and is named
  by it when it ends; without a summary (`VALUES (1)`, a comment only) it is
  named after `db.namespace` (never for SQLite, whose value is the file path),
  else `server.address:server.port`, else `db.system.name` (`sqlite`).
  Contrib's names (`INSERT <database>`, `INSERT /var/data/app.db`) are
  replaced; `connect` keeps its name. Contrib's `db.operation.name` (its first
  word plus the database name) is dropped (owner ruling R1); the legacy
  `db.operation` of the dup mode stays. The parse runs on your thread when the
  span ends: summaries of statements up to 4 096 characters are cached (512
  entries, in process memory, never exported), only the first 65 536
  characters are read, and a `'…'` string (or a MySQL `"…"` string) with a
  backslash ends what is read, in every dialect (fail closed). It reads the stored
  `db.query.text`, so with `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT` set the summary
  comes from the cut text.

### Raw database drivers

An application that uses a driver without SQLAlchemy needs nothing but
`instrument_sql()` (or the default `SQL` path of `setup_telemetry()`), before its
first connection:

```python
from staffops_otel_helper import setup_telemetry
from staffops_otel_helper.ext.sql import instrument_sql

instrument_sql()
setup_telemetry()

import psycopg

with psycopg.connect("host=db dbname=shop user=app") as conn:
    conn.execute("SELECT id FROM orders WHERE id = %s", (42,))   # one span, one point
```

Names, attributes, error codes, the failure record and the metric are the ones
described above for SQLAlchemy; the table of drivers and versions is in the
README. What is particular to drivers:

- **One span per API call** (`execute`, `executemany`, `callproc`), also when
  your cursor class retries or calls itself. psycopg2's `execute_values` and
  `execute_batch` call `execute` once per page: one span per page.
- **Text.** A statement given as `str` is written to the span as it is, values
  included, so pass values as parameters. **Do not execute the `str` of
  `mogrify()`** (PyMySQL, mysqlclient, `psycopg.ClientCursor`) **or of a composed
  statement's `as_string()`**: the values are in it and nothing tells it from a
  statement you wrote. Execute the composed object itself: its `sql.Literal` parts
  are written as `?`. A `bytes` statement (psycopg2's `mogrify`, `execute_values`
  and `execute_batch`) has `db.query.summary` and no text. `callproc` has
  `db.stored_procedure.name` and the name `CALL <procedure>`.
- **A converter that rejects a row value** is not a database failure. PyMySQL
  and mysqlclient convert rows inside `execute`; when one of those converters
  raises, the exception reaches your code, the span stays Unset, the point is a
  successful one and no record is written. The value is in your exception: if
  nothing catches it, the failure record of the server span or of your `traced`
  span writes its message, as for any exception.
  When the value stopped the call before its work was done, the call is a failure
  (ERROR, `_OTHER`) and its record has the exception's type and frames, none of its
  text: an `executemany`, or an `execute` that was still reading the results of an
  earlier statement. The same holds through SQLAlchemy over these two and over
  `psycopg_async`, aiomysql, asyncmy and asyncpg, which also convert inside
  `execute`. With any other driver a value rejected inside `execute` is a failed
  statement, and the text of its exception is in the record. *(2026-12-09)*
  asyncmy 0.3.0 converts rows in new compiled parsers; the rule covers them, and
  0.2.x as before.
- **A parameter the driver cannot convert** is a failure (ERROR, `_OTHER`, one
  record): the call did not run. The text of the exception goes to the log record,
  so an encoder or dumper of yours that quotes the value in its error writes the
  value to your logs.
- **A cancelled or interrupted call** (`asyncio` cancellation,
  `KeyboardInterrupt`) is ERROR with `error.type=_OTHER` and has no record, as
  through SQLAlchemy.
- **Under SQLAlchemy** the driver adds nothing: no second span, none for
  `pool_pre_ping` and none for the queries of a new connection, with the sync and
  the asyncio engine. Statements on `engine.raw_connection()`, and those of an
  engine SQLAlchemy's instrumentation does not trace (created before
  `instrument_sql()`), have the driver's span. So do queries SQLAlchemy sends on a
  raw cursor of a connection you hold: with MySQL,
  `execution_options(isolation_level=...)` gives two spans and two points (`SET`,
  `COMMIT`; none for `AUTOCOMMIT`, and none for the reset when the connection goes
  back), and `get_isolation_level()` gives one with every driver. The
  `isolation_level` of `create_engine()` gives none. Statements of your own pool
  `reset`, `checkin` and `connect` listeners are not traced. An `Engine`
  `do_execute` listener of yours, registered before the helper, that runs the
  statement itself and returns `True` gives two spans.
- **Your objects.** `isinstance`, `cursor_factory`, `connection_factory`, row
  factories, named cursors and context managers work as without the helper.
  PyMySQL and mysqlclient connections and cursors are proxies, psycopg2
  connections and all psycopg cursors are subclasses, so `type(x) is ...` is
  false for them. psycopg connections are psycopg's own.
- **Address.** The configured host and port; a Unix socket is its path
  (PostgreSQL `<dir>/.s.PGSQL.<port>`) without a port. mysqlclient: from the
  arguments of `connect()`, so nothing when they come from `read_default_file`.
  Unlike a SQLAlchemy URL without a port, the driver knows the default port and
  writes it.

Not traced, as in the upstream instrumentations: a failed `connect()` (no span, no
record), `commit` / `rollback`, `COPY`, psycopg's `stream()`, connections made by
`pymysql.Connection(...)` or by a `connect` you imported with `from ... import
connect` before the helper ran, cursors you build from their class
(`psycopg.ClientCursor(conn)`, `RealDictCursor(conn)`), and cursors of a
`cursor_factory` you assign to a psycopg connection after `connect()`. PyMySQL and
mysqlclient cursors are proxies around your cursor, so `cursor.connection.cursor()`
and a method of your own cursor class that calls `self.execute` are not traced
either (with psycopg and psycopg2 the latter is). A `cursor_factory` or `connection_factory`
that is a function and not a class works and is not traced (one warning). In
psycopg's pipeline mode, and on psycopg2 `async_=1` connections, the server
answers after `execute` returned: the span shows the send, and a later error is
not on it. `psycopg_pool` with `check=ConnectionPool.check_connection` runs an empty
statement per checkout: one span and one point each, named after the database.

A driver your code instrumented first (its contrib instrumentor,
`opentelemetry-instrument`, or `dbapi.wrap_connect`) is left as it is, with one
warning on `staffops_otel_helper.ext.sql`; it then has a second span under
SQLAlchemy. After the helper, `instrument()` of that instrumentor does nothing and
`uninstrument()` removes the helper's. A failure inside the instrumentation never
reaches your call; a warning names the driver, what is lost and the exception's
type, once per process for each.

To turn the drivers off, instrument one engine (`instrument_sql(engine=...)`), or
call `PyMySQLInstrumentor().uninstrument()` (`MySQLClientInstrumentor`,
`Psycopg2Instrumentor`, `PsycopgInstrumentor`) after the setup.

### MongoDB

The `[mongo]` extra installs pymongo (4.17 to 4.20); it is not in `[all]`, and
`OTEL_HELPER_EXTRA_INSTRUMENTATION` has no `MONGO` entry. Instrument once,
after the setup and before the first client:

```python
from pymongo import MongoClient

from staffops_otel_helper import setup_telemetry
from staffops_otel_helper.ext.mongo import instrument_mongo

setup_telemetry()
instrument_mongo()  # metric_target=False drops db.namespace / db.collection.name from the metric only

client = MongoClient("mongodb://db.example.com:27017/?replicaSet=rs0")
orders = client["shop"]["orders"]
orders.insert_one({"_id": 1})                  # span "insert orders"
for order in orders.find({}).batch_size(100):  # "find orders", then one "getMore orders" per batch
    ...
```

`AsyncMongoClient` is traced the same way. `instrument_mongo()` returns `True`
when pymongo is patched; `False`, with one diagnostics line on
`staffops_otel_helper.ext.mongo` and nothing patched, when the installed pymongo
is outside the tested minors or lacks a patched function. A second call replaces
the options. Without pymongo it raises `ImportError` naming the extra.

**How it works.** pymongo has no operation hook and contrib's pymongo
instrumentation (not used) makes one span per command, so the helper wraps two
private paths: `MongoClient._retry_internal` / `AsyncMongoClient._retry_internal`
(every retryable read and write, each cursor batch, commit and abort, with server
selection and retries inside) and the bulk `execute` of `insert_many`,
`bulk_write` and the client `bulk_write`, which raise their errors outside the
first path. While a helper span is active, no second one starts. The wrappers
take any arguments and read only pymongo's operation label and the bulk object.
The helper's `CommandListener`, registered by `instrument_mongo()`, writes the
first command's name, database and collection, `network.peer.*`, the cursor id
and the attempt events onto the helper's span only: a command outside a helper
operation (a `killCursors`, a background check) never touches your current span.

**Span rules** (specs/mongodb-instrumentation MG-D2):

| What | Value |
|---|---|
| Name | `{db.operation.name} {db.collection.name}`, else `{…} {db.namespace}`, else `{…} {server.address[:server.port]}` |
| `db.operation.name` | the command the call sends: `find` (also `find_one`), `insert` (`insert_one`, `insert_many`), `update` (`update_*`, `replace_one`), `delete`, `findAndModify` (`find_one_and_*`), `aggregate` (`aggregate`, `count_documents`, `watch`), `count` (`estimated_document_count`), `getMore`, `createIndexes`, `dropIndexes`, `listIndexes`, `listCollections`, `listDatabases`, `create` (collection or view), `drop`, `renameCollection`, `commitTransaction`, `abortTransaction`, the first key of `db.command(...)` |
| Bulk name | `insert` / `update` / `delete` when every request is the same of `InsertOne`, `UpdateOne`, `UpdateMany`, `ReplaceOne`, `DeleteOne`, `DeleteMany`; otherwise `bulkWrite`; a client `bulk_write` is `bulkWrite admin` (`db.namespace=admin`, no collection) |
| `db.operation.batch.size` | the number of requests of a `bulk_write` (collection or client) with two or more; never on `insert_many` |
| `db.collection.name` | the collection a collection command targets (`find`, `insert`, `aggregate` on a collection, `getMore`'s `collection`, …); none for database commands (`listCollections`, `createUser`, `ping`) |
| `server.address` / `server.port` | the client's configured seeds (pymongo's parsed host list, lower case): one endpoint → its host, and its port when not 27017; several → sorted, comma-joined, at most five, with ports when one is not 27017; SRV → `mongodb+srv://<host>` |
| `network.peer.address` / `.port` | the server of the last command sent |
| `db.mongodb.cursor_id` | the cursor the call created (non-zero) or the `getMore` continued; each `getMore` span links to the span that created the cursor (an in-process map of up to 4096 open cursors) |

**Failures** (MG-D5). A call that raises ends ERROR without a description.
`db.response.status_code` and `error.type` hold the server code as a string:
`OperationFailure.code`; for `BulkWriteError` the write error with the lowest
index, then the first write-concern error; for `ClientBulkWriteException` the
same, then its `error` (an exception's code, else its class name; a reply's
code). Without a server code `error.type` is the exception's
`module.qualname` (`pymongo.errors.ServerSelectionTimeoutError`). The span gets
an `exception` event with `exception.type` only; the message and the stack go to
one ERROR record in the span's context, written once, sampled or not, on the
logger `staffops_otel_helper.failure.mongo` with `db.system.name`,
`db.response.status_code` and `error.type`; exported through OTLP under the
scope `StaffOps.OtelHelper.Mongo` with the helper's version and schema URL 1.45.0, and on the stdout
fallback with `"logger": "StaffOps.OtelHelper.Mongo"`. A sensitive command
(`authenticate`, `saslStart`, `saslContinue`, `getnonce`, `createUser`,
`updateUser`, `copydb*`, a `hello` with `speculativeAuthenticate`) records an
empty body and message and a stack without text or source lines. The record text
is the server's message only (`errmsg`; for a bulk error `batch op errors occurred: `
and the message of the lowest-index write error, else of the write-concern
error), never pymongo's `, full error: {…}` suffix, a failed request's document
(`op`) or `errInfo`; the stack's message line is the same text. A duplicate-key
message quotes the key: it is in the record, never on the span.

Not failures: the caller's cancellation (`asyncio.CancelledError`, and on the
sync client `KeyboardInterrupt` / `SystemExit`): span Unset, no record, a point
without `error.type`; an `abortTransaction` error, which pymongo swallows: Unset.
A timeout (`pymongo.timeout()`, `maxTimeMS`, code 50) is a failure.

**Retries.** An attempt that sent a command, failed, and was retried leaves one
span event `otelhelper.db.attempt_failed` with `error.type`,
`db.response.status_code` (when the server sent a code) and that attempt's
`network.peer.*`, never a message. In a bulk, a command after a failed one is a
retry only with the same command name and the same `txnNumber`, outside a
transaction. An attempt that failed before sending (server selection, pool
checkout) leaves no event.

**Metric.** `db.client.operation.duration` (seconds, buckets 0.001 … 10) once
per call, equal to the span's duration, recorded inside the span's context (the
exemplar is the operation span when it is sampled), with `db.system.name`,
`db.namespace`, `db.collection.name`, `db.operation.name`, `server.address` /
`server.port` and, on a failure, `error.type` / `db.response.status_code`;
never `network.peer.*`, cursor ids or the legacy `db.system`. Scope
`StaffOps.OtelHelper.Mongo`, schema URL 1.45.0.

**Recorded gaps and limits.**

- A call whose server selection or pool checkout fails sends no command: its
  span has no `db.namespace`, `db.collection.name`, `network.peer.*` or code,
  is named `{op} {server.address}` with `op` taken from pymongo's operation
  label (`rename` → `renameCollection`, `count_documents` → `count`), and lands
  in no `db.namespace` node of the service graph. A bulk always has its
  namespace and collection.
- Namespace, collection and the operation name of a non-bulk call are set
  from the first command, after the span starts (semconv asks for them at
  start).
- A client created before `instrument_mongo()` lacks the listener: its spans
  have only the label's name and the configured address (one diagnostics line
  per process). Create clients after the call.
- `create_collection(check_exists=True)` is two spans (`listCollections`, then
  `create`). Iterating a cursor (`list(cursor)` included) is one `getMore` span
  per batch; an idle change stream has about one `getMore` span per await
  period (`max_await_time_ms`).
- Exhaust cursors (`CursorType.EXHAUST`) read their later batches over the
  pinned connection. pymongo 4.17 to 4.20.0 does that outside the patched path:
  those batches have **no span** (only the `find`). From 4.20.1 they pass through
  it: each batch is a `getMore {collection}` span with the cursor id (corrected
  2026-12-10, MT5 review).
- One listener serves every client of the process, so commands pymongo sends
  through its own internal clients (client-side field level encryption: the key
  vault `find`, mongocryptd) inside an application call are counted as that
  call's commands: they can name an operation that sent no command of its own
  and give its `network.peer.*` (recorded gap, MT5 review 2026-12-10).
- Commit and abort are named from the session call, not from pymongo's internal
  label (4.13 and 4.14 labelled both `abortTransaction`).
- pymongo before 4.17 sends `create`, `createIndexes`, `dropIndexes`,
  `renameCollection`, `drop`, `dropDatabase` and `db.command(...)` outside the
  patched path (no span), which is why 4.17 is the floor.
- GridFS goes through the patched paths: one span per inner operation.
- Libraries that call pymongo go through the same paths and are traced; code
  that patches the same private functions after the helper may hide its spans.
- The record of an unsampled call, or of a trace the gateway's tail sampler
  drops, carries ids of a trace the backend does not keep: Loki → Tempo does not
  resolve for it, and neither does such a metric exemplar.

### Deprecated: `OTEL_HELPER_EXTRA_INSTRUMENTATION`

Still effective in 0.3 and removed in 1.0. It turns extension instrumentors on
from a comma list (`SQL`, `REDIS`, `AWS`; default `SQL`, so SQLAlchemy and the
raw drivers are instrumented when the `[sql]` extra and the library are installed).
Setting it — even to an empty value, which turns the `SQL` default off — logs a
deprecation warning, and so does the implicit `SQL` default when it instruments
something. Migrate to the explicit `ext` calls above; setup then finds the
instrumentors active and logs nothing. Without the extra, activation is skipped
silently.

---

## 10. Metrics without a Collector (Prometheus `/metrics`)

With no metrics endpoint configured, metrics are served on
`http://<host>:9464/metrics` (`OTEL_HELPER_METRICS_PORT`) by a helper-owned
listener: dual-stack (`[::]`, IPv4 fallback), `GET`/`HEAD /metrics` only
(other paths 404, other methods 405), Gauges in unit `1` with the `_ratio`
suffix as Go writes them, attribute keys that collide once sanitized merged into
one label (`a.b`/`a_b` → `a_b="x;y"`, as Go). An idle connection is closed after
10 s; no listener runs when another MeterProvider was installed first. The registry is
dedicated: only OTel-produced series, no `process_*` / `python_*` and nothing
your code registers on `prometheus_client.REGISTRY`.

The standard `OTEL_EXPORTER_PROMETHEUS_PORT` beats `OTEL_HELPER_METRICS_PORT`
(code `prometheus_metrics_port` still wins; `0` = no listener), and
`OTEL_EXPORTER_PROMETHEUS_HOST` sets the bind address — an IP literal or
`localhost` (`127.0.0.1`); read it back as
`options.resolved.prometheus_metrics_host` (`""` = every interface). Unset binds
every interface, not the spec default `localhost`, so a scraper in another pod
reaches it; an invalid value is warned and every interface is used. Neither
variable turns the listener on (that still takes the `prometheus` exporter),
and an address the host does not own makes `setup_telemetry()` raise like a
busy port (A29).

### System and process metrics

`setup_telemetry()` runs contrib's `SystemMetricsInstrumentor` (psutil) through a
wrapper that creates its metrics with the semantic conventions v1.45 names,
units and attribute keys (2026-12-09, specs/semconv-v1.45 SV-D13). The scope
name and version stay contrib's; the schema URL is `1.45.0` (contrib asks for
`1.11.0`; task SM14), because every instrument of that meter is rewritten.

| contrib name (unit) | Name now (unit) |
|---|---|
| `system.network.connections` (`connections`) | `system.network.connection.count` (`{connection}`) |
| `system.network.packets` (`packets`) | `system.network.packet.count` (`{packet}`) |
| `system.network.dropped_packets` (`packets`) | `system.network.packet.dropped` (`{packet}`) |
| `system.disk.time` (`s`) | `system.disk.operation_time` (`s`) |
| `system.swap.usage` (`pages`; the values are bytes) | `system.paging.usage` (`By`) |
| `system.swap.utilization` | `system.paging.utilization` |
| `process.open_file_descriptor.count` | `process.unix.file_descriptor.count` (`{file_descriptor}`) |

Attribute keys: `state` → `cpu.mode` (CPU; `irq` is written `interrupt`),
`system.memory.state`, `system.paging.state`, `network.connection.state`;
`cpu` → `cpu.logical_number`, 0-based (contrib counts from 1); `device` →
`system.device.name` (disk metrics and `system.network.packet.count`) or
`network.interface.name` (the other network metrics); `direction` →
`disk.io.direction` or `network.io.direction`; `type` → `cpu.mode`
(`process.cpu.time`) or `process.context_switch.type`; `protocol` →
`network.transport`. Connection states are the v1.45 values (`established`,
`syn_received`, `closed`, …); states with no v1.45 value (`DELETE_TCB`, `BOUND`)
are written as psutil gives them, and UDP sockets (psutil's `NONE`) have no
`network.connection.state` (the v1.45 states are TCP states). The connection
count drops `family` and the socket `type` and adds the IPv4 and IPv6 counts. Memory states stay contrib's
(`used`, `free`, `cached`; v1.45 deprecates the last two and adds `available`,
which a rename cannot compute). `cpython.gc.*` drop contrib's extra `generation`
text label and keep `cpython.gc.generation`. `system.paging.usage` is an
UpDownCounter, as v1.45 defines it (contrib: a Gauge); on `/metrics` it is still
the gauge `system_paging_usage_bytes`.

Not changed: `system.thread_count` (the threads of this process, despite the
name; not in semconv), the units of metrics v1.45 did not rename
(`system.disk.operations` in `operations`, `process.thread.count` without a unit),
and `system.memory.usage` as a Gauge (v1.45: UpDownCounter; not renamed). A
callback that is a generator object instead of a function cannot be rewritten:
one warning, and its points keep contrib's keys. On macOS contrib has
no connection metric.

**`process.runtime.cpython.*` are not exported.** Use the standard metrics of the
same instrumentor:

| Removed | Use |
|---|---|
| `process.runtime.cpython.memory` (`type=rss` / `vms`) | `process.memory.usage` / `process.memory.virtual` |
| `process.runtime.cpython.cpu_time` | `process.cpu.time` |
| `process.runtime.cpython.thread_count` | `process.thread.count` |
| `process.runtime.cpython.context_switches` | `process.context_switches` |
| `process.runtime.cpython.cpu.utilization` | `process.cpu.utilization` (divided by the CPU count) |
| `process.runtime.cpython.gc_count` | `cpython.gc.collections`, the closest: it counts collections per generation, while `gc_count` was `gc.get_count()`, the current allocation count since each generation's last collection |

The helper has no switch for them. If you need them, instrument
`SystemMetricsInstrumentor` yourself before `setup_telemetry()`, with your own
`config`: the helper then leaves it alone (one warning) and every system metric
keeps contrib's names, units and keys. Without that, an instance you instrumented
first also keeps its `config` and `labels` (earlier versions reset them).

**Turning metrics off.** `OTEL_HELPER_DISABLED_METRICS` /
`disabled_metrics` drop a renamed metric when the pattern matches its old or its
new name (`process.open_file_descriptor.count` and
`process.unix.file_descriptor.count` both remove it); the old name only matches in
contrib's scope, so your own metric of the new name stays.
`OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS` (contrib's variable, globs) keeps
its meaning, and the helper also matches it against the metric names, old and
new: `system.paging.*` excludes the two swap metrics.

### Choosing exporters

| `OTEL_METRICS_EXPORTER` | Behavior |
|---|---|
| _(unset)_ | OTLP when a metrics endpoint is configured, else Prometheus |
| `otlp` | OTLP only. Without a metrics endpoint: warning and the unset behavior |
| `prometheus` | `/metrics` only, even when an OTLP endpoint is set |
| `otlp,prometheus` | both, from one `MeterProvider` (same values) |
| `console` | SDK console exporter (stdout) |
| `none` | metrics off |

`TelemetryOptions(metric_exporters=[...])` wins over the variable and over the
deprecated `OTEL_HELPER_DISABLED_SIGNALS` (in code, `["otlp"]` without an
endpoint, an unknown value — `logging` included, an alias in the variable only
— or `none` with other values raises; duplicates are dropped, so
`["none", "none"]` disables metrics). `OTEL_METRIC_EXPORT_INTERVAL` /
`export_interval_ms` sets the push interval (default 30000 ms): the variable
takes ASCII digits with an optional `+` (any number of digits; leading zeros ignored), > 0, else warned and 30 000; above 2 147 483 647 clamped with a warning; `export_interval_ms` outside [1, 2 147 483 647] raises.

### Multi-worker servers

The standalone listener binds one port per process: under `gunicorn -w 4` the
second worker cannot bind it, and each worker would expose only its own
metrics. Mount the endpoint on the application instead:

```python
from fastapi import FastAPI
from staffops_otel_helper import setup_telemetry, metrics_app, TelemetryOptions

setup_telemetry(TelemetryOptions(
    metric_exporters=["prometheus"],   # or ["otlp", "prometheus"]
    prometheus_metrics_port=0,          # no standalone listener
))
app = FastAPI()
app.add_route("/metrics", metrics_app())   # serves exactly /metrics (200)
```

Register it on the exact path, with `app.add_route("/metrics", metrics_app())`
or `Route("/metrics", metrics_app())` in a Starlette route list. Do not use
`app.mount("/metrics", ...)`: a mount answers `/metrics` with a redirect to
`/metrics/`, so a scraper or probe that does not follow redirects sees a
non-200 response.

If the port is busy and not disabled, `setup_telemetry()` raises a
`RuntimeError` that names `metrics_app()` as the fix (and installs nothing).
For per-process series behind one port, see `prometheus_client`'s
multiprocess mode.

### `metrics_app()` status codes

| State | Status |
|---|---|
| Before setup, or setup failed | 503 |
| Prometheus off by configuration (`OTEL_SDK_DISABLED=true`, metrics disabled, `OTEL_METRICS_EXPORTER` without `prometheus`) | 200, empty body (the target stays `up`) |
| Running with a Prometheus reader | 200, the OTel series |
| After `shutdown_telemetry()` | 503 |

A target scraped before setup or after shutdown reports `up=0`: scrape only
while the app is serving.

`OTEL_HELPER_DISABLED_METRICS` applies to every exporter; Views are per
provider, not per reader. To expose fewer series on `/metrics` than you push,
filter at scrape time (`metric_relabel_configs`).

---

## 11. OTLP endpoint, protocol, TLS and exporter options

The helper resolves the endpoint, the TLS decision (scheme versus
`*_INSECURE` conflicts), headers, timeout and compression itself, per signal,
and passes them to the exporters explicitly. Certificates
(`*_CERTIFICATE`, `*_CLIENT_CERTIFICATE`, `*_CLIENT_KEY`) are read by the SDK.

### Endpoints

| Where | Value | What is used |
|---|---|---|
| env `OTEL_EXPORTER_OTLP_ENDPOINT` | `http(s)://host:port[/prefix]` | as given; for `http/protobuf` `/v1/<signal>` is appended after the prefix |
| env `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT` | full URL | **used as-is** (no path appended) |
| code `otel_endpoint` | URL | `/v1/<signal>` always appended for `http/protobuf` (a value already ending in `/v1/traces` becomes `/v1/traces/v1/traces`: use `traces_endpoint`) |
| code `traces_endpoint` / `metrics_endpoint` / `logs_endpoint` | full URL | used as-is |
| env or code, schemeless | `host[:port]` | `https://` (or `http://` with `INSECURE=true`), port 4317/4318; deprecated for `http/protobuf` |

- gRPC URL without a port → `:4317` + "set an explicit port" warning.
  `http/protobuf` URL without a port → 443 / 80.
- gRPC endpoint with a path (other than `/`): the path is ignored (gRPC dials
  `host:port`) and warned once per variable, naming the variable only —
  `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://c:4317/v1/traces` exports to
  `c:4317`. A code endpoint warns too and does not raise (A29).
- User info, query and fragment are stripped and warned (redacted); put
  credentials in `OTEL_EXPORTER_OTLP_HEADERS`, e.g.
  `Authorization=Basic%20<base64>`.
- `unix://`, `ftp://` or `scheme:/path` values leave the signal unconfigured.
- Values are split by RFC 3986 (the authority ends at `/`, `?` or `#`). An
  unparseable value is always shown as `<unparseable URL>` (never partly) and
  falls back; in code it raises. Unparseable: a control character or a
  backslash anywhere, an empty host (`http://:4317`, `http:///x`, `//h:4317`),
  a port outside 1–65535 (port `0` included), a space, `%` or IPv6 zone id in
  the host, a host byte outside the RFC 3986 reg-name set (`a{b`), a host
  ending in a number that is not a canonical dotted quad (`127.1`,
  `1.2.3.256`), a non-ASCII host that fails IDNA, and — for `http/protobuf` —
  an invalid `%` escape in the path (`/%zz`). Surrounding whitespace is trimmed.
- Hosts are lowercased; non-ASCII hosts are converted to punycode with UTS #46
  non-transitional processing and IDNA 2008 validation (the `idna` package):
  `bücher.de` → `xn--bcher-kva.de`, `straße.de` → `xn--strae-oqa.de`. IDNA 2008
  rejects some hosts Go and Node.js accept (emoji, `_` next to non-ASCII text,
  labels over 63 characters). Ports compare numerically, whatever their length
  (`04318` = 4318). Valid path escapes are kept verbatim (`/a%2Fb` is sent as
  `/a%2Fb`).
- An empty `?` or `#` is removed with the userinfo/query warning. An `@` (or
  `%40`) in the path or query is warned ("misplaced credentials?", variable name
  only) and the endpoint is used as written; diagnostics never show such a
  path. An opaque value (`unix:/…`) is shown as its scheme only (`unix:`).
- IPv6 literals work (`http://[::1]:4318`); zone ids (`[fe80::1%eth0]`) are
  invalid.
- Kubernetes: a host that ends in a number must be a canonical dotted quad, so
  a short name in an all-digit namespace (`collector.2024`) is **invalid** —
  use the FQDN (`collector.2024.svc.cluster.local`) or `collector.2024.svc`.
  One trailing `.` is fine (`10.0.0.1.`).
- With an `@` (or `%40`) in the path or query, diagnostics show only
  `<scheme>://` (`<schemeless endpoint>` for a schemeless value).
- An unparseable `OTEL_EXPORTER_OTLP[_<SIGNAL>]_INSECURE` warns even when no
  endpoint is configured. An empty code `otlp_protocol` or `compression` is
  "not set": the environment, then the default, applies.

### Protocol

Code `otlp_protocol` > `OTEL_EXPORTER_OTLP_<SIGNAL>_PROTOCOL` >
`OTEL_EXPORTER_OTLP_PROTOCOL` > port `4318` on that signal's endpoint →
`http/protobuf` (logged at INFO) > `grpc`. `http/json` has no exporter here:
from the environment it is warned and ignored, in code it raises.

### TLS

| Endpoint | `INSECURE` | Transport |
|---|---|---|
| `https://…` | any | TLS (a `true` is warned) |
| `http://…` | any | plaintext (a `false` is warned) |
| schemeless | unset / not `true` | TLS |
| schemeless | `true` | plaintext |

`OTEL_EXPORTER_OTLP[_<SIGNAL>]_INSECURE` and `TelemetryOptions(insecure=...)`
only decide for schemeless endpoints. In code, `insecure` contradicting the
code URL's scheme raises. `OTEL_EXPORTER_OTLP_CERTIFICATE` (and per signal)
sets the CA; with a plaintext endpoint it is warned and ignored.

### Timeout, compression, headers

| Setting | Rule |
|---|---|
| `*_TIMEOUT` | Milliseconds, plain decimal (`500`, `2500.5`; not `1e3`, `.5`, `+5`), clamped to [1 ms, 24 h] with a warning. Below 100 warns "looks like seconds". Code: `export_timeout_ms` (default `None` = env, else SDK 10 s) |
| `*_COMPRESSION` | `gzip` or `none`, case-insensitive; anything else (`deflate`) warns and uses `gzip`. Default `gzip`. Code: `compression` |
| `*_HEADERS` | `k1=v1,k2=v2`; keys `[A-Za-z0-9._-]+`, lowercased, last wins; values percent-decoded and trimmed. A malformed item or invalid key is skipped; an invalid `%` escape keeps the whole value literal; a decoded control character skips the item. Warnings name the position only. The values and each space-separated part of them (the token of `Bearer <token>`), 4 characters or more — raw, decoded, JSON-escaped once and twice, HTML-escaped JSON, form-encoded, `repr` — are masked as `<redacted>` in the SDK OTLP exporters' log records: the HTTP reason phrase and, from exporter 1.45, the gRPC status details are server text a proxy may fill with the request; the exporters never log a response body (A29). A filter on the `opentelemetry.exporter.otlp.*` exporter loggers does it, added by the first `setup_telemetry()` and kept for the process. Limits: only records logged on those loggers (not their child loggers or other SDK loggers); a traceback that needed masking is folded into the message and `exc_info` cleared, so handlers that read `exc_info` (OTel `LoggingHandler`, error trackers) get no exception for that record; any configured value of 4+ characters is masked wherever it appears (`prod` also in a host name). The values masked are those `setup_telemetry()` built the exporters with plus the variables' current values, so deleting `OTEL_EXPORTER_OTLP_HEADERS` after setup does not unmask what is still sent; overlapping values are masked as one span; a leading `Bearer`/`Basic`/`Digest`/`Negotiate` is not masked on its own |
| Fallback order | invalid per-signal value → warning → generic value → default |
| Redirects (A31) | An `http/protobuf` export answered with a `3xx` is never followed: the helper's `requests.Session` (`session=`) has redirects off, also a credential-provider session. The export is dropped, it is not retried, and one ERROR per process, signal and status code goes to `staffops_otel_helper.export`: `otelhelper: the OTLP endpoint for traces answered HTTP 307 (a redirect); redirects are not followed, so these traces are not exported: configure the final endpoint URL signal=traces status=307`. The `Location` value is never logged. The response hook also raises a `requests.exceptions.RequestException` subclass (not a connection error or a timeout) whose text names only the signal and status, so the exporter returns **FAILURE** on both bounds without a retry, writes its own export error for every refused batch (`Failed to export span batch code: None, reason: OTLP export answered HTTP 307, a redirect; not followed (signal=traces status=307)` on 1.42; `Failed to export spans batch …` on 1.45 (the logs exporter's own errors pass through the SDK `DuplicateFilter`: one per message template per 20-second window)), and the SDK self-metrics count the batch as failed; without it both bounds count a `3xx` as a success (1.42 `Response.ok`, 1.45 `200 <= status < 400` in `opentelemetry/exporter/otlp/common/http.py`). The response is closed unread, and with it the connection, so a refused connection is never reused. With `OTEL_PYTHON_SDK_INTERNAL_METRICS_ENABLED=true` the SDK self-metrics record the failed batch with `error.type=OTLPRedirectRefused` (the SDK uses `type(error).__qualname__`) and without `http.response.status_code` (the exception carries no response). A credential-provider loader that returns no session gets a plain refusing session; if the SDK's private loader is missing, one WARNING names the variable and that provider's session keeps the SDK's redirect handling. **gRPC (task A51):** grpcio never follows a redirect either; an HTTP/2 `3xx` answer fails the export with `StatusCode.UNKNOWN` (`Received http2 header with status: 307`), not retried. The helper wraps the exporter's stub (`_stub`, and the `_client` already built) so that `Export` writes the same ERROR line once per process, signal and status and raises the same `RpcError`; the exporter then logs its own `Failed to export … error code: StatusCode.UNKNOWN` as before. The `Location` is not in grpcio's text and is never logged. An `UNAVAILABLE` or any other status writes no line. With an exporter whose layout differs (no `_stub`/`_client`), the exporter is left as it is and one WARNING names the signal |

---

## 12. `TelemetryOptions` reference

`None` / empty means "not set in code"; the environment then decides.

| Field | Type, default | Meaning |
|---|---|---|
| `service_name` | `str \| None = None` | `service.name` |
| `environment` | `DeploymentEnvironment \| str \| None = None` | `deployment.environment.name`; any string is emitted verbatim |
| `resource_attributes` | `dict = {}` | Extra resource attributes; code wins per key over `OTEL_RESOURCE_ATTRIBUTES` ([resource attributes](#resource-attributes)) |
| `otel_endpoint` | `str = ""` | Generic endpoint (`/v1/<signal>` appended for HTTP) |
| `traces_endpoint`, `metrics_endpoint`, `logs_endpoint` | `str = ""` | Per-signal endpoints, used as-is |
| `otlp_protocol` | `str \| None = None` | `grpc` or `http/protobuf` |
| `insecure` | `bool \| None = None` | Plaintext for a schemeless code endpoint |
| `export_timeout_ms` | `int \| None = None` | Export timeout (ms) |
| `compression` | `str \| None = None` | `gzip` or `none` |
| `metric_exporters` | `list[str] \| tuple \| None = None` | `otlp`, `prometheus`, `console`, `none` (trimmed, lowercased, de-duplicated) |
| `export_interval_ms` | `int \| None = None` | Metric export interval in [1, 2 147 483 647] ms (default 30000) |
| `prometheus_metrics_port` | `int \| None = None` (→ env, then 9464) | Standalone `/metrics` port; `0` disables it |
| `disabled_metrics` | `list[str] \| tuple \| None = None` (→ env, then none; `[]` = none, beats env) | Instrument-name globs to drop (`*`, `?`, everything else literal; items trimmed, blanks ignored) |
| `disabled_signals` | `list[str] \| tuple \| None = None` (→ env, then none; `[]` beats env) | `traces`, `metrics`, `logs`, trimmed, lowercased, de-duplicated (prefer `OTEL_*_EXPORTER=none`) |
| `sample_ratio` | `float \| None = None` | Any code value (1.0 included) → `parentbased_traceidratio`, beating `OTEL_TRACES_SAMPLER`; `None` → env, then `parentbased_always_on` |
| `health_paths` | `list[str] \| None = None` | HTTP health paths; `None` = `DEFAULT_HEALTH_PATHS`, `[]` = none |
| `asgi_event_spans` | `bool = False` (no env var; non-bool fails) | Keep contrib's ASGI `http receive` / `http send` spans ([§2](#2-fastapi), A59) |
| `disabled_tracers` | `list[str] \| tuple \| None = None` (no env var; a non-list or a non-`str` item fails) | Tracer-name globs whose tracers record nothing and keep the parent context (`*`, `?`, everything else literal, anchored, case-sensitive; items trimmed, blanks ignored, duplicates collapsed; `StaffOps.OtelHelper.*` never disabled) ([§6](#spans-of-a-library-you-do-not-control-disabled_tracers)) |
| `debug_level` | `bool \| int \| None = None` (→ env, then off; `False` beats env; strings fail) | Debug mode ([§8](#8-debug-mode)) |
| `minimum_log_level` | `int \| None = None` | Overrides the environment log level |
| `extra_instrumentation` | `str \| None = None` (→ env, then `SQL`) | Deprecated mechanism ([§9](#deprecated-otel_helper_extra_instrumentation)) |

After `setup_telemetry()`, `service_name` and `environment` on the returned
options hold what was resolved. Every other field above keeps **only the value
set in code** (`None` if unset), so copying the object with
`dataclasses.replace()` or passing it to a later setup re-reads the environment
for those fields — **except `service_name` and `environment`**, which stay as
resolved and then count as code values; read effective values from the read-only `options.resolved` view (e.g.
`options.resolved.sample_ratio`, `options.resolved.prometheus_metrics_port`).
`options.resolved.metric_exporters` is the **configured** list (code, else
`OTEL_METRICS_EXPORTER`; `None` when inferred from the endpoint): with
`OTEL_METRICS_EXPORTER=none` it shows `['none']`. Node's
`Resolved.metricExporters` and the parity snapshot of every language show the
**effective** list instead (`[]` there, and also when metrics or the SDK are
disabled); Go exposes no public equivalent. It is not what runs: the effective exporters are `options.resolved_metric_exporters()`, and
none run when `options.is_signal_enabled("metrics")` is false or
`OTEL_SDK_DISABLED=true`.
`service_name` is `None` when nothing configured one, and `environment` is
`None` when unset or a plain `str` for values outside LOCAL/DEV/HML/PRD (code
reading `options.environment.value` must handle both).
`options.is_signal_enabled("traces")` reports whether a signal is on.
`resolve_insecure()` was removed in 0.3.

### Resource attributes

The helper builds the resource itself (never `Resource.create()`), lowest to
highest precedence: `OTEL_RESOURCE_ATTRIBUTES` < `resource_attributes` <
the resolved identity < the SDK's `telemetry.sdk.*`.

| Attribute | Order (a blank value — empty or whitespace — at any level counts as unset) |
|---|---|
| `service.name` | `service_name=` > `resource_attributes["service.name"]` > `OTEL_SERVICE_NAME` > `OTEL_RESOURCE_ATTRIBUTES` > `SERVICE_NAME` (deprecated) > `unknown_service:<interpreter>` + one warning |
| `deployment.environment.name` | `environment=` > `resource_attributes[...]` > `OTEL_RESOURCE_ATTRIBUTES` > `ENVIRONMENT` (deprecated) > absent + one warning |
| `service.instance.id` | `resource_attributes[...]` > `OTEL_RESOURCE_ATTRIBUTES` > the SDK's per-process id (SDK ≥ 1.45) > a helper UUID; kept across a fork (SDK ≥ 1.45) |
| `telemetry.sdk.*` | Always the SDK's. Env values are ignored silently; a code value is ignored with one warning naming the key |

```python
setup_telemetry(TelemetryOptions(
    service_name="orders-api",                  # beats resource_attributes["service.name"]
    resource_attributes={"team.name": "payments", "service.namespace": "shop"},
))
```

- `OTEL_RESOURCE_ATTRIBUTES` is parsed by the helper: split on `,` (blank
  items ignored), each item at its first `=`, values percent-decoded then
  trimmed. An item without `=`, with an empty or non-UTF-8 key, or a value
  with a bad `%` escape is reported **by position only**, once per process;
  the bad-escape value is kept literally. Values are never printed.
- In code, an empty key, a non-string key, or a non-string `service.name` /
  `deployment.environment.name` / `service.instance.id` raises `ValueError`
  in `setup_telemetry()`.
- The resource declares `schema_url = https://opentelemetry.io/schemas/1.45.0`. A
  `Resource.merge` with another schema URL keeps all attributes and clears the
  URL on SDK 1.46; before, the other resource was dropped with an error.
- `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` is ignored (one warning): add
  host/process/cloud attributes in the Collector (`resourcedetection`,
  `k8sattributes`).

---

## 13. Lifecycle: setup, shutdown, SIGTERM, pre-fork servers

### Setup

- **Idempotent.** The first successful call wins; later calls return its
  resolved options and ignore their argument.
- **All-or-nothing.** Every signal is built before anything global is
  installed. If building fails (exporter error, `/metrics` port in use, an
  instrumentation error), what was built is shut down, instrumentors are
  undone, the previous propagator and log levels stay, and a later call can
  retry.

### Shutdown and SIGTERM

`shutdown_telemetry(timeout_ms=30000)` flushes and shuts down the trace, metric
and log providers concurrently under one deadline, undoes the instrumentation,
removes the helper's log handler (restoring log levels) and stops the
standalone `/metrics` listener. The first call does the work; later and
concurrent calls get the same result — `None` or the same `RuntimeError` —
until the next setup. It is also registered with `atexit`.

**Python skips `atexit` on an unhandled SIGTERM** (`docker stop`, a Kubernetes
rollout): buffered spans and logs (up to the batch delay) and the last metric
interval are lost. The helper installs no signal handler; the application owns
its signals. uvicorn and gunicorn turn SIGTERM into a lifespan shutdown, so call
`shutdown_telemetry()` there:

```python
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from staffops_otel_helper import setup_telemetry, shutdown_telemetry, instrument_fastapi

setup_telemetry()


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    try:
        shutdown_telemetry(timeout_ms=5_000)  # inside docker stop's 10 s grace period
    except RuntimeError as e:  # a provider failed or hit the deadline
        logging.getLogger(__name__).warning("telemetry shutdown incomplete: %s", e)


app = instrument_fastapi(FastAPI(lifespan=lifespan))
```

A plain script or worker must handle SIGTERM itself (Python's default handler
kills the process without running `finally` blocks or `atexit`). In an asyncio
program, as `example/python-process/workers.py` and
`example/python-backend/server.py` do, turn the signal into an event:

```python
import asyncio, contextlib, signal

async def main():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):   # before starting servers/workers
        loop.add_signal_handler(sig, stop.set)
    workers = asyncio.gather(worker_a(), worker_b())
    await asyncio.wait({workers, asyncio.ensure_future(stop.wait())},
                       return_when=asyncio.FIRST_COMPLETED)
    workers.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await workers   # re-raises a worker's own exception

try:
    asyncio.run(main())
finally:
    shutdown_telemetry(timeout_ms=5_000)  # inside docker stop's 10 s grace period
```

A synchronous job sets a flag that its loop checks, as
`example/python-custom-signals` does:
`signal.signal(signal.SIGTERM, lambda *_: stop.set())` with a
`threading.Event`, then `shutdown_telemetry()` in a `finally`.

### Setup after shutdown (Python limitation)

The OpenTelemetry Python API sets the global Tracer/MeterProvider once per
process. A `setup_telemetry()` after `shutdown_telemetry()` re-enables logs and
propagators but **not traces or metrics**: a warning says so and
`options.is_signal_enabled("traces")` / `("metrics")` return `False`. The Go
helper rebuilds all three. Restart the process to reconfigure traces/metrics.

### Pre-fork servers

gunicorn (also with `--preload`), uWSGI and similar servers fork workers. Call `setup_telemetry()` **only in each worker**, after the fork — never in the
preloaded module. Setup in the parent is inherited as-is (on sdk 1.42–1.44 with
one shared `service.instance.id`), and the second call in a worker is a no-op.

```python
# gunicorn.conf.py
def post_fork(server, worker):
    from staffops_otel_helper import setup_telemetry
    setup_telemetry()
```

uWSGI: decorate the same call with `@uwsgidecorators.postfork`. A worker forked
after setup ran in the parent logs a warning on its next helper call. Do not set
`service.instance.id` yourself in multi-worker servers: every worker would
report the same id (warned when the helper can detect the fork). Pod identity
belongs in `k8s.pod.uid`, which the Collector adds.

---

## 14. Validation and diagnostics

| Input | On error |
|---|---|
| Value in `TelemetryOptions` (wrong type, `sample_ratio` outside [0, 1] or NaN, port outside [0, 65535], unknown signal name, `insecure` vs scheme, `http/json`, `disabled_tracers` not a list of strings) | `ValueError` naming the field |
| Environment variable | warning on an `staffops_otel_helper.*` logger naming the variable, fallback to the next level |
| Deprecated variable | one warning per process naming the replacement |
| A failure of the helper's own code that it contains (task A70): a span rule, a URL redaction step, the redis-py or grpcio layout it reads, the gRPC exporter hook | one WARNING per process, site and exception type on an `staffops_otel_helper.*` logger, naming what is missing and the type only (never the exception's text); at most 128 pairs, then one line saying further ones are not reported. The application's call is unaffected. A failed URL redaction step fails closed (coordinator decision 2026-12-09): `url.query` becomes `REDACTED`, `url.full`/`http.url` keep scheme, host, port and path then `?REDACTED`, `http.target` its path then `?REDACTED`, a status description or exception text `REDACTED`; the request itself is unaffected |

Messages start with `[OtelHelper]` and never print `*_HEADERS`, `*_CLIENT_KEY`
or URL credentials. Call `setup_telemetry()` where a startup failure is
visible (application startup, `post_fork`), not lazily inside a request.

---

## Migrating from 0.2 to 0.3

| Area | 0.2.0 | 0.3.0 | Action |
|---|---|---|---|
| HTTP metrics | `http.server.duration` (ms; `http.method`, `http.target`) | `http.server.request.duration` (s; `http.request.method`, `http.route`, `url.scheme`); same for the client | update dashboards/alerts, or `OTEL_SEMCONV_STABILITY_OPT_IN=http/dup` during the transition |
| DB span attributes | `db.system` | `db.system.name` and `db.system` | none |
| Service name | `SERVICE_NAME` beat `OTEL_SERVICE_NAME`; default `my-service` | `OTEL_SERVICE_NAME` > `OTEL_RESOURCE_ATTRIBUTES` > `SERVICE_NAME` (deprecated); unset → `unknown_service` + warning | set `OTEL_SERVICE_NAME` |
| Environment | default `LOCAL`; unknown → `LOCAL` | unset → attribute absent, log level INFO; unknown emitted verbatim; `ENVIRONMENT` deprecated | `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<env>` |
| Env endpoint | path dropped, port defaulted to 4317 | used as given (path prefix kept; HTTP without port → 443/80); per-signal endpoints honored | check endpoints with a path or without a port |
| Code `otel_endpoint` ending in `/v1/traces` | kept | `/v1/<signal>` appended again | use `traces_endpoint` |
| Timeout env | read as seconds by the SDK | milliseconds; `10` = 10 ms (warned) | `OTEL_EXPORTER_OTLP_TIMEOUT=10000` |
| `export_timeout_ms` | always 10000 passed | `None` (env, else SDK 10 s) | none |
| Compression | none | `gzip` default | `OTEL_EXPORTER_OTLP_COMPRESSION=none` to opt out |
| Credentials in the URL | `https://user:pass@host` | stripped + warning | `OTEL_EXPORTER_OTLP_HEADERS=Authorization=Basic%20<base64>` |
| Header keys | any key | `[A-Za-z0-9._-]+` only (`x+y` skipped), lowercased | rename keys |
| Sampler | `AlwaysOn` / bare `TraceIdRatioBased` | `ParentBased(...)`: unsampled remote parents are honored | none, or set a non-parent-based sampler explicitly |
| Health probes | `excluded_urls`: no span, no metric; `/users/ping` also dropped | no span, **counted** in HTTP metrics; exact match | exclude health routes in SLI queries |
| `HEALTH_PATHS` | `staffops_otel_helper.tracing.HEALTH_PATHS` | removed | `staffops_otel_helper.DEFAULT_HEALTH_PATHS` |
| Logs without exporter | SDK handler with no processor (records lost) | no OTel handler; JSON on stdout while the app configures none | none |
| `start_root_span` on an exception | status ERROR with `"<type>: <message>"` as description, `exception` event with message and stack | status ERROR without description, `error.type`, no event; message and stack in one ERROR record on `staffops_otel_helper.failure` (same `trace_id`/`span_id`); cancellations stay Unset | read the detail from the correlated log; drop your own log of the same exception |
| Stdout JSON fallback in a span | no ids | `trace_id`, `span_id` after `logger` | none |
| `code.*` log attributes | always added | off | `OTEL_PYTHON_LOG_CODE_ATTRIBUTES=true` |
| Root log level | always set | set only when root is unconfigured | none |
| `/metrics` | global registry (`process_*`, `python_*`, your metrics); always 200 | dedicated registry; 503 before setup / after shutdown | serve your own registry yourself; scrape while serving |
| Second `setup_telemetry()` | returned its own options | returns the first resolved options | none |
| Shutdown | none (provider `atexit` hooks) | `shutdown_telemetry()`; handle SIGTERM | add it to your lifespan / signal handler |
| `ext.instrument_*()` | returned `None` | return `bool` | check the result if you need to |
| `resolve_insecure()` | public | removed | TLS follows the scheme |

TLS (`INSECURE`) before and after, gRPC:

| Endpoint | `OTEL_EXPORTER_OTLP_INSECURE` | 0.2.0 | 0.3.0 |
|---|---|---|---|
| `http://collector:4317` | unset / `true` | plaintext | plaintext |
| `http://collector:4317` | `false`, `yes` | TLS | plaintext + warning |
| `https://collector:4317` | `true` | plaintext | TLS + warning |
| `https://collector:4317` | unset / `false` | TLS | TLS |
| `collector:4317` | `true` | plaintext | plaintext |
| `collector:4317` | unset / `yes` | TLS | TLS (`yes` warned) |

For `http/protobuf` the scheme already decided in 0.2. Dependencies are now
bounded: OpenTelemetry `>=1.42,<1.47`, contrib `>=0.63b0,<0.68b0`, plus the new
core dependency `opentelemetry-instrumentation-logging`.

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `ValueError: ... propagator` at import | `opentelemetry.propagate` imported before `staffops_otel_helper` with `OTEL_PROPAGATORS=b3` (or another unsupported value): import `staffops_otel_helper` first (`# isort: skip`) |
| Service shows as `unknown_service` | no `OTEL_SERVICE_NAME`; the warning on stderr says so |
| Nothing reaches the Collector, no error | gRPC to an `http(s)://` URL without a port uses 4317; `http/protobuf` uses 443/80. Check the startup warnings on stderr; check `OTEL_*_EXPORTER=none` |
| Traces exported, metrics on `:9464`, logs on stdout | only `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is set: "configured" is per signal |
| Export timeouts after upgrading | `*_TIMEOUT` is milliseconds now (`10` = 10 ms) |
| `Address already in use` on 9464 | multi-worker server: `prometheus_metrics_port=0` + `metrics_app()` ([§10](#multi-worker-servers)) |
| Scrape target `up=0` | `metrics_app()` answers 503 before setup and after shutdown |
| FastAPI requests not traced | `FastAPI` imported before setup: `instrument_fastapi(app)` |
| No HTTP metrics named `http_server_duration_*` | stable semconv: `http_server_request_duration_seconds` |
| Logs printed twice / not exported | `opentelemetry-instrument` added a second handler (removed with a warning): `OTEL_PYTHON_LOG_AUTO_INSTRUMENTATION=false`. With no logs exporter, records go to stdout only |
| Spans and logs lost on `docker stop` | unhandled SIGTERM skips `atexit` ([§13](#shutdown-and-sigterm)) |
| Traces/metrics missing after a re-setup in tests | setup after shutdown restores logs only ([§13](#setup-after-shutdown-python-limitation)) |
| `instrument_sql()` returns `False` | SQLAlchemy 2.1: pin `sqlalchemy<2.1` |
| `... only instruments "httpx >= 0.18.0", but no installed version was found` on stderr | upstream contrib message for an always-on instrumentor whose library is not installed; harmless |
| Same `service.instance.id` in every worker | setup ran before the fork: call it in `post_fork` |

---

## FAQ

**Do I need to pass interceptors for gRPC?** No. Call `setup_telemetry()`
before creating channels and servers.

**Do I need to configure sampling?** No. The default is
`parentbased_always_on`; sampling decisions belong to the Collector.

**Do I set `k8s.pod.name` and other resource attributes?** No. The Collector's
`k8sattributes` processor adds them.

**How are logs correlated with traces?** Automatically, for records emitted
inside a span while a logs exporter is active ([§6](#logs-correlated-with-the-trace)).

**Can I call `setup_telemetry()` more than once?** Yes; only the first
successful call takes effect ([§13](#setup)).

**Which Python versions?** 3.10 and newer; CI runs 3.10, 3.11 and 3.13 against
both the lowest and the newest allowed OpenTelemetry versions.
