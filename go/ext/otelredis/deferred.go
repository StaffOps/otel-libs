package otelredis

// specs/semconv-v1.45 SV12 (task SM15, owner ruling Q15 of 2026-12-09): the
// spans of go-redis's own connection work — the dials ("connect") and the
// handshake of a new connection (HELLO, CLIENT) — that run inside a command of
// the application are exported only when that command fails. The spans belong
// to the command (its *call, in the context go-redis passes to the pool's dial):
// another goroutine's command never decides them. Connection work outside a
// command (the pool's background fill for MinIdleConns, a Pub/Sub connection)
// is exported at once, as before (review round 2, M1, M2).

import (
	"context"
	"sync"
	"time"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
)

// maxDeferred is the most connection spans one command keeps until it ends: a
// refused server is dialed five times per attempt. The oldest ended span leaves
// first; a span that has not ended is never dropped.
const maxDeferred = 16

// isConnectionWork reports whether redisotel's span name is go-redis's own
// connection work: a dial, or the handshake of a connection inside the command
// that needed it (isOwnWork without a cluster client's topology questions).
func (o *owner) isConnectionWork(ctx context.Context, name string) bool {
	return o.isOwnWork(ctx, name) && !(o.cluster && o.clusterCallOf(ctx) == nil && topology[name])
}

// deferredSpan stands for a connection span until its command ends: it records
// what redisotel does to it, with the time, and either starts the real span and
// replays it (the command failed) or forgets it.
type deferredSpan struct {
	noop.Span // SpanContext and TracerProvider of a span that records nothing

	mu      sync.Mutex
	start   func() trace.Span // starts the real span (the helper's wrapper over redisotel's tracer)
	parent  trace.SpanContext
	ops     []func(trace.Span)
	real    trace.Span
	done    bool // exported or dropped
	ended   bool
	started time.Time
}

// deferSpan starts a deferred span held by the command c: start creates the
// real span with the given start time when the span is exported.
func (c *call) deferSpan(ctx context.Context, start func(time.Time) trace.Span) trace.Span {
	d := &deferredSpan{parent: trace.SpanContextFromContext(ctx), started: time.Now()}
	d.start = func() trace.Span { return start(d.started) }
	c.mu.Lock()
	var dropped *deferredSpan
	if len(c.deferred) >= maxDeferred {
		for i, old := range c.deferred {
			if old.hasEnded() {
				dropped = old
				c.deferred = append(c.deferred[:i:i], c.deferred[i+1:]...)
				break
			}
		}
	}
	c.deferred = append(c.deferred, d)
	c.mu.Unlock()
	if dropped != nil {
		dropped.settle(false)
	}
	return d
}

// settleDeferred is called when the command c ends: its connection spans are
// exported when it failed, else dropped.
func (c *call) settleDeferred(failed bool) {
	c.mu.Lock()
	pending := c.deferred
	c.deferred = nil
	c.mu.Unlock()
	for _, d := range pending {
		d.settle(failed)
	}
}

func (d *deferredSpan) hasEnded() bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.ended
}

func (d *deferredSpan) settle(export bool) {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.done {
		return
	}
	d.done = true
	if export {
		d.real = d.start()
		for _, op := range d.ops {
			op(d.real)
		}
	}
	d.ops = nil
}

// do records op while pending, applies it to the real span once exported, and
// forgets it once dropped.
func (d *deferredSpan) do(op func(trace.Span)) {
	d.mu.Lock()
	defer d.mu.Unlock()
	switch {
	case !d.done:
		d.ops = append(d.ops, op)
	case d.real != nil:
		op(d.real)
	}
}

func (d *deferredSpan) SpanContext() trace.SpanContext {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.real != nil {
		return d.real.SpanContext()
	}
	return d.parent
}

func (d *deferredSpan) IsRecording() bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.real != nil {
		return d.real.IsRecording()
	}
	return !d.done && !d.ended
}

func (d *deferredSpan) End(opts ...trace.SpanEndOption) {
	d.mu.Lock()
	if d.ended {
		d.mu.Unlock()
		return
	}
	d.ended = true
	d.mu.Unlock()
	if end := trace.NewSpanEndConfig(opts...); end.Timestamp().IsZero() {
		opts = append(opts[:len(opts):len(opts)], trace.WithTimestamp(time.Now()))
	}
	d.do(func(s trace.Span) { s.End(opts...) })
}

func (d *deferredSpan) AddEvent(name string, opts ...trace.EventOption) {
	if event := trace.NewEventConfig(opts...); event.Timestamp().IsZero() {
		opts = append(opts[:len(opts):len(opts)], trace.WithTimestamp(time.Now()))
	}
	d.do(func(s trace.Span) { s.AddEvent(name, opts...) })
}

func (d *deferredSpan) AddLink(link trace.Link) { d.do(func(s trace.Span) { s.AddLink(link) }) }

func (d *deferredSpan) RecordError(err error, opts ...trace.EventOption) {
	if event := trace.NewEventConfig(opts...); event.Timestamp().IsZero() {
		opts = append(opts[:len(opts):len(opts)], trace.WithTimestamp(time.Now()))
	}
	d.do(func(s trace.Span) { s.RecordError(err, opts...) })
}

func (d *deferredSpan) SetStatus(code codes.Code, description string) {
	d.do(func(s trace.Span) { s.SetStatus(code, description) })
}

func (d *deferredSpan) SetName(name string) { d.do(func(s trace.Span) { s.SetName(name) }) }

func (d *deferredSpan) SetAttributes(kv ...attribute.KeyValue) {
	d.do(func(s trace.Span) { s.SetAttributes(kv...) })
}
