package otelmongo

import (
	"context"
	"fmt"
	"net"
	"strconv"
	"strings"
	"sync"
	"time"

	"go.mongodb.org/mongo-driver/v2/bson"
	"go.mongodb.org/mongo-driver/v2/event"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"
)

// The command monitor (design MG-D2, MG-D3). A wrapper call puts its state
// under the private key opKey in the context it gives the driver; the driver
// passes that context to the monitor. The monitor writes only onto that
// state's spans: a command outside any helper call (Unwrap(), a library that
// takes driver types) touches no span. killCursors and endSessions are
// cleanup: ignored everywhere.

type opKey struct{}

// monitorState is what a wrapper call puts under opKey: an *operation (one
// span for the whole call) or an *iteration (spans created from the commands,
// for cursors, change streams and transactions).
type monitorState interface {
	started(ctx context.Context, e *event.CommandStartedEvent)
	succeeded(ctx context.Context, e *event.CommandSucceededEvent)
	failed(ctx context.Context, e *event.CommandFailedEvent)
}

func withState(ctx context.Context, st monitorState) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	return context.WithValue(ctx, opKey{}, st)
}

// stateFor is the state of the call that sent the command, nil for a cleanup
// command or a command outside every helper call.
func stateFor(ctx context.Context, command string) monitorState {
	if ctx == nil || command == "killCursors" || command == "endSessions" {
		return nil
	}
	st, _ := ctx.Value(opKey{}).(monitorState)
	return st
}

// newMonitor is the helper's command monitor, chained in front of next (the
// application's monitor, which still gets every event).
func newMonitor(next *event.CommandMonitor) *event.CommandMonitor {
	return &event.CommandMonitor{
		Started: func(ctx context.Context, e *event.CommandStartedEvent) {
			if e != nil {
				guarded("monitor-started", func() {
					if st := stateFor(ctx, e.CommandName); st != nil {
						st.started(ctx, e)
					}
				})
			}
			if next != nil && next.Started != nil {
				next.Started(ctx, e)
			}
		},
		Succeeded: func(ctx context.Context, e *event.CommandSucceededEvent) {
			if e != nil {
				guarded("monitor-succeeded", func() {
					if st := stateFor(ctx, e.CommandName); st != nil {
						st.succeeded(ctx, e)
					}
				})
			}
			if next != nil && next.Succeeded != nil {
				next.Succeeded(ctx, e)
			}
		},
		Failed: func(ctx context.Context, e *event.CommandFailedEvent) {
			if e != nil {
				guarded("monitor-failed", func() {
					if st := stateFor(ctx, e.CommandName); st != nil {
						st.failed(ctx, e)
					}
				})
			}
			if next != nil && next.Failed != nil {
				next.Failed(ctx, e)
			}
		},
	}
}

// guarded runs f and contains a panic: the helper's telemetry must never
// break the application's command.
func guarded(site string, f func()) {
	defer func() {
		if p := recover(); p != nil {
			warnContained(site, p)
		}
	}()
	f()
}

// peerOf reads network.peer.address / network.peer.port from a driver
// connection id ("host:port[-n]").
func peerOf(connectionID string) []attribute.KeyValue {
	addr, _, _ := strings.Cut(connectionID, "[-")
	host, port, err := net.SplitHostPort(addr)
	if err != nil || host == "" {
		return nil
	}
	p, err := strconv.Atoi(port)
	if err != nil {
		return []attribute.KeyValue{keyNetworkPeerAddress.String(host)}
	}
	return []attribute.KeyValue{keyNetworkPeerAddress.String(host), keyNetworkPeerPort.Int(p)}
}

// txnNumber reads the txnNumber of a command document.
func txnNumber(cmd bson.Raw) (int64, bool) {
	if len(cmd) == 0 {
		return 0, false
	}
	v, err := cmd.LookupErr("txnNumber")
	if err != nil {
		return 0, false
	}
	return v.AsInt64OK()
}

// int64Field reads an integer field of a document (a cursor id).
func int64Field(doc bson.Raw, key ...string) int64 {
	if len(doc) == 0 {
		return 0
	}
	v, err := doc.LookupErr(key...)
	if err != nil {
		return 0
	}
	n, _ := v.AsInt64OK()
	return n
}

// attempt is a failed command, kept until the next command tells whether it
// was retried.
type attempt struct {
	command string
	txn     int64
	hasTxn  bool
	err     error
	peer    []attribute.KeyValue
	at      time.Time
}

func newAttempt(e *event.CommandFailedEvent, txn int64, hasTxn bool) *attempt {
	return &attempt{command: e.CommandName, txn: txn, hasTxn: hasTxn, err: e.Failure, peer: peerOf(e.ConnectionID), at: time.Now()}
}

// retriedBy reports whether the command started next repeats this attempt:
// the same command name, and in a bulk also the same txnNumber, both present
// (two absent numbers are not equal; design MG-D2 r4.4).
func (a *attempt) retriedBy(command string, txn int64, hasTxn, bulk bool) bool {
	if command != a.command {
		return false
	}
	return !bulk || (hasTxn && a.hasTxn && txn == a.txn)
}

// eventAttributes are the attributes of the attempt event: error.type,
// db.response.status_code when the server sent a code, the attempt's
// network.peer.*; never a message or a stack (ADR-014).
func (a *attempt) eventAttributes() []attribute.KeyValue {
	attrs := failureAttributes(a.err)
	return append(attrs, a.peer...)
}

// ── operation: one span for the whole call ───────────────────────────────

// operation is the state of a wrapper call that owns one operation span.
type operation struct {
	t     *telemetry
	ctx   context.Context // the span's context (Start's), without opKey
	span  trace.Span
	start time.Time

	mu      sync.Mutex
	spec    opSpec
	ended   bool
	named   bool // fromCommand: the first command named the span
	pending *attempt
	lastTxn int64
	lastHas bool
}

// startOp starts the operation span of spec under ctx's span and returns the
// context for the driver (with the state under opKey).
func (t *telemetry) startOp(ctx context.Context, spec opSpec) (context.Context, *operation) {
	if ctx == nil {
		ctx = context.Background()
	}
	start := time.Now()
	spanCtx, span := t.startSpan(ctx, spec, start)
	op := &operation{t: t, ctx: spanCtx, span: span, start: start, spec: spec}
	return withState(spanCtx, op), op
}

func (o *operation) started(_ context.Context, e *event.CommandStartedEvent) {
	txn, has := txnNumber(e.Command)
	o.mu.Lock()
	defer o.mu.Unlock()
	if o.ended {
		return
	}
	if o.spec.fromCommand && !o.named && e.CommandName != "" {
		o.named = true
		o.spec.name = e.CommandName
		o.span.SetName(o.t.spanName(o.spec))
		o.span.SetAttributes(keyDBOperation.String(o.spec.name))
	}
	if p := o.pending; p != nil && p.retriedBy(e.CommandName, txn, has, o.spec.bulk) {
		o.span.AddEvent(attemptEventName, trace.WithAttributes(p.eventAttributes()...))
	}
	o.pending = nil
	o.lastTxn, o.lastHas = txn, has
	if peer := peerOf(e.ConnectionID); peer != nil {
		o.span.SetAttributes(peer...)
	}
}

func (o *operation) succeeded(_ context.Context, _ *event.CommandSucceededEvent) {
	o.mu.Lock()
	defer o.mu.Unlock()
	o.pending = nil
}

func (o *operation) failed(_ context.Context, e *event.CommandFailedEvent) {
	o.mu.Lock()
	defer o.mu.Unlock()
	if !o.ended {
		o.pending = newAttempt(e, o.lastTxn, o.lastHas)
	}
}

// setCursorID adds db.mongodb.cursor_id (non-zero only, design MG-D2).
func (o *operation) setCursorID(id int64) {
	if id != 0 {
		o.span.SetAttributes(keyCursorID.Int64(id))
	}
}

func (o *operation) spanContext() trace.SpanContext { return o.span.SpanContext() }

// driverPanic is the failure a span ends with when the driver call panics;
// the panic goes on to the caller. Its text names the type only.
type driverPanic struct{ value any }

func (p driverPanic) Error() string {
	return fmt.Sprintf("otelmongo: the driver call panicked (%T)", p.value)
}

// endOnPanic, deferred around the driver call, ends the span and records the
// point when the call panics, then panics again with the same value.
func (o *operation) endOnPanic() {
	if p := recover(); p != nil {
		o.end(driverPanic{value: p})
		panic(p)
	}
}

// finishOnPanic is endOnPanic for an iteration.
func (it *iteration) finishOnPanic(ctx context.Context, fallback string) {
	if p := recover(); p != nil {
		it.finish(ctx, driverPanic{value: p}, true, fallback)
		panic(p)
	}
}

// end ends the operation with the error the call returns to the caller.
func (o *operation) end(err error) {
	o.mu.Lock()
	if o.ended {
		o.mu.Unlock()
		return
	}
	o.ended = true
	spec := o.spec
	o.mu.Unlock()
	o.t.finish(o.ctx, o.span, spec, o.start, time.Now(), err)
}

// ── iteration: spans created from the commands ───────────────────────────

// iterKind tells which commands an iteration turns into spans.
type iterKind int

const (
	iterCursor iterKind = iota // getMore
	iterStream                 // getMore, and aggregate (a change-stream resume)
	iterTxn                    // commitTransaction, abortTransaction
)

// linkTarget is the span a cursor's getMore spans link to: the span that
// created the cursor, or the last resume aggregate of a change stream.
type linkTarget struct {
	mu sync.Mutex
	sc trace.SpanContext
}

func newLinkTarget(sc trace.SpanContext) *linkTarget { return &linkTarget{sc: sc} }

func (l *linkTarget) get() trace.SpanContext {
	if l == nil {
		return trace.SpanContext{}
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.sc
}

func (l *linkTarget) set(sc trace.SpanContext) {
	if l == nil {
		return
	}
	l.mu.Lock()
	l.sc = sc
	l.mu.Unlock()
}

// iteration is the state of a call whose spans the command monitor creates
// (design MG-D3): Cursor and ChangeStream iteration, transaction commit and
// abort. A command started is a span, backdated to the start of the call or
// to the end of the previous command of the call, so the checkout time is
// inside it; no command, no span.
type iteration struct {
	t        *telemetry
	kind     iterKind
	template opSpec // db.namespace and db.collection.name of the spans
	single   bool   // Cursor.All: one span for every getMore of the call
	backdate bool   // false inside WithTransaction: a commit starts when sent
	link     *linkTarget

	mu      sync.Mutex
	mark    time.Time
	cur     *monitorSpan
	created int
	done    bool
}

// monitorSpan is a span the monitor created and has not ended yet.
type monitorSpan struct {
	ctx      context.Context
	span     trace.Span
	spec     opSpec
	start    time.Time
	cursorID int64 // a getMore's cursor id: a retry repeats it (design MG-D3)
	pending  *attempt
}

func (t *telemetry) newIteration(kind iterKind, template opSpec, link *linkTarget) *iteration {
	return &iteration{t: t, kind: kind, template: template, link: link, backdate: true, mark: time.Now()}
}

func (it *iteration) allowed(command string) bool {
	switch it.kind {
	case iterCursor:
		return command == "getMore"
	case iterStream:
		return command == "getMore" || command == "aggregate"
	}
	return command == "commitTransaction" || command == "abortTransaction"
}

func (it *iteration) started(ctx context.Context, e *event.CommandStartedEvent) {
	if !it.allowed(e.CommandName) {
		return
	}
	now := time.Now()
	it.mu.Lock()
	defer it.mu.Unlock()
	if it.done {
		return
	}
	if c := it.cur; c != nil {
		switch {
		case c.pending != nil && e.CommandName == c.spec.name &&
			(e.CommandName != "getMore" || int64Field(e.Command, "getMore") == c.cursorID):
			// The same command again (a getMore on the same cursor): a retry
			// of the failed attempt.
			c.span.AddEvent(attemptEventName, trace.WithAttributes(c.pending.eventAttributes()...))
			c.pending = nil
			if peer := peerOf(e.ConnectionID); peer != nil {
				c.span.SetAttributes(peer...)
			}
			return
		case c.pending != nil:
			// Another command after a failure: a change-stream resume
			// (aggregate after getMore) or the driver's next step. The failed
			// span ends with its error, at its failure time. An abort error is
			// swallowed by every driver: not a failure (MG4).
			it.endSpan(c, it.pendingError(c), c.pending.at)
		case it.single:
			if peer := peerOf(e.ConnectionID); peer != nil {
				c.span.SetAttributes(peer...)
			}
			return
		default:
			it.endSpan(c, nil, now)
		}
		it.cur = nil
	}
	start := now
	if it.backdate && !it.mark.IsZero() && it.mark.Before(now) {
		start = it.mark
	}
	spec := it.template
	spec.name = e.CommandName
	var links []trace.Link
	if e.CommandName == "getMore" {
		if sc := it.link.get(); sc.IsValid() {
			links = append(links, trace.Link{SpanContext: sc})
		}
	}
	spanCtx, span := it.t.startSpan(ctx, spec, start, links...)
	var cursorID int64
	if e.CommandName == "getMore" {
		if cursorID = int64Field(e.Command, "getMore"); cursorID != 0 {
			span.SetAttributes(keyCursorID.Int64(cursorID))
		}
	}
	if peer := peerOf(e.ConnectionID); peer != nil {
		span.SetAttributes(peer...)
	}
	it.cur = &monitorSpan{ctx: spanCtx, span: span, spec: spec, start: start, cursorID: cursorID}
	it.created++
}

func (it *iteration) succeeded(_ context.Context, e *event.CommandSucceededEvent) {
	if !it.allowed(e.CommandName) {
		return
	}
	now := time.Now()
	it.mu.Lock()
	defer it.mu.Unlock()
	c := it.cur
	if c == nil || it.done {
		return
	}
	c.pending = nil
	it.mark = now
	if it.single {
		return
	}
	if e.CommandName == "aggregate" {
		// A resumed change stream: its later getMore spans link here.
		if id := int64Field(e.Reply, "cursor", "id"); id != 0 {
			c.span.SetAttributes(keyCursorID.Int64(id))
		}
		it.link.set(c.span.SpanContext())
	}
	it.endSpan(c, nil, now)
	it.cur = nil
}

func (it *iteration) failed(_ context.Context, e *event.CommandFailedEvent) {
	if !it.allowed(e.CommandName) {
		return
	}
	it.mu.Lock()
	defer it.mu.Unlock()
	c := it.cur
	if c == nil || it.done {
		return
	}
	// A cursor command is retried with the same name; no txnNumber rule.
	c.pending = newAttempt(e, 0, false)
	it.mark = c.pending.at
}

// pendingError is the error a span that failed and was not retried ends
// with: none for abortTransaction, whose errors the drivers swallow.
func (it *iteration) pendingError(c *monitorSpan) error {
	if c.pending == nil || c.spec.name == "abortTransaction" {
		return nil
	}
	return c.pending.err
}

// endSpan ends c with err at end; the caller holds it.mu.
func (it *iteration) endSpan(c *monitorSpan, err error, end time.Time) {
	it.t.finish(c.ctx, c.span, c.spec, c.start, end, err)
}

// finish ends the call: the open span ends with the error the call returns.
// A call that needed a command (needed) and failed without sending one
// (checkout failure, expired context) gets one span with that error, named
// after fallback, so the failure is not lost.
func (it *iteration) finish(ctx context.Context, err error, needed bool, fallback string) {
	now := time.Now()
	it.mu.Lock()
	defer it.mu.Unlock()
	if it.done {
		return
	}
	it.done = true
	if c := it.cur; c != nil {
		it.cur = nil
		if c.spec.name == "abortTransaction" {
			// The drivers swallow abort errors: an error here is another
			// (WithTransaction's callback), not the abort's (MG-D2, MG4).
			err = nil
		}
		it.endSpan(c, err, now)
		return
	}
	// A call that sent no command gets a span only for a failure: a deadline
	// or a checkout error, not the caller's cancellation (design MG-D3 note
	// of 2026-12-10).
	if it.created == 0 && needed && classify(err) == outcomeFailure {
		if ctx == nil {
			ctx = context.Background()
		}
		spec := it.template
		spec.name = fallback
		start := it.mark
		if start.IsZero() || start.After(now) {
			start = now
		}
		spanCtx, span := it.t.startSpan(ctx, spec, start)
		it.t.finish(spanCtx, span, spec, start, now, err)
	}
}
