// Package otelredis provides OpenTelemetry instrumentation for go-redis v9.
//
// Usage:
//
//	rdb := redis.NewClient(&redis.Options{Addr: "localhost:6379"})
//	if err := otelredis.Instrument(rdb); err != nil { ... }
//	// All subsequent Redis commands produce spans, and the client's
//	// connection pool reports db.client.connections.* metrics.
//
// Spans are named as in Python and Node.js (contract D1 "Redis span
// names", task A30): the command uppercased ("SET", "CLUSTER INFO"), a
// pipeline by its command names uppercased ("SET GET"), the dial span
// "connect". Before 0.3.0 they kept redisotel's names ("set",
// "redis.pipeline set get", "redis.dial").
//
// Spans carry db.system.name=redis (plus the legacy db.system=redis that
// redisotel sets, unless OTEL_SEMCONV_STABILITY_OPT_IN holds database without
// database/dup), db.operation.name on command spans (go-redis's lower-case
// command name, e.g. "set", "cluster info"), server.address/server.port, and never the command values
// (no db.statement) or the connection string (db.connection_string is
// removed). A failed command keeps status Error with an empty description
// (contract D1 "DB error status", task A26): redisotel writes the server's
// error text there, and Redis errors can quote arguments ("ERR unknown
// command 'X', with args beginning with: '<arg>'"). A known
// reply code (WRONGTYPE, ERR, NOAUTH, ...) becomes db.response.status_code
// and error.type (_OTHER otherwise). The pool metrics keep the legacy
// db.system in every mode (redisotel adds it to their attributes).
//
// The exception event keeps exception.type only (ADR-014, task A52). The text
// and the stack trace go to one ERROR log record in the span's context, sampled
// or not, with db.system.name, db.response.status_code and error.type; the text
// is the reply without the arguments it quotes (recordtext.go). One record per
// command or pipeline, retries included. None for redis.Nil, for a canceled
// context, and for what go-redis does on its own: the dials (the command that
// needed the connection reports the failure) and the handshake of a connection.
// A pipeline fails with the first error of its commands that is not redis.Nil:
// go-redis returns the first error of any kind, so a missing key hid the rest.
//
// A cluster or ring client has a span per node attempt. The record is the
// call's: one when the call fails, with the error the application gets, and
// none for a redirect or a retry that then succeeds (the attempt's span is still
// ERROR). ClusterClient.Watch cannot be hooked: MOVED and ASK write no record
// there, another retried error writes one per attempt.
//
// Pool metrics (redisotel v9.23, semantic-convention-compliant instrument
// types), with the names the helper's Prometheus /metrics endpoint serves:
//
//	db.client.connections.usage           db_client_connections_usage
//	db.client.connections.max             db_client_connections_max
//	db.client.connections.idle.max        db_client_connections_idle_max
//	db.client.connections.idle.min        db_client_connections_idle_min
//	db.client.connections.waits           db_client_connections_waits_total
//	db.client.connections.waits_duration  db_client_connections_waits_duration_nanoseconds
//	db.client.connections.timeouts        db_client_connections_timeouts_total
//	db.client.connections.hits            db_client_connections_hits_total
//	db.client.connections.misses          db_client_connections_misses_total
//	db.client.connections.create_time     db_client_connections_create_time_milliseconds_{bucket,sum,count}
//	db.client.connections.use_time        db_client_connections_use_time_milliseconds_{bucket,sum,count}
package otelredis

import (
	"context"
	"fmt"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/redis/go-redis/extra/redisotel/v9"
	"github.com/redis/go-redis/v9"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"

	// The core links the exception-record hook of internal/exclog (ADR-014).
	_ "github.com/staffops/otel-libs/go"
)

// connectionStringKey is the legacy db.connection_string attribute redisotel
// always sets; the helper strips it so no connection details leave the span.
const connectionStringKey attribute.Key = "db.connection_string"

// legacySystemKey is the legacy db.system attribute redisotel always sets
// (config.go newConfig); dropped from spans in the stable database mode (A26).
const legacySystemKey attribute.Key = "db.system"

// dbSystemName is semconv v1.45.0 db.system.name for Redis.
var dbSystemName = attribute.String("db.system.name", "redis")

// envSemconvOptIn and the rule below are ext/otelsql's (a separate module, so
// copied): legacy keys unless the value holds database without database/dup,
// tokens trimmed with the contract set and ASCII-folded (A25).
const envSemconvOptIn = "OTEL_SEMCONV_STABILITY_OPT_IN"

const trimChars = " \t\n\r\v\f"

func asciiLower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'A' <= c && c <= 'Z' {
			b[i] = c + ('a' - 'A')
		}
	}
	return string(b)
}

func legacyKeysEnabled() bool {
	var stable, dup bool
	for _, v := range strings.Split(os.Getenv(envSemconvOptIn), ",") {
		switch asciiLower(strings.Trim(v, trimChars)) {
		case "database":
			stable = true
		case "database/dup":
			dup = true
		}
	}
	return dup || !stable
}

// errorPrefix is a Redis error reply's leading token; it becomes
// db.response.status_code and error.type only when it is a known reply code
// (A26 final round, 2026-11-03: a Lua error_reply's first word is
// arbitrary — data or a high-cardinality value — so it is _OTHER).
var errorPrefix = regexp.MustCompile(`^([A-Z][A-Z0-9_]{0,31}) `)

// replyCodes is the allowlist shared with Python and Node.js (contract design
// D1 "DB error status"): the error codes Redis 7.4 sends (src/*.c, e.g.
// server.c:1875 NOSCRIPT, cluster.c:1186 CROSSSLOT, cluster.c:1205 MOVED/ASK)
// plus redis-py's BaseParser.EXCEPTION_CLASSES keys.
var replyCodes = map[string]bool{
	"ASK": true, "BUSY": true, "BUSYGROUP": true, "BUSYKEY": true, "CLUSTERDOWN": true, "CROSSSLOT": true,
	"DENIED": true, "ERR": true, "EXECABORT": true, "INPROG": true, "INVALIDOBJ": true, "IOERR": true,
	"LOADING": true, "MASTERDOWN": true, "MISCONF": true, "MOVED": true, "NOAUTH": true, "NOGOODSLAVE": true,
	"NOGROUP": true, "NOMASTERLINK": true, "NOPERM": true, "NOPROTO": true, "NOQUORUM": true, "NOREPLICAS": true,
	"NOSCRIPT": true, "NOTBUSY": true, "OOM": true, "READONLY": true, "TRYAGAIN": true, "UNBLOCKED": true,
	"UNKILLABLE": true, "WRONGPASS": true, "WRONGTYPE": true,
}

// replyCode is the known reply code leading description, or "".
func replyCode(description string) string {
	if m := errorPrefix.FindStringSubmatch(description); m != nil && replyCodes[m[1]] {
		return m[1]
	}
	return ""
}

// Instrument adds OpenTelemetry tracing hooks and connection pool metrics to a
// go-redis v9 client (redis.Client, redis.ClusterClient or redis.Ring). Both
// use the global tracer and meter providers, so call it after the helper's
// Setup, and only once per client (each call adds another hook).
// OTEL_SEMCONV_STABILITY_OPT_IN is read at each call, as otelsql.Open.
//
// Tracing is installed first: when the returned error comes from the metrics
// step, the client is already traced.
func Instrument(client redis.UniversalClient) error {
	o := &owner{cluster: isCluster(client)}
	if err := redisotel.InstrumentTracing(client,
		redisotel.WithTracerProvider(sanitizingProvider{TracerProvider: recordingProvider(rescopedTracerProvider{otel.GetTracerProvider()}, o), legacyKeys: legacyKeysEnabled(), client: o}),
		redisotel.WithDBStatement(false),
		redisotel.WithAttributes(dbSystemName),
	); err != nil {
		return err
	}
	addCallHook(client, o)
	// The pool metrics under the helper's scope too (SV-D11): redisotel would use
	// the global provider under its own name.
	if err := redisotel.InstrumentMetrics(client, redisotel.WithSemConvCompliantMetrics(true),
		redisotel.WithMeterProvider(rescopedMeterProvider{otel.GetMeterProvider()})); err != nil {
		return fmt.Errorf("otelredis: pool metrics (tracing is installed): %w", err)
	}
	return nil
}

// sanitizingProvider hands redisotel tracers whose spans start without
// db.connection_string (and without db.system in the stable database mode),
// with db.operation.name on command spans, and drop the description of an
// Error status (redisotel v9.23 tracing.go:187-190 recordError:
// span.SetStatus(codes.Error, err.Error())); everything else is delegated
// unchanged.
type sanitizingProvider struct {
	trace.TracerProvider
	legacyKeys bool
	client     *owner
}

func (p sanitizingProvider) Tracer(name string, opts ...trace.TracerOption) trace.Tracer {
	return sanitizingTracer{Tracer: p.TracerProvider.Tracer(name, opts...), legacyKeys: p.legacyKeys, client: p.client}
}

type sanitizingTracer struct {
	trace.Tracer
	legacyKeys bool
	client     *owner
}

func (t sanitizingTracer) Start(ctx context.Context, name string, opts ...trace.SpanStartOption) (context.Context, trace.Span) {
	ownWork := t.client.isOwnWork(ctx, name)
	// SV12 (Q15): held only inside a command of the application, by that command (review M1, M2).
	holder := t.client.callOf(ctx)
	if holder != nil && (!holder.command || !(ownWork && t.client.isConnectionWork(ctx, name))) {
		holder = nil
	}
	cfg := trace.NewSpanStartConfig(opts...)
	attrs := make([]attribute.KeyValue, 0, len(cfg.Attributes())+1)
	for _, kv := range callerAttributes(cfg.Attributes()) {
		if kv.Key == connectionStringKey || (!t.legacyKeys && kv.Key == legacySystemKey) {
			continue
		}
		attrs = append(attrs, kv)
	}
	// Command spans are named cmd.FullName() (tracing.go:134): go-redis
	// lowercases the command and adds the subcommand only for cluster and
	// command ("set", "cluster info"; CLIENT SETINFO is "client"). semconv
	// makes db.operation.name Required when known. Pipeline and dial spans
	// ("redis.pipeline ...", "redis.dial") have none; an empty name is skipped.
	if name != "" && !strings.HasPrefix(name, "redis.") {
		attrs = append(attrs, attribute.String("db.operation.name", name))
	}
	name = spanName(name)
	out := []trace.SpanStartOption{
		trace.WithAttributes(attrs...),
		trace.WithSpanKind(cfg.SpanKind()),
		trace.WithLinks(cfg.Links()...),
	}
	if ts := cfg.Timestamp(); !ts.IsZero() {
		out = append(out, trace.WithTimestamp(ts))
	}
	if cfg.NewRoot() {
		out = append(out, trace.WithNewRoot())
	}
	c := &call{quiet: ownWork, command: !ownWork}
	ctx = context.WithValue(ctx, callKey{t.client}, c)
	if holder != nil {
		// SV12 (Q15): exported only when the command that needed it fails (deferred.go). The
		// context keeps no span: what starts inside has the caller's span as parent.
		return ctx, holder.deferSpan(ctx, func(at time.Time) trace.Span {
			_, span := t.Tracer.Start(ctx, name, append(out[:len(out):len(out)], trace.WithTimestamp(at))...)
			return &statusSanitizingSpan{Span: span, call: c}
		})
	}
	ctx, span := t.Tracer.Start(ctx, name, out...)
	// redisotel uses only the returned span (End at tracing.go:96, 135, 177;
	// recordError at 100, 138, 180, which calls RecordError and SetStatus at
	// 189-190), so the wrapper is the handle and the context keeps the
	// original SDK span: children started from ctx see the SDK span as their
	// parent, as without the helper.
	return ctx, &statusSanitizingSpan{Span: span, call: c, decides: !ownWork}
}

// spanName is the helper's name for a redisotel span (contract D1 "Redis
// span names", ruled 2026-11-05, task A30), the same names as Python and
// Node.js: a command span is the command uppercased ("set" -> "SET",
// "cluster info" -> "CLUSTER INFO"), a pipeline span its command names
// uppercased ("redis.pipeline set get" -> "SET GET"; go-redis lists each
// name once, at most 10, rediscmd CmdsString) and the dial span "connect"
// (Node's connection span). db.operation.name keeps the name as go-redis
// provides it (taken before the rename). ASCII only, as Redis command names.
func spanName(name string) string {
	switch {
	case name == "redis.dial":
		return "connect"
	case strings.HasPrefix(name, "redis.pipeline ") && strings.Trim(name[len("redis.pipeline "):], " ") != "":
		return asciiUpper(name[len("redis.pipeline "):])
	case name == "" || strings.HasPrefix(name, "redis."):
		return name
	}
	return asciiUpper(name)
}

func asciiUpper(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'a' <= c && c <= 'z' {
			b[i] = c - ('a' - 'A')
		}
	}
	return string(b)
}

// statusSanitizingSpan keeps an Error code and drops its description (A26);
// a known reply code becomes db.response.status_code and error.type
// (_OTHER otherwise: a dial error, a Lua error_reply's own first word).
type statusSanitizingSpan struct {
	trace.Span // of recordingProvider: RecordError writes the record
	call       *call
	failed     bool
	decides    bool // a command of the application: it settles its connection spans (SV12, Q15)
}

func (s *statusSanitizingSpan) SetStatus(code codes.Code, description string) {
	if code != codes.Error {
		s.Span.SetStatus(code, description)
		return
	}
	s.failed = true
	s.Span.SetAttributes(errorAttributes(description)...)
	s.Span.SetStatus(codes.Error, "")
}

// End reports what redisotel did not see before the span ends: a failure that
// go-redis did not return (callHook), and a panic of a hook or a dialer. redisotel defers
// End directly, so the SDK's End would recover the panic and put its text on
// the span; here it is a failure like another, and the panic goes on.
func (s *statusSanitizingSpan) End(opts ...trace.SpanEndOption) {
	if r := recover(); r != nil {
		defer panic(r)
		s.call.quiet = false
		s.fail(panicFailure(r))
	} else if !s.failed && s.call.hidden != nil {
		s.fail(s.call.hidden)
	}
	if s.decides {
		s.call.settleDeferred(s.failed)
	}
	s.Span.End(opts...)
}

func (s *statusSanitizingSpan) fail(err error) {
	s.Span.RecordError(err)
	s.SetStatus(codes.Error, errorText(err))
}

// panicError is a panic value that is not an error; ErrorType gives the
// record's exception.type (the WithSpan rule for a panic).
type panicError struct{ value any }

func panicFailure(r any) error {
	if err, ok := r.(error); ok {
		return err
	}
	return panicError{r}
}

func (p panicError) Error() string     { return fmt.Sprint(p.value) }
func (p panicError) ErrorType() string { return fmt.Sprintf("%T", p.value) }
