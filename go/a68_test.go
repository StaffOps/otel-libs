package otelhelper

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"runtime"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	otelcodes "go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/emptypb"
)

// Task A68 (ADR-014, design D15 amendment 2026-12-09): a panicking handler.

// panicServe runs one request and returns what the handler panicked with.
func panicServe(h http.Handler, target string, header ...string) (value any) {
	defer func() { value = recover() }()
	r := httptest.NewRequest(http.MethodGet, target, nil)
	for i := 0; i+1 < len(header); i += 2 {
		r.Header.Set(header[i], header[i+1])
	}
	h.ServeHTTP(httptest.NewRecorder(), r)
	return nil
}

func panicWith(value any) http.HandlerFunc {
	return func(http.ResponseWriter, *http.Request) { panic(value) }
}

// spanEvents are "name key=value ..." of every event.
func spanEvents(s interface{ Events() []sdktrace.Event }) []string {
	var out []string
	for _, e := range s.Events() {
		text := e.Name
		for _, kv := range e.Attributes {
			text += fmt.Sprintf(" %s=%s", kv.Key, kv.Value.Emit())
		}
		out = append(out, text)
	}
	return out
}

func TestHandlerPanic_OneRecordAndOnlyTheTypeOnTheSpan(t *testing.T) {
	type custom struct{ N int }
	sent := func(code int, value any) http.HandlerFunc {
		return func(w http.ResponseWriter, _ *http.Request) {
			w.WriteHeader(code)
			panic(value)
		}
	}
	wrapped := fmt.Errorf("stop: %w", http.ErrAbortHandler)
	boom := errors.New("cannot serve /o?token=s3cr3t")
	for _, tt := range []struct {
		name      string
		handler   http.HandlerFunc
		value     any
		event     string // exception.type of the event
		errorType string // "" = Unset
		record    string // the body, "" = none
		status    any    // http.response.status_code of the record
	}{
		{"error", panicWith(boom), boom, "*errors.errorString", "*errors.errorString", boom.Error(), nil},
		{"string", panicWith("s3cr3t text"), "s3cr3t text", "string", "string", "s3cr3t text", nil},
		{"value", panicWith(custom{7}), custom{7}, "otelhelper.custom", "otelhelper.custom", "{7}", nil},
		{"own type", panicWith(&typedErr{"s3cr3t"}), nil, "OrderRejectedError", "OrderRejectedError", "s3cr3t", nil},
		{"after a 200", sent(200, boom), boom, "*errors.errorString", "*errors.errorString", boom.Error(), 200.0},
		{"after a 503", sent(503, boom), boom, "*errors.errorString", "503", boom.Error(), 503.0},
		{"abort", panicWith(http.ErrAbortHandler), http.ErrAbortHandler, "*errors.errorString", "", "", nil},
		{"abort after a 502", sent(502, http.ErrAbortHandler), http.ErrAbortHandler, "*errors.errorString", "502", "", nil},
		{"wrapped abort is a failure", panicWith(wrapped), wrapped, "*errors.errorString", "*errors.errorString", wrapped.Error(), nil},
		{"cancellation", panicWith(context.Canceled), context.Canceled, "*errors.errorString", "", "", nil},
	} {
		for _, sampled := range []string{"01", "00"} {
			t.Run(tt.name+"/"+sampled, func(t *testing.T) {
				env := newFailureEnv(t)
				env.global(t)
				mux := http.NewServeMux()
				mux.Handle("GET /o/{id}", tt.handler)
				got := panicServe(NewHTTPHandler(mux, ""), "/o/1?token=s3cr3t", "traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-"+sampled)
				if got == nil || tt.value != nil && got != tt.value {
					t.Fatalf("the caller's panic = %v, want %v itself", got, tt.value)
				}
				recs := env.records(t)
				if sampled == "01" {
					s := env.spans.Ended()[0]
					if ev := spanEvents(s); len(ev) != 1 || ev[0] != "exception exception.type="+tt.event {
						t.Errorf("events = %q, want the type only", ev)
					}
					if typ, _ := failSpanAttr(s, "error.type"); typ != tt.errorType || (s.Status().Code == otelcodes.Error) != (tt.errorType != "") || s.Status().Description != "" {
						t.Errorf("status %v, error.type %q, want %q", s.Status(), typ, tt.errorType)
					}
					if strings.Contains(fmt.Sprint(s.Attributes(), s.Events(), s.Status(), s.Name()), "s3cr3t") {
						t.Errorf("the panic's text is on the span: %v %v", s.Attributes(), s.Events())
					}
				} else if len(env.spans.Ended()) != 0 {
					t.Fatal("an unsampled span was recorded")
				}
				if tt.record == "" {
					if len(recs) != 0 {
						t.Errorf("records = %v, want none", recs)
					}
					return
				}
				if len(recs) != 1 {
					t.Fatalf("%d records, want 1", len(recs))
				}
				rec := recs[0]
				if rec["msg"] != tt.record || rec["exception.message"] != tt.record || rec["exception.type"] != tt.event || rec["error.type"] != tt.errorType ||
					rec["http.request.method"] != "GET" || rec["http.route"] != "/o/{id}" || rec["http.response.status_code"] != tt.status ||
					rec["trace_id"] != "4bf92f3577b34da6a3ce929d0e0e4736" || rec["logger"] != "otel-helper" {
					t.Errorf("record = %v", rec)
				}
				if sampled == "01" && rec["span_id"] != env.spans.Ended()[0].SpanContext().SpanID().String() {
					t.Errorf("span_id = %v", rec["span_id"])
				}
				// The stack starts at the panic, then the application's frame.
				if st, _ := rec["exception.stacktrace"].(string); !strings.HasPrefix(stackFrame(st, 0), "panic(") || !strings.Contains(stackFrame(st, 1), "TestHandlerPanic") && !strings.Contains(stackFrame(st, 1), "panicWith") {
					t.Errorf("stack:\n%s", st)
				}
			})
		}
	}
}

// global installs env's provider globally, with the W3C propagator.
func (e *failureEnv) global(t *testing.T) {
	t.Helper()
	tp, prop := otel.GetTracerProvider(), otel.GetTextMapPropagator()
	t.Cleanup(func() { otel.SetTracerProvider(tp); otel.SetTextMapPropagator(prop) })
	_, span := e.tracer.Start(context.Background(), "provider")
	otel.SetTracerProvider(span.TracerProvider())
	otel.SetTextMapPropagator(propagation.TraceContext{})
}

// A panic that crossed a WithSpan and an inner handler: one record per span, and
// every stack starts at the original panic.
func TestHandlerPanic_OneRecordPerSpan(t *testing.T) {
	env := newFailureEnv(t)
	env.global(t)
	inner := NewHTTPHandler(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		_ = WithSpan(r.Context(), env.tracer, "work", func(context.Context) error { panic("boom") })
	}), "")
	if got := panicServe(NewHTTPHandler(inner, ""), "/o"); got != "boom" {
		t.Fatalf("panic = %v", got)
	}
	ids := map[any]bool{}
	recs := env.records(t)
	for _, rec := range recs {
		ids[rec["span_id"]] = true
		st, _ := rec["exception.stacktrace"].(string)
		if !strings.HasPrefix(stackFrame(st, 0), "panic(") || !strings.HasPrefix(stackFrame(st, 1), helperFramePrefix+"TestHandlerPanic_OneRecordPerSpan.") {
			t.Errorf("stack:\n%s", st)
		}
	}
	if len(recs) != 3 || len(ids) != 3 {
		t.Errorf("%d records on %d spans, want 3 on 3", len(recs), len(ids))
	}
}

// RecordFailure on the server span first: its error.type stays on the span, sampled
// or not; the record says the 5xx the handler had sent, else the same.
func TestHandlerPanic_KeepsARecordedErrorType(t *testing.T) {
	for _, sampled := range []string{"01", "00"} {
		for code, want := range map[int]string{0: "OrderRejectedError", 503: "503"} {
			env := newFailureEnv(t)
			env.global(t)
			h := NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				RecordFailure(r.Context(), &typedErr{"rejected"})
				if code != 0 {
					w.WriteHeader(code)
				}
				panic("boom")
			}), "")
			panicServe(h, "/o", "traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-"+sampled)
			recs := env.records(t)
			if len(recs) != 2 || recs[1]["error.type"] != want || recs[1]["exception.type"] != "string" {
				t.Errorf("sampled %s, status %d: records = %v", sampled, code, recs)
			}
			if sampled == "01" {
				if typ, _ := failSpanAttr(env.spans.Ended()[0], "error.type"); typ != "OrderRejectedError" {
					t.Errorf("status %d: error.type = %q", code, typ)
				}
			}
		}
	}
}

// runtime.Goexit is not a panic: nothing is recorded, and the goroutine ends.
func TestHandlerPanic_Goexit(t *testing.T) {
	for _, code := range []int{0, 500} {
		env := newFailureEnv(t)
		env.global(t)
		h := NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			if code != 0 {
				w.WriteHeader(code)
			}
			runtime.Goexit()
		}), "")
		returned, recovered := false, any(nil)
		done := make(chan struct{})
		go func() {
			defer close(done)
			defer func() { recovered = recover() }()
			h.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/o", nil))
			returned = true
		}()
		<-done
		if returned || recovered != nil {
			t.Errorf("returned %v, recovered %v: Goexit must go on", returned, recovered)
		}
		s := env.spans.Ended()[0]
		if len(s.Events()) != 0 || len(env.records(t)) != 0 || (s.Status().Code == otelcodes.Error) != (code == 500) {
			t.Errorf("code %d: status %v, events %v", code, s.Status(), s.Events())
		}
	}
}

// Without a real server span (no-op tracing) the record is still written, in the
// caller's trace, and nothing is kept between requests.
func TestHandlerPanic_TracesDisabled(t *testing.T) {
	env := newFailureEnv(t)
	env.global(t)
	otel.SetTracerProvider(noop.NewTracerProvider())
	h := NewHTTPHandler(panicWith("boom"), "")
	for range 3 {
		panicServe(h, "/o", "traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01")
	}
	recs := env.records(t)
	if len(recs) != 3 || recs[2]["trace_id"] != "4bf92f3577b34da6a3ce929d0e0e4736" || recs[2]["error.type"] != "string" {
		t.Errorf("records = %v", recs)
	}
}

// hostileSpan is an application's provider whose spans panic.
type hostileSpan struct{ trace.Span }

func (hostileSpan) AddEvent(string, ...trace.EventOption) { panic("s3cr3t of the span") }
func (hostileSpan) SetAttributes(...attribute.KeyValue)   {}

// A failure of the recording itself never replaces the application's panic.
func TestHandlerPanic_OwnFailureIsContained(t *testing.T) {
	_ = newFailureEnv(t)
	diag := captureDiag(t)
	r := httptest.NewRequest(http.MethodGet, "/o", nil)
	r = r.WithContext(trace.ContextWithSpan(r.Context(), hostileSpan{trace.SpanFromContext(context.Background())}))
	var got any
	func() {
		defer func() { got = recover() }()
		httpErrorTypeHandler{next: panicWith("the application's")}.ServeHTTP(httptest.NewRecorder(), r)
	}()
	if got != "the application's" {
		t.Errorf("panic = %v", got)
	}
	if out := diag.String(); !strings.Contains(out, "could not be recorded") || strings.Contains(out, "s3cr3t") {
		t.Errorf("diagnostics = %q", out)
	}
}

// A real server: net/http logs a panic once, with the value, and keeps quiet for
// ErrAbortHandler; the client's connection is closed; an outer recovery
// middleware can still answer; Flusher, Hijacker and ReadFrom work.
func TestHandlerPanic_RealServer(t *testing.T) {
	env := newFailureEnv(t)
	env.global(t)
	logged := &syncBuffer{}
	mux := http.NewServeMux()
	mux.Handle("/panic", NewHTTPHandler(panicWith(errors.New("the panic value")), ""))
	mux.Handle("/abort", NewHTTPHandler(panicWith(http.ErrAbortHandler), ""))
	recovered := make(chan any, 1)
	mux.HandleFunc("/recovered", func(w http.ResponseWriter, r *http.Request) {
		defer func() {
			recovered <- recover()
			w.WriteHeader(http.StatusTeapot)
		}()
		NewHTTPHandler(panicWith("for the middleware"), "").ServeHTTP(w, r)
	})
	mux.Handle("/writer", NewHTTPHandler(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		if _, ok := w.(io.ReaderFrom); !ok {
			panic("no ReaderFrom")
		}
		_, _ = io.Copy(w, strings.NewReader("copied "))
		w.(http.Flusher).Flush()
		conn, buf, err := w.(http.Hijacker).Hijack()
		if err != nil {
			panic(err)
		}
		defer func() { _ = conn.Close() }()
		_, _ = buf.WriteString("raw")
		_ = buf.Flush()
		panic("after the hijack")
	}), ""))
	srv := httptest.NewUnstartedServer(mux)
	srv.Config.ErrorLog = log.New(logged, "", 0)
	srv.Start()
	defer srv.Close()
	for _, path := range []string{"/panic", "/abort"} {
		if res, err := http.Get(srv.URL + path); err == nil {
			_ = res.Body.Close()
			t.Errorf("%s: status %d, want a closed connection", path, res.StatusCode)
		}
	}
	res, err := http.Get(srv.URL + "/recovered")
	if err != nil || res.StatusCode != http.StatusTeapot || <-recovered != "for the middleware" {
		t.Errorf("recovery middleware: %v %v", res, err)
	}
	_ = res.Body.Close()
	conn, err := net.Dial("tcp", srv.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	_, _ = fmt.Fprintf(conn, "GET /writer HTTP/1.1\r\nHost: h\r\n\r\n")
	body, _ := io.ReadAll(bufio.NewReader(conn))
	if !strings.Contains(string(body), "copied ") || !strings.HasSuffix(string(body), "raw") {
		t.Errorf("writer: %q", body)
	}
	waitFor(t, func() bool { return strings.Contains(logged.String(), "after the hijack") })
	srv.Close()
	out := logged.String()
	if strings.Count(out, "http: panic serving") != 2 || !strings.Contains(out, "the panic value") || !strings.Contains(out, "after the hijack") || strings.Contains(out, "abort") {
		t.Errorf("net/http log:\n%s", out)
	}
	if recs := env.records(t); len(recs) != 3 {
		t.Errorf("%d records, want 3", len(recs))
	}
}

// gRPC has no such path: otelgrpc ends the span in stats.Handler.HandleRPC. With a
// recovery interceptor the RPC fails with the interceptor's status.
func TestGRPCHandlerPanicLeavesNoTextOnTheSpan(t *testing.T) {
	exp := inMemoryTracing(t)
	srv := grpc.NewServer(GRPCServerOption(), grpc.StreamInterceptor(func(s any, ss grpc.ServerStream, _ *grpc.StreamServerInfo, h grpc.StreamHandler) (err error) {
		defer func() {
			if p := recover(); p != nil {
				err = status.Errorf(codes.Internal, "panic: %v", p)
			}
		}()
		return h(s, ss)
	}), grpc.UnknownServiceHandler(func(any, grpc.ServerStream) error { panic("s3cr3t") }))
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)
	conn, err := grpc.NewClient(lis.Addr().String(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := conn.Invoke(ctx, "/t.v1.S/Panics", &emptypb.Empty{}, &emptypb.Empty{}); status.Code(err) != codes.Internal {
		t.Fatalf("err = %v", err)
	}
	s := spanOfKind(t, exp, trace.SpanKindServer, "t.v1.S/Panics")
	if typ, _ := spanAttr(s, "error.type"); typ != "INTERNAL" || s.Status.Code != otelcodes.Error || len(s.Events) != 0 || strings.Contains(fmt.Sprint(s), "s3cr3t") {
		t.Errorf("span = %+v", s)
	}
}
