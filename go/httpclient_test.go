package otelhelper

// Design D16 amendment 2026-11-30 (tasks A56, A58): the HTTP client span
// name and error.type on http.client.request.duration.

import (
	"context"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

func TestHTTPClientSpanName(t *testing.T) {
	for method, want := range map[string]string{
		"GET": "GET", "POST": "POST", "PUT": "PUT", "DELETE": "DELETE", "PATCH": "PATCH",
		"HEAD": "HEAD", "OPTIONS": "OPTIONS", "TRACE": "TRACE", "CONNECT": "CONNECT",
		"PURGE": "HTTP", "GET /x": "HTTP",
		// "" → HTTP on purpose: otelhttp records http.request.method _OTHER
		// for an empty method (net/http would send GET), and the name
		// follows the attribute.
		"": "HTTP",
		// otelhttp upper-cases known methods (http.request.method POST).
		"post": "POST",
	} {
		r := &http.Request{Method: method}
		if got := httpClientSpanName("ignored", r); got != want {
			t.Errorf("httpClientSpanName(%q) = %q, want %q", method, got, want)
		}
	}
}

// clientDurationPoints are the http.client.request.duration attribute sets.
func clientDurationPoints(t *testing.T, reader *sdkmetric.ManualReader) []attribute.Set {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	var sets []attribute.Set
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			if h, ok := m.Data.(metricdata.Histogram[float64]); ok && m.Name == "http.client.request.duration" {
				for _, dp := range h.DataPoints {
					sets = append(sets, dp.Attributes)
				}
			}
		}
	}
	return sets
}

func clientSpans(exp *tracetest.InMemoryExporter) []tracetest.SpanStub {
	var out []tracetest.SpanStub
	for _, s := range exp.GetSpans() {
		if s.SpanKind == trace.SpanKindClient {
			out = append(out, s)
		}
	}
	return out
}

// statusServer answers the status given in the path (/status/502).
func statusServer(t *testing.T) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		code, err := strconv.Atoi(strings.TrimPrefix(r.URL.Path, "/status/"))
		if err != nil {
			code = http.StatusOK
		}
		w.WriteHeader(code)
	}))
	t.Cleanup(srv.Close)
	return srv
}

func doPost(ctx context.Context, t *testing.T, client *http.Client, url string) {
	t.Helper()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, strings.NewReader("{}"))
	if err != nil {
		t.Fatal(err)
	}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
}

// TestNewHTTPTransportClientSpanNameAndMetricErrorType (A56, A58): every
// status the Go demo worker met in the soak (409, 422, 500, 502), a 404 and a
// 200, one request each: the span is named "POST", and the duration metric
// carries the same error.type as the span (the status code from 400 up, none
// below).
func TestNewHTTPTransportClientSpanNameAndMetricErrorType(t *testing.T) {
	exp, reader := httpErrorTracing(t)
	srv := statusServer(t)
	client := &http.Client{Transport: NewHTTPTransport(nil)}
	statuses := []int{200, 404, 409, 422, 500, 502}
	for _, code := range statuses {
		doPost(context.Background(), t, client, srv.URL+"/status/"+strconv.Itoa(code))
	}

	spans := clientSpans(exp)
	if len(spans) != len(statuses) {
		t.Fatalf("client spans = %d, want %d", len(spans), len(statuses))
	}
	for _, s := range spans {
		if s.Name != "POST" {
			t.Errorf("client span name = %q, want POST", s.Name)
		}
	}

	points := clientDurationPoints(t, reader)
	if len(points) != len(statuses) {
		t.Fatalf("duration points = %d, want %d", len(points), len(statuses))
	}
	byStatus := map[int64]attribute.Set{}
	for _, p := range points {
		sc, _ := p.Value("http.response.status_code")
		byStatus[sc.AsInt64()] = p
	}
	for _, code := range statuses {
		p, ok := byStatus[int64(code)]
		if !ok {
			t.Fatalf("no duration point for status %d", code)
		}
		v, has := p.Value("error.type")
		if code < 400 {
			if has {
				t.Errorf("status %d: metric error.type = %q, want none", code, v.Emit())
			}
			continue
		}
		if !has || v.AsString() != strconv.Itoa(code) {
			t.Errorf("status %d: metric error.type = %q (present %v), want %q", code, v.Emit(), has, strconv.Itoa(code))
		}
	}
	// The span carries the same value (otelhttp ResponseTraceAttrs).
	for _, s := range spans {
		sc, _ := spanAttr(s, "http.response.status_code")
		et, has := spanAttr(s, "error.type")
		code, _ := strconv.Atoi(sc)
		if (code >= 400) != has || (has && et != sc) {
			t.Errorf("span status %s: error.type = %q (present %v)", sc, et, has)
		}
	}
}

// TestNewHTTPTransportTransportErrorKeepsTypeName: a refused connection keeps
// otelhttp's Go type name on the metric, with no status code.
func TestNewHTTPTransportTransportErrorKeepsTypeName(t *testing.T) {
	_, reader := httpErrorTracing(t)
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	_ = ln.Close()
	client := &http.Client{Transport: NewHTTPTransport(nil)}
	req, _ := http.NewRequest(http.MethodGet, "http://"+addr+"/x", nil)
	if resp, err := client.Do(req); err == nil {
		_ = resp.Body.Close()
		t.Fatal("request to a closed port succeeded")
	}
	points := clientDurationPoints(t, reader)
	if len(points) != 1 {
		t.Fatalf("duration points = %d, want 1", len(points))
	}
	if v, ok := points[0].Value("error.type"); !ok || v.AsString() != "net.OpError" {
		t.Errorf("metric error.type = %q (present %v), want net.OpError", v.Emit(), ok)
	}
	if _, ok := points[0].Value("http.response.status_code"); ok {
		t.Error("metric has http.response.status_code for a transport error")
	}
}

// TestNewHTTPTransportApplicationLabeler: an application's client Labeler
// value wins on the metric (exactly one error.type), and the Labeler is
// copied per request: a 500 followed by a 200 on the same Labeler leaves the
// 200 without error.type and the application's Labeler unchanged.
func TestNewHTTPTransportApplicationLabeler(t *testing.T) {
	t.Run("error.type wins", func(t *testing.T) {
		_, reader := httpErrorTracing(t)
		srv := statusServer(t)
		client := &http.Client{Transport: NewHTTPTransport(nil)}
		app := &otelhttp.Labeler{}
		app.Add(attribute.String("error.type", "app_value"))
		doPost(otelhttp.ContextWithClientLabeler(context.Background(), app), t, client, srv.URL+"/status/500")
		points := clientDurationPoints(t, reader)
		if len(points) != 1 {
			t.Fatalf("duration points = %d, want 1", len(points))
		}
		if v, _ := points[0].Value("error.type"); v.AsString() != "app_value" {
			t.Errorf("metric error.type = %q, want app_value", v.Emit())
		}
		if got := app.Get(); len(got) != 1 {
			t.Errorf("application Labeler = %v, want only its own value", got)
		}
	})
	t.Run("reused labeler", func(t *testing.T) {
		_, reader := httpErrorTracing(t)
		srv := statusServer(t)
		client := &http.Client{Transport: NewHTTPTransport(nil)}
		app := &otelhttp.Labeler{}
		app.Add(attribute.String("tenant", "t1"))
		ctx := otelhttp.ContextWithClientLabeler(context.Background(), app)
		doPost(ctx, t, client, srv.URL+"/status/500")
		doPost(ctx, t, client, srv.URL+"/status/200")
		for _, p := range clientDurationPoints(t, reader) {
			if v, _ := p.Value("tenant"); v.AsString() != "t1" {
				t.Errorf("point %v lost the application attribute", p.ToSlice())
			}
			sc, _ := p.Value("http.response.status_code")
			v, has := p.Value("error.type")
			if sc.AsInt64() == 200 && has {
				t.Errorf("200 after a 500 on the same Labeler: error.type = %q", v.Emit())
			}
			if sc.AsInt64() == 500 && v.AsString() != "500" {
				t.Errorf("500: error.type = %q, want 500", v.Emit())
			}
		}
		if got := app.Get(); len(got) != 1 || got[0].Key != "tenant" {
			t.Errorf("application Labeler = %v, want only tenant", got)
		}
	})
}

type fixedRoundTripper struct {
	res *http.Response
	err error
}

func (f fixedRoundTripper) RoundTrip(*http.Request) (*http.Response, error) { return f.res, f.err }

// TestNewHTTPTransportApplicationLabelerTransportError: on a transport error
// otelhttp appends its Go type name after the Labeler attributes
// (internal/semconv/client.go MetricOptions) and the last value of a key
// wins, so the application's error.type does not reach the metric.
func TestNewHTTPTransportApplicationLabelerTransportError(t *testing.T) {
	_, reader := httpErrorTracing(t)
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	_ = ln.Close()
	app := &otelhttp.Labeler{}
	app.Add(attribute.String("error.type", "app_value"))
	ctx := otelhttp.ContextWithClientLabeler(context.Background(), app)
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, "http://"+addr+"/x", nil)
	client := &http.Client{Transport: NewHTTPTransport(nil)}
	if resp, err := client.Do(req); err == nil {
		_ = resp.Body.Close()
		t.Fatal("request to a closed port succeeded")
	}
	points := clientDurationPoints(t, reader)
	if len(points) != 1 {
		t.Fatalf("duration points = %d, want 1", len(points))
	}
	if v, _ := points[0].Value("error.type"); v.AsString() != "net.OpError" {
		t.Errorf("metric error.type = %q, want net.OpError", v.Emit())
	}
}

// TestNewHTTPTransportApplicationLabelerSnapshot: the Labeler is copied when
// the request starts; an attribute the application adds to its own Labeler
// while the request runs does not reach that request's metric.
func TestNewHTTPTransportApplicationLabelerSnapshot(t *testing.T) {
	_, reader := httpErrorTracing(t)
	app := &otelhttp.Labeler{}
	app.Add(attribute.String("tenant", "t1"))
	srv := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {
		app.Add(attribute.String("late", "x"))
	}))
	defer srv.Close()
	client := &http.Client{Transport: NewHTTPTransport(nil)}
	doPost(otelhttp.ContextWithClientLabeler(context.Background(), app), t, client, srv.URL)
	points := clientDurationPoints(t, reader)
	if len(points) != 1 {
		t.Fatalf("duration points = %d, want 1", len(points))
	}
	if _, ok := points[0].Value("late"); ok {
		t.Error("an attribute added after the request started reached the metric")
	}
	if v, _ := points[0].Value("tenant"); v.AsString() != "t1" {
		t.Errorf("tenant = %q, want t1", v.Emit())
	}
}

type closingRoundTripper struct {
	fixedRoundTripper
	closed *int
}

func (c closingRoundTripper) CloseIdleConnections() { *c.closed++ }

// TestNewHTTPTransportCloseIdleConnections: http.Client.CloseIdleConnections
// reaches a base that implements it, and is a no-op for one that does not.
func TestNewHTTPTransportCloseIdleConnections(t *testing.T) {
	closed := 0
	(&http.Client{Transport: NewHTTPTransport(closingRoundTripper{closed: &closed})}).CloseIdleConnections()
	if closed != 1 {
		t.Errorf("base CloseIdleConnections calls = %d, want 1", closed)
	}
	(&http.Client{Transport: NewHTTPTransport(fixedRoundTripper{})}).CloseIdleConnections()
}

// TestNewHTTPTransportHealthPathWithApplicationLabeler: a health-path request
// (otelhttp filter: no span, no metric) answered 503 records no duration
// point and leaves the application's Labeler unchanged.
func TestNewHTTPTransportHealthPathWithApplicationLabeler(t *testing.T) {
	exp, reader := httpErrorTracing(t)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer srv.Close()
	app := &otelhttp.Labeler{}
	app.Add(attribute.String("tenant", "t1"))
	client := &http.Client{Transport: NewHTTPTransport(nil)}
	doPost(otelhttp.ContextWithClientLabeler(context.Background(), app), t, client, srv.URL+"/healthz")
	if points := clientDurationPoints(t, reader); len(points) != 0 {
		t.Errorf("duration points = %d, want 0 for a health path", len(points))
	}
	if spans := clientSpans(exp); len(spans) != 0 {
		t.Errorf("client spans = %d, want 0 for a health path", len(spans))
	}
	if got := app.Get(); len(got) != 1 || got[0].Key != "tenant" {
		t.Errorf("application Labeler = %v, want only tenant", got)
	}
}

// TestClientErrorTypeTransportEdges: no Labeler, a nil response, an error
// and a status below 100 (otelhttp marks it an error on the span).
func TestClientErrorTypeTransportEdges(t *testing.T) {
	req := func(ctx context.Context) *http.Request {
		r, _ := http.NewRequestWithContext(ctx, http.MethodGet, "http://example.invalid/", nil)
		return r
	}
	// No Labeler in the context (outside otelhttp): nothing to label, no panic.
	if _, err := (clientErrorTypeTransport{next: fixedRoundTripper{res: &http.Response{StatusCode: 503}}}).RoundTrip(req(context.Background())); err != nil {
		t.Fatal(err)
	}
	for name, tc := range map[string]struct {
		rt   fixedRoundTripper
		want string
	}{
		"nil response": {fixedRoundTripper{}, ""},
		"error":        {fixedRoundTripper{res: &http.Response{StatusCode: 500}, err: errors.New("boom")}, ""},
		"below 100":    {fixedRoundTripper{res: &http.Response{StatusCode: 42}}, "42"},
		"399":          {fixedRoundTripper{res: &http.Response{StatusCode: 399}}, ""},
		"400":          {fixedRoundTripper{res: &http.Response{StatusCode: 400}}, "400"},
	} {
		l := &otelhttp.Labeler{}
		_, _ = (clientErrorTypeTransport{next: tc.rt}).RoundTrip(req(otelhttp.ContextWithClientLabeler(context.Background(), l)))
		got := ""
		for _, kv := range l.Get() {
			if kv.Key == "error.type" {
				got = kv.Value.AsString()
			}
		}
		if got != tc.want {
			t.Errorf("%s: labeler error.type = %q, want %q", name, got, tc.want)
		}
	}
}

// TestNewHTTPHandlerSpanNameUnchanged: the server side keeps otelhttp's
// "{method} {route}" name (A58 changes client spans only).
func TestNewHTTPHandlerSpanNameUnchanged(t *testing.T) {
	exp, _ := httpErrorTracing(t)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /orders/{id}", func(http.ResponseWriter, *http.Request) {})
	NewHTTPHandler(mux, "ignored").ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/orders/7", nil))
	spans := serverSpans(exp)
	if len(spans) != 1 || spans[0].Name != "GET /orders/{id}" {
		names := []string{}
		for _, s := range spans {
			names = append(names, s.Name)
		}
		t.Errorf("server spans = %v, want [GET /orders/{id}]", names)
	}
}
