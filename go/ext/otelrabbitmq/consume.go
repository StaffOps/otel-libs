package otelrabbitmq

import (
	"context"
	"sync"

	amqp "github.com/rabbitmq/amqp091-go"
)

// Consume starts a consumer with ch.Consume and returns its deliveries with
// two changes: each carries the queue name (and the WithQueueFlags flags) that
// Process reads, and its Acknowledger is a wrapper that records a Nack or a
// Reject on the delivery's active process span before calling the channel
// (MQ13, design MQ-D12). Ack is passed through. Read the returned channel until
// it is closed, as with Channel.Consume: it closes after the library's.
// A delivery from a raw ch.Consume has no queue for Process (use WithQueue)
// and its settlement is seen only through the Nack and Reject functions. An
// empty queue (the queue last declared on the channel, server-named) is
// anonymous. An invalid option is an error, ch.Consume is not called.
func Consume(ch *amqp.Channel, queue, consumer string, autoAck, exclusive, noLocal, noWait bool, args amqp.Table, opts ...CallOption) (<-chan amqp.Delivery, error) {
	if ch == nil {
		return nil, errNilChannel
	}
	cc := newCallConfig(false, opts)
	if cc.err != nil {
		return nil, cc.err
	}
	src, err := ch.Consume(queue, consumer, autoAck, exclusive, noLocal, noWait, args)
	if err != nil {
		return nil, err
	}
	if queue == "" {
		// AMQP 0-9-1: an empty name consumes the queue last declared on the
		// channel, which the server named (MX14 review L4, as Python and Node.js).
		cc.flags.Anonymous = true
	}
	return wrapDeliveries(src, ch, queue, cc.flags), nil
}

// settlements are the active process spans of one channel by delivery tag
// (delivery tags are per channel; design MQ-D12 "multiple=true").
type settlements struct {
	mu     sync.Mutex
	refs   int
	active map[uint64]*processState
}

var (
	settlementsMu sync.Mutex
	channelSet    = map[amqp.Acknowledger]*settlements{}
)

func acquireSettlements(ch amqp.Acknowledger) *settlements {
	settlementsMu.Lock()
	defer settlementsMu.Unlock()
	st := channelSet[ch]
	if st == nil {
		st = &settlements{active: map[uint64]*processState{}}
		channelSet[ch] = st
	}
	st.refs++
	return st
}

func releaseSettlements(ch amqp.Acknowledger, st *settlements) {
	settlementsMu.Lock()
	defer settlementsMu.Unlock()
	st.refs--
	if st.refs <= 0 && channelSet[ch] == st {
		delete(channelSet, ch)
	}
}

func (st *settlements) add(tag uint64, ps *processState) {
	st.mu.Lock()
	st.active[tag] = ps
	st.mu.Unlock()
}

func (st *settlements) remove(tag uint64, ps *processState) {
	st.mu.Lock()
	if st.active[tag] == ps {
		delete(st.active, tag)
	}
	st.mu.Unlock()
}

// mark records the settlement on the active span of tag, or with multiple on
// every active span whose tag is <= tag; tag 0 with multiple is "all
// outstanding" (AMQP 0-9-1 basic.ack/nack, RabbitMQ collect_acks; MQ-D12).
func (st *settlements) mark(tag uint64, multiple bool, settlement string, requeue bool) {
	st.mu.Lock()
	var spans []*processState
	for t, ps := range st.active {
		if t == tag || (multiple && (tag == 0 || t <= tag)) {
			spans = append(spans, ps)
		}
	}
	st.mu.Unlock()
	for _, ps := range spans {
		ps.settle(settlement, requeue)
	}
}

// acknowledger wraps the channel of the deliveries of one Consume call.
type acknowledger struct {
	inner amqp.Acknowledger
	st    *settlements
	queue string
	flags QueueFlags
}

func (a *acknowledger) Ack(tag uint64, multiple bool) error {
	if a.inner == nil {
		return amqp.ErrDeliveryNotInitialized
	}
	return a.inner.Ack(tag, multiple)
}

func (a *acknowledger) Nack(tag uint64, multiple, requeue bool) error {
	a.st.mark(tag, multiple, settlementNack, requeue)
	if a.inner == nil {
		return amqp.ErrDeliveryNotInitialized
	}
	return a.inner.Nack(tag, multiple, requeue)
}

func (a *acknowledger) Reject(tag uint64, requeue bool) error {
	a.st.mark(tag, false, settlementReject, requeue)
	if a.inner == nil {
		return amqp.ErrDeliveryNotInitialized
	}
	return a.inner.Reject(tag, requeue)
}

// wrapDeliveries forwards src with the wrapped Acknowledger; the forwarder
// stops when src closes.
func wrapDeliveries(src <-chan amqp.Delivery, ch amqp.Acknowledger, queue string, flags QueueFlags) <-chan amqp.Delivery {
	st := acquireSettlements(ch)
	ack := &acknowledger{inner: ch, st: st, queue: queue, flags: flags}
	out := make(chan amqp.Delivery)
	helperGoroutines.Add(1)
	go func() {
		defer helperGoroutines.Add(-1)
		defer releaseSettlements(ch, st)
		defer close(out)
		for d := range src {
			if d.Acknowledger != nil && d.Acknowledger != ch {
				// Not the consuming channel (not seen with amqp091): keep it.
				out <- d
				continue
			}
			d.Acknowledger = ack
			out <- d
		}
	}()
	return out
}

// Nack nacks d (d.Nack) and records the settlement on the process span of ctx
// when it is d's (MQ13): for a delivery that did not come through Consume.
// A delivery from Consume records it through its Acknowledger as well.
func Nack(ctx context.Context, d amqp.Delivery, multiple, requeue bool) error {
	if ps, ok := ctx.Value(keyProcessState).(*processState); ok && ps.sameDelivery(d) {
		ps.settle(settlementNack, requeue)
	}
	return d.Nack(multiple, requeue)
}

// Reject is Nack for d.Reject.
func Reject(ctx context.Context, d amqp.Delivery, requeue bool) error {
	if ps, ok := ctx.Value(keyProcessState).(*processState); ok && ps.sameDelivery(d) {
		ps.settle(settlementReject, requeue)
	}
	return d.Reject(requeue)
}
