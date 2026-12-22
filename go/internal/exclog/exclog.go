// Package exclog moves the detail of an instrumentation's exception events
// to a correlated log record (ADR-014, contract task A36). It is internal to
// the otel-libs Go modules (the helper's ext modules import it); it is not
// public API.
//
// Cross-module contract: ext modules are released as separate Go modules and
// may be built against a newer or older core of the same major version. The
// exported names Emit, TypeOf, TracerProvider, Option, WithRecordAttributes,
// WithErrorAttributes, WithMessage, WithRecordFilter, Record, EmitScoped,
// WithScope and IsCancellation, and their signatures, are therefore frozen within a
// major version, and across the whole 0.x series too: the surface is
// additive-only (a new Option is fine; a changed or removed name or
// signature is not). contract_test.go asserts the signatures at compile time;
// the release skill checks this before every core tag.
//
// TracerProvider wraps the TracerProvider an instrumentation is given. The
// spans of its tracers turn RecordError(err) into:
//
//   - an "exception" span event with exception.type only (no message, no
//     stack trace), when the span records;
//   - one ERROR log record for err in the span's context (same trace_id and
//     span_id), whether or not the span is sampled, through the helper's log
//     channel (design D15 "Channel": the OTel bridge while a logs exporter is
//     installed, the stdout JSON fallback otherwise), with err's text as body,
//     exception.type, exception.message and exception.stacktrace, and the
//     record attributes of the options (db.system.name, the error's
//     db.response.status_code and error.type). A cancellation
//     (context.Canceled, a gRPC Canceled status) gets the event but no
//     record, as WithSpan; a second RecordError on the same span with the
//     same error (equal, or errors.Is in both directions) is skipped.
//
// Every other span method is the wrapped span's. The rule applies to the
// span value Start returns: code that reads the span back with
// trace.SpanFromContext, or that calls the wrapped provider's tracer
// directly, records through the SDK span and bypasses it (XSAM otelsql and
// redisotel record on the returned value). ext/otelsql uses it for XSAM
// otelsql, ext/otelredis for redisotel (task A52).
package exclog

import (
	"context"
	"errors"
	"fmt"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/scopefilter"
)

// Emit writes the record for err in ctx with the extra record attributes
// attrs and returns the exception.type it used, the same value the span
// event gets. It writes no record for a cancellation. The helper's core
// package (github.com/staffops/otel-libs/go) sets it in its init; while it
// is nil (the core is not linked) the event gets %T and no record is
// written.
var Emit func(ctx context.Context, err error, attrs []attribute.KeyValue) string

// EmitScoped is Emit for a record under the instrumentation scope name and
// version (WithScope; specs/mongodb-instrumentation MG8, owner ruling Q14:
// the records of an opt-in package carry the package's scope). The core sets
// it with Emit; while it is nil (a core older than WithScope) Emit is used,
// so the record keeps the helper's scope.
var EmitScoped func(ctx context.Context, err error, attrs []attribute.KeyValue, name, version string) string

// TypeOf is the exception.type of err without a record, set by the core with
// Emit. While it is nil (the core is not linked) %T is used.
var TypeOf func(err error) string

// IsCancellation is the core's D15 cancellation rule: every leaf of err's
// tree is context.Canceled or a gRPC status with codes.Canceled (an
// unfinished walk is not a cancellation). The ext modules judge their own
// outcomes with it (specs/messaging-instrumentation MX14 review M2), so
// errors.Join(ctx.Err(), realErr) is a failure everywhere. Set by the core
// with Emit; while it is nil the caller keeps its own rule.
var IsCancellation func(err error) bool

// Contained reports, once per process for each site and type of v, that an
// option callback of an instrumentation (WithErrorAttributes, WithMessage)
// panicked and the record was written without what it would have added
// (design D16 amendment 2026-12-09, task A70). Set by the core with Emit;
// while it is nil nothing is reported. v is the recovered value: only its
// type is printed.
var Contained func(site string, v any)

// contained calls Contained for a recovered value, never panicking itself.
func contained(site string, v any) {
	if Contained == nil {
		return
	}
	defer func() { _ = recover() }()
	Contained(site, v)
}

// Event and attribute names (semantic conventions, exceptions).
const (
	eventName        = "exception"
	attrExceptionKey = attribute.Key("exception.type")
)

// Option configures TracerProvider.
type Option func(*config)

type config struct {
	static   []attribute.KeyValue
	errAttrs func(error) []attribute.KeyValue
	message  func(error) string
	filter   func(context.Context, error) bool
	scope    string
	version  string
}

// emit writes the record through EmitScoped when a scope is set and the core
// has it, else through Emit. The caller checked that Emit is set.
func (c *config) emit(ctx context.Context, err error, attrs []attribute.KeyValue) string {
	if c.scope != "" && EmitScoped != nil {
		return EmitScoped(ctx, err, attrs, c.scope, c.version)
	}
	return Emit(ctx, err, attrs)
}

// WithRecordAttributes adds attrs to every record (ext/otelsql:
// db.system.name). The span's own attributes are not read: an unsampled
// span has none.
func WithRecordAttributes(attrs ...attribute.KeyValue) Option {
	return func(c *config) { c.static = append(c.static, attrs...) }
}

// WithErrorAttributes adds f(err) to the record of err (ext/otelsql: the
// D16 db.response.status_code and error.type). f must not panic on a typed
// nil; a panic in it is recovered and adds nothing.
func WithErrorAttributes(f func(error) []attribute.KeyValue) Option {
	return func(c *config) { c.errAttrs = f }
}

// WithMessage makes f(err) the text of the record of err, instead of
// err.Error() (ext/otelredis: without the command arguments a Redis reply
// quotes). When f panics the text is messageFailed: err's own may hold what f
// removes.
func WithMessage(f func(error) string) Option {
	return func(c *config) { c.message = f }
}

// WithRecordFilter writes a record only for the errors f accepts; the others
// keep the type-only event. ctx is the span's context. A panic in f counts as
// true.
func WithRecordFilter(f func(ctx context.Context, err error) bool) Option {
	return func(c *config) { c.filter = f }
}

// WithScope writes the records under the instrumentation scope name and
// version instead of the helper's (ext/otelmongo: StaffOps.OtelHelper.Mongo,
// owner ruling Q14). An empty name keeps the helper's scope.
func WithScope(name, version string) Option {
	return func(c *config) { c.scope, c.version = name, version }
}

const messageFailed = "(the error text could not be prepared)"

// TracerProvider returns tp with RecordError rewritten as described in the
// package documentation.
func TracerProvider(tp trace.TracerProvider, opts ...Option) trace.TracerProvider {
	return tracerProvider{TracerProvider: tp, cfg: newConfig(opts)}
}

func newConfig(opts []Option) *config {
	cfg := &config{}
	for _, o := range opts {
		if o != nil {
			o(cfg)
		}
	}
	return cfg
}

// Record writes the record of err in ctx, with the attributes and the text of
// opts and without WithRecordFilter: for a call whose result is known outside
// its spans (a cluster client that tried several nodes). A nil err does nothing.
func Record(ctx context.Context, err error, opts ...Option) {
	if err == nil || Emit == nil {
		return
	}
	s := span{ctx: ctx, cfg: newConfig(opts)}
	s.cfg.emit(ctx, s.withMessage(err), s.recordAttributes(err))
}

type tracerProvider struct {
	trace.TracerProvider
	cfg *config
}

func (p tracerProvider) Tracer(name string, opts ...trace.TracerOption) trace.Tracer {
	return tracer{Tracer: p.TracerProvider.Tracer(name, opts...), cfg: p.cfg}
}

type tracer struct {
	trace.Tracer
	cfg *config
}

func (t tracer) Start(ctx context.Context, name string, opts ...trace.SpanStartOption) (context.Context, trace.Span) {
	ctx, s := t.Tracer.Start(ctx, name, opts...)
	if scopefilter.IsDisabled(s) {
		// A disabled tracer's span (specs/scope-filter SF-D12): no record, the
		// span's parent ids would be borrowed.
		return ctx, s
	}
	// The returned context keeps the SDK span (so the SDK still counts its
	// children): the rule applies to the span value the instrumentation
	// records on, which is what XSAM and redisotel do.
	return ctx, &span{Span: s, ctx: ctx, cfg: t.cfg}
}

// span is a span whose RecordError follows ADR-014. ctx is the context Start
// returned: the record is emitted in it, so it carries the span's ids and
// whatever else the instrumentation's context holds. last is the error
// recorded last (pgx returns the same error from Rows.Err and Close). last
// has no lock: an instrumentation records on one span from one goroutine
// (XSAM records in the call that owns the span; database/sql serializes a
// Rows' Next and Close), as the SDK's RecordError contract assumes.
type span struct {
	trace.Span
	ctx  context.Context
	cfg  *config
	last error
}

// RecordError emits the record and adds the type-only exception event. A nil
// err, or the same error as the previous call, does nothing. The options'
// timestamp is kept; their attributes and a stack trace option are dropped
// (the detail goes to the record).
func (s *span) RecordError(err error, opts ...trace.EventOption) {
	if err == nil || (s.last != nil && sameError(s.last, err)) {
		return
	}
	s.last = err
	typ := ""
	if Emit != nil && s.recorded(err) {
		typ = s.cfg.emit(s.ctx, s.withMessage(err), s.recordAttributes(err))
	} else if TypeOf != nil {
		typ = TypeOf(err)
	}
	if typ == "" {
		typ = fmt.Sprintf("%T", err)
	}
	if !s.IsRecording() {
		return
	}
	// NewEventConfig sets the time to now when the options carry none.
	cfg := trace.NewEventConfig(opts...)
	s.AddEvent(eventName, trace.WithAttributes(attrExceptionKey.String(typ)), trace.WithTimestamp(cfg.Timestamp()))
}

func (s *span) recorded(err error) (yes bool) {
	if s.cfg.filter == nil {
		return true
	}
	defer func() {
		if recover() != nil {
			yes = true
		}
	}()
	return s.cfg.filter(s.ctx, err)
}

func (s *span) withMessage(err error) (out error) {
	if s.cfg.message == nil {
		return err
	}
	m := messageError{err: err, text: messageFailed}
	defer func() {
		if p := recover(); p != nil {
			contained("record-message", p)
		}
		out = m
	}()
	m.text = s.cfg.message(err)
	return m
}

// messageError is err with another text: its exception.type and the
// cancellation rule are still err's.
type messageError struct {
	err  error
	text string
}

func (m messageError) Error() string { return m.text }
func (m messageError) Unwrap() error { return m.err }
func (m messageError) ErrorType() string {
	if TypeOf != nil {
		return TypeOf(m.err)
	}
	return fmt.Sprintf("%T", m.err)
}

func (s *span) recordAttributes(err error) (attrs []attribute.KeyValue) {
	attrs = append(attrs, s.cfg.static...)
	if s.cfg.errAttrs == nil {
		return attrs
	}
	defer func() {
		if p := recover(); p != nil {
			attrs = append([]attribute.KeyValue(nil), s.cfg.static...)
			contained("record-attributes", p)
		}
	}()
	return append(attrs, s.cfg.errAttrs(err)...)
}

// sameError reports whether a and b are the same failure: equal values, or
// errors.Is in both directions. A panic (an uncomparable value, a broken Is
// method) counts as different.
func sameError(a, b error) (same bool) {
	defer func() {
		if recover() != nil {
			same = false
		}
	}()
	return a == b || (errors.Is(a, b) && errors.Is(b, a))
}
