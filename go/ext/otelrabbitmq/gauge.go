package otelrabbitmq

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"sync/atomic"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
)

// DefaultQueueDepthTimeout bounds one collection of the queue-depth gauge (a
// chosen value, not measured; design MQ-D13).
const DefaultQueueDepthTimeout = 2 * time.Second

// QueueDepthOption configures RegisterQueueDepth.
type QueueDepthOption func(*gaugeConfig)

type gaugeConfig struct {
	timeout time.Duration
	err     error
}

// WithQueueDepthTimeout bounds each collection (default
// DefaultQueueDepthTimeout); d <= 0 makes RegisterQueueDepth fail.
func WithQueueDepthTimeout(d time.Duration) QueueDepthOption {
	return func(c *gaugeConfig) {
		if d <= 0 {
			c.err = fmt.Errorf("otelrabbitmq: WithQueueDepthTimeout: %v is not positive", d)
			return
		}
		c.timeout = d
	}
}

// Failure kinds of the gauge's diagnostics lines (design MQ-D13).
const (
	kindMissingQueue   = "missing queue"
	kindAccessRefused  = "access refused"
	kindTimeout        = "timeout"
	kindConnectionLost = "connection lost"
	kindReadFailed     = "read failed"
)

// gaugeChannel is the part of *amqp.Channel the gauge uses.
type gaugeChannel interface {
	QueueDeclarePassive(name string, durable, autoDelete, exclusive, noWait bool, args amqp.Table) (amqp.Queue, error)
	IsClosed() bool
	Close() error
	NotifyStateChange(c chan *amqp.StateChanged)
}

// gaugeConn is the part of *amqp.Connection the gauge uses.
type gaugeConn interface {
	channel() (gaugeChannel, error)
	IsClosed() bool
	IsRecoveryEnabled() bool
}

type amqpGaugeConn struct{ c *amqp.Connection }

func (a amqpGaugeConn) channel() (gaugeChannel, error) {
	ch, err := a.c.Channel()
	if err != nil {
		return nil, err
	}
	return ch, nil
}
func (a amqpGaugeConn) IsClosed() bool          { return a.c.IsClosed() }
func (a amqpGaugeConn) IsRecoveryEnabled() bool { return a.c.IsRecoveryEnabled() }

// QueueDepth is a registered queue-depth gauge.
type QueueDepth struct {
	reg  metric.Registration
	g    *depthGauge
	once sync.Once
}

// RegisterQueueDepth registers the observable gauge
// otelhelper.rabbitmq.queue.messages ({message}) with one point per queue
// (MQ14, design MQ-D13): the ready count that a passive queue declare reports,
// with otelhelper.rabbitmq.queue.name and otelhelper.rabbitmq.vhost.name (the
// receiver's rabbitmq.message.current{state="ready"}). Each collection reads
// the queues one after the other on a channel of its own on conn, bounded by
// WithQueueDepthTimeout. It never consumes, acknowledges, purges or declares a
// queue. A queue that is missing, refused, not read in time, or not read
// because the connection is down has no point in that collection, and one
// diagnostics line per queue and change of failure kind names it (plus one
// when it is read again).
//
// Without Config.Recovery a channel closed by a failure (a missing queue closes
// it, AMQP 404) is replaced: the next queue of the same collection is read on a
// new channel; a declare still pending at the deadline has its channel closed
// once that declare returns (no further declare is sent on it: RabbitMQ answers
// a method on a channel it has closed with a connection exception, 504), never
// reused. With Config.Recovery the gauge never closes its channel while
// the connection is registered for recovery (closing a channel while the
// connection is down would make every recovery attempt fail): a pending declare
// keeps the channel busy, and collections skip it until the reply or the
// connection loss ends the declare; a channel the broker closed is read again
// once the library has reopened it, so the queues after a missing or refused
// one are not read in that collection (a queue whose own read closed the
// channel is read last, until it is read again). Unregister stops the gauge
// and, without recovery, closes its channel; with recovery the channel closes
// with the connection.
func (i *Instrumentation) RegisterQueueDepth(conn *amqp.Connection, queues []string, opts ...QueueDepthOption) (*QueueDepth, error) {
	if conn == nil {
		return nil, errors.New("otelrabbitmq: RegisterQueueDepth: nil connection")
	}
	return i.registerQueueDepth(amqpGaugeConn{conn}, conn.Config.Vhost, queues, opts)
}

func (i *Instrumentation) registerQueueDepth(conn gaugeConn, vhost string, queues []string, opts []QueueDepthOption) (*QueueDepth, error) {
	cfg := gaugeConfig{timeout: DefaultQueueDepthTimeout}
	for _, o := range opts {
		if o != nil {
			o(&cfg)
		}
	}
	if cfg.err != nil {
		return nil, cfg.err
	}
	if len(queues) == 0 {
		return nil, errors.New("otelrabbitmq: RegisterQueueDepth: no queue")
	}
	for _, q := range queues {
		if q == "" {
			return nil, errors.New("otelrabbitmq: RegisterQueueDepth: empty queue name")
		}
	}
	inst, err := i.meter.Int64ObservableGauge(metricQueueMessages, metric.WithUnit("{message}"),
		metric.WithDescription("Messages ready in the queue, from a passive queue declare."))
	if err != nil {
		return nil, err
	}
	g := &depthGauge{
		conn:    conn,
		queues:  append([]string(nil), queues...),
		vhost:   vhost,
		timeout: cfg.timeout,
		kinds:   map[string]string{},
		closers: map[string]bool{},
	}
	reg, err := i.meter.RegisterCallback(func(ctx context.Context, o metric.Observer) error {
		for _, r := range g.collect() {
			o.ObserveInt64(inst, r.value, metric.WithAttributeSet(r.attrs))
		}
		return nil
	}, inst)
	if err != nil {
		return nil, err
	}
	return &QueueDepth{reg: reg, g: g}, nil
}

// Unregister removes the callback and stops the gauge; it waits at most the
// collection timeout for the gauge's own goroutines.
func (q *QueueDepth) Unregister() error {
	var err error
	q.once.Do(func() {
		err = q.reg.Unregister()
		q.g.stop()
	})
	return err
}

type depthPoint struct {
	value int64
	attrs attribute.Set
}

// gaugeHookBeforeClose, when set (tests only), runs before the gauge closes a
// channel.
var gaugeHookBeforeClose atomic.Pointer[func()]

// depthGauge is the state of one registration. mu serializes collections.
type depthGauge struct {
	conn    gaugeConn
	queues  []string
	vhost   string
	timeout time.Duration

	mu      sync.Mutex
	ch      gaugeChannel
	states  chan *amqp.StateChanged
	usable  bool              // the last known state of ch is open
	busy    chan struct{}     // closed when the reader goroutine abandoned at a deadline returns
	kinds   map[string]string // the last failure kind per queue, for the diagnostics lines only
	closers map[string]bool   // queues whose own read closed the channel (404, 403): read last
	stopped bool
	bg      sync.WaitGroup
}

type depthRead struct {
	queue string
	n     int
	err   error
}

// collect reads every queue once and returns the points.
func (g *depthGauge) collect() []depthPoint {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.stopped {
		return nil
	}
	deadline := time.Now().Add(g.timeout)
	var points []depthPoint
	pending := g.order()
	for len(pending) > 0 {
		ch, kind := g.ready()
		if ch == nil {
			g.failAll(pending, kind)
			return points
		}
		reads, timedOut := g.read(ch, pending, deadline)
		for _, r := range reads {
			if r.err == nil {
				delete(g.closers, r.queue)
				g.recovered(r.queue)
				points = append(points, depthPoint{value: int64(r.n), attrs: attribute.NewSet(
					keyGaugeQueueName.String(r.queue), keyGaugeVhostName.String(g.vhost))})
			} else {
				if closesChannel(r.err) {
					g.closers[r.queue] = true
				}
				g.fail(r.queue, failureKind(r.err))
			}
		}
		pending = pending[len(reads):]
		if timedOut {
			g.failAll(pending, kindTimeout)
			g.abandon(ch)
			return points
		}
		if last := len(reads) - 1; last >= 0 && reads[last].err != nil {
			if !g.afterError(ch, reads[last].err) {
				return points
			}
		}
	}
	return points
}

// order lists the queues whose own read closed the channel (a missing or
// refused queue) last, each group in registration order: with Config.Recovery
// such a read ends a collection (the channel stays closed until the library
// reopens it), so it must not hide the queues after it. The flag is set only
// by the queue's own 404 or 403 and cleared by its next successful read; a
// collection skipped as a whole (connection lost, timeout) does not change it.
func (g *depthGauge) order() []string {
	out := make([]string, 0, len(g.queues))
	for _, q := range g.queues {
		if !g.closers[q] {
			out = append(out, q)
		}
	}
	for _, q := range g.queues {
		if g.closers[q] {
			out = append(out, q)
		}
	}
	return out
}

// closesChannel reports a read error that closed the gauge's channel because
// of the queue itself: AMQP 404 (missing) or 403 (refused).
func closesChannel(err error) bool {
	var ae *amqp.Error
	return errors.As(err, &ae) && (ae.Code == amqp.NotFound || ae.Code == amqp.AccessRefused)
}

// ready returns the channel to read on, opening one when needed, or nil with
// the failure kind of the queues it cannot read.
func (g *depthGauge) ready() (gaugeChannel, string) {
	if g.busy != nil {
		select {
		case <-g.busy:
			g.busy = nil
		default:
			return nil, kindTimeout
		}
	}
	g.drainStates()
	if g.ch != nil && !g.conn.IsRecoveryEnabled() && g.ch.IsClosed() {
		g.forget()
	}
	if g.ch != nil {
		if g.conn.IsClosed() {
			// The connection's recovery reopens the channel: wait for a
			// change to StateOpen, never read during its handshake.
			g.usable = false
		}
		if !g.usable || g.ch.IsClosed() {
			return nil, kindConnectionLost
		}
		return g.ch, ""
	}
	if g.conn.IsClosed() {
		return nil, kindConnectionLost
	}
	ch, err := g.conn.channel()
	if err != nil {
		return nil, failureKind(err)
	}
	g.ch, g.usable = ch, true
	g.states = make(chan *amqp.StateChanged, 64)
	ch.NotifyStateChange(g.states)
	return ch, ""
}

// drainStates applies the channel's lifecycle changes seen since the last
// collection: open only after a change to StateOpen; a closed listener (the
// channel reached StateClosed) drops the channel.
func (g *depthGauge) drainStates() {
	for g.states != nil {
		select {
		case sc, ok := <-g.states:
			if !ok {
				g.ch, g.states, g.usable = nil, nil, false
				return
			}
			g.usable = sc.To == amqp.StateOpen
		default:
			return
		}
	}
}

// read reads pending on ch, one passive declare after the other, until the
// first failure or the deadline. It returns the reads in order and whether
// the deadline passed with a declare still pending.
func (g *depthGauge) read(ch gaugeChannel, pending []string, deadline time.Time) ([]depthRead, bool) {
	out := make(chan depthRead, len(pending))
	finished := make(chan struct{})
	// abandoned is set at the deadline, before the results are drained: on a
	// channel the gauge is about to close the reader sends at most the declare
	// already started, none after it.
	var abandoned atomic.Bool
	g.bg.Add(1)
	helperGoroutines.Add(1)
	go func() {
		defer helperGoroutines.Add(-1)
		defer g.bg.Done()
		defer close(finished)
		defer close(out)
		for i, q := range pending {
			if i > 0 && abandoned.Load() {
				return
			}
			n, err := passiveDeclare(ch, q)
			out <- depthRead{queue: q, n: n, err: err}
			if err != nil {
				return
			}
		}
	}()
	timer := time.NewTimer(time.Until(deadline))
	defer timer.Stop()
	var reads []depthRead
	for {
		select {
		case r, ok := <-out:
			if !ok {
				return reads, false
			}
			reads = append(reads, r)
		case <-timer.C:
			// Results already sent count; the declare still running is abandoned.
			abandoned.Store(true)
			for {
				select {
				case r, ok := <-out:
					if !ok {
						return reads, false
					}
					reads = append(reads, r)
					continue
				default:
				}
				break
			}
			g.busy = finished
			return reads, true
		}
	}
}

// passiveDeclare is one read, a panic in the client contained.
func passiveDeclare(ch gaugeChannel, queue string) (n int, err error) {
	defer func() {
		if r := recover(); r != nil {
			warnContained("queue-depth-read", r)
			n, err = 0, fmt.Errorf("otelrabbitmq: queue depth read panicked: %T", r)
		}
	}()
	q, err := ch.QueueDeclarePassive(queue, false, false, false, false, nil)
	return q.Messages, err
}

// abandon handles a declare still pending at the deadline. Without recovery
// its channel is closed and never reused. With recovery the channel is kept and
// stays busy until the declare returns (no other request is sent on it, so no
// late reply can be matched to one).
func (g *depthGauge) abandon(ch gaugeChannel) {
	if g.conn.IsRecoveryEnabled() {
		return
	}
	finished := g.busy
	g.busy = nil
	g.forget()
	g.closeInBackground(ch, finished)
}

// afterError handles a failed read; it returns whether the remaining queues
// of this collection can be read.
func (g *depthGauge) afterError(ch gaugeChannel, err error) bool {
	if g.conn.IsRecoveryEnabled() {
		// A channel exception closes the channel and the library reopens it
		// (or the connection and its channels): read again only after a
		// change to StateOpen, never during the library's reopen handshake.
		var ae *amqp.Error
		if ch.IsClosed() || errors.As(err, &ae) {
			g.usable = false
			return false
		}
		return true
	}
	if !ch.IsClosed() {
		return true
	}
	g.forget()
	return !g.conn.IsClosed()
}

// forget drops the current channel; its state listener is no longer read (the
// library closes it at StateClosed; its queue is bounded).
func (g *depthGauge) forget() {
	g.ch, g.states, g.usable = nil, nil, false
}

// closeInBackground closes ch on a goroutine of its own, after the reader
// goroutine abandoned on it has returned when after is set: a channel.close sent
// while that declare is pending is answered (close-ok after declare-ok), but a
// declare the reader sent after the channel.close would make the broker close
// the whole connection (504, CI flake of TestQueueDepthAgainstBroker).
func (g *depthGauge) closeInBackground(ch gaugeChannel, after <-chan struct{}) {
	g.bg.Add(1)
	helperGoroutines.Add(1)
	go func() {
		defer helperGoroutines.Add(-1)
		defer g.bg.Done()
		defer func() {
			if r := recover(); r != nil {
				warnContained("queue-depth-close", r)
			}
		}()
		if after != nil {
			<-after
		}
		if h := gaugeHookBeforeClose.Load(); h != nil {
			(*h)()
		}
		_ = ch.Close()
	}()
}

// stop ends the gauge: no more collections; without recovery the channel is
// closed. It waits for the gauge's goroutines at most the collection timeout.
func (g *depthGauge) stop() {
	g.mu.Lock()
	g.stopped = true
	if g.ch != nil && !g.conn.IsRecoveryEnabled() {
		g.closeInBackground(g.ch, nil)
	}
	// With recovery the channel stays open: empty its state listener now so
	// the library's later changes have the whole buffer (the listener cannot
	// be removed; it closes with the channel).
	for drained := g.states == nil; !drained; {
		select {
		case _, ok := <-g.states:
			drained = !ok
		default:
			drained = true
		}
	}
	g.forget()
	g.mu.Unlock()
	done := make(chan struct{})
	helperGoroutines.Add(1)
	go func() {
		defer helperGoroutines.Add(-1)
		g.bg.Wait()
		close(done)
	}()
	timer := time.NewTimer(g.timeout)
	defer timer.Stop()
	select {
	case <-done:
	case <-timer.C:
	}
}

// fail records a failure kind for queue: one line when the kind changes.
func (g *depthGauge) fail(queue, kind string) {
	if g.kinds[queue] == kind {
		return
	}
	g.kinds[queue] = kind
	diagLogger.Warn("otelrabbitmq: queue depth not read for queue "+queue+" ("+kind+"); no point until it is read again",
		"queue", queue, "reason", kind)
}

func (g *depthGauge) failAll(queues []string, kind string) {
	for _, q := range queues {
		g.fail(q, kind)
	}
}

// recovered writes one line when a queue that failed is read again.
func (g *depthGauge) recovered(queue string) {
	if g.kinds[queue] == "" {
		return
	}
	delete(g.kinds, queue)
	diagLogger.Info("otelrabbitmq: queue depth read again for queue "+queue, "queue", queue)
}

// failureKind is the diagnostics kind of a read or open error.
func failureKind(err error) string {
	var ae *amqp.Error
	if errors.As(err, &ae) {
		switch ae.Code {
		case amqp.NotFound:
			return kindMissingQueue
		case amqp.AccessRefused:
			return kindAccessRefused
		case amqp.ChannelError, amqp.FrameError, amqp.ConnectionForced:
			return kindConnectionLost
		}
	}
	if errors.Is(err, amqp.ErrClosed) {
		return kindConnectionLost
	}
	return kindReadFailed
}
