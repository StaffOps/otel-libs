package otelrabbitmq

import (
	"sync"
	"sync/atomic"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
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
	gen   uint64
	reply chan string
}

type confirmTracker struct {
	key      any
	listener chan *amqp.Error
	reqs     chan classifyRequest
	done     chan struct{} // closed when the owner has exited

	mu      sync.Mutex
	gen     uint64
	open    map[*sendSpan]struct{}
	reasons map[uint64]string // the reason that ended each generation
	closed  bool
}

// trackerFor returns the running tracker of the channel key, starting one
// (and registering its close listener) when there is none.
func trackerFor(key any, notifyClose func(chan *amqp.Error) chan *amqp.Error) *confirmTracker {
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
}

func (t *confirmTracker) remove(s *sendSpan) {
	t.mu.Lock()
	delete(t.open, s)
	t.mu.Unlock()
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
		case r := <-t.reqs:
			open := t.drain()
			r.reply <- t.answer(r.gen)
			if !open {
				return
			}
		}
	}
}

// drain handles the notifications waiting in the listener; false when it was
// closed.
func (t *confirmTracker) drain() bool {
	for {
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
			delete(t.open, s)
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

// answer classifies a not-acked confirm of generation gen: the reason that
// ended the generation, else a broker nack.
func (t *confirmTracker) answer(gen uint64) string {
	t.mu.Lock()
	defer t.mu.Unlock()
	if r, ok := t.reasons[gen]; ok {
		return r
	}
	return errorTypeBrokerNack
}

// classify asks the owner (which first reads any waiting notification) for the
// error.type of a not-acked confirm of generation gen.
func (t *confirmTracker) classify(gen uint64) string {
	r := classifyRequest{gen: gen, reply: make(chan string, 1)}
	select {
	case t.reqs <- r:
		return <-r.reply
	case <-t.done:
		return t.answer(gen)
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
		if conf.Acked() {
			s.finish(nil, "")
			return
		}
		s.finish(nil, t.classify(s.gen))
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
