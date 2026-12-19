package mysqltest

// The package with the helper's Setup: what an application runs.

import (
	"compress/gzip"
	"context"
	"encoding/hex"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"regexp"
	"runtime"
	"sync"
	"testing"

	otelhelper "github.com/staffops/otel-libs/go"
	"go.opentelemetry.io/otel"
	metricnoop "go.opentelemetry.io/otel/metric/noop"
	tracenoop "go.opentelemetry.io/otel/trace/noop"
	colmetrics "go.opentelemetry.io/proto/otlp/collector/metrics/v1"
	coltrace "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	metricspb "go.opentelemetry.io/proto/otlp/metrics/v1"
	tracepb "go.opentelemetry.io/proto/otlp/trace/v1"
	"google.golang.org/protobuf/proto"
)

// receiver is an OTLP/HTTP endpoint that keeps what it gets.
type receiver struct {
	mu     sync.Mutex
	spans  []*tracepb.Span
	points []*metricspb.HistogramDataPoint
	scopes map[string]bool
}

func (r *receiver) ServeHTTP(w http.ResponseWriter, req *http.Request) {
	body := io.Reader(req.Body)
	if req.Header.Get("Content-Encoding") == "gzip" {
		body, _ = gzip.NewReader(req.Body)
	}
	raw, _ := io.ReadAll(body)
	r.mu.Lock()
	defer r.mu.Unlock()
	switch req.URL.Path {
	case "/v1/traces":
		var m coltrace.ExportTraceServiceRequest
		_ = proto.Unmarshal(raw, &m)
		for _, rs := range m.ResourceSpans {
			for _, ss := range rs.ScopeSpans {
				r.spans = append(r.spans, ss.Spans...)
			}
		}
	case "/v1/metrics":
		var m colmetrics.ExportMetricsServiceRequest
		_ = proto.Unmarshal(raw, &m)
		for _, rm := range m.ResourceMetrics {
			for _, sm := range rm.ScopeMetrics {
				for _, metric := range sm.Metrics {
					if metric.Name == "db.client.operation.duration" {
						r.scopes[sm.Scope.Name+" "+sm.SchemaUrl] = true
						r.points = append(r.points, metric.GetHistogram().DataPoints...)
					}
				}
			}
		}
	}
	w.Header().Set("Content-Type", "application/x-protobuf")
}

func keepGlobals(t *testing.T) {
	tp, mp, pr := otel.GetTracerProvider(), otel.GetMeterProvider(), otel.GetTextMapPropagator()
	t.Cleanup(func() { otel.SetTracerProvider(tp); otel.SetMeterProvider(mp); otel.SetTextMapPropagator(pr) })
}

// TestExemplarInTheExportedPayload is task A43 on the wire: the exemplar of
// db.client.operation.duration in the OTLP request names the CLIENT span of the
// statement in the exported trace. (The helper's /metrics has no exemplars.)
func TestExemplarInTheExportedPayload(t *testing.T) {
	for name, mk := range databases {
		t.Run(name, func(t *testing.T) {
			d := mk(t)
			plainDB(t, d)
			keepGlobals(t)
			rec := &receiver{scopes: map[string]bool{}}
			srv := httptest.NewServer(rec)
			defer srv.Close()
			t.Setenv("OTEL_SERVICE_NAME", "mysqltest")
			t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", srv.URL)
			t.Setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
			ctx := context.Background()
			shutdown, err := otelhelper.Setup(ctx)
			if err != nil {
				t.Fatal(err)
			}
			db := openHelper(t, d, d.dsn)
			pctx, parent := otel.Tracer("app").Start(ctx, "parent")
			if _, err := db.ExecContext(pctx, "INSERT INTO sm7 (id, v) VALUES ("+d.ph(1)+", "+d.ph(2)+")", 1, "a"); err != nil {
				t.Fatal(err)
			}
			parent.End()

			if err := shutdown(ctx); err != nil {
				t.Fatal(err)
			}

			var statement *tracepb.Span
			for _, s := range rec.spans {
				if s.Kind == tracepb.Span_SPAN_KIND_CLIENT {
					if statement != nil {
						t.Errorf("two CLIENT spans: %s, %s", statement.Name, s.Name)
					}
					statement = s
				}
			}
			if statement == nil || statement.Name != "INSERT sm7" || hex.EncodeToString(statement.ParentSpanId) != parent.SpanContext().SpanID().String() {
				t.Fatalf("statement span = %v", statement)
			}
			want := hex.EncodeToString(statement.SpanId)
			n := 0
			for _, p := range rec.points {
				for _, ex := range p.Exemplars {
					n++
					if got := hex.EncodeToString(ex.SpanId); got != want {
						t.Errorf("OTLP exemplar span = %s, want the statement's %s (the parent is %s)", got, want, parent.SpanContext().SpanID())
					}
				}
			}
			if n == 0 {
				t.Error("no exemplar in the OTLP payload")
			}
			if len(rec.scopes) != 1 || !rec.scopes["StaffOps.OtelHelper.Sql https://opentelemetry.io/schemas/1.45.0"] {
				t.Errorf("scopes of the metric = %v", rec.scopes)
			}
			t.Logf("span %q: id %s, parent %s; %d exemplar(s) with that id", statement.Name, want, parent.SpanContext().SpanID(), n)
		})
	}
}

// TestManyCallsPerMode runs 20,000 calls in each way to turn traces off: no
// call fails, the heap stays flat, and the points are exact where metrics are on.
func TestManyCallsPerMode(t *testing.T) {
	const warm, n = 2000, 20000
	modes := []struct {
		name   string
		env    map[string]string
		noop   bool
		points bool
	}{
		{"traces disabled", map[string]string{"OTEL_TRACES_EXPORTER": "none"}, false, true},
		{"SDK disabled", map[string]string{"OTEL_SDK_DISABLED": "true"}, false, false},
		{"unsampled", map[string]string{"OTEL_TRACES_SAMPLER": "always_off"}, false, true},
		{"application no-op providers", nil, true, false},
	}
	for _, dbName := range []string{"mysql", "sqlite"} {
		for _, m := range modes {
			t.Run(dbName+"/"+m.name, func(t *testing.T) {
				d := databases[dbName](t)
				plainDB(t, d)
				keepGlobals(t)
				for k, v := range m.env {
					t.Setenv(k, v)
				}
				t.Setenv("OTEL_SERVICE_NAME", "mysqltest")
				t.Setenv("OTEL_HELPER_METRICS_PORT", "0")
				ctx := context.Background()
				if m.noop {
					otel.SetTracerProvider(tracenoop.NewTracerProvider())
					otel.SetMeterProvider(metricnoop.NewMeterProvider())
				} else {
					shutdown, err := otelhelper.Setup(ctx)
					if err != nil {
						t.Fatal(err)
					}
					defer func() { _ = shutdown(ctx) }()
				}
				db := openHelper(t, d, d.dsn)
				db.SetMaxOpenConns(1)
				query := "SELECT count(*) FROM sm7 WHERE id = " + d.ph(1)
				run := func(calls int) {
					for i := range calls {
						var v int
						if err := db.QueryRowContext(ctx, query, i).Scan(&v); err != nil {
							t.Fatalf("call %d: %v", i, err)
						}
					}
				}
				run(warm)
				before := heap()
				run(n)
				if grown := heap() - before; grown > 2<<20 {
					t.Errorf("heap grew by %d bytes over %d calls", grown, n)
				} else {
					t.Logf("heap %+d bytes over %d calls", grown, n)
				}
				if !m.points {
					return
				}
				w := httptest.NewRecorder()
				otelhelper.MetricsHandler().ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/metrics", nil))
				count := regexp.MustCompile(`(?m)^db_client_operation_duration_seconds_count.* (\d+)$`).FindAllStringSubmatch(w.Body.String(), -1)
				if len(count) != 1 || count[0][1] != fmt.Sprint(warm+n) {
					t.Errorf("scraped count = %v, want one series of %d", count, warm+n)
				}
			})
		}
	}
}

func heap() int64 {
	runtime.GC()
	runtime.GC()
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	return int64(m.HeapAlloc)
}
