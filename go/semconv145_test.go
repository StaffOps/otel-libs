package otelhelper

// specs/semconv-v1.45, tasks SM2 (Go part), SM3 and SM17: otel v1.48.0 and
// contrib v0.73.0 (SV1, SV2, SV14, SV15).

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/propagation"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
	"google.golang.org/protobuf/types/known/emptypb"
)

// ── SV14: no inbound query value reaches telemetry ─────────────────────────

func TestRedactServerQuery(t *testing.T) {
	for raw, want := range map[string]string{
		"page=2":                       "page=REDACTED",
		"access_token=s&page=2":        "access_token=REDACTED&page=REDACTED",
		"filter[a]=1&a.b~c_d-e=2":      "filter[a]=REDACTED&a.b~c_d-e=REDACTED",
		"a%5B0%5D=1":                   "a%5B0%5D=REDACTED",
		"a=b=c":                        "a=REDACTED",
		"a==s":                         "a=REDACTED",
		"token":                        "REDACTED",
		"flag=":                        "REDACTED",
		"c2VjcmV0LXRva2Vu=":            "REDACTED", // S2: padded base64
		"c2VjcmV0LXRva2Vu==":           "REDACTED",
		"a;secretvalue=1":              "REDACTED", // S2: ";" as a separator
		"x=1;token=s":                  "x=REDACTED",
		"a?secret=1":                   "REDACTED",
		"=s":                           "REDACTED",
		"a=1&&b=2":                     "a=REDACTED&REDACTED&b=REDACTED",
		"%zz=1":                        "REDACTED",
		"a%=1":                         "REDACTED",
		"token%3Dsecret=1":             "REDACTED", // the client encoded the query twice
		"a%26token%3Dsecret=1":         "REDACTED",
		"token%253Dsecret=1":           "REDACTED",
		"a%3Bsecret=1":                 "REDACTED",
		"sec ret=1":                    "REDACTED",
		"sec+ret=1":                    "REDACTED",
		"s\xff=1":                      "REDACTED",
		"é=1":                          "REDACTED",
		strings.Repeat("n", 64) + "=1": strings.Repeat("n", 64) + "=REDACTED",
		strings.Repeat("n", 65) + "=1": "REDACTED",
	} {
		if got := redactServerQuery(raw); got != want {
			t.Errorf("redactServerQuery(%q) = %q, want %q", raw, got, want)
		}
	}
}

// seenText collects every text a sampler, a processor or a sink was given.
type seenText struct {
	mu sync.Mutex
	b  strings.Builder
}

func (s *seenText) add(where string, v ...any) {
	s.mu.Lock()
	defer s.mu.Unlock()
	fmt.Fprintln(&s.b, append([]any{where}, v...)...)
}

func (s *seenText) attrs(where string, kvs []attribute.KeyValue) {
	for _, kv := range kvs {
		s.add(where, string(kv.Key), kv.Value.String())
	}
}

func (s *seenText) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

type recordingSampler struct {
	sdktrace.Sampler
	seen *seenText
}

func (r recordingSampler) ShouldSample(p sdktrace.SamplingParameters) sdktrace.SamplingResult {
	r.seen.add("sampler name", p.Name)
	r.seen.attrs("sampler", p.Attributes)
	return r.Sampler.ShouldSample(p)
}

type recordingProcessor struct{ seen *seenText }

func (r recordingProcessor) span(where string, s sdktrace.ReadOnlySpan) {
	r.seen.add(where, s.Name(), s.Status().Description, s.SpanContext().TraceState().String())
	r.seen.attrs(where, s.Attributes())
	for _, e := range s.Events() {
		r.seen.add(where+" event", e.Name)
		r.seen.attrs(where+" event", e.Attributes)
	}
	for _, l := range s.Links() {
		r.seen.attrs(where+" link", l.Attributes)
	}
}
func (r recordingProcessor) OnStart(_ context.Context, s sdktrace.ReadWriteSpan) { r.span("start", s) }
func (r recordingProcessor) OnEnd(s sdktrace.ReadOnlySpan)                       { r.span("end", s) }
func (recordingProcessor) Shutdown(context.Context) error                        { return nil }
func (recordingProcessor) ForceFlush(context.Context) error                      { return nil }

func metricText(t *testing.T, reader *sdkmetric.ManualReader, seen *seenText) {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			if h, ok := m.Data.(metricdata.Histogram[float64]); ok {
				for _, p := range h.DataPoints {
					seen.attrs(m.Name, p.Attributes.ToSlice())
					for _, e := range p.Exemplars {
						seen.attrs(m.Name+" exemplar", e.FilteredAttributes)
					}
				}
			}
			if h, ok := m.Data.(metricdata.Histogram[int64]); ok {
				for _, p := range h.DataPoints {
					seen.attrs(m.Name, p.Attributes.ToSlice())
				}
			}
		}
	}
}

// TestNewHTTPHandlerQueryValuesNeverRecorded is the SV14 sweep: raw request
// lines on a real net/http server, with and without a traceparent, sampled and
// not, and every text given to a sampler, a processor, an exporter, a metric
// point, the OTel error handler or the helper's diagnostics.
// OTEL_SEMCONV_STABILITY_OPT_IN=http/dup (which older otelhttp versions read)
// changes nothing.
func TestNewHTTPHandlerQueryValuesNeverRecorded(t *testing.T) {
	const secret = "s3cr3tvalue"
	targets := []string{
		"/orders?token=" + secret, "/orders?code=" + secret + "&state=" + secret,
		"/orders?" + secret,
		"/orders?" + secret + "=", "/orders?" + secret + "==",
		"/orders?c2VjcmV0LXRva2Vu=", // S2
		"/orders?a;secretvalue=1",   // S2
		"/orders?x=1;token=" + secret, "/orders?x;token=" + secret + "&y=1", "/orders?x;sig=" + secret,
		"/orders?a?token=" + secret, "/orders??token=" + secret, "/orders?&&token=" + secret,
		"/orders?=" + secret, "/orders?a==" + secret, "/orders?%zz=" + secret, "/orders?%zz" + secret + "=1",
		"/orders?token%3D" + secret, "/orders?token%3D" + secret + "=1", "/orders?a%26token%3D" + secret + "%26b=1",
		"/orders?token%253D" + secret + "=1", "/orders?a=%zz" + secret, "/orders?\xff" + secret + "=1", "/orders?a=\xff" + secret,
		"/orders?sig=ok&token=" + secret + "#" + secret,
		"http://other.example/orders?token=" + secret, "foo:bar?token=" + secret,
		"/healthz?token=" + secret,
	}
	for _, name := range RedactedQueryParams() {
		targets = append(targets, "/orders?"+name+"="+secret, "/orders?x=1&"+name+"="+secret+"&y=2")
	}
	for _, optIn := range []string{"", "http/dup"} {
		for _, sampled := range []bool{true, false} {
			t.Run(fmt.Sprintf("optin=%s sampled=%v", optIn, sampled), func(t *testing.T) {
				t.Setenv(envSemconvOptIn, optIn)
				resetHTTPOptIn(t)
				t.Setenv(EnvHTTPOptInMetrics, "true")
				diag := captureDiag(t)
				seen := &seenText{}
				prevHandler := otel.GetErrorHandler()
				otel.SetErrorHandler(otel.ErrorHandlerFunc(func(err error) { seen.add("otel error", err) }))
				defer otel.SetErrorHandler(prevHandler)
				exp := tracetest.NewInMemoryExporter()
				base := sdktrace.ParentBased(sdktrace.AlwaysSample())
				if !sampled {
					base = sdktrace.NeverSample()
				}
				tp := sdktrace.NewTracerProvider(sdktrace.WithSampler(recordingSampler{newHealthSampler(base, DefaultHealthPaths()), seen}),
					sdktrace.WithSpanProcessor(recordingProcessor{seen}), sdktrace.WithSyncer(exp))
				defer func() { _ = tp.Shutdown(context.Background()) }()
				installGlobals(t, tp)
				reader := inMemoryMetrics(t)
				served := 0
				srv := httptest.NewServer(NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
					served++
					if r.URL.RawQuery == "" {
						t.Errorf("%q: the handler got no query", r.RequestURI)
					}
					w.WriteHeader(http.StatusInternalServerError)
				}), "op"))
				defer srv.Close()
				sent := 0
				for _, target := range targets {
					for _, header := range []string{"", "traceparent: 00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01\r\n"} {
						conn, err := net.Dial("tcp", srv.Listener.Addr().String())
						if err != nil {
							t.Fatal(err)
						}
						fmt.Fprintf(conn, "GET %s HTTP/1.1\r\nHost: shop.example\r\n%sConnection: close\r\n\r\n", target, header)
						res, err := http.ReadResponse(bufio.NewReader(conn), nil)
						if err != nil {
							t.Fatal(err)
						}
						_ = conn.Close()
						if res.StatusCode != http.StatusInternalServerError {
							t.Errorf("%q: status %d: the request did not reach the handler", target, res.StatusCode)
						}
						sent++
					}
				}
				srv.Close() // waits for the handlers, so every span has ended
				metricText(t, reader, seen)
				seen.add("diagnostics", diag.String())
				text := seen.String()
				for _, leak := range []string{secret, "c2VjcmV0LXRva2Vu", "secretvalue"} {
					for _, line := range strings.Split(text, "\n") {
						if strings.Contains(line, leak) {
							t.Errorf("%q recorded: %s", leak, line)
						}
					}
				}
				if served != sent || !strings.Contains(text, "sampler url.query token=REDACTED") || !strings.Contains(text, "http.server.request.duration") {
					t.Errorf("the sweep saw nothing: served %d of %d", served, sent)
				}
				wantSpans := 0
				if sampled {
					wantSpans = sent - 2 // /healthz, twice
				}
				if n := len(exp.GetSpans()); n != wantSpans {
					t.Errorf("exported %d spans, want %d", n, wantSpans)
				}
			})
		}
	}
}

// The redaction rebuilds the start options: everything else otelhttp passes is
// kept, and a request without a query is passed as it is.
func TestServerTracerKeepsStartOptions(t *testing.T) {
	tp, exp := recordingProvider(t, sdktrace.AlwaysSample())
	installGlobals(t, tp)
	start := time.Unix(1700000000, 0)
	link := trace.Link{SpanContext: propagatedContext(trace.FlagsSampled)}
	ctx := trace.ContextWithRemoteSpanContext(context.Background(), propagatedContext(trace.FlagsSampled))
	opts := []trace.SpanStartOption{
		trace.WithAttributes(attribute.String("url.path", "/o"), urlQueryKey.String("a=1")), trace.WithSpanKind(trace.SpanKindServer),
		trace.WithTimestamp(start), trace.WithLinks(link), trace.WithNewRoot(),
	}
	// Outside NewHTTPHandler (no provider in the context): the global one.
	_, span := serverProvider{}.Tracer("scope", trace.WithInstrumentationVersion("9")).Start(ctx, "GET", opts...)
	if _, ok := span.(sdktrace.ReadOnlySpan); !ok {
		t.Errorf("span is %T, want the SDK span itself", span)
	}
	span.End()
	s := exp.GetSpans()[0]
	if s.Parent.IsValid() || s.SpanKind != trace.SpanKindServer || !s.StartTime.Equal(start) || len(s.Links) != 1 ||
		s.InstrumentationScope.Name != "scope" || s.InstrumentationScope.Version != "9" {
		t.Errorf("start options lost: %+v", s)
	}
	if q, _ := spanAttr(s, "url.query"); q != "a=REDACTED" {
		t.Errorf("url.query = %q", q)
	}
	if p, _ := spanAttr(s, "url.path"); p != "/o" {
		t.Errorf("url.path = %q", p)
	}
	plain := []trace.SpanStartOption{trace.WithAttributes(attribute.String("url.path", "/o"))}
	if got := redactServerStart(plain); &got[0] != &plain[0] {
		t.Error("no url.query: the same options")
	}
}

// What B27 warns about, pinned: an application's own otelhttp handler exports
// the values. If this fails, upstream redacts more and B27 can be relaxed.
func TestOwnOtelhttpHandlerStillExportsQueryValues(t *testing.T) {
	exp, _ := httpErrorTracing(t)
	otelhttp.NewHandler(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}), "own").
		ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/o?access_token=leaks&sig=hidden", nil))
	if q, _ := spanAttr(serverSpans(exp)[0], "url.query"); q != "access_token=leaks&sig=REDACTED" {
		t.Errorf("url.query = %q", q)
	}
}

// The documented exception of the sweep (SV14, README "limits"): a panic value
// is the application's text. When a handler panics with an error that quotes the
// request URL, the SDK writes it in the span's exception event, query included,
// as before otelhttp v0.73.0. url.query itself stays redacted.
func TestNewHTTPHandlerPanicTextIsNotRedacted(t *testing.T) {
	exp, _ := httpErrorTracing(t)
	h := NewHTTPHandler(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		panic(fmt.Errorf("cannot serve %s", r.URL))
	}), "")
	func() {
		defer func() { _ = recover() }()
		h.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/o?token=s3cr3t", nil))
	}()
	s := serverSpans(exp)[0]
	if q, _ := spanAttr(s, "url.query"); q != "token=REDACTED" {
		t.Errorf("url.query = %q", q)
	}
	if len(s.Events) != 1 {
		t.Fatalf("events = %v, want the SDK's exception event", s.Events)
	}
	set := attribute.NewSet(s.Events[0].Attributes...)
	if v, _ := set.Value("exception.message"); v.AsString() != "cannot serve /o?token=s3cr3t" {
		t.Errorf("exception.message = %q: if it is redacted now, update the README limits and SV14", v.AsString())
	}
}

// TestRedactServerQueryBound: at most maxServerQuery bytes, cut between parts.
func TestRedactServerQueryBound(t *testing.T) {
	long := strings.Repeat("n", maxQueryParamName)
	for _, part := range []string{"&", "a&", "a=1&", "=&", "a==&", long + "=1&", "%zz=s3cr3t&", "a=s3cr3t&"} {
		for _, repeat := range []int{1, 100, 1 << 20 / len(part)} {
			got := redactServerQuery(strings.Repeat(part, repeat))
			if len(got) > maxServerQuery {
				t.Fatalf("%q x %d: %d bytes", part, repeat, len(got))
			}
			name, _, _ := strings.Cut(strings.TrimSuffix(part, "&"), "=")
			for _, p := range strings.Split(got, "&") {
				if p != "REDACTED" && p != name+"=REDACTED" {
					t.Fatalf("%q x %d: part %q is neither whole nor hidden", part, repeat, p)
				}
			}
			if repeat > 1000 && (len(got) < maxServerQuery-maxQueryParamName-20 || !strings.HasSuffix(got, "&REDACTED")) {
				t.Errorf("%q x %d: %d bytes ending in %q", part, repeat, len(got), got[len(got)-12:])
			}
		}
	}
	// Every length around the cut, one long name moving through it.
	for n := 1; n < 400; n++ {
		if got := redactServerQuery(strings.Repeat("a=1&", n) + long + "=s3cr3t"); len(got) > maxServerQuery || strings.Contains(got, "s3cr3t") {
			t.Fatalf("n=%d: %d bytes: %s", n, len(got), got)
		}
	}
	if got := redactServerQuery(strings.Repeat("=", 1<<20)); got != "REDACTED" {
		t.Errorf("1 MB of =: %d bytes", len(got))
	}
}

// otlpReceiver is a gRPC server with grpc-go's default 4 MiB receive limit, as a
// Collector has; it returns the raw bytes of every request it accepted.
func otlpReceiver(t *testing.T) (endpoint string, received func() []byte) {
	t.Helper()
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	var mu sync.Mutex
	var raw []byte
	srv := grpc.NewServer(grpc.UnknownServiceHandler(func(_ any, s grpc.ServerStream) error {
		var m emptypb.Empty // keeps the request as unknown fields
		if err := s.RecvMsg(&m); err != nil {
			return err
		}
		mu.Lock()
		raw = append(raw, m.ProtoReflect().GetUnknown()...)
		mu.Unlock()
		return s.SendMsg(&emptypb.Empty{})
	}))
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)
	return "http://" + lis.Addr().String(), func() []byte {
		mu.Lock()
		defer mu.Unlock()
		return raw
	}
}

// TestNewHTTPHandlerLongQueryKeepsTheBatch: one request with 1 MB of query must
// not cost the spans exported with it. Real server, Setup, OTLP/gRPC.
func TestNewHTTPHandlerLongQueryKeepsTheBatch(t *testing.T) {
	for _, part := range []string{"&", "a&", "a=1&"} {
		t.Run(part, func(t *testing.T) {
			lifecycleTest(t)
			clearOTelEnvA29(t)
			endpoint, received := otlpReceiver(t)
			t.Setenv(EnvMetricsExporter, "none")
			t.Setenv(EnvLogsExporter, "none")
			shutdown, err := Setup(context.Background(), WithServiceName("svc"), WithEndpoint(endpoint))
			if err != nil {
				t.Fatal(err)
			}
			const neighbours = 20
			for i := range neighbours {
				_, span := GetTracer("t").Start(context.Background(), fmt.Sprintf("neighbour-%02d", i))
				span.End()
			}
			size := -1
			srv := httptest.NewServer(NewHTTPHandler(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
				for _, kv := range trace.SpanFromContext(r.Context()).(sdktrace.ReadOnlySpan).Attributes() {
					if kv.Key == urlQueryKey {
						size = len(kv.Value.AsString())
					}
				}
			}), ""))
			defer srv.Close()
			query := strings.Repeat(part, (http.DefaultMaxHeaderBytes-1024)/len(part))
			res, err := http.Get(srv.URL + "/long-query-path?" + query)
			if err != nil {
				t.Fatal(err)
			}
			_ = res.Body.Close()
			if res.StatusCode != http.StatusOK || size <= 0 || size > maxServerQuery {
				t.Errorf("status %d, url.query of %d bytes, want 200 and at most %d", res.StatusCode, size, maxServerQuery)
			}
			srv.Close()
			if err := shutdown(context.Background()); err != nil {
				t.Errorf("Shutdown: %v", err)
			}
			raw := received()
			for i := range neighbours {
				if !bytes.Contains(raw, fmt.Appendf(nil, "neighbour-%02d", i)) {
					t.Errorf("neighbour span %d was not delivered", i)
				}
			}
			if !bytes.Contains(raw, []byte("/long-query-path")) {
				t.Error("the server span was not delivered")
			}
		})
	}
}

// Client spans keep the ten-name rule (A28, A30): otelhttp v0.73.0 redacts five
// of the names itself, the helper the other five.
func TestNewHTTPTransportRedactsTheTenNames(t *testing.T) {
	for _, name := range RedactedQueryParams() {
		exp, _ := httpErrorTracing(t)
		res, err := NewHTTPTransport(fixedRoundTripper{res: &http.Response{StatusCode: 200, Body: http.NoBody}}).
			RoundTrip(httptest.NewRequest(http.MethodGet, "http://backend.example/o?page=2&"+name+"=s3cr3t&z=1", nil))
		if err != nil {
			t.Fatal(err)
		}
		_ = res.Body.Close()
		if got, _ := spanAttr(clientSpans(exp)[0], "url.full"); got != "http://backend.example/o?page=2&"+name+"=REDACTED&z=1" {
			t.Errorf("url.full = %q", got)
		}
	}
}

// ── SV14: status and error.type of a copied body ───────────────────────────

type failingReader struct{}

func (failingReader) Read([]byte) (int, error) { return 0, errors.New("source failed") }

// TestHTTPHandlerReadFromStatus (S4): error.type follows the status otelhttp
// records when the body is sent with io.Copy (ReadFrom), on a real server.
func TestHTTPHandlerReadFromStatus(t *testing.T) {
	// No WriterTo, so io.Copy uses the writer's ReadFrom.
	src := func(n int) io.Reader { return struct{ io.Reader }{strings.NewReader(strings.Repeat("z", n))} }
	for _, tc := range []struct {
		name    string
		handler func(http.ResponseWriter)
		status  string
		size    string // http.response.body.size on the span, "" = absent
		body    int    // bytes the client gets
	}{
		{"copy then a late 500", func(w http.ResponseWriter) { _, _ = io.Copy(w, src(2000)); w.WriteHeader(500) }, "200", "2000", 2000},
		{"exactly the first 512 bytes", func(w http.ResponseWriter) { _, _ = io.Copy(w, src(512)); w.WriteHeader(500) }, "200", "512", 512},
		{"one byte", func(w http.ResponseWriter) { _, _ = io.Copy(w, src(1)); w.WriteHeader(500) }, "200", "1", 1},
		{"empty source leaves the status open", func(w http.ResponseWriter) { _, _ = io.Copy(w, src(0)); w.WriteHeader(500) }, "500", "", 0},
		{"failing source leaves the status open", func(w http.ResponseWriter) { _, _ = io.Copy(w, failingReader{}); w.WriteHeader(503) }, "503", "", 0},
		{"status before the copy", func(w http.ResponseWriter) { w.WriteHeader(503); _, _ = io.Copy(w, src(2000)) }, "503", "2000", 2000},
		{"first write fails", func(w http.ResponseWriter) {
			w.Header().Set("Content-Length", "3")
			if n, err := io.Copy(w, src(2000)); n != 0 || !errors.Is(err, http.ErrContentLength) {
				panic(fmt.Sprintf("copy = %d, %v; want 0 bytes and ErrContentLength", n, err))
			}
			w.WriteHeader(500)
		}, "200", "", -1},
		{"ResponseController.Flush", func(w http.ResponseWriter) {
			if err := http.NewResponseController(w).Flush(); err != nil {
				panic(err)
			}
			w.WriteHeader(500)
		}, "200", "", 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			exp, reader := httpErrorTracing(t)
			srv := httptest.NewUnstartedServer(NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				if _, ok := w.(io.ReaderFrom); !ok {
					t.Error("the writer lost io.ReaderFrom")
				}
				tc.handler(w)
			}), ""))
			srv.Config.ErrorLog = log.New(io.Discard, "", 0)
			srv.Start()
			res, err := http.Get(srv.URL + "/o")
			if err == nil {
				body, _ := io.ReadAll(res.Body)
				_ = res.Body.Close()
				if tc.body >= 0 && (len(body) != tc.body || fmt.Sprint(res.StatusCode) != tc.status) {
					t.Errorf("client got %d with %d bytes, want %s with %d", res.StatusCode, len(body), tc.status, tc.body)
				}
			} else if tc.body >= 0 {
				t.Fatal(err)
			}
			srv.Close()
			spans := serverSpans(exp)
			if len(spans) != 1 {
				t.Fatalf("%d server spans, want 1", len(spans))
			}
			code, _ := spanAttr(spans[0], "http.response.status_code")
			size, _ := spanAttr(spans[0], "http.response.body.size")
			if code != tc.status || size != tc.size {
				t.Errorf("span status %q size %q, want %q and %q", code, size, tc.status, tc.size)
			}
			want := ""
			if tc.status >= "500" {
				want = tc.status
			}
			spanType, _ := spanAttr(spans[0], "error.type")
			metricType, _, metricCode := onlyPoint(t, reader)
			if spanType != want || metricType != want || fmt.Sprint(metricCode) != tc.status {
				t.Errorf("error.type span %q metric %q (status %d), want %q for status %s", spanType, metricType, metricCode, want, tc.status)
			}
		})
	}
}

// ── SV14: the opt-in metrics order ─────────────────────────────────────────

// resetHTTPOptIn gives one test a fresh process-level opt-in state.
func resetHTTPOptIn(t *testing.T) {
	t.Helper()
	clean := func() {
		otelhttpOptIn.mu.Lock()
		defer otelhttpOptIn.mu.Unlock()
		otelhttpOptIn.resolved, otelhttpOptIn.builtWithout = false, false
	}
	clean()
	t.Setenv(envOtelhttpMetricsOptIn, "")
	t.Cleanup(clean)
}

// optInPipeline runs Setup with a Prometheus reader; the returned function shuts it down.
func optInPipeline(t *testing.T, opts ...Option) func() {
	t.Helper()
	s, err := Setup(context.Background(), append([]Option{WithServiceName("sm17"), WithMetricExporters("prometheus"), WithoutMetricsListener()}, opts...)...)
	if err != nil {
		t.Fatal(err)
	}
	return func() {
		ctx, cancel := context.WithTimeout(context.Background(), 500*time.Millisecond)
		defer cancel()
		_ = s(ctx)
	}
}

// exchange sends one POST through transport to handler.
func exchange(t *testing.T, handler http.Handler, transport http.RoundTripper) {
	t.Helper()
	srv := httptest.NewServer(handler)
	defer srv.Close()
	doPost(context.Background(), t, &http.Client{Transport: transport}, srv.URL+"/orders")
}

func okHandler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		_, _ = w.Write([]byte("ok"))
	})
}

// recordedHTTPMetrics are the http_* metric families in the scrape, without the two durations.
func recordedHTTPMetrics(t *testing.T) string {
	t.Helper()
	_, body := scrape(t)
	var names []string
	durations := 0
	for _, line := range strings.Split(body, "\n") {
		name, ok := strings.CutPrefix(line, "# TYPE http_")
		if !ok {
			continue
		}
		name = strings.Fields(name)[0]
		if strings.HasSuffix(name, "_request_duration_seconds") {
			durations++
			continue
		}
		names = append(names, name)
	}
	if durations != 2 {
		t.Errorf("%d duration metrics, want 2", durations)
	}
	sort.Strings(names)
	return strings.Join(names, " ")
}

const (
	allOptIn    = "client_active_requests client_request_body_size_bytes server_request_body_size_bytes server_response_body_size_bytes"
	listedOne   = "http.server.request.body.size"
	recordedOne = "server_request_body_size_bytes"
	// What a helper with the metrics on leaves to its child processes.
	inherited = "otelhelper-added,http.server.request.body.size,http.server.response.body.size,http.client.request.body.size,http.client.active_requests,otelhelper-end"
	earlyText = "were turned on after NewHTTPHandler or NewHTTPTransport"
)

func TestHTTPOptInOrder(t *testing.T) {
	for _, tc := range []struct {
		name         string
		helper, user string // OTEL_HELPER_HTTP_OPT_IN_METRICS, OTEL_GO_X_HTTP_METRICS_OPTIN
		code         string // WithHTTPOptInMetrics: "true", "false" or not used
		early        bool   // handler and transport built before Setup
		want         string
		warns        int
	}{
		{name: "default"},
		{name: "helper switch", helper: "true", want: allOptIn},
		{name: "helper switch, built before Setup", helper: " TRUE ", early: true, want: allOptIn},
		{name: "user subset, helper unset", user: listedOne, want: recordedOne},
		{name: "user subset, helper false", helper: "false", user: " " + listedOne + " ,other", want: recordedOne},
		{name: "user subset, built before Setup", user: listedOne, early: true, want: recordedOne},
		{name: "user subset, helper true", helper: "true", user: listedOne, want: allOptIn},
		{name: "inherited from a parent helper, off here", helper: "false", user: inherited},
		{name: "inherited from a parent helper, unset here", user: inherited},
		{name: "inherited next to the parent user's own name, off here", helper: "false", user: listedOne + "," + inherited, want: recordedOne},
		{name: "inherited, on here", helper: "true", user: inherited, want: allOptIn},
		{name: "code on", code: "true", want: allOptIn},
		{name: "code on wins over helper false", helper: "false", code: "true", want: allOptIn},
		{name: "code off wins over both variables", helper: "true", user: listedOne, code: "false"},
		{name: "code off, built before Setup with the helper switch", helper: "true", code: "false", early: true},
		{name: "code on, built before Setup", code: "true", early: true, warns: 1},
		{name: "code on, built before Setup with a user subset", user: listedOne, code: "true", early: true, want: recordedOne, warns: 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			// A process of its own: a handler built before Setup reaches the
			// helper's provider through the API's global delegate, which
			// forwards once per process.
			exe, err := os.Executable()
			if err != nil {
				t.Fatal(err)
			}
			cmd := exec.Command(exe, "-test.run=^TestHTTPOptInChild$", "-test.v")
			for _, kv := range os.Environ() {
				if !strings.HasPrefix(kv, "OTEL_") {
					cmd.Env = append(cmd.Env, kv)
				}
			}
			cmd.Env = append(cmd.Env, fmt.Sprintf("%s=early=%v code=%s", optInChildEnv, tc.early, tc.code),
				EnvHTTPOptInMetrics+"="+tc.helper, envOtelhttpMetricsOptIn+"="+tc.user)
			raw, err := cmd.CombinedOutput()
			out := string(raw)
			if err != nil {
				t.Fatalf("child: %v\n%s", err, out)
			}
			if !strings.Contains(out, "recorded=["+tc.want+"]") {
				t.Errorf("want recorded=[%s] in:\n%s", tc.want, out)
			}
			if got := strings.Count(out, earlyText); got != tc.warns {
				t.Errorf("early warning written %d times, want %d:\n%s", got, tc.warns, out)
			}
		})
	}
}

const optInChildEnv = "OTELHELPER_TEST_OPT_IN_CHILD"

// TestHTTPOptInChild is the process TestHTTPOptInOrder starts.
func TestHTTPOptInChild(t *testing.T) {
	mode := os.Getenv(optInChildEnv)
	if mode == "" {
		t.Skip("run by TestHTTPOptInOrder")
	}
	var handler http.Handler
	var transport http.RoundTripper
	build := func() { handler, transport = NewHTTPHandler(okHandler(), ""), NewHTTPTransport(nil) }
	if strings.Contains(mode, "early=true") {
		build()
	}
	var opts []Option
	if _, code, _ := strings.Cut(mode, "code="); code != "" {
		opts = append(opts, WithHTTPOptInMetrics(code == "true"))
	}
	defer optInPipeline(t, opts...)()
	if handler == nil {
		build()
	}
	exchange(t, handler, transport)
	fmt.Printf("recorded=[%s]\n", recordedHTTPMetrics(t))
}

// TestHTTPOptInSecondSetup: the helper's additions are not taken for the
// user's, the user's entries stay, and the warning is written once.
func TestHTTPOptInSecondSetup(t *testing.T) {
	lifecycleTest(t)
	resetHTTPOptIn(t)
	logs := captureDiag(t)
	t.Setenv(envOtelhttpMetricsOptIn, listedOne+", custom.metric")
	t.Setenv(EnvHTTPOptInMetrics, "")

	optInPipeline(t, WithHTTPOptInMetrics(true))()
	written := os.Getenv(envOtelhttpMetricsOptIn)
	if want := listedOne + ", custom.metric,otelhelper-added,http.server.response.body.size,http.client.request.body.size,http.client.active_requests,otelhelper-end"; written != want {
		t.Errorf("variable = %q, want %q", written, want)
	}
	stop := optInPipeline(t) // off now: only the user's own name
	exchange(t, NewHTTPHandler(okHandler(), ""), NewHTTPTransport(nil))
	if got := recordedHTTPMetrics(t); got != recordedOne {
		t.Errorf("second Setup recorded %q, want %q", got, recordedOne)
	}
	stop()
	optInPipeline(t, WithHTTPOptInMetrics(true))() // on again: nothing is added twice
	if got := os.Getenv(envOtelhttpMetricsOptIn); got != written {
		t.Errorf("variable = %q after the third Setup, want %q", got, written)
	}
	// The application appends a name to what the helper wrote: it counts as the
	// user's, the helper's additions still do not.
	t.Setenv(envOtelhttpMetricsOptIn, written+", http.client.active_requests")
	stop = optInPipeline(t)
	exchange(t, NewHTTPHandler(okHandler(), ""), NewHTTPTransport(nil))
	if got := recordedHTTPMetrics(t); got != "client_active_requests "+recordedOne {
		t.Errorf("recorded %q after an appended name, want it and the user's first one", got)
	}
	stop()
	// The application sets the variable itself afterwards: that value counts.
	t.Setenv(envOtelhttpMetricsOptIn, "http.client.active_requests")
	stop = optInPipeline(t)
	defer stop()
	exchange(t, NewHTTPHandler(okHandler(), ""), NewHTTPTransport(nil))
	if got := recordedHTTPMetrics(t); got != "client_active_requests" {
		t.Errorf("recorded %q, want client_active_requests", got)
	}
	if strings.Contains(logs.String(), earlyText) {
		t.Errorf("nothing was built before the switch was on: %s", logs.String())
	}
}

// TestHTTPOptInEarlyWarningOnce: once per process, however many Setups run.
func TestHTTPOptInEarlyWarningOnce(t *testing.T) {
	lifecycleTest(t)
	resetHTTPOptIn(t)
	logs := captureDiag(t)
	t.Setenv(EnvHTTPOptInMetrics, "")
	_ = NewHTTPTransport(nil)
	optInPipeline(t)() // off: nothing to warn about
	if strings.Contains(logs.String(), earlyText) {
		t.Errorf("warned with the metrics off: %s", logs.String())
	}
	optInPipeline(t, WithHTTPOptInMetrics(true))()
	optInPipeline(t, WithHTTPOptInMetrics(true))()
	if got := strings.Count(logs.String(), earlyText); got != 1 {
		t.Errorf("early warning written %d times, want 1: %s", got, logs.String())
	}
}

// The two marker entries mean nothing to otelhttp itself: the names between them
// are recorded, nothing else is, also by an application's own handler.
func TestHTTPOptInMarkersAreHarmlessToOtelhttp(t *testing.T) {
	resetHTTPOptIn(t)
	for list, want := range map[string][]string{
		"":                                nil,
		"otelhelper-added,otelhelper-end": nil,
		"otelhelper-added,http.server.request.body.size,otelhelper-end":      {"http.server.request.body.size"},
		"http.server.response.body.size,otelhelper-added,x.y,otelhelper-end": {"http.server.response.body.size"},
	} {
		t.Setenv(envOtelhttpMetricsOptIn, list)
		_, reader := httpErrorTracing(t)
		var errs seenText
		prev := otel.GetErrorHandler()
		otel.SetErrorHandler(otel.ErrorHandlerFunc(func(err error) { errs.add("error", err) }))
		otelhttp.NewHandler(okHandler(), "own").ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodPost, "/o", strings.NewReader("b")))
		otel.SetErrorHandler(prev)
		var rm metricdata.ResourceMetrics
		if err := reader.Collect(context.Background(), &rm); err != nil {
			t.Fatal(err)
		}
		var got []string
		for _, m := range rm.ScopeMetrics[0].Metrics {
			if m.Name != "http.server.request.duration" {
				got = append(got, m.Name)
			}
		}
		if fmt.Sprint(got) != fmt.Sprint(want) || errs.String() != "" {
			t.Errorf("%q: otelhttp recorded %v, want %v; errors %q", list, got, want, errs.String())
		}
	}
}

func TestUserOptIn(t *testing.T) {
	for value, want := range map[string]string{
		"":                                      "",
		"a,b":                                   "a,b",
		"otelhelper-added,a,otelhelper-end":     "",
		"u,otelhelper-added,a,otelhelper-end,v": "u,v",
		"u, otelhelper-added ,a, otelhelper-end ,v":                           "u,v",
		"otelhelper-added,a,otelhelper-end,otelhelper-added,b,otelhelper-end": "",
		"u,otelhelper-added,a":                                                "u,otelhelper-added,a", // someone cut it: nothing is hidden
	} {
		t.Setenv(envOtelhttpMetricsOptIn, value)
		if got := userOptIn(); got != want {
			t.Errorf("%q: the user's value = %q, want %q", value, got, want)
		}
	}
}

// After Setup resolved the switch, a constructor leaves the variable alone,
// whatever OTEL_HELPER_HTTP_OPT_IN_METRICS says.
func TestHTTPOptInConstructorAfterSetupLeavesVariable(t *testing.T) {
	lifecycleTest(t)
	resetHTTPOptIn(t)
	t.Setenv(EnvHTTPOptInMetrics, "true")
	t.Setenv(envOtelhttpMetricsOptIn, "mine")
	defer optInPipeline(t, WithHTTPOptInMetrics(false))()
	_, _ = NewHTTPHandler(okHandler(), ""), NewHTTPTransport(nil)
	if got := os.Getenv(envOtelhttpMetricsOptIn); got != "mine" {
		t.Errorf("variable = %q, want it unchanged", got)
	}
}

// ── SV15: removed switches ─────────────────────────────────────────────────

func TestRemovedSwitchesReportedOnce(t *testing.T) {
	const runtimeVar = "OTEL_GO_X_DEPRECATED_RUNTIME_METRICS"
	for _, tc := range []struct {
		name, optIn, runtime string
		want                 []string // level and text of each expected line
	}{
		{name: "unset"},
		{name: "valid tokens", optIn: "http,rpc,database/dup", runtime: "false"},
		{name: "not a boolean", runtime: "yes"},
		{name: "rpc/old", optIn: "http, RPC/Old ", want: []string{"level=WARN msg=\"otelhelper: the rpc/old token has no effect in Go"}},
		{name: "rpc/dup", optIn: "rpc/dup", want: []string{"level=INFO msg=\"otelhelper: the rpc/dup token has no effect on Go gRPC telemetry"}},
		{name: "runtime", runtime: "1", want: []string{"level=WARN msg=\"otelhelper: " + runtimeVar + " has no effect"}},
		{name: "all", optIn: "rpc/dup,rpc/old,x-private", runtime: "TRUE", want: []string{"the rpc/old token", "the rpc/dup token", runtimeVar + " has no effect"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			lifecycleTest(t)
			logs := captureDiag(t)
			t.Setenv(envSemconvOptIn, tc.optIn)
			t.Setenv(runtimeVar, tc.runtime)
			optInPipeline(t)()
			optInPipeline(t)() // once per process, not per Setup
			out := logs.String()
			if got := strings.Count(out, "has no effect"); got != len(tc.want) {
				t.Errorf("%d lines, want %d:\n%s", got, len(tc.want), out)
			}
			for _, w := range tc.want {
				if strings.Count(out, w) != 1 {
					t.Errorf("want one line with %q in:\n%s", w, out)
				}
			}
			if strings.Contains(out, "x-private") {
				t.Errorf("the value of the variable was printed:\n%s", out)
			}
		})
	}
}

// OTEL_SDK_DISABLED writes its own single line only.
func TestRemovedSwitchesSilentWhenDisabled(t *testing.T) {
	lifecycleTest(t)
	logs := captureDiag(t)
	t.Setenv(EnvSDKDisabled, "true")
	t.Setenv(envSemconvOptIn, "rpc/old")
	optInPipeline(t)()
	if strings.Contains(logs.String(), "rpc/old") {
		t.Errorf("reported with the SDK disabled: %s", logs.String())
	}
}

// TestRuntimeMetricsDefaultSet (SV15): the default go.* names and attributes
// of runtime v0.72.0, with the helper's views installed. v0.73.0 observes
// go.memory.used per detailed class and hides that attribute by advice.
func TestRuntimeMetricsDefaultSet(t *testing.T) {
	lifecycleTest(t)
	resetHTTPOptIn(t)
	stop := optInPipeline(t, WithHTTPOptInMetrics(false), func(o *Options) { o.DisabledMetrics = []string{"nothing.*"}; o.disabledMetricsSet = true })
	defer stop()
	_, body := scrape(t)
	var families []string
	used := 0
	for _, line := range strings.Split(body, "\n") {
		if name, ok := strings.CutPrefix(line, "# TYPE "); ok && !strings.HasPrefix(name, "target_info") {
			families = append(families, strings.Fields(name)[0])
		}
		if strings.HasPrefix(line, "go_memory_used_bytes{") {
			used++
			if !strings.Contains(line, `go_memory_type="`) || strings.Contains(line, "detailed") {
				t.Errorf("go.memory.used labels: %s", line)
			}
		}
	}
	const want = "go_config_gogc_percent go_goroutine_count go_memory_allocated_bytes_total go_memory_allocations_total go_memory_gc_goal_bytes go_memory_used_bytes go_processor_limit"
	if got := strings.Join(families, " "); got != want {
		t.Errorf("metric families = %s\nwant %s", got, want)
	}
	if used != 2 {
		t.Errorf("go.memory.used has %d series, want 2 (stack, other)", used)
	}
}

// ── SV2: gRPC metric key ───────────────────────────────────────────────────

func TestGRPCMetricsCarryRPCStatusCode(t *testing.T) {
	_, reader := httpErrorTracing(t)
	conn := errorGRPCServer(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = conn.Invoke(ctx, "/t.v1.S/NotFound", &emptypb.Empty{}, &emptypb.Empty{})
	for _, name := range []string{"rpc.server.call.duration", "rpc.client.call.duration"} {
		waitFor(t, func() bool { return callCount(t, reader, name, "t.v1.S/NotFound") == 1 })
		var rm metricdata.ResourceMetrics
		if err := reader.Collect(context.Background(), &rm); err != nil {
			t.Fatal(err)
		}
		for _, sm := range rm.ScopeMetrics {
			for _, m := range sm.Metrics {
				h, ok := m.Data.(metricdata.Histogram[float64])
				if m.Name != name || !ok {
					continue
				}
				p := h.DataPoints[0]
				if v, _ := p.Attributes.Value("rpc.status_code"); v.AsString() != "NOT_FOUND" || p.Attributes.HasValue("rpc.response.status_code") {
					t.Errorf("%s labels = %v", name, p.Attributes.ToSlice())
				}
				if len(p.Bounds) != 41 {
					t.Errorf("%s has %d boundaries, want the 41 of SV-D6", name, len(p.Bounds))
				}
			}
		}
	}
}

// ── SV1: otel v1.48.0 effects ──────────────────────────────────────────────

// The helper's resource merges with the SDK's detectors without a schema conflict.
func TestResourceMergesWithSDKDetectors(t *testing.T) {
	res := buildResource(&Options{ServiceName: "svc"})
	detected, err := resource.New(context.Background(), resource.WithHost(), resource.WithTelemetrySDK())
	if err != nil {
		t.Fatal(err)
	}
	merged, err := resource.Merge(detected, res)
	if err != nil || merged.SchemaURL() != "https://opentelemetry.io/schemas/1.45.0" {
		t.Errorf("merge: schema %q, error %v", merged.SchemaURL(), err)
	}
}

// B24: error.type (and exception.type) of a single-error errors.Join is the
// inner error's type; a real join keeps its own.
func TestErrorTypeOfSingleErrorJoin(t *testing.T) {
	inner := &net.OpError{Op: "dial", Err: errors.New("refused")}
	if got := errorTypeOf(errors.Join(inner)); got != "*net.OpError" {
		t.Errorf("errors.Join of one error: %q, want *net.OpError", got)
	}
	if got := errorTypeOf(errors.Join(inner, errors.New("x"))); got != "*errors.joinError" {
		t.Errorf("errors.Join of two errors: %q, want *errors.joinError", got)
	}
}

// slowStartProcessor holds OnStart open until released.
type slowStartProcessor struct {
	recordingProcessor
	started, release chan struct{}
	shutdown         *bool
}

func (p slowStartProcessor) OnStart(context.Context, sdktrace.ReadWriteSpan) {
	close(p.started)
	<-p.release
}
func (p slowStartProcessor) OnEnd(sdktrace.ReadOnlySpan)    {}
func (p slowStartProcessor) Shutdown(context.Context) error { *p.shutdown = true; return nil }

// Since v1.48.0 TracerProvider.Shutdown waits for processor calls in flight.
// When its context ends first it returns ctx.Err() and shuts no processor down,
// and a later call returns nil without doing it either: what they had queued is
// lost when the process exits. This is why the helper stops its own processors
// first (tracesShutdown).
func TestTracerProviderShutdownWaitsForProcessors(t *testing.T) {
	down := false
	p := slowStartProcessor{started: make(chan struct{}), release: make(chan struct{}), shutdown: &down}
	tp := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(p))
	done := make(chan struct{})
	go func() {
		defer close(done)
		_, span := tp.Tracer("t").Start(context.Background(), "slow")
		span.End()
	}()
	<-p.started
	pl := newPipeline()
	pl.groups = [][]func(context.Context) error{{tp.Shutdown}}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	if err := pl.shutdown(ctx); !errors.Is(err, context.DeadlineExceeded) || down {
		t.Errorf("Shutdown with a blocked processor: error %v, processor shut down %v", err, down)
	}
	close(p.release)
	<-done
	if err := tp.Shutdown(context.Background()); err != nil || down {
		t.Errorf("second Shutdown: error %v, processor shut down %v; upstream now retries it", err, down)
	}
}

// countingExporter counts what it exports; fail is returned by Shutdown.
type countingExporter struct {
	exported atomic.Int64
	down     atomic.Int64
	fail     error
}

func (e *countingExporter) ExportSpans(_ context.Context, s []sdktrace.ReadOnlySpan) error {
	e.exported.Add(int64(len(s)))
	return nil
}

func (e *countingExporter) Shutdown(context.Context) error {
	e.down.Add(1)
	return e.fail
}

// tracesPipeline runs Setup with exp as the OTLP span exporter.
func tracesPipeline(t *testing.T, exp *countingExporter) (*sdktrace.TracerProvider, Shutdown) {
	t.Helper()
	lifecycleTest(t)
	otlpTraceExporter = func(context.Context, *signalExport) (sdktrace.SpanExporter, error) { return exp, nil }
	s, err := Setup(context.Background(), WithServiceName("svc"), WithEndpoint("http://127.0.0.1:1"),
		WithMetricExporters("none"), WithDisabledSignals([]string{"logs"}))
	if err != nil {
		t.Fatal(err)
	}
	return otel.GetTracerProvider().(*sdktrace.TracerProvider), s
}

func endSpans(tp trace.TracerProvider, n int) {
	for range n {
		_, span := tp.Tracer("t").Start(context.Background(), "queued")
		span.End()
	}
}

// TestShutdownFlushesDespiteABlockedProcessor: an application's processor that
// blocks does not cost the spans the helper's batch processor holds; its
// deadline error still reaches the caller, and a second Shutdown repeats it.
func TestShutdownFlushesDespiteABlockedProcessor(t *testing.T) {
	exp := &countingExporter{}
	tp, shutdown := tracesPipeline(t, exp)
	endSpans(tp, 10)
	down := false
	p := slowStartProcessor{started: make(chan struct{}), release: make(chan struct{}), shutdown: &down}
	tp.RegisterSpanProcessor(p)
	done := make(chan struct{})
	go func() {
		defer close(done)
		endSpans(tp, 1)
	}()
	<-p.started
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	err := shutdown(ctx)
	if exp.exported.Load() != 10 || exp.down.Load() != 1 {
		t.Errorf("exported %d of 10 spans, exporter shut down %d times", exp.exported.Load(), exp.down.Load())
	}
	if !errors.Is(err, context.DeadlineExceeded) || strings.Count(err.Error(), "deadline") != 1 {
		t.Errorf("Shutdown error = %v, want one deadline error", err)
	}
	if again := shutdown(context.Background()); again != err { //nolint:errorlint // the same result, by contract
		t.Errorf("second Shutdown = %v, want the first result", again)
	}
	close(p.release)
	<-done
	if exp.exported.Load() != 10 || exp.down.Load() != 1 {
		t.Errorf("after the release: exported %d, exporter shut down %d times", exp.exported.Load(), exp.down.Load())
	}
}

// TestShutdownWhileSpansEnd (-race): every span that ended before Shutdown is
// exported once; the ones that end during it are exported or dropped.
func TestShutdownWhileSpansEnd(t *testing.T) {
	exp := &countingExporter{}
	tp, shutdown := tracesPipeline(t, exp)
	const before = 200
	endSpans(tp, before)
	var ended atomic.Int64
	stop := make(chan struct{})
	var wg sync.WaitGroup
	for range 4 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				select {
				case <-stop:
					return
				default:
					endSpans(tp, 1)
					ended.Add(1)
					time.Sleep(50 * time.Microsecond) // below the queue size
				}
			}
		}()
	}
	time.Sleep(10 * time.Millisecond)
	if err := shutdown(context.Background()); err != nil {
		t.Errorf("Shutdown: %v", err)
	}
	atReturn := exp.exported.Load()
	close(stop)
	wg.Wait()
	if n := exp.exported.Load(); n < before || n > before+ended.Load() || n != atReturn || exp.down.Load() != 1 {
		t.Errorf("exported %d (%d when Shutdown returned) of %d + %d, exporter shut down %d times", n, atReturn, before, ended.Load(), exp.down.Load())
	}
}

// TestShutdownWithAnEndedContext: the context error is reported once, and the
// queue is still flushed in the background while the process lives (before, the
// SDK did not even start it).
func TestShutdownWithAnEndedContext(t *testing.T) {
	exp := &countingExporter{}
	tp, shutdown := tracesPipeline(t, exp)
	endSpans(tp, 10)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := shutdown(ctx); !errors.Is(err, context.Canceled) || strings.Count(err.Error(), "canceled") != 1 {
		t.Errorf("Shutdown error = %v, want one context.Canceled", err)
	}
	waitFor(t, func() bool { return exp.exported.Load() == 10 && exp.down.Load() == 1 })
}

// TestShutdownErrorsOfBothSteps: the exporter's error and the provider's own.
func TestShutdownErrorsOfBothSteps(t *testing.T) {
	errExporter, errProcessor := errors.New("exporter close failed"), errors.New("application processor failed")
	for _, tc := range []struct {
		name                string
		exporter, processor error
	}{{"none", nil, nil}, {"first step", errExporter, nil}, {"second step", nil, errProcessor}, {"both", errExporter, errProcessor}} {
		t.Run(tc.name, func(t *testing.T) {
			exp := &countingExporter{fail: tc.exporter}
			tp, shutdown := tracesPipeline(t, exp)
			tp.RegisterSpanProcessor(failingProcessor{err: tc.processor})
			err := shutdown(context.Background())
			if (err != nil) != (tc.exporter != nil || tc.processor != nil) {
				t.Fatalf("Shutdown = %v", err)
			}
			for _, want := range []error{tc.exporter, tc.processor} {
				if want != nil && strings.Count(err.Error(), want.Error()) != 1 {
					t.Errorf("Shutdown = %v, want %q once", err, want)
				}
			}
		})
	}
}

type failingProcessor struct {
	recordingProcessor
	err error
}

func (failingProcessor) OnStart(context.Context, sdktrace.ReadWriteSpan) {}
func (failingProcessor) OnEnd(sdktrace.ReadOnlySpan)                     {}
func (p failingProcessor) Shutdown(context.Context) error                { return p.err }

// The SERVER span is a child of an incoming traceparent whatever the query is.
func TestNewHTTPHandlerRedactionKeepsRemoteParent(t *testing.T) {
	exp, _ := httpErrorTracing(t)
	parent := propagatedContext(trace.FlagsSampled)
	r := httptest.NewRequest(http.MethodGet, "/orders?token=s", nil)
	propagation.TraceContext{}.Inject(trace.ContextWithSpanContext(context.Background(), parent), propagation.HeaderCarrier(r.Header))
	NewHTTPHandler(okHandler(), "").ServeHTTP(httptest.NewRecorder(), r)
	spans := serverSpans(exp)
	if len(spans) != 1 || spans[0].Parent.SpanID() != parent.SpanID() || !spans[0].Parent.IsRemote() {
		t.Fatalf("server spans = %+v, want one under the remote parent", spans)
	}
	if q, _ := spanAttr(spans[0], "url.query"); q != "token=REDACTED" {
		t.Errorf("url.query = %q", q)
	}
}
