package otelhelper

// Contract tests for OTEL_METRICS_EXPORTER / OTEL_METRIC_EXPORT_INTERVAL (US-1, US-2, US-6).
// Cross-language parity: python/tests/test_metrics_contract.py and
// dotnet/StaffOps.OtelHelper.Tests/MetricsContractTests.cs assert the same table.

import (
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"reflect"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/otel/sdk/resource"
)

func resolvedOptions(t *testing.T, opts ...Option) *Options {
	t.Helper()
	return newOptions(opts...)
}

// --- US-1: exporter resolution table ---

func Test_Exporters_UnsetWithEndpoint_IsOtlp(t *testing.T) {
	o := resolvedOptions(t, WithEndpoint("collector:4317"))
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"otlp"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [otlp]", got)
	}
}

func Test_Exporters_UnsetWithoutEndpoint_IsPrometheus(t *testing.T) {
	t.Setenv(EnvCollectorEndpoint, "")
	o := resolvedOptions(t)
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"prometheus"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [prometheus]", got)
	}
}

func Test_Exporters_PrometheusOnly_EvenWithEndpoint(t *testing.T) {
	t.Setenv(EnvMetricsExporter, "prometheus")
	o := resolvedOptions(t, WithEndpoint("collector:4317"))
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"prometheus"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [prometheus]", got)
	}
}

func Test_Exporters_DualMode(t *testing.T) {
	t.Setenv(EnvMetricsExporter, "otlp,prometheus")
	o := resolvedOptions(t, WithEndpoint("collector:4317"))
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"otlp", "prometheus"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [otlp prometheus]", got)
	}
}

func Test_Exporters_None_DisablesMetrics(t *testing.T) {
	t.Setenv(EnvMetricsExporter, "none")
	o := resolvedOptions(t, WithEndpoint("collector:4317"), WithServiceName("svc"))
	if err := o.validate(); err != nil {
		t.Fatalf("validate() error = %v", err)
	}
	if got := o.resolvedMetricExporters(); len(got) != 0 {
		t.Errorf("resolvedMetricExporters() = %v, want empty", got)
	}
}

func Test_Exporters_CaseAndWhitespaceTolerant(t *testing.T) {
	t.Setenv(EnvMetricsExporter, " OTLP , Prometheus ")
	o := resolvedOptions(t, WithEndpoint("collector:4317"))
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"otlp", "prometheus"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [otlp prometheus]", got)
	}
}

func Test_Exporters_ExplicitOptionBeatsEnv(t *testing.T) {
	t.Setenv(EnvMetricsExporter, "otlp")
	o := resolvedOptions(t, WithEndpoint("collector:4317"), WithMetricExporters("prometheus"))
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"prometheus"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [prometheus]", got)
	}
}

// R8 (0.3.0): invalid env values warn and fall back; the same values passed
// in code fail Setup. Before A3 the env cases below failed validation
// (parity metrics.exporter_env_unknown_warns, metrics.otlp_env_without_endpoint_warns,
// metrics.exporter_none_combined_warns were xfail:A3).

func Test_Exporters_UnknownEnvValue_WarnsAndFallsBack(t *testing.T) {
	logs := captureDiag(t)
	t.Setenv(EnvMetricsExporter, "statsd")
	o := resolvedOptions(t, WithServiceName("svc"))
	if err := o.validate(); err != nil {
		t.Fatalf("validate() = %v, want nil (env values warn, never fail)", err)
	}
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"prometheus"}) {
		t.Errorf("resolvedMetricExporters() = %v, want legacy inference [prometheus]", got)
	}
	if !strings.Contains(logs.String(), EnvMetricsExporter) || !strings.Contains(logs.String(), "statsd") {
		t.Errorf("no warning naming %s/statsd: %q", EnvMetricsExporter, logs.String())
	}
}

func Test_Exporters_UnknownCodeValue_FailsValidation(t *testing.T) {
	o := resolvedOptions(t, WithServiceName("svc"), WithMetricExporters("statsd"))
	err := o.validate()
	if err == nil || !strings.Contains(err.Error(), "statsd") || !strings.Contains(err.Error(), "valid values") ||
		!strings.Contains(err.Error(), "WithMetricExporters") {
		t.Errorf("validate() = %v, want unknown-exporter error naming the option and valid values", err)
	}
}

func Test_Exporters_OtlpEnvWithoutEndpoint_WarnsAndInfers(t *testing.T) {
	logs := captureDiag(t)
	t.Setenv(EnvCollectorEndpoint, "")
	t.Setenv(EnvMetricsExporter, "otlp")
	o := resolvedOptions(t, WithServiceName("svc"))
	if err := o.validate(); err != nil {
		t.Fatalf("validate() = %v, want nil", err)
	}
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"prometheus"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [prometheus]", got)
	}
	if !strings.Contains(logs.String(), EnvMetricsExporter) {
		t.Errorf("no warning naming %s: %q", EnvMetricsExporter, logs.String())
	}
}

func Test_Exporters_OtlpCodeWithoutEndpoint_FailsValidation(t *testing.T) {
	t.Setenv(EnvCollectorEndpoint, "")
	o := resolvedOptions(t, WithServiceName("svc"), WithMetricExporters("otlp"))
	err := o.validate()
	if err == nil || !strings.Contains(err.Error(), "requires an endpoint") {
		t.Errorf("validate() = %v, want otlp-without-endpoint error", err)
	}
}

func Test_Exporters_OtlpEnvWithPerSignalEndpoint_IsOtlp(t *testing.T) {
	t.Setenv(EnvMetricsExporter, "otlp")
	t.Setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "http://collector:4318/v1/metrics")
	o := resolvedOptions(t, WithServiceName("svc"))
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"otlp"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [otlp]", got)
	}
}

func Test_Exporters_NoneCombinedEnv_WarnsAndDisables(t *testing.T) {
	logs := captureDiag(t)
	t.Setenv(EnvMetricsExporter, "none,prometheus")
	o := resolvedOptions(t, WithServiceName("svc"))
	if err := o.validate(); err != nil {
		t.Fatalf("validate() = %v, want nil", err)
	}
	if got := o.resolvedMetricExporters(); len(got) != 0 {
		t.Errorf("resolvedMetricExporters() = %v, want none", got)
	}
	if !strings.Contains(logs.String(), "combined") {
		t.Errorf("no none-combined warning: %q", logs.String())
	}
}

func Test_Exporters_NoneCombinedCode_FailsValidation(t *testing.T) {
	o := resolvedOptions(t, WithServiceName("svc"), WithMetricExporters("none", "prometheus"))
	err := o.validate()
	if err == nil || !strings.Contains(err.Error(), "cannot be combined") {
		t.Errorf("validate() = %v, want none-combined error", err)
	}
}

func Test_Exporters_LoggingAlias(t *testing.T) {
	logs := captureDiag(t)
	t.Setenv(EnvMetricsExporter, "logging")
	o := resolvedOptions(t, WithServiceName("svc"))
	if got := o.resolvedMetricExporters(); !reflect.DeepEqual(got, []string{"console"}) {
		t.Errorf("resolvedMetricExporters() = %v, want [console]", got)
	}
	if !strings.Contains(logs.String(), "logging") {
		t.Errorf("no deprecation warning for logging: %q", logs.String())
	}
	// In code "logging" is an unknown exporter (design D1 row "Exporter alias
	// logging", A19).
	o = resolvedOptions(t, WithServiceName("svc"), WithMetricExporters("logging"))
	if err := o.validate(); err == nil || !strings.Contains(err.Error(), `unknown metric exporter "logging"`) {
		t.Fatalf("validate() = %v, want unknown metric exporter \"logging\"", err)
	}
}

// --- US-2: OTEL_METRIC_EXPORT_INTERVAL precedence ---

func Test_Interval_DefaultIs30s(t *testing.T) {
	o := resolvedOptions(t)
	if o.ExportIntervalMs != 30_000 {
		t.Errorf("ExportIntervalMs = %d, want 30000", o.ExportIntervalMs)
	}
}

func Test_Interval_EnvHonored(t *testing.T) {
	t.Setenv(EnvMetricExportInterval, "5000")
	o := resolvedOptions(t)
	if o.ExportIntervalMs != 5000 {
		t.Errorf("ExportIntervalMs = %d, want 5000", o.ExportIntervalMs)
	}
}

func Test_Interval_ExplicitBeatsEnv(t *testing.T) {
	t.Setenv(EnvMetricExportInterval, "5000")
	o := resolvedOptions(t, WithExportInterval(1234))
	if o.ExportIntervalMs != 1234 {
		t.Errorf("ExportIntervalMs = %d, want 1234", o.ExportIntervalMs)
	}
}

func Test_Interval_InvalidEnvFallsBack(t *testing.T) {
	for _, v := range []string{"not-a-number", "0", "-5"} {
		logs := captureDiag(t)
		t.Setenv(EnvMetricExportInterval, v)
		o := resolvedOptions(t)
		if o.ExportIntervalMs != 30_000 {
			t.Errorf("%q: ExportIntervalMs = %d, want 30000", v, o.ExportIntervalMs)
		}
		if !strings.Contains(logs.String(), EnvMetricExportInterval) {
			t.Errorf("%q: no warning naming %s", v, EnvMetricExportInterval)
		}
	}
}

func Test_Interval_InvalidCodeFails(t *testing.T) {
	for _, v := range []int{0, -1} {
		err := resolvedOptions(t, WithExportInterval(v)).validate()
		if err == nil || !strings.Contains(err.Error(), "WithExportInterval") {
			t.Errorf("WithExportInterval(%d): validate() = %v, want error naming the option", v, err)
		}
	}
}

// --- US-1/US-6: dual-mode pipeline — same counter in /metrics scrape ---

func Test_DualMode_CounterVisibleOnMetricsHandler(t *testing.T) {
	opts := &Options{
		ServiceName:           "dual-svc",
		Environment:           LOCAL,
		OtelEndpoint:          "localhost:4317",
		Insecure:              true,
		ExportTimeoutMs:       10_000,
		SampleRatio:           1.0,
		MetricExporters:       []string{"otlp", "prometheus"},
		ExportIntervalMs:      30_000,
		PrometheusMetricsPort: 0, // mounted-handler mode
	}
	mp, srvShutdown, reg, err := configureMetrics(context.Background(), resource.Default(), opts)
	if err != nil {
		t.Fatalf("configureMetrics(dual) error = %v", err)
	}
	// Setup publishes the registry on install; do it by hand here.
	setPromRegistry(reg)
	defer setPromRegistry(nil)
	if srvShutdown != nil {
		t.Error("srvShutdown should be nil when the standalone listener is disabled")
	}
	defer func() {
		ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
		defer cancel()
		_ = mp.Shutdown(ctx)
	}()

	counter, err := mp.Meter("contract-test").Int64Counter("dual_mode_hits")
	if err != nil {
		t.Fatalf("counter error = %v", err)
	}
	counter.Add(context.Background(), 7)

	rr := httptest.NewRecorder()
	MetricsHandler().ServeHTTP(rr, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	if rr.Code != http.StatusOK {
		t.Fatalf("MetricsHandler status = %d, want 200", rr.Code)
	}
	body, _ := io.ReadAll(rr.Body)
	if !strings.Contains(string(body), "dual_mode_hits") {
		t.Errorf("/metrics scrape missing counter; body:\n%s", body)
	}
}

func Test_PrometheusOnly_WithEndpoint_NoOtlp(t *testing.T) {
	// prometheus-only with an endpoint set must not create the OTLP reader —
	// behaviorally: configureMetrics succeeds without contacting the endpoint
	// and /metrics serves.
	opts := &Options{
		ServiceName:           "prom-svc",
		Environment:           LOCAL,
		OtelEndpoint:          "localhost:4317",
		ExportTimeoutMs:       10_000,
		SampleRatio:           1.0,
		MetricExporters:       []string{"prometheus"},
		PrometheusMetricsPort: 0,
	}
	mp, _, _, err := configureMetrics(context.Background(), resource.Default(), opts)
	if err != nil {
		t.Fatalf("configureMetrics(prometheus-only) error = %v", err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	// Shutdown must be instant: no OTLP reader means no export attempt to a
	// dead endpoint (which would exhaust the timeout).
	if err := mp.Shutdown(ctx); err != nil {
		t.Errorf("shutdown error = %v (OTLP reader present?)", err)
	}
}

// --- US-4: listener robustness ---

func Test_Listener_BusyPort_FailsSetupFast(t *testing.T) {
	ln, err := net.Listen("tcp", ":0")
	if err != nil {
		t.Fatalf("net.Listen error = %v", err)
	}
	defer ln.Close()
	busyPort := ln.Addr().(*net.TCPAddr).Port

	opts := &Options{
		ServiceName:           "busy-svc",
		Environment:           LOCAL,
		ExportTimeoutMs:       10_000,
		SampleRatio:           1.0,
		MetricExporters:       []string{"prometheus"},
		PrometheusMetricsPort: busyPort,
	}
	_, _, _, err = configureMetrics(context.Background(), resource.Default(), opts)
	if err == nil || !strings.Contains(err.Error(), "MetricsHandler") {
		t.Errorf("configureMetrics(busy port) = %v, want actionable listener error", err)
	}
}

func Test_Listener_ServesAndJoinsShutdownChain(t *testing.T) {
	ln, err := net.Listen("tcp", ":0")
	if err != nil {
		t.Fatalf("net.Listen error = %v", err)
	}
	freePort := ln.Addr().(*net.TCPAddr).Port
	ln.Close()

	opts := &Options{
		ServiceName:           "listener-svc",
		Environment:           LOCAL,
		ExportTimeoutMs:       10_000,
		SampleRatio:           1.0,
		MetricExporters:       []string{"prometheus"},
		PrometheusMetricsPort: freePort,
	}
	mp, srvShutdown, _, err := configureMetrics(context.Background(), resource.Default(), opts)
	if err != nil {
		t.Fatalf("configureMetrics(listener) error = %v", err)
	}
	if srvShutdown == nil {
		t.Fatal("srvShutdown should be non-nil when the listener is active")
	}

	resp, err := http.Get(fmt.Sprintf("http://localhost:%d/metrics", freePort))
	if err != nil {
		t.Fatalf("GET /metrics error = %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Errorf("GET /metrics status = %d, want 200", resp.StatusCode)
	}

	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := srvShutdown(ctx); err != nil {
		t.Errorf("server shutdown error = %v", err)
	}
	if _, err := http.Get(fmt.Sprintf("http://localhost:%d/metrics", freePort)); err == nil {
		t.Error("listener still serving after shutdown")
	}
	_ = mp.Shutdown(ctx)
}

// --- US-2: sampler precedence (OTEL_TRACES_SAMPLER wins over helper var) ---

func Test_Sampler_StandardVarBeatsHelperVar(t *testing.T) {
	t.Setenv(EnvTracesSampler, "always_off")
	t.Setenv(EnvSampleRatio, "0.25")
	o := resolvedOptions(t)
	if o.SampleRatio != 1.0 {
		t.Errorf("SampleRatio = %v, want 1.0 (helper var ignored when %s is set)", o.SampleRatio, EnvTracesSampler)
	}

	tp, _, err := configureTracing(context.Background(), resource.Default(), o)
	if err != nil {
		t.Fatalf("configureTracing error = %v", err)
	}
	defer func() { _ = tp.Shutdown(context.Background()) }()
	// always_off from the SDK env handling: spans must not be sampled.
	_, span := tp.Tracer("t").Start(context.Background(), "probe")
	if span.SpanContext().IsSampled() {
		t.Error("span sampled; want always_off from OTEL_TRACES_SAMPLER")
	}
	span.End()
}

func Test_Sampler_HelperVarAppliesWhenStandardUnset(t *testing.T) {
	os.Unsetenv("OTEL_TRACES_SAMPLER")
	t.Setenv(EnvSampleRatio, "0.25")
	o := resolvedOptions(t)
	if o.SampleRatio != 0.25 {
		t.Errorf("SampleRatio = %v, want 0.25", o.SampleRatio)
	}
}

func Test_Sampler_ExplicitRatioBeatsStandardVar(t *testing.T) {
	// Env says always_on; explicit code says ratio 0. If explicit wins (as the
	// precedence rule demands), the span must NOT be sampled.
	t.Setenv(EnvTracesSampler, "always_on")
	o := resolvedOptions(t, WithSampleRatio(0.0))
	tp, _, err := configureTracing(context.Background(), resource.Default(), o)
	if err != nil {
		t.Fatalf("configureTracing error = %v", err)
	}
	defer func() { _ = tp.Shutdown(context.Background()) }()
	_, span := tp.Tracer("t").Start(context.Background(), "probe")
	if span.SpanContext().IsSampled() {
		t.Error("span sampled; explicit ratio 0.0 should beat OTEL_TRACES_SAMPLER=always_on")
	}
	span.End()
}

// --- US-3: MetricsHandler before setup answers 503 ---

func Test_MetricsHandler_BeforeSetup_Returns503(t *testing.T) {
	setPromRegistry(nil)
	rr := httptest.NewRecorder()
	MetricsHandler().ServeHTTP(rr, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	if rr.Code != http.StatusServiceUnavailable {
		t.Errorf("status = %d, want 503", rr.Code)
	}
}
