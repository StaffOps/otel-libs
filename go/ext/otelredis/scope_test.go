package otelredis

import (
	"context"
	"os"
	"path/filepath"
	"regexp"
	"testing"

	"github.com/alicebob/miniredis/v2"
	"github.com/redis/go-redis/v9"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

// Command spans, the dial span and every redisotel pool metric are under the
// helper's scope with the module version (SV11; before SM14 the pool metrics
// used the global provider under redisotel's name); one metric name has one
// schema URL (M3): redisotel's (none).
func TestScopeOfSpansAndPoolMetrics(t *testing.T) {
	// SV11: scope name, version and one schema URL per metric.
	exp, reader := installProviders(t)
	rdb := redis.NewClient(&redis.Options{Addr: miniredis.RunT(t).Addr()})
	t.Cleanup(func() { _ = rdb.Close() })
	if err := Instrument(rdb); err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	if err := rdb.Set(ctx, "k", "v", 0).Err(); err != nil {
		t.Fatal(err)
	}
	_ = rdb.LPush(ctx, "k", "x").Err() // WRONGTYPE: a failed span too
	spans := exp.GetSpans()
	if len(spans) < 2 {
		t.Fatalf("%d spans", len(spans))
	}
	for _, s := range spans {
		if s.InstrumentationScope.Name != ScopeName || s.InstrumentationScope.Version != Version {
			t.Errorf("span %q scope = %q %q, want %q %q", s.Name, s.InstrumentationScope.Name, s.InstrumentationScope.Version, ScopeName, Version)
		}
	}
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(ctx, &rm); err != nil {
		t.Fatal(err)
	}
	urls := map[string]map[string]bool{}
	for _, sm := range rm.ScopeMetrics {
		if sm.Scope.Name != ScopeName || sm.Scope.Version != Version {
			t.Errorf("metric scope = %q %q, want %q %q", sm.Scope.Name, sm.Scope.Version, ScopeName, Version)
		}
		for _, m := range sm.Metrics {
			key := sm.Scope.Name + " " + m.Name
			if urls[key] == nil {
				urls[key] = map[string]bool{}
			}
			urls[key][sm.Scope.SchemaURL] = true
		}
	}
	if len(urls[ScopeName+" db.client.connections.usage"]) == 0 {
		t.Errorf("no db.client.connections.usage under %s: %v", ScopeName, urls)
	}
	for key, got := range urls {
		if len(got) != 1 || !got[""] {
			t.Errorf("%s schema URLs = %v, want redisotel's (none) only", key, got)
		}
	}
}

// The wrappers replace the name and the version only.
func TestRescopedProvidersKeepSchemaAndAttributes(t *testing.T) {
	exp := tracetest.NewInMemoryExporter()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp))
	t.Cleanup(func() { _ = tp.Shutdown(context.Background()) })
	kv := attribute.String("k", "v")
	_, span := rescopedTracerProvider{tp}.Tracer("upstream", trace.WithInstrumentationVersion("9"),
		trace.WithSchemaURL("https://example.com/s"), trace.WithInstrumentationAttributes(kv)).Start(context.Background(), "s")
	span.End()
	if s := exp.GetSpans()[0].InstrumentationScope; s.Name != ScopeName || s.Version != Version || s.SchemaURL != "https://example.com/s" || s.Attributes.Len() != 1 {
		t.Errorf("tracer scope = %+v", s)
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
	if s := rm.ScopeMetrics[0].Scope; s.Name != ScopeName || s.Version != Version || s.SchemaURL != "https://example.com/s" || s.Attributes.Len() != 1 {
		t.Errorf("meter scope = %+v", s)
	}
}

// Version is the core version this module requires (SV-D11 r13).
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
