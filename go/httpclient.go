package otelhelper

import "net/http"

// clientTransport is otelhttp's Transport plus CloseIdleConnections, which
// http.Client.CloseIdleConnections looks for on the Transport and otelhttp
// v0.73.0 does not forward. The client span name (A58) and error.type on
// http.client.request.duration (A56) are otelhttp's own since v0.73.0.
type clientTransport struct {
	http.RoundTripper                   // otelhttp's Transport
	base              http.RoundTripper // the RoundTripper NewHTTPTransport wraps
}

// CloseIdleConnections forwards to the base RoundTripper when it has the method.
func (t clientTransport) CloseIdleConnections() {
	if c, ok := t.base.(interface{ CloseIdleConnections() }); ok {
		c.CloseIdleConnections()
	}
}
