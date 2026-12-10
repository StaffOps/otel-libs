package otelhelper

import (
	"go.opentelemetry.io/otel/propagation"
)

// Options holds configuration for the OTel helper. Fields are set through the
// With* options; anything left unset is resolved from the environment
// (code > standard OTEL_* env > legacy env > default — design D1).
type Options struct {
	// ServiceName sets service.name in code; it beats service.name in
	// ResourceAttributes. Empty = ResourceAttributes > OTEL_SERVICE_NAME >
	// OTEL_RESOURCE_ATTRIBUTES > SERVICE_NAME (deprecated) > SDK default
	// unknown_service:<exe>; a blank value at any level counts as unset.
	// After Setup it holds the effective name.
	ServiceName string
	// Environment sets deployment.environment.name in code; it beats the same
	// key in ResourceAttributes. Empty = ResourceAttributes >
	// OTEL_RESOURCE_ATTRIBUTES > ENVIRONMENT (deprecated alias) > absent; a
	// blank value at any level counts as unset.
	// After Setup it holds the effective value ("" when absent).
	Environment DeploymentEnvironment
	// OtelEndpoint is the generic OTLP endpoint set in code: a URL
	// ("http://collector:4318/otlp") or a schemeless host:port. For
	// http/protobuf "/v1/<signal>" is appended. Empty = SDK env resolution.
	OtelEndpoint string
	// TracesEndpoint, MetricsEndpoint and LogsEndpoint set a per-signal OTLP
	// endpoint in code, used verbatim (no "/v1/<signal>" appended).
	TracesEndpoint  string
	MetricsEndpoint string
	LogsEndpoint    string
	DebugLevel      bool
	// Insecure selects plaintext for schemeless endpoints (WithInsecure). With
	// a URL the scheme decides.
	Insecure bool
	// ExportTimeoutMs is the OTLP export timeout set in code. 0 = not set:
	// OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT, else the SDK default (10 s).
	ExportTimeoutMs    int
	SampleRatio        float64
	ResourceAttributes map[string]string
	DisabledSignals    []string
	DisabledMetrics    []string
	// MetricExporters selects the active metric exporters: "otlp",
	// "prometheus", "console", "none". Nil = resolve from
	// OTEL_METRICS_EXPORTER, falling back to legacy inference (otlp when a
	// metrics endpoint is configured, prometheus otherwise).
	MetricExporters []string
	// ExportIntervalMs is the metric export interval for periodic readers.
	// 0 = resolve from OTEL_METRIC_EXPORT_INTERVAL, else 30000.
	ExportIntervalMs int
	// PrometheusMetricsPort is the port for the standalone /metrics listener.
	// Default: 9464 (OTEL_HELPER_METRICS_PORT). 0 disables the listener while
	// keeping the Prometheus reader active for MetricsHandler().
	PrometheusMetricsPort int
	// HTTPOptInMetrics records the HTTP metrics semconv v1.45 makes opt-in
	// (contract D1 "HTTP opt-in metrics", ruled 2026-11-06, A30). In Go
	// (otelhttp v0.73) they are http.server.request.body.size,
	// http.server.response.body.size, http.client.request.body.size and
	// http.client.active_requests; there is no http.server.active_requests
	// instrument. false (default) = only http.server.request.duration and
	// http.client.request.duration, plus the names the user lists in otelhttp's
	// own OTEL_GO_X_HTTP_METRICS_OPTIN. Resolved from
	// OTEL_HELPER_HTTP_OPT_IN_METRICS unless set in code.
	HTTPOptInMetrics bool
	// OtlpProtocol selects the OTLP wire protocol: "grpc" or "http/protobuf".
	// Empty = OTEL_EXPORTER_OTLP_<SIGNAL>_PROTOCOL > OTEL_EXPORTER_OTLP_PROTOCOL
	// > port-4318 inference on that signal's endpoint > grpc.
	OtlpProtocol string
	// Compression set in code: "gzip" or "none". Empty =
	// OTEL_EXPORTER_OTLP[_<SIGNAL>]_COMPRESSION, else gzip (design D1.d).
	Compression string
	// HealthPaths are the HTTP paths whose server spans are dropped (exact,
	// case-insensitive, trailing slash and query ignored; design D5). Nil =
	// DefaultHealthPaths(); empty = no HTTP path is dropped. gRPC
	// grpc.health.v1.Health/* (Check, Watch, List) is always dropped.
	HealthPaths []string
	// DisabledTracers lists tracer-name patterns whose tracers record nothing
	// (WithDisabledTracers; specs/scope-filter SF1). Nil or no usable item =
	// the feature is off. No environment variable sets it (SF6).
	DisabledTracers []string

	// Flags recording that a value came from code (sentinels, G10/R8).
	insecureExplicit   bool
	serviceNameSet     bool
	environmentSet     bool
	exportTimeoutSet   bool
	exportIntervalSet  bool
	sampleRatioSet     bool
	disabledSignalsSet bool
	disabledMetricsSet bool
	metricsPortSet     bool
	httpOptInSet       bool
	// prometheusHost: the standalone listener's bind address from
	// OTEL_EXPORTER_PROMETHEUS_HOST ("" = every interface; A29).
	prometheusHost string
	// exemplarFilter: OTEL_METRICS_EXEMPLAR_FILTER as the helper resolved it
	// (trace_based, always_on or always_off; A48).
	exemplarFilter string

	// Resolution results (filled by resolveFromEnv / lazily).
	identityResolved    bool
	sampleRatioFromEnv  bool              // SampleRatio came from OTEL_HELPER_SAMPLE_RATIO
	envResource         map[string]string // OTEL_RESOURCE_ATTRIBUTES as the helper parsed it
	envResourceEcho     bool              // the SDK's own parse of it would echo items (quietResourceEnvEcho)
	serviceInstanceID   string
	sdkDisabled         bool
	exports             map[string]*signalExport
	tracesExporters     []string
	logsExporters       []string
	codeMetricExporters bool
	// metricsEnvExportersSet: OTEL_METRICS_EXPORTER parsed to a valid entry.
	metricsEnvExportersSet bool
	metricExportersInvalid []string
	// metricIntervalMs is the interval Setup gave the periodic readers
	// (parity seam: read through installedOptions, set only in Setup).
	metricIntervalMs int
	propagator       propagation.TextMapPropagator
	resolveErrs      []error
	warned           map[string]bool
}

// IsSignalEnabled returns true if the signal is not in DisabledSignals (case-insensitive).
func (o *Options) IsSignalEnabled(signal string) bool {
	for _, s := range o.DisabledSignals {
		if asciiLower(s) == asciiLower(signal) {
			return false
		}
	}
	return true
}

// Option is a functional option for Setup.
type Option func(*Options)

// WithServiceName sets service.name, overriding every environment variable.
func WithServiceName(name string) Option {
	return func(o *Options) { o.ServiceName = name; o.serviceNameSet = true }
}

// WithEnvironment sets deployment.environment.name. Values other than
// LOCAL/DEV/HML/PRD are emitted verbatim.
func WithEnvironment(env DeploymentEnvironment) Option {
	return func(o *Options) { o.Environment = env; o.environmentSet = true }
}

// WithDebug enables debug mode (DEBUG log level, debug=true marker on entry
// spans — no parent or a remote parent, ADR-006), overriding
// OTEL_HELPER_DEBUG_LEVEL.
func WithDebug() Option { return func(o *Options) { o.DebugLevel = true } }

// WithEndpoint sets the generic OTLP endpoint (URL or schemeless host:port).
// For http/protobuf the helper appends "/v1/<signal>" to the URL path.
func WithEndpoint(endpoint string) Option { return func(o *Options) { o.OtelEndpoint = endpoint } }

// WithTracesEndpoint sets the traces endpoint URL. Its path is used verbatim (no
// "/v1/traces" appended); the schemeless and portless-gRPC shims still apply.
func WithTracesEndpoint(endpoint string) Option {
	return func(o *Options) { o.TracesEndpoint = endpoint }
}

// WithMetricsEndpoint sets the metrics endpoint URL. Its path is used verbatim (no
// "/v1/metrics" appended); the schemeless and portless-gRPC shims still apply.
func WithMetricsEndpoint(endpoint string) Option {
	return func(o *Options) { o.MetricsEndpoint = endpoint }
}

// WithLogsEndpoint sets the logs endpoint URL. Its path is used verbatim (no
// "/v1/logs" appended); the schemeless and portless-gRPC shims still apply.
func WithLogsEndpoint(endpoint string) Option {
	return func(o *Options) { o.LogsEndpoint = endpoint }
}

// WithOtlpProtocol selects the OTLP wire protocol ("grpc" or "http/protobuf")
// for every signal, overriding the environment and the port-based inference.
func WithOtlpProtocol(protocol string) Option {
	return func(o *Options) { o.OtlpProtocol = protocol }
}

// WithSampleRatio sets the head-sampling ratio in [0, 1] for root spans:
// ParentBased(TraceIDRatioBased(ratio)), overriding OTEL_TRACES_SAMPLER and the
// deprecated OTEL_HELPER_SAMPLE_RATIO whatever the value (1.0 included).
// Out-of-range or NaN fails Setup.
func WithSampleRatio(ratio float64) Option {
	return func(o *Options) { o.SampleRatio = ratio; o.sampleRatioSet = true }
}

// WithExportTimeout sets the OTLP export timeout (ms) for every signal.
func WithExportTimeout(ms int) Option {
	return func(o *Options) { o.ExportTimeoutMs = ms; o.exportTimeoutSet = true }
}

// WithCompression sets the OTLP compression (CompressionGzip or
// CompressionNone) for every signal, overriding the environment.
func WithCompression(compression string) Option {
	return func(o *Options) { o.Compression = compression }
}

// WithResourceAttributes adds resource attributes set in code; each key wins
// over the same key in OTEL_RESOURCE_ATTRIBUTES. WithServiceName and
// WithEnvironment win over service.name / deployment.environment.name here,
// a blank identity value counts as unset, telemetry.sdk.* are ignored (the
// SDK sets them; warned once), and an empty key fails Setup.
func WithResourceAttributes(attrs map[string]string) Option {
	return func(o *Options) { o.ResourceAttributes = attrs }
}

// WithDisabledSignals disables "traces", "metrics" and/or "logs"; other
// names fail Setup. Overrides OTEL_HELPER_DISABLED_SIGNALS (deprecated); a
// non-nil empty slice disables nothing and still overrides it, nil means "not
// set" (env).
func WithDisabledSignals(signals []string) Option {
	return func(o *Options) { o.DisabledSignals = signals; o.disabledSignalsSet = signals != nil }
}

// WithDisabledMetrics drops instruments whose name matches any path.Match
// pattern, overriding OTEL_HELPER_DISABLED_METRICS. A non-nil empty slice
// disables nothing and still overrides the env; nil means "not set" (env).
func WithDisabledMetrics(patterns []string) Option {
	return func(o *Options) { o.DisabledMetrics = patterns; o.disabledMetricsSet = patterns != nil }
}

// WithDisabledTracers disables the tracers whose name (the instrumentation
// scope name) matches a pattern: "*" matches any run of characters ("." and "/"
// included), "?" exactly one, every other character is literal, anchored at both
// ends, case-sensitive. A disabled tracer records and exports nothing and
// returns a non-recording span that carries the parent's span context, so a
// span started under it (the helper's HTTP client span included) gets the
// original parent, an injected traceparent and log records carry the parent's
// ids, and nothing in the trace tree is orphaned. Use it for libraries that
// trace through the global provider with no switch of their own (Kiota:
// "github.com/microsoft/kiota-http-go", "github.com/microsoft/kiota-abstractions-go").
//
// Items are trimmed; blank items are ignored and duplicates collapsed. Nil or
// a list with no usable item changes nothing: the SDK TracerProvider is
// installed as the global one, as without the option. Otherwise the global
// provider is a wrapper: use SDKTracerProvider instead of asserting
// otel.GetTracerProvider() to *sdktrace.TracerProvider. Names starting with
// "StaffOps.OtelHelper." (the helper's own packages) are never disabled. The
// option applies to traces only (meters and loggers are unaffected) and is
// read by Setup only: tracers obtained before the first Setup keep that
// Setup's list. No environment variable sets it.
func WithDisabledTracers(patterns []string) Option {
	return func(o *Options) { o.DisabledTracers = patterns }
}

// WithHTTPOptInMetrics turns the HTTP opt-in metrics on or off (see
// Options.HTTPOptInMetrics), overriding OTEL_HELPER_HTTP_OPT_IN_METRICS and
// OTEL_GO_X_HTTP_METRICS_OPTIN whatever the value (A30). When on, the helper
// adds the metric names to OTEL_GO_X_HTTP_METRICS_OPTIN in the process
// environment, which otelhttp reads when a handler or a transport is built:
// call NewHTTPHandler and NewHTTPTransport after Setup.
func WithHTTPOptInMetrics(on bool) Option {
	return func(o *Options) { o.HTTPOptInMetrics = on; o.httpOptInSet = true }
}

// WithPrometheusMetricsPort sets the standalone /metrics listener port in
// [0, 65535] (0 = no listener), overriding OTEL_EXPORTER_PROMETHEUS_PORT and
// OTEL_HELPER_METRICS_PORT whatever the value (9464 included).
func WithPrometheusMetricsPort(port int) Option {
	return func(o *Options) { o.PrometheusMetricsPort = port; o.metricsPortSet = true }
}

// WithMetricExporters selects the active metric exporters ("otlp",
// "prometheus", "console", "none"; trimmed, case-insensitive, duplicates
// dropped), overriding OTEL_METRICS_EXPORTER, the endpoint-based default and
// the deprecated OTEL_HELPER_DISABLED_SIGNALS for metrics. An unknown value
// ("logging" included: it is an alias in the environment only), "none" with
// other values, or "otlp" without a metrics endpoint fails Setup.
func WithMetricExporters(exporters ...string) Option {
	return func(o *Options) {
		o.MetricExporters = exporters
		if o.MetricExporters == nil {
			o.MetricExporters = []string{}
		}
	}
}

// WithExportInterval sets the metric export interval in milliseconds,
// overriding OTEL_METRIC_EXPORT_INTERVAL. A value outside [1, 2147483647]
// fails Setup (design D1 row "Metric export interval").
func WithExportInterval(ms int) Option {
	return func(o *Options) { o.ExportIntervalMs = ms; o.exportIntervalSet = true }
}

// WithoutMetricsListener disables the standalone /metrics listener. The
// Prometheus reader stays active; mount MetricsHandler() on the app's own mux.
func WithoutMetricsListener() Option {
	return func(o *Options) { o.PrometheusMetricsPort = 0; o.metricsPortSet = true }
}

// WithHealthPaths replaces DefaultHealthPaths: server spans of requests to
// these paths are not recorded, while the requests still count in the HTTP
// server metrics. Matching is exact and case-insensitive, ignoring a trailing
// slash and the query. WithHealthPaths() with no paths traces every path.
// Each path must be ASCII, start with "/" and carry no query, fragment or
// comma (parity with Python, where a comma would split the upstream list).
// The list also applies to NewHTTPTransport. gRPC health RPCs are dropped
// regardless.
func WithHealthPaths(paths ...string) Option {
	return func(o *Options) {
		o.HealthPaths = append([]string{}, paths...)
	}
}

// healthPaths returns (a copy of) the effective health path list.
func (o *Options) healthPaths() []string {
	if o.HealthPaths == nil {
		return DefaultHealthPaths()
	}
	return append([]string{}, o.HealthPaths...)
}

// WithInsecure selects plaintext (true) or TLS (false) for schemeless
// endpoints, overriding OTEL_EXPORTER_OTLP_INSECURE. It must agree with the
// scheme of an endpoint URL set in code.
func WithInsecure(insecure bool) Option {
	return func(o *Options) { o.Insecure = insecure; o.insecureExplicit = true }
}

// resolvedMetricExporters returns the active metric exporters after resolution.
// "none" (or an empty list) resolves to nil (metrics disabled).
func (o *Options) resolvedMetricExporters() []string {
	if o.MetricExporters == nil {
		if o.export(signalMetrics).configured {
			return []string{"otlp"}
		}
		return []string{"prometheus"}
	}
	var out []string
	for _, e := range o.MetricExporters {
		if e != "none" {
			out = append(out, e)
		}
	}
	if len(out) != len(o.MetricExporters) {
		return nil // a "none" entry disables metrics
	}
	return out
}

func (o *Options) hasMetricExporter(name string) bool {
	return containsStr(o.resolvedMetricExporters(), name)
}

// signalExporters returns the exporters for traces or logs: OTEL_<S>_EXPORTER,
// default "otlp".
func (o *Options) signalExporters(signal string) []string {
	list := o.tracesExporters
	if signal == signalLogs {
		list = o.logsExporters
	}
	if list == nil {
		return []string{"otlp"}
	}
	return list
}

func newOptions(opts ...Option) *Options {
	o := &Options{
		SampleRatio:           1.0,
		ResourceAttributes:    make(map[string]string),
		PrometheusMetricsPort: 9464,
	}
	for _, opt := range opts {
		opt(o)
	}
	o.resolveFromEnv()
	return o
}
