package otelmongo

// Unit tests without a server: the address rule, the span shape, the error
// rules, the command monitor and the iteration spans driven by synthetic
// driver events (specs/mongodb-instrumentation MG2–MG6, design MG-D2–MG-D6).

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"testing"
	"time"

	"go.mongodb.org/mongo-driver/v2/bson"
	"go.mongodb.org/mongo-driver/v2/event"
	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
	"go.mongodb.org/mongo-driver/v2/x/mongo/driver"
	"go.mongodb.org/mongo-driver/v2/x/mongo/driver/topology"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/metric/noop"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

// MG2: the configured address (design MG-D2) and the R8 fail-fast.
func TestConfiguredAddress(t *testing.T) {
	for _, tt := range []struct {
		uri, address string
		port         int
		err          error
	}{
		{"mongodb://127.0.0.1:27017/?replicaSet=rs0", "127.0.0.1", 0, nil},
		{"mongodb://user:p%40ss@db.example.com/app", "db.example.com", 0, nil},
		{"mongodb://db.example.com:27018", "db.example.com", 27018, nil},
		{"mongodb://[::1]:27019/", "::1", 27019, nil},
		{"mongodb://[::1]", "::1", 0, nil},
		{"mongodb://%2Ftmp%2Fmongodb-27017.sock", "/tmp/mongodb-27017.sock", 0, nil},
		{"mongodb://c.example.com,a.example.com,b.example.com/?replicaSet=rs", "a.example.com,b.example.com,c.example.com", 0, nil},
		{"mongodb://b:27017,a:27018", "a:27018,b:27017", 0, nil},
		{"mongodb://f,e,d,c,b,a", "a,b,c,d,e", 0, nil},
		{"mongodb://a,", "a", 0, nil},
		{"mongodb+srv://cluster0.example.com/?retryWrites=true", "mongodb+srv://cluster0.example.com", 0, nil},
		{"", "", 0, errEmptyURI},
		{"postgres://x", "", 0, errSchemeURI},
		{"mongodb://", "", 0, errInvalidURI},
		{"mongodb://h?x=1", "", 0, errInvalidURI},
		{"mongodb://h:0", "", 0, errInvalidURI},
		{"mongodb://h:070", "", 0, errInvalidURI},
		{"mongodb://h:", "", 0, errInvalidURI},
		{"mongodb://[::1", "", 0, errInvalidURI},
		{"mongodb://[::1]x", "", 0, errInvalidURI},
		{"mongodb://[::1]:", "", 0, errInvalidURI},
		{"mongodb://a:b:c", "", 0, errInvalidURI},
		{"mongodb://:27017", "", 0, errInvalidURI},
		{"mongodb://%zz", "", 0, errInvalidURI},
		{"mongodb+srv://a,b", "", 0, errInvalidURI},
		{"mongodb+srv://a:27017", "", 0, errInvalidURI},
	} {
		got, err := configuredAddress(tt.uri)
		if !errors.Is(err, tt.err) || got.address != tt.address || got.port != tt.port {
			t.Errorf("%q: (%q, %d, %v), want (%q, %d, %v)", tt.uri, got.address, got.port, err, tt.address, tt.port, tt.err)
		}
		if err != nil && strings.Contains(err.Error(), "p%40ss") {
			t.Errorf("an error quotes the connection string: %v", err)
		}
	}
}

// R8: Connect fails before the driver on an empty or unreadable string; the
// driver's own refusal is returned too.
func TestConnectErrors(t *testing.T) {
	for _, uri := range []string{"", "http://example.com", "mongodb://"} {
		if c, err := Connect(context.Background(), uri); err == nil || c != nil {
			t.Errorf("%q: client %v, err %v", uri, c, err)
		}
	}
	if _, err := Connect(context.Background(), "mongodb://127.0.0.1:1/?maxPoolSize=many"); err == nil {
		t.Error("the driver's option error was not returned")
	}
	// Connect is lazy: no server needed. The application's monitor is kept.
	calls := 0
	user := &event.CommandMonitor{Started: func(context.Context, *event.CommandStartedEvent) { calls++ }}
	p := newTestProviders(t, sdktrace.AlwaysSample())
	c, err := Connect(context.Background(), "mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=50",
		WithTracerProvider(p.tp), WithMeterProvider(p.mp), WithClientOptions(options.Client().SetMonitor(user)), nil)
	if err != nil {
		t.Fatal(err)
	}
	if c.Unwrap() == nil || c.t.server.address != "127.0.0.1" || c.t.server.port != 1 {
		t.Errorf("client = %+v", c.t.server)
	}
	// No server: the ping fails in server selection, a span without a command.
	if err := c.Ping(context.Background(), nil); err == nil {
		t.Error("ping without a server succeeded")
	}
	_ = c.Disconnect(context.Background())
	spans := p.exp.GetSpans()
	if len(spans) != 1 || spans[0].Name != "ping admin" || spans[0].Status.Code != codes.Error {
		t.Fatalf("spans = %+v", spans)
	}
	if a := attrsOf(spans[0]); a["server.port"] != int64(1) || a["db.response.status_code"] != nil {
		t.Errorf("attributes = %v", a)
	}
	if calls != 0 {
		t.Errorf("no command was sent, the user's monitor saw %d", calls)
	}
}

// Review finding (2026-12-10): the helper's monitor option sets Monitor only,
// so an application's SetHTTPClient survives the merge, and its monitor is
// chained behind the helper's.
func TestClientOptionsKeepHTTPClientAndChainMonitor(t *testing.T) {
	custom := &http.Client{}
	calls := 0
	user := &event.CommandMonitor{Started: func(context.Context, *event.CommandStartedEvent) { calls++ }}
	cfg := newConfig([]Option{WithClientOptions(options.Client().SetHTTPClient(custom).SetMonitor(user))})
	merged := options.MergeClientOptions(clientOptions("mongodb://db.example.com", cfg)...)
	if merged.HTTPClient != custom {
		t.Error("the application's HTTPClient was replaced")
	}
	if merged.Monitor == nil || merged.Monitor == user {
		t.Fatal("the helper's monitor is not the client's")
	}
	merged.Monitor.Started(context.Background(), &event.CommandStartedEvent{CommandName: "ping"})
	if calls != 1 {
		t.Errorf("the application's monitor saw %d events, want 1", calls)
	}
	plain := options.MergeClientOptions(clientOptions("mongodb://db.example.com", newConfig(nil))...)
	if plain.HTTPClient == nil || plain.Monitor == nil {
		t.Error("without application options: the default HTTPClient and the helper's monitor")
	}
}

func TestSpanNameAndKeys(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	for _, tt := range []struct {
		server serverEndpoint
		spec   opSpec
		want   string
	}{
		{serverEndpoint{"h", 0}, opSpec{name: "find", db: "d", coll: "c"}, "find c"},
		{serverEndpoint{"h", 0}, opSpec{name: "ping", db: "admin"}, "ping admin"},
		{serverEndpoint{"h", 27018}, opSpec{name: "ping"}, "ping h:27018"},
		{serverEndpoint{"h", 0}, opSpec{name: "ping"}, "ping h"},
		{serverEndpoint{}, opSpec{name: "ping"}, "ping"},
		{serverEndpoint{}, opSpec{}, "mongodb"},
	} {
		if got := p.telemetry(tt.server).spanName(tt.spec); got != tt.want {
			t.Errorf("spanName(%+v, %+v) = %q, want %q", tt.server, tt.spec, got, tt.want)
		}
	}
	tel := p.telemetry(serverEndpoint{"h", 27018})
	var noCtx context.Context // a nil context is handled
	_, op := tel.startOp(noCtx, opSpec{name: "bulkWrite", db: "d", coll: "c", batch: 3})
	op.setCursorID(0)
	op.setCursorID(42)
	op.end(nil)
	a := attrsOf(p.exp.GetSpans()[0])
	want := map[string]any{"db.system.name": "mongodb", "db.system": "mongodb", "db.namespace": "d", "db.collection.name": "c",
		"db.operation.name": "bulkWrite", "db.operation.batch.size": int64(3), "server.address": "h", "server.port": int64(27018),
		"db.mongodb.cursor_id": int64(42)}
	if fmt.Sprint(a) != fmt.Sprint(want) {
		t.Errorf("attributes = %v, want %v", a, want)
	}
	if s := p.exp.GetSpans()[0]; s.SpanKind != trace.SpanKindClient || s.InstrumentationScope.Name != ScopeName ||
		s.InstrumentationScope.Version != Version || !strings.HasSuffix(s.InstrumentationScope.SchemaURL, "/1.45.0") {
		t.Errorf("kind %v scope %+v", s.SpanKind, s.InstrumentationScope)
	}
}

// The contract rule "Database semconv opt-in" for the legacy db.system key.
func TestLegacyKey(t *testing.T) {
	for value, want := range map[string]bool{"": true, "database": false, " Database , http": false, "database,database/dup": true, "http": true} {
		t.Setenv(envSemconvOptIn, value)
		if got := legacyKeysEnabled(); got != want {
			t.Errorf("%q: legacy = %v, want %v", value, got, want)
		}
	}
}

func TestClassifyAndCodes(t *testing.T) {
	for err, want := range map[error]outcome{
		nil:                  outcomeSuccess,
		mongo.ErrNoDocuments: outcomeSuccess,
		fmt.Errorf("x: %w", mongo.ErrNoDocuments):            outcomeSuccess,
		fmt.Errorf("x: %w", context.Canceled):                outcomeCancelled,
		errors.Join(context.Canceled, context.Canceled):      outcomeCancelled,
		errors.Join(context.Canceled, errors.New("network")): outcomeFailure,
		context.DeadlineExceeded:                             outcomeFailure,
		errors.New("network"):                                outcomeFailure,
	} {
		if got := classify(err); got != want {
			t.Errorf("classify(%v) = %v, want %v", err, got, want)
		}
	}
	we := func(i, code int) mongo.BulkWriteError {
		return mongo.BulkWriteError{WriteError: mongo.WriteError{Index: i, Code: code}}
	}
	for _, tt := range []struct {
		err  error
		code string
	}{
		{mongo.CommandError{Code: 2}, "2"},
		{mongo.CommandError{Code: 0}, ""},
		{mongo.WriteException{WriteErrors: mongo.WriteErrors{{Code: 11000}}}, "11000"},
		{mongo.BulkWriteException{WriteErrors: []mongo.BulkWriteError{we(2, 11000), we(0, 121), we(1, 0)}}, "121"},
		{mongo.BulkWriteException{WriteConcernError: &mongo.WriteConcernError{Code: 64}}, "64"},
		{mongo.BulkWriteException{WriteErrors: []mongo.BulkWriteError{we(0, 0)}}, ""},
		{mongo.ClientBulkWriteException{WriteErrors: map[int]mongo.WriteError{3: {Code: 11000}, 1: {Code: 121}}}, "121"},
		{mongo.ClientBulkWriteException{WriteConcernErrors: []mongo.WriteConcernError{{Code: 0}, {Code: 91}}}, "91"},
		{mongo.ClientBulkWriteException{WriteError: &mongo.WriteError{Code: 8}}, "8"},
		{mongo.ClientBulkWriteException{}, ""},
		{fmt.Errorf("wrapped: %w", mongo.CommandError{Code: 50}), "50"},
		{errors.New("plain"), ""},
	} {
		code, ok := serverCode(tt.err)
		if code != tt.code || ok != (tt.code != "") {
			t.Errorf("serverCode(%#v) = %q %v, want %q", tt.err, code, ok, tt.code)
		}
		attrs := failureAttributes(tt.err)
		if tt.code != "" && (len(attrs) != 2 || attrs[0].Value.AsString() != tt.code || attrs[1].Value.AsString() != tt.code) {
			t.Errorf("failureAttributes(%v) = %v", tt.err, attrs)
		}
		if tt.code == "" && (len(attrs) != 1 || attrs[0].Key != keyErrorType || attrs[0].Value.AsString() == "") {
			t.Errorf("failureAttributes(%v) = %v", tt.err, attrs)
		}
	}
}

func TestErrorTypeFallbacks(t *testing.T) {
	prev := exclog.TypeOf
	t.Cleanup(func() { exclog.TypeOf = prev })
	exclog.TypeOf = nil
	if got := errorType(errors.New("x")); got != "*errors.errorString" {
		t.Errorf("without the core: %q", got)
	}
	exclog.TypeOf = func(error) string { return "" }
	if got := errorType(errors.New("x")); got != errorTypeOther {
		t.Errorf("empty type: %q", got)
	}
	exclog.TypeOf = func(error) string { panic("boom") }
	if got := errorType(errors.New("x")); got != errorTypeOther {
		t.Errorf("panicking type: %q", got)
	}
	exclog.TypeOf = prev
	// mongo.CommandError holds slices: not comparable, so errors.As, not ==.
	s := sensitiveError{err: mongo.CommandError{Code: 2}}
	var ce mongo.CommandError
	if s.Error() != "" || !errors.As(s, &ce) || ce.Code != 2 || s.ErrorType() != errorType(s.err) {
		t.Errorf("sensitiveError = %q %q", s.Error(), s.ErrorType())
	}
	if recordMessage(errors.New("text")) != "text" || recordMessage(recordError(errors.New("t"), true)) != "" {
		t.Error("recordMessage")
	}
	plain := errors.New("plain")
	rec := recordError(plain, false)
	if !errors.Is(rec, plain) || rec.Error() != "plain" || recordMessage(rec) != "plain" {
		t.Errorf("recordError must keep a non-sensitive error's chain and text: %v", rec)
	}
	if typed, ok := rec.(interface{ ErrorType() string }); !ok || typed.ErrorType() != errorType(plain) {
		t.Error("recordError must give the record and the exception event the span's error.type")
	}
}

// TestFailureCause: semconv v1.45 db/mongodb.md note [5] (design MG-D5,
// corrected 2026-12-11): a client-side failure, which the driver wraps in a
// code-less mongo.CommandError around driver.Error, reports its cause. The
// test builds the driver's own error values (x/mongo/driver and its topology
// package, test-only imports); the package itself does not import them.
func TestFailureCause(t *testing.T) {
	prev := exclog.TypeOf
	t.Cleanup(func() { exclog.TypeOf = prev })
	exclog.TypeOf = nil // %T: the test does not depend on the core's D15 rule
	// What the driver returns when the caller's deadline ends a read
	// (topology transformNetworkError, connection.ReadWireMessage, mongo.wrapErrors).
	deadline := mongo.CommandError{Wrapped: driver.Error{Message: "incomplete read", Wrapped: topology.ConnectionError{
		ConnectionID: "c1",
		Wrapped:      fmt.Errorf("%w: client timed out waiting for server response: read tcp: i/o timeout", context.DeadlineExceeded),
	}}}
	closed := mongo.CommandError{Wrapped: driver.Error{Message: "closed", Wrapped: topology.ConnectionError{ConnectionID: "c1", Wrapped: io.EOF}}}
	for _, tt := range []struct {
		name string
		err  error
		want string
	}{
		{"client deadline", deadline, "context.deadlineExceededError"},
		{"deadline in server selection", topology.ServerSelectionError{Wrapped: context.DeadlineExceeded}, "context.deadlineExceededError"},
		{"closed connection", closed, "topology.ConnectionError"},
		{"server code", mongo.CommandError{Code: 2, Wrapped: driver.Error{Code: 2}}, "mongo.CommandError"},
		{"code-less server error", mongo.CommandError{Wrapped: driver.Error{Message: "x"}}, "mongo.CommandError"},
		{"code-less, nothing wrapped", mongo.CommandError{}, "mongo.CommandError"},
		{"plain", errors.New("plain"), "*errors.errorString"},
		{"caller's own wrapper", fmt.Errorf("op: %w", closed), "*fmt.wrapError"},
	} {
		if got := errorType(tt.err); got != tt.want {
			t.Errorf("%s: errorType = %q, want %q", tt.name, got, tt.want)
		}
	}
	attrs := failureAttributes(deadline)
	if len(attrs) != 1 || attrs[0].Key != keyErrorType || attrs[0].Value.AsString() != "context.deadlineExceededError" {
		t.Errorf("failureAttributes(deadline) = %v, want error.type only, the cause", attrs)
	}
	for _, sensitive := range []bool{false, true} {
		typed, ok := recordError(deadline, sensitive).(interface{ ErrorType() string })
		if !ok || typed.ErrorType() != "context.deadlineExceededError" {
			t.Errorf("recordError(deadline, %v): the record and event type must be the cause", sensitive)
		}
	}
}

func TestCommandSpecAndBulkNames(t *testing.T) {
	raw, _ := bson.Marshal(bson.D{{Key: "ping", Value: 1}})
	for _, tt := range []struct {
		cmd       any
		name      string
		sensitive bool
		from      bool
	}{
		{bson.D{{Key: "createUser", Value: "u"}, {Key: "pwd", Value: "p"}}, "createUser", true, false},
		{bson.D{{Key: "saslStart", Value: 1}}, "saslStart", true, false},
		{bson.D{{Key: "hello", Value: 1}, {Key: "speculativeAuthenticate", Value: bson.D{}}}, "hello", true, false},
		{bson.D{{Key: "isMaster", Value: 1}}, "isMaster", false, false},
		{bson.Raw(raw), "ping", false, false},
		{bson.D{}, "runCommand", false, true},
		{nil, "runCommand", false, true},
		{make(chan int), "runCommand", false, true},
	} {
		got := commandSpec("db", tt.cmd)
		if got.name != tt.name || got.sensitive != tt.sensitive || got.fromCommand != tt.from || got.db != "db" {
			t.Errorf("commandSpec(%v) = %+v", tt.cmd, got)
		}
	}
	ins := mongo.NewInsertOneModel()
	up1, upN, rep := mongo.NewUpdateOneModel(), mongo.NewUpdateManyModel(), mongo.NewReplaceOneModel()
	del1, delN := mongo.NewDeleteOneModel(), mongo.NewDeleteManyModel()
	for _, tt := range []struct {
		models []mongo.WriteModel
		want   string
	}{
		{[]mongo.WriteModel{ins, ins}, "insert"},
		{[]mongo.WriteModel{up1, up1}, "update"},
		{[]mongo.WriteModel{rep, rep}, "update"},
		{[]mongo.WriteModel{upN}, "update"},
		{[]mongo.WriteModel{del1, del1}, "delete"},
		{[]mongo.WriteModel{delN}, "delete"},
		{[]mongo.WriteModel{up1, upN}, "bulkWrite"},
		{[]mongo.WriteModel{up1, rep}, "bulkWrite"},
		{[]mongo.WriteModel{ins, up1, ins}, "bulkWrite"},
		{[]mongo.WriteModel{nil}, "bulkWrite"},
		{nil, "bulkWrite"},
	} {
		if got := bulkOperationName(tt.models); got != tt.want {
			t.Errorf("bulkOperationName(%T...) = %q, want %q", tt.models, got, tt.want)
		}
	}
}

// ── synthetic driver events ──────────────────────────────────────────────

func startedEvt(name string, cmd bson.D, conn string) *event.CommandStartedEvent {
	raw, _ := bson.Marshal(cmd)
	return &event.CommandStartedEvent{CommandName: name, DatabaseName: "d", Command: bson.Raw(raw), ConnectionID: conn}
}

func failedEvt(name string, err error, conn string) *event.CommandFailedEvent {
	return &event.CommandFailedEvent{CommandFinishedEvent: event.CommandFinishedEvent{CommandName: name, ConnectionID: conn}, Failure: err}
}

func succeededEvt(name string, reply bson.D) *event.CommandSucceededEvent {
	raw, _ := bson.Marshal(reply)
	return &event.CommandSucceededEvent{CommandFinishedEvent: event.CommandFinishedEvent{CommandName: name}, Reply: bson.Raw(raw)}
}

// MG2 / owner Q16: a failed attempt followed by its retry is one span event
// with error.type, the code and that attempt's peer; the final attempt's
// server is in network.peer.*; the recovered call is not ERROR.
func TestOperationRetryAttemptEvent(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "rs.example.com"})
	m := newMonitor(nil)
	ctx, op := tel.startOp(context.Background(), opSpec{name: "find", db: "d", coll: "c"})
	m.Started(ctx, startedEvt("find", bson.D{{Key: "find", Value: "c"}}, "10.0.0.2:27018[-4]"))
	m.Failed(ctx, failedEvt("find", mongo.CommandError{Code: 6, Message: "host unreachable"}, "10.0.0.2:27018[-4]"))
	m.Started(ctx, startedEvt("find", bson.D{{Key: "find", Value: "c"}}, "10.0.0.1:27017[-9]"))
	m.Succeeded(ctx, succeededEvt("find", bson.D{{Key: "ok", Value: 1}}))
	op.end(nil)
	s := p.exp.GetSpans()[0]
	if s.Status.Code != codes.Unset || len(s.Events) != 1 || s.Events[0].Name != attemptEventName {
		t.Fatalf("status %v events %+v", s.Status, s.Events)
	}
	ev := map[string]any{}
	for _, kv := range s.Events[0].Attributes {
		ev[string(kv.Key)] = kv.Value.AsInterface()
	}
	if ev["error.type"] != "6" || ev["db.response.status_code"] != "6" || ev["network.peer.address"] != "10.0.0.2" ||
		ev["network.peer.port"] != int64(27018) || len(ev) != 4 {
		t.Errorf("attempt event = %v", ev)
	}
	if a := attrsOf(s); a["network.peer.address"] != "10.0.0.1" || a["network.peer.port"] != int64(27017) || a["error.type"] != nil {
		t.Errorf("span attributes = %v", a)
	}
}

// In a bulk a command after a failed one is a retry only with the same
// txnNumber, both present (design MG-D2 r4.4); otherwise the next batch.
func TestBulkRetryNeedsTheSameTxnNumber(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	m := newMonitor(nil)
	ctx, op := tel.startOp(context.Background(), opSpec{name: "insert", db: "d", coll: "c", bulk: true})
	txn := func(n int64) bson.D { return bson.D{{Key: "insert", Value: "c"}, {Key: "txnNumber", Value: n}} }
	fail := mongo.CommandError{Code: 91}
	m.Started(ctx, startedEvt("insert", txn(1), "h:27017[-1]"))
	m.Failed(ctx, failedEvt("insert", fail, "h:27017[-1]"))
	m.Started(ctx, startedEvt("insert", txn(2), "h:27017[-1]")) // next batch
	m.Failed(ctx, failedEvt("insert", fail, "h:27017[-1]"))
	m.Started(ctx, startedEvt("insert", txn(2), "h:27017[-2]")) // retry
	m.Failed(ctx, failedEvt("insert", fail, "h:27017[-2]"))
	m.Started(ctx, startedEvt("insert", bson.D{{Key: "insert", Value: "c"}}, "h:27017[-2]")) // no number
	m.Failed(ctx, failedEvt("insert", fail, "h:27017[-2]"))
	m.Started(ctx, startedEvt("insert", bson.D{{Key: "insert", Value: "c"}}, "h:27017[-2]")) // two absent: not equal
	op.end(nil)
	if n := len(p.exp.GetSpans()[0].Events); n != 1 {
		t.Errorf("attempt events = %d, want 1", n)
	}
}

func captureRecords(t *testing.T, f func()) []map[string]any {
	t.Helper()
	stop, err := captureStdout()
	if err != nil {
		t.Fatal(err)
	}
	f()
	var out []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(stop()), "\n") {
		var r map[string]any
		if json.Unmarshal([]byte(line), &r) == nil && r["logger"] == ScopeName {
			out = append(out, r)
		}
	}
	return out
}

// MG4 / MG5 / MG6: a server-coded failure — ERROR without description, the
// code twice, a type-only exception event, one record under the package scope
// in the span's context, a metric point with the codes and the operation
// span's exemplar.
func TestFailureSpanRecordAndMetric(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	var sc trace.SpanContext
	recs := captureRecords(t, func() {
		ctx, parent := p.tp.Tracer("app").Start(context.Background(), "parent")
		_, op := tel.startOp(ctx, opSpec{name: "find", db: "d", coll: "c"})
		sc = op.spanContext()
		op.end(mongo.CommandError{Code: 2, Message: "bad value 'secret'"})
		parent.End()
	})
	var s tracetest.SpanStub
	for _, x := range p.exp.GetSpans() {
		if x.Name == "find c" {
			s = x
		}
	}
	a := attrsOf(s)
	if s.Status.Code != codes.Error || s.Status.Description != "" || a["db.response.status_code"] != "2" || a["error.type"] != "2" {
		t.Errorf("status %+v attributes %v", s.Status, a)
	}
	if len(s.Events) != 1 || s.Events[0].Name != "exception" || len(s.Events[0].Attributes) != 1 {
		t.Errorf("events = %+v", s.Events)
	}
	if len(recs) != 1 {
		t.Fatalf("records = %v", recs)
	}
	r := recs[0]
	if !strings.Contains(fmt.Sprint(r["msg"]), "bad value") || r["level"] != "ERROR" || r["db.system.name"] != "mongodb" ||
		r["error.type"] != "2" || r["db.response.status_code"] != "2" || r["span_id"] != sc.SpanID().String() {
		t.Errorf("record = %v", r)
	}
	pts := p.points(t)
	if len(pts) != 1 || pts[0].Count != 1 {
		t.Fatalf("points = %+v", pts)
	}
	got := map[string]string{}
	for _, kv := range pts[0].Attributes.ToSlice() {
		got[string(kv.Key)] = kv.Value.Emit()
	}
	if got["error.type"] != "2" || got["db.response.status_code"] != "2" || got["db.collection.name"] != "c" ||
		got["server.address"] != "h" || got["db.system"] != "" || got["network.peer.address"] != "" {
		t.Errorf("point attributes = %v", got)
	}
	sid := sc.SpanID() // an array: slice an addressable copy
	if ex := pts[0].Exemplars; len(ex) != 1 || !bytes.Equal(ex[0].SpanID, sid[:]) {
		t.Errorf("exemplar = %+v, want the operation span %s", ex, sc.SpanID())
	}
}

// MG3 / MG5: a sensitive command's record has no message; the codes stay.
func TestSensitiveFailureRecordsNoText(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	recs := captureRecords(t, func() {
		_, op := tel.startOp(context.Background(), commandSpec("d", bson.D{{Key: "createUser", Value: "u"}, {Key: "pwd", Value: "x"}}))
		op.end(mongo.CommandError{Code: 2, Message: "pwd 'x' rejected"})
	})
	if len(recs) != 1 || recs[0]["msg"] != "" || recs[0]["exception.message"] != "" || recs[0]["error.type"] != "2" {
		t.Errorf("records = %v", recs)
	}
	if a := attrsOf(p.exp.GetSpans()[0]); a["db.response.status_code"] != "2" || p.exp.GetSpans()[0].Name != "createUser d" {
		t.Errorf("span = %v", a)
	}
}

// MG4: cancellation and an empty result are not failures; a client error
// gets the D15 type and no code; unsampled calls still record.
func TestOutcomes(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	recs := captureRecords(t, func() {
		for _, err := range []error{fmt.Errorf("op: %w", context.Canceled), mongo.ErrNoDocuments, errors.New("connection reset")} {
			_, op := tel.startOp(context.Background(), opSpec{name: "find", db: "d", coll: "c"})
			op.end(err)
			op.end(err) // a second end does nothing
		}
	})
	spans := p.exp.GetSpans()
	if len(spans) != 3 {
		t.Fatalf("spans = %d", len(spans))
	}
	for i, want := range []codes.Code{codes.Unset, codes.Unset, codes.Error} {
		if spans[i].Status.Code != want {
			t.Errorf("span %d status %v, want %v", i, spans[i].Status.Code, want)
		}
	}
	if a := attrsOf(spans[2]); a["db.response.status_code"] != nil || !strings.HasPrefix(fmt.Sprint(a["error.type"]), "*errors.") {
		t.Errorf("client error attributes = %v", a)
	}
	if len(recs) != 1 {
		t.Errorf("records = %v, want only the client error's", recs)
	}
	pts := p.points(t)
	total := uint64(0)
	for _, pt := range pts {
		total += pt.Count
	}
	if total != 3 {
		t.Errorf("points = %d, want 3", total)
	}

	// Unsampled: no span, the record and the point without an exemplar.
	q := newTestProviders(t, sdktrace.NeverSample())
	qtel := q.telemetry(serverEndpoint{address: "h"}, WithoutMetricTarget())
	recs = captureRecords(t, func() {
		_, op := qtel.startOp(context.Background(), opSpec{name: "find", db: "d", coll: "c"})
		op.end(mongo.CommandError{Code: 2})
	})
	qp := q.points(t)
	if len(q.exp.GetSpans()) != 0 || len(recs) != 1 || len(qp) != 1 || len(qp[0].Exemplars) != 0 {
		t.Fatalf("unsampled: spans %d records %d points %+v", len(q.exp.GetSpans()), len(recs), qp)
	}
	for _, kv := range qp[0].Attributes.ToSlice() {
		if kv.Key == keyDBNamespace || kv.Key == keyDBCollection {
			t.Errorf("WithoutMetricTarget kept %s", kv.Key)
		}
	}
}

// A runCommand whose document could not be read takes its name from the
// first command started.
func TestOperationNamedByFirstCommand(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	m := newMonitor(nil)
	ctx, op := tel.startOp(context.Background(), commandSpec("d", make(chan int)))
	m.Started(ctx, startedEvt("ping", bson.D{{Key: "ping", Value: 1}}, "h:27017[-1]"))
	m.Started(ctx, startedEvt("other", bson.D{{Key: "other", Value: 1}}, "h:27017[-1]"))
	op.end(nil)
	m.Started(ctx, startedEvt("late", nil, "")) // after the end: ignored
	m.Failed(ctx, failedEvt("late", errors.New("x"), ""))
	s := p.exp.GetSpans()[0]
	if s.Name != "ping d" || attrsOf(s)["db.operation.name"] != "ping" {
		t.Errorf("span %q %v", s.Name, attrsOf(s))
	}
	if got := p.points(t)[0].Attributes; !got.HasValue(keyDBOperation) {
		t.Errorf("point attributes %v", got.ToSlice())
	}
}

// The monitor writes only onto the helper call's state, ignores cleanup
// commands, chains the application's monitor and contains panics.
func TestMonitorChainAndGuards(t *testing.T) {
	var seen []string
	next := &event.CommandMonitor{
		Started:   func(_ context.Context, e *event.CommandStartedEvent) { seen = append(seen, "started") },
		Succeeded: func(_ context.Context, e *event.CommandSucceededEvent) { seen = append(seen, "succeeded") },
		Failed:    func(_ context.Context, e *event.CommandFailedEvent) { seen = append(seen, "failed") },
	}
	m := newMonitor(next)
	ctx := context.Background()
	m.Started(ctx, startedEvt("find", nil, ""))
	m.Succeeded(ctx, succeededEvt("find", nil))
	m.Failed(ctx, failedEvt("find", errors.New("x"), ""))
	m.Started(ctx, nil)
	m.Succeeded(ctx, nil)
	m.Failed(ctx, nil)
	if strings.Join(seen, ",") != "started,succeeded,failed,started,succeeded,failed" {
		t.Errorf("next monitor saw %v", seen)
	}
	if stateFor(nil, "find") != nil || stateFor(withState(ctx, panicState{}), "killCursors") != nil ||
		stateFor(withState(ctx, panicState{}), "endSessions") != nil || stateFor(withState(nil, panicState{}), "find") == nil {
		t.Error("stateFor")
	}
	var buf bytes.Buffer
	prev := diagLogger
	diagLogger = slog.New(slog.NewTextHandler(&buf, nil))
	t.Cleanup(func() { diagLogger = prev })
	pctx := withState(ctx, panicState{})
	bare := newMonitor(nil)
	bare.Started(pctx, startedEvt("find", nil, ""))
	bare.Succeeded(pctx, succeededEvt("find", nil))
	bare.Failed(pctx, failedEvt("find", errors.New("x"), ""))
	bare.Started(pctx, startedEvt("find", nil, "")) // reported once per site
	if n := strings.Count(buf.String(), "contained a failure"); n != 3 {
		t.Errorf("diagnostics = %q, want one line per site", buf.String())
	}
}

type panicState struct{}

func (panicState) started(context.Context, *event.CommandStartedEvent)     { panic("started") }
func (panicState) succeeded(context.Context, *event.CommandSucceededEvent) { panic("succeeded") }
func (panicState) failed(context.Context, *event.CommandFailedEvent)       { panic("failed") }

func TestPeerAndFields(t *testing.T) {
	for id, want := range map[string]string{
		"10.0.0.1:27017[-3]": "10.0.0.1 27017", "[::1]:27019[-1]": "::1 27019", "h:x": "h", "nohost": "", ":1[-1]": "",
	} {
		var parts []string
		for _, kv := range peerOf(id) {
			parts = append(parts, kv.Value.Emit())
		}
		if got := strings.Join(parts, " "); got != want {
			t.Errorf("peerOf(%q) = %q, want %q", id, got, want)
		}
	}
	doc, _ := bson.Marshal(bson.D{{Key: "txnNumber", Value: int64(7)}, {Key: "cursor", Value: bson.D{{Key: "id", Value: int64(9)}}}})
	if n, ok := txnNumber(doc); n != 7 || !ok {
		t.Errorf("txnNumber = %d %v", n, ok)
	}
	if _, ok := txnNumber(nil); ok {
		t.Error("txnNumber of nothing")
	}
	empty, _ := bson.Marshal(bson.D{})
	if _, ok := txnNumber(empty); ok {
		t.Error("txnNumber of an empty document")
	}
	if int64Field(doc, "cursor", "id") != 9 || int64Field(nil, "x") != 0 || int64Field(doc, "missing") != 0 {
		t.Error("int64Field")
	}
}

// ── iterations (cursors, change streams, transactions) ───────────────────

func spanByIndex(t *testing.T, p *testProviders) []tracetest.SpanStub {
	t.Helper()
	spans := p.exp.GetSpans()
	// Exported at end; order by start for the assertions.
	for i := 1; i < len(spans); i++ {
		for j := i; j > 0 && spans[j].StartTime.Before(spans[j-1].StartTime); j-- {
			spans[j], spans[j-1] = spans[j-1], spans[j]
		}
	}
	return spans
}

// MG2 / MG-D3: each getMore is a span backdated to the call, with the cursor
// id and a link to the cursor-creating span; a resume ends the failed getMore
// with its error and later getMores link to the resume aggregate.
func TestStreamIterationResume(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	m := newMonitor(nil)
	ctx, parent := p.tp.Tracer("app").Start(context.Background(), "parent")
	_, creator := p.tp.Tracer("app").Start(ctx, "creator")
	creator.End()
	link := newLinkTarget(creator.SpanContext())
	it := tel.newIteration(iterStream, opSpec{db: "d", coll: "c"}, link)
	ictx := withState(ctx, it)
	time.Sleep(2 * time.Millisecond)
	gm := bson.D{{Key: "getMore", Value: int64(5)}, {Key: "collection", Value: "c"}}
	m.Started(ictx, startedEvt("getMore", gm, "h:27017[-1]"))
	m.Failed(ictx, failedEvt("getMore", mongo.CommandError{Code: 43}, "h:27017[-1]"))
	m.Started(ictx, startedEvt("killCursors", nil, "h:27017[-1]"))
	m.Started(ictx, startedEvt("aggregate", bson.D{{Key: "aggregate", Value: "c"}}, "h:27017[-2]"))
	m.Succeeded(ictx, succeededEvt("aggregate", bson.D{{Key: "cursor", Value: bson.D{{Key: "id", Value: int64(77)}}}}))
	m.Started(ictx, startedEvt("find", nil, "h:27017[-2]")) // not an iteration command: ignored
	m.Started(ictx, startedEvt("getMore", bson.D{{Key: "getMore", Value: int64(77)}}, "h:27017[-2]"))
	m.Succeeded(ictx, succeededEvt("getMore", nil))
	m.Succeeded(ictx, succeededEvt("getMore", nil)) // nothing open: ignored
	m.Failed(ictx, failedEvt("getMore", errors.New("x"), ""))
	it.finish(ctx, nil, true, "getMore")
	it.finish(ctx, errors.New("again"), true, "getMore") // done: nothing
	m.Started(ictx, startedEvt("getMore", gm, ""))       // done: nothing
	parent.End()
	var db []tracetest.SpanStub
	var creatorID trace.SpanID
	for _, s := range spanByIndex(t, p) {
		switch {
		case s.InstrumentationScope.Name == ScopeName:
			db = append(db, s)
		case s.Name == "creator":
			creatorID = s.SpanContext.SpanID()
		}
	}
	if len(db) != 3 || db[0].Name != "getMore c" || db[1].Name != "aggregate c" || db[2].Name != "getMore c" {
		t.Fatalf("spans = %v", db)
	}
	if db[0].Status.Code != codes.Error || attrsOf(db[0])["db.response.status_code"] != "43" || attrsOf(db[0])["db.mongodb.cursor_id"] != int64(5) {
		t.Errorf("failed getMore %+v %v", db[0].Status, attrsOf(db[0]))
	}
	if len(db[0].Links) != 1 || db[0].Links[0].SpanContext.SpanID() != creatorID {
		t.Errorf("first getMore links %+v", db[0].Links)
	}
	if attrsOf(db[1])["db.mongodb.cursor_id"] != int64(77) || len(db[2].Links) != 1 ||
		db[2].Links[0].SpanContext.SpanID() != db[1].SpanContext.SpanID() || db[2].Status.Code != codes.Unset {
		t.Errorf("resume: %v %+v", attrsOf(db[1]), db[2].Links)
	}
	for _, s := range db {
		if s.Parent.SpanID() != parent.SpanContext().SpanID() {
			t.Errorf("%s parent = %s, want the caller's span", s.Name, s.Parent.SpanID())
		}
	}
	if !db[0].StartTime.Before(db[0].EndTime) || db[0].EndTime.After(db[1].StartTime.Add(time.Millisecond)) {
		t.Errorf("failed getMore %v..%v, aggregate from %v", db[0].StartTime, db[0].EndTime, db[1].StartTime)
	}
}

func TestCursorIterationRetryAllAndFallback(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	m := newMonitor(nil)
	ctx := context.Background()
	gm := bson.D{{Key: "getMore", Value: int64(5)}, {Key: "collection", Value: "c"}}

	// A retried getMore: one span, one attempt event.
	it := tel.newIteration(iterCursor, opSpec{db: "d", coll: "c"}, nil)
	ictx := withState(ctx, it)
	m.Started(ictx, startedEvt("getMore", gm, "h:27017[-1]"))
	m.Failed(ictx, failedEvt("getMore", mongo.CommandError{Code: 6}, "h:27017[-1]"))
	m.Started(ictx, startedEvt("getMore", gm, "h:27017[-2]"))
	m.Started(ictx, startedEvt("aggregate", nil, "")) // not a cursor command
	m.Succeeded(ictx, succeededEvt("getMore", nil))
	it.finish(ctx, nil, true, "getMore")

	// All: one span over two getMores, ended by the call's error.
	all := tel.newIteration(iterCursor, opSpec{db: "d", coll: "c"}, nil)
	all.single = true
	actx := withState(ctx, all)
	m.Started(actx, startedEvt("getMore", gm, "h:27017[-1]"))
	m.Succeeded(actx, succeededEvt("getMore", nil))
	m.Started(actx, startedEvt("getMore", gm, "h:27017[-3]"))
	all.finish(ctx, mongo.CommandError{Code: 50}, true, "getMore")

	// A call that needed a batch and failed before any command.
	fb := tel.newIteration(iterCursor, opSpec{db: "d", coll: "c"}, nil)
	fb.finish(ctx, errors.New("checkout"), true, "getMore")
	for _, x := range []struct {
		err    error
		needed bool
	}{{nil, true}, {errors.New("x"), false}, {mongo.ErrNoDocuments, true}, {fmt.Errorf("next: %w", context.Canceled), true}} {
		var noCtx context.Context
		tel.newIteration(iterCursor, opSpec{db: "d", coll: "c"}, nil).finish(noCtx, x.err, x.needed, "getMore")
	}
	spans := spanByIndex(t, p)
	if len(spans) != 3 {
		t.Fatalf("spans = %d, want 3", len(spans))
	}
	if spans[0].Status.Code != codes.Unset || len(spans[0].Events) != 1 || attrsOf(spans[0])["network.peer.address"] != "h" {
		t.Errorf("retried getMore = %+v %v", spans[0].Status, spans[0].Events)
	}
	if spans[1].Status.Code != codes.Error || attrsOf(spans[1])["error.type"] != "50" {
		t.Errorf("All span = %+v %v", spans[1].Status, attrsOf(spans[1]))
	}
	if spans[2].Name != "getMore c" || spans[2].Status.Code != codes.Error {
		t.Errorf("fallback span = %q %+v", spans[2].Name, spans[2].Status)
	}
}

// Transactions: an abort error is swallowed (Unset), a commit error is the
// call's; a commit retried is one span.
func TestTransactionIteration(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	m := newMonitor(nil)
	ctx := context.Background()
	recs := captureRecords(t, func() {
		ab := tel.newIteration(iterTxn, opSpec{db: "admin"}, nil)
		actx := withState(ctx, ab)
		m.Started(actx, startedEvt("abortTransaction", nil, "h:27017[-1]"))
		m.Failed(actx, failedEvt("abortTransaction", mongo.CommandError{Code: 251}, "h:27017[-1]"))
		ab.finish(ctx, nil, true, "abortTransaction")

		cm := tel.newIteration(iterTxn, opSpec{db: "admin"}, nil)
		cm.backdate = false
		cctx := withState(ctx, cm)
		m.Started(cctx, startedEvt("getMore", nil, "")) // not a transaction command
		m.Started(cctx, startedEvt("abortTransaction", nil, "h:27017[-1]"))
		m.Failed(cctx, failedEvt("abortTransaction", mongo.CommandError{Code: 251}, "h:27017[-1]"))
		m.Started(cctx, startedEvt("commitTransaction", nil, "h:27017[-1]"))
		m.Failed(cctx, failedEvt("commitTransaction", mongo.CommandError{Code: 50}, "h:27017[-1]"))
		m.Started(cctx, startedEvt("commitTransaction", nil, "h:27017[-1]"))
		m.Failed(cctx, failedEvt("commitTransaction", mongo.CommandError{Code: 50}, "h:27017[-1]"))
		cm.finish(ctx, mongo.CommandError{Code: 50}, false, "commitTransaction")

		open := tel.newIteration(iterTxn, opSpec{db: "admin"}, nil)
		octx := withState(ctx, open)
		m.Started(octx, startedEvt("commitTransaction", nil, ""))
		m.Started(octx, startedEvt("abortTransaction", nil, "")) // no outcome yet: the commit ends
		open.finish(ctx, nil, true, "commitTransaction")
	})
	spans := spanByIndex(t, p)
	if len(spans) != 5 {
		t.Fatalf("spans = %d", len(spans))
	}
	want := []struct {
		name   string
		code   codes.Code
		events int
	}{
		{"abortTransaction admin", codes.Unset, 0},
		{"abortTransaction admin", codes.Unset, 0},
		{"commitTransaction admin", codes.Error, 1},
		{"commitTransaction admin", codes.Unset, 0},
		{"abortTransaction admin", codes.Unset, 0},
	}
	for i, w := range want {
		if spans[i].Name != w.name || spans[i].Status.Code != w.code || len(spans[i].Events) < w.events {
			t.Errorf("span %d = %q %v %d events, want %+v", i, spans[i].Name, spans[i].Status.Code, len(spans[i].Events), w)
		}
	}
	if len(recs) != 1 || recs[0]["error.type"] != "50" {
		t.Errorf("records = %v, want only the commit's", recs)
	}
}

func TestLinkTargetNil(t *testing.T) {
	var l *linkTarget
	l.set(trace.SpanContext{})
	if l.get().IsValid() {
		t.Error("a nil link target has no span")
	}
}

func TestWarnContainedOnce(t *testing.T) {
	var buf bytes.Buffer
	prev := diagLogger
	diagLogger = slog.New(slog.NewTextHandler(&buf, nil))
	t.Cleanup(func() { diagLogger = prev })
	warnContained("unit-site", errors.New("a"))
	warnContained("unit-site", errors.New("b"))
	if n := strings.Count(buf.String(), "unit-site"); n != 1 || strings.Contains(buf.String(), "a\"") {
		t.Errorf("diagnostics = %q", buf.String())
	}
}

// Review finding (2026-12-10): an abort that fails inside WithTransaction is
// ended by finish with the callback's error; it must stay Unset, no record.
func TestAbortSpanIgnoresTheCallbackError(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	m := newMonitor(nil)
	ctx := context.Background()
	recs := captureRecords(t, func() {
		it := tel.newIteration(iterTxn, opSpec{db: "admin"}, nil)
		it.backdate = false
		ictx := withState(ctx, it)
		m.Started(ictx, startedEvt("abortTransaction", nil, "h:27017[-1]"))
		m.Failed(ictx, failedEvt("abortTransaction", mongo.CommandError{Code: 91}, "h:27017[-1]"))
		it.finish(ctx, errors.New("application error"), false, "commitTransaction")
	})
	spans := p.exp.GetSpans()
	if len(spans) != 1 || spans[0].Name != "abortTransaction admin" || spans[0].Status.Code != codes.Unset {
		t.Fatalf("spans = %+v", spans)
	}
	if len(recs) != 0 {
		t.Errorf("records = %v, want none", recs)
	}
}

// Design MG-D3: a getMore after a failed one is a retry only on the same
// cursor; on another cursor the failed span ends with its error.
func TestGetMoreRetryNeedsTheSameCursor(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	m := newMonitor(nil)
	ctx := context.Background()
	it := tel.newIteration(iterStream, opSpec{db: "d", coll: "c"}, nil)
	ictx := withState(ctx, it)
	gm := func(id int64) bson.D { return bson.D{{Key: "getMore", Value: id}, {Key: "collection", Value: "c"}} }
	m.Started(ictx, startedEvt("getMore", gm(5), "h:27017[-1]"))
	m.Failed(ictx, failedEvt("getMore", mongo.CommandError{Code: 6}, "h:27017[-1]"))
	m.Started(ictx, startedEvt("getMore", gm(5), "h:27017[-1]")) // retry
	m.Failed(ictx, failedEvt("getMore", mongo.CommandError{Code: 43}, "h:27017[-1]"))
	m.Started(ictx, startedEvt("getMore", gm(6), "h:27017[-1]")) // another cursor
	m.Succeeded(ictx, succeededEvt("getMore", nil))
	it.finish(ctx, nil, true, "getMore")
	spans := spanByIndex(t, p)
	if len(spans) != 2 || len(spans[0].Events) < 1 || spans[0].Status.Code != codes.Error || attrsOf(spans[0])["error.type"] != "43" ||
		spans[1].Status.Code != codes.Unset || attrsOf(spans[1])["db.mongodb.cursor_id"] != int64(6) {
		t.Fatalf("spans = %+v", spans)
	}
}

// Review finding (2026-12-10): a driver panic ends the span (ERROR, a record
// naming the type only) and records the point, then reaches the caller.
func TestDriverPanicEndsTheSpan(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := p.telemetry(serverEndpoint{address: "h"})
	recs := captureRecords(t, func() {
		for _, call := range []func(){
			func() {
				_, _ = run(tel, context.Background(), opSpec{name: "find", db: "d", coll: "c"}, func(context.Context) (int, error) {
					panic("boom")
				})
			},
			func() {
				it := tel.newIteration(iterCursor, opSpec{db: "d", coll: "c"}, nil)
				defer it.finishOnPanic(context.Background(), "getMore")
				panic(errors.New("cursor"))
			},
		} {
			func() {
				defer func() {
					if recover() == nil {
						t.Error("the panic did not reach the caller")
					}
				}()
				call()
			}()
		}
	})
	spans := spanByIndex(t, p)
	if len(spans) != 2 || spans[0].Status.Code != codes.Error || spans[1].Name != "getMore c" || spans[1].Status.Code != codes.Error {
		t.Fatalf("spans = %+v", spans)
	}
	if len(recs) != 2 || strings.Contains(fmt.Sprint(recs[0]["msg"]), "boom") {
		t.Errorf("records = %v (want two, the type only)", recs)
	}
	if n := len(p.points(t)); n == 0 {
		t.Error("no metric point for the panicking call")
	}
}

// The instrument-error branch of newTelemetry: one diagnostics line, no point,
// spans still work.
func TestDurationInstrumentError(t *testing.T) {
	var buf bytes.Buffer
	prev := diagLogger
	diagLogger = slog.New(slog.NewTextHandler(&buf, nil))
	t.Cleanup(func() { diagLogger = prev })
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tel := newTelemetry(serverEndpoint{address: "h"}, newConfig([]Option{WithTracerProvider(p.tp), WithMeterProvider(failingMeterProvider{})}))
	_, op := tel.startOp(context.Background(), opSpec{name: "find", db: "d", coll: "c"})
	op.end(nil)
	if !strings.Contains(buf.String(), operationDurationName) || len(p.exp.GetSpans()) != 1 {
		t.Errorf("diagnostics %q, spans %d", buf.String(), len(p.exp.GetSpans()))
	}
}

type failingMeterProvider struct{ noop.MeterProvider }

func (failingMeterProvider) Meter(string, ...metric.MeterOption) metric.Meter { return failingMeter{} }

type failingMeter struct{ noop.Meter }

func (failingMeter) Float64Histogram(string, ...metric.Float64HistogramOption) (metric.Float64Histogram, error) {
	return nil, errors.New("instrument refused")
}

// marshalCommand contains a panicking MarshalBSON: the runCommand placeholder.
func TestCommandSpecContainsAMarshalPanic(t *testing.T) {
	if got := commandSpec("d", panicDoc{}); got.name != "runCommand" || !got.fromCommand {
		t.Errorf("commandSpec = %+v", got)
	}
}

type panicDoc struct{}

func (panicDoc) MarshalBSON() ([]byte, error) { panic("marshal") }
