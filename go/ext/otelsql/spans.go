package otelsql

import (
	"context"
	"database/sql/driver"
	"fmt"
	"strings"
	"time"

	"github.com/XSAM/otelsql"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
)

// The span layer between XSAM and the SDK (specs/semconv-v1.45 SV-D7, contract
// task A43). XSAM records db.client.operation.duration with the context it was
// called with, so the exemplar named the caller's span. This layer records the
// point itself when the span ends, in the span's own context, and decides
// which XSAM spans exist at all (one database span per call, SV12):
//
//	sql.conn.exec, sql.conn.query,   a span and a point per call; no point for a
//	sql.stmt.exec, sql.stmt.query    call the driver skipped (driver.ErrSkip)
//	sql.conn.prepare                 only when it fails: a span and a point
//	sql.rows, sql.connector.connect  only when it fails: a span
//	every other method               XSAM's span
//
// A span that exists only on failure is the only place its error is visible:
// database/sql returns a failed PREPARE to the application without calling
// the driver again. Until such a span starts, the driver has the caller's
// context: what it starts from it (a dialer's spans) is a sibling, not a child.

// spanStart is when the layer starts the SDK span of an XSAM span.
type spanStart uint8

const (
	startNow spanStart = iota
	// startAtEnd: when the call returns, with the call's start time, and never
	// for a skipped call. For go-sql-driver/mysql, which answers every call
	// with arguments with driver.ErrSkip unless interpolateParams is on. It
	// decides after it has checked the connection and the arguments, so only
	// its answer tells a skip from a failure. The driver does not read the
	// span from the context it gets.
	startAtEnd
	startOnFailure
)

type spanRule struct {
	start spanStart
	point bool
}

func ruleFor(method otelsql.Method, system string) spanRule {
	switch method {
	case otelsql.MethodConnExec, otelsql.MethodConnQuery:
		if system == systemMySQL {
			return spanRule{startAtEnd, true}
		}
		return spanRule{startNow, true}
	case otelsql.MethodStmtExec, otelsql.MethodStmtQuery:
		return spanRule{startNow, true}
	case otelsql.MethodConnPrepare:
		return spanRule{startOnFailure, true}
	case otelsql.MethodRows, otelsql.MethodConnectorConnect:
		return spanRule{startOnFailure, false}
	}
	return spanRule{startNow, false}
}

// methodSep separates the method from the span name in the name XSAM passes
// to Start: XSAM calls the name formatter for every span, sampled or not, and
// gives Start nothing else that tells the methods apart. Start removes the
// method, so it never reaches a sampler, a processor or an exporter.
const methodSep = "\x00"

func encodeSpanName(method otelsql.Method, name string) string {
	return methodSep + string(method) + methodSep + name
}

func decodeSpanName(s string) (otelsql.Method, string) {
	if rest, ok := strings.CutPrefix(s, methodSep); ok {
		if method, name, ok := strings.Cut(rest, methodSep); ok {
			return otelsql.Method(method), name
		}
	}
	return "", s
}

// XSAM writes the attributes of errorNotice on a recording span just before it
// records the error: this is how the layer learns of a failure or a skip. (It
// does not override RecordError: its frame would be the first of the failure
// record's stack trace, which starts in XSAM.) The notice key is removed by
// SetAttributes.
//
// The value is noticeSkip, or the error's type and text, which tell a repeated
// report from another failure (see fail) and go nowhere else.
const noticeKey = attribute.Key("otelhelper.internal.notice")

const noticeSkip = "skip"

// errorNotice is what the XSAM span error getter (scan.go) returns for err.
func errorNotice(err error) []attribute.KeyValue {
	if isSkip(err) {
		return []attribute.KeyValue{noticeKey.String(noticeSkip)}
	}
	return append([]attribute.KeyValue{noticeKey.String(errorIdentity(err))}, spanErrorAttributes(err)...)
}

func errorIdentity(err error) (id string) {
	id = fmt.Sprintf("%T: ", err)
	defer func() { _ = recover() }() // an Error method that panics: the type alone
	return id + err.Error()
}

// isSkip compares as database/sql does: it returns a wrapped driver.ErrSkip to
// the application, so that one is a failure.
func isSkip(err error) bool { return err == driver.ErrSkip }

// recordsError is XSAM's RecordError option: a skip is not recorded.
func recordsError(err error) bool { return !isSkip(err) }

// dbTracerProvider is the outermost provider: XSAM → this layer → exclog
// (ADR-014) → SDK.
type dbTracerProvider struct {
	trace.TracerProvider
	system   string
	duration *operationDuration
}

func (p dbTracerProvider) Tracer(name string, opts ...trace.TracerOption) trace.Tracer {
	return dbTracer{Tracer: p.TracerProvider.Tracer(name, opts...), system: p.system, duration: p.duration}
}

type dbTracer struct {
	trace.Tracer
	system   string
	duration *operationDuration
}

func (t dbTracer) Start(ctx context.Context, encoded string, opts ...trace.SpanStartOption) (context.Context, trace.Span) {
	method, name := decodeSpanName(encoded)
	s := &dbSpan{
		Span: noop.Span{}, ctx: ctx, tracer: t.Tracer, duration: t.duration,
		method: method, name: name, opts: opts,
		rule: ruleFor(method, t.system), begun: time.Now(),
	}
	if s.rule.start == startNow {
		s.startSpan()
	}
	return s.ctx, s
}

// dbSpan is the span XSAM works on. Span is a no-op span until startSpan
// replaces it with the exclog span, whose RecordError writes the correlated
// record; ctx is the caller's context until then, the span's afterwards.
//
// It has no lock: XSAM uses a span in the call that owns it, and database/sql
// serializes Next and Close of a Rows.
type dbSpan struct {
	trace.Span
	ctx      context.Context
	tracer   trace.Tracer
	duration *operationDuration
	method   otelsql.Method
	name     string
	opts     []trace.SpanStartOption
	rule     spanRule
	begun    time.Time
	started  bool
	skipped  bool
	attrs    []attribute.KeyValue // set before the span was started
	failure  []attribute.KeyValue // of the first failure; nil without one
	failedAs string               // errorIdentity of the last failure recorded
}

// silentSpan is a span that drops the next RecordError.
type silentSpan struct{ trace.Span }

func (silentSpan) RecordError(error, ...trace.EventOption) {}

func (s *dbSpan) startSpan() {
	if s.started {
		return
	}
	s.started = true
	opts := s.opts
	if s.rule.start != startNow {
		opts = append(opts[:len(opts):len(opts)], trace.WithTimestamp(s.begun))
	}
	s.ctx, s.Span = s.tracer.Start(s.ctx, s.name, opts...)
	if len(s.attrs) > 0 {
		s.Span.SetAttributes(s.attrs...)
		s.attrs = nil
	}
}

// IsRecording is true for an unsampled span too: XSAM asks before it writes
// attributes and before it calls errorNotice.
func (s *dbSpan) IsRecording() bool { return true }

func (s *dbSpan) SetAttributes(attrs ...attribute.KeyValue) {
	if len(attrs) > 0 && attrs[0].Key == noticeKey {
		s.notice(attrs[0].Value.AsString(), attrs[1:])
		return
	}
	if s.started {
		s.Span.SetAttributes(attrs...)
		return
	}
	s.attrs = append(s.attrs, attrs...)
}

func (s *dbSpan) notice(value string, attrs []attribute.KeyValue) {
	if value != noticeSkip {
		s.fail(value, attrs)
		return
	}
	if s.method == otelsql.MethodConnExec || s.method == otelsql.MethodConnQuery {
		s.skipped = true
		return
	}
	// Only a connection may skip. database/sql returns the error of any other
	// method to the application, and recordsError keeps XSAM from recording it.
	s.fail(errorIdentity(driver.ErrSkip), spanErrorAttributes(driver.ErrSkip))
	s.Span.RecordError(driver.ErrSkip)
	s.Span.SetStatus(codes.Error, "")
}

// fail starts a span that exists only on failure and sets the error
// attributes; the first failure decides them. Only sql.rows can fail more than
// once: a driver that fails in Next can report the same failure again from
// Close, as another value (modernc.org/sqlite), and that gets no second record.
func (s *dbSpan) fail(identity string, attrs []attribute.KeyValue) {
	if s.failure == nil {
		s.failure, s.failedAs = attrs, identity
		s.startSpan()
		s.Span.SetAttributes(attrs...)
		return
	}
	if silent, ok := s.Span.(silentSpan); ok {
		s.Span = silent.Span
	}
	if identity == s.failedAs {
		s.Span = silentSpan{s.Span}
	}
	s.failedAs = identity
}

// End ends the span and records the point in the span's context. XSAM defers
// it directly, so it sees a panic of the driver: that is a failure, and the
// panic goes on with the same value. (The SDK's End would recover it and put
// the panic's text on the span.)
func (s *dbSpan) End(opts ...trace.SpanEndOption) {
	if r := recover(); r != nil {
		defer panic(r)
		err, ok := r.(error)
		if !ok {
			err = panicError{r}
		}
		s.fail(errorIdentity(err), spanErrorAttributes(err))
		s.Span.RecordError(err)
		s.Span.SetStatus(codes.Error, "")
	}
	elapsed := time.Since(s.begun)
	if s.rule.start == startAtEnd && !s.skipped {
		s.startSpan()
	}
	if !s.started {
		return
	}
	s.Span.End(opts...)
	if s.rule.point && !s.skipped {
		s.duration.record(s.ctx, elapsed, s.failure)
	}
}

// panicError is a panic value that is not an error. ErrorType gives the
// record's exception.type (the WithSpan rule for a panic).
type panicError struct{ value any }

func (p panicError) Error() string     { return fmt.Sprint(p.value) }
func (p panicError) ErrorType() string { return fmt.Sprintf("%T", p.value) }
