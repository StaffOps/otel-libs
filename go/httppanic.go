package otelhelper

// An HTTP handler that panics (task A68, ADR-014, design D15 amendment
// 2026-12-09): the server span keeps the type, one correlated log record has
// the message and the stack.

import (
	"context"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
	"go.opentelemetry.io/otel/semconv/v1.45.0/httpconv"
	"go.opentelemetry.io/otel/trace"
)

// serverSpan is the server span otelhttp holds (the context keeps the SDK's).
type serverSpan struct{ trace.Span }

// End ends the span. It must not be the promoted method: otelhttp defers End,
// and the SDK's End, called directly by a defer, recovers a panic in flight and
// writes an exception event with the panic's text. Called from here its
// recover() finds nothing.
func (s serverSpan) End(opts ...trace.SpanEndOption) { s.Span.End(opts...) }

// recordHandlerPanic applies the D15 server rule to a handler that did not
// return: value is what it panicked with, nil for runtime.Goexit.
//
//   - A failure: status ERROR, error.type, an exception event with
//     exception.type only, and one ERROR record in the span's context, sampled or not.
//   - http.ErrAbortHandler (net/http's silent abort; httputil.ReverseProxy uses it
//     when a backend breaks off) and a cancellation: the event only.
//   - In every case a 5xx the handler had already sent makes the span ERROR.
//
// error.type is the 5xx status, else the type of value: net/http answers nothing
// to a panic, so there is no 500 to name. A value already on the span stays. It
// never panics: the application's own panic must go on.
//
// The span is named "{method} {route}" when a pattern matched, as otelhttp names
// a request that returns, and a failure records its duration point (A71,
// recordPanicPoint).
func recordHandlerPanic(r *http.Request, value any, st *responseStatus, noted *httpFailureHolder, point panicPoint) {
	defer func() {
		if p := recover(); p != nil {
			warnContained("http-panic", p, "otelhelper: the panic of an HTTP handler could not be recorded")
		}
	}()
	ctx := r.Context()
	span := trace.SpanFromContext(ctx)
	route := httpRoute(r.Pattern)
	if route != "" {
		span.SetName(httpMethodSpanName(r.Method) + " " + route)
	}
	status, errorType := "", "" // the status sent, and what error.type gets
	if st.headerWritten() {
		status = strconv.Itoa(st.get())
		if isHTTPServerError(st.get()) {
			errorType = status
		}
	}
	var f failure
	failed := value != nil && !isAbort(value)
	if value != nil {
		f = describeValue(value)
		span.AddEvent(semconv.ExceptionEventName, trace.WithAttributes(semconv.ExceptionType(f.typ)))
	}
	if failed && errorType == "" {
		errorType = f.typ
		if noted != nil && noted.get() != "" {
			errorType = noted.get() // RecordFailure on this span, sampled or not
		}
	}
	if errorType != "" {
		span.SetStatus(codes.Error, "")
		setErrorTypeIfAbsent(span, errorType)
	}
	if !failed {
		return
	}
	var notedType string
	if noted != nil {
		notedType = noted.get()
	}
	point.record(ctx, r, st, route, errorType, notedType)
	extra := []slog.Attr{
		slog.String(string(semconv.ErrorTypeKey), errorType),
		slog.String(string(semconv.HTTPRequestMethodKey), knownHTTPMethod(r.Method)),
	}
	if route != "" {
		extra = append(extra, slog.String(string(semconv.HTTPRouteKey), route))
	}
	if status != "" {
		extra = append(extra, slog.Int(string(semconv.HTTPResponseStatusCodeKey), st.get()))
	}
	emitFailureRecord(ctx, f, extra...)
}

// knownHTTPMethod is the http.request.method otelhttp writes for method.
func knownHTTPMethod(method string) string {
	switch m := strings.ToUpper(method); m {
	case http.MethodConnect, http.MethodDelete, http.MethodGet, http.MethodHead, http.MethodOptions,
		http.MethodPatch, http.MethodPost, http.MethodPut, http.MethodTrace:
		return m
	}
	return semconv.HTTPRequestMethodOther.Value.AsString()
}

// httpRoute is the http.route of a ServeMux pattern ("GET example.com/orders/{id}"
// gives "/orders/{id}"), as otelhttp v0.73.0 (internal/semconv HTTPRoute).
func httpRoute(pattern string) string {
	if i := strings.IndexByte(pattern, '/'); i >= 0 {
		return pattern[i:]
	}
	return ""
}

// httpMethodSpanName is the method part of an otelhttp span name: a standard
// method in upper case, else "HTTP".
func httpMethodSpanName(method string) string {
	if m := knownHTTPMethod(method); m != semconv.HTTPRequestMethodOther.Value.AsString() {
		return m
	}
	return "HTTP"
}

// panicPoint is otelhttp's http.server.request.duration instrument and the time
// the request started, for a handler that panicked (A71).
type panicPoint struct {
	inst  httpconv.ServerRequestDuration
	start time.Time
}

// record writes the one http.server.request.duration point of a request whose
// handler panicked with a failure: otelhttp records it only after the handler
// returned (handler.go serveHTTP, v0.73.0). The attributes are those of
// otelhttp's MetricAttributes for the helper's handler (no server name, no
// metric attribute function): the Labeler's, then http.request.method,
// url.scheme, network.protocol.name and .version, http.response.status_code
// only when the handler sent a header, http.route. error.type: what
// RecordFailure gave the server span (noted), else the Labeler's, else
// errorType (the 5xx sent, else the type of the panic value). The duration
// starts at otelhttp's start time when one is in the context, else when the
// helper's handler was entered (the span started just before).
func (p panicPoint) record(ctx context.Context, r *http.Request, st *responseStatus, route, errorType, noted string) {
	if p.inst.Float64Histogram == nil {
		return
	}
	start := p.start
	if t := otelhttp.StartTimeFromContext(ctx); !t.IsZero() {
		start = t
	}
	var attrs []attribute.KeyValue
	labeler, _ := otelhttp.LabelerFromContext(ctx)
	attrs = append(attrs, labeler.Get()...)
	scheme := "http"
	if r.TLS != nil {
		scheme = "https"
	}
	attrs = append(attrs, semconv.HTTPRequestMethodKey.String(knownHTTPMethod(r.Method)), semconv.URLScheme(scheme))
	// "HTTP/1.1" gives "http" and "1.1" (otelhttp's netProtocol).
	if name, version, _ := strings.Cut(r.Proto, "/"); name != "" {
		attrs = append(attrs, semconv.NetworkProtocolName(strings.ToLower(name)))
		if version != "" {
			attrs = append(attrs, semconv.NetworkProtocolVersion(version))
		}
	} else if version != "" {
		attrs = append(attrs, semconv.NetworkProtocolVersion(version))
	}
	if st.headerWritten() {
		attrs = append(attrs, semconv.HTTPResponseStatusCode(st.get()))
	}
	if route != "" {
		attrs = append(attrs, semconv.HTTPRoute(route))
	}
	switch {
	case noted != "":
		attrs = append(attrs, semconv.ErrorTypeKey.String(noted))
	case labelerHas(labeler, semconv.ErrorTypeKey):
	default:
		attrs = append(attrs, semconv.ErrorTypeKey.String(errorType))
	}
	// The last value of a key wins in a Set, as in otelhttp's own call.
	p.inst.Inst().Record(ctx, float64(time.Since(start))/float64(time.Second), metric.WithAttributeSet(attribute.NewSet(attrs...)))
}
