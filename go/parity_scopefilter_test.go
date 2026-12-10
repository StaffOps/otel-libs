package otelhelper

// Parity kind scope_filter (design SF-D8 of specs/scope-filter, task SFT3,
// 2026-12-10). Format: parity/README.md.
//
// Seams (recorded in parity/README.md):
//   - span reader: an in-memory exporter registered on the installed SDK
//     TracerProvider, reached through paritySDKTracerProvider. SF-D6.a has
//     Setup export SDKTracerProvider() (task SFT4); until then the stub below
//     type-asserts the global, which is the SDK provider while no filter is
//     installed. SFT4 replaces the stub's body with SDKTracerProvider().
//   - meter reader: the installed SDK MeterProvider's first pipeline reader
//     (the helper's Prometheus or periodic reader), reached by reflection and
//     collected with the public sdkmetric.Reader.Collect.
//   - code key disabled_tracers: parityDisabledTracersOption. Go has no
//     WithDisabledTracers yet (SFT4), so the adapter reports a setup error
//     naming the task instead of applying nothing (parity/README.md, "Until
//     SFT4–SFT7"); SFT4 makes it return WithDisabledTracers(list).
//
// Go context is always explicit, so input.explicit_context changes nothing
// here: the library span is started with the parent context in both cases.

import (
	"context"
	"errors"
	"reflect"
	"sort"
	"strings"
	"testing"
	"unsafe"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

// errDisabledTracersPending: the Go API for the code key does not exist yet.
var errDisabledTracersPending = errors.New("disabled_tracers: otelhelper has no WithDisabledTracers yet (task SFT4 of specs/scope-filter)")

// parityDisabledTracersOption maps the code key disabled_tracers (nil = not
// set, an empty slice = explicitly empty, as WithDisabledMetrics). A variable
// so TestParityCodeOptionsDisabledTracers can see the slice it receives. SFT4:
// return WithDisabledTracers(list), nil.
var parityDisabledTracersOption = func(list []string) (Option, error) {
	_ = list
	return nil, errDisabledTracersPending
}

// paritySDKTracerProvider is the stub of SDKTracerProvider() (SF-D6.a, SFT4).
func paritySDKTracerProvider() (*sdktrace.TracerProvider, bool) {
	tp, ok := otel.GetTracerProvider().(*sdktrace.TracerProvider)
	return tp, ok
}

// Fixed ids of the logging kind's span context, used as the remote parent.
var (
	scopeFilterRemoteTraceID, _ = trace.TraceIDFromHex("4bf92f3577b34da6a3ce929d0e0e4736")
	scopeFilterRemoteSpanID, _  = trace.SpanIDFromHex("00f067aa0ba902b7")
)

func runScopeFilter(opts []Option, input map[string]any) map[string]any {
	scope, _ := input["scope"].(string)
	if scope == "" {
		scope = "parity.lib"
	}
	obtain, _ := input["obtain"].(string)
	parentMode, _ := input["parent"].(string)
	libraryMeter, _ := input["library_meter"].(bool)

	var libTracer trace.Tracer
	if obtain == "before_setup" {
		libTracer = otel.Tracer(scope)
	}
	shutdown, snap := setupForCase(opts)
	defer shutdownQuick(shutdown)
	if snap["error"] != nil {
		return snap
	}
	tp, ok := paritySDKTracerProvider()
	if !ok {
		return map[string]any{"adapter_error": "span reader: the global tracer provider is not the SDK provider; use SDKTracerProvider() (task SFT4)"}
	}
	exp := tracetest.NewInMemoryExporter()
	tp.RegisterSpanProcessor(sdktrace.NewSimpleSpanProcessor(exp))
	if libTracer == nil {
		libTracer = otel.Tracer(scope)
	}
	app := otel.Tracer("parity.app")

	base := context.Background()
	var parent trace.Span
	switch parentMode {
	case "", "local":
		base, parent = app.Start(context.Background(), "parity-parent")
	case "remote":
		base = trace.ContextWithRemoteSpanContext(base, trace.NewSpanContext(trace.SpanContextConfig{
			TraceID: scopeFilterRemoteTraceID, SpanID: scopeFilterRemoteSpanID, TraceFlags: trace.FlagsSampled, Remote: true,
		}))
	}
	libCtx, library := libTracer.Start(base, "parity-library")
	carrier := propagation.MapCarrier{}
	otel.GetTextMapPropagator().Inject(libCtx, carrier)
	_, child := app.Start(libCtx, "parity-child")
	child.End()
	library.End()
	if parent != nil {
		parent.End()
	}
	if libraryMeter {
		counter, err := otel.Meter(scope).Int64Counter("parity.lib.calls")
		if err != nil {
			return map[string]any{"adapter_error": "library meter: " + err.Error()}
		}
		counter.Add(context.Background(), 1)
		names, err := scopeMetricNames(scope)
		if err != nil {
			return map[string]any{"adapter_error": "meter reader: " + err.Error()}
		}
		snap["metric_names"] = names
	}
	_ = tp.ForceFlush(context.Background())

	var parentID trace.SpanID
	if parent != nil && parent.SpanContext().IsValid() {
		parentID = parent.SpanContext().SpanID()
	}
	spans := exp.GetSpans()
	names := []any{}
	var libID trace.SpanID
	var childStub *tracetest.SpanStub
	sorted := make([]string, 0, len(spans))
	for i := range spans {
		sorted = append(sorted, spans[i].Name)
		switch spans[i].Name {
		case "parity-library":
			libID = spans[i].SpanContext.SpanID()
		case "parity-child":
			childStub = &spans[i]
		}
	}
	sort.Strings(sorted)
	for _, n := range sorted {
		names = append(names, n)
	}
	snap["span_names"] = names
	classify := func(id trace.SpanID) string {
		switch {
		case libID.IsValid() && id == libID:
			return "library"
		case parentID.IsValid() && id == parentID:
			return "parent"
		case id == scopeFilterRemoteSpanID:
			return "remote"
		case !id.IsValid():
			return "root"
		}
		return "other"
	}
	if childStub == nil {
		snap["child_parent"] = "not_recorded"
	} else {
		snap["child_parent"] = classify(childStub.Parent.SpanID())
	}
	snap["injected_parent"] = "root"
	if tpHeader := carrier.Get("traceparent"); tpHeader != "" {
		parts := strings.Split(tpHeader, "-")
		if len(parts) != 4 {
			return map[string]any{"adapter_error": "injected traceparent unreadable: " + tpHeader}
		}
		id, err := trace.SpanIDFromHex(parts[2])
		if err != nil {
			return map[string]any{"adapter_error": "injected traceparent unreadable: " + tpHeader}
		}
		snap["injected_parent"] = classify(id)
	}
	return snap
}

// scopeMetricNames collects the installed MeterProvider's first reader and
// returns the sorted instrument names of the meter named scope.
func scopeMetricNames(scope string) ([]any, error) {
	mp, ok := otel.GetMeterProvider().(*sdkmetric.MeterProvider)
	if !ok {
		return nil, errors.New("the global meter provider is not the SDK provider")
	}
	pipes := reflect.ValueOf(mp).Elem().FieldByName("pipes")
	if !pipes.IsValid() || pipes.Kind() != reflect.Slice {
		return nil, errors.New("SDK MeterProvider has no pipes slice (sdk/metric internals changed)")
	}
	if pipes.Len() == 0 {
		return nil, errors.New("the SDK MeterProvider has no pipeline (no metric reader installed)")
	}
	pipe := pipes.Index(0)
	if pipe.Kind() != reflect.Pointer || pipe.IsNil() || pipe.Elem().Kind() != reflect.Struct {
		return nil, errors.New("SDK pipeline is not a pointer to a struct (sdk/metric internals changed)")
	}
	field := pipe.Elem().FieldByName("reader")
	if !field.IsValid() || field.Kind() != reflect.Interface {
		return nil, errors.New("SDK pipeline has no reader field (sdk/metric internals changed)")
	}
	reader, ok := reflect.NewAt(field.Type(), unsafe.Pointer(field.UnsafeAddr())).Elem().Interface().(sdkmetric.Reader)
	if !ok || reader == nil {
		return nil, errors.New("SDK pipeline reader is not an sdkmetric.Reader")
	}
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		return nil, err
	}
	var found []string
	for _, sm := range rm.ScopeMetrics {
		if sm.Scope.Name != scope {
			continue
		}
		for _, m := range sm.Metrics {
			found = append(found, m.Name)
		}
	}
	sort.Strings(found)
	out := []any{}
	for _, n := range found {
		out = append(out, n)
	}
	return out, nil
}

// TestParityCodeOptionsDisabledTracers: the code key keeps nil vs empty (SF9):
// absent passes nothing, [] passes a non-nil empty slice, a malformed value is
// unsupported (an adapter error), and the missing Go API is a pending error.
func TestParityCodeOptionsDisabledTracers(t *testing.T) {
	orig := parityDisabledTracersOption
	t.Cleanup(func() { parityDisabledTracersOption = orig })
	var got []string
	calls := 0
	parityDisabledTracersOption = func(list []string) (Option, error) {
		got, calls = list, calls+1
		return func(*Options) {}, nil
	}
	if opts, bad, pending := codeOptions(map[string]any{}, nil); len(opts) != 0 || len(bad) != 0 || pending != nil || calls != 0 {
		t.Errorf("absent: opts=%d bad=%v pending=%v calls=%d", len(opts), bad, pending, calls)
	}
	if opts, bad, pending := codeOptions(map[string]any{"disabled_tracers": []any{}}, nil); len(opts) != 1 || len(bad) != 0 || pending != nil || got == nil || len(got) != 0 {
		t.Errorf("[]: opts=%d bad=%v pending=%v list=%#v (want a non-nil empty slice)", len(opts), bad, pending, got)
	}
	if _, bad, _ := codeOptions(map[string]any{"disabled_tracers": "parity.lib"}, nil); len(bad) != 1 {
		t.Errorf("string value: unsupported=%v, want one entry", bad)
	}
	if _, bad, _ := codeOptions(map[string]any{"disabled_tracers": nil}, nil); len(bad) != 1 {
		t.Errorf("null value: unsupported=%v, want one entry", bad)
	}
	parityDisabledTracersOption = orig
	if _, _, pending := codeOptions(map[string]any{"disabled_tracers": []any{"x"}}, nil); !errors.Is(pending, errDisabledTracersPending) {
		t.Errorf("pending=%v, want errDisabledTracersPending (until SFT4)", pending)
	}
}
