package demokit

import (
	"context"
	"errors"
	"fmt"
	"math"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/demo/internal/demotest"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	"go.opentelemetry.io/otel/trace"
)

func TestScenarioAtFollowsTheCycle(t *testing.T) {
	want := map[uint64]string{
		1: ScenarioOK, 2: ScenarioOK, 3: ScenarioBusinessError, 4: ScenarioOK, 5: ScenarioOK,
		6: ScenarioDBError, 7: ScenarioOK, 8: ScenarioOK, 9: ScenarioUnhandled, 10: ScenarioOK,
		11: ScenarioOK, 13: ScenarioBusinessError, 16: ScenarioDBError, 19: ScenarioUnhandled, 0: ScenarioOK,
	}
	for seq, s := range want {
		if got := ScenarioAt(seq); got != s {
			t.Errorf("ScenarioAt(%d) = %q, want %q", seq, got, s)
		}
	}
	// One of each error and seven ok per 10 (DE-D7).
	counts := map[string]int{}
	for seq := uint64(1); seq <= 50; seq++ {
		counts[ScenarioAt(seq)]++
	}
	if counts[ScenarioOK] != 35 || counts[ScenarioBusinessError] != 5 || counts[ScenarioDBError] != 5 || counts[ScenarioUnhandled] != 5 {
		t.Errorf("counts over 50 = %v", counts)
	}
}

func TestValidScenario(t *testing.T) {
	for _, s := range []string{ScenarioOK, ScenarioBusinessError, ScenarioDBError, ScenarioUnhandled} {
		if !ValidScenario(s) {
			t.Errorf("ValidScenario(%q) = false", s)
		}
	}
	for _, s := range []string{"", "OK", "other"} {
		if ValidScenario(s) {
			t.Errorf("ValidScenario(%q) = true", s)
		}
	}
}

func TestOrderFor(t *testing.T) {
	ok := OrderFor(1)
	if ok.Scenario != ScenarioOK || ok.OrderID != "ok-1" || ok.Amount <= 0 || ok.Amount > MaxOrderAmount {
		t.Errorf("OrderFor(1) = %+v", ok)
	}
	if got := OrderFor(501).OrderID; got != "ok-1" {
		t.Errorf("ok ids must wrap at 500: OrderFor(501).OrderID = %q", got)
	}
	rej := OrderFor(3)
	if rej.Scenario != ScenarioBusinessError || rej.Amount <= MaxOrderAmount {
		t.Errorf("business_error must exceed the limit: %+v", rej)
	}
	for _, seq := range []uint64{6, 9} {
		o := OrderFor(seq)
		if o.Amount > MaxOrderAmount || !strings.HasPrefix(o.OrderID, "ord-") {
			t.Errorf("OrderFor(%d) = %+v", seq, o)
		}
	}
	// Customers cycle over three values; no id carries a run token prefix.
	seen := map[string]bool{}
	for seq := uint64(1); seq <= 30; seq++ {
		o := OrderFor(seq)
		seen[o.Customer] = true
		for _, p := range []string{"dup-", "rej-", "unh-"} {
			if strings.HasPrefix(o.OrderID, p) {
				t.Errorf("OrderFor(%d).OrderID = %q carries a run token prefix", seq, o.OrderID)
			}
		}
	}
	if len(seen) != 3 || !seen["cust-a"] || !seen["cust-b"] || !seen["cust-c"] {
		t.Errorf("customers = %v, want 3", seen)
	}
}

func TestNames(t *testing.T) {
	if StreamKey != "demo:go:orders" || QuoteKey("c") != "demo:go:quote:c" || DuplicateID("r1") != "dup-r1" {
		t.Errorf("names: %q %q %q", StreamKey, QuoteKey("c"), DuplicateID("r1"))
	}
}

func TestErrorTypeAndMessages(t *testing.T) {
	driver := errors.New("ERROR: duplicate order dup-r1 (SQLSTATE 23505)")
	cases := []struct {
		err      error
		typ, msg string
	}{
		{&OrderRejectedError{Run: "r1"}, TypeOrderRejected, "amount over limit rej-r1"},
		{&OrderExistsError{ID: "dup-r1", Err: driver}, TypeOrderExists, "order dup-r1 exists"},
		{&DemoUnhandledError{Run: "r1"}, TypeDemoUnhandled, "boom unh-r1"},
		{fmt.Errorf("wrapped: %w", &OrderRejectedError{Run: "r1"}), TypeOrderRejected, "wrapped: amount over limit rej-r1"},
		{errors.New("other"), "*errors.errorString", "other"},
	}
	for _, c := range cases {
		if got := ErrorType(c.err); got != c.typ {
			t.Errorf("ErrorType(%v) = %q, want %q", c.err, got, c.typ)
		}
		if c.err.Error() != c.msg {
			t.Errorf("message = %q, want %q", c.err.Error(), c.msg)
		}
	}
	if ErrorType(nil) != "" {
		t.Error("ErrorType(nil) must be empty")
	}
	if !errors.Is(&OrderExistsError{ID: "x", Err: driver}, driver) {
		t.Error("OrderExistsError must unwrap to the driver error")
	}
}

func TestUntracedRecordsNothing(t *testing.T) {
	tracer, rec := demotest.Tracer() // default sampler: ParentBased(AlwaysSample)
	ctx := Untraced(context.Background())
	if sc := trace.SpanContextFromContext(ctx); !sc.IsValid() || sc.IsSampled() {
		t.Fatalf("Untraced parent = %+v, want valid and unsampled", sc)
	}
	_, span := tracer.Start(ctx, "XREADGROUP")
	if span.IsRecording() {
		t.Error("a span under Untraced must not record")
	}
	span.End()
	if n := len(rec.Ended()); n != 0 {
		t.Errorf("ended spans = %d, want 0", n)
	}
	if a, b := trace.SpanContextFromContext(Untraced(context.Background())), trace.SpanContextFromContext(ctx); a.TraceID() == b.TraceID() {
		t.Error("each Untraced context must get its own ids")
	}
}

func TestTypeNameUsesTheRootError(t *testing.T) {
	op := &net.OpError{Op: "dial", Net: "tcp", Err: errors.New("connection refused")}
	transport := &url.Error{Op: "Post", URL: "http://api/orders", Err: op}
	if got := TypeName(transport); got != "*errors.errorString" {
		t.Errorf("TypeName(url.Error→OpError→errorString) = %q", got)
	}
	if got := TypeName(&url.Error{Op: "Post", URL: "x", Err: &net.DNSError{Err: "no such host"}}); got != "*net.DNSError" {
		t.Errorf("TypeName = %q, want *net.DNSError", got)
	}
	if got := ErrorType(fmt.Errorf("x: %w", &net.DNSError{})); got != "*net.DNSError" {
		t.Errorf("ErrorType fallback = %q", got)
	}
}

// TestHelperUsesThePinnedLiterals checks the demo's wiring of the A45 API
// (contract design D15): the helper reads the ErrorType() methods, so the
// owning span and its one failure record carry the pinned literal, and the
// span gets no exception event (DE-D8 note of 2026-11-17).
func TestHelperUsesThePinnedLiterals(t *testing.T) {
	driver := errors.New("duplicate order dup-r9")
	cases := []struct {
		err error
		typ string
	}{
		{&OrderRejectedError{Run: "r9"}, TypeOrderRejected},
		{&OrderExistsError{ID: "dup-r9", Err: driver}, TypeOrderExists},
		{&DemoUnhandledError{Run: "r9"}, TypeDemoUnhandled},
	}
	for _, c := range cases {
		t.Run(c.typ, func(t *testing.T) {
			out := demotest.CaptureStdout(t)
			tracer, rec := demotest.Tracer()
			got := otelhelper.WithSpan(context.Background(), tracer, "demo.order.process", func(context.Context) error { return c.err })
			if got != c.err {
				t.Fatalf("WithSpan returned %v, want the error unchanged", got)
			}
			if ErrorType(c.err) != c.typ {
				t.Errorf("ErrorType = %q, want %q (metric attribute = span attribute)", ErrorType(c.err), c.typ)
			}
			s := rec.Ended()[0]
			if s.Status().Code != codes.Error || s.Status().Description != "" {
				t.Errorf("status = %+v, want ERROR without description", s.Status())
			}
			if v := attr(s.Attributes(), "error.type"); v != c.typ {
				t.Errorf("error.type = %q, want %q", v, c.typ)
			}
			if len(s.Events()) != 0 {
				t.Errorf("events = %+v, want none", s.Events())
			}
			for _, kv := range s.Attributes() {
				if strings.Contains(kv.Value.Emit(), "-r9") {
					t.Errorf("span attribute %s leaks the run token", kv.Key)
				}
			}
			r := out.Records()
			if len(r) != 1 {
				t.Fatalf("stdout records = %v, want one", r)
			}
			l := r[0]
			if demotest.String(l, "level") != "ERROR" || demotest.String(l, "msg") != c.err.Error() {
				t.Errorf("record = %v", l)
			}
			if demotest.String(l, "exception.type") != c.typ || demotest.String(l, "exception.message") != c.err.Error() ||
				!strings.Contains(demotest.String(l, "exception.stacktrace"), "goroutine") {
				t.Errorf("record attributes = %v", l)
			}
			if demotest.String(l, "trace_id") != s.SpanContext().TraceID().String() || demotest.String(l, "span_id") != s.SpanContext().SpanID().String() {
				t.Errorf("record ids = %s/%s, want the owning span's", demotest.String(l, "trace_id"), demotest.String(l, "span_id"))
			}
		})
	}
}

func TestMetricAttributes(t *testing.T) {
	ok := attribute.NewSet(MetricAttributes(ScenarioOK, nil)...)
	if v, _ := ok.Value("demo.outcome"); v.AsString() != "ok" {
		t.Errorf("ok outcome = %q", v.AsString())
	}
	if ok.HasValue("error.type") {
		t.Error("error.type only on failure")
	}
	fail := attribute.NewSet(MetricAttributes(ScenarioDBError, &OrderExistsError{ID: "dup-x"})...)
	if v, _ := fail.Value("demo.scenario"); v.AsString() != ScenarioDBError {
		t.Errorf("scenario = %q", v.AsString())
	}
	if v, _ := fail.Value("demo.outcome"); v.AsString() != "error" {
		t.Errorf("outcome = %q", v.AsString())
	}
	if v, _ := fail.Value("error.type"); v.AsString() != TypeOrderExists {
		t.Errorf("error.type = %q", v.AsString())
	}
	if Outcome(true).Value.AsString() != "error" || Outcome(false).Value.AsString() != "ok" || Scenario("ok").Key != "demo.scenario" {
		t.Error("Outcome/Scenario attributes")
	}
}

func TestNewInstruments(t *testing.T) {
	reader := sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	ins, err := NewInstruments(mp.Meter(TracerName))
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	ins.Processed.Add(ctx, 1)
	ins.Duration.Record(ctx, 0.02)
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(ctx, &rm); err != nil {
		t.Fatal(err)
	}
	found := map[string]bool{}
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			found[m.Name] = true
			switch m.Name {
			case "demo.orders.processed":
				if m.Unit != "{order}" {
					t.Errorf("counter unit = %q", m.Unit)
				}
				if _, ok := m.Data.(metricdata.Sum[int64]); !ok {
					t.Errorf("counter data = %T, want integer sum", m.Data)
				}
			case "demo.order.duration":
				if m.Unit != "s" {
					t.Errorf("histogram unit = %q", m.Unit)
				}
				h := m.Data.(metricdata.Histogram[float64])
				if fmt.Sprint(h.DataPoints[0].Bounds) != fmt.Sprint(DurationBuckets) {
					t.Errorf("bounds = %v", h.DataPoints[0].Bounds)
				}
			}
		}
	}
	if !found["demo.orders.processed"] || !found["demo.order.duration"] {
		t.Errorf("instruments = %v", found)
	}
}

func TestRunID(t *testing.T) {
	cases := map[string]string{
		"":                                "local",
		"deployment.environment.name=dev": "local",
		"deployment.environment.name=dev,otel_libs.run=20261116t1": "20261116t1",
		" otel_libs.run = r%2D1 ,x=y":                              "r-1",
		"otel_libs.run=":                                           "local",
	}
	for in, want := range cases {
		t.Setenv("OTEL_RESOURCE_ATTRIBUTES", in)
		if got := RunID(); got != want {
			t.Errorf("RunID(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestReadSecretFile(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "pw")
	if err := os.WriteFile(p, []byte("s3cret-value\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("DEMO_X_FILE", p)
	if v, err := ReadSecretFile("DEMO_X_FILE"); err != nil || v != "s3cret-value" {
		t.Errorf("ReadSecretFile = %q, %v", v, err)
	}

	t.Setenv("DEMO_X_FILE", "")
	if _, err := ReadSecretFile("DEMO_X_FILE"); err == nil {
		t.Error("unset variable must fail")
	}
	t.Setenv("DEMO_X_FILE", filepath.Join(dir, "missing"))
	if _, err := ReadSecretFile("DEMO_X_FILE"); err == nil {
		t.Error("missing file must fail")
	}
	empty := filepath.Join(dir, "empty")
	_ = os.WriteFile(empty, []byte(" \n"), 0o600)
	t.Setenv("DEMO_X_FILE", empty)
	_, err := ReadSecretFile("DEMO_X_FILE")
	if err == nil || strings.Contains(err.Error(), "s3cret") {
		t.Errorf("empty file: err = %v", err)
	}
}

// envSecondsCases is the parity table of the seconds rule (DE-D7 amendment
// 2026-12-01); Python, Node.js and .NET test the same inputs.
var envSecondsCases = []struct {
	in   string
	want float64 // seconds; -1 = the default
	warn bool
}{
	{"", -1, false}, {"   ", -1, false},
	{"5", 5, false}, {" 0.5 ", 0.5, false}, {"10800", 10800, false}, {"21600", 21600, false},
	{".25", 0.25, false}, {"3.", 3, false}, {"1e3", 1000, false}, {"0.001", 0.001, false},
	{"2147483", 2147483, false},
	{"2147484", 2147483, true}, {"1e999", 2147483, true},
	{"0", -1, true}, {"0.0009", -1, true}, {"1e-10", -1, true}, {"-1", -1, true}, {"+5", -1, true},
	{"NaN", -1, true}, {"inf", -1, true}, {"Infinity", -1, true}, {"0x10", -1, true},
	{"1_000", -1, true}, {"5s", -1, true}, {"x", -1, true}, {"1e", -1, true},
	// Trimming: ASCII whitespace only (DE-D7 amendment 2026-12-01).
	{"\t5\n", 5, false}, {"\v5\f\r", 5, false},
	{"\u00855", -1, true}, {"\x1c5", -1, true}, {"\u00a05", -1, true}, {"\ufeff5", -1, true},
	{"\u20035", -1, true},
}

func captureWarnings(t *testing.T) *[]string {
	t.Helper()
	var got []string
	prev := warnf
	warnf = func(format string, args ...any) { got = append(got, fmt.Sprintf(format, args...)) }
	warnMu.Lock()
	warned = map[string]bool{}
	warnMu.Unlock()
	t.Cleanup(func() { warnf = prev })
	return &got
}

func TestEnvSecondsParityTable(t *testing.T) {
	for _, c := range envSecondsCases {
		got := captureWarnings(t)
		t.Setenv("DEMO_S", c.in)
		want := 7 * time.Second
		if c.want >= 0 {
			want = time.Duration(math.Round(c.want * float64(time.Second)))
		}
		if d := EnvSeconds("DEMO_S", 7*time.Second); d != want {
			t.Errorf("EnvSeconds(%q) = %v, want %v", c.in, d, want)
		}
		if (len(*got) == 1) != c.warn || len(*got) > 1 {
			t.Errorf("EnvSeconds(%q) warnings = %q, want warn=%v", c.in, *got, c.warn)
		}
	}
}

func TestEnvWarningsOncePerVariable(t *testing.T) {
	got := captureWarnings(t)
	t.Setenv("DEMO_S", "x")
	EnvSeconds("DEMO_S", time.Second)
	EnvSeconds("DEMO_S", time.Second)
	t.Setenv("DEMO_P", "0")
	EnvPort("DEMO_P", 8080)
	EnvPort("DEMO_P", 8080)
	want := []string{"invalid value for DEMO_S, using the default 1", "invalid value for DEMO_P, using the default 8080"}
	if fmt.Sprint(*got) != fmt.Sprint(want) {
		t.Errorf("warnings = %q, want %q", *got, want)
	}
}

func TestEnvPortParityTable(t *testing.T) {
	for in, want := range map[string]struct {
		port int
		warn bool
	}{
		"": {8080, false}, "1": {1, false}, " 9000 ": {9000, false}, "65535": {65535, false},
		"0": {8080, true}, "65536": {8080, true}, "-1": {8080, true}, "+80": {8080, true},
		"80.0": {8080, true}, "http": {8080, true}, "99999999999999999999": {8080, true},
	} {
		got := captureWarnings(t)
		t.Setenv("DEMO_P", in)
		if p := EnvPort("DEMO_P", 8080); p != want.port || (len(*got) == 1) != want.warn {
			t.Errorf("EnvPort(%q) = %d warnings %q, want %d warn=%v", in, p, *got, want.port, want.warn)
		}
	}
}

func TestEnvHelpers(t *testing.T) {
	t.Setenv("DEMO_E", "  v ")
	if EnvOr("DEMO_E", "d") != "v" || EnvOr("DEMO_UNSET_XYZ", "d") != "d" {
		t.Error("EnvOr")
	}
	for in, want := range map[string]string{"h:1": "h/1", "h": "h/9", "h:x": "h/9", "h:0": "h/9", "[::1]:7": "::1/7",
		"h:+80": "h/9", "h:65536": "h/9", "[::1]:99999": "::1/9"} {
		h, p := HostPort(in, 9)
		if got := fmt.Sprintf("%s/%d", h, p); got != want {
			t.Errorf("HostPort(%q) = %s, want %s", in, got, want)
		}
	}
}

func attr(kvs []attribute.KeyValue, key string) string {
	for _, kv := range kvs {
		if string(kv.Key) == key {
			return kv.Value.Emit()
		}
	}
	return ""
}
