package otelhelper

// Which TracerProvider starts an HTTP span (task A67).

import (
	"context"
	"net/http"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/embedded"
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

// serverProviderKey is the context key of the provider contextParentHandler
// chose for the request's SERVER span.
type serverProviderKey struct{}

// contextParentHandler runs outside otelhttp's server handler and chooses the
// provider of the SERVER span from the span already in the request context.
// The choice cannot wait for serverTracer.Start: otelhttp extracts the headers
// first, and an incoming traceparent replaces the span in the context by one
// without a provider. The private key survives the extraction.
type contextParentHandler struct{ next http.Handler }

func (h contextParentHandler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	tp := parentProvider(trace.SpanFromContext(r.Context()))
	inner := r.WithContext(context.WithValue(r.Context(), serverProviderKey{}, tp))
	defer func() {
		// net/http removes a form's temp files through its own request, also
		// while a panic unwinds (otelhttp does the same for its copy).
		if inner.MultipartForm != nil {
			r.MultipartForm = inner.MultipartForm
		}
	}()
	h.next.ServeHTTP(w, inner)
}

// serverProvider hands otelhttp's server handler tracers that start the span
// on the provider contextParentHandler chose, with url.query redacted.
type serverProvider struct{ embedded.TracerProvider }

func (serverProvider) Tracer(name string, opts ...trace.TracerOption) trace.Tracer {
	return serverTracer{name: name, opts: opts}
}

type serverTracer struct {
	embedded.Tracer
	name string
	opts []trace.TracerOption
}

// Start returns the provider's own span in the context, so sdktrace.ReadOnlySpan
// assertions hold, and to otelhttp a serverSpan. otelhttp v0.73.0 passes url.query
// as a start attribute (handler.go serveHTTP, RequestTraceAttrs): it is rewritten
// before the SDK's Start, so samplers and processors never see the raw query.
func (t serverTracer) Start(ctx context.Context, name string, opts ...trace.SpanStartOption) (context.Context, trace.Span) {
	// The same filter check as the client transport (specs/scope-filter
	// SF-D6.a): the provider chosen from the request context can be an SDK one.
	if off := disabledByFilter(t.name); off != nil {
		return off.Start(ctx, name, opts...)
	}
	tp, ok := ctx.Value(serverProviderKey{}).(trace.TracerProvider)
	if !ok {
		tp = otel.GetTracerProvider()
	}
	ctx, span := tp.Tracer(t.name, t.opts...).Start(ctx, name, redactServerStart(opts)...)
	return ctx, serverSpan{span}
}
