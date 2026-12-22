package otelhelper

// Disabled tracers (specs/scope-filter SF1–SF7, SF10; design SF-D6.a, SF-D9,
// SF-D11, SF-D12; task SFT4). The parity cases scope_filter.* (parity/cases.json)
// cover the fixture shapes, the tracer obtained before the first Setup included
// (scope_filter.on_tracer_obtained_before_setup: the API binds pre-Setup
// tracers once per process, so only a fresh child process shows it).

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	otellog "go.opentelemetry.io/otel/log"
	sdklog "go.opentelemetry.io/otel/sdk/log"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/exclog"
	"github.com/staffops/otel-libs/go/internal/scopefilter"
)

const (
	kiotaHTTPScope = "github.com/microsoft/kiota-http-go"
	kiotaAbsScope  = "github.com/microsoft/kiota-abstractions-go"
)

// sfEnv is one Setup with traces recorded in memory, logs to a recorder and
// the helper diagnostics captured.
type sfEnv struct {
	spans *tracetest.InMemoryExporter
	logs  *failureLogRecorder
	diag  *syncBuffer
	stop  Shutdown
}

func sfSetup(t *testing.T, patterns []string, extra ...Option) *sfEnv {
	t.Helper()
	lifecycleTest(t)
	diag := captureDiag(t)
	otlpTraceExporter = func(context.Context, *signalExport) (sdktrace.SpanExporter, error) {
		return tracetest.NewNoopExporter(), nil
	}
	logs := &failureLogRecorder{}
	otlpLogExporter = func(context.Context, *signalExport) (sdklog.Exporter, error) { return logs, nil }
	opts := append([]Option{WithServiceName("sf"), WithEndpoint("http://127.0.0.1:1"), WithMetricExporters("none"),
		WithDisabledTracers(patterns)}, extra...)
	stop, err := Setup(context.Background(), opts...)
	if err != nil {
		t.Fatal(err)
	}
	env := &sfEnv{logs: logs, diag: diag, stop: stop}
	if tp, ok := SDKTracerProvider(); ok {
		env.spans = tracetest.NewInMemoryExporter()
		tp.RegisterSpanProcessor(sdktrace.NewSimpleSpanProcessor(env.spans))
	}
	return env
}

// records flushes the log pipeline (Shutdown) and returns the exported records.
func (e *sfEnv) records(t *testing.T) []sdklog.Record {
	t.Helper()
	if err := e.stop(context.Background()); err != nil {
		t.Fatal(err)
	}
	e.logs.mu.Lock()
	defer e.logs.mu.Unlock()
	return append([]sdklog.Record(nil), e.logs.recs...)
}

func sfSpanNamed(spans tracetest.SpanStubs, name string) *tracetest.SpanStub {
	for i := range spans {
		if spans[i].Name == name {
			return &spans[i]
		}
	}
	return nil
}

func sfSpanOfKind(spans tracetest.SpanStubs, kind trace.SpanKind) *tracetest.SpanStub {
	for i := range spans {
		if spans[i].SpanKind == kind {
			return &spans[i]
		}
	}
	return nil
}

// assertNoOrphan: every recorded span's parent is another recorded span, the
// remote parent the test passed in, or none (SF3: no gap in the tree).
func assertNoOrphan(t *testing.T, spans tracetest.SpanStubs, remote trace.SpanID) {
	t.Helper()
	ids := map[trace.SpanID]bool{}
	for _, s := range spans {
		ids[s.SpanContext.SpanID()] = true
	}
	for _, s := range spans {
		if p := s.Parent.SpanID(); p.IsValid() && !ids[p] && p != remote {
			t.Errorf("span %q (scope %s) has parent %s, which was not recorded", s.Name, s.InstrumentationScope.Name, p)
		}
	}
}

// TestDisabledTracersEmptyInstallsSDKProvider (SF1): nil, an empty list and a
// list of blank items install the SDK provider itself, write no line, and
// leave no filter for the HTTP instrumentation.
func TestDisabledTracersEmptyInstallsSDKProvider(t *testing.T) {
	// SF1: no usable item = behavior without the feature (same provider object, no line).
	for _, tc := range []struct {
		name     string
		patterns []string
	}{{"nil", nil}, {"empty", []string{}}, {"blank", []string{"", " \t "}}} {
		t.Run(tc.name, func(t *testing.T) {
			env := sfSetup(t, tc.patterns)
			defer env.stop(context.Background())
			if _, ok := otel.GetTracerProvider().(*sdktrace.TracerProvider); !ok {
				t.Errorf("global provider is %T, want *sdktrace.TracerProvider unchanged", otel.GetTracerProvider())
			}
			if installedFilter.Load() != nil {
				t.Error("a filter is installed")
			}
			if out := env.diag.String(); strings.Contains(out, "disabled tracers:") || strings.Contains(out, "tracer pattern") {
				t.Errorf("diagnostics with no usable pattern:\n%s", out)
			}
		})
	}
}

// TestDisabledTracersNoEnvironmentVariable (SF6): no variable turns the
// filter on: names an operator might guess, the Python configurator variable
// and the declarative-configuration file leave the SDK provider installed
// unchanged and write no scope-filter line.
func TestDisabledTracersNoEnvironmentVariable(t *testing.T) {
	t.Setenv("OTEL_HELPER_DISABLED_TRACERS", "*")
	t.Setenv("OTEL_DISABLED_TRACERS", "*")
	t.Setenv("OTEL_PYTHON_TRACER_CONFIGURATOR", "x")
	env := sfSetup(t, nil)
	defer env.stop(context.Background())
	if _, ok := otel.GetTracerProvider().(*sdktrace.TracerProvider); !ok || installedFilter.Load() != nil {
		t.Errorf("global provider is %T with only environment variables set", otel.GetTracerProvider())
	}
	if out := env.diag.String(); strings.Contains(out, "disabled tracers:") || strings.Contains(out, "tracer pattern") ||
		strings.Contains(out, "OTEL_PYTHON_TRACER_CONFIGURATOR") {
		t.Errorf("scope-filter lines from environment variables:\n%s", out)
	}
}

// TestTracerMatcher (SF2, SF5, SF10): the contract glob on the name, anchored,
// case-sensitive; items trimmed, blanks dropped, duplicates collapsed; the
// helper's own scopes never disabled.
func TestTracerMatcher(t *testing.T) {
	if newTracerMatcher([]string{"", "  "}) != nil {
		t.Error("blank items gave a matcher")
	}
	m := newTracerMatcher([]string{" parity.lib ", "parity.lib", "lib.*", "a*c", "x?z", "*"})
	if got := strings.Join(m.patterns, "|"); got != "parity.lib|lib.*|a*c|x?z|*" {
		t.Errorf("patterns = %q, want trimmed and collapsed", got)
	}
	for _, tc := range []struct {
		patterns []string
		name     string
		want     bool
	}{
		{[]string{"parity.lib"}, "parity.lib", true},
		{[]string{"parity.li"}, "parity.lib", false},
		{[]string{"arity.lib"}, "parity.lib", false},
		{[]string{"Parity.Lib"}, "parity.lib", false},
		{[]string{"lib.*"}, "lib.parity", true},
		{[]string{"lib.*"}, "parity.app", false},
		{[]string{"a*c"}, "a/b.c", true},
		{[]string{"parity.li?"}, "parity.lib", true},
		{[]string{"parity.li?"}, "parity.li", false},
		{[]string{"github.com/microsoft/kiota-*"}, kiotaHTTPScope, true},
		{[]string{"*"}, "anything", true},
		{[]string{"*"}, "StaffOps.OtelHelper.Sql", false},
		{[]string{"StaffOps.OtelHelper.*"}, "StaffOps.OtelHelper.Parity", false},
		{[]string{"StaffOps.*"}, "StaffOps.Other", true},
		{[]string{"staffops.otelhelper.*"}, "staffops.otelhelper.sql", true}, // protection is case-sensitive
	} {
		if got := newTracerMatcher(tc.patterns).disabled(tc.name); got != tc.want {
			t.Errorf("patterns %q, name %q: disabled = %v, want %v", tc.patterns, tc.name, got, tc.want)
		}
	}
}

// TestGlobIntersect (SF7, SF-D4): a common name exists for both patterns.
func TestGlobIntersect(t *testing.T) {
	for _, tc := range []struct {
		a, b string
		want bool
	}{
		{"*", protectedScopePattern, true},
		{"StaffOps.*", protectedScopePattern, true},
		{"*.Sql", protectedScopePattern, true},
		{"S?affOps.OtelHelper.X", protectedScopePattern, true},
		{"StaffOps.OtelHelper.", protectedScopePattern, true}, // "*" matches the empty run
		{"StaffOps.Other.*", protectedScopePattern, false},
		{"parity.lib", protectedScopePattern, false},
		{"staffops.*", protectedScopePattern, false},
		{"", "", true},
		{"", "*", true},
		{"", "?", false},
		{"a?c", "*b*", true},
		{"a?c", "abd", false},
		{"ab", "a", false},
		{"*a", "b*", true},
		{"*a*", "*b*", true},
	} {
		if got := globIntersect(tc.a, tc.b); got != tc.want {
			t.Errorf("globIntersect(%q, %q) = %v, want %v", tc.a, tc.b, got, tc.want)
		}
		if got := globIntersect(tc.b, tc.a); got != tc.want {
			t.Errorf("globIntersect(%q, %q) = %v, want %v (symmetric)", tc.b, tc.a, got, tc.want)
		}
	}
}

// TestDisabledTracersDiagnostics (SF7, SF-D9): one INFO line listing the
// patterns, the "*"-only and protected-prefix warnings once per pattern and per
// Setup (a second Setup repeats them: a later loss is never hidden), and
// silence with traces or the SDK disabled (SF4).
func TestDisabledTracersDiagnostics(t *testing.T) {
	t.Run("info and warnings", func(t *testing.T) {
		for round := 0; round < 2; round++ {
			env := sfSetup(t, []string{"*", "StaffOps.*", kiotaHTTPScope, " " + kiotaHTTPScope})
			out := env.diag.String()
			if n := strings.Count(out, "disabled tracers:"); n != 1 {
				t.Errorf("round %d: %d INFO lines, want 1:\n%s", round, n, out)
			}
			// slog's text handler escapes the quotes of the message.
			if !strings.Contains(out, `disabled tracers: \"*\", \"StaffOps.*\", \"`+kiotaHTTPScope+`\""`) || !strings.Contains(out, "level=INFO") {
				t.Errorf("round %d: INFO line does not list the collapsed patterns:\n%s", round, out)
			}
			if n := strings.Count(out, "disables every tracer"); n != 1 {
				t.Errorf("round %d: %d star-only warnings, want 1:\n%s", round, n, out)
			}
			if n := strings.Count(out, "helper scope stays enabled"); n != 2 {
				t.Errorf("round %d: %d protected warnings, want 2 (\"*\" and \"StaffOps.*\"):\n%s", round, n, out)
			}
			if err := env.stop(context.Background()); err != nil {
				t.Fatal(err)
			}
		}
	})
	// Each case first installs a filter and stops it (the helper's Shutdown
	// keeps installedFilter), so the second Setup must clear it itself.
	for _, tc := range []struct {
		name  string
		setup func(t *testing.T) []Option
	}{
		{"traces disabled", func(*testing.T) []Option { return []Option{WithDisabledSignals([]string{"traces"})} }},
		{"sdk disabled", func(t *testing.T) []Option { t.Setenv(EnvSDKDisabled, "true"); return nil }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			first := sfSetup(t, []string{"x"})
			if err := first.stop(context.Background()); err != nil {
				t.Fatal(err)
			}
			if installedFilter.Load() == nil {
				t.Fatal("precondition: no filter left by the first Setup")
			}
			mark := len(first.diag.String())
			opts := append([]Option{WithServiceName("sf"), WithEndpoint("http://127.0.0.1:1"), WithMetricExporters("none"),
				WithDisabledTracers([]string{"*"})}, tc.setup(t)...)
			stop, err := Setup(context.Background(), opts...)
			if err != nil {
				t.Fatal(err)
			}
			defer stop(context.Background())
			if out := first.diag.String()[mark:]; strings.Contains(out, "disabled tracers:") || strings.Contains(out, "tracer pattern") {
				t.Errorf("lines with %s:\n%s", tc.name, out)
			}
			if installedFilter.Load() != nil {
				t.Errorf("the previous filter is still installed with %s", tc.name)
			}
		})
	}
}

// TestScopeFilterProviderLifecycle (SF-D6.a): Unwrap, ForceFlush, Shutdown and
// SDKTracerProvider reach the SDK provider through the filter; a later Setup
// without patterns removes the filter.
func TestScopeFilterProviderLifecycle(t *testing.T) {
	env := sfSetup(t, []string{kiotaHTTPScope})
	f, ok := otel.GetTracerProvider().(*scopeFilterProvider)
	if !ok {
		t.Fatalf("global provider is %T, want the filter", otel.GetTracerProvider())
	}
	sdk, ok := SDKTracerProvider()
	if !ok || sdk != f.Unwrap() || installedFilter.Load() != f {
		t.Fatalf("SDKTracerProvider() = %p %v, Unwrap() = %p", sdk, ok, f.Unwrap())
	}
	var lifecycle interface {
		ForceFlush(context.Context) error
		Shutdown(context.Context) error
		Unwrap() *sdktrace.TracerProvider
	} = f
	_, span := otel.Tracer("enabled").Start(context.Background(), "kept")
	span.End()
	if err := lifecycle.ForceFlush(context.Background()); err != nil {
		t.Errorf("ForceFlush: %v", err)
	}
	if sfSpanNamed(env.spans.GetSpans(), "kept") == nil {
		t.Error("an enabled tracer's span was not recorded")
	}
	if err := env.stop(context.Background()); err != nil {
		t.Fatal(err)
	}
	if err := lifecycle.Shutdown(context.Background()); err != nil {
		t.Errorf("Shutdown after the helper's Shutdown (idempotent): %v", err)
	}
	env2 := sfSetup(t, nil)
	defer env2.stop(context.Background())
	if installedFilter.Load() != nil {
		t.Error("the filter of the previous Setup is still installed")
	}
	if _, ok := otel.GetTracerProvider().(*sdktrace.TracerProvider); !ok {
		t.Errorf("global provider is %T after a Setup without patterns", otel.GetTracerProvider())
	}
}

// TestSDKTracerProviderWithoutSDK: false before Setup (a no-op global) and for
// an Unwrap that returns nil.
func TestSDKTracerProviderWithoutSDK(t *testing.T) {
	lifecycleTest(t)
	if tp, ok := SDKTracerProvider(); ok || tp != nil {
		t.Errorf("SDKTracerProvider() = %v, %v before Setup", tp, ok)
	}
	installGlobals(t, newScopeFilterProvider(nil, newTracerMatcher([]string{"x"})))
	if _, ok := SDKTracerProvider(); ok {
		t.Error("true for a wrapper around no SDK provider")
	}
}

// TestDisabledSpanKeepsParent (SF3): a disabled tracer's span is a new
// non-recording span with the parent's span context (local, remote, none),
// an invalid one for trace.WithNewRoot(); calls on it leave the parent
// untouched; children and the injected traceparent get the original parent;
// its provider is the filter.
func TestDisabledSpanKeepsParent(t *testing.T) {
	env := sfSetup(t, []string{kiotaHTTPScope})
	defer env.stop(context.Background())
	app, lib := otel.Tracer("app"), otel.Tracer(kiotaHTTPScope)
	remote := propagatedContext(trace.FlagsSampled).WithRemote(true)

	pctx, parent := app.Start(context.Background(), "parent")
	for _, tc := range []struct {
		name   string
		ctx    context.Context
		opts   []trace.SpanStartOption
		want   trace.SpanContext
		parent trace.SpanID // of the child; zero = root
	}{
		{"local", pctx, nil, parent.SpanContext(), parent.SpanContext().SpanID()},
		{"remote", trace.ContextWithRemoteSpanContext(context.Background(), remote), nil, remote, remote.SpanID()},
		{"none", context.Background(), nil, trace.SpanContext{}, trace.SpanID{}},
		{"new root", pctx, []trace.SpanStartOption{trace.WithNewRoot()}, trace.SpanContext{}, trace.SpanID{}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			lctx, s := lib.Start(tc.ctx, "kiota", tc.opts...)
			if !scopefilter.IsDisabled(s) || s.IsRecording() {
				t.Fatalf("span %T recording=%v, want a disabled span", s, s.IsRecording())
			}
			if !s.SpanContext().Equal(tc.want) {
				t.Errorf("span context %v, want %v", s.SpanContext(), tc.want)
			}
			if s == trace.SpanFromContext(tc.ctx) {
				t.Error("the parent span object itself was returned")
			}
			if trace.SpanFromContext(lctx) != s {
				t.Error("the returned context does not hold the disabled span")
			}
			if s.TracerProvider() != otel.GetTracerProvider() {
				t.Errorf("TracerProvider() = %T, want the installed filter", s.TracerProvider())
			}
			s.SetName("x")
			s.SetStatus(codes.Error, "boom")
			s.SetAttributes(attribute.String("k", "v"))
			s.AddEvent("e")
			s.AddLink(trace.Link{})
			s.RecordError(errors.New("e"))
			_, child := app.Start(lctx, "child-"+tc.name)
			child.End()
			s.End()
			got := sfSpanNamed(env.spans.GetSpans(), "child-"+tc.name)
			if got == nil {
				t.Fatal("child not recorded")
			}
			if got.Parent.SpanID() != tc.parent {
				t.Errorf("child parent %s, want %s", got.Parent.SpanID(), tc.parent)
			}
		})
	}
	parent.End()
	p := sfSpanNamed(env.spans.GetSpans(), "parent")
	if p == nil || p.Name != "parent" || p.Status.Code != codes.Unset || len(p.Attributes) != 0 || len(p.Events) != 0 || len(p.Links) != 0 {
		t.Errorf("parent changed by calls on the disabled spans: %+v", p)
	}
	for _, s := range env.spans.GetSpans() {
		if s.InstrumentationScope.Name == kiotaHTTPScope {
			t.Errorf("span %q of a disabled tracer recorded", s.Name)
		}
	}
}

// kiotaRoundTrip runs one request the way Kiota does: a span from the disabled
// Kiota tracer becomes current, and the request goes through the helper's
// transport to a server built with NewHTTPHandler, whose handler starts an
// application span.
func kiotaRoundTrip(t *testing.T, ctx context.Context) {
	t.Helper()
	srv := httptest.NewServer(NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, s := otel.Tracer("server-app").Start(r.Context(), "handler-work")
		s.End()
		_, _ = io.WriteString(w, "ok")
	}), "kiota-test"))
	defer srv.Close()
	client := &http.Client{Transport: NewHTTPTransport(nil)}
	kctx, ks := otel.Tracer(kiotaHTTPScope).Start(ctx, "kiota-send")
	actx, as := otel.Tracer(kiotaAbsScope).Start(kctx, "kiota-serialize")
	req, err := http.NewRequestWithContext(actx, http.MethodPost, srv.URL+"/items", strings.NewReader(`{"a":1}`))
	if err != nil {
		t.Fatal(err)
	}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = io.Copy(io.Discard, resp.Body)
	_ = resp.Body.Close()
	as.End()
	ks.End()
}

// waitSpans polls until done accepts the recorded spans (the server span ends
// after the response is written), at most 3 s.
func waitSpans(t *testing.T, exp *tracetest.InMemoryExporter, done func(tracetest.SpanStubs) bool) tracetest.SpanStubs {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for {
		spans := exp.GetSpans()
		if done(spans) || time.Now().After(deadline) {
			return spans
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// TestDisabledTracersHTTPClientSpanParent (SF3, SF-D6.a, the Kiota case): under
// disabled Kiota spans the helper's HTTP client span is recorded through
// NewHTTPTransport with the caller's span as parent (SDK, remote or none), the
// server span is its child through traceparent, and no recorded span points at
// a span that was not recorded.
func TestDisabledTracersHTTPClientSpanParent(t *testing.T) {
	remote := propagatedContext(trace.FlagsSampled).WithRemote(true)
	for _, tc := range []struct {
		name   string
		ctx    func() (context.Context, trace.Span)
		parent func(app *tracetest.SpanStub) trace.SpanID
	}{
		{"sdk parent", func() (context.Context, trace.Span) {
			return otel.Tracer("caller").Start(context.Background(), "caller-op")
		}, func(app *tracetest.SpanStub) trace.SpanID { return app.SpanContext.SpanID() }},
		{"remote parent", func() (context.Context, trace.Span) {
			return trace.ContextWithRemoteSpanContext(context.Background(), remote), nil
		}, func(*tracetest.SpanStub) trace.SpanID { return remote.SpanID() }},
		{"no parent", func() (context.Context, trace.Span) { return context.Background(), nil },
			func(*tracetest.SpanStub) trace.SpanID { return trace.SpanID{} }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			env := sfSetup(t, []string{kiotaHTTPScope, kiotaAbsScope})
			defer env.stop(context.Background())
			ctx, caller := tc.ctx()
			kiotaRoundTrip(t, ctx)
			if caller != nil {
				caller.End()
			}
			spans := waitSpans(t, env.spans, func(s tracetest.SpanStubs) bool {
				return sfSpanOfKind(s, trace.SpanKindServer) != nil && sfSpanOfKind(s, trace.SpanKindClient) != nil
			})
			client, server := sfSpanOfKind(spans, trace.SpanKindClient), sfSpanOfKind(spans, trace.SpanKindServer)
			if client == nil || server == nil {
				t.Fatalf("client=%v server=%v: the helper's HTTP spans were not recorded (%d spans)", client != nil, server != nil, len(spans))
			}
			if got, want := client.Parent.SpanID(), tc.parent(sfSpanNamed(spans, "caller-op")); got != want {
				t.Errorf("client span parent %s, want the caller's %s", got, want)
			}
			if server.Parent.SpanID() != client.SpanContext.SpanID() || server.SpanContext.TraceID() != client.SpanContext.TraceID() {
				t.Errorf("server span parent %s/%s, want the client span %s", server.Parent.TraceID(), server.Parent.SpanID(), client.SpanContext.SpanID())
			}
			for _, s := range spans {
				if strings.HasPrefix(s.InstrumentationScope.Name, "github.com/microsoft/kiota") {
					t.Errorf("Kiota span %q recorded", s.Name)
				}
			}
			assertNoOrphan(t, spans, remote.SpanID())
		})
	}
}

// TestDisabledTracersOtelhttpScopeListed (SF2, SF3, SF-D6.a): a listed otelhttp
// scope disables the helper's client and server spans with an SDK parent too
// (the transport checks the filter before taking the parent's SDK provider);
// the traceparent sent carries the span active at the call (here the recorded
// Kiota serialization span, Kiota not being listed), so the server's
// application span is its child.
func TestDisabledTracersOtelhttpScopeListed(t *testing.T) {
	for _, sdkParent := range []bool{true, false} {
		t.Run(map[bool]string{true: "sdk parent", false: "no parent"}[sdkParent], func(t *testing.T) {
			env := sfSetup(t, []string{otelhttp.ScopeName})
			defer env.stop(context.Background())
			ctx, caller := context.Background(), trace.Span(nil)
			if sdkParent {
				ctx, caller = otel.Tracer("caller").Start(ctx, "caller-op")
			}
			kiotaRoundTrip(t, ctx)
			if caller != nil {
				caller.End()
			}
			spans := waitSpans(t, env.spans, func(s tracetest.SpanStubs) bool { return sfSpanNamed(s, "handler-work") != nil })
			time.Sleep(50 * time.Millisecond) // a server span would end right after the handler
			spans = env.spans.GetSpans()
			if s := sfSpanOfKind(spans, trace.SpanKindClient); s != nil {
				t.Errorf("client span %q recorded", s.Name)
			}
			if s := sfSpanOfKind(spans, trace.SpanKindServer); s != nil {
				t.Errorf("server span %q recorded", s.Name)
			}
			work := sfSpanNamed(spans, "handler-work")
			if work == nil {
				t.Fatal("handler span not recorded")
			}
			active := sfSpanNamed(spans, "kiota-serialize")
			if active == nil || work.Parent.SpanID() != active.SpanContext.SpanID() {
				t.Errorf("handler span parent %s, want the active span through traceparent", work.Parent.SpanID())
			}
			if sdkParent {
				if callerSpan := sfSpanNamed(spans, "caller-op"); callerSpan == nil || active == nil || active.SpanContext.TraceID() != callerSpan.SpanContext.TraceID() {
					t.Error("the request left the caller's trace")
				}
			}
			assertNoOrphan(t, spans, trace.SpanID{})
		})
	}
	// An outer middleware starts an SDK span before NewHTTPHandler: the handler
	// takes that span's (SDK) provider for its SERVER span, so only its own
	// filter check (serverTracer.Start) keeps the listed scope disabled.
	t.Run("outer middleware with an SDK span", func(t *testing.T) {
		env := sfSetup(t, []string{otelhttp.ScopeName})
		defer env.stop(context.Background())
		inner := NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			_, s := otel.Tracer("server-app").Start(r.Context(), "handler-work")
			s.End()
		}), "outer-test")
		outer := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			ctx, s := otel.Tracer("middleware").Start(r.Context(), "middleware-op")
			defer s.End()
			inner.ServeHTTP(w, r.WithContext(ctx))
		})
		outer.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/orders", nil))
		spans := env.spans.GetSpans()
		if s := sfSpanOfKind(spans, trace.SpanKindServer); s != nil {
			t.Errorf("server span %q recorded under an outer SDK span", s.Name)
		}
		mw, work := sfSpanNamed(spans, "middleware-op"), sfSpanNamed(spans, "handler-work")
		if mw == nil || work == nil || work.Parent.SpanID() != mw.SpanContext.SpanID() {
			t.Errorf("handler span not a child of the middleware span (middleware=%v handler=%v)", mw != nil, work != nil)
		}
	})
}

// TestDisabledServerSpanPanicKeepsRecord (owner ruling 2026-12-10, a dated
// exception to SF4; design SF-D6.a note departure 4, SF-D12): with otelhttp's
// scope listed, a panicking handler still writes its one ADR-014 record, the
// only trace of the panic; with no inbound context its ids are all zero.
func TestDisabledServerSpanPanicKeepsRecord(t *testing.T) {
	env := sfSetup(t, []string{otelhttp.ScopeName})
	h := NewHTTPHandler(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {
		panic(errors.New("handler boom"))
	}), "panic-test")
	if recoverValue(func() {
		h.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/boom", nil))
	}) == nil {
		t.Fatal("the panic was not re-raised")
	}
	if s := sfSpanOfKind(env.spans.GetSpans(), trace.SpanKindServer); s != nil {
		t.Errorf("server span %q recorded", s.Name)
	}
	var got []sdklog.Record
	for _, r := range env.records(t) {
		if r.Body().AsString() == "handler boom" {
			got = append(got, r)
		}
	}
	if len(got) != 1 {
		t.Fatalf("%d records for the panic, want exactly 1", len(got))
	}
	if got[0].TraceID().IsValid() || got[0].SpanID().IsValid() {
		t.Errorf("record ids %s/%s, want all zero (no inbound context, disabled server span)", got[0].TraceID(), got[0].SpanID())
	}
}

// TestDisabledServerSpanMetricErrorType (SF4, README "Server metric with
// otelhttp's scope listed"): the server metric is still recorded, and a
// RecordFailure value on the disabled server span does not reach it: error.type
// is the status code, as with traces off.
func TestDisabledServerSpanMetricErrorType(t *testing.T) {
	env := sfSetup(t, []string{otelhttp.ScopeName}, WithMetricExporters("prometheus"), WithoutMetricsListener())
	defer env.stop(context.Background())
	h := NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		RecordFailure(r.Context(), &typedErr{"rejected"})
		w.WriteHeader(http.StatusInternalServerError)
	}), "metric-test")
	h.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/orders", nil))
	var rm metricdata.ResourceMetrics
	if err := collectInstalledMetrics(&rm); err != nil {
		t.Fatal(err)
	}
	var types []string
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			hist, ok := m.Data.(metricdata.Histogram[float64])
			if m.Name != "http.server.request.duration" || !ok {
				continue
			}
			for _, dp := range hist.DataPoints {
				v, _ := dp.Attributes.Value("error.type")
				types = append(types, v.Emit())
			}
		}
	}
	if len(types) != 1 || types[0] != "500" {
		t.Errorf("http.server.request.duration error.type values %q, want [\"500\"]", types)
	}
}

// TestTracerMatcherASCIINoAlloc (LOW 6 of the SFT4 review): an ASCII name is
// matched without allocating, and the filter hands out its one disabled
// tracer; a non-ASCII name still matches by character.
func TestTracerMatcherASCIINoAlloc(t *testing.T) {
	m := newTracerMatcher([]string{"github.com/microsoft/kiota-*", "parity.li?"})
	f := newScopeFilterProvider(nil, m)
	if n := testing.AllocsPerRun(200, func() { _ = m.disabled(kiotaHTTPScope) }); n != 0 {
		t.Errorf("disabled(ASCII name) allocates %.0f times per call, want 0", n)
	}
	if n := testing.AllocsPerRun(200, func() { _ = f.Tracer(kiotaHTTPScope) }); n != 0 {
		t.Errorf("filter Tracer(disabled ASCII name) allocates %.0f times per call, want 0", n)
	}
	if !m.disabled("parity.liè") || m.disabled("parity.lièè") || !newTracerMatcher([]string{"é*"}).disabled("été") {
		t.Error("non-ASCII names or patterns do not match by character")
	}
}

func BenchmarkTracerMatcherASCII(b *testing.B) {
	m := newTracerMatcher([]string{"github.com/microsoft/kiota-abstractions-go", "github.com/microsoft/kiota-*"})
	b.ReportAllocs()
	for i := 0; i < b.N; i++ {
		_ = m.disabled("go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp")
	}
}

// TestDisabledTracersLogAndExemplarIDs (SF3): a log record written under a
// disabled span, and a metric exemplar recorded there, carry the parent's ids.
func TestDisabledTracersLogAndExemplarIDs(t *testing.T) {
	env := sfSetup(t, []string{kiotaHTTPScope}, WithMetricExporters("prometheus"), WithoutMetricsListener())
	pctx, parent := otel.Tracer("app").Start(context.Background(), "parent")
	lctx, ks := otel.Tracer(kiotaHTTPScope).Start(pctx, "kiota")
	NewLogger("", false).InfoContext(lctx, "inside kiota")
	counter, err := otel.Meter("sf.exemplar").Int64Counter("sf.calls")
	if err != nil {
		t.Fatal(err)
	}
	counter.Add(lctx, 1)
	var rm metricdata.ResourceMetrics
	if err := collectInstalledMetrics(&rm); err != nil {
		t.Fatal(err)
	}
	ks.End()
	parent.End()
	want := parent.SpanContext()
	found := false
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			sum, ok := m.Data.(metricdata.Sum[int64])
			if m.Name != "sf.calls" || !ok {
				continue
			}
			for _, dp := range sum.DataPoints {
				for _, ex := range dp.Exemplars {
					found = true
					if trace.TraceID(ex.TraceID) != want.TraceID() || trace.SpanID(ex.SpanID) != want.SpanID() {
						t.Errorf("exemplar ids %x/%x, want the parent's %s/%s", ex.TraceID, ex.SpanID, want.TraceID(), want.SpanID())
					}
				}
			}
		}
	}
	if !found {
		t.Error("no exemplar recorded for sf.calls")
	}
	recs := env.records(t)
	n := 0
	for _, r := range recs {
		if r.Body().AsString() != "inside kiota" {
			continue
		}
		n++
		if r.TraceID() != want.TraceID() || r.SpanID() != want.SpanID() {
			t.Errorf("log record ids %s/%s, want the parent's", r.TraceID(), r.SpanID())
		}
	}
	if n != 1 {
		t.Errorf("%d records for the log call, want 1", n)
	}
}

// TestExclogSkipsDisabledSpan (SF4, SF-D12): an instrumentation wrapped by
// exclog writes no failure record for a disabled tracer's span; the off twin
// (the same tracer not listed) writes one, with its own span's ids.
func TestExclogSkipsDisabledSpan(t *testing.T) {
	for _, listed := range []bool{true, false} {
		t.Run(map[bool]string{true: "on", false: "off"}[listed], func(t *testing.T) {
			var patterns []string
			if listed {
				patterns = []string{"lib.wrapped"}
			}
			env := sfSetup(t, patterns)
			tp := exclog.TracerProvider(otel.GetTracerProvider())
			pctx, parent := otel.Tracer("app").Start(context.Background(), "parent")
			_, s := tp.Tracer("lib.wrapped").Start(pctx, "op")
			s.RecordError(errors.New("library failure"))
			s.End()
			parent.End()
			var got []sdklog.Record
			for _, r := range env.records(t) {
				if r.Body().AsString() == "library failure" {
					got = append(got, r)
				}
			}
			if listed {
				if scopefilter.IsDisabled(s) == false {
					t.Errorf("exclog wrapped the disabled span (%T)", s)
				}
				if len(got) != 0 {
					t.Errorf("%d records under a disabled tracer, want 0", len(got))
				}
				return
			}
			if len(got) != 1 {
				t.Fatalf("%d records, want 1 (off twin)", len(got))
			}
			if got[0].SpanID() != s.SpanContext().SpanID() {
				t.Errorf("record span id %s, want the library span's %s", got[0].SpanID(), s.SpanContext().SpanID())
			}
		})
	}
}

// TestFailureAPIsUnderDisabledTracer (SF4, SF-D12): WithSpan and RecordFailure
// given a disabled tracer's span write exactly one record each, with the
// parent's ids, and mark neither the parent span nor the HTTP server metric's
// error.type the parent's context carries.
func TestFailureAPIsUnderDisabledTracer(t *testing.T) {
	env := sfSetup(t, []string{"lib.disabled"})
	lib := otel.Tracer("lib.disabled")
	pctx, parent := otel.Tracer("app").Start(context.Background(), "parent")
	holder := &httpFailureHolder{server: parent.SpanContext()}
	pctx = context.WithValue(pctx, httpFailureKey{}, holder)

	err := WithSpan(pctx, lib, "with-span", func(context.Context) error { return errors.New("with-span failure") })
	if err == nil || err.Error() != "with-span failure" {
		t.Fatalf("WithSpan returned %v", err)
	}
	panicked := recoverValue(func() {
		_ = WithSpan(pctx, lib, "with-span-panic", func(context.Context) error { panic(errors.New("panic failure")) })
	})
	if panicked == nil {
		t.Error("the panic was not re-raised")
	}
	dctx, ds := lib.Start(pctx, "disabled")
	RecordFailure(dctx, errors.New("handled failure"))
	ds.End()
	parent.End()

	if typ := holder.get(); typ != "" {
		t.Errorf("HTTP server error.type = %q, want unset", typ)
	}
	p := sfSpanNamed(env.spans.GetSpans(), "parent")
	if p == nil {
		t.Fatal("parent not recorded")
	}
	if p.Status.Code != codes.Unset || len(p.Attributes) != 0 {
		t.Errorf("parent marked: status %v attributes %v", p.Status.Code, p.Attributes)
	}
	recs := env.records(t)
	for _, body := range []string{"with-span failure", "panic failure", "handled failure"} {
		n := 0
		for _, r := range recs {
			if r.Body().AsString() != body {
				continue
			}
			n++
			if r.TraceID() != parent.SpanContext().TraceID() || r.SpanID() != parent.SpanContext().SpanID() {
				t.Errorf("%q record ids %s/%s, want the parent's", body, r.TraceID(), r.SpanID())
			}
			if r.Severity() != otellog.SeverityError {
				t.Errorf("%q record severity %v", body, r.Severity())
			}
		}
		if n != 1 {
			t.Errorf("%d records for %q, want 1", n, body)
		}
	}
}

// TestDisabledTracersSlogUnaffected (SF4): the helper's log handler itself is
// not a tracer and keeps writing under a disabled span (no log loss).
func TestDisabledTracersSlogUnaffected(t *testing.T) {
	env := sfSetup(t, []string{"*"})
	ctx, s := otel.Tracer("anything").Start(context.Background(), "x")
	slog.New(NewSlogHandler()).WarnContext(ctx, "still logged")
	s.End()
	n := 0
	for _, r := range env.records(t) {
		if r.Body().AsString() == "still logged" {
			n++
			if r.TraceID().IsValid() {
				t.Errorf("record carries trace id %s under a root disabled span", r.TraceID())
			}
		}
	}
	if n != 1 {
		t.Errorf("%d records, want 1", n)
	}
}
