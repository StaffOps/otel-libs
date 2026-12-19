package main

import (
	"context"
	"encoding/json"
	"log/slog"
	"sync"
	"sync/atomic"
	"time"

	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	"github.com/staffops/otel-libs/go/ext/otelrabbitmq"
	"go.opentelemetry.io/otel/trace"
)

// eventsBound is the one bound of the Kafka send and the RabbitMQ publish of
// an ok order together (MQ-D25 item 4): at the bound or on a failure the
// order is still answered 201.
const eventsBound = 2 * time.Second

// httpDrainTimeout bounds the HTTP server's drain at SIGTERM.
const httpDrainTimeout = 4 * time.Second

// storeContext and withOutbox are the RabbitMQ package's outbox functions
// (variables so tests can observe the stored map).
var (
	storeContext = otelrabbitmq.StoreContext
	withOutbox   = otelrabbitmq.WithOutbox
)

// Shutdown steps of the api's broker clients (MQ-D25 item 5), after the HTTP
// server stopped: flush the Kafka producer, close it, close the RabbitMQ
// channel, then its connection. Each has its own timeout, together at most
// 1.5 s.
const (
	kafkaFlushTimeout         = 500 * time.Millisecond
	kafkaCloseTimeout         = 500 * time.Millisecond
	rabbitChannelCloseTimeout = 250 * time.Millisecond
	rabbitConnCloseTimeout    = 250 * time.Millisecond
	brokerCloseBudget         = kafkaFlushTimeout + kafkaCloseTimeout + rabbitChannelCloseTimeout + rabbitConnCloseTimeout
	// loopsStopTimeout bounds the wait for the broker loops (the RabbitMQ
	// session's own close steps included) before the Kafka close.
	loopsStopTimeout = time.Second
)

// orderEvent is the message body of both hops.
type orderEvent struct {
	OrderID  string `json:"order_id"`
	Scenario string `json:"scenario"`
}

// sender is one hop's publish (interfaces so the handler is testable
// without brokers).
type sender interface {
	Send(ctx context.Context, body []byte) error
}

// declared latches the first successful declaration of each broker: the api
// is ready only after both, and a later outage does not make it unready
// (MQ-D25 item 2).
type declared struct{ kafka, rabbit atomic.Bool }

func (d *declared) Kafka()  { d.kafka.Store(true) }
func (d *declared) Rabbit() { d.rabbit.Store(true) }

// Ready reports whether both brokers were declared at least once.
func (d *declared) Ready() bool { return d.kafka.Load() && d.rabbit.Load() }

// sendEvents sends the order event of an ok order to Kafka and, through the
// outbox, to RabbitMQ, both at once under eventsBound (MQ-D25 item 4). Each
// hop that fails, or is still running at the bound, writes one WARN record in
// the demo's scope; nothing is returned: the order is answered 201 anyway.
func (a *api) sendEvents(ctx context.Context, orderID, scenario string) {
	body, _ := json.Marshal(orderEvent{OrderID: orderID, Scenario: scenario})
	// demo.order.accept stores its context like an outbox row would.
	stored := storeContext(ctx)
	bound := a.eventsBound
	if bound <= 0 {
		bound = eventsBound
	}
	bctx, cancel := context.WithTimeout(ctx, bound)
	defer cancel()

	type result struct {
		hop int
		err error
	}
	hops := [2]string{"kafka", "rabbitmq"}
	results := make(chan result, len(hops))
	go func() { results <- result{0, a.kafka.Send(bctx, body)} }()
	outbox := withOutbox // read here: the relay may outlive the bound
	go func() { results <- result{1, a.relay(bctx, outbox, stored, body)} }()

	var done [2]bool
	for pending := len(hops); pending > 0; pending-- {
		select {
		case r := <-results:
			done[r.hop] = true
			if r.err != nil {
				a.eventNotSent(ctx, hops[r.hop], r.err)
			}
		case <-bctx.Done():
			for i, finished := range done {
				if !finished {
					a.eventNotSent(ctx, hops[i], context.DeadlineExceeded)
				}
			}
			return
		}
	}
}

func (a *api) eventNotSent(ctx context.Context, system string, err error) {
	errorType := demokit.ErrorType(err)
	if system == "kafka" {
		errorType = demokit.KafkaErrorType(err) // the helper send span's value
	}
	a.logger.WarnContext(ctx, "order event not published", "messaging.system.name", system,
		"error.type", errorType, "error", err.Error())
}

// relay is the outbox relay of the RabbitMQ hop (MQ-D25 item 4, MQ-D9): an
// INTERNAL span demo.outbox.relay that publishes under the stored context, so
// the send span is a child of demo.order.accept and links to the relay. It
// propagates nothing: the helper's send span carries the failure.
func (a *api) relay(ctx context.Context, outbox func(context.Context, map[string]string) context.Context,
	stored map[string]string, body []byte) error {
	ctx, span := a.tracer.Start(ctx, "demo.outbox.relay", trace.WithSpanKind(trace.SpanKindInternal))
	defer span.End()
	return a.rabbit.Send(outbox(ctx, stored), body)
}

// kafkaHop is the api's Kafka producer: produce is ProduceSync on the
// instrumented client. Any failed send, the bound's timeout included, asks
// the declaration loop to declare the topic again (MQ-D25 item 2): with
// broker auto-creation off, franz-go waits for the missing topic's metadata
// until the context ends and never reports UNKNOWN_TOPIC_OR_PARTITION within
// the 2 s bound. The loop also declares every KafkaTopicCheckEvery.
//
// An UNKNOWN_TOPIC_ID or UNKNOWN_TOPIC_OR_PARTITION send result also
// rebuilds the client: franz-go keeps the deleted topic's id in its metadata
// and sends with it to a broker whose topic, recreated, has a new id. The
// loop declares the topic first, then calls rebuild, at most once per
// minRebuildGap; the first rebuild of a series (until a send succeeds)
// writes one WARN.
type kafkaHop struct {
	logger        *slog.Logger
	produce       func(ctx context.Context, body []byte) error
	again         chan struct{}
	rebuildReq    chan struct{}
	checkEvery    time.Duration
	rebuild       func() error
	minRebuildGap time.Duration
	lastRebuild   time.Time
	inSeries      atomic.Bool
}

// minRebuildGap is the least time between two client rebuilds.
const minRebuildGap = 5 * time.Second

func newKafkaHop(logger *slog.Logger, produce func(ctx context.Context, body []byte) error, rebuild func() error) *kafkaHop {
	return &kafkaHop{logger: logger, produce: produce, again: make(chan struct{}, 1), rebuildReq: make(chan struct{}, 1),
		checkEvery: demokit.KafkaTopicCheckEvery, rebuild: rebuild, minRebuildGap: minRebuildGap}
}

func (k *kafkaHop) Send(ctx context.Context, body []byte) error {
	err := k.produce(ctx, body)
	switch {
	case err == nil:
		k.inSeries.Store(false)
	case demokit.IsUnknownTopic(err):
		notify(k.rebuildReq)
	default:
		notify(k.again)
	}
	return err
}

// notify sends on a one-slot channel without blocking; a pending signal
// covers a second one.
func notify(c chan struct{}) {
	select {
	case c <- struct{}{}:
	default:
	}
}

// rebuildClient replaces the producer client (the loop's goroutine only).
func (k *kafkaHop) rebuildClient() error {
	if !k.lastRebuild.IsZero() && time.Since(k.lastRebuild) < k.minRebuildGap {
		return nil
	}
	k.lastRebuild = time.Now()
	if err := k.rebuild(); err != nil {
		return err
	}
	if !k.inSeries.Swap(true) {
		k.logger.Warn("kafka client rebuilt: topic id changed", "messaging.system.name", "kafka",
			"messaging.destination.name", demokit.KafkaTopic)
	}
	return nil
}

// session is the Kafka declaration loop's session (demokit.Supervise):
// declare, latch, then declare again after each failed send and every
// checkEvery. A declaration that created the topic (it was missing) writes
// one WARN; a failed one ends the session (Supervise retries with backoff).
func (k *kafkaHop) session(declare func(context.Context) (bool, error), ok func()) func(context.Context) (bool, error) {
	return func(ctx context.Context) (bool, error) {
		if _, err := declare(ctx); err != nil {
			return false, err
		}
		ok()
		tick := time.NewTicker(k.checkEvery)
		defer tick.Stop()
		for {
			rebuild := false
			select {
			case <-ctx.Done():
				return true, nil
			case <-k.again:
			case <-k.rebuildReq:
				rebuild = true
			case <-tick.C:
			}
			created, err := declare(ctx)
			if err != nil {
				return true, err
			}
			if created {
				k.logger.Warn("kafka topic was missing: declared again", "messaging.system.name", "kafka",
					"messaging.destination.name", demokit.KafkaTopic)
			}
			if rebuild {
				if err := k.rebuildClient(); err != nil {
					return true, err
				}
			}
		}
	}
}

// rabbitChannel is one RabbitMQ session: a confirm channel on its own
// connection, with the topology declared.
type rabbitChannel interface {
	Send(ctx context.Context, body []byte) error
	// Done is closed when the channel or its connection is closed (a broker
	// restart, or a 404 that closed the channel).
	Done() <-chan struct{}
	// CloseSteps closes the channel, then the connection (MX15 order).
	CloseSteps() []demokit.Step
}

// rabbitHop publishes on the current session; between sessions a publish
// fails with demokit.ErrNotConnected.
type rabbitHop struct {
	logger *slog.Logger
	mu     sync.RWMutex
	cur    rabbitChannel
}

func (h *rabbitHop) Send(ctx context.Context, body []byte) error {
	h.mu.RLock()
	cur := h.cur
	h.mu.RUnlock()
	if cur == nil {
		return demokit.ErrNotConnected
	}
	return cur.Send(ctx, body)
}

func (h *rabbitHop) set(c rabbitChannel) {
	h.mu.Lock()
	h.cur = c
	h.mu.Unlock()
}

// session is the RabbitMQ connection loop's session (demokit.Supervise):
// open (dial, declare, confirm mode), latch, publish on it until it is
// closed or ctx ends, then close it in its bounded steps. A reconnect
// declares the topology again (MQ-D25 item 2).
func (h *rabbitHop) session(open func(context.Context) (rabbitChannel, error), ok func()) func(context.Context) (bool, error) {
	return func(ctx context.Context) (bool, error) {
		c, err := open(ctx)
		if err != nil {
			return false, err
		}
		h.set(c)
		ok()
		var end error
		select {
		case <-ctx.Done():
		case <-c.Done():
			end = demokit.ErrChannelClosed
		}
		h.set(nil)
		demokit.RunSteps(h.logger, c.CloseSteps()...)
		return true, end
	}
}
