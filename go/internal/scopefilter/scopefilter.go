// Package scopefilter holds the span type of a disabled tracer (specs/scope-filter,
// design SF-D6.a and SF-D12, task SFT4). It is internal to the otel-libs Go
// modules: the core's filtering provider creates the spans, and internal/exclog
// recognizes them, which it cannot do through the core package (the core
// imports exclog).
//
// A disabled tracer behaves as the specification's disabled Tracer: it records
// nothing and returns a non-recording span carrying the parent's SpanContext.
// Unlike the API's noop.Tracer, its spans report the provider that created them
// (the core's filter), so instrumentation that takes its provider from the
// parent span (otelhttp, the helper's HTTP client transport) still records its
// own span under the original parent; and it honors trace.WithNewRoot().
package scopefilter

import (
	"context"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/embedded"
)

// Tracer returns a disabled tracer whose spans report tp as their provider.
func Tracer(tp trace.TracerProvider) trace.Tracer { return tracer{tp: tp} }

type tracer struct {
	embedded.Tracer
	tp trace.TracerProvider
}

// Start returns a new non-recording span carrying the SpanContext of ctx (the
// explicit parent, local or remote; an empty one without a parent or for
// trace.WithNewRoot()) and ctx with that span as its current span. The span is
// a new value on every call, never the parent span itself, so calls on it
// cannot reach the parent and wrappers never share it.
func (t tracer) Start(ctx context.Context, _ string, opts ...trace.SpanStartOption) (context.Context, trace.Span) {
	var sc trace.SpanContext
	if cfg := trace.NewSpanStartConfig(opts...); !cfg.NewRoot() {
		sc = trace.SpanContextFromContext(ctx)
	}
	s := &Span{sc: sc, tp: t.tp}
	return trace.ContextWithSpan(ctx, s), s
}

// Span is the span of a disabled tracer. Every method that would change it is a
// no-op.
type Span struct {
	embedded.Span
	sc trace.SpanContext
	tp trace.TracerProvider
}

// IsDisabled reports whether s is the span of a disabled tracer. The helper's
// instrumentation wrappers write no failure record for such a span (SF-D12).
func IsDisabled(s trace.Span) bool {
	_, ok := s.(*Span)
	return ok
}

// SpanContext is the parent's SpanContext (empty without a parent).
func (s *Span) SpanContext() trace.SpanContext { return s.sc }

// TracerProvider is the provider that disabled the tracer.
func (s *Span) TracerProvider() trace.TracerProvider { return s.tp }

// IsRecording is always false.
func (*Span) IsRecording() bool { return false }

// End does nothing.
func (*Span) End(...trace.SpanEndOption) {}

// AddEvent does nothing.
func (*Span) AddEvent(string, ...trace.EventOption) {}

// AddLink does nothing.
func (*Span) AddLink(trace.Link) {}

// RecordError does nothing.
func (*Span) RecordError(error, ...trace.EventOption) {}

// SetStatus does nothing.
func (*Span) SetStatus(codes.Code, string) {}

// SetName does nothing.
func (*Span) SetName(string) {}

// SetAttributes does nothing.
func (*Span) SetAttributes(...attribute.KeyValue) {}
