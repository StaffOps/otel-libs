# HOW-TO: Using otelhelper (Go)

Practical guide for Go developers, for the 0.3.0 contract. Reference tables
(every variable, option and function) are in the [README](README.md); runnable
code is in [example/](example/README.md).

Every snippet assumes the [lifecycle pattern of §8](#8-lifecycle-and-graceful-shutdown):
`signal.NotifyContext` with `SIGTERM`, and `Shutdown` called with a fresh
deadline.

---

## 1. HTTP API setup

```go
package main

import (
    "context"
    "errors"
    "log"
    "net/http"
    "os"
    "os/signal"
    "syscall"
    "time"

    otelhelper "github.com/staffops/otel-libs/go"
    "go.opentelemetry.io/otel/attribute"
)

func main() {
    ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
    defer stop()

    shutdown, err := otelhelper.Setup(ctx)
    if err != nil {
        log.Fatalf("otel setup: %v", err)
    }
    defer func() {
        flushCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
        defer cancel()
        _ = shutdown(flushCtx)
    }()

    tracer := otelhelper.GetTracer("my-api")
    mux := http.NewServeMux()

    // Server span: "GET /orders/{id}" (from the mux pattern), http.route set.
    mux.Handle("GET /orders/{id}", otelhelper.NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
        ctx, span := tracer.Start(r.Context(), "get-order")
        defer span.End()
        span.SetAttributes(attribute.String("order.id", r.PathValue("id")))
        _ = ctx // pass ctx to everything the handler calls
        w.Write([]byte(`{"status":"ok"}`))
    }), "get-order"))

    // Wrapped so probes count in http.server.request.duration (failing probes
    // stay visible); the helper sampler drops the span.
    mux.Handle("GET /health", otelhelper.NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
        w.Write([]byte(`{"status":"healthy"}`))
    }), "health"))

    srv := &http.Server{Addr: ":8080", Handler: mux}
    go func() {
        <-ctx.Done()
        drainCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
        defer cancel()
        _ = srv.Shutdown(drainCtx) // drain before the deferred telemetry flush
    }()
    if err := srv.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
        log.Print(err)
    }
}
```

The `operation` argument of `NewHTTPHandler` is ignored since 0.3.0: span names
come from the route pattern. You can also wrap the whole mux once —
`otelhelper.NewHTTPHandler(mux, "")` — and still get per-route names.

Health checks (`/health /healthz /ready /readyz /live /livez /ping /metrics`,
exact, case-insensitive) get no span but still count in
`http.server.request.duration`. Replace the list with
`otelhelper.WithHealthPaths(...)`.

A 5xx response (or a code 600–999) gets `error.type` = the status code on the
server span and on `http.server.request.duration` (design D16). The metric
gets it whether or not the span is sampled, health paths included, so an
error-rate query by `error_type` works on unsampled traffic. To report your
own value instead, call `otelhelper.RecordFailure(r.Context(), err)` (span and
metric then carry its `error.type`) or add one to the otelhttp Labeler (metric
only):

```go
mux.Handle("POST /orders", otelhelper.NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
    if err := place(r.Context()); err != nil {
        if l, ok := otelhttp.LabelerFromContext(r.Context()); ok {
            // Metric only: the span still gets "503". Use RecordFailure for both.
            l.Add(attribute.String("error.type", "inventory_down"))
        }
        http.Error(w, "unavailable", http.StatusServiceUnavailable)
        return
    }
    w.WriteHeader(http.StatusCreated)
}), ""))
```

`RecordFailure(r.Context(), err)` keeps span and metric equal, sampled or not
(the last call wins; it is the supported way: a direct `SetAttributes` of
`error.type` is not reflected in the metric when a `RecordFailure` value
exists, and with traces off the metric always gets the status code);
a Labeler-only value makes the span say `503` and the metric
`inventory_down`. A failing `WithSpan` child inside the handler does not
change the server's value (`503` on both).

The status is the first `WriteHeader`, else 200 on the first `Write`/`Flush`
(otelhttp's rule); a body streamed with `io.Copy` sends the 200 with its first
byte, and a `WriteHeader(500)` after it is ignored. To answer 500 when the source
fails, read the first bytes before you copy. 4xx responses get no `error.type`. The writer the
handler receives still implements `http.Flusher` / `http.Hijacker` when the
server's does.

Server spans carry the parameter names of the query, never the values:
`GET /orders?code=abc&page=2` gives `url.query` `code=REDACTED&page=REDACTED`
([rules](README.md#newhttphandlerhandler-httphandler-operation-string-httphandler)).
To search traces by a value that is safe to export, set it yourself:
`trace.SpanFromContext(r.Context()).SetAttributes(attribute.Int("page", page))`.
A handler you wrap with `otelhttp.NewHandler`, or an older helper with otelhttp
v0.73.0 or newer, does not have this protection: it exports every value except
five known signature parameters.

A handler that panics makes its server span ERROR with the type of the value, and
writes one ERROR record with the text and the stack
([rules](README.md#newhttphandlerhandler-httphandler-operation-string-httphandler)).
The panic goes on, so keep your recovery middleware, outside `NewHTTPHandler`:

```go
srv := recoverer(otelhelper.NewHTTPHandler(mux, "")) // recoverer answers 500
```

With the recovery inside, the helper sees only the 500 it answers: the span has
`error.type=500`, and the text is in no record unless you call `RecordFailure`.
`panic(http.ErrAbortHandler)` is an abort, not a failure. Do not put the request URL
in a panic value or an error you record: that text is logged as you wrote it, up to
4096 bytes (A71). Since A71 the panicking request is counted in
`http.server.request.duration` with `error.type` and its route, and its span is named
by the route, as a request that returns.

---

## 1b. HTTP client instrumentation

```go
client := &http.Client{Transport: otelhelper.NewHTTPTransport(nil)} // wraps http.DefaultTransport

req, _ := http.NewRequestWithContext(ctx, http.MethodPost, "http://backend/process", body)
resp, err := client.Do(req) // client span "POST", traceparent injected
```

Client spans are named by the method (`POST`; `HTTP` for a method outside the
nine standard ones), as in Python and .NET (Node.js keeps an extension method
raw). Before 0.3.0 the name was otelhttp's `HTTP POST`: update queries and
dashboards that match it.

A response with status 400 or more (or below 100) gives
`http.client.request.duration` `error.type` = the status code (`502`), the same
value as the client span; a transport error gives the Go error type
(`net.OpError`). Node.js and .NET write no `error.type` on the metric for a
status below 100 or of 600 and up; Go and Python do. Attributes you add to the
client Labeler (`otelhttp.ContextWithClientLabeler`) reach the metric, also when
you add them while the request runs. An `error.type` there does not win over
otelhttp's on a failure (since v0.73; use another key). otelhttp never modifies
your Labeler, so reusing one across requests carries no status code from one to
the next.

`url.full` shows at most 2048 bytes of the query, cut between two parameters, with
one last `REDACTED` for the rest, and at most 2048 bytes of the path, cut between two
segments, with a closing `/REDACTED` (A71). A reverse proxy can forward any URL without
making its spans too large for the Collector. The client's `url.full` is set after the
span starts, so a custom sampler that reads it sees the whole URL; the server's
`url.path` and `url.query` are bounded before the sampler. The cut runs on the value each language exports, so one request can be cut at different segments in different languages: Go and Python `url.path` are decoded (`%2F` is a `/`), Node.js keeps the raw request text, ASP.NET Core decodes all but `%2F`.

`NewHTTPTransport` returns an `http.RoundTripper` (otelhttp v0.73 no longer
exports a `Transport` type); `client.CloseIdleConnections()` reaches the
transport you wrapped.

Pass the **span's** `ctx` (the one returned by `tracer.Start`), not
`r.Context()`, or the client span becomes a sibling of your span instead of its
child. Requests to a health path (same list and matching as the server side,
`WithHealthPaths` included) get no client span and no client metric.

To wrap a custom transport: `otelhelper.NewHTTPTransport(&http.Transport{MaxIdleConns: 100})`.

A failed round trip (a refused dial, a timeout) marks the client span ERROR
**without a description** (task A37, ruling R3): otelhttp wrote the
`*url.Error` text there, and it quotes the whole URL, the query of a
presigned URL included. It is defense in depth: a custom `RoundTripper`'s
error and a body read or write error can quote the URL as well, and the helper
controls none of that text. Log `err` yourself when you need the detail.

### Generated clients that trace on their own (Kiota): `WithDisabledTracers`

Kiota's Go runtime starts spans through the global provider for each request,
middleware handler and serialization step, with no switch to turn them off.
Under them the helper's client span is a child of a Kiota span. Disable the
Kiota tracers instead of dropping their spans at the Collector, which would
leave the client span pointing at a parent that was never exported:

```go
shutdown, err := otelhelper.Setup(ctx,
	otelhelper.WithServiceName("orders-api"),
	otelhelper.WithDisabledTracers([]string{
		"github.com/microsoft/kiota-http-go",
		"github.com/microsoft/kiota-abstractions-go",
	}),
)
if err != nil {
	log.Fatal(err)
}
defer shutdown(context.Background())

// Kiota's middleware pipeline on top of the helper's transport
// (khttp = github.com/microsoft/kiota-http-go).
httpClient := khttp.GetDefaultClient()
httpClient.Transport = khttp.NewCustomTransportWithParentTransport(
	otelhelper.NewHTTPTransport(nil), khttp.GetDefaultMiddlewares()...)
adapter, err := khttp.NewNetHttpRequestAdapterWithParseNodeFactoryAndSerializationWriterFactoryAndHttpClient(
	authProvider, parseNodeFactory, serializationWriterFactory, httpClient)
```

The client span `POST` is then a child of your own span (or of the remote
parent, or a root), and the server span a child of the client span through
`traceparent`. `Setup` writes `otelhelper: disabled tracers: "github.com/microsoft/kiota-http-go", ...`
once. Patterns use the metric-pattern glob (`github.com/microsoft/kiota-*` covers
both); the rules, the protected `StaffOps.OtelHelper.*` names and the
limitations are in the [README](README.md#disabled-tracers-withdisabledtracers).

With the option set, the global provider is a wrapper. To reach the SDK
provider (registering a span processor, flushing in a test), use
`SDKTracerProvider()` instead of a type assertion:

```go
if tp, ok := otelhelper.SDKTracerProvider(); ok {
	tp.RegisterSpanProcessor(sdktrace.NewSimpleSpanProcessor(exporter))
}
```

---

## 2. gRPC

```go
// Server
srv := grpc.NewServer(otelhelper.GRPCServerOption())
// pb.RegisterMyServiceServer(srv, &myServer{})
go func() { <-ctx.Done(); srv.GracefulStop() }()
_ = srv.Serve(lis)

// Client
conn, err := grpc.NewClient("backend:50051",
    grpc.WithTransportCredentials(insecure.NewCredentials()),
    otelhelper.GRPCDialOption(),
)
defer conn.Close()
resp, err := pb.NewMyServiceClient(conn).MyMethod(ctx, req) // context in gRPC metadata
```

The stats handlers cover unary and streaming RPCs. Metrics:
`rpc.server.call.duration` / `rpc.client.call.duration` in seconds, with
`rpc.method="pkg.Svc/Method"` and `rpc.status_code="NOT_FOUND"` (the span key
too). The old `rpc.*.duration` set (milliseconds) can no longer be turned on.

gRPC health RPCs (the whole `grpc.health.v1.Health` service: Check, Watch,
List) are counted in `rpc.server.call.duration`; their server spans are dropped
by the helper sampler. Client calls to `grpc.health.v1.Health/*` through
`GRPCDialOption()` get no client span and no `rpc.client.call.duration`.
Long-lived `Watch` streams inflate tail latency: exclude
`rpc_method=~"grpc.health.v1.Health/.*"` in SLO queries.

A failed RPC's span gets `error.type` = the canonical status code name
(design D16): on the client for every non-OK code (`FAILED_PRECONDITION`,
`ALREADY_EXISTS`; `_OTHER` above code 16), on the server only for the codes
the semantic conventions count as server errors (`UNKNOWN`,
`DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`,
`DATA_LOSS`). So a `NOT_FOUND` answer is an error on the caller's CLIENT span
and a normal outcome on the SERVER span. A handler returning a plain
`errors.New` error is `UNKNOWN` on both sides. A value already on the span
(`RecordFailure` in the handler) is kept.

The status **description** of a failed RPC span is empty on both sides (task
A37): otelgrpc would copy the gRPC status message there (the handler's text,
or the peer's on the client), which can quote request values. The code,
`error.type` and `rpc.status_code` are unchanged, and the caller
still gets the full status. Go writes no log record for it (there is no
exception object); to keep the detail, log it in the handler or call
`RecordFailure(ctx, err)` there (one correlated record, §3b):

```go
func (s *server) GetOrder(ctx context.Context, req *pb.GetOrderRequest) (*pb.Order, error) {
    order, err := s.store.Get(ctx, req.Id)
    if err != nil {
        otelhelper.RecordFailure(ctx, err) // message and stack in a log record, not on the span
        return nil, status.Error(codes.Internal, "order lookup failed")
    }
    return order, nil
}
```

---

## 3. Background worker with `StartRootSpan`

For loops, consumers and cron jobs, each unit of work should be its own trace:

```go
tracer := otelhelper.GetTracer("my-worker")
ticker := time.NewTicker(30 * time.Second)
defer ticker.Stop()

for {
    select {
    case <-ctx.Done():
        return
    case <-ticker.C:
        iterCtx, span := otelhelper.StartRootSpan(ctx, tracer, "process-batch")
        span.SetAttributes(attribute.Int("batch.size", 100))
        processBatch(iterCtx)
        span.End()
    }
}
```

Without `StartRootSpan`, spans started from a context that already carries a
span would join that trace; `StartRootSpan` always starts a new trace ID. With
traces disabled (`OTEL_HELPER_DISABLED_SIGNALS=traces`) the root carries no
trace context, so a consumed message's `traceparent` is not injected into
what the iteration sends on (since A49; before, the no-op tracer returned the
parent and the inbound context leaked through); a plain `tracer.Start` child
passes an inbound context on unchanged. On
shutdown, let the in-flight iteration finish (wait for the worker goroutine)
before calling `Shutdown`, so its span is exported.

---

## 3b. Application span failures: `WithSpan` and `RecordFailure`

Spans from the HTTP, gRPC and database instrumentations get their status from
semantic conventions. For spans the application creates, `WithSpan` applies
one rule, the same in Go, Python and Node.js (R11,
[ADR-016](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-016-application-span-failure-status.md)):
a failure gives status ERROR with **no description** and `error.type`; success
stays **Unset**; the helper never sets Ok. The message and the stack go to one
ERROR log record in the span's context, not on the span
([ADR-014](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-014-exception-detail-in-correlated-logs.md)).

```go
// OrderRejectedError carries its own error.type, the same literal in every
// language (the default would be "*main.OrderRejectedError").
type OrderRejectedError struct{ ID string }

func (e *OrderRejectedError) Error() string     { return "order " + e.ID + " rejected" }
func (e *OrderRejectedError) ErrorType() string { return "OrderRejectedError" }

func handle(ctx context.Context, msg Message) error {
    return otelhelper.WithSpan(ctx, tracer, "order.process", func(ctx context.Context) error {
        if err := validate(ctx, msg); err != nil {
            return fmt.Errorf("validate: %w", err) // marks this span, one record
        }
        if over, err := limits(ctx, msg); err == nil && over {
            // Handled: answered normally, but counted as a failure on purpose.
            otelhelper.RecordFailure(ctx, &OrderRejectedError{ID: msg.ID})
            return nil
        }
        return nil
    }, trace.WithSpanKind(trace.SpanKindConsumer))
}

// One trace per worker iteration: pass trace.WithNewRoot().
err := otelhelper.WithSpan(ctx, tracer, "process-batch", processBatch, trace.WithNewRoot())
```

On a failure the span looks like this (status ERROR, empty description,
`error.type="OrderRejectedError"`, no event) and the record, on the stdout
fallback, like this (`exception.stacktrace` shortened):

```json
{"time":"2026-11-17T10:02:11.201Z","level":"ERROR","msg":"order o-1 rejected","logger":"otel-helper","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b7","exception.type":"OrderRejectedError","exception.message":"order o-1 rejected","exception.stacktrace":"goroutine 7 [running]:\n..."}
```

With a logs exporter the same record is exported through the OTel bridge with
the span's `trace_id` and `span_id`.

**What counts as a failure**

| `fn` result | Span | Record |
|---|---|---|
| `nil` | Unset | none |
| an error | ERROR + `error.type` | one |
| a cancellation: every leaf of the error tree (`Unwrap() error` and `Unwrap() []error` links) is `context.Canceled` or a gRPC status with `codes.Canceled` (`status.Code`) | Unset | none |
| `context.DeadlineExceeded`, a gRPC `DeadlineExceeded` | ERROR | one |
| a panic | ERROR, then re-panic with the same value | one |
| a panic with `http.ErrAbortHandler` (the `net/http` handler abort) | Unset, re-panicked | none |
| `runtime.Goexit` | Unset | none |

- `fmt.Errorf("query: %w", ctx.Err())` is a cancellation (the leaf rule goes
  through `%w`); `errors.Join(ownErr, ctx.Err())` is a failure (one leaf is
  not a cancellation). Python `raise X from CancelledError()` and a Node.js
  `{ cause: abortErr }` are failures there: the languages differ on a wrapped
  cancellation.
- A panic value that implements `error` follows the error rules (type,
  cancellation, text); any other value gets `error.type` = `%T` and the
  message `fmt.Sprint(value)`. The stack is taken at the recover, so it
  includes the panic site.
- `RecordFailure(ctx, err)` marks `trace.SpanFromContext(ctx)` and records in
  `ctx` (that span's ids, also when it is not the span your code considers
  current). It always records and marks whatever it is given: no
  cancellation rule. A nil error does nothing.
- A nil `tracer` is `GetTracer()`: scope `otel-helper` on the global provider.

**`error.type`.** The first non-empty `ErrorType() string` method along the
`Unwrap` chain wins; an empty one at the top does not hide a deeper one.
Otherwise `semconv.ErrorType` (semconv v1.45.0) is used: one `%w` wrapper and an
`errors.Join` of one error are stripped; a pointer type prints the package name (`*fs.PathError`), a value
type the full import path (`github.com/<org>/app/orders.LimitError`).
`errors.New` (`*errors.errorString`), several `%w` (`*fmt.wrapErrors`) and
`errors.Join` of several errors (`*errors.joinError`) put unrelated failures in one bucket, so
give application errors an `ErrorType()` method; it is also the way to get one
value across languages. A typed-nil receiver whose `ErrorType()` panics falls
back to `%T`, and its text is `<nil>`. The error tree is walked with cycle
tracking, at most 256 links, and `Unwrap()` under `recover`; a tree the walk
cannot finish (a cycle, the bound, a panicking `Unwrap`) is a failure with
`error.type` `%T` (`semconv.ErrorType` would loop forever on a cyclic chain).

**The record.** Severity ERROR, body = the error text,
`exception.type` (= `error.type`), `exception.message` (= the body) and
`exception.stacktrace` = `debug.Stack()` at the marking point, taken only when
the record is enabled, with the helper's own leading frames removed (the
`goroutine N [running]:` header stays). For a returned error the first frame
is the caller of `WithSpan` or `RecordFailure`, not where the error was made
(Go errors carry no stack). For a panic the stack starts at the runtime
`panic(...)` frame, followed by the panic site; with nested `WithSpan` every
layer's record looks like that (the inner layers' re-panic frames are
skipped). Enclosing `WithSpan` frames below the application's frames stay.
`debug.Stack` itself keeps at most 100 frames (the innermost 50, a
`...N frames elided...` line, the outermost 50). Long file paths can still
make that tens of KiB, so above 12 KiB the helper cuts the middle: it keeps
the innermost and the outermost frames, with one
`...N frames elided by otel-helper...` line between them (N includes the
frames of a runtime `...N frames elided...` line that falls in the cut). 12 KiB keeps the
record under Loki's 64 KiB structured-metadata limit, and keeps the
JSON-escaped stdout line under containerd's 16 KiB line split when the error
message is short (the line carries the message twice, as `msg` and
`exception.message`, and the message is not capped). The record
goes through the helper's slog handler (`NewSlogHandler`): the OTel bridge
while `Setup` has a logs exporter (scope `otel-helper`), the stdout JSON
fallback otherwise (also before `Setup`), where the line carries
`"logger":"otel-helper"`, the same name as the bridge scope and the Node.js
helper's logger. It carries no event name (the slog bridge has none). It is
emitted whether or not the span is sampled: an unsampled span still has its
ids. With `OTEL_LOGS_EXPORTER=none` the record goes to stdout; the span is
marked in every case. A stdout write error is reported once per process on
stderr (helper diagnostics), without the record text. An application that
also logs the same error gets two ERROR records — drop its own.

**One record per span.** Every `WithSpan` a failure crosses marks its own
span (ERROR + `error.type`) and emits its own record, in its own span context
(owner ruling of 2026-11-17, design D15 "Nesting"). A failure through 3
nested `WithSpan` calls gives 3 records, each naming its span; a panic gives
one record per `WithSpan` it crosses and is re-panicked unchanged.
`RecordFailure` always records, so returning the same error from the
enclosing `WithSpan` records it again for that span. You control the volume:
use `WithSpan` only at the layers that should report, and plain
`tracer.Start` spans (outside the rule) elsewhere. This deviates on purpose
from semconv recording-errors ("recorded once"): each record names the
operation that failed. Goroutines that `fn` starts (errgroup fan-out) can
call `WithSpan` and `RecordFailure` with `fn`'s context concurrently.

**Documented behaviors**

- **Counting.** An error rate per span name counts every layer a failure
  crosses (each span is ERROR). To count failures, use SERVER/CONSUMER or
  root spans. The log records also count once per span crossed.
- **Handled failures.** A failure the outer code handles leaves the inner
  span ERROR and the outer span Unset (semconv recording-errors). Call
  `RecordFailure` when the handled outcome must count as an error.
- **Ok is final.** If the application set Ok on the span before, the API
  ignores the ERROR, but `error.type` and the record are still added.
- **Plain SDK spans are outside the rule.** `tracer.Start` + `span.RecordError`
  keeps the SDK behavior (message in an `exception` event). A `defer span.End()` that runs while a panic
  unwinds also makes the Go SDK add an `exception` event with the panic
  message and stack (`sdk/trace` `End` recovers and re-panics); `WithSpan`
  ends its span after recovering, so its span gets none.
- **`http.ErrAbortHandler`.** A handler that aborts with
  `panic(http.ErrAbortHandler)` leaves the helper span Unset and emits no
  record; the value is re-panicked so `net/http` still aborts the response. A `fn` that **returns** `http.ErrAbortHandler`
  is treated the same way (Unset, no record).
- **HTTP mapping.** An error returned from the work inside a request handler
  makes the helper span ERROR even when the handler then answers 404 (the
  SERVER span stays Unset: semconv leaves 4xx Unset on SERVER). A 500 written
  without an error reaching `WithSpan` leaves the helper span Unset.
- `StartRootSpan` is unchanged: a plain span starter. Use
  `WithSpan(…, trace.WithNewRoot())` for a root span with the failure rule.

---

## 4. Custom signals

The runnable version of this section is
[`example/go-custom-signals`](https://github.com/StaffOps/otel-libs/blob/main/go/example/go-custom-signals/main.go);
its output is in the [example README](example/README.md#go-custom-signals). It
uses the same names and trace shape as the Python example, so the two can be
compared side by side.

### Spans: child spans, attributes, events, errors

```go
var tracer = otelhelper.GetTracer("orders")

// PaymentDeclinedError is returned unwrapped where it is recorded, so the
// span's exception.type names it (*main.PaymentDeclinedError); a wrapped error
// (fmt.Errorf("...: %w", err)) would be recorded as *fmt.wrapError.
type PaymentDeclinedError struct{ OrderID string }

func (e *PaymentDeclinedError) Error() string { return "card declined by issuer" }

func processOrder(ctx context.Context, o Order) error {
    ctx, span := tracer.Start(ctx, "order.process", // child of the span in ctx
        trace.WithAttributes(
            attribute.String("order.id", o.ID),
            attribute.String("order.type", o.Type),
        ))
    defer span.End()

    // Event: a timestamped annotation inside the span.
    span.AddEvent("order.validated", trace.WithAttributes(attribute.Float64("order.amount", o.Amount)))

    if err := charge(ctx, o); err != nil {
        span.RecordError(err)                          // "exception" event (type + message)
        span.SetStatus(codes.Error, "payment declined") // marks the span failed
        return err
    }
    return nil
}
```

This is the plain SDK API: `RecordError` puts the message in an `exception`
event and the description is free text. For application spans prefer
`otelhelper.WithSpan` ([§3b](#3b-application-span-failures-withspan-and-recordfailure)):
ERROR without description, `error.type`, and the message and stack in a
correlated log record instead.

The example wraps the per-order spans in a batch root span,
`otelhelper.StartRootSpan(ctx, tracer, "orders.process-batch", …)`: a span that
must start a new trace ([§3](#3-background-worker-with-startrootspan)).

### Metrics: counter, histogram, up-down counter, observable gauge

```go
meter := otelhelper.GetMeter("orders")

processed, _ := meter.Int64Counter("order.processed",
    metric.WithDescription("Orders processed"), metric.WithUnit("{order}"))
duration, _ := meter.Float64Histogram("order.duration",
    metric.WithUnit("s"),
    metric.WithExplicitBucketBoundaries(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1))
active, _ := meter.Int64UpDownCounter("order.active", metric.WithUnit("{order}"))
depth, _ := meter.Int64ObservableGauge("order.queue.depth", metric.WithUnit("{order}"))

// Observable instruments are read by a callback at each collection.
_, _ = meter.RegisterCallback(func(_ context.Context, o metric.Observer) error {
    o.ObserveInt64(depth, int64(queue.Len()), metric.WithAttributes(attribute.String("queue.name", "orders")))
    return nil
}, depth)

attrs := []attribute.KeyValue{attribute.String("order.type", "express")}
if err != nil {
    attrs = append(attrs, attribute.String("error.type", "PaymentDeclinedError")) // failures only
}
active.Add(ctx, 1, metric.WithAttributes(attrs[0]))
defer active.Add(ctx, -1, metric.WithAttributes(attrs[0]))
processed.Add(ctx, 1, metric.WithAttributes(attrs...))
duration.Record(ctx, time.Since(start).Seconds(), metric.WithAttributes(attrs...))
```

Recording with the span's `ctx` attaches **exemplars** (trace and span ID) to
the data points. Attributes on metrics must be low-cardinality: `order.type`,
`error.type` — never `order.id` or a user ID (put those on spans). The SDK's
default histogram buckets (`0, 5, 10, … 10000`) suit milliseconds; give
second-based histograms explicit boundaries.

### Logs correlated with the trace

```go
logger := slog.New(otelhelper.NewSlogHandler()) // or otelhelper.NewLogger(env, debug)

logger.InfoContext(ctx, "order processed", "order.id", o.ID, "order.amount", o.Amount)
logger.ErrorContext(ctx, "order failed", "order.id", o.ID, "err", err)
```

With a logs exporter installed, each record is exported with the `trace_id`
and `span_id` of the span in `ctx`. An attribute whose value is an `error`
(any key; the key itself is not exported) becomes `exception.message` /
`exception.type` on the exported record. `logger.Info` (without `Context`)
exports a record with no trace correlation. Without a logs exporter the record
is a stdout JSON line; a `*Context` call in a span adds `trace_id` and
`span_id` to it — see [§7](#7-slog-integration).

---

## 5. Distributed tracing across services

Propagation (W3C TraceContext + Baggage) is automatic through
`NewHTTPTransport` / `NewHTTPHandler` and the gRPC stats handlers. A plain
`http.DefaultClient` does **not** inject `traceparent`: use
`NewHTTPTransport`.

Resulting trace for `POST /detect` in the [example apps](example/README.md)
(recorded from the Collector):

```
POST /detect                (go-api, Server)     ← NewHTTPHandler
└── detect.submit           (go-api, Internal)   ← manual span
    └── POST                (go-api, Client)     ← NewHTTPTransport
        └── POST /detect    (go-backend, Server) ← NewHTTPHandler, parent via traceparent
            └── backend.detect (go-backend, Internal)
```

---

## 6. Debug mode

`OTEL_HELPER_DEBUG_LEVEL=true` (or `WithDebug()`) turns on, together
([ADR-006](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-006-debug-span-attribute.md)):

- DEBUG log level for the helper's slog handler;
- attribute `debug=true` on every **entry span** — no parent, or a remote
  parent — so the Collector's tail-sampling policy keeps the trace. Spans with
  a local parent are not marked; inbound tracestate/baggage never sets it, and
  tracestate is not written.

```bash
OTEL_HELPER_DEBUG_LEVEL=true go run .
```

Collector side: a `string_attribute` policy on `debug=true`, combined (`and`)
with an environment allow-list and a `rate_limiting` sub-policy (design D11).

Limit: under the default ParentBased sampler an entry span whose remote parent
is **unsampled** is dropped before the marker runs — debug mode cannot force
retention of traces an upstream caller did not sample.

> Do not leave debug on in production: it raises volume and storage cost.

---

## 7. slog integration

```go
logger := slog.New(otelhelper.NewSlogHandler()) // level: the one Setup resolved (INFO before Setup)
// or: logger := otelhelper.NewLogger(otelhelper.PRD, false) // fixed level for that environment
slog.SetDefault(logger)

slog.InfoContext(ctx, "order completed", "order_id", "123") // correlated
slog.Info("order completed", "order_id", "123")             // NOT correlated (no ctx)
```

Loggers may be created before or after `Setup`. The handler decides per record:

| State | Where records go |
|-------|-----------------|
| A logs exporter is installed (`otlp` and/or `OTEL_LOGS_EXPORTER=console`; `otlp,console` feeds both) | OTel bridge → OTLP / console, with `trace_id`/`span_id` from `ctx` |
| Before `Setup`, no logs endpoint, `OTEL_LOGS_EXPORTER=none`, after `Shutdown` | stdout, one JSON line |

Stdout line (shared with Python):

```json
{"time":"2026-10-28T17:21:06.158Z","level":"ERROR","msg":"order failed","order.id":"ord-3","exception":"charge ord-3: card declined"}
```

- `time`: RFC 3339, UTC, milliseconds. `level`: `DEBUG`/`INFO`/`WARN`/`ERROR`.
- The first error-valued attribute passed with the record is renamed
  `exception` (its `Error()` text) — not when an `exception` key exists, and not
  for attributes added with `WithAttrs`. A typed-nil error renders `<nil>`, a
  panicking `Error()` renders `!PANIC: …`.
- A record emitted in a valid span context (`InfoContext(ctx, …)` with a span
  in `ctx`, sampled or not) carries `trace_id` (32 hex) and `span_id` (16 hex)
  right after `msg`, or after `logger` when the record has one. Attributes
  added with `With` are written by slog right after `msg`, so they come before
  the ids. A top-level `trace_id` / `span_id` attribute of the record or of
  `With` is then dropped (no duplicate key); without a span context it is
  kept. Under `WithGroup` the ids stay at the top level, before the group
  object (that record pays one handler rebuild). Same names as Python, Node.js
  and .NET (parity case `logging.stdout_span_context`).

Exported records use the instrumentation scope `otel-helper`.

### Log level per environment

| `deployment.environment.name` | Level |
|-------------|-------|
| `LOCAL` | Debug |
| `DEV` / `HML` | Info |
| `PRD` | Warn |
| unset / any other value | Info |

`OTEL_HELPER_DEBUG_LEVEL=true` forces Debug. `NewSlogHandler` uses the level
the last `Setup` resolved and `NewLogger(env, debug)` uses `env`'s level; both
apply it on the stdout path and on the OTel bridge (same as Python).

Helper **diagnostics** (warnings about configuration) are separate: they go to
stderr through the helper's own text logger, whatever the app does with
`slog.Default()`.

---

## 8. Lifecycle and graceful shutdown

```go
func run() error {
    // 1. Cancel on SIGINT and SIGTERM (docker stop / Kubernetes send SIGTERM).
    ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
    defer stop()

    // 2. Telemetry.
    shutdown, err := otelhelper.Setup(ctx)
    if err != nil {
        return fmt.Errorf("otel setup: %w", err)
    }
    defer func() {
        // 4. ctx is cancelled here: flush under a fresh deadline.
        flushCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
        defer cancel()
        if err := shutdown(flushCtx); err != nil {
            log.Printf("otel shutdown: %v", err)
        }
    }()

    // 3. Serve until the signal, then drain (bounded) before the flush.
    srv := &http.Server{Addr: ":8080", Handler: mux}
    srvErr := make(chan error, 1)
    go func() { srvErr <- srv.ListenAndServe() }()
    select {
    case <-ctx.Done():
    case err := <-srvErr:
        return err // still runs the deferred flush
    }
    drainCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
    defer cancel()
    return srv.Shutdown(drainCtx)
}

func main() {
    if err := run(); err != nil { // not log.Fatal inside run: it skips deferred calls
        log.Print(err)
        os.Exit(1)
    }
}
```

Rules ([design D13](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#d13--lifecycle-setup-after-shutdown-a6)):

- The helper installs **no signal handlers**. Without `syscall.SIGTERM` in
  `NotifyContext` the default action kills the process and the deferred
  `Shutdown` never runs: buffered spans, logs and the last metric interval are lost.
- Pass `Shutdown` a **fresh** context: the signal context is already cancelled,
  and a cancelled context flushes nothing.
- `log.Fatal` / `os.Exit` skip deferred calls — return errors from `run`.
- Drain servers and workers first, then flush, so their spans are exported.
- `Shutdown` flushes logs, metrics and traces concurrently, is idempotent (later
  or concurrent calls return the first result) and resets the helper.
- `Setup` failure releases everything it built (including the `/metrics` port)
  and installs nothing — fix the configuration and call it again.
- `Setup` after `Shutdown` builds a fresh pipeline; tracers, meters and
  instrumented handlers created **before** it stay bound to the old,
  shut-down providers. Obtain them after `Setup`.

A periodic metric export in flight when `Shutdown` starts is cancelled and
reported once on stderr through the OTel error handler
(`failed to upload metrics: context canceled`). It is cosmetic: `Shutdown`
exports the final collection itself.

---

## 9. Configuration reference

The list of variables, defaults and deprecations is in the
[README](README.md#environment-variables). This section is the resolution
contract ([design D1](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#d1--resolution-contract-the-table-every-language-implements)
and its [edge-case rulings](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#d1-edge-case-rulings-a3-validation-2026-10-28)).

### Precedence

1. **Code** (`With*` options).
2. **Standard OTel variable** — per-signal (`OTEL_EXPORTER_OTLP_TRACES_*`)
   before generic (`OTEL_EXPORTER_OTLP_*`).
3. **Deprecated / `OTEL_HELPER_*` variable** (`SERVICE_NAME`, `ENVIRONMENT`,
   `OTEL_HELPER_SAMPLE_RATIO`, `OTEL_HELPER_DISABLED_SIGNALS`).
4. **Default.**

Invalid **env** values warn (stderr, naming the variable, never printing
secrets) and fall back to the next level; invalid **code** values make `Setup`
return an error naming the option.

### OTLP rules

| Setting | Rule |
|---------|------|
| "OTLP configured" | Per signal: a code endpoint, the generic env endpoint, or that signal's env endpoint. Unconfigured signals fall back (traces: not exported; metrics: `/metrics`; logs: stdout) |
| Generic endpoint | `/v1/traces`, `/v1/metrics`, `/v1/logs` appended for http/protobuf, keeping any path prefix (`http://c:4318/otlp` → `/otlp/v1/traces`) |
| Per-signal endpoint | Used verbatim (no path appended) |
| Schemeless `host:port` | Becomes `https://` (`http://` only with `INSECURE=true`), default port 4317 (gRPC) / 4318 (HTTP). For http/protobuf it is deprecated (warned once) |
| gRPC endpoint with a path | The path is ignored (gRPC dials `host:port`) and warned once per variable, naming the variable only — `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://c:4317/v1/traces` exports to `c:4317`. A bare `/` is not a path; a code endpoint warns too and does not fail `Setup` (A29) |
| URL without port | http/protobuf: scheme default 443 / 80. gRPC: `:4317` + warning "set an explicit port" ([D1.b](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#decision-d1b-portless-grpc-urls-keep-4317-reversed)) |
| Unsupported scheme (`unix://`, `ftp://`, `unix:/path`) | Warned; the signal is **not exported** (also when a valid generic endpoint exists) |
| Unparseable / empty-host per-signal endpoint | Warned as `<unparseable URL>` (never a partial rendering); falls back to the generic endpoint. Code values fail `Setup` |
| What is unparseable | Split by RFC 3986 (the authority ends at `/`, `?` or `#`). Invalid: a control character or a backslash anywhere, an empty host (`http://:4317`, `http:///x`, `//h:4317`), a port outside 1–65535 (port `0` included), a space, `%` or IPv6 zone id in the host, a host byte outside the RFC 3986 reg-name set (`a{b`), a host ending in a number that is not a canonical dotted quad (`127.1`, `1.2.3.256`, `2130706433`), a non-ASCII host that fails IDNA (UTS #46 non-transitional), and — for http/protobuf — an invalid `%` escape in the path |
| Hosts and ports | Hosts are lowercased; non-ASCII hosts are converted to punycode (`bücher.de` → `xn--bcher-kva.de`, `straße.de` → `xn--strae-oqa.de`) for dialing and diagnostics; ports compare numerically, whatever their length (`04318` = 4318, so the 4318 inference applies) |
| Whitespace, userinfo, query, fragment | Surrounding whitespace trimmed; userinfo, query and fragment (also an empty `?` or `#`) stripped with a redacted warning — put credentials in `*_HEADERS`. An `@` (or `%40`) in the path or query is warned ("misplaced credentials?", variable name only) and the endpoint is used as written; diagnostics never show such a path. An opaque value (`unix:/…`) is shown as its scheme only (`unix:`) |
| Kubernetes names | A host that ends in a number must be a canonical dotted quad, so a short name in an all-digit namespace (`collector.2024`) is **invalid**: use the FQDN (`collector.2024.svc.cluster.local`) or `collector.2024.svc`. One trailing `.` is fine (`10.0.0.1.`, `collector.ns.svc.cluster.local.`) |
| `@` in the path or query | Diagnostics show only `<scheme>://` (`<schemeless endpoint>` for a schemeless value): the "host:port" may be a user name and a password prefix |
| Path escapes | Go limitation: the OTLP/HTTP exporters send the decoded path, so `/a%2Fb` reaches the Collector as `/a/b`. The helper warns once per variable ("endpoint path has percent-escapes the Go OTLP/HTTP exporter sends decoded", variable name only); parity case `export.http_path_escape_verbatim` is `skip:no-upstream-go-http-raw-path` for Go |
| Protocol | Code > `_<SIGNAL>_PROTOCOL` > `OTEL_EXPORTER_OTLP_PROTOCOL` > port `4318` on that signal's endpoint → `http/protobuf` > `grpc` |
| TLS (`*_INSECURE`) | The scheme decides: `https://` TLS, `http://` plaintext. `INSECURE` applies to schemeless endpoints only; a contradicting value is warned and ignored for that signal ([D1.c](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#decision-d1c-tls-conflicts-are-normalized--scheme-wins-revised)). Booleans: `true`/`false` case-insensitive; anything else warns and reads as false |
| Certificates | `*_CERTIFICATE`, `*_CLIENT_CERTIFICATE`, `*_CLIENT_KEY` read by the SDK; with a plaintext endpoint they are warned and ignored for that signal |
| `*_TIMEOUT` | Plain decimal **milliseconds** (`^[0-9]+(\.[0-9]+)?$`); garbage, `0`, negative, hex or exponent warn and fall back (per-signal → generic → SDK 10 000 ms); valid values are clamped to [1 ms, 24 h] with a warning. The value also bounds the batch processors and the metric reader |
| `*_COMPRESSION` | `gzip` or `none`, case-insensitive; anything else (`deflate`, `zstd`) warns and uses gzip. Default `gzip` for every signal ([D1.d](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#decision-d1d-helper-default-compression-gzip)) |
| `*_HEADERS` | `key=value` pairs, comma-separated. Keys must match `[A-Za-z0-9._-]+`, compared case-insensitively (last wins), not decoded. Values percent-decoded; an invalid escape or non-UTF-8 result keeps the whole value literal (warned); a decoded control character skips the item. Malformed items are skipped and warned **by position only**. Applied to every signal |
| Fallback | Every per-signal value (endpoint, timeout, compression, headers): invalid → warn → generic → default |
| Redirects (A31) | An OTLP/HTTP export answered with a `3xx` is never followed: the exporters get the helper's `http.Client` (`WithHTTPClient`), whose `CheckRedirect` returns `http.ErrUseLastResponse`. It keeps the SDK client's transport settings (proxy from the environment, the SDK's dial, idle and TLS-handshake timeouts, HTTP/2), the helper's TLS configuration and the export timeout. The export fails, it is not retried, and one ERROR per process, signal and status code goes to the helper's stderr logger: `level=ERROR msg="otelhelper: the OTLP endpoint for traces answered HTTP 307 (a redirect); redirects are not followed, so these traces are not exported: configure the final endpoint URL" signal=traces status=307`. The `Location` value is never logged. The redirect-reporting `RoundTripper` reads at most 64 KiB of the `3xx` body, discards it and hands the exporter an empty body, so the SDK's export error carries neither the body nor a `Location` repeated in it; it also forwards `CloseIdleConnections` to the transport. 0.2.x followed redirects: a 307/308 replayed the POST, its body and the custom OTLP headers to the `Location` host (net/http drops its credential headers — `Authorization`, `Www-Authenticate`, `Cookie`, `Cookie2` — only on a redirect to a different domain that is not a subdomain; other headers, API keys included, were always forwarded); a 301/302/303 turned it into a GET without a body. **gRPC (task A51):** grpc-go never follows a redirect either; an HTTP/2 `3xx` answer fails the export with code `Unknown` (`unexpected HTTP status code received from server: 307 (Temporary Redirect)`), not retried. A unary client interceptor on each OTLP/gRPC exporter writes the same ERROR line once per process, signal and status. grpc-go appends up to 1 KiB of the response body to its status text (`\ndata: "…"`), where a redirector usually repeats the `Location`: the helper's SDK error line (`otelhelper: OpenTelemetry SDK error`) and an application error handler get it as `\ndata: <response body omitted: N bytes>`, so the `Location` is never logged. The same applies to any non-gRPC answer (a proxy's 4xx/5xx page). An `UNAVAILABLE` (a refused connection, an HTTP 429/502/503/504) or any other status writes no line |

### Other settings

| Setting | Rule |
|---------|------|
| `service.name` | `WithServiceName` > `WithResourceAttributes["service.name"]` > `OTEL_SERVICE_NAME` > `OTEL_RESOURCE_ATTRIBUTES` > `SERVICE_NAME` > `unknown_service:<exe>` + one warning per process |
| `deployment.environment.name` | `WithEnvironment` > `WithResourceAttributes[...]` > `OTEL_RESOURCE_ATTRIBUTES` > `ENVIRONMENT` > absent + one warning per process ([ADR-003](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-003-environment-unset-not-local.md)) |
| `service.instance.id` | `WithResourceAttributes[...]` > `OTEL_RESOURCE_ATTRIBUTES` > a per-process UUID |
| Blank identity values | Empty or whitespace-only (`service.name=`) at any level count as unset: the next level applies |
| Other resource attributes | `WithResourceAttributes` > `OTEL_RESOURCE_ATTRIBUTES`; `telemetry.sdk.*` always the SDK's (a code value warns once, naming the key); an empty code key fails `Setup`; schema URL `https://opentelemetry.io/schemas/1.45.0` |
| `OTEL_RESOURCE_ATTRIBUTES` parsing | Helper-owned: blank items ignored, split at the first `=`, values percent-decoded then trimmed; an item without `=`, with an empty or non-UTF-8 key, or a bad `%` escape is warned **by position only**, once per process. The SDK's own re-parse is kept from echoing items through `otel.Handle`. **Limitation:** the Go SDK providers still merge their own parse under the helper's resource, so a blank `deployment.environment.name=` comes back as `""` and a key with surrounding Unicode whitespace appears twice ([known gaps](https://github.com/StaffOps/otel-libs/blob/main/README.md#known-emitted-telemetry-gaps)) |
| Sampler | Code ratio (`WithSampleRatio`, any value incl. 1.0) > `OTEL_TRACES_SAMPLER`/`_ARG` > `OTEL_HELPER_SAMPLE_RATIO` (only while `OTEL_TRACES_SAMPLER` is unset) > `parentbased_always_on`; health-drop wrapper on top |
| Signals on/off | `OTEL_SDK_DISABLED=true` (no-op everything, one INFO line) / `OTEL_<SIGNAL>_EXPORTER` > `OTEL_HELPER_DISABLED_SIGNALS` (deprecated). A set standard variable — at least one valid entry, `none` included — keeps its signal out of the deprecated variable, and so does `WithMetricExporters` for metrics; unknown entries warn once. `WithDisabledSignals` entries are trimmed, lowercased and de-duplicated |
| Metric exporters | Code > `OTEL_METRICS_EXPORTER` > inference (`otlp` if a metrics endpoint is configured, else `prometheus`). Env `otlp` without an endpoint warns and is dropped; code `otlp` without one fails `Setup`. `logging` is a warned alias of `console` in the variables only: in code it fails `Setup` |
| Export interval | Code (`WithExportInterval`, [1, 2 147 483 647] ms, else `Setup` fails) > `OTEL_METRIC_EXPORT_INTERVAL` (ASCII digits with an optional `+` (any number of digits; leading zeros ignored), > 0, else warned and 30 000; above 2 147 483 647 clamped with a warning) > 30 000 |
| `OTEL_CONFIG_FILE`, `OTEL_EXPERIMENTAL_CONFIG_FILE` | Not supported: warned once per process (variable name only) and ignored |
| Propagators | `OTEL_PROPAGATORS` (trimmed, lowercased): `tracecontext`, `baggage`, `none`; others warned and skipped; nothing supported left → default `tracecontext,baggage` |

The helper never calls `os.Setenv`.

---

## 10. Naming rules and anti-patterns

| Type | Convention | Example |
|------|------------|---------|
| Metrics | dot-separated, unit in `WithUnit` (not in the name) | `orders.processing.duration` + `s`, `orders.processed` + `{order}` |
| Spans | low-cardinality operation name | `order.process`, `backend.detect` |
| Attributes | dot-separated, semconv keys where they exist | `order.id`, `http.route` |

- Don't configure sampling in code — tail sampling is the Collector's job.
- Don't export directly to Tempo/Loki/Prometheus — go through the Collector.
- Don't put unbounded values on metrics (`user_id`, `request_id`, `order.id`).
- Don't set `service.version`, `k8s.*` or cloud attributes — the Collector does.
- Always `defer span.End()` right after `Start`.
- Pass the request/span context down; `context.Background()` breaks the trace.
- Use `*Context` slog calls for correlated logs.

---

## 11. FAQ

**Will my app crash if the Collector is down?**
No. Exports are asynchronous; failed batches are retried and then dropped, and
the SDK reports the failure on stderr. The app keeps running.

**Can I call `Setup()` more than once?**
Yes. While a pipeline is installed, later calls return its `Shutdown`. A failed
`Setup` installs nothing, so you can retry. After `Shutdown`, the next `Setup`
builds a fresh pipeline (see the caveat in [§8](#8-lifecycle-and-graceful-shutdown)).

**Do I need to set `k8s.pod.name` or `service.version`?**
No. The Collector adds them (`k8sattributes`).

**How do I correlate logs with traces?**
Log with the `*Context` slog calls and the span's `ctx` ([§4](#logs-correlated-with-the-trace)).

**Do I need to configure sampling?**
No. The SDK uses `parentbased_always_on`; tail sampling happens at the
Collector. For extreme volume use `OTEL_TRACES_SAMPLER=parentbased_traceidratio`
with `OTEL_TRACES_SAMPLER_ARG`. With services in several languages use the
parent-based form, not bare `traceidratio`: the SDKs (Node.js and .NET in particular) derive the
ratio decision from the trace id differently, so bare ratio decisions are not consistent across a trace.

**How does propagation work?**
W3C TraceContext + Baggage, installed globally. HTTP: `NewHTTPTransport` on the
client and `NewHTTPHandler` on the server, with `http.NewRequestWithContext`.
gRPC: `GRPCDialOption` / `GRPCServerOption`.

---

## 12. Opt-in extensions (`ext/`)

AWS (`ext/otelaws`), MongoDB (`ext/otelmongo`, below), Redis (`ext/otelredis`) and
SQL (`ext/otelsql`) are separate modules; usage, attributes and metrics are in the
[README](README.md#opt-in-extensions-ext). The two API points to remember:

```go
db, closeDB, err := otelsql.Open("pgx", dsn) // db.namespace from the DSN or PGDATABASE
if err != nil { return err }
defer closeDB() // not db.Close(): also unregisters the pool-metrics callback

// pgx config registered with stdlib: the "DSN" is a key, so name the database
// and the endpoint (server.address / server.port).
db, closeDB, err = otelsql.Open("pgx", stdlib.RegisterConnConfig(cfg),
    otelsql.WithDBNamespace(cfg.Database), otelsql.WithServerAddress(cfg.Host, int(cfg.Port)))

if err := otelredis.Instrument(rdb); err != nil { // once per client
    return err // tracing is already installed when the metrics step fails
}
```

Scope since 0.3.0 (task SM14): the spans and metrics of each module are under
`otelsql.ScopeName` (`StaffOps.OtelHelper.Sql`), `otelredis.ScopeName` or
`otelaws.ScopeName`, version `Version`; filter on those, not on XSAM's,
redisotel's or otelaws's names:

```promql
sum by (db_system_name) (rate(db_client_operation_duration_seconds_count{otel_scope_name="StaffOps.OtelHelper.Sql"}[5m]))
```

Span names and values since 0.3.0 (contract task A30), the same as Python and
Node.js: Redis spans are `SET`, `SET GET` (pipeline) and `connect` (dial),
not redisotel's `set` / `redis.pipeline set get` / `redis.dial`; AWS SNS
and SQS spans carry `messaging.system.name` (`aws.sns`, `aws.sqs`) and, next to
it, the older `messaging.system` (`aws.sns`, which was `aws_sns`; `aws_sqs`),
which `OTEL_SEMCONV_STABILITY_OPT_IN=messaging` removes; every AWS span carries
the request's `server.address`/`server.port` (SQS's queue URL is no longer
`server.address`). `messaging.operation.name` is the AWS operation
(`Publish` was `publish_input`). SQS and SNS send/publish spans are PRODUCER
and SQS receive spans CONSUMER (they were CLIENT); every other AWS call stays
CLIENT. The RPC keys are the legacy `rpc.system`, `rpc.service`,
`rpc.method=<Operation>` by default, as Python and Node.js (0.3.0 release
candidates wrote `rpc.system.name` and `rpc.method=<Service>/<Operation>`);
set `OTEL_SEMCONV_STABILITY_OPT_IN=rpc` for the current keys or `rpc/dup`
for both. Neither changes gRPC spans or metrics. The HTTP body sizes and
`http.client.active_requests` are recorded only with
`OTEL_HELPER_HTTP_OPT_IN_METRICS=true` (or `WithHTTPOptInMetrics(true)`, with
`Setup` called before `NewHTTPHandler` / `NewHTTPTransport`);
an application's own instrument of those names is kept. Update queries and
dashboards on the old names, and the service-graph, spanmetrics and alert
rules listed under "Trace-derived telemetry" in the migration guide.

**A Redis script that is not loaded yet** (`Script.Run`): go-redis sends
`EVALSHA`, gets `NOSCRIPT` and sends `EVAL`. Your call returns the value, but the
first command failed: one ERROR span and one log record per first use after a
server restart or a failover. Recognise it by
`db.response.status_code=NOSCRIPT`.

On Redis before 8, the **first connection of each client** records one
ERROR `client` span (`error.type=ERR`): go-redis v9.23 sends
`CLIENT MAINT_NOTIFICATIONS ON …` in its handshake (the default mode is
`auto`), the server answers `ERR unknown subcommand`, go-redis then disables
the feature for that client and goes on, but redisotel has recorded the
error — in the trace of the request that opened the connection, which then
shows an ERROR span (no log record, A52). Turn the handshake off on such servers
(`maintnotifications/config.go:18-20`, `redis.go:1218-1225` in go-redis v9.23.0):

```go
import "github.com/redis/go-redis/v9/maintnotifications"

rdb := redis.NewClient(&redis.Options{
    Addr:                     addr,
    MaintNotificationsConfig: &maintnotifications.Config{Mode: maintnotifications.ModeDisabled},
})
```

(Node.js design D-JS14, A26 fix round.)

Query spans (`ExecContext`, `QueryContext`, `QueryRowContext` and their
prepared-statement forms) carry `db.query.summary` — the statement's
operations and tables in order, as written, at most 255 characters
(`INSERT orders`, `SELECT orders customers`, `CREATE TABLE orders`; comments
and literals never count) — and are named by it (contract task A57, design
D16 amendment of 2026-12-01; the same in Python, Node.js and .NET). Without a
summary (an unrecognized statement such as `VALUES (1)`) the span is named
after `db.namespace` (not for SQLite), else `db.system.name`. Only the first
65 536 characters of a statement are read, and a `'…'` string (or a MySQL
`"…"` string) with a backslash ends what is read, in every dialect (fail
closed: whether the backslash escapes the quote depends on server settings). Summaries of statements up to
4 KiB are cached (512 entries), so a repeated statement is parsed once.

Each statement has **one span** and **one point** of
`db.client.operation.duration`, sampled or not (specs/semconv-v1.45 SV-D7). The
point is recorded in the statement's span, so an exemplar in Grafana opens the
query, not the request around it; exemplars are exported over OTLP, not on
`/metrics`. The value is the span's duration: until the rows are returned, not
their reading. The metric has no `db.operation.name`.

Other database work shows up like this:

| What | Span | Point |
|------|------|-------|
| `db.Prepare`, or a prepare `database/sql` makes itself | only when it fails, named like the statement | only when it fails |
| Opening a connection | only when it fails: `sql.connector.connect` | no |
| Reading rows | only when it fails: `sql.rows`, next to the query's span. A value `Scan` cannot convert is not a failure (exception: Go 1.27 with a driver other than pgx and go-sql-driver/mysql that converts columns itself) | no (the statement has its own) |
| Transactions | `sql.conn.begin_tx`, `sql.tx.commit`, `sql.tx.rollback` | no |
| `db.Ping` on an open connection, resetting a pooled connection | no | no |
| A call `database/sql` ends itself: the context is already done, or no connection became free in time | no | no; see the `db.sql.connection.wait*` metrics |

When a connection turns out to be bad, `database/sql` repeats the call on
another one; every attempt that reached the driver has its own span, point and,
if it failed, record.

SQL spans and metrics carry `db.namespace` (design D16): the
`WithDBNamespace` name, else the database parsed from a PostgreSQL URL or
keyword DSN, a go-sql-driver/mysql DSN or a SQL Server DSN, else `PGDATABASE`
for the PostgreSQL drivers. When none is found, `Open` writes one stderr line
naming the driver only (`otelhelper: db.namespace unknown for driver mysql;
pass otelsql.WithDBNamespace`); SQLite gets none and no line. They also carry
`server.address` and `server.port` (since 2026-12-10, B84): the
`WithServerAddress` endpoint, else the host and port of a PostgreSQL or
go-sql-driver/mysql DSN, else `PGHOST` / `PGPORT` for the PostgreSQL drivers
(the default port when none is given; a socket's path without a port; nothing,
and no line, when unknown; README "`server.address` and `server.port`"). A failed query's
span gets `db.response.status_code` and `error.type` = the SQLSTATE
(`23505`) or the MySQL server error number (`1062`), else
`error.type=_OTHER`; the duration metric gets the same `db.response.status_code`
and `error.type` (owner ruling of 2026-12-01; before, XSAM's Go type name). For SQL error rates select the
failures by `error_type` and break them down by the code:

```promql
sum by (db_response_status_code) (rate(db_client_operation_duration_seconds_count{error_type!=""}[5m]))
  / on() group_left
sum(rate(db_client_operation_duration_seconds_count[5m]))
```

A failed query's `exception` event keeps only `exception.type`; the error's
text and a stack go to one ERROR log record in the span's context (OTLP with
a logs exporter, else a stdout JSON line with `trace_id` / `span_id`; task
A36, ADR-014). The record carries `db.system.name` and, when known,
`db.response.status_code` / `error.type`; a cancellation writes none; a
failed query inside your own `WithSpan` gives two records (the DB span's and
yours). To read the detail of a failed span, follow its trace id to
the logs (Grafana: Tempo → Loki). Example stdout line (shortened):

```json
{"time":"…","level":"ERROR","msg":"ERROR: duplicate key value violates unique constraint \"u\" (SQLSTATE 23505)","logger":"otel-helper","trace_id":"4bf9…","span_id":"00f0…","exception.type":"*pgconn.PgError","exception.message":"…","exception.stacktrace":"goroutine 1 [running]:\ngithub.com/XSAM/otelsql.recordSpanError(…)…","db.system.name":"postgresql","db.response.status_code":"23505","error.type":"23505"}
```

go-sql-driver/mysql without `interpolateParams=true` answers a statement with
arguments with `driver.ErrSkip`, and `database/sql` prepares and runs it. You
see that as one statement: one span, one point.
`interpolateParams=true` still saves the round trip.
Names that look like credentials or hosts are never used, the line is
written once per driver name, and `service=` DSNs skip `PGDATABASE`. Full rules: the
[README](README.md#extotelsql-dbnamespace-and-error-attributes-design-d16-a38-a44).

`OTEL_HELPER_EXTRA_INSTRUMENTATION` has no effect in Go (warned once).

---

### MongoDB (`ext/otelmongo`)

Wrapper types over the v2 driver (the driver has no operation hook). Connect after
`otelhelper.Setup`, and use the wrapper types where you used `*mongo.Client`,
`*mongo.Collection`, `*mongo.Cursor`, `*mongo.Session`:

```go
import (
    "go.mongodb.org/mongo-driver/v2/bson"
    "go.mongodb.org/mongo-driver/v2/mongo/options"

    "github.com/staffops/otel-libs/go/ext/otelmongo"
)

client, err := otelmongo.Connect(ctx, os.Getenv("MONGODB_URI"), // also server.address of every span
    otelmongo.WithClientOptions(options.Client().SetAppName("orders")))
if err != nil { return err } // empty or unreadable URI: error before the driver
defer client.Disconnect(ctx)

orders := client.Database("shop").Collection("orders")
_, err = orders.InsertOne(ctx, bson.D{{Key: "_id", Value: 1}})  // span "insert orders"
err = orders.FindOne(ctx, bson.D{{Key: "_id", Value: 9}}).Err() // ErrNoDocuments: Unset, no record

cur, err := orders.Find(ctx, bson.D{}, options.Find().SetBatchSize(100)) // span "find orders"
for cur.Next(ctx) { // one "getMore orders" span per batch fetched, linked to "find orders"
    _ = cur.Current
}
_ = cur.Close(ctx) // killCursors: no span

sess, err := client.StartSession()
defer sess.EndSession(ctx)
_, err = sess.WithTransaction(ctx, func(sctx context.Context) (any, error) {
    return orders.InsertOne(sctx, bson.D{{Key: "_id", Value: 2}}) // child of the INTERNAL span "transaction"
}) // the commit: "commitTransaction admin", also under "transaction"
```

Explicit transactions: `sess.StartTransaction()`, operations with
`otelmongo.NewSessionContext(ctx, sess)`, then `sess.CommitTransaction(ctx)` (span
`commitTransaction admin`) or `sess.AbortTransaction(ctx)` (`abortTransaction admin`,
never ERROR). A library that needs the driver value gets `client.Unwrap()`; its calls
emit nothing, as GridFS and `mongo.ClientEncryption` (recorded gaps).

Queries (Prometheus names of the helper's `/metrics`; an OTLP backend keeps the
dotted names):

```promql
# p95 per operation and collection, getMore apart (an idle change stream adds one per await period)
histogram_quantile(0.95, sum by (le, db_operation_name, db_collection_name) (
  rate(db_client_operation_duration_seconds_bucket{otel_scope_name="StaffOps.OtelHelper.Mongo", db_operation_name!="getMore"}[5m])))
# failures by server code (11000 = duplicate key) or Go error type
sum by (error_type) (rate(db_client_operation_duration_seconds_count{db_system_name="mongodb", error_type!=""}[5m]))
```

```traceql
{ instrumentation:name = "StaffOps.OtelHelper.Mongo" && span.db.response.status_code = "11000" }
{ span.db.system.name = "mongodb" && event:name = "otelhelper.db.attempt_failed" }
```

Failure records in Loki: `{service_name="orders"} | db_system_name="mongodb"` (scope
`StaffOps.OtelHelper.Mongo`; a sensitive command such as `createUser` has an empty
body). With `WithoutMetricTarget()` the metric loses `db_namespace` and
`db_collection_name` for schemas with a collection per tenant.

## 13. Metrics without a Collector (Prometheus `/metrics`)

With no metrics endpoint, metrics are served on `:9464/metrics`
(`OTEL_HELPER_METRICS_PORT`) for Prometheus/VictoriaMetrics to scrape.

The standard `OTEL_EXPORTER_PROMETHEUS_PORT` beats `OTEL_HELPER_METRICS_PORT`
(`WithPrometheusMetricsPort` / `WithoutMetricsListener` still win; `0` = no
listener), and `OTEL_EXPORTER_PROMETHEUS_HOST` sets the bind address — an IP
literal or `localhost` (`127.0.0.1`). Unset binds every interface, not the
spec default `localhost`, so a scraper in another pod reaches it. Neither
variable turns the listener on: that still takes the `prometheus` exporter
(A29):

```bash
OTEL_EXPORTER_PROMETHEUS_HOST=127.0.0.1   # a sidecar scraper on loopback only
OTEL_EXPORTER_PROMETHEUS_PORT=9100
```

An address the host does not own fails `Setup` like a busy port.

### Selecting exporters

| `OTEL_METRICS_EXPORTER` | Behavior |
|---|---|
| _(unset)_ | `otlp` if a metrics endpoint is configured, else `prometheus` |
| `otlp` | OTLP only; without an endpoint: warning, falls back to inference |
| `prometheus` | `/metrics` only, even with an OTLP endpoint |
| `otlp,prometheus` | Both — one `MeterProvider`, two readers, same values |
| `console` | Periodic JSON on stdout (debugging) |
| `none` | Metrics disabled |

`WithMetricExporters(...)` wins over the variable and over the deprecated
`OTEL_HELPER_DISABLED_SIGNALS` (and fails `Setup` for `otlp` without an
endpoint, an unknown value — `logging` included, an alias in the variables
only — or `none` with other values; duplicates are dropped).

### Mounting `/metrics` on your own mux

```go
shutdown, err := otelhelper.Setup(ctx,
    otelhelper.WithMetricExporters("prometheus"), // or "otlp", "prometheus"
    otelhelper.WithoutMetricsListener(),           // or WithPrometheusMetricsPort(0)
)
mux.Handle("/metrics", otelhelper.MetricsHandler())
```

| State | `MetricsHandler()` status |
|-------|--------|
| Before `Setup`, after a failed `Setup`, after `Shutdown` | `503` (transient, scrape retries) |
| Prometheus deliberately off (`OTEL_SDK_DISABLED=true`, or `OTEL_METRICS_EXPORTER` without `prometheus`) | `200`, empty body — the target is not reported down |
| Prometheus reader active | `200` with metrics |

The handler serves a dedicated `prometheus.Registry`, isolated from metrics the
application registers in `client_golang`'s global one. `/metrics` is in the
default health path list, so scrapes of a wrapped mux are not traced.

### Scoping what is exported

`OTEL_HELPER_DISABLED_METRICS` / `WithDisabledMetrics` drop instruments from
**every** exporter (SDK views are per provider). Each pattern is a
case-sensitive glob on the instrument name: `*` matches any run of characters
(`.` and `/` included), `?` one character, everything else is literal
(`[...]` is not a class): `http.server.*`, `orders.?.latency`. To expose less on `/metrics`
than on OTLP, filter at the scraper (`metric_relabel_configs`, vmagent relabel).

---

## 14. Metrics export interval

Every 30 s by default (the SDK's is 60 s): `WithExportInterval(ms)` >
`OTEL_METRIC_EXPORT_INTERVAL` (ms) > 30 000. The variable takes ASCII digits with an optional `+` (any number of digits; leading zeros ignored), > 0, else warned and 30 000; above 2 147 483 647 clamped with a warning;
`WithExportInterval` outside [1, 2 147 483 647] fails `Setup`. It applies to
the periodic readers (OTLP, console); `/metrics` is collected at scrape time.

---

## 15. TLS transport

| Endpoint | Transport |
|----------|-----------|
| `https://host:4317` | TLS (system CA, or `OTEL_EXPORTER_OTLP[_<SIGNAL>]_CERTIFICATE`) |
| `http://host:4317` | Plaintext |
| `host:4317` (schemeless) | TLS; plaintext only with `OTEL_EXPORTER_OTLP_INSECURE=true` / `WithInsecure(true)` |

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=https://otel-gateway.example.com:4317
OTEL_EXPORTER_OTLP_CERTIFICATE=/etc/ssl/collector-ca.pem
```

`INSECURE` never overrides a scheme. mTLS: `_CLIENT_CERTIFICATE` +
`_CLIENT_KEY`. A TLS file with a plaintext endpoint is warned and ignored.

### SDK log output of raw env values

The helper's own warnings never print header values, TLS file paths or URL
userinfo/query. The OTel Go SDK, however, still parses some `OTEL_EXPORTER_OTLP_*`
values itself and reports problems through its global logger
(`otel.SetLogger`, stderr by default), which can echo the raw value: a
malformed `OTEL_EXPORTER_OTLP_HEADERS` item or a value with a bad `%` escape is
printed whole when the exporter is built (`envconfig.go:166,181`, all four
exporters), and so is an endpoint value the SDK cannot parse (a schemeless
value with a path). Errors the SDK hands to `otel.Handle` are sanitized since
A29 ([SDK errors](#sdk-errors-response-bodies-and-header-values)); this logger
is not. The helper does not rewrite environment variables, so keep header
values well-formed and route the SDK logger accordingly if your logs leave the
pod ([README known gaps](https://github.com/StaffOps/otel-libs/blob/main/README.md#known-emitted-telemetry-gaps)).

---

## 16. OTLP protocol (gRPC vs HTTP/protobuf)

```bash
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf   # or OTEL_EXPORTER_OTLP_<SIGNAL>_PROTOCOL
```

```go
otelhelper.Setup(ctx, otelhelper.WithOtlpProtocol(otelhelper.ProtocolHTTP))
```

Unset: port `4318` on the signal's endpoint selects `http/protobuf`, anything
else `grpc`. `http/json` has no Go exporter: in code it fails `Setup`; from the
environment it is warned and ignored. Path and port rules are in
[§9](#otlp-rules).

There is no default endpoint: without one a signal is not exported over OTLP.
For a local plaintext Collector use `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317`.

---

## 17. Troubleshooting

| Symptom | Likely cause / fix |
|---------|-------------------|
| Nothing reaches the Collector, metrics on `:9464` | No endpoint for those signals: set `OTEL_EXPORTER_OTLP_ENDPOINT` (configured is per signal) |
| `service.name` is `unknown_service:<exe>` | `OTEL_SERVICE_NAME` not set (stderr shows a warning) |
| Spans lack `deployment.environment.name`, log level is INFO locally | Set `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=LOCAL` |
| `x509: certificate signed by unknown authority` | Set `OTEL_EXPORTER_OTLP_CERTIFICATE` to the Collector's CA |
| TLS handshake errors against a plaintext Collector | Endpoint is `https://` or schemeless: use `http://` (`INSECURE=true` does not override `https://`) |
| HTTP 404 from the Collector | Per-signal endpoint missing `/v1/<signal>` (used verbatim), or a generic endpoint with `/v1/...` added by hand |
| gRPC export to `https://host` hangs/fails | Portless gRPC URL defaulted to `:4317` (warned): set the real port |
| Logs not correlated with traces | Use `InfoContext(ctx, …)` with the span's `ctx` |
| Logs on stdout instead of OTLP | No logs endpoint, `OTEL_LOGS_EXPORTER=none`, or logging before `Setup` / after `Shutdown` |
| `otelhelper: … could not be recorded` / `… written without part of its detail` / `otelsql: the code of a failed database call could not be read` (WARN, `error_type=…`) | The helper contained a failure of its own code (task A70): the application's call is unaffected, but that piece of telemetry is missing. One line per process, site and error type, the type only, at most 128 different pairs (then one line saying further ones are not reported). Report it with the `error_type` |
| Last spans/logs missing after `docker stop` | No `SIGTERM` in `NotifyContext`, `log.Fatal`, or `Shutdown` called with a cancelled context ([§8](#8-lifecycle-and-graceful-shutdown)) |
| Health probes missing from traces | Expected: dropped by the sampler; they are in the metrics |
| Client span is a sibling of my span | The request used `r.Context()` instead of the span's `ctx` |
| `failed to upload metrics: context canceled` at shutdown | Cosmetic ([§8](#8-lifecycle-and-graceful-shutdown)) |
| A warning names a deprecated variable | Replace it as the message says (README "Environment variables") |
| `undefined: otelhelper.UnaryServerInterceptor` | Use `GRPCServerOption()` / `GRPCDialOption()` |
| `assignment mismatch: 2 variables but otelsql.Open returns 3 values` | `db, closeDB, err := otelsql.Open(...)` |

Inspecting what is sent: `OTEL_TRACES_EXPORTER=otlp,console` (and the same for
logs/metrics) prints every item on stdout as well. The format is the SDK's and
has no compatibility guarantee: otel v1.48 writes attributes as `{"key":value}`
instead of `{"Key":…,"Value":{"Type":…}}`. Do not parse it.

### SDK errors: response bodies and header values

A failed OTLP/HTTP export puts the Collector's (or a proxy's) whole response
body in the SDK error, and some proxies echo the request — headers included —
or only the credential ("invalid token <token>"). `Setup` installs an OTel
error handler that drops the body (`body: <response body omitted: N bytes>`)
and masks, as `<redacted>`, the values of `OTEL_EXPORTER_OTLP_HEADERS` and the
per-signal `_HEADERS` variables **and each space-separated part of them** (the
token of `Bearer <token>`) of 4 characters or more — as written, JSON-escaped,
HTML-escaped by Go's `encoding/json`, form-encoded and `strconv.Quote`d — in
every SDK error, gRPC status text included (A29). Any configured value of 4+
characters is masked wherever it appears: a value `prod` also masks `prod` in a
host name.

The error a handler receives is a **sanitized chain**: every level of
`errors.Unwrap` has its own sanitized text, so walking the causes never reaches
the body or a header value. `errors.Is` keeps working (it checks the original
chain); `status.FromError` returns the original code with the sanitized text
and no details; `errors.As` fails for **every** typed error of the original
chain — the SDK's and standard-library ones such as `*url.Error` — because they
hold the raw text: only `errors.Is` and the gRPC status are preserved. An
error carrying gRPC status details is always rewrapped, so the details never
reach your handler. The values masked are those `Setup` built the exporters
with plus the variables' current values: deleting `OTEL_EXPORTER_OTLP_HEADERS`
after `Setup` does not unmask what is still sent.

| Your handler | What happens |
|---|---|
| None | The helper writes `otelhelper: OpenTelemetry SDK error` (ERROR) on its stderr logger, never `log.Print` |
| `otel.SetErrorHandler(h)` **before** `Setup` | The helper wraps `h`: it receives the sanitized chain |
| `otel.SetErrorHandler(h)` **after** `Setup` | `h` replaces the helper's handler (last writer wins) and receives the **raw** errors, body included — set it before `Setup`. No sanitizer is exported |
| `Shutdown` | Puts back the handler `Setup` found, unless another one was set meanwhile. The error `Shutdown` returns is sanitized the same way. When the helper's was the first handler of the process, the SDK's default delegator keeps forwarding to it after `Shutdown` (still sanitized) |

Install and restore are not atomic: an `otel.SetErrorHandler` call racing
`Setup` or `Shutdown` can be overwritten — set your handler before `Setup`.
The SDK's internal logger (`otel.SetLogger`) is not filtered: see
[SDK log output of raw env values](#sdk-log-output-of-raw-env-values).

---

## 18. Migrating from 0.2.0

See the [migration table in the README](README.md#migration-from-020) and the
[CHANGELOG](../CHANGELOG.md).
