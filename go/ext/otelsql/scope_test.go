package otelsql

import (
	"context"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

const schema145 = "https://opentelemetry.io/schemas/1.45.0"

// Every span and every instrument of a pool, the XSAM ones included, is under
// the helper's scope with the module version (SV11); one metric name has one
// schema URL (M3): the helper's duration 1.45.0, XSAM's db.sql.* none.
func TestScopeOfSpansAndMetrics(t *testing.T) {
	// SV11: scope name, version and one schema URL per metric.
	exp, reader := installProviders(t)
	db, closeDB, err := Open("sqlite", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer closeDB()
	ctx := context.Background()
	if _, err := db.ExecContext(ctx, "CREATE TABLE t (id INTEGER)"); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, "SELECT * FROM missing"); err == nil {
		t.Fatal("query on a missing table succeeded")
	}

	spans := exp.GetSpans()
	if len(spans) == 0 {
		t.Fatal("no spans")
	}
	for _, s := range spans {
		if s.InstrumentationScope.Name != ScopeName || s.InstrumentationScope.Version != Version {
			t.Errorf("span %q scope = %q %q, want %q %q", s.Name, s.InstrumentationScope.Name, s.InstrumentationScope.Version, ScopeName, Version)
		}
	}
	urls := metricSchemaURLs(t, reader)
	if got := urls[ScopeName+" "+operationDurationName]; len(got) != 1 || !got[schema145] {
		t.Errorf("%s schema URLs = %v, want only %s", operationDurationName, got, schema145)
	}
	pool := false
	for key, got := range urls {
		if !strings.HasPrefix(key, ScopeName+" ") {
			t.Errorf("metric %q is outside %s", key, ScopeName)
		}
		if strings.HasPrefix(key, ScopeName+" db.sql.connection") {
			pool = true
			if !got[""] {
				t.Errorf("%s schema URLs = %v, want XSAM's (none)", key, got)
			}
		}
	}
	if !pool {
		t.Error("no db.sql.connection.* pool metric")
	}
}

// metricSchemaURLs collects "<scope> <metric>" → schema URLs and fails when a
// metric name has more than one under one scope name (M3), or a scope has
// another version than Version.
func metricSchemaURLs(t *testing.T, reader *sdkmetric.ManualReader) map[string]map[string]bool {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	out := map[string]map[string]bool{}
	for _, sm := range rm.ScopeMetrics {
		if sm.Scope.Version != Version {
			t.Errorf("scope %q version = %q, want %q", sm.Scope.Name, sm.Scope.Version, Version)
		}
		for _, m := range sm.Metrics {
			key := sm.Scope.Name + " " + m.Name
			if out[key] == nil {
				out[key] = map[string]bool{}
			}
			out[key][sm.Scope.SchemaURL] = true
		}
	}
	for key, got := range out {
		if len(got) != 1 {
			t.Errorf("%s has %d schema URLs: %v", key, len(got), got)
		}
	}
	return out
}

// The wrappers replace the name and the version only: the schema URL and the
// scope attributes upstream asks for are kept.
func TestRescopedProvidersKeepSchemaAndAttributes(t *testing.T) {
	exp := tracetest.NewInMemoryExporter()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp))
	t.Cleanup(func() { _ = tp.Shutdown(context.Background()) })
	kv := attribute.String("k", "v")
	_, span := rescopedTracerProvider{tp}.Tracer("upstream", trace.WithInstrumentationVersion("9"),
		trace.WithSchemaURL("https://example.com/s"), trace.WithInstrumentationAttributes(kv)).Start(context.Background(), "s")
	span.End()
	_, bare := rescopedTracerProvider{tp}.Tracer("upstream").Start(context.Background(), "bare")
	bare.End()
	spans := exp.GetSpans()
	if len(spans) != 2 {
		t.Fatalf("%d spans", len(spans))
	}
	if s := spans[0].InstrumentationScope; s.Name != ScopeName || s.Version != Version || s.SchemaURL != "https://example.com/s" || s.Attributes.Len() != 1 {
		t.Errorf("tracer scope = %+v", s)
	}
	if s := spans[1].InstrumentationScope; s.Name != ScopeName || s.Version != Version || s.SchemaURL != "" || s.Attributes.Len() != 0 {
		t.Errorf("bare tracer scope = %+v", s)
	}

	reader := sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	t.Cleanup(func() { _ = mp.Shutdown(context.Background()) })
	c, err := rescopedMeterProvider{mp}.Meter("upstream", metric.WithInstrumentationVersion("9"),
		metric.WithSchemaURL("https://example.com/s"), metric.WithInstrumentationAttributes(kv)).Int64Counter("c")
	if err != nil {
		t.Fatal(err)
	}
	c.Add(context.Background(), 1)
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	if len(rm.ScopeMetrics) != 1 {
		t.Fatalf("%d scopes", len(rm.ScopeMetrics))
	}
	if s := rm.ScopeMetrics[0].Scope; s.Name != ScopeName || s.Version != Version || s.SchemaURL != "https://example.com/s" || s.Attributes.Len() != 1 {
		t.Errorf("meter scope = %+v", s)
	}
}

// Version is the core version this module requires (the release raises both
// with the tag; specs/semconv-v1.45 SV-D11 r13).
func TestVersionMatchesCoreRequirement(t *testing.T) {
	if !regexp.MustCompile(`^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$`).MatchString(Version) {
		t.Fatalf("Version %q is not a semantic version without a v", Version)
	}
	data, err := os.ReadFile(filepath.Clean("go.mod"))
	if err != nil {
		t.Fatal(err)
	}
	m := regexp.MustCompile(`(?m)^\s*github\.com/staffops/otel-libs/go v(\S+)`).FindSubmatch(data)
	if m == nil {
		t.Fatal("go.mod requires no core")
	}
	if string(m[1]) != Version {
		t.Errorf("Version = %q, go.mod requires core v%s", Version, m[1])
	}
}
