package otelkafka

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"os"
	"strings"
	"sync"
	"testing"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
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

// kafka builds an instrumentation on these providers.
func (p *testProviders) kafka(t *testing.T, opts ...Option) *Kafka {
	t.Helper()
	k, err := New(append([]Option{WithTracerProvider(p.tp), WithMeterProvider(p.mp)}, opts...)...)
	if err != nil {
		t.Fatal(err)
	}
	return k
}

// span returns the one ended span named name.
func (p *testProviders) span(t *testing.T, name string) tracetest.SpanStub {
	t.Helper()
	var out []tracetest.SpanStub
	for _, s := range p.exp.GetSpans() {
		if s.Name == name {
			out = append(out, s)
		}
	}
	if len(out) != 1 {
		t.Fatalf("spans named %q: %d (all: %v)", name, len(out), spanNames(p.exp.GetSpans()))
	}
	return out[0]
}

func spanNames(spans []tracetest.SpanStub) []string {
	var out []string
	for _, s := range spans {
		out = append(out, s.Name)
	}
	return out
}

// metrics collects the instruments of this package's scope by name.
func (p *testProviders) metrics(t *testing.T) map[string]metricdata.Metrics {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := p.reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	out := map[string]metricdata.Metrics{}
	for _, sm := range rm.ScopeMetrics {
		if sm.Scope.Name != ScopeName {
			continue
		}
		for _, m := range sm.Metrics {
			out[m.Name] = m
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

// useW3C installs the W3C TraceContext + Baggage propagator for the test.
func useW3C(t *testing.T) {
	t.Helper()
	prev := otel.GetTextMapPropagator()
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
	t.Cleanup(func() { otel.SetTextMapPropagator(prev) })
}

// syncBuffer is a bytes.Buffer safe for the client's goroutines.
type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

// captureDiagnostics sends this package's diagnostics to a buffer, with a
// fresh once-per-process state, until the test ends.
func captureDiagnostics(t *testing.T) *syncBuffer {
	t.Helper()
	resetDiagnostics()
	buf := &syncBuffer{}
	orig := diagLogger
	diagLogger = slog.New(slog.NewTextHandler(buf, &slog.HandlerOptions{Level: slog.LevelInfo}))
	t.Cleanup(func() {
		diagLogger = orig
		resetDiagnostics()
	})
	return buf
}

// resetDiagnostics forgets the lines written once per process and the outbox
// counters.
func resetDiagnostics() {
	warnOnce.Range(func(k, _ any) bool { warnOnce.Delete(k); return true })
	outboxReasons.Range(func(k, _ any) bool { outboxReasons.Delete(k); return true })
}

// captureStdout redirects os.Stdout until stop, which returns what was written.
func captureStdout() (stop func() string, err error) {
	rd, w, err := os.Pipe()
	if err != nil {
		return nil, err
	}
	orig := os.Stdout
	os.Stdout = w
	var buf strings.Builder
	done := make(chan struct{})
	go func() { _, _ = io.Copy(&buf, rd); close(done) }()
	return func() string {
		os.Stdout = orig
		_ = w.Close()
		<-done
		_ = rd.Close()
		return buf.String()
	}, nil
}

// captureRecords runs f and returns the helper's stdout JSON records of a
// Kafka messaging span (selected by messaging.system.name).
func captureRecords(t *testing.T, f func()) []map[string]any {
	t.Helper()
	stop, err := captureStdout()
	if err != nil {
		t.Fatal(err)
	}
	f()
	var out []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(stop()), "\n") {
		var r map[string]any
		if json.Unmarshal([]byte(line), &r) == nil && r["messaging.system.name"] == systemKafka {
			out = append(out, r)
		}
	}
	return out
}
