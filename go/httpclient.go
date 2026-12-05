package otelhelper

// HTTP client span name and client metric error.type for NewHTTPTransport
// (design D16 amendment of 2026-11-30, tasks A56 and A58).

import (
	"net/http"
	"strconv"
	"strings"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	semconv "go.opentelemetry.io/otel/semconv/v1.43.0"
)

var (
	_ http.RoundTripper                   = clientLabelerScope{}
	_ http.RoundTripper                   = clientErrorTypeTransport{}
	_ interface{ CloseIdleConnections() } = clientLabelerScope{}
)

// httpClientSpanName names an HTTP CLIENT span "{method}" (semconv v1.43 HTTP
// client spans; task A58): the method upper-cased when it is one of the nine
// standard methods, else "HTTP" — the rule otelhttp v0.72.0 applies to
// server span names (internal/semconv/server.go SpanName), for the methods
// http.request.method records as _OTHER. otelhttp's default client name is
// "HTTP {method}" (transport.go defaultTransportFormatter). An empty method
// gives "HTTP" too (otelhttp records it as _OTHER, though net/http sends GET).
func httpClientSpanName(_ string, r *http.Request) string {
	method := strings.ToUpper(r.Method)
	switch method {
	case http.MethodConnect, http.MethodDelete, http.MethodGet, http.MethodHead,
		http.MethodOptions, http.MethodPatch, http.MethodPost, http.MethodPut, http.MethodTrace:
		return method
	}
	return "HTTP"
}

// clientErrorTypeTransport runs inside otelhttp's Transport (it wraps the
// base RoundTripper) and, when the response status is one otelhttp marks
// as an error on the span (isClientErrorStatus), adds error.type = the
// status code to the client Labeler of the request context. otelhttp v0.72.0
// reads that Labeler after the base RoundTrip returns (transport.go RoundTrip,
// AdditionalAttributes: labeler.Get()) and builds http.client.request.duration
// from it; its own metric attributes carry error.type only for a transport
// error (internal/semconv/client.go MetricOptions), while the span gets the
// status code (ResponseTraceAttrs). An error.type already in the Labeler (the
// application's) is kept: the helper adds nothing then (task A56). On a
// transport error otelhttp appends its own error.type after the Labeler's,
// and that one wins.
type clientErrorTypeTransport struct{ next http.RoundTripper }

func (t clientErrorTypeTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	res, err := t.next.RoundTrip(r)
	if err != nil || res == nil || !isClientErrorStatus(res.StatusCode) {
		return res, err
	}
	if labeler, ok := otelhttp.ClientLabelerFromContext(r.Context()); ok && !labelerHas(labeler, semconv.ErrorTypeKey) {
		labeler.Add(semconv.ErrorTypeKey.String(strconv.Itoa(res.StatusCode)))
	}
	return res, err
}

// isClientErrorStatus mirrors otelhttp v0.72.0 isErrorStatusCode
// (internal/semconv/client.go), which decides the client span's error.type:
// a code of 400 or more, or below 100. Matching it keeps the span and the
// metric in agreement, unless the application sets error.type in its client
// Labeler.
func isClientErrorStatus(code int) bool { return code >= 400 || code < 100 }

// clientLabelerScope runs outside otelhttp's Transport. When the request
// context already carries a client Labeler (the application's, reused across
// retries or several requests), it hands otelhttp a per-request copy, so the
// status code clientErrorTypeTransport adds for one response never reaches
// the next request's metric. Without one, otelhttp creates a fresh Labeler
// per request itself. The copy is a snapshot taken when the request starts:
// attributes the application adds to its own Labeler afterwards do not reach
// that request's metric.
type clientLabelerScope struct {
	next http.RoundTripper // otelhttp's Transport
	base http.RoundTripper // the RoundTripper NewHTTPTransport wraps
}

// CloseIdleConnections forwards to the base RoundTripper when it has the
// method (http.Client.CloseIdleConnections looks for it on the Transport;
// otelhttp v0.72.0's Transport does not forward it).
func (t clientLabelerScope) CloseIdleConnections() {
	if c, ok := t.base.(interface{ CloseIdleConnections() }); ok {
		c.CloseIdleConnections()
	}
}

func (t clientLabelerScope) RoundTrip(r *http.Request) (*http.Response, error) {
	if labeler, ok := otelhttp.ClientLabelerFromContext(r.Context()); ok {
		scoped := &otelhttp.Labeler{}
		scoped.Add(labeler.Get()...)
		r = r.WithContext(otelhttp.ContextWithClientLabeler(r.Context(), scoped))
	}
	return t.next.RoundTrip(r)
}
