package otelhelper

// Which TracerProvider starts an HTTP span (task A67).

import (
	"context"
	"net/http"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
)

// hasProvider reports whether span belongs to a real provider, whatever its
// type: the SDK's, or an application's own wrapper around it. The two no-op
// providers of the API are the exceptions. A span that only carries a
// SpanContext (trace.ContextWithRemoteSpanContext, ContextWithSpanContext: an
// extracted traceparent) reports one, and using it would silently drop the
// child. A valid SpanContext does not tell them apart, and IsRecording is also
// false for a sampled-out span, whose provider must still decide.
func hasProvider(span trace.Span) bool {
	tp := span.TracerProvider()
	if _, ok := tp.(noop.TracerProvider); ok {
		return false
	}
	// The provider of a context-only span is unexported; a context without a
	// span reports the same one. != cannot panic: that needs both sides to have
	// the same non-comparable type, and the API's own is comparable.
	return tp != trace.SpanFromContext(context.Background()).TracerProvider()
}

// parentProvider is the provider of a span started under parent: the parent's
// own when it has one (an application can use more than one provider), else
// the global one.
func parentProvider(parent trace.Span) trace.TracerProvider {
	if parent.SpanContext().IsValid() && hasProvider(parent) {
		return parent.TracerProvider()
	}
	return otel.GetTracerProvider()
}

// contextParentHandler runs outside otelhttp's server handler, which takes
// the provider of any valid span already in the request context, a no-op one
// included (v0.72.0 handler.go serveHTTP): an outer middleware that only
// extracted the headers would cost the request its SERVER span. Such a span
// is replaced by one with the same SpanContext that reports the global
// provider. otelhttp.WithTracerProvider cannot do this: its tracer sees the
// context after the headers were extracted over a local parent.
type contextParentHandler struct{ next http.Handler }

func (h contextParentHandler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	span := trace.SpanFromContext(r.Context())
	if !span.SpanContext().IsValid() || hasProvider(span) {
		h.next.ServeHTTP(w, r)
		return
	}
	inner := r.WithContext(trace.ContextWithSpan(r.Context(), globalProviderSpan{span}))
	defer func() {
		// net/http removes a form's temp files through its own request, also
		// while a panic unwinds (otelhttp does the same for its copy).
		if inner.MultipartForm != nil {
			r.MultipartForm = inner.MultipartForm
		}
	}()
	h.next.ServeHTTP(w, inner)
}

// globalProviderSpan is a span that reports the global TracerProvider.
type globalProviderSpan struct{ trace.Span }

func (globalProviderSpan) TracerProvider() trace.TracerProvider { return otel.GetTracerProvider() }
