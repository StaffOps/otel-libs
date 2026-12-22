package otelsql

import (
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"
)

// ScopeName is the instrumentation scope of every span and metric instrument
// this package creates or lets XSAM otelsql create through the providers it
// passes (specs/semconv-v1.45 SV11, design SV-D11): the same name in Go,
// Python, Node.js and, for the instrument the helper owns, .NET.
const ScopeName = "StaffOps.OtelHelper.Sql"

// Version is the release line of this module and the scope version of its
// spans and instruments. It equals the core version this module's go.mod
// requires (a test checks it); the release raises both with the tags.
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

// rescopedMeterProvider is rescopedTracerProvider for meters: the instruments
// upstream creates through it keep the schema URL upstream declares (none for
// XSAM otelsql); the helper's own histogram declares 1.45.0.
type rescopedMeterProvider struct {
	metric.MeterProvider
}

func (p rescopedMeterProvider) Meter(_ string, opts ...metric.MeterOption) metric.Meter {
	cfg := metric.NewMeterConfig(opts...)
	own := []metric.MeterOption{metric.WithInstrumentationVersion(Version)}
	if url := cfg.SchemaURL(); url != "" {
		own = append(own, metric.WithSchemaURL(url))
	}
	if attrs := cfg.InstrumentationAttributes(); attrs.Len() > 0 {
		own = append(own, metric.WithInstrumentationAttributeSet(attrs))
	}
	return p.MeterProvider.Meter(ScopeName, own...)
}
