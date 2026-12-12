package otelhelper

import (
	"context"
	"errors"
	"fmt"
	"os"

	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracegrpc"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/encoding"
)

// otlpTraceExporter builds the OTLP span exporter; a variable so lifecycle
// tests can inject a build failure or observe Shutdown.
var (
	otlpTraceExporter   = newOTLPTraceExporter
	consoleSpanExporter = newConsoleSpanExporter
)

// configureTracing builds the TracerProvider without installing it globally:
// Setup installs every signal only after all of them were built (G1). The
// returned function shuts the pipeline down (tracesShutdown).
func configureTracing(ctx context.Context, res *resource.Resource, opts *Options) (*sdktrace.TracerProvider, func(context.Context) error, error) {
	tpOpts := []sdktrace.TracerProviderOption{
		sdktrace.WithResource(res),
		// Health-check server spans are dropped by the sampler (design D5).
		sdktrace.WithSampler(newHealthSampler(buildSampler(opts), opts.healthPaths())),
	}
	if limits, ok := opts.spanLimits(); ok {
		tpOpts = append(tpOpts, sdktrace.WithRawSpanLimits(limits))
	}

	// Processors are built here, not with WithBatcher: a batch processor
	// starts its export goroutine on creation, so a later failure must shut
	// down the ones already built (which also shuts down their exporters).
	var batchers []sdktrace.SpanProcessor
	for _, name := range opts.signalExporters(signalTraces) {
		var exporter sdktrace.SpanExporter
		var bspOpts []sdktrace.BatchSpanProcessorOption
		var err error
		switch name {
		case "otlp":
			e := opts.export(signalTraces)
			if !e.configured {
				continue // no endpoint for traces: spans stay in-process
			}
			exporter, err = otlpTraceExporter(ctx, e)
			// The resolved OTLP timeout is the export deadline (D1 ruling
			// "Export deadline", A18): OTEL_BSP_EXPORT_TIMEOUT is not honored.
			bspOpts = append(bspOpts, sdktrace.WithExportTimeout(e.timeout))
		case "console":
			exporter, err = consoleSpanExporter()
		}
		if err != nil {
			for i := len(batchers) - 1; i >= 0; i-- {
				releaseOnFailure(ctx, "span processor", batchers[i].Shutdown)
			}
			return nil, nil, fmt.Errorf("trace exporter: %w", err)
		}
		if n, ok := opts.batchSizeOverride("OTEL_BSP"); ok {
			bspOpts = append(bspOpts, sdktrace.WithMaxExportBatchSize(n))
		}
		p := sdktrace.NewBatchSpanProcessor(exporter, bspOpts...)
		batchers = append(batchers, p)
		tpOpts = append(tpOpts, sdktrace.WithSpanProcessor(p))
	}
	// With no exporter, spans still work in-process for context propagation;
	// they are simply not exported.

	if opts.DebugLevel {
		tpOpts = append(tpOpts, sdktrace.WithSpanProcessor(&debugProcessor{}))
	}

	tp := sdktrace.NewTracerProvider(tpOpts...)
	return tp, tracesShutdown(tp, batchers), nil
}

// tracesShutdown flushes and stops the helper's own batch processors, then the
// provider. TracerProvider.Shutdown (since otel v1.48.0) first waits for the
// calls in flight on every processor; when ctx ends meanwhile it shuts none
// down, so one blocked processor of the application would cost the spans the
// healthy ones hold. A batch processor shuts down once (the provider's later
// call does nothing) and ignores spans that end after it.
func tracesShutdown(tp *sdktrace.TracerProvider, batchers []sdktrace.SpanProcessor) func(context.Context) error {
	return func(ctx context.Context) error {
		var err error
		for _, p := range batchers {
			err = errors.Join(err, p.Shutdown(ctx))
		}
		// The same context error from both steps is reported once.
		if tpErr := tp.Shutdown(ctx); tpErr != nil && !errors.Is(err, tpErr) {
			err = errors.Join(err, tpErr)
		}
		return err
	}
}

// buildSampler is the helper's sampler (R6, design D3, ADR-002) — the single
// place it is built, so the health wrapper (D5) can wrap it.
//
// Precedence: a ratio set in code (any value, 1.0 included — D1 A13 ruling),
// or from the deprecated OTEL_HELPER_SAMPLE_RATIO alias (resolved only while
// OTEL_TRACES_SAMPLER is unset) → ParentBased(TraceIDRatioBased(ratio)); else OTEL_TRACES_SAMPLER /
// _ARG; else the spec default parentbased_always_on.
//
// The helper parses the env itself (ADR-001 owned inputs): the SDK reports an
// unknown name through otel.Handle without naming the variable, and the
// sampler must be an object the helper holds.
func buildSampler(opts *Options) sdktrace.Sampler {
	if opts.sampleRatioSet || opts.sampleRatioFromEnv {
		return sdktrace.ParentBased(sdktrace.TraceIDRatioBased(opts.SampleRatio))
	}
	raw := trimWS(os.Getenv(EnvTracesSampler))
	if raw == "" {
		return sdktrace.ParentBased(sdktrace.AlwaysSample())
	}
	switch name := asciiLower(raw); name {
	case "always_on":
		return sdktrace.AlwaysSample()
	case "always_off":
		return sdktrace.NeverSample()
	case "parentbased_always_on":
		return sdktrace.ParentBased(sdktrace.AlwaysSample())
	case "parentbased_always_off":
		return sdktrace.ParentBased(sdktrace.NeverSample())
	case "traceidratio":
		return sdktrace.TraceIDRatioBased(samplerRatioArg(name))
	case "parentbased_traceidratio":
		return sdktrace.ParentBased(sdktrace.TraceIDRatioBased(samplerRatioArg(name)))
	case "jaeger_remote", "parentbased_jaeger_remote", "xray":
		// Listed by the spec but need contrib samplers the helper doesn't ship.
		warnEnv("sampler is unsupported by this helper", EnvTracesSampler, raw, "parentbased_always_on")
		return sdktrace.ParentBased(sdktrace.AlwaysSample())
	default:
		warnEnv("unknown sampler (valid: always_on, always_off, traceidratio, parentbased_always_on, parentbased_always_off, parentbased_traceidratio)",
			EnvTracesSampler, raw, "parentbased_always_on")
		return sdktrace.ParentBased(sdktrace.AlwaysSample())
	}
}

// samplerRatioArg reads OTEL_TRACES_SAMPLER_ARG for a ratio sampler: unset or
// blank → 1.0 silently; not a number in [0, 1] (NaN included) → warning, 1.0.
func samplerRatioArg(sampler string) float64 {
	raw := trimWS(os.Getenv(EnvTracesSamplerArg))
	if raw == "" {
		return 1.0
	}
	ratio, ok := parseRatio(raw)
	if !ok {
		warnEnv("sampler argument is not a number in [0, 1] for "+sampler, EnvTracesSamplerArg, raw, "1.0")
		return 1.0
	}
	return ratio
}

// StartRootSpan starts a new span detached from any parent (new trace).
// Use in workers where each iteration should be an independent trace. The
// span context in ctx is cleared first (A49): a no-op tracer (traces disabled)
// ignores WithNewRoot and would return the parent, so the inbound context
// would be injected downstream; with it cleared, the root carries none.
func StartRootSpan(ctx context.Context, tracer trace.Tracer, name string, opts ...trace.SpanStartOption) (context.Context, trace.Span) {
	ctx = trace.ContextWithSpanContext(ctx, trace.SpanContext{})
	opts = append(opts, trace.WithNewRoot())
	return tracer.Start(ctx, name, opts...)
}

// newOTLPTraceExporter builds the OTLP span exporter for the resolved
// protocol. Endpoint, compression, timeout, headers and the plaintext TLS
// override are helper-resolved and passed explicitly (ADR-001 second
// correction); certificates and protocol defaults stay with the SDK (G8).
func newOTLPTraceExporter(ctx context.Context, e *signalExport) (sdktrace.SpanExporter, error) {
	if e.protocol == ProtocolHTTP {
		var o []otlptracehttp.Option
		if e.endpointURL != "" {
			o = append(o, otlptracehttp.WithEndpointURL(e.endpointURL))
		}
		if e.timeout > 0 {
			o = append(o, otlptracehttp.WithTimeout(e.timeout))
		}
		if e.headers != nil {
			o = append(o, otlptracehttp.WithHeaders(e.headers))
		}
		if e.tlsConfig != nil {
			o = append(o, otlptracehttp.WithTLSClientConfig(e.tlsConfig))
		}
		if e.dropTLS {
			// nil clears the TLS config the SDK loaded from env (options are
			// applied after env); otherwise New() fails on an http:// endpoint.
			o = append(o, otlptracehttp.WithTLSClientConfig(nil))
		}
		if e.compression == CompressionNone {
			o = append(o, otlptracehttp.WithCompression(otlptracehttp.NoCompression))
		} else {
			o = append(o, otlptracehttp.WithCompression(otlptracehttp.GzipCompression))
		}
		// Last: the helper's client refuses redirects (A31) and carries the
		// same transport, TLS and timeout the options above would give.
		o = append(o, otlptracehttp.WithHTTPClient(newOTLPHTTPClient(signalTraces, e)))
		return otlptracehttp.New(ctx, o...)
	}
	var o []otlptracegrpc.Option
	dial := []grpc.DialOption{grpc.WithChainUnaryInterceptor(grpcRedirectInterceptor(signalTraces))}
	if e.endpointURL != "" {
		o = append(o, otlptracegrpc.WithEndpointURL(e.endpointURL))
	}
	if e.timeout > 0 {
		o = append(o, otlptracegrpc.WithTimeout(e.timeout))
	}
	if e.headers != nil {
		o = append(o, otlptracegrpc.WithHeaders(e.headers))
	}
	if e.tlsConfig != nil {
		o = append(o, otlptracegrpc.WithTLSCredentials(credentials.NewTLS(e.tlsConfig)))
	}
	if e.dropTLS {
		// The SDK prefers env TLS credentials over Insecure: force plaintext.
		o = append(o, otlptracegrpc.WithTLSCredentials(insecure.NewCredentials()))
	}
	// The trace/metric gRPC exporters accept only "gzip" ("none" is reported
	// via otel.Handle as invalid) and default to none: CompressionNone means
	// no compressor option.
	if e.compression == CompressionNone {
		// "none" is not an accepted compressor name here; force identity so
		// an env gzip can't win over WithCompression("none").
		dial = append(dial, grpc.WithDefaultCallOptions(grpc.UseCompressor(encoding.Identity)))
	} else {
		o = append(o, otlptracegrpc.WithCompressor(CompressionGzip))
	}
	// One WithDialOption: each call replaces the dial options of the last.
	o = append(o, otlptracegrpc.WithDialOption(dial...))
	return otlptracegrpc.New(ctx, o...)
}
