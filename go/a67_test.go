package otelhelper

import (
	"context"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/embedded"
	"go.opentelemetry.io/otel/trace/noop"
)

// recordingProvider is an SDK provider with a synchronous in-memory exporter.
func recordingProvider(t *testing.T, sampler sdktrace.Sampler) (*sdktrace.TracerProvider, *tracetest.InMemoryExporter) {
	t.Helper()
	exp := tracetest.NewInMemoryExporter()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp), sdktrace.WithSampler(sampler))
	t.Cleanup(func() { _ = tp.Shutdown(context.Background()) })
	return tp, exp
}

// installGlobals sets the global provider and the W3C propagator for one test.
func installGlobals(t *testing.T, tp trace.TracerProvider) {
	t.Helper()
	prevTP, prevProp := otel.GetTracerProvider(), otel.GetTextMapPropagator()
	otel.SetTracerProvider(tp)
	otel.SetTextMapPropagator(propagation.TraceContext{})
	t.Cleanup(func() {
		otel.SetTracerProvider(prevTP)
		otel.SetTextMapPropagator(prevProp)
	})
}

// propagatedContext is a span context with no span of this process behind it.
func propagatedContext(flags trace.TraceFlags) trace.SpanContext {
	return trace.NewSpanContext(trace.SpanContextConfig{
		TraceID:    trace.TraceID{0x0a, 0xf7, 0x65, 0x19, 1},
		SpanID:     trace.SpanID{0xb7, 0xad, 0x6b, 1},
		TraceFlags: flags,
	})
}

// TestNewHTTPTransportParentProvider (A67): the client span comes from the
// provider of the parent span, sampled or not, and from the global one when
// the parent has no real provider. A context that holds only a span context (an extracted
// traceparent) used to give no span, because its span reports a no-op provider.
func TestNewHTTPTransportParentProvider(t *testing.T) {
	const global, second = "global", "second"
	sampled := propagatedContext(trace.FlagsSampled)
	for _, tc := range []struct {
		name string
		// secondSampler is the sampler of the application's own provider.
		secondSampler sdktrace.Sampler
		parent        func(second trace.TracerProvider) context.Context
		tracesOff     bool
		recordedBy    string // "" = no client span anywhere
		remoteParent  bool
		wantSampled   bool
	}{
		{
			name: "remote parent",
			parent: func(trace.TracerProvider) context.Context {
				return trace.ContextWithRemoteSpanContext(context.Background(), sampled)
			},
			recordedBy: global, remoteParent: true, wantSampled: true,
		},
		{
			name: "context-only local parent",
			parent: func(trace.TracerProvider) context.Context {
				return trace.ContextWithSpanContext(context.Background(), sampled)
			},
			recordedBy: global, wantSampled: true,
		},
		{
			name: "span of the no-op provider under an SDK span",
			parent: func(second trace.TracerProvider) context.Context {
				ctx, _ := second.Tracer("app").Start(context.Background(), "parent")
				ctx, _ = noop.NewTracerProvider().Tracer("lib").Start(ctx, "ignored")
				return ctx
			},
			recordedBy: global, wantSampled: true,
		},
		{
			name: "sampled SDK parent of a second provider",
			parent: func(second trace.TracerProvider) context.Context {
				ctx, _ := second.Tracer("app").Start(context.Background(), "parent")
				return ctx
			},
			recordedBy: second, wantSampled: true,
		},
		{
			// The global sampler ignores the parent: taking the global
			// provider here would record the span.
			name:          "unsampled SDK parent of a second provider",
			secondSampler: sdktrace.NeverSample(),
			parent: func(second trace.TracerProvider) context.Context {
				ctx, _ := second.Tracer("app").Start(context.Background(), "parent")
				return ctx
			},
		},
		{
			name:       "no parent",
			parent:     func(trace.TracerProvider) context.Context { return context.Background() },
			recordedBy: global, wantSampled: true,
		},
		{
			name: "traces disabled, remote parent passed through",
			parent: func(trace.TracerProvider) context.Context {
				return trace.ContextWithRemoteSpanContext(context.Background(), sampled)
			},
			tracesOff: true, wantSampled: true,
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if tc.secondSampler == nil {
				tc.secondSampler = sdktrace.AlwaysSample()
			}
			globalTP, globalExp := recordingProvider(t, sdktrace.AlwaysSample())
			secondTP, secondExp := recordingProvider(t, tc.secondSampler)
			if tc.tracesOff {
				installGlobals(t, noop.NewTracerProvider()) // what Setup installs with traces off
			} else {
				installGlobals(t, globalTP)
			}
			var sent trace.SpanContext
			backend := httptest.NewServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
				sent = trace.SpanContextFromContext(propagation.TraceContext{}.Extract(context.Background(), propagation.HeaderCarrier(r.Header)))
			}))
			defer backend.Close()

			ctx := tc.parent(secondTP)
			parent := trace.SpanContextFromContext(ctx)
			req, err := http.NewRequestWithContext(ctx, http.MethodGet, backend.URL+"/orders", nil)
			if err != nil {
				t.Fatal(err)
			}
			resp, err := (&http.Client{Transport: NewHTTPTransport(nil)}).Do(req)
			if err != nil {
				t.Fatal(err)
			}
			resp.Body.Close()

			got := map[string]tracetest.SpanStubs{global: globalExp.GetSpans(), second: secondExp.GetSpans()}
			for provider, spans := range got {
				want := 0
				if provider == tc.recordedBy {
					want = 1
				}
				if len(spans) != want {
					t.Fatalf("%s provider recorded %d spans, want %d", provider, len(spans), want)
				}
			}
			if !sent.IsValid() || sent.IsSampled() != tc.wantSampled {
				t.Errorf("traceparent sent: %v, want a valid one with sampled=%v", sent, tc.wantSampled)
			}
			if parent.IsValid() && sent.TraceID() != parent.TraceID() {
				t.Errorf("trace id sent = %s, want the parent's %s", sent.TraceID(), parent.TraceID())
			}
			if tc.tracesOff && sent.SpanID() != parent.SpanID() {
				t.Errorf("span id sent = %s, want the inbound %s", sent.SpanID(), parent.SpanID())
			}
			if tc.recordedBy == "" {
				return
			}
			span := got[tc.recordedBy][0]
			if span.SpanKind != trace.SpanKindClient {
				t.Errorf("kind = %v, want CLIENT", span.SpanKind)
			}
			if span.Parent.SpanID() != parent.SpanID() || span.Parent.IsRemote() != tc.remoteParent {
				t.Errorf("parent = %s (remote %v), want %s (remote %v)", span.Parent.SpanID(), span.Parent.IsRemote(), parent.SpanID(), tc.remoteParent)
			}
			if sent.SpanID() != span.SpanContext.SpanID() || sent.TraceID() != span.SpanContext.TraceID() {
				t.Errorf("traceparent sent = %s-%s, want the client span %s-%s", sent.TraceID(), sent.SpanID(), span.SpanContext.TraceID(), span.SpanContext.SpanID())
			}
		})
	}
}

// TestNewHTTPHandlerParentProvider (A67): otelhttp's server handler picks the
// provider as its transport does, from the span already in the request
// context. One put there by an outer middleware that only extracted the
// headers must not drop the SERVER span.
func TestNewHTTPHandlerParentProvider(t *testing.T) {
	sampled := propagatedContext(trace.FlagsSampled)
	for _, tc := range []struct {
		name       string
		withHeader bool
		second     bool // an SDK span of another provider is in the context
	}{
		{name: "context-only parent"},
		{name: "context-only parent and traceparent header", withHeader: true},
		{name: "SDK parent of a second provider", second: true},
		{name: "SDK parent of a second provider and traceparent header", second: true, withHeader: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			globalTP, globalExp := recordingProvider(t, sdktrace.AlwaysSample())
			secondTP, secondExp := recordingProvider(t, sdktrace.AlwaysSample())
			installGlobals(t, globalTP)
			ctx := trace.ContextWithRemoteSpanContext(context.Background(), sampled)
			want, other := globalExp, secondExp
			if tc.second {
				ctx, _ = secondTP.Tracer("app").Start(context.Background(), "outer")
				want, other = secondExp, globalExp
			}
			parent := trace.SpanContextFromContext(ctx)
			req := httptest.NewRequest(http.MethodGet, "/orders", nil).WithContext(ctx)
			if tc.withHeader {
				propagation.TraceContext{}.Inject(trace.ContextWithSpanContext(context.Background(), sampled), propagation.HeaderCarrier(req.Header))
				parent = sampled
			}
			NewHTTPHandler(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}), "").ServeHTTP(httptest.NewRecorder(), req)
			spans := want.GetSpans()
			if len(spans) != 1 || len(other.GetSpans()) != 0 {
				t.Fatalf("got %d spans on the expected provider and %d on the other, want 1 and 0", len(spans), len(other.GetSpans()))
			}
			if s := spans[0]; s.SpanKind != trace.SpanKindServer || s.Parent.SpanID() != parent.SpanID() || s.Parent.TraceID() != parent.TraceID() {
				t.Errorf("span kind %v parent %s-%s, want SERVER under %s-%s", s.SpanKind, s.Parent.TraceID(), s.Parent.SpanID(), parent.TraceID(), parent.SpanID())
			}
		})
	}
}

// TestNewHTTPHandlerContextOnlyParentKeepsMultipartForm (A67): net/http
// removes a form's temp files through the request it passed in, so a form
// parsed by the handler must reach that request, also when it panics.
func TestNewHTTPHandlerContextOnlyParentKeepsMultipartForm(t *testing.T) {
	tp, _ := recordingProvider(t, sdktrace.AlwaysSample())
	installGlobals(t, tp)
	var body strings.Builder
	form := multipart.NewWriter(&body)
	if err := form.WriteField("a", "1"); err != nil {
		t.Fatal(err)
	}
	if err := form.Close(); err != nil {
		t.Fatal(err)
	}
	for _, panics := range []bool{false, true} {
		req := httptest.NewRequest(http.MethodPost, "/upload", strings.NewReader(body.String()))
		req.Header.Set("Content-Type", form.FormDataContentType())
		req = req.WithContext(trace.ContextWithRemoteSpanContext(req.Context(), propagatedContext(trace.FlagsSampled)))
		h := NewHTTPHandler(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
			if err := r.ParseMultipartForm(1 << 10); err != nil {
				t.Error(err)
			}
			if panics {
				panic(http.ErrAbortHandler)
			}
		}), "")
		func() {
			defer func() { _ = recover() }()
			h.ServeHTTP(httptest.NewRecorder(), req)
		}()
		if req.MultipartForm == nil {
			t.Errorf("panics=%v: the parsed form did not reach the caller's request", panics)
		}
	}
}

// tenantProvider is an application's own provider: its spans report it, not
// the SDK provider behind it. The slice makes the type non-comparable: ==
// between two interfaces holding it panics.
type tenantProvider struct {
	embedded.TracerProvider
	sdk     trace.TracerProvider
	tenants []string
}

func (p tenantProvider) Tracer(name string, opts ...trace.TracerOption) trace.Tracer {
	return tenantTracer{Tracer: p.sdk.Tracer(name, opts...), provider: p}
}

type tenantTracer struct {
	trace.Tracer
	provider tenantProvider
}

func (t tenantTracer) Start(ctx context.Context, name string, opts ...trace.SpanStartOption) (context.Context, trace.Span) {
	ctx, span := t.Tracer.Start(ctx, name, opts...)
	span = tenantSpan{Span: span, provider: t.provider}
	return trace.ContextWithSpan(ctx, span), span
}

type tenantSpan struct {
	trace.Span
	provider tenantProvider
}

func (s tenantSpan) TracerProvider() trace.TracerProvider { return s.provider }

// clientCall sends one request with ctx through NewHTTPTransport and returns
// the traceparent header it carried.
func clientCall(t *testing.T, ctx context.Context) string {
	t.Helper()
	sent := ""
	rt := NewHTTPTransport(roundTripFunc(func(r *http.Request) (*http.Response, error) {
		sent = r.Header.Get("traceparent")
		return &http.Response{StatusCode: http.StatusOK, Body: http.NoBody, Request: r}, nil
	}))
	resp, err := rt.RoundTrip(httptest.NewRequest(http.MethodGet, "http://backend.example/orders", nil).WithContext(ctx))
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	return sent
}

// serverCall serves one request for path with ctx through NewHTTPHandler and
// returns the context the application's handler got.
func serverCall(ctx context.Context, path string) context.Context {
	var seen context.Context
	NewHTTPHandler(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) { seen = r.Context() }), "").
		ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, path, nil).WithContext(ctx))
	return seen
}

// TestHTTPSpansStayWithAWrappedProvider (A67 review B1): a parent from an
// application provider that is not an SDK type keeps its children, whatever
// the global provider is. A non-comparable provider type does not panic, also
// when the global one has the same type.
func TestHTTPSpansStayWithAWrappedProvider(t *testing.T) {
	for _, global := range []string{"sdk", "no-op", "same non-comparable type"} {
		for _, side := range []string{"client", "server"} {
			t.Run(side+" with global "+global, func(t *testing.T) {
				globalTP, globalExp := recordingProvider(t, sdktrace.AlwaysSample())
				tenantSDK, tenantExp := recordingProvider(t, sdktrace.AlwaysSample())
				switch global {
				case "sdk":
					installGlobals(t, globalTP)
				case "no-op":
					installGlobals(t, noop.NewTracerProvider())
				default:
					installGlobals(t, tenantProvider{sdk: globalTP, tenants: []string{"default"}})
				}
				ctx, parent := tenantProvider{sdk: tenantSDK, tenants: []string{"a"}}.Tracer("app").Start(context.Background(), "parent")
				if side == "client" {
					clientCall(t, ctx)
				} else {
					serverCall(ctx, "/orders")
				}
				spans := tenantExp.GetSpans()
				if len(spans) != 1 || len(globalExp.GetSpans()) != 0 {
					t.Fatalf("wrapped provider recorded %d spans and the global one %d, want 1 and 0", len(spans), len(globalExp.GetSpans()))
				}
				if spans[0].Parent.SpanID() != parent.SpanContext().SpanID() {
					t.Errorf("parent = %s, want %s", spans[0].Parent.SpanID(), parent.SpanContext().SpanID())
				}
			})
		}
	}
}

// TestHTTPSpansUnsampledPropagatedParent (A67): with the helper's default
// sampler an unsampled propagated parent stays unsampled, and says so downstream.
func TestHTTPSpansUnsampledPropagatedParent(t *testing.T) {
	tp, exp := recordingProvider(t, sdktrace.ParentBased(sdktrace.AlwaysSample()))
	installGlobals(t, tp)
	parent := propagatedContext(0)
	ctx := trace.ContextWithRemoteSpanContext(context.Background(), parent)
	carrier := propagation.HeaderCarrier{}
	propagation.TraceContext{}.Inject(serverCall(ctx, "/orders"), carrier)
	for side, sent := range map[string]string{"client": clientCall(t, ctx), "server": carrier.Get("traceparent")} {
		if !strings.HasPrefix(sent, "00-"+parent.TraceID().String()+"-") || !strings.HasSuffix(sent, "-00") {
			t.Errorf("%s: traceparent = %q, want trace %s with flags 00", side, sent, parent.TraceID())
		}
	}
	if n := len(exp.GetSpans()); n != 0 {
		t.Errorf("%d spans exported, want 0", n)
	}
}

// TestNewHTTPHandlerContextOnlyParentContext (A67): the handler's context
// holds the SDK SERVER span itself, not the helper's stand-in for the parent,
// and everything the outer middleware put there.
func TestNewHTTPHandlerContextOnlyParentContext(t *testing.T) {
	tp, exp := recordingProvider(t, sdktrace.AlwaysSample())
	installGlobals(t, tp)
	type key struct{}
	member, err := baggage.NewMember("tenant", "a")
	if err != nil {
		t.Fatal(err)
	}
	bag, err := baggage.New(member)
	if err != nil {
		t.Fatal(err)
	}
	ctx := trace.ContextWithRemoteSpanContext(context.Background(), propagatedContext(trace.FlagsSampled))
	ctx = baggage.ContextWithBaggage(context.WithValue(ctx, key{}, "kept"), bag)
	seen := serverCall(ctx, "/orders")
	span, ok := trace.SpanFromContext(seen).(sdktrace.ReadOnlySpan)
	if !ok {
		t.Fatalf("span in the handler is %T, want the SDK span", trace.SpanFromContext(seen))
	}
	if spans := exp.GetSpans(); len(spans) != 1 || span.SpanKind() != trace.SpanKindServer || !span.SpanContext().Equal(spans[0].SpanContext) {
		t.Errorf("span in the handler (%v, %v) is not the one exported SERVER span", span.SpanKind(), span.SpanContext().SpanID())
	}
	if seen.Value(key{}) != "kept" || baggage.FromContext(seen).Member("tenant").Value() != "a" {
		t.Errorf("context value %v, baggage %q: want both kept", seen.Value(key{}), baggage.FromContext(seen))
	}
}

// TestNewHTTPHandlerContextOnlyParentTracesOff (A67): with a no-op global
// provider the application sees the propagated SpanContext unchanged.
func TestNewHTTPHandlerContextOnlyParentTracesOff(t *testing.T) {
	installGlobals(t, noop.NewTracerProvider())
	for _, remote := range []bool{true, false} {
		parent := propagatedContext(trace.FlagsSampled).WithRemote(remote)
		seen := serverCall(trace.ContextWithSpanContext(context.Background(), parent), "/orders")
		if got := trace.SpanContextFromContext(seen); !got.Equal(parent) {
			t.Errorf("remote=%v: SpanContext in the handler = %+v, want %+v", remote, got, parent)
		}
	}
}

// TestNewHTTPHandlerContextOnlyParentHealthPath (A67): a probe whose context
// was extracted by an outer middleware is still dropped by the helper's sampler.
func TestNewHTTPHandlerContextOnlyParentHealthPath(t *testing.T) {
	tp, exp := recordingProvider(t, newHealthSampler(sdktrace.ParentBased(sdktrace.AlwaysSample()), DefaultHealthPaths()))
	installGlobals(t, tp)
	ctx := trace.ContextWithRemoteSpanContext(context.Background(), propagatedContext(trace.FlagsSampled))
	serverCall(ctx, "/healthz")
	if n := len(exp.GetSpans()); n != 0 {
		t.Errorf("health path: %d spans, want 0", n)
	}
	serverCall(ctx, "/orders") // the same sampler records any other path
	if n := len(exp.GetSpans()); n != 1 {
		t.Errorf("other path: %d spans, want 1", n)
	}
}
