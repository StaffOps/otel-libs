package otelrabbitmq

import (
	"bytes"
	"context"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/propagation"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/exclog"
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

// inst builds an Instrumentation on these providers.
func (p *testProviders) inst(t *testing.T, opts ...Option) *Instrumentation {
	t.Helper()
	i, err := New(append([]Option{WithTracerProvider(p.tp), WithMeterProvider(p.mp)}, opts...)...)
	if err != nil {
		t.Fatal(err)
	}
	return i
}

// spans are the ended spans of this package's scope.
func (p *testProviders) spans() []tracetest.SpanStub {
	var out []tracetest.SpanStub
	for _, s := range p.exp.GetSpans() {
		if s.InstrumentationScope.Name == ScopeName {
			out = append(out, s)
		}
	}
	return out
}

// waitSpans waits until n spans of this scope have ended.
func (p *testProviders) waitSpans(t *testing.T, n int) []tracetest.SpanStub {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for {
		s := p.spans()
		if len(s) >= n {
			return s
		}
		if time.Now().After(deadline) {
			t.Fatalf("%d spans ended, want %d", len(s), n)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// metrics returns the metrics of this package's scope by name.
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

// attrsOf maps attributes by key.
func attrsOf(kvs []attribute.KeyValue) map[string]any {
	m := map[string]any{}
	for _, kv := range kvs {
		m[string(kv.Key)] = kv.Value.AsInterface()
	}
	return m
}

func setAttrs(s attribute.Set) map[string]any { return attrsOf(s.ToSlice()) }

// usePropagators installs W3C trace context and baggage for one test.
func usePropagators(t *testing.T) {
	t.Helper()
	prev := otel.GetTextMapPropagator()
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
	t.Cleanup(func() { otel.SetTextMapPropagator(prev) })
}

// captureDiag hooks diagLogger for one test and returns its text.
type syncBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

func captureDiag(t *testing.T) *syncBuffer {
	t.Helper()
	buf := &syncBuffer{}
	prev := diagLogger
	diagLogger = slog.New(slog.NewTextHandler(buf, &slog.HandlerOptions{Level: slog.LevelDebug}))
	t.Cleanup(func() { diagLogger = prev })
	return buf
}

func countLines(text, sub string) int {
	n := 0
	for _, l := range strings.Split(text, "\n") {
		if strings.Contains(l, sub) {
			n++
		}
	}
	return n
}

// record is one failure record captured from exclog.EmitScoped.
type record struct {
	ctx   context.Context
	err   error
	attrs map[string]any
	scope string
}

// captureRecords stubs the record channel for one test.
func captureRecords(t *testing.T) *[]record {
	t.Helper()
	var mu sync.Mutex
	var out []record
	prev := exclog.EmitScoped
	exclog.EmitScoped = func(ctx context.Context, err error, attrs []attribute.KeyValue, name, version string) string {
		mu.Lock()
		defer mu.Unlock()
		out = append(out, record{ctx: ctx, err: err, attrs: attrsOf(attrs), scope: name + "@" + version})
		return ""
	}
	t.Cleanup(func() { exclog.EmitScoped = prev })
	return &out
}

// fakeConfirmation is a controllable deferred confirmation.
type fakeConfirmation struct {
	done chan struct{}
	ack  bool
	once sync.Once
}

func newFakeConfirmation() *fakeConfirmation { return &fakeConfirmation{done: make(chan struct{})} }

func (f *fakeConfirmation) resolve(ack bool) {
	f.once.Do(func() {
		f.ack = ack
		close(f.done)
	})
}
func (f *fakeConfirmation) Done() <-chan struct{} { return f.done }
func (f *fakeConfirmation) Acked() bool {
	select {
	case <-f.done:
		return f.ack
	default:
		return false
	}
}

// fakeAcker records the settlement calls that reach the channel.
type fakeAcker struct {
	mu    sync.Mutex
	calls []string
}

func (f *fakeAcker) add(s string) {
	f.mu.Lock()
	f.calls = append(f.calls, s)
	f.mu.Unlock()
}
func (f *fakeAcker) Ack(tag uint64, multiple bool) error {
	f.add(fmt.Sprintf("ack %d %v", tag, multiple))
	return nil
}
func (f *fakeAcker) Nack(tag uint64, multiple, requeue bool) error {
	f.add(fmt.Sprintf("nack %d %v %v", tag, multiple, requeue))
	return nil
}
func (f *fakeAcker) Reject(tag uint64, requeue bool) error {
	f.add(fmt.Sprintf("reject %d %v", tag, requeue))
	return nil
}

// goroutinesSettle waits until the package's goroutines are back to want.
func goroutinesSettle(t *testing.T, want int64) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for helperGoroutines.Load() != want {
		if time.Now().After(deadline) {
			t.Fatalf("helper goroutines = %d, want %d", helperGoroutines.Load(), want)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// remoteParent is a sampled remote span context.
func remoteParent(t *testing.T, traceHex, spanHex string) trace.SpanContext {
	t.Helper()
	tid, err := trace.TraceIDFromHex(traceHex)
	if err != nil {
		t.Fatal(err)
	}
	sid, err := trace.SpanIDFromHex(spanHex)
	if err != nil {
		t.Fatal(err)
	}
	return trace.NewSpanContext(trace.SpanContextConfig{TraceID: tid, SpanID: sid, TraceFlags: trace.FlagsSampled, Remote: true})
}

// delivery is a test delivery from a wrapped consumer on acker.
func wrappedDelivery(t *testing.T, acker amqp.Acknowledger, queue string, flags QueueFlags, d amqp.Delivery) amqp.Delivery {
	t.Helper()
	src := make(chan amqp.Delivery, 1)
	d.Acknowledger = acker
	src <- d
	close(src)
	out := wrapDeliveries(src, acker, queue, flags)
	got, ok := <-out
	if !ok {
		t.Fatal("no delivery forwarded")
	}
	for range out {
	}
	return got
}
