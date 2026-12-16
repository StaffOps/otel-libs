package otelrabbitmq

import (
	"errors"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// fakeGaugeConn and fakeGaugeChan stand for the application's connection and
// the gauge's channels (MQ14, design MQ-D13; the real broker runs in
// integration_test.go).
type fakeGaugeConn struct {
	mu       sync.Mutex
	queues   map[string]int
	closed   atomic.Bool
	recovery bool
	openErr  error
	hang     chan struct{} // non-nil: declares wait for it (or the channel's close)
	channels []*fakeGaugeChan
}

func (c *fakeGaugeConn) channel() (gaugeChannel, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.openErr != nil {
		return nil, c.openErr
	}
	ch := &fakeGaugeChan{conn: c, closing: make(chan struct{})}
	c.channels = append(c.channels, ch)
	return ch, nil
}
func (c *fakeGaugeConn) IsClosed() bool          { return c.closed.Load() }
func (c *fakeGaugeConn) IsRecoveryEnabled() bool { return c.recovery }

func (c *fakeGaugeConn) opened() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return len(c.channels)
}

func (c *fakeGaugeConn) closeCalls() int64 {
	c.mu.Lock()
	defer c.mu.Unlock()
	n := int64(0)
	for _, ch := range c.channels {
		n += ch.closeCalls.Load()
	}
	return n
}

func (c *fakeGaugeConn) setHang(h chan struct{}) {
	c.mu.Lock()
	c.hang = h
	c.mu.Unlock()
}

func (c *fakeGaugeConn) setQueue(name string, n int) {
	c.mu.Lock()
	c.queues[name] = n
	c.mu.Unlock()
}

type fakeGaugeChan struct {
	conn       *fakeGaugeConn
	closed     atomic.Bool
	closeCalls atomic.Int64
	declares   atomic.Int64
	// declareAfterClose counts declares started after Close was called: a real
	// broker answers one with a connection exception (504).
	declareAfterClose atomic.Int64
	closing           chan struct{}
	closeOnce         sync.Once
	states            chan *amqp.StateChanged
}

func (ch *fakeGaugeChan) QueueDeclarePassive(name string, _, _, _, _ bool, _ amqp.Table) (amqp.Queue, error) {
	ch.declares.Add(1)
	if ch.closeCalls.Load() > 0 {
		ch.declareAfterClose.Add(1)
	}
	if name == "panic" {
		panic("client bug")
	}
	ch.conn.mu.Lock()
	hang := ch.conn.hang
	ch.conn.mu.Unlock()
	if hang != nil {
		select {
		case <-hang:
		case <-ch.closing:
			return amqp.Queue{}, amqp.ErrClosed
		}
	}
	if ch.closed.Load() {
		return amqp.Queue{}, amqp.ErrClosed
	}
	ch.conn.mu.Lock()
	n, ok := ch.conn.queues[name]
	ch.conn.mu.Unlock()
	if !ok {
		ch.closed.Store(true)
		return amqp.Queue{}, &amqp.Error{Code: amqp.NotFound, Reason: "NOT_FOUND - no queue '" + name + "'"}
	}
	return amqp.Queue{Name: name, Messages: n}, nil
}
func (ch *fakeGaugeChan) IsClosed() bool { return ch.closed.Load() }
func (ch *fakeGaugeChan) Close() error {
	ch.closeCalls.Add(1)
	ch.closed.Store(true)
	ch.closeOnce.Do(func() { close(ch.closing) })
	return nil
}
func (ch *fakeGaugeChan) NotifyStateChange(c chan *amqp.StateChanged) { ch.states = c }

// reopen is the library reopening the channel under Config.Recovery.
func (ch *fakeGaugeChan) reopen() {
	ch.closed.Store(false)
	ch.states <- &amqp.StateChanged{From: amqp.StateOpen, To: amqp.StateReconnecting}
	ch.states <- &amqp.StateChanged{From: amqp.StateReconnecting, To: amqp.StateOpen}
}

// gaugePoints collects once and returns the queue -> value points.
func gaugePoints(t *testing.T, p *testProviders) map[string]int64 {
	t.Helper()
	out := map[string]int64{}
	m, ok := p.metrics(t)[metricQueueMessages]
	if !ok {
		return out
	}
	if m.Unit != "{message}" {
		t.Errorf("unit = %q", m.Unit)
	}
	for _, dp := range m.Data.(metricdata.Gauge[int64]).DataPoints {
		a := setAttrs(dp.Attributes)
		if a["otelhelper.rabbitmq.vhost.name"] != "vh" {
			t.Errorf("vhost = %v", a["otelhelper.rabbitmq.vhost.name"])
		}
		out[a["otelhelper.rabbitmq.queue.name"].(string)] = dp.Value
	}
	return out
}

func newGauge(t *testing.T, conn *fakeGaugeConn, queues []string, opts ...QueueDepthOption) (*testProviders, *QueueDepth) {
	t.Helper()
	p := newTestProviders(t, sdktrace.AlwaysSample())
	q, err := p.inst(t).registerQueueDepth(conn, "vh", queues, opts)
	if err != nil {
		t.Fatal(err)
	}
	return p, q
}

func TestQueueDepthReadsAndUnregisters(t *testing.T) {
	base := helperGoroutines.Load()
	diag := captureDiag(t)
	conn := &fakeGaugeConn{queues: map[string]int{"a": 3, "b": 5}}
	p, q := newGauge(t, conn, []string{"a", "b"})
	if got := gaugePoints(t, p); got["a"] != 3 || got["b"] != 5 || len(got) != 2 {
		t.Errorf("points = %v", got)
	}
	if err := q.Unregister(); err != nil {
		t.Fatal(err)
	}
	_ = q.Unregister()
	if len(gaugePoints(t, p)) != 0 {
		t.Error("points after Unregister")
	}
	if conn.closeCalls() != 1 || conn.opened() != 1 {
		t.Errorf("close calls = %d, channels = %d", conn.closeCalls(), conn.opened())
	}
	if diag.String() != "" {
		t.Errorf("diagnostics = %q", diag.String())
	}
	if q.g.collect() != nil {
		t.Error("a stopped gauge collected")
	}
	goroutinesSettle(t, base)
}

func TestQueueDepthOptions(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	conn := &fakeGaugeConn{queues: map[string]int{}}
	for name, c := range map[string]struct {
		queues []string
		opts   []QueueDepthOption
	}{
		"timeout": {[]string{"a"}, []QueueDepthOption{WithQueueDepthTimeout(0)}},
		"none":    {nil, nil},
		"empty":   {[]string{"a", ""}, nil},
	} {
		if _, err := i.registerQueueDepth(conn, "vh", c.queues, c.opts); err == nil {
			t.Errorf("%s: no error", name)
		}
	}
	if q, err := i.registerQueueDepth(conn, "vh", []string{"a"}, []QueueDepthOption{nil, WithQueueDepthTimeout(time.Second)}); err != nil || q.g.timeout != time.Second {
		t.Errorf("timeout option: %v", err)
	} else {
		_ = q.Unregister()
	}
}

// Without recovery a missing queue's 404 replaces the channel within the
// collection; one line per change of kind; a line when it is read again.
func TestQueueDepthMissingQueueWithoutRecovery(t *testing.T) {
	diag := captureDiag(t)
	conn := &fakeGaugeConn{queues: map[string]int{"a": 1}}
	p, q := newGauge(t, conn, []string{"gone", "a"})
	defer func() { _ = q.Unregister() }()
	if got := gaugePoints(t, p); got["a"] != 1 || len(got) != 1 {
		t.Errorf("points = %v", got)
	}
	if got := gaugePoints(t, p); got["a"] != 1 || len(got) != 1 {
		t.Errorf("second points = %v", got)
	}
	text := diag.String()
	if countLines(text, "gone") != 1 || !strings.Contains(text, "missing queue") {
		t.Errorf("diagnostics = %q", text)
	}
	conn.setQueue("gone", 4)
	if got := gaugePoints(t, p); got["gone"] != 4 || got["a"] != 1 {
		t.Errorf("points after the queue appeared = %v", got)
	}
	if !strings.Contains(diag.String(), "read again for queue gone") {
		t.Errorf("no recovery line: %q", diag.String())
	}
	if conn.closeCalls() != 0 {
		t.Errorf("a channel the broker closed was closed again (%d)", conn.closeCalls())
	}
}

// With recovery the gauge never closes its channel: a 404 waits for the
// library's reopen (StateOpen), and failing queues are read last.
func TestQueueDepthMissingQueueWithRecovery(t *testing.T) {
	base := helperGoroutines.Load()
	captureDiag(t)
	conn := &fakeGaugeConn{queues: map[string]int{"a": 2}, recovery: true}
	p, q := newGauge(t, conn, []string{"gone", "a"})
	if got := gaugePoints(t, p); len(got) != 0 {
		t.Errorf("first points = %v (the 404 ends the collection)", got)
	}
	if got := gaugePoints(t, p); len(got) != 0 {
		t.Errorf("points before the reopen = %v", got)
	}
	ch := conn.channels[0]
	ch.reopen()
	if got := gaugePoints(t, p); got["a"] != 2 || len(got) != 1 {
		t.Errorf("points after the reopen = %v (a read before gone)", got)
	}
	ch.reopen()
	conn.closed.Store(true)
	if got := gaugePoints(t, p); len(got) != 0 {
		t.Errorf("points with the connection down = %v", got)
	}
	// After the outage (every queue failed as "connection lost") the missing
	// queue is still read last: it must not hide a (review B1).
	conn.closed.Store(false)
	ch.reopen()
	if got := gaugePoints(t, p); got["a"] != 2 || len(got) != 1 {
		t.Errorf("points after the outage = %v", got)
	}
	_ = q.Unregister()
	if conn.closeCalls() != 0 || conn.opened() != 1 {
		t.Errorf("close calls = %d, channels = %d; want 0 and 1", conn.closeCalls(), conn.opened())
	}
	goroutinesSettle(t, base)
}

// Without recovery a declare pending at the deadline has its channel closed
// once it returns, and no further declare is sent on that channel (RabbitMQ
// would answer it with a connection exception, 504); the next collection
// reads on a new channel.
func TestQueueDepthTimeoutWithoutRecovery(t *testing.T) {
	base := helperGoroutines.Load()
	diag := captureDiag(t)
	var hooked atomic.Int64
	hook := func() { hooked.Add(1) }
	gaugeHookBeforeClose.Store(&hook)
	t.Cleanup(func() { gaugeHookBeforeClose.Store(nil) })
	conn := &fakeGaugeConn{queues: map[string]int{"a": 1, "b": 2}, hang: make(chan struct{})}
	p, q := newGauge(t, conn, []string{"a", "b"}, WithQueueDepthTimeout(50*time.Millisecond))
	if got := gaugePoints(t, p); len(got) != 0 {
		t.Errorf("points = %v", got)
	}
	if countLines(diag.String(), "(timeout)") != 2 {
		t.Errorf("diagnostics = %q", diag.String())
	}
	// A real broker answers the pending declare before the channel's close-ok,
	// so Close must wait for the abandoned reader (the fake's Close would end
	// the declare at once): no Close while the declare is pending.
	time.Sleep(100 * time.Millisecond)
	if n := conn.channels[0].closeCalls.Load(); n != 0 {
		t.Fatalf("the channel was closed while its declare was pending (%d)", n)
	}
	// The broker answers the pending declare: the abandoned reader returns
	// without declaring "b", then the channel is closed.
	conn.mu.Lock()
	pending := conn.hang
	conn.hang = nil
	conn.mu.Unlock()
	close(pending)
	if got := gaugePoints(t, p); got["a"] != 1 || got["b"] != 2 {
		t.Errorf("points after = %v", got)
	}
	_ = q.Unregister()
	if conn.opened() != 2 || hooked.Load() < 1 || conn.channels[0].closeCalls.Load() != 1 {
		t.Errorf("channels = %d, hook = %d", conn.opened(), hooked.Load())
	}
	if n := conn.channels[0].declares.Load(); n != 1 {
		t.Errorf("declares on the abandoned channel = %d, want 1 (none after the deadline)", n)
	}
	for i, ch := range conn.channels {
		if n := ch.declareAfterClose.Load(); n != 0 {
			t.Errorf("channel %d: %d declare(s) started after Close", i, n)
		}
	}
	goroutinesSettle(t, base)
}

// With recovery a pending declare keeps the channel busy; no Close.
func TestQueueDepthTimeoutWithRecovery(t *testing.T) {
	base := helperGoroutines.Load()
	diag := captureDiag(t)
	hang := make(chan struct{})
	conn := &fakeGaugeConn{queues: map[string]int{"a": 1}, hang: hang, recovery: true}
	p, q := newGauge(t, conn, []string{"a"}, WithQueueDepthTimeout(50*time.Millisecond))
	_ = gaugePoints(t, p)
	_ = gaugePoints(t, p) // still busy: skipped, no second line
	if countLines(diag.String(), "(timeout)") != 1 {
		t.Errorf("diagnostics = %q", diag.String())
	}
	conn.setHang(nil)
	close(hang)
	deadline := time.Now().Add(5 * time.Second)
	for {
		if got := gaugePoints(t, p); got["a"] == 1 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the busy channel was never read again")
		}
		time.Sleep(10 * time.Millisecond)
	}
	_ = q.Unregister()
	if conn.closeCalls() != 0 || conn.opened() != 1 {
		t.Errorf("close calls = %d, channels = %d", conn.closeCalls(), conn.opened())
	}
	goroutinesSettle(t, base)
}

func TestQueueDepthConnectionStates(t *testing.T) {
	warnOnce.Delete("queue-depth-read") // per process: -count=2 must see the line again
	diag := captureDiag(t)
	conn := &fakeGaugeConn{queues: map[string]int{"a": 1}}
	p, q := newGauge(t, conn, []string{"a", "panic"})
	defer func() { _ = q.Unregister() }()
	conn.closed.Store(true)
	_ = gaugePoints(t, p)
	if !strings.Contains(diag.String(), "connection lost") {
		t.Errorf("diagnostics = %q", diag.String())
	}
	conn.closed.Store(false)
	conn.openErr = &amqp.Error{Code: amqp.AccessRefused}
	_ = gaugePoints(t, p)
	if !strings.Contains(diag.String(), "access refused") {
		t.Errorf("diagnostics = %q", diag.String())
	}
	conn.openErr = nil
	if got := gaugePoints(t, p); got["a"] != 1 {
		t.Errorf("points = %v", got)
	}
	if !strings.Contains(diag.String(), "read failed") || !strings.Contains(diag.String(), "queue-depth-read") {
		t.Errorf("a panicking read: %q", diag.String())
	}
	// StateClosed: the library closed the listener; the next collection opens
	// a new channel.
	ch := conn.channels[len(conn.channels)-1]
	ch.states <- &amqp.StateChanged{From: amqp.StateOpen, To: amqp.StateClosed}
	close(ch.states)
	before := conn.opened()
	_ = gaugePoints(t, p)
	if conn.opened() != before+1 {
		t.Errorf("channels = %d, want %d", conn.opened(), before+1)
	}
	for err, want := range map[error]string{
		amqp.ErrClosed:                         kindConnectionLost,
		&amqp.Error{Code: amqp.FrameError}:     kindConnectionLost,
		&amqp.Error{Code: amqp.NotFound}:       kindMissingQueue,
		&amqp.Error{Code: amqp.ResourceLocked}: kindReadFailed,
		errors.New("x"):                        kindReadFailed,
	} {
		if got := failureKind(err); got != want {
			t.Errorf("failureKind(%v) = %q, want %q", err, got, want)
		}
	}
}

// RegisterQueueDepth on a real *amqp.Connection value goes through the same
// path (the meter's error and the callback are covered above).
func TestQueueDepthRegisterOnConnectionType(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	if _, err := i.RegisterQueueDepth(&amqp.Connection{}, nil); err == nil {
		t.Error("no queue accepted")
	}
}
