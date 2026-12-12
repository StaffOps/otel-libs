package scopefilter

import (
	"context"
	"errors"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
)

// TestTracerStart: the span carries the parent's span context (explicit,
// remote, none), an empty one for WithNewRoot; it is a new value each time,
// never the parent; it reports the provider it was given; its methods are
// no-ops; IsDisabled tells it from other spans (specs/scope-filter SF3, SF-D12).
func TestTracerStart(t *testing.T) {
	// SF3: a disabled tracer keeps the parent context.
	tp := noop.NewTracerProvider()
	tr := Tracer(tp)
	parent := trace.NewSpanContext(trace.SpanContextConfig{
		TraceID: trace.TraceID{1}, SpanID: trace.SpanID{2}, TraceFlags: trace.FlagsSampled,
	})
	remote := parent.WithRemote(true)
	for _, tc := range []struct {
		name string
		ctx  context.Context
		opts []trace.SpanStartOption
		want trace.SpanContext
	}{
		{"local", trace.ContextWithSpanContext(context.Background(), parent), nil, parent},
		{"remote", trace.ContextWithRemoteSpanContext(context.Background(), remote), nil, remote},
		{"none", context.Background(), nil, trace.SpanContext{}},
		{"new root", trace.ContextWithSpanContext(context.Background(), parent), []trace.SpanStartOption{trace.WithNewRoot()}, trace.SpanContext{}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx, s := tr.Start(tc.ctx, "x", tc.opts...)
			_, s2 := tr.Start(tc.ctx, "x", tc.opts...)
			if s == s2 {
				t.Error("two Start calls returned the same span value")
			}
			if s == trace.SpanFromContext(tc.ctx) {
				t.Error("the parent span was returned")
			}
			if !s.SpanContext().Equal(tc.want) || trace.SpanFromContext(ctx) != s {
				t.Errorf("span context %v (in context: %v), want %v", s.SpanContext(), trace.SpanFromContext(ctx) == s, tc.want)
			}
			if !IsDisabled(s) || s.IsRecording() || s.TracerProvider() != tp {
				t.Errorf("IsDisabled=%v IsRecording=%v provider=%T", IsDisabled(s), s.IsRecording(), s.TracerProvider())
			}
			s.SetName("y")
			s.SetStatus(codes.Error, "e")
			s.SetAttributes(attribute.Bool("a", true))
			s.AddEvent("e")
			s.AddLink(trace.Link{SpanContext: parent})
			s.RecordError(errors.New("e"))
			s.End()
			if !s.SpanContext().Equal(tc.want) {
				t.Error("span context changed by the no-op methods")
			}
		})
	}
	if IsDisabled(trace.SpanFromContext(context.Background())) {
		t.Error("IsDisabled is true for the API's context-only span")
	}
	_, ns := noop.NewTracerProvider().Tracer("n").Start(context.Background(), "n")
	if IsDisabled(ns) {
		t.Error("IsDisabled is true for a noop span")
	}
}
