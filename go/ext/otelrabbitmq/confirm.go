package otelrabbitmq

import (
	"context"
	"sync"
	"sync/atomic"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
)

// The close-generation rule of design MQ-D24 "Go deferred confirms".
//
// amqp091 resolves every pending deferred confirmation as not acked when a
// channel closes (confirms.Close) and, with Config.Recovery, only when the
// library reopens the channel (confirms.reset), when the channel counts as open
// again; a ConnectionRecovery that gives up without cleanup never resolves
// them. A not-acked confirmation is therefore a broker nack only when no close
// came between the publish and the resolution. Each channel that publishes
// with deferred confirms gets one tracker: a NotifyClose listener with a
// buffer of 1 (the library sends without blocking and hands a notification
// to a background goroutine when the listener is not ready, channel.go
// shutdown), read by one owner goroutine that numbers the generations. A
// close ends every open span of the current generation with the close
// reason and starts the next generation. A watcher goroutine per publish ends
// its span on the confirm or on the confirm timeout; a not-acked confirm asks
// the owner, which reads any waiting close notification before it answers.
//
// Returns (design MQ-D11 "Corrected 2026-12-16 (owner ruling, MX22)"): the
// tracker also registers a NotifyReturn listener with a buffer of
// returnBuffer, which the owner always drains. amqp091 hands a basic.return
// to its listeners with a blocking send (up to 5 s per listener) on the
// connection's reader goroutine, before it reads the frame that follows, so a
// return reaches the listener before the ack of the same message resolves the
// deferred confirmation. The owner marks the open mandatory span whose span
// id is in the returned message's traceparent header; the ack of a mandatory
// publish asks the owner, which reads every waiting return before it answers,
// and a marked span ends ERROR with the reply code's name.

// returnBuffer is the capacity of the tracker's NotifyReturn listener.
const returnBuffer = 64

// helperGoroutines counts the goroutines this package runs (trackers,
// watchers, Consume forwarders, gauge readers), for the tests' "no goroutine
// left" checks.
var helperGoroutines atomic.Int64

// ownerHook, when set (tests only), runs at the top of every owner loop
// iteration: a test can hold the owner busy.
var ownerHook atomic.Pointer[func()]

var (
	trackersMu sync.Mutex
	trackers   = map[any]*confirmTracker{}
)

type classifyRequest struct {
	span  *sendSpan
	acked bool
	reply chan string
}

type confirmTracker struct {
	key      any
	listener chan *amqp.Error
	returns  chan amqp.Return // owned by the run goroutine once it started; nil when none
	reqs     chan classifyRequest
	done     chan struct{} // closed when the owner has exited

	mu       sync.Mutex
	gen      uint64
	open     map[*sendSpan]struct{}
	ids      map[trace.SpanID]*sendSpan // the open mandatory spans, by span id
	returned map[*sendSpan]string       // error.type of the open spans whose message came back
	reasons  map[uint64]string          // the reason that ended each generation
	closed   bool
}

// trackerFor returns the running tracker of the channel key, starting one
// (and registering its close and return listeners) when there is none.
func trackerFor(key any, notifyClose func(chan *amqp.Error) chan *amqp.Error, notifyReturn func(chan amqp.Return) chan amqp.Return) *confirmTracker {
	trackersMu.Lock()
	defer trackersMu.Unlock()
	if t := trackers[key]; t != nil && !t.isClosed() {
		return t
	}
	l := make(chan *amqp.Error, 1)
	if notifyClose != nil {
		l = notifyClose(l)
	}
	t := newConfirmTracker(key, l)
	if notifyReturn != nil {
		t.returns = notifyReturn(make(chan amqp.Return, returnBuffer))
	}
	trackers[key] = t
	helperGoroutines.Add(1)
	go t.run()
	return t
}

func newConfirmTracker(key any, listener chan *amqp.Error) *confirmTracker {
	return &confirmTracker{
		key:      key,
		listener: listener,
		reqs:     make(chan classifyRequest),
		done:     make(chan struct{}),
		open:     map[*sendSpan]struct{}{},
		ids:      map[trace.SpanID]*sendSpan{},
		returned: map[*sendSpan]string{},
		reasons:  map[uint64]string{},
	}
}

func (t *confirmTracker) isClosed() bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.closed
}

// add registers s in the current generation.
func (t *confirmTracker) add(s *sendSpan) {
	t.mu.Lock()
	defer t.mu.Unlock()
	s.gen = t.gen
	if t.closed {
		// The channel closed already: the publish fails, or the span ends with
		// the reason of its generation.
		return
	}
	t.open[s] = struct{}{}
	if s.mandatory && s.id.IsValid() {
		t.ids[s.id] = s
	}
}

func (t *confirmTracker) remove(s *sendSpan) {
	t.mu.Lock()
	t.forgetLocked(s)
	t.mu.Unlock()
}

// forgetLocked drops s from the tracker's maps; t.mu is held.
func (t *confirmTracker) forgetLocked(s *sendSpan) {
	delete(t.open, s)
	delete(t.returned, s)
	if t.ids[s.id] == s {
		delete(t.ids, s.id)
	}
}

// run is the owner goroutine.
func (t *confirmTracker) run() {
	defer helperGoroutines.Add(-1)
	defer t.forget()
	for {
		if h := ownerHook.Load(); h != nil {
			(*h)()
		}
		select {
		case e, ok := <-t.listener:
			if !t.notify(e, ok) {
				return
			}
		case r, ok := <-t.returns:
			t.onReturn(r, ok)
		case r := <-t.reqs:
			open := t.drain()
			r.reply <- t.answer(r.span, r.acked)
			if !open {
				return
			}
		}
	}
}

// drain handles the returns and the notifications waiting in the listeners;
// false when the close listener was closed. Returns are read first: a return
// always precedes the confirm of its message.
func (t *confirmTracker) drain() bool {
	for {
		select {
		case r, ok := <-t.returns:
			t.onReturn(r, ok)
			continue
		default:
		}
		select {
		case e, ok := <-t.listener:
			if !t.notify(e, ok) {
				return false
			}
		default:
			return true
		}
	}
}

// onReturn marks the open mandatory span whose span id is in the returned
// message's traceparent header (the helper injected it, MQ6) with the reply
// code's error.type. A return without that header, or of a message the helper
// did not send on this channel, is ignored. A closed listener is not read
// again. Run by the owner goroutine only.
func (t *confirmTracker) onReturn(r amqp.Return, ok bool) {
	if !ok {
		t.returns = nil
		return
	}
	sc := returnedSpanContext(r.Headers)
	if !sc.IsValid() {
		return
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	if s := t.ids[sc.SpanID()]; s != nil && s.traceID == sc.TraceID() {
		t.returned[s] = returnErrorType(r.ReplyCode)
	}
}

// returnedSpanContext is the span context in the W3C traceparent header of a
// returned message, whatever the global propagator is; invalid when absent.
func returnedSpanContext(headers amqp.Table) trace.SpanContext {
	if headers == nil {
		return trace.SpanContext{}
	}
	ctx := propagation.TraceContext{}.Extract(context.Background(), tableCarrier(headers))
	return trace.SpanContextFromContext(ctx)
}

// returnErrorType is error.type of a returned mandatory message: the AMQP name
// of its reply code (312 no-route, 313 no-consumers), else _OTHER.
func returnErrorType(code uint16) string {
	if name := amqpReplyNames[int(code)]; name != "" {
		return name
	}
	return errorTypeOther
}

// notify handles one listener event: a close (e set) ends the current
// generation with e's reason; the listener closed without an error (the
// application closed the channel or its connection) ends it with
// channel-error and stops the tracker. It returns false when the tracker
// stopped.
func (t *confirmTracker) notify(e *amqp.Error, ok bool) bool {
	if ok && e == nil {
		return true
	}
	reason := errorTypeChannelError
	if ok {
		reason = closeReason(e)
	}
	t.mu.Lock()
	var ended []*sendSpan
	for s := range t.open {
		if s.gen == t.gen {
			ended = append(ended, s)
			t.forgetLocked(s)
		}
	}
	t.reasons[t.gen] = reason
	if ok {
		t.gen++
	} else {
		t.closed = true
		close(t.done)
	}
	t.mu.Unlock()
	for _, s := range ended {
		s.finish(nil, reason)
	}
	return ok
}

// closeReason is error.type of a confirm lost to the close e: the AMQP name of
// its code, else _OTHER.
func closeReason(e *amqp.Error) string {
	if name := amqpErrorType(e); name != "" {
		return name
	}
	return errorTypeOther
}

// answer classifies the resolved confirm of s. Not acked: the reason that
// ended its generation, else the reply code of a return of its message, else
// a broker nack. Acked: the reply code of a return of its message, else ""
// (success).
func (t *confirmTracker) answer(s *sendSpan, acked bool) string {
	t.mu.Lock()
	defer t.mu.Unlock()
	if !acked {
		if r, ok := t.reasons[s.gen]; ok {
			return r
		}
	}
	if r, ok := t.returned[s]; ok {
		return r
	}
	if acked {
		return ""
	}
	return errorTypeBrokerNack
}

// classify asks the owner (which first reads any waiting return and close
// notification) for the error.type of the resolved confirm of s.
func (t *confirmTracker) classify(s *sendSpan, acked bool) string {
	r := classifyRequest{span: s, acked: acked, reply: make(chan string, 1)}
	select {
	case t.reqs <- r:
		return <-r.reply
	case <-t.done:
		return t.answer(s, acked)
	}
}

// watch ends s on its confirm, or on the timeout, unless a close ended it
// first. Started with helperGoroutines already counted.
func (t *confirmTracker) watch(s *sendSpan, conf confirmation, timeout time.Duration) {
	defer helperGoroutines.Add(-1)
	defer t.remove(s)
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case <-conf.Done():
		acked := conf.Acked()
		if acked && !s.mandatory {
			s.finish(nil, "")
			return
		}
		s.finish(nil, t.classify(s, acked))
	case <-timer.C:
		s.finish(nil, errorTypeConfirmTimeout)
	case <-s.ended:
	}
}

// forget removes the tracker from the registry when it stops.
func (t *confirmTracker) forget() {
	trackersMu.Lock()
	if trackers[t.key] == t {
		delete(trackers, t.key)
	}
	trackersMu.Unlock()
}
