package otelmongo

import (
	"context"
	"testing"

	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

// testProviders are an in-memory span exporter and a manual metric reader.
type testProviders struct {
	exp    *tracetest.InMemoryExporter
	reader *sdkmetric.ManualReader
	tp     *sdktrace.TracerProvider
	mp     *sdkmetric.MeterProvider
}

func newTestProviders(t *testing.T, sampler sdktrace.Sampler) *testProviders {
	t.Helper()
	exp := tracetest.NewInMemoryExporter()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp), sdktrace.WithSampler(sampler))
	reader := sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	t.Cleanup(func() {
		_ = tp.Shutdown(context.Background())
		_ = mp.Shutdown(context.Background())
	})
	return &testProviders{exp: exp, reader: reader, tp: tp, mp: mp}
}

// telemetry builds a telemetry on these providers for server.
func (p *testProviders) telemetry(server serverEndpoint, opts ...Option) *telemetry {
	cfg := newConfig(append([]Option{WithTracerProvider(p.tp), WithMeterProvider(p.mp)}, opts...))
	return newTelemetry(server, cfg)
}

// points returns the db.client.operation.duration points of this scope.
func (p *testProviders) points(t *testing.T) []metricdata.HistogramDataPoint[float64] {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := p.reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	var out []metricdata.HistogramDataPoint[float64]
	for _, sm := range rm.ScopeMetrics {
		if sm.Scope.Name != ScopeName {
			continue
		}
		for _, m := range sm.Metrics {
			if h, ok := m.Data.(metricdata.Histogram[float64]); ok && m.Name == operationDurationName {
				out = append(out, h.DataPoints...)
			}
		}
	}
	return out
}

// attrsOf maps a span's attributes by key.
func attrsOf(s tracetest.SpanStub) map[string]any {
	m := map[string]any{}
	for _, kv := range s.Attributes {
		m[string(kv.Key)] = kv.Value.AsInterface()
	}
	return m
}
