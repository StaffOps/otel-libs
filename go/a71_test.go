package otelhelper

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"runtime"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

// Task A71 (design D15 and D1, amendments 2026-12-09): bounded failure texts,
// bounded URL paths, and the duration point of a panicked HTTP request.

func TestA71CutText(t *testing.T) {
	marker := failureTextMarker
	x := func(n int) string { return strings.Repeat("x", n) }
	for _, tt := range []struct {
		name, in, want string
	}{
		{"short", "boom", "boom"},
		{"empty", "", ""},
		{"exactly the bound", x(4096), x(4096)},
		{"one more", x(4097), x(4096) + marker},
		{"1 MB", x(1 << 20), x(4096) + marker},
		// é is two bytes: one at 4095, one at 4096 — the cut goes before it.
		{"multi-byte at the cut", x(4095) + "é" + x(10), x(4095) + marker},
		{"multi-byte ends at the cut", x(4094) + "é" + x(10), x(4094) + "é" + marker},
		{"four-byte rune across the cut", x(4094) + "😀" + x(10), x(4094) + marker},
		{"percent at the end", x(4095) + "%41" + x(10), x(4095) + marker},
		{"percent and one digit", x(4094) + "%41" + x(10), x(4094) + marker},
		{"whole escape kept", x(4093) + "%41" + x(10), x(4093) + "%41" + marker},
		{"already cut", x(4096) + marker, x(4096) + marker},
		{"already cut, backed off", x(4094) + marker, x(4094) + marker},
		{"marker but longer", x(4097) + marker, x(4096) + marker},
		// Review L5: the back-off repeats until no "%" is among the last two bytes.
		{"two percents", x(4094) + "%%" + x(10), x(4094) + marker},
		{"percent, digit, two percents", x(4092) + "%4%%" + x(10), x(4092) + marker},
		{"escape then a partial one", x(4091) + "%41%4" + x(10), x(4091) + "%41" + marker},
	} {
		t.Run(tt.name, func(t *testing.T) {
			got := cutText(tt.in)
			if got != tt.want {
				t.Fatalf("cutText = %d bytes ...%q, want %d bytes ...%q", len(got), tail(got), len(tt.want), tail(tt.want))
			}
			if again := cutText(got); again != got {
				t.Fatalf("second pass changed the text: %q", tail(again))
			}
		})
	}
}

func tail(s string) string {
	if len(s) > 40 {
		return s[len(s)-40:]
	}
	return s
}

// boundedRecord checks one record of a 1 MB text.
func boundedRecord(t *testing.T, rec map[string]any) {
	t.Helper()
	want := strings.Repeat("s", maxFailureText) + failureTextMarker
	if rec["msg"] != want || rec["exception.message"] != want {
		t.Errorf("body %d bytes, exception.message %d bytes, want %d", len(rec["msg"].(string)), len(rec["exception.message"].(string)), len(want))
	}
	if st, _ := rec["exception.stacktrace"].(string); len(st) > maxFailureStackBytes {
		t.Errorf("stack %d bytes", len(st))
	}
}

func TestA71FailureRecordsAreBounded(t *testing.T) {
	huge := strings.Repeat("s", 1<<20)
	t.Run("WithSpan", func(t *testing.T) {
		env := newFailureEnv(t)
		_ = WithSpan(context.Background(), env.tracer, "op", func(context.Context) error { return errors.New(huge) })
		recs := env.records(t)
		if len(recs) != 1 {
			t.Fatalf("%d records", len(recs))
		}
		boundedRecord(t, recs[0])
	})
	t.Run("RecordFailure", func(t *testing.T) {
		env := newFailureEnv(t)
		ctx, span := env.tracer.Start(context.Background(), "op")
		RecordFailure(ctx, errors.New(huge))
		span.End()
		recs := env.records(t)
		if len(recs) != 1 {
			t.Fatalf("%d records", len(recs))
		}
		boundedRecord(t, recs[0])
	})
	t.Run("handler panic", func(t *testing.T) {
		env := newFailureEnv(t)
		env.global(t)
		if panicServe(NewHTTPHandler(panicWith(huge), ""), "/o") != huge {
			t.Fatal("the panic value changed")
		}
		recs := env.records(t)
		if len(recs) != 1 {
			t.Fatalf("%d records", len(recs))
		}
		boundedRecord(t, recs[0])
	})
	t.Run("instrumentation", func(t *testing.T) {
		env := newFailureEnv(t)
		ctx, span := env.tracer.Start(context.Background(), "db")
		emitInstrumentationException(ctx, errors.New(huge), []attribute.KeyValue{attribute.String("db.system.name", "postgresql")})
		span.End()
		recs := env.records(t)
		if len(recs) != 1 || recs[0]["db.system.name"] != "postgresql" {
			t.Fatalf("records %v", len(recs))
		}
		boundedRecord(t, recs[0])
	})
}

func TestA71CutTextTime(t *testing.T) {
	huge := strings.Repeat("%", 64<<20)
	start := time.Now()
	for i := 0; i < 100; i++ {
		_ = cutText(huge)
	}
	// Reading 64 MB 100 times takes seconds; a bounded cut takes milliseconds even under -race
	// on a busy CI runner (65 ms seen on Go 1.27 there), so the bound only has to tell the two apart.
	if d := time.Since(start); d > time.Second {
		t.Errorf("100 cuts of 64 MB took %v: the cut must not read the text", d)
	}
}

func TestA71BoundPath(t *testing.T) {
	seg := "/abcdefghi"                                       // 10 bytes
	long := "/orders" + strings.Repeat(seg, 400)              // 4007 bytes
	cut := "/orders" + strings.Repeat(seg, 203) + "/REDACTED" // 2046 bytes
	for _, tt := range []struct {
		name, in, want string
	}{
		{"short", "/orders/1", "/orders/1"},
		{"empty", "", ""},
		{"exactly the bound", "/" + strings.Repeat("a", 2047), "/" + strings.Repeat("a", 2047)},
		{"one segment too long", "/" + strings.Repeat("a", 2048), "/REDACTED"},
		{"segments", long, cut},
		{"no leading slash", strings.Repeat("a", 3000), "REDACTED"},
		{"cut right at the room", strings.Repeat("/a", 1019) + "/" + strings.Repeat("b", 20), strings.Repeat("/a", 1019) + "/REDACTED"},
		// The prefix must leave room for "/REDACTED": the "/" at byte 2040 cannot end it.
		{"slash too late", "/" + strings.Repeat("a", 2039) + "/" + strings.Repeat("b", 10), "/REDACTED"},
		{"slash just in time", "/" + strings.Repeat("a", 2038) + "/" + strings.Repeat("b", 10), "/" + strings.Repeat("a", 2038) + "/REDACTED"},
		{"multi-byte segments", "/x" + strings.Repeat("/éé", 600), "/x" + strings.Repeat("/éé", 407) + "/REDACTED"},
		{"percent-encoded", strings.Repeat("/%E2%82%AC", 300), strings.Repeat("/%E2%82%AC", 203) + "/REDACTED"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			got := boundPath(tt.in)
			if got != tt.want {
				t.Fatalf("boundPath = %d bytes ...%q, want %d bytes ...%q", len(got), tail(got), len(tt.want), tail(tt.want))
			}
			if len(got) > maxPath {
				t.Fatalf("%d bytes", len(got))
			}
			if again := boundPath(got); again != got {
				t.Fatalf("second pass changed the path")
			}
		})
	}
	start := time.Now()
	_ = boundPath(strings.Repeat("/", 1<<20))
	_ = boundPath(strings.Repeat("a", 1<<20))
	// A linear cut takes milliseconds; a quadratic one takes minutes. The bound
	// leaves room for a loaded CI runner (it failed at 65 ms and 158 ms).
	if d := time.Since(start); d > time.Second {
		t.Errorf("1 MB paths took %v", d)
	}
}

func TestA71RedactURLQueryBoundsThePath(t *testing.T) {
	seg := "/abcdefghi"
	path := "/orders" + strings.Repeat(seg, 400)
	for _, tt := range []struct {
		name, in, want string
	}{
		{"ordinary", "https://h.example:8443/a/b?sig=x&a=1#f", "https://h.example:8443/a/b?sig=REDACTED&a=1#f"},
		{"long path", "https://u@h.example" + path, "https://u@h.example/orders" + strings.Repeat(seg, 203) + "/REDACTED"},
		{"long path, query and fragment kept", "http://h" + path + "?sig=s3cr3t&a=1#frag",
			"http://h/orders" + strings.Repeat(seg, 203) + "/REDACTED?sig=REDACTED&a=1#frag"},
		{"long path, fragment", "http://h" + path + "#frag", "http://h/orders" + strings.Repeat(seg, 203) + "/REDACTED#frag"},
		{"no path, long authority", "http://" + strings.Repeat("h", 3000), "http://" + strings.Repeat("h", 3000)},
		// Review M1: a "://" inside a path is no scheme.
		{"scheme only at the start", "/" + strings.Repeat("a/", 3000) + "x://h/y?q=1", strings.Repeat("/a", 1019) + "/REDACTED?q=1"},
		{"relative value", strings.Repeat("a/", 3000) + "x://h", strings.Repeat("a/", 1020) + "REDACTED"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			got := redactURLQuery(tt.in)
			if got != tt.want {
				t.Fatalf("redactURLQuery = ...%q, want ...%q", tail(got), tail(tt.want))
			}
			if again := redactURLQuery(got); again != got {
				t.Fatal("second pass changed the URL")
			}
		})
	}
}

// a71Attr is the string value of key on s.
func a71Attr(s tracetest.SpanStub, key string) string {
	v, _ := spanAttr(s, attribute.Key(key))
	return v
}

func TestA71ServerPathBounded(t *testing.T) {
	exp, reader := httpErrorTracing(t)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /files/{rest...}", func(http.ResponseWriter, *http.Request) {})
	srv := httptest.NewServer(NewHTTPHandler(mux, ""))
	defer srv.Close()
	path := "/files" + strings.Repeat("/abcdefghi", 400)
	resp, err := http.Get(srv.URL + path + "?a=1")
	if err != nil {
		t.Fatal(err)
	}
	_, _ = io.Copy(io.Discard, resp.Body)
	resp.Body.Close()
	spans := serverSpans(exp)
	if len(spans) != 1 {
		t.Fatalf("%d server spans", len(spans))
	}
	s := spans[0]
	if got, want := a71Attr(s, "url.path"), "/files"+strings.Repeat("/abcdefghi", 203)+"/REDACTED"; got != want {
		t.Errorf("url.path = ...%q (%d bytes)", tail(got), len(got))
	}
	if q := a71Attr(s, "url.query"); q != "a=REDACTED" {
		t.Errorf("url.query = %q", q)
	}
	if s.Name != "GET /files/{rest...}" {
		t.Errorf("span name %q", s.Name)
	}
	points := httpDurationPoints(t, reader)
	if len(points) != 1 {
		t.Fatalf("%d points", len(points))
	}
	if r, _ := points[0].Value("http.route"); r.AsString() != "/files/{rest...}" {
		t.Errorf("http.route = %q", r.AsString())
	}
}

func TestA71ClientPathBounded(t *testing.T) {
	exp, _ := httpErrorTracing(t)
	srv := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	defer srv.Close()
	path := "/files" + strings.Repeat("/abcdefghi", 400)
	client := &http.Client{Transport: NewHTTPTransport(nil)}
	resp, err := client.Get(srv.URL + path + "?X-Amz-Signature=s3cr3t")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	var full string
	for _, s := range exp.GetSpans() {
		if s.SpanKind == trace.SpanKindClient {
			full = a71Attr(s, "url.full")
		}
	}
	if want := srv.URL + "/files" + strings.Repeat("/abcdefghi", 203) + "/REDACTED?X-Amz-Signature=REDACTED"; full != want {
		t.Errorf("url.full = ...%q", tail(full))
	}
}

// panicPoints are the http.server.request.duration points with their counts.
func panicPoints(t *testing.T, reader *sdkmetric.ManualReader) []metricdata.HistogramDataPoint[float64] {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	var out []metricdata.HistogramDataPoint[float64]
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			if h, ok := m.Data.(metricdata.Histogram[float64]); ok && m.Name == "http.server.request.duration" {
				if sm.Scope.Name != otelhttp.ScopeName || sm.Scope.Version != otelhttp.Version {
					t.Errorf("scope %v: not otelhttp's", sm.Scope)
				}
				out = append(out, h.DataPoints...)
			}
		}
	}
	return out
}

func setString(s attribute.Set, key string) (string, bool) {
	v, ok := s.Value(attribute.Key(key))
	return v.Emit(), ok
}

func TestA71PanicPoint(t *testing.T) {
	boom := errors.New("cannot serve")
	for _, tt := range []struct {
		name      string
		handler   http.HandlerFunc
		points    int
		errorType string
		status    string // "" = none
	}{
		{"error", panicWith(boom), 1, "*errors.errorString", ""},
		{"string", panicWith("s3cr3t"), 1, "string", ""},
		{"after a 200", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(200); panic(boom) }, 1, "*errors.errorString", "200"},
		{"after a 503", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(503); panic(boom) }, 1, "503", "503"},
		{"RecordFailure first", func(_ http.ResponseWriter, r *http.Request) {
			RecordFailure(r.Context(), &typedErr{"x"})
			panic(boom)
		}, 1, "OrderRejectedError", ""},
		{"Labeler first", func(_ http.ResponseWriter, r *http.Request) {
			l, _ := otelhttp.LabelerFromContext(r.Context())
			l.Add(attribute.String("error.type", "labeled"))
			panic(boom)
		}, 1, "labeled", ""},
		{"abort", panicWith(http.ErrAbortHandler), 0, "", ""},
		{"cancellation", panicWith(context.Canceled), 0, "", ""},
	} {
		for _, sampled := range []string{"01", "00"} {
			t.Run(tt.name+"/"+sampled, func(t *testing.T) {
				exp, reader := httpErrorTracing(t)
				defer captureStdout(t)()
				mux := http.NewServeMux()
				mux.Handle("GET /o/{id}", tt.handler)
				h := NewHTTPHandler(mux, "")
				for i := 0; i < 2; i++ { // twice: one point each, the same set
					if panicServe(h, "/o/1", "traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-"+sampled) == nil {
						t.Fatal("the panic did not go on")
					}
				}
				points := panicPoints(t, reader)
				if len(points) != min(tt.points, 1) {
					t.Fatalf("%d points, want %d", len(points), tt.points)
				}
				if sampled == "01" {
					if spans := serverSpans(exp); len(spans) != 2 || spans[0].Name != "GET /o/{id}" {
						t.Errorf("spans %d, name %q", len(spans), spans[0].Name)
					}
				}
				if tt.points == 0 {
					return
				}
				p := points[0]
				if p.Count != 2 {
					t.Errorf("count %d, want one per request", p.Count)
				}
				if et, _ := setString(p.Attributes, "error.type"); et != tt.errorType {
					t.Errorf("error.type = %q, want %q", et, tt.errorType)
				}
				if st, ok := setString(p.Attributes, "http.response.status_code"); st != tt.status || ok != (tt.status != "") {
					t.Errorf("status = %q", st)
				}
				for key, want := range map[string]string{"http.route": "/o/{id}", "http.request.method": "GET", "url.scheme": "http",
					"network.protocol.name": "http", "network.protocol.version": "1.1"} {
					if got, _ := setString(p.Attributes, key); got != want {
						t.Errorf("%s = %q, want %q", key, got, want)
					}
				}
			})
		}
	}
}

// A panic after a 503 and a 503 that returns give the same attribute set: one
// data point, two requests, and the keys of otelhttp's own point.
func TestA71PanicPointMatchesOtelhttp(t *testing.T) {
	_, reader := httpErrorTracing(t)
	defer captureStdout(t)()
	mux := http.NewServeMux()
	mux.HandleFunc("POST /o/{id}", func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(503)
		if r.Header.Get("X-Panic") != "" {
			panic(errors.New("late"))
		}
	})
	h := NewHTTPHandler(mux, "")
	r := httptest.NewRequest(http.MethodPost, "/o/1", nil)
	h.ServeHTTP(httptest.NewRecorder(), r)
	func() {
		defer func() { _ = recover() }()
		r := httptest.NewRequest(http.MethodPost, "/o/2", nil)
		r.Header.Set("X-Panic", "1")
		h.ServeHTTP(httptest.NewRecorder(), r)
	}()
	points := panicPoints(t, reader)
	if len(points) != 1 || points[0].Count != 2 {
		for _, p := range points {
			t.Logf("point %v count %d", p.Attributes.Encoded(attribute.DefaultEncoder()), p.Count)
		}
		t.Fatalf("%d points: the panic point differs from otelhttp's", len(points))
	}
}

// runtime.Goexit records no point; the span is named by the route.
func TestA71GoexitNoPoint(t *testing.T) {
	exp, reader := httpErrorTracing(t)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /o/{id}", func(http.ResponseWriter, *http.Request) { runtime.Goexit() })
	h := NewHTTPHandler(mux, "")
	done := make(chan struct{})
	go func() {
		defer close(done)
		h.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/o/1", nil))
	}()
	<-done
	if n := len(panicPoints(t, reader)); n != 0 {
		t.Errorf("%d points", n)
	}
	if spans := serverSpans(exp); len(spans) != 1 || spans[0].Name != "GET /o/{id}" {
		t.Errorf("spans %v", spans)
	}
}

// Without a matched pattern the span keeps otelhttp's name and the point has no route.
func TestA71PanicWithoutRoute(t *testing.T) {
	exp, reader := httpErrorTracing(t)
	defer captureStdout(t)()
	h := NewHTTPHandler(panicWith("x"), "")
	_ = panicServe(h, "/o/1")
	if spans := serverSpans(exp); len(spans) != 1 || spans[0].Name != "GET" {
		t.Errorf("spans %v", spans)
	}
	points := panicPoints(t, reader)
	if len(points) != 1 {
		t.Fatalf("%d points", len(points))
	}
	if _, ok := setString(points[0].Attributes, "http.route"); ok {
		t.Error("a route without a pattern")
	}
}

// A handler built without the instrument (zero value) records no point and does not panic itself.
func TestA71ZeroPointIsNoOp(t *testing.T) {
	_, reader := httpErrorTracing(t)
	defer captureStdout(t)()
	got := panicServe(otelhttp.NewHandler(httpErrorTypeHandler{next: panicWith("v")}, ""), "/o")
	if got != "v" {
		t.Fatalf("panic %v", got)
	}
	if n := len(panicPoints(t, reader)); n != 0 {
		t.Errorf("%d points", n)
	}
}
