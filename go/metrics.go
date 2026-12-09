package otelhelper

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"go.opentelemetry.io/contrib/instrumentation/runtime"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/exporters/otlp/otlpmetric/otlpmetricgrpc"
	"go.opentelemetry.io/otel/exporters/otlp/otlpmetric/otlpmetrichttp"
	promexporter "go.opentelemetry.io/otel/exporters/prometheus"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/exemplar"
	"go.opentelemetry.io/otel/sdk/resource"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/encoding"
)

// exemplarFilterFor maps a resolved filter name to the SDK filter; any other
// name (an Options built without resolveFromEnv) is the default trace_based.
func exemplarFilterFor(name string) exemplar.Filter {
	switch name {
	case "always_on":
		return exemplar.AlwaysOnFilter
	case "always_off":
		return exemplar.AlwaysOffFilter
	default:
		return exemplar.TraceBasedFilter
	}
}

// promRegistry is the dedicated registry backing the Prometheus reader.
// Deliberately NOT the client_golang global registry, so application metrics
// registered there don't leak into the helper's /metrics and vice versa.
var (
	promRegistryMu sync.Mutex
	promRegistry   *prometheus.Registry
	// promInactive: the installed pipeline deliberately has no Prometheus
	// reader (OTEL_SDK_DISABLED, or OTEL_METRICS_EXPORTER without
	// "prometheus").
	promInactive bool
)

// MetricsHandler returns an http.Handler serving the Prometheus scrape
// endpoint. Mount it on the application's own mux:
//
//	mux.Handle("/metrics", otelhelper.MetricsHandler())
//
// Combine with WithoutMetricsListener() (or OTEL_HELPER_METRICS_PORT=0) to
// suppress the standalone listener.
//
// Status (design "Mounted /metrics handler status"): 503 before Setup, after
// a failed Setup and after Shutdown (transient: the scraper retries); 200 with
// an empty body when the installed pipeline deliberately has no Prometheus
// reader, so a configuration choice doesn't look like a down target.
func MetricsHandler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		promRegistryMu.Lock()
		reg, inactive := promRegistry, promInactive
		promRegistryMu.Unlock()
		if reg == nil && inactive {
			w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
			w.WriteHeader(http.StatusOK)
			return
		}
		if reg == nil {
			http.Error(w, "otelhelper: prometheus metrics reader not configured", http.StatusServiceUnavailable)
			return
		}
		promhttp.HandlerFor(reg, promhttp.HandlerOpts{}).ServeHTTP(w, r)
	})
}

// setPromRegistry publishes the active registry; nil means "not configured"
// (503).
func setPromRegistry(reg *prometheus.Registry) {
	promRegistryMu.Lock()
	defer promRegistryMu.Unlock()
	promRegistry, promInactive = reg, false
}

// setPromInactive records that Prometheus is deliberately off (200, empty).
func setPromInactive() {
	promRegistryMu.Lock()
	defer promRegistryMu.Unlock()
	promRegistry, promInactive = nil, true
}

// effectiveIntervalMs is the export interval the periodic readers use.
func effectiveIntervalMs(o *Options) int {
	if o.ExportIntervalMs > 0 {
		return o.ExportIntervalMs
	}
	return defaultExportIntervalMs
}

// configureMetrics builds the MeterProvider with one reader per resolved
// exporter ("otlp" push and/or "prometheus" scrape — design D2). Nothing is
// installed globally: Setup installs the provider and publishes the returned
// registry (non-nil only with a "prometheus" reader) to MetricsHandler after
// every signal was built (G1). The returned release (possibly nil) stops the
// standalone /metrics listener and frees its port synchronously.
func configureMetrics(ctx context.Context, res *resource.Resource, opts *Options) (*sdkmetric.MeterProvider, func(context.Context) error, *prometheus.Registry, error) {
	// Exemplars: the helper's own parse of OTEL_METRICS_EXEMPLAR_FILTER is
	// always passed; the option is applied after the SDK's env parse, which
	// would accept a value padded with Unicode whitespace (A48).
	mpOpts := []sdkmetric.Option{sdkmetric.WithResource(res), sdkmetric.WithExemplarFilter(exemplarFilterFor(opts.exemplarFilter))}
	var (
		release  func(context.Context) error
		registry *prometheus.Registry
		readers  []sdkmetric.Reader
	)
	// fail releases the readers built so far: a periodic reader starts its
	// export goroutine on creation, before any provider owns it.
	fail := func(err error) (*sdkmetric.MeterProvider, func(context.Context) error, *prometheus.Registry, error) {
		for i := len(readers) - 1; i >= 0; i-- {
			releaseOnFailure(ctx, "metric reader", readers[i].Shutdown)
		}
		return nil, nil, nil, err
	}

	interval := effectiveIntervalMs(opts)
	periodic := func(exp sdkmetric.Exporter, timeout time.Duration) {
		ro := []sdkmetric.PeriodicReaderOption{sdkmetric.WithInterval(time.Duration(interval) * time.Millisecond)}
		if timeout > 0 {
			// The reader's own 30 s timeout would otherwise cap the resolved
			// export timeout (design D1 "Effective export deadline").
			ro = append(ro, sdkmetric.WithTimeout(timeout))
		}
		readers = append(readers, sdkmetric.NewPeriodicReader(exp, ro...))
	}

	if opts.hasMetricExporter("otlp") {
		exporter, err := newOTLPMetricExporter(ctx, opts.export(signalMetrics))
		if err != nil {
			return fail(fmt.Errorf("metric exporter: %w", err))
		}
		periodic(exporter, opts.export(signalMetrics).timeout)
	}

	if opts.hasMetricExporter("console") {
		exporter, err := newConsoleMetricExporter()
		if err != nil {
			return fail(fmt.Errorf("console metric exporter: %w", err))
		}
		periodic(exporter, 0)
	}

	if opts.hasMetricExporter("prometheus") {
		reg := prometheus.NewRegistry()
		exporter, err := promexporter.New(promexporter.WithRegisterer(reg))
		if err != nil {
			return fail(fmt.Errorf("prometheus exporter: %w", err))
		}
		readers = append(readers, exporter)
		registry = reg

		if opts.PrometheusMetricsPort > 0 {
			// Synchronous Listen: a busy port fails Setup immediately instead of
			// dying silently in a goroutine (the P5 "silent telemetry loss" bug).
			network, addr := listenAddress(opts.prometheusHost, opts.PrometheusMetricsPort)
			ln, err := net.Listen(network, addr)
			if err != nil {
				return fail(fmt.Errorf(
					"prometheus /metrics listener on %s: %w (if another process owns the port, mount otelhelper.MetricsHandler() and use WithoutMetricsListener())",
					addr, err))
			}
			// GET (and HEAD) /metrics only: other paths 404, other methods 405
			// (design D1 row "Metrics listener", A21). The method is checked
			// here, not with a "GET /metrics" pattern, so GODEBUG=httpmuxgo121=1
			// cannot change it.
			mux := http.NewServeMux()
			mux.Handle("/metrics", getOrHead(promhttp.HandlerFor(reg, promhttp.HandlerOpts{})))
			srv := &http.Server{
				Handler:           mux,
				ReadHeaderTimeout: 5 * time.Second,
			}
			go func() {
				if err := srv.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) {
					otel.Handle(fmt.Errorf("otelhelper: prometheus /metrics server: %w", err))
				}
			}()
			release = func(ctx context.Context) error {
				err := srv.Shutdown(ctx)
				// Shutdown racing a not-yet-started Serve would leave the port
				// bound until that goroutine runs; close it here so a retry of
				// Setup can bind it at once. A second Close is harmless.
				_ = ln.Close()
				return err
			}
		}
	}

	for _, r := range readers {
		mpOpts = append(mpOpts, sdkmetric.WithReader(r))
	}
	if patterns := trimPatterns(opts.DisabledMetrics); len(patterns) > 0 {
		mpOpts = append(mpOpts, sdkmetric.WithView(disabledMetricsView(patterns)))
	}
	listed := otelhttpOptIn.resolve(opts.HTTPOptInMetrics)
	if !opts.HTTPOptInMetrics {
		if opts.httpOptInSet {
			listed = "" // WithHTTPOptInMetrics(false) wins over the user's list
		}
		mpOpts = append(mpOpts, sdkmetric.WithView(httpOptInMetricsView(listed)))
	} else {
		diagLogger.Info("otelhelper: HTTP opt-in metrics on: otelhttp records the body sizes, and has no http.server.active_requests instrument")
	}

	mp := sdkmetric.NewMeterProvider(mpOpts...)

	// Start runtime metrics (goroutines, GC, memory). Non-fatal if it fails.
	if err := runtime.Start(runtime.WithMeterProvider(mp)); err != nil {
		diagLogger.Warn("otelhelper: Go runtime metrics not started", "error", err)
	}

	return mp, release, registry, nil
}

// httpOptInMetrics are the HTTP metrics semconv v1.45 makes opt-in
// (docs/http/http-metrics.md): dropped from the OTel contrib instrumentation
// scopes unless HTTPOptInMetrics is on (contract D1 "HTTP opt-in metrics",
// ruled 2026-11-06, scoped 2026-11-08, A30), so an application's own
// instrument of the same name is kept. The same list in Python; Node.js has
// no view (instrumentation-http records only the two durations). otelhttp
// v0.73 can record three body sizes and http.client.active_requests, when its
// own variable lists them (httpoptin.go).
var httpOptInMetrics = map[string]bool{
	"http.server.active_requests": true, "http.client.active_requests": true,
	"http.server.request.body.size": true, "http.server.response.body.size": true,
	"http.client.request.body.size": true, "http.client.response.body.size": true,
	"http.server.request.size": true, "http.server.response.size": true,
	"http.client.request.size": true, "http.client.response.size": true,
	"http.client.open_connections": true, "http.client.connection.duration": true,
}

// contribScopePrefix is the instrumentation scope prefix of the OTel Go contrib instrumentations.
const contribScopePrefix = "go.opentelemetry.io/contrib/instrumentation/"

// httpOptInMetricsView drops the httpOptInMetrics instruments of the contrib
// scopes, except the names in listed (the user's OTEL_GO_X_HTTP_METRICS_OPTIN).
func httpOptInMetricsView(listed string) sdkmetric.View {
	return func(inst sdkmetric.Instrument) (sdkmetric.Stream, bool) {
		if httpOptInMetrics[inst.Name] && strings.HasPrefix(inst.Scope.Name, contribScopePrefix) && !listsMetric(listed, inst.Name) {
			return sdkmetric.Stream{Aggregation: sdkmetric.AggregationDrop{}}, true
		}
		return sdkmetric.Stream{}, false
	}
}

// disabledMetricsView returns a View that drops the instruments whose name
// matches any of the patterns (globMatch), from every reader.
func disabledMetricsView(patterns []string) sdkmetric.View {
	return func(inst sdkmetric.Instrument) (sdkmetric.Stream, bool) {
		for _, pattern := range patterns {
			if globMatch(pattern, inst.Name) {
				return sdkmetric.Stream{Aggregation: sdkmetric.AggregationDrop{}}, true
			}
		}
		return sdkmetric.Stream{}, false
	}
}

// getOrHead answers 405 (Allow: GET, HEAD) to any other method.
func getOrHead(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet && r.Method != http.MethodHead {
			w.Header().Set("Allow", "GET, HEAD")
			http.Error(w, "Method Not Allowed", http.StatusMethodNotAllowed)
			return
		}
		next.ServeHTTP(w, r)
	})
}

// trimPatterns trims every pattern with the contract set and drops blank ones
// (code and env values alike, design D1 row "Disabled-metric patterns", A21).
func trimPatterns(patterns []string) []string {
	var out []string
	for _, p := range patterns {
		if t := trimWS(p); t != "" {
			out = append(out, t)
		}
	}
	return out
}

// globMatch reports whether name matches pattern (design D1 row
// "Disabled-metric patterns", A21): case-sensitive; "*" matches any run of
// characters ("." and "/" included), "?" exactly one character, every other
// character is literal (no "[...]" classes, no escapes).
func globMatch(pattern, name string) bool {
	p, n := []rune(pattern), []rune(name)
	pi, ni := 0, 0
	star, mark := -1, 0
	for ni < len(n) {
		switch {
		case pi < len(p) && p[pi] == '*':
			star, mark = pi, ni
			pi++
		case pi < len(p) && (p[pi] == '?' || p[pi] == n[ni]):
			pi++
			ni++
		case star >= 0:
			pi = star + 1
			mark++
			ni = mark
		default:
			return false
		}
	}
	for pi < len(p) && p[pi] == '*' {
		pi++
	}
	return pi == len(p)
}

// newOTLPMetricExporter mirrors newOTLPTraceExporter for metrics.
func newOTLPMetricExporter(ctx context.Context, e *signalExport) (sdkmetric.Exporter, error) {
	if e.protocol == ProtocolHTTP {
		var o []otlpmetrichttp.Option
		if e.endpointURL != "" {
			o = append(o, otlpmetrichttp.WithEndpointURL(e.endpointURL))
		}
		if e.timeout > 0 {
			o = append(o, otlpmetrichttp.WithTimeout(e.timeout))
		}
		if e.headers != nil {
			o = append(o, otlpmetrichttp.WithHeaders(e.headers))
		}
		if e.tlsConfig != nil {
			o = append(o, otlpmetrichttp.WithTLSClientConfig(e.tlsConfig))
		}
		if e.dropTLS {
			// nil clears the TLS config the SDK loaded from env (options are
			// applied after env); otherwise New() fails on an http:// endpoint.
			o = append(o, otlpmetrichttp.WithTLSClientConfig(nil))
		}
		if e.compression == CompressionNone {
			o = append(o, otlpmetrichttp.WithCompression(otlpmetrichttp.NoCompression))
		} else {
			o = append(o, otlpmetrichttp.WithCompression(otlpmetrichttp.GzipCompression))
		}
		// Last: the helper's client refuses redirects (A31) and carries the
		// same transport, TLS and timeout the options above would give.
		o = append(o, otlpmetrichttp.WithHTTPClient(newOTLPHTTPClient(signalMetrics, e)))
		return otlpmetrichttp.New(ctx, o...)
	}
	var o []otlpmetricgrpc.Option
	dial := []grpc.DialOption{grpc.WithChainUnaryInterceptor(grpcRedirectInterceptor(signalMetrics))}
	if e.endpointURL != "" {
		o = append(o, otlpmetricgrpc.WithEndpointURL(e.endpointURL))
	}
	if e.timeout > 0 {
		o = append(o, otlpmetricgrpc.WithTimeout(e.timeout))
	}
	if e.headers != nil {
		o = append(o, otlpmetricgrpc.WithHeaders(e.headers))
	}
	if e.tlsConfig != nil {
		o = append(o, otlpmetricgrpc.WithTLSCredentials(credentials.NewTLS(e.tlsConfig)))
	}
	if e.dropTLS {
		// The SDK prefers env TLS credentials over Insecure: force plaintext.
		o = append(o, otlpmetricgrpc.WithTLSCredentials(insecure.NewCredentials()))
	}
	// The trace/metric gRPC exporters accept only "gzip" ("none" is reported
	// via otel.Handle as invalid) and default to none: CompressionNone means
	// no compressor option.
	if e.compression == CompressionNone {
		// "none" is not an accepted compressor name here; force identity so
		// an env gzip can't win over WithCompression("none").
		dial = append(dial, grpc.WithDefaultCallOptions(grpc.UseCompressor(encoding.Identity)))
	} else {
		o = append(o, otlpmetricgrpc.WithCompressor(CompressionGzip))
	}
	// One WithDialOption: each call replaces the dial options of the last.
	o = append(o, otlpmetricgrpc.WithDialOption(dial...))
	return otlpmetricgrpc.New(ctx, o...)
}

// listenAddress is the network and address of the standalone listener: every
// interface (dual-stack) when host is "", else host — an IPv4 literal binds
// IPv4 only ("tcp4": Go's "tcp" with 0.0.0.0 would also take IPv6; design
// D1 row "Prometheus exporter variables", A29).
func listenAddress(host string, port int) (network, addr string) {
	if host == "" {
		return "tcp", fmt.Sprintf(":%d", port)
	}
	network = "tcp"
	if ip, err := netip.ParseAddr(host); err == nil && ip.Is4() {
		network = "tcp4"
	}
	return network, net.JoinHostPort(host, strconv.Itoa(port))
}
