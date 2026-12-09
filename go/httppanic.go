package otelhelper

// An HTTP handler that panics (task A68, ADR-014, design D15 amendment
// 2026-12-09): the server span keeps the type, one correlated log record has
// the message and the stack.

import (
	"fmt"
	"log/slog"
	"net/http"
	"strconv"
	"strings"

	"go.opentelemetry.io/otel/codes"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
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
func recordHandlerPanic(r *http.Request, value any, st *responseStatus, noted *httpFailureHolder) {
	defer func() {
		if p := recover(); p != nil {
			warnOncePerProcess("http-panic", "otelhelper: the panic of an HTTP handler could not be recorded", "error_type", fmt.Sprintf("%T", p))
		}
	}()
	ctx := r.Context()
	span := trace.SpanFromContext(ctx)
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
	extra := []slog.Attr{
		slog.String(string(semconv.ErrorTypeKey), errorType),
		slog.String(string(semconv.HTTPRequestMethodKey), knownHTTPMethod(r.Method)),
	}
	if i := strings.IndexByte(r.Pattern, '/'); i >= 0 { // "GET example.com/orders/{id}", as otelhttp
		extra = append(extra, slog.String(string(semconv.HTTPRouteKey), r.Pattern[i:]))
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
