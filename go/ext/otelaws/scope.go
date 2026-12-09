package otelaws

import (
	"go.opentelemetry.io/otel/trace"
)

// ScopeName is the instrumentation scope of every span otelaws creates
// through the tracer provider this package passes (specs/semconv-v1.45 SV11,
// design SV-D11; otelaws creates no metric instrument): the same name in Go,
// Python and Node.js (.NET keeps the AWS SDK's own source names).
const ScopeName = "StaffOps.OtelHelper.AWS"

// Version is the release line of this module and the scope version of its
// spans. It equals the core version the other ext modules' go.mod requires
// (this module requires no core; a test checks it); the release raises them
// together with the tags.
const Version = "0.3.0-rc.3"

// rescopedTracerProvider asks its provider for ScopeName and Version instead
// of the name and version the upstream instrumentation requests; the schema
// URL and the scope attributes are kept (SV-D11: spans keep the URL upstream
// declares). It wraps the real provider directly, so every other wrapper still
// sees the upstream request and the global provider sees the helper's name.
type rescopedTracerProvider struct {
	trace.TracerProvider
}

func (p rescopedTracerProvider) Tracer(_ string, opts ...trace.TracerOption) trace.Tracer {
	cfg := trace.NewTracerConfig(opts...)
	own := []trace.TracerOption{trace.WithInstrumentationVersion(Version)}
	if url := cfg.SchemaURL(); url != "" {
		own = append(own, trace.WithSchemaURL(url))
	}
	if attrs := cfg.InstrumentationAttributes(); attrs.Len() > 0 {
		own = append(own, trace.WithInstrumentationAttributeSet(attrs))
	}
	return p.TracerProvider.Tracer(ScopeName, own...)
}
