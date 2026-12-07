package otelhelper

import (
	"crypto/rand"
	"errors"
	"fmt"
	"math"
	"net/netip"
	"os"
	"strconv"
	"strings"

	"go.opentelemetry.io/otel/propagation"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
)

// DeploymentEnvironment is the value of deployment.environment.name. The four
// constants below switch helper behavior (log level); any other value is
// emitted verbatim and behaves like a non-LOCAL environment (ADR-003).
type DeploymentEnvironment string

const (
	LOCAL DeploymentEnvironment = "LOCAL"
	DEV   DeploymentEnvironment = "DEV"
	HML   DeploymentEnvironment = "HML"
	PRD   DeploymentEnvironment = "PRD"
)

// Environment variable names.
const (
	EnvServiceName          = "SERVICE_NAME"
	EnvOtelServiceName      = "OTEL_SERVICE_NAME"
	EnvEnvironment          = "ENVIRONMENT"
	EnvResourceAttributes   = "OTEL_RESOURCE_ATTRIBUTES"
	EnvCollectorEndpoint    = "OTEL_EXPORTER_OTLP_ENDPOINT"
	EnvInsecure             = "OTEL_EXPORTER_OTLP_INSECURE"
	EnvDebugLevel           = "OTEL_HELPER_DEBUG_LEVEL"
	EnvExtraInstrumentation = "OTEL_HELPER_EXTRA_INSTRUMENTATION"
	EnvSampleRatio          = "OTEL_HELPER_SAMPLE_RATIO"
	EnvDisabledSignals      = "OTEL_HELPER_DISABLED_SIGNALS"
	EnvDisabledMetrics      = "OTEL_HELPER_DISABLED_METRICS"
	// EnvHTTPOptInMetrics turns on the HTTP opt-in metrics (A30).
	EnvHTTPOptInMetrics     = "OTEL_HELPER_HTTP_OPT_IN_METRICS"
	EnvMetricsPort          = "OTEL_HELPER_METRICS_PORT"
	EnvMetricsExporter      = "OTEL_METRICS_EXPORTER"
	EnvTracesExporter       = "OTEL_TRACES_EXPORTER"
	EnvLogsExporter         = "OTEL_LOGS_EXPORTER"
	EnvMetricExportInterval = "OTEL_METRIC_EXPORT_INTERVAL"
	EnvTracesSampler        = "OTEL_TRACES_SAMPLER"
	EnvTracesSamplerArg     = "OTEL_TRACES_SAMPLER_ARG"
	EnvOtlpProtocol         = "OTEL_EXPORTER_OTLP_PROTOCOL"
	EnvSDKDisabled          = "OTEL_SDK_DISABLED"
	EnvConfigFile           = "OTEL_CONFIG_FILE"
	// EnvExperimentalConfigFile is the deprecated name of OTEL_CONFIG_FILE.
	EnvExperimentalConfigFile = "OTEL_EXPERIMENTAL_CONFIG_FILE"
	EnvPropagators            = "OTEL_PROPAGATORS"
)

// EnvPrometheusPort and EnvPrometheusHost are the OTel spec's Prometheus
// exporter variables, honored for the standalone /metrics listener (design D1
// row "Prometheus exporter variables", A29).
const (
	EnvPrometheusPort = "OTEL_EXPORTER_PROMETHEUS_PORT"
	EnvPrometheusHost = "OTEL_EXPORTER_PROMETHEUS_HOST"
)

// EnvMetricsExemplarFilter is the OTel spec's exemplar filter variable,
// parsed by the helper (design D1 row "Metrics exporters / interval /
// exemplars", A48).
const EnvMetricsExemplarFilter = "OTEL_METRICS_EXEMPLAR_FILTER"

// exemplarFilters are the values OTEL_METRICS_EXEMPLAR_FILTER accepts; the
// first one is the spec default.
var exemplarFilters = []string{"trace_based", "always_on", "always_off"}

const (
	defaultExportIntervalMs = 30_000
	// maxExportIntervalMs bounds the metric export interval (design D1 row
	// "Metric export interval", A19): the Node.js timer limit, 2^31-1 ms.
	maxExportIntervalMs = 2_147_483_647
	defaultOtlpGRPCPort = "4317"
	defaultOtlpHTTPPort = "4318"
)

// OTLP wire protocol values. "http/json" is a valid spec value but not
// implemented by the Go SDK's OTLP exporters.
const (
	ProtocolGRPC = "grpc"
	ProtocolHTTP = "http/protobuf"
)

// OTLP compression values (WithCompression, OTEL_EXPORTER_OTLP_COMPRESSION).
const (
	CompressionGzip = "gzip"
	CompressionNone = "none"
)

const (
	signalTraces  = "traces"
	signalMetrics = "metrics"
	signalLogs    = "logs"
)

var allSignals = []string{signalTraces, signalMetrics, signalLogs}

// otlpEnv returns OTEL_EXPORTER_OTLP_<suffix> (signal "") or
// OTEL_EXPORTER_OTLP_<SIGNAL>_<suffix>.
func otlpEnv(signal, suffix string) string {
	if signal == "" {
		return "OTEL_EXPORTER_OTLP_" + suffix
	}
	return "OTEL_EXPORTER_OTLP_" + strings.ToUpper(signal) + "_" + suffix
}

// wsCutset is the exact set the helper trims, identical in every language
// (design D1 "Trimmed character set"): not Unicode whitespace.
const wsCutset = " \t\n\r\v\f"

// trimWS trims wsCutset from both ends.
func trimWS(s string) string { return strings.Trim(s, wsCutset) }

// asciiLower lowercases A-Z only. Env enum values (sampler, exporter and
// propagator names, protocol, compression, booleans) are ASCII
// case-insensitive in every language (design D1 row "ASCII case folding",
// A20): strings.ToLower maps U+0130 to "i" and strings.EqualFold folds U+017F
// to "s", which would accept a non-ASCII spelling silently.
func asciiLower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'A' <= c && c <= 'Z' {
			b[i] = c + ('a' - 'A')
		}
	}
	return string(b)
}

// asciiUpper uppercases a-z only (see asciiLower).
func asciiUpper(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'a' <= c && c <= 'z' {
			b[i] = c - ('a' - 'A')
		}
	}
	return string(b)
}

// parseRatio accepts a plain decimal in [0, 1] ("0", "0.25", "1.0"): the
// timeout grammar (decimalMs), so no hex, sign, exponent, underscore,
// Inf/NaN spelling or non-ASCII digits (design D3).
func parseRatio(raw string) (float64, bool) {
	if !decimalMs.MatchString(raw) {
		return 0, false
	}
	f, err := strconv.ParseFloat(raw, 64)
	if err != nil || f > 1 {
		return 0, false
	}
	return f, true
}

// knownEnvironment reports whether s (case-insensitive) is one of the four
// behavior-switching environments.
func knownEnvironment(s string) (DeploymentEnvironment, bool) {
	switch e := DeploymentEnvironment(asciiUpper(trimWS(s))); e {
	case LOCAL, DEV, HML, PRD:
		return e, true
	}
	return "", false
}

// envBool parses a boolean env var: "true"/"false" (case-insensitive). Any
// other non-empty value warns and reads as false — the SDKs' own reading of
// such values — with set=true.
func envBool(key string) (value, set bool) {
	raw := trimWS(os.Getenv(key))
	if raw == "" {
		return false, false
	}
	switch asciiLower(raw) {
	case "true":
		return true, true
	case "false":
		return false, true
	}
	warnEnv("unparseable boolean", key, raw, "false")
	return false, true
}

// newInstanceID returns a random RFC 4122 version 4 UUID.
func newInstanceID() string {
	var b [16]byte
	_, _ = rand.Read(b[:]) // crypto/rand.Read never fails (Go ≥ 1.24)
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:])
}

// resolveFromEnv fills everything code left unset from the environment. Env
// values that can't be used are warned and replaced by the default; invalid
// code values are left for validate() to reject (R8).
func (o *Options) resolveFromEnv() {
	if v, set := envBool(EnvSDKDisabled); set {
		o.sdkDisabled = v
	}

	o.resolveIdentity()

	if !o.DebugLevel {
		o.DebugLevel, _ = envBool(EnvDebugLevel)
	}
	if !o.httpOptInSet && !o.HTTPOptInMetrics {
		o.HTTPOptInMetrics, _ = envBool(EnvHTTPOptInMetrics)
	}

	o.warnDeprecatedEnv()

	// Standard OTel var wins over the deprecated helper one: while
	// OTEL_TRACES_SAMPLER is set (non-blank), buildSampler parses it and
	// OTEL_HELPER_SAMPLE_RATIO is ignored. Same plain-decimal grammar as
	// OTEL_TRACES_SAMPLER_ARG (design D3).
	if !o.sampleRatioSet && trimWS(os.Getenv(EnvTracesSampler)) == "" {
		if v := trimWS(os.Getenv(EnvSampleRatio)); v != "" {
			if f, ok := parseRatio(v); ok {
				o.SampleRatio = f
				o.sampleRatioFromEnv = true
			} else {
				warnEnv("sample ratio is not a number in [0, 1]", EnvSampleRatio, v, "parentbased_always_on")
			}
		}
	}

	for _, s := range allSignals {
		o.export(s)
	}
	if o.tracesExporters == nil {
		o.tracesExporters = parseExporterEnv(EnvTracesExporter, "otlp", "console")
	}
	if o.logsExporters == nil {
		o.logsExporters = parseExporterEnv(EnvLogsExporter, "otlp", "console")
	}
	o.resolveMetricExporters()

	if o.ExportIntervalMs == 0 && !o.exportIntervalSet {
		if v := trimWS(os.Getenv(EnvMetricExportInterval)); v != "" {
			o.ExportIntervalMs = parseExportInterval(v)
		}
	}
	if o.ExportIntervalMs == 0 && !o.exportIntervalSet {
		o.ExportIntervalMs = defaultExportIntervalMs
	}

	if o.disabledSignalsSet {
		// Trimmed, lowercased, de-duplicated (design D1 row "Deprecated
		// OTEL_HELPER_DISABLED_SIGNALS", A19); validate() rejects unknown ones.
		normalized := make([]string, 0, len(o.DisabledSignals))
		for _, sig := range o.DisabledSignals {
			normalized = append(normalized, asciiLower(trimWS(sig)))
		}
		o.DisabledSignals = dedupe(normalized)
	} else if len(o.DisabledSignals) == 0 {
		seen := map[string]bool{}
		for _, s := range splitList(os.Getenv(EnvDisabledSignals), true) {
			if seen[s] {
				continue
			}
			seen[s] = true
			switch {
			case !containsStr(allSignals, s):
				warnEnv("unknown signal, ignored", EnvDisabledSignals, s, "traces, metrics, logs")
			case o.exportersChosen(s):
				// The standard variable (or, for metrics, the code option) of
				// that signal wins (design D1 row "Deprecated
				// OTEL_HELPER_DISABLED_SIGNALS", A19).
			default:
				o.DisabledSignals = append(o.DisabledSignals, s)
			}
		}
	}
	if !o.disabledMetricsSet {
		o.DisabledMetrics = splitList(os.Getenv(EnvDisabledMetrics), false)
	}

	o.resolveMetricsListener()
	o.resolveExemplarFilter()

	o.propagator = parsePropagators(os.Getenv(EnvPropagators))
	o.warnIgnoredTimeouts()
}

// warnDeprecatedEnv warns, once per process, about every deprecated or dead
// variable that is set (design D8, G9). It warns even when a standard variable
// wins, so the legacy one can be removed before 1.0.
func (o *Options) warnDeprecatedEnv() {
	for _, d := range []struct{ variable, replacement string }{
		{EnvServiceName, EnvOtelServiceName},
		{EnvEnvironment, EnvResourceAttributes + " (deployment.environment.name=<value>)"},
		{EnvSampleRatio, EnvTracesSampler + "=parentbased_traceidratio with " + EnvTracesSamplerArg},
		{EnvDisabledSignals, EnvTracesExporter + "/" + EnvMetricsExporter + "/" + EnvLogsExporter + "=none"},
	} {
		if trimWS(os.Getenv(d.variable)) != "" {
			warnDeprecated(d.variable, d.replacement)
		}
	}
	for _, v := range []string{EnvConfigFile, EnvExperimentalConfigFile} {
		if trimWS(os.Getenv(v)) != "" {
			// Declarative configuration is not supported (design D1 row
			// "OTEL_CONFIG_FILE", A19); the name only, never the path.
			warnUnsupported(v, "otelhelper: "+v+" is not supported by the helper and is ignored; configure it with environment variables or options")
		}
	}
	if trimWS(os.Getenv(EnvExtraInstrumentation)) != "" {
		warnUnused(EnvExtraInstrumentation, "import the ext/otelsql, ext/otelredis or ext/otelaws module instead")
	}
}

// Switches otelgrpc and runtime v0.73.0 no longer read (specs/semconv-v1.45
// design SV-D15).
const (
	envSemconvOptIn             = "OTEL_SEMCONV_STABILITY_OPT_IN"
	envDeprecatedRuntimeMetrics = "OTEL_GO_X_DEPRECATED_RUNTIME_METRICS"
)

// reportRemovedSwitches says, once per process and per switch, that a
// migration setting no longer changes the Go output (a setting that silently
// does nothing is a silent loss).
func reportRemovedSwitches() {
	tokens := splitList(os.Getenv(envSemconvOptIn), true)
	if containsStr(tokens, "rpc/old") {
		warnOncePerProcess("removed:rpc/old",
			"otelhelper: the rpc/old token has no effect in Go: gRPC spans and metrics always use the current names (rpc.server.call.duration, rpc.client.call.duration, rpc.status_code)",
			"variable", envSemconvOptIn)
	}
	if containsStr(tokens, "rpc/dup") {
		infoOncePerProcess("removed:rpc/dup",
			"otelhelper: the rpc/dup token has no effect on Go gRPC telemetry, which always uses the current names (rpc.server.call.duration, rpc.client.call.duration, rpc.status_code); it still applies to AWS spans (ext/otelaws)",
			"variable", envSemconvOptIn)
	}
	// Parsed as runtime v0.72.0 did.
	if on, err := strconv.ParseBool(os.Getenv(envDeprecatedRuntimeMetrics)); err == nil && on {
		warnOncePerProcess("removed:deprecated-runtime-metrics",
			"otelhelper: "+envDeprecatedRuntimeMetrics+" has no effect: the process.runtime.go.* and runtime.uptime metrics no longer exist; use the go.* metrics",
			"variable", envDeprecatedRuntimeMetrics)
	}
}

// exportersChosen reports whether the exporters of a signal were chosen by
// its standard variable — set only when it parsed to at least one valid
// entry, "none" included — or, for metrics, by WithMetricExporters (design
// D1 row "Deprecated OTEL_HELPER_DISABLED_SIGNALS", A19).
func (o *Options) exportersChosen(signal string) bool {
	switch signal {
	case signalTraces:
		return o.tracesExporters != nil
	case signalLogs:
		return o.logsExporters != nil
	default:
		return o.codeMetricExporters || o.metricsEnvExportersSet
	}
}

func dedupe(list []string) []string {
	out := []string{}
	for _, s := range list {
		if !containsStr(out, s) {
			out = append(out, s)
		}
	}
	return out
}

// resolveMetricsListener resolves the standalone /metrics listener (design
// D1 rows "Metrics port grammar" and "Prometheus exporter variables", A29).
// Port: code > OTEL_EXPORTER_PROMETHEUS_PORT > OTEL_HELPER_METRICS_PORT >
// 9464, the same grammar for both variables, 0 = no listener; an invalid
// value warns and falls to the next level. Host: OTEL_EXPORTER_PROMETHEUS_HOST
// (no code option); unset = every interface.
func (o *Options) resolveMetricsListener() {
	if !o.metricsPortSet {
		for _, src := range []struct{ variable, next string }{
			{EnvPrometheusPort, EnvMetricsPort + ", else 9464"},
			{EnvMetricsPort, "9464"},
		} {
			v := trimWS(os.Getenv(src.variable))
			if v == "" {
				continue
			}
			// 0 is valid: disables the standalone listener (mounted-handler mode).
			if p, ok := parseMetricsPort(v); ok {
				o.PrometheusMetricsPort = p
				break
			}
			warnEnv("invalid port", src.variable, redactEchoedValue(v), src.next)
		}
	}
	o.prometheusHost = ""
	if v := trimWS(os.Getenv(EnvPrometheusHost)); v != "" {
		if h, ok := parsePrometheusHost(v); ok {
			o.prometheusHost = h
		} else {
			// Fails open by owner decision (D1 row): the warning says so.
			warnEnv(msgInvalidPrometheusHost, EnvPrometheusHost, redactEchoedValue(v), "every interface")
		}
	}
}

// resolveExemplarFilter parses OTEL_METRICS_EXEMPLAR_FILTER at every Setup,
// metrics on or off (A48, as Python's A33): contract trim, ASCII case folding;
// an unknown value warns once per Setup and resolves to trace_based. The
// result is always passed to the SDK (configureMetrics): the SDK's own parse
// trims Unicode whitespace too, so it would apply a value the helper rejects.
func (o *Options) resolveExemplarFilter() {
	o.exemplarFilter = exemplarFilters[0]
	v := trimWS(os.Getenv(EnvMetricsExemplarFilter))
	if v == "" {
		return
	}
	if name := asciiLower(v); containsStr(exemplarFilters, name) {
		o.exemplarFilter = name
		return
	}
	warnEnv("unknown exemplar filter (valid: always_off, always_on, trace_based)", EnvMetricsExemplarFilter, v, exemplarFilters[0])
}

// parsePrometheusHost parses OTEL_EXPORTER_PROMETHEUS_HOST (already trimmed):
// an IPv4 literal, an IPv6 literal with or without brackets and without a
// zone, or localhost (ASCII case-insensitive, bound as 127.0.0.1). It returns
// the bind address ("" = every interface, for "::") and whether v is valid.
// Host names other than localhost are not resolved (D1 row).
func parsePrometheusHost(v string) (string, bool) {
	if asciiLower(v) == "localhost" {
		return "127.0.0.1", true
	}
	s, bracketed := v, false
	if strings.HasPrefix(s, "[") && strings.HasSuffix(s, "]") {
		s, bracketed = s[1:len(s)-1], true
	}
	if strings.Contains(s, "%") {
		return "", false // a zone id
	}
	addr, err := netip.ParseAddr(s)
	if err != nil || (bracketed && !addr.Is6()) {
		return "", false
	}
	if addr.Is4In6() {
		// ::ffff:a.b.c.d binds as the IPv4 address in every language (A29 fix round).
		return addr.Unmap().String(), true
	}
	if addr.Is6() && addr.IsUnspecified() {
		return "", true
	}
	return asciiLower(s), true
}

// msgInvalidPrometheusHost is the same text in every language (design D1 row
// "Prometheus exporter variables": an invalid restriction widens exposure).
const msgInvalidPrometheusHost = "invalid host, not applied: the listener binds every interface, wider than a restriction (use an IP address or localhost)"

// redactEchoedValue strips URL userinfo, query and fragment from a value a
// warning echoes (A29 fix round, obs L2): "https://user:tok@h?q" → "https://h".
func redactEchoedValue(v string) string {
	if i := strings.IndexAny(v, "?#"); i >= 0 {
		v = v[:i]
	}
	if at := strings.LastIndex(v, "@"); at >= 0 {
		start := 0
		if i := strings.Index(v, "://"); i >= 0 && i < at {
			start = i + 3
		}
		v = v[:start] + v[at+1:]
	}
	return v
}

// parseMetricsPort parses OTEL_HELPER_METRICS_PORT and
// OTEL_EXPORTER_PROMETHEUS_PORT (already trimmed; design D1
// row "Metrics port grammar", A21): ASCII decimal digits with an optional "+"
// ("-0" and "9_464" are invalid), in [0, 65535]; a long digit string is never
// converted.
func parseMetricsPort(v string) (int, bool) {
	digits := strings.TrimPrefix(v, "+")
	if digits == "" {
		return 0, false
	}
	for i := 0; i < len(digits); i++ {
		if digits[i] < '0' || digits[i] > '9' {
			return 0, false
		}
	}
	trimmed := strings.TrimLeft(digits, "0")
	if len(trimmed) > 5 {
		return 0, false
	}
	p, _ := strconv.Atoi("0" + trimmed) // at most 5 digits: fits
	return p, p <= 65535
}

// parseExportInterval parses OTEL_METRIC_EXPORT_INTERVAL (already trimmed;
// design D1 row "Metric export interval", A19): ASCII decimal digits with an
// optional "+", > 0, else a warning and the default; above 2^31-1 ms
// clamped with a warning.
func parseExportInterval(v string) int {
	digits := strings.TrimPrefix(v, "+")
	ok := digits != ""
	for i := 0; i < len(digits); i++ {
		if digits[i] < '0' || digits[i] > '9' {
			ok = false
			break
		}
	}
	trimmed := strings.TrimLeft(digits, "0")
	if !ok || trimmed == "" {
		warnEnv("invalid metric export interval (positive integer milliseconds)", EnvMetricExportInterval, v, strconv.Itoa(defaultExportIntervalMs))
		return defaultExportIntervalMs
	}
	if len(trimmed) > 10 {
		warnEnv("metric export interval above 2147483647 ms; clamped", EnvMetricExportInterval, v, strconv.Itoa(maxExportIntervalMs))
		return maxExportIntervalMs
	}
	ms, _ := strconv.ParseInt(trimmed, 10, 64) // at most 10 digits: fits
	if ms > maxExportIntervalMs {
		warnEnv("metric export interval above 2147483647 ms; clamped", EnvMetricExportInterval, v, strconv.Itoa(maxExportIntervalMs))
		return maxExportIntervalMs
	}
	return int(ms)
}

func splitList(v string, lower bool) []string {
	var out []string
	for _, s := range strings.Split(v, ",") {
		t := trimWS(s)
		if lower {
			t = asciiLower(t)
		}
		if t != "" {
			out = append(out, t)
		}
	}
	return out
}

// resolveIdentity decides service.name, deployment.environment.name and
// service.instance.id (design D1 table and 2026-10-29 rows, D4, ADR-003). The
// helper parses OTEL_RESOURCE_ATTRIBUTES itself (envResource); the SDK's
// resource.Default() is not used. A blank value (empty or contract-trim-set
// only) counts as not provided at every level, so the next one applies. The
// dedicated code option beats the same key in code ResourceAttributes.
func (o *Options) resolveIdentity() {
	o.identityResolved = true
	parsed := envResourceAttributes()
	o.envResource, o.envResourceEcho = parsed.attrs, parsed.sdkWouldEcho()
	code := o.ResourceAttributes

	// service.name: code option > code attribute > OTEL_SERVICE_NAME >
	// OTEL_RESOURCE_ATTRIBUTES > SERVICE_NAME (deprecated) > SDK default
	// unknown_service:<exe> + warning.
	nameKey := string(semconv.ServiceNameKey)
	switch name := firstNonBlank(o.ServiceName, code[nameKey], os.Getenv(EnvOtelServiceName),
		o.envResource[nameKey], os.Getenv(EnvServiceName)); {
	case o.serviceNameSet && trimWS(o.ServiceName) == "":
		// Invalid code value: kept so validate() rejects it (R8).
	case name != "":
		o.ServiceName = name
	default:
		o.ServiceName = defaultServiceName()
		warnOncePerProcess("identity:service.name", "otelhelper: no service name configured; set "+EnvOtelServiceName,
			"using", o.ServiceName)
	}

	// deployment.environment.name: code option > code attribute >
	// OTEL_RESOURCE_ATTRIBUTES > ENVIRONMENT (deprecated alias, known values
	// canonicalized) > absent + warning. Emitted verbatim.
	envKey := string(semconv.DeploymentEnvironmentNameKey)
	alias := trimWS(os.Getenv(EnvEnvironment))
	switch v := firstNonBlank(string(o.Environment), code[envKey], o.envResource[envKey]); {
	case o.environmentSet && trimWS(string(o.Environment)) == "":
		// Invalid code value: kept so validate() rejects it (R8).
	case v != "":
		o.Environment = DeploymentEnvironment(v)
	case alias != "":
		if known, ok := knownEnvironment(alias); ok {
			alias = string(known)
		}
		o.Environment = DeploymentEnvironment(alias)
	default:
		o.Environment = ""
		warnOncePerProcess("identity:environment", "otelhelper: deployment.environment.name is not set; set it in "+
			EnvResourceAttributes+" (e.g. deployment.environment.name=PRD); log level defaults to INFO", "using", "absent")
	}

	// service.instance.id: code > OTEL_RESOURCE_ATTRIBUTES > per-process UUID (D4).
	idKey := string(semconv.ServiceInstanceIDKey)
	o.serviceInstanceID = firstNonBlank(code[idKey], o.envResource[idKey])
	if o.serviceInstanceID == "" {
		o.serviceInstanceID = newInstanceID()
	}

	// telemetry.sdk.* set in code are ignored (the SDK sets them): warned once
	// per process, naming the key only. Env values are ignored silently.
	for k := range code {
		if isTelemetrySDKKey(k) {
			warnOncePerProcess("code-telemetry-sdk:"+k, "otelhelper: "+k+" in WithResourceAttributes is ignored; the OpenTelemetry SDK sets it",
				"key", k)
		}
	}
}

// firstNonBlank returns the first value that is not blank, trimmed with the
// contract set, or "" when every value is blank.
func firstNonBlank(values ...string) string {
	for _, v := range values {
		if t := trimWS(v); t != "" {
			return t
		}
	}
	return ""
}

// parseExporterEnv parses OTEL_{TRACES,METRICS,LOGS}_EXPORTER (R8). nil means
// unset (use the helper default); an empty non-nil slice means "none".
// "logging" is the deprecated spelling of "console"; "none" together with
// other values warns and wins; unknown values warn and are dropped.
func parseExporterEnv(variable string, allowed ...string) []string {
	raw := trimWS(os.Getenv(variable))
	if raw == "" {
		return nil
	}
	list, _ := normalizeExporters(raw, variable, allowed, false)
	return list
}

// normalizeExporters parses an exporter list (nil = only unknown values, an
// empty slice = none). strict (code values) reports problems instead of
// warning, so validate() can fail fast.
func normalizeExporters(raw, variable string, allowed []string, strict bool) (list, problems []string) {
	out := []string{}
	hasNone := false
	seen := map[string]bool{}
	for _, part := range strings.Split(raw, ",") {
		v := asciiLower(trimWS(part))
		switch {
		case v == "":
			continue
		case v == "none":
			hasNone = true
			continue
		case v == "logging" && strict:
			// Code: an unknown exporter (design D1 row "Exporter alias logging", A19).
			problems = append(problems, fmt.Sprintf("unknown metric exporter %q in %s; valid values: %s, none", v, variable, strings.Join(allowed, ", ")))
			continue
		case v == "logging":
			warnEnv(`deprecated exporter value "logging"; use "console"`, variable, v, "console")
			v = "console"
		case !containsStr(allowed, v):
			if strict {
				problems = append(problems, fmt.Sprintf("unknown metric exporter %q in %s; valid values: %s, none", v, variable, strings.Join(allowed, ", ")))
			} else {
				warnEnv("unknown exporter, ignored", variable, v, strings.Join(allowed, ", "))
			}
			continue
		}
		if !seen[v] {
			seen[v] = true
			out = append(out, v)
		}
	}
	if hasNone {
		if len(out) > 0 {
			if strict {
				problems = append(problems, fmt.Sprintf(`"none" cannot be combined with other metric exporters in %s`, variable))
			} else {
				warnEnv(`"none" combined with other exporters; treating the signal as disabled`, variable, raw, "none")
			}
		}
		return []string{}, problems
	}
	if len(out) == 0 {
		return nil, problems
	}
	return out, problems
}

func containsStr(list []string, v string) bool {
	for _, s := range list {
		if s == v {
			return true
		}
	}
	return false
}

// resolveMetricExporters resolves code / OTEL_METRICS_EXPORTER (design D2 of
// metrics-exporter-contract + R2/R8). Code values are only normalized here;
// validate() rejects the invalid ones.
func (o *Options) resolveMetricExporters() {
	if o.MetricExporters != nil {
		o.codeMetricExporters = true
		list, problems := normalizeExporters(strings.Join(o.MetricExporters, ","), "WithMetricExporters",
			[]string{"otlp", "prometheus", "console"}, true)
		o.metricExportersInvalid = problems
		if list == nil {
			list = []string{}
		}
		o.MetricExporters = list
		return
	}
	list := parseExporterEnv(EnvMetricsExporter, "otlp", "prometheus", "console")
	o.metricsEnvExportersSet = list != nil
	if containsStr(list, "otlp") && !o.export(signalMetrics).configured {
		warnEnv(`"otlp" requires an OTLP endpoint (OTEL_EXPORTER_OTLP_ENDPOINT or OTEL_EXPORTER_OTLP_METRICS_ENDPOINT); ignored`,
			EnvMetricsExporter, "otlp", "endpoint-based inference")
		kept := []string{}
		for _, e := range list {
			if e != "otlp" {
				kept = append(kept, e)
			}
		}
		list = kept
		if len(list) == 0 {
			list = nil
		}
	}
	o.MetricExporters = list
}

// parsePropagators honors OTEL_PROPAGATORS (R8). The helper links only the
// W3C propagators: tracecontext and baggage; "none" disables propagation.
// Other spec values (b3, jaeger, xray, ottrace) are not linked into the core
// module and are warned and skipped.
//
// Every token is scanned (design D1 row "Propagator diagnostics", A20): each
// skipped token gets its own warning, and "none" with other values warns too;
// the warnings name the effective list (computed after parsing) as "using".
func parsePropagators(raw string) propagation.TextMapPropagator {
	def := propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{})
	raw = trimWS(raw)
	if raw == "" {
		return def
	}
	var props []propagation.TextMapPropagator
	var names []string
	type skipped struct{ msg, value string }
	var skips []skipped
	none := false
	seen := map[string]bool{}
	for _, part := range strings.Split(raw, ",") {
		v := asciiLower(trimWS(part))
		if v == "" || seen[v] {
			continue
		}
		seen[v] = true
		switch v {
		case "tracecontext":
			props = append(props, propagation.TraceContext{})
			names = append(names, v)
		case "baggage":
			props = append(props, propagation.Baggage{})
			names = append(names, v)
		case "none":
			none = true
		case "b3", "b3multi", "jaeger", "xray", "ottrace":
			skips = append(skips, skipped{"propagator not supported by the Go helper, ignored", v})
		default:
			skips = append(skips, skipped{"unknown propagator, ignored", v})
		}
	}
	using := strings.Join(names, ", ")
	switch {
	case none:
		using = "none"
	case len(props) == 0:
		using = "tracecontext, baggage"
	}
	for _, sk := range skips {
		warnEnv(sk.msg, EnvPropagators, sk.value, using)
	}
	if none {
		if len(props) > 0 || len(skips) > 0 {
			warnEnv(`"none" combined with other propagators; propagation disabled`, EnvPropagators, raw, "none")
		}
		return propagation.NewCompositeTextMapPropagator()
	}
	if len(props) == 0 {
		return def
	}
	return propagation.NewCompositeTextMapPropagator(props...)
}

// validate rejects invalid values set in code (R8: fail fast, naming the
// option). Invalid env values were already warned and replaced.
func (o *Options) validate() error {
	var errs []error
	seen := map[string]bool{}
	for _, err := range o.resolveErrs { // a generic code endpoint is resolved once per signal
		if !seen[err.Error()] {
			seen[err.Error()] = true
			errs = append(errs, err)
		}
	}
	if o.serviceNameSet && trimWS(o.ServiceName) == "" {
		errs = append(errs, errors.New("WithServiceName: service name must not be empty"))
	}
	if o.environmentSet && trimWS(string(o.Environment)) == "" {
		errs = append(errs, errors.New("WithEnvironment: environment must not be empty"))
	}
	for k := range o.ResourceAttributes {
		if trimWS(k) == "" {
			errs = append(errs, errors.New("WithResourceAttributes: resource attributes have an empty key"))
			break
		}
	}
	if (o.exportTimeoutSet && o.ExportTimeoutMs <= 0) || o.ExportTimeoutMs < 0 || o.ExportTimeoutMs > maxExportTimeoutMs {
		// [1 ms, 24 h], the env clamp range (D1 ruling "Code export timeout bound", A18).
		errs = append(errs, fmt.Errorf("WithExportTimeout: timeout must be in [1, %d] ms, got %d", maxExportTimeoutMs, o.ExportTimeoutMs))
	}
	if (o.exportIntervalSet && o.ExportIntervalMs <= 0) || o.ExportIntervalMs < 0 || o.ExportIntervalMs > maxExportIntervalMs {
		// [1, 2^31-1] ms (design D1 row "Metric export interval", A19).
		errs = append(errs, fmt.Errorf("WithExportInterval: interval must be in [1, %d] ms, got %d", maxExportIntervalMs, o.ExportIntervalMs))
	}
	if o.sampleRatioSet && (math.IsNaN(o.SampleRatio) || o.SampleRatio < 0 || o.SampleRatio > 1) {
		errs = append(errs, fmt.Errorf("WithSampleRatio: sample_ratio must be in [0, 1], got %v", o.SampleRatio))
	}
	if o.PrometheusMetricsPort < 0 || o.PrometheusMetricsPort > 65535 {
		errs = append(errs, fmt.Errorf("WithPrometheusMetricsPort: port must be in [0, 65535], got %d", o.PrometheusMetricsPort))
	}
	if o.disabledSignalsSet {
		for _, s := range o.DisabledSignals {
			if !containsStr(allSignals, asciiLower(trimWS(s))) {
				errs = append(errs, fmt.Errorf("WithDisabledSignals: unknown signal %q; valid values: traces, metrics, logs", s))
			}
		}
	}
	switch asciiLower(trimWS(o.Compression)) {
	case "", CompressionGzip, CompressionNone:
	default:
		errs = append(errs, fmt.Errorf("WithCompression: unknown compression %q; valid values: gzip, none", o.Compression))
	}
	if p := asciiLower(trimWS(o.OtlpProtocol)); p != "" && p != ProtocolGRPC && p != ProtocolHTTP {
		errs = append(errs, fmt.Errorf("WithOtlpProtocol: unknown OTLP protocol %q; valid values: %s, %s", o.OtlpProtocol, ProtocolGRPC, ProtocolHTTP))
	}
	for _, p := range o.HealthPaths {
		if !strings.HasPrefix(p, "/") || strings.ContainsAny(p, "?#,") || !isASCII(p) {
			errs = append(errs, fmt.Errorf(`WithHealthPaths: path %q must be ASCII, start with "/" and have no query, fragment or comma`, p))
		}
	}
	if o.codeMetricExporters {
		for _, p := range o.metricExportersInvalid {
			errs = append(errs, errors.New(p))
		}
		if containsStr(o.MetricExporters, "otlp") && !o.export(signalMetrics).configured {
			errs = append(errs, fmt.Errorf(`WithMetricExporters: metric exporter "otlp" requires an endpoint; set %s or remove "otlp"`, EnvCollectorEndpoint))
		}
	}
	return errors.Join(errs...)
}

// defaultPortFor returns the IANA OTLP port of a protocol.
func defaultPortFor(protocol string) string {
	if protocol == ProtocolHTTP {
		return defaultOtlpHTTPPort
	}
	return defaultOtlpGRPCPort
}

// isASCII reports whether s has only ASCII bytes (health paths are matched
// case-insensitively; non-ASCII case folding differs between languages).
func isASCII(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] >= 0x80 {
			return false
		}
	}
	return true
}
