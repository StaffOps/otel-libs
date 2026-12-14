package otelrabbitmq

import (
	"context"
	"errors"
	"sync"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

var errNilHandler = errors.New("otelrabbitmq: Process needs a handler")

// processState is one active process span.
type processState struct {
	span   trace.Span
	ack    amqp.Acknowledger
	tag    uint64
	mu     sync.Mutex
	active bool
}

// settle records a nack or a reject on the span while it is active (MQ13);
// the status is not changed.
func (ps *processState) settle(settlement string, requeue bool) {
	ps.mu.Lock()
	defer ps.mu.Unlock()
	if !ps.active {
		return
	}
	ps.span.SetAttributes(keySettlement.String(settlement), keyRequeue.Bool(requeue))
}

func (ps *processState) end() {
	ps.mu.Lock()
	ps.active = false
	ps.mu.Unlock()
}

// sameDelivery reports whether d is the delivery of this span: the same
// delivery tag on the same channel.
func (ps *processState) sameDelivery(d amqp.Delivery) (same bool) {
	defer func() {
		if recover() != nil {
			same = false // an uncomparable Acknowledger
		}
	}()
	return ps.tag == d.DeliveryTag && ps.ack == d.Acknowledger
}

// Process runs fn for the delivery d inside a CONSUMER process span "process
// {queue}" (MQ2, MQ5, MQ7). The span is a child of the creation context
// extracted from d.Headers with the global propagator and links to it, and to
// the span of ctx when that one is valid and different; with LinkOnly (or the
// Instrumentation's WithLinkOnly) its
// parent is the span of ctx (or a root) and it links to the creation context.
// WithLinks adds links. fn gets the span's context with the extracted baggage.
//
// The queue is the one Consume recorded on the delivery, or WithQueue. A
// server-named (amq.gen-*) or a WithQueueFlags anonymous or temporary queue is
// left out of the name ("process"), the destination and the template, and
// sets messaging.destination.anonymous / temporary.
//
// fn returning an error, or panicking, ends the span ERROR without description
// with error.type the error's D15 type (its ErrorType() string, else the Go
// type), and writes one ERROR log record in the span's context, sampled or
// not; a panic goes on to the caller after the span ended. An error whose
// every leaf is context.Canceled leaves the span Unset. Process never settles
// the delivery. messaging.client.consumed.messages and
// messaging.process.duration (equal to the span's duration) are recorded in
// the span's context. Inside a Process call for the same delivery, Process runs
// fn in the existing span (no second span). It returns fn's error. An invalid
// option (WithDestinationTemplate("")) is an error, fn is not called.
func (i *Instrumentation) Process(ctx context.Context, d amqp.Delivery, fn func(context.Context) error, opts ...CallOption) (err error) {
	if fn == nil {
		return errNilHandler
	}
	cc := newCallConfig(i.linkOnly, opts)
	if cc.err != nil {
		return cc.err
	}
	if outer, ok := ctx.Value(keyProcessState).(*processState); ok && outer.sameDelivery(d) {
		return fn(ctx)
	}

	queue, flags := cc.queue, cc.flags
	var st *settlements
	if a, ok := d.Acknowledger.(*acknowledger); ok {
		st = a.st
		if !cc.hasQueue {
			queue = a.queue
		}
		flags.Anonymous = flags.Anonymous || a.flags.Anonymous
		flags.Temporary = flags.Temporary || a.flags.Temporary
	}
	anonymous := flags.Anonymous || isServerNamed(queue)
	queuePart := queue
	if anonymous || flags.Temporary {
		queuePart = ""
	}
	template := cc.template
	if template == "" {
		template = queuePart
	}
	destName := processDestination(d.Exchange, d.RoutingKey, queuePart)

	// The creation context and baggage of the message (MQ6).
	extracted := otel.GetTextMapPropagator().Extract(context.Background(), tableCarrier(headerCopy(d.Headers)))
	creation := trace.SpanContextFromContext(extracted)
	bag := baggage.FromContext(extracted)
	ambient := spanContextOf(ctx)

	base := ctx
	if bag.Len() > 0 {
		base = baggage.ContextWithBaggage(ctx, bag)
	}
	startCtx := base
	var links []trace.Link
	if creation.IsValid() {
		links = append(links, trace.Link{SpanContext: creation})
		if !cc.linkOnly {
			startCtx = trace.ContextWithRemoteSpanContext(base, creation)
			if ambient.IsValid() && !ambient.Equal(creation) {
				links = append(links, trace.Link{SpanContext: ambient})
			}
		}
	}
	links = append(links, cc.links...)

	attrs := make([]attribute.KeyValue, 0, 14)
	attrs = append(attrs,
		keySystemName.String(systemRabbitMQ),
		keyOperationName.String(operationProcess),
		keyOperationType.String(operationTypeProc),
	)
	if destName != "" {
		attrs = append(attrs, keyDestinationName.String(destName))
	}
	if template != "" {
		attrs = append(attrs, keyDestinationTmpl.String(template))
	}
	if anonymous {
		attrs = append(attrs, keyDestinationAnon.Bool(true))
	}
	if flags.Temporary {
		attrs = append(attrs, keyDestinationTemp.Bool(true))
	}
	if d.RoutingKey != "" {
		attrs = append(attrs, keyRoutingKey.String(d.RoutingKey))
	}
	attrs = append(attrs, keyDeliveryTag.Int64(int64(d.DeliveryTag))) //nolint:gosec // a delivery tag fits
	if d.MessageId != "" {
		attrs = append(attrs, keyMessageID.String(d.MessageId))
	}
	if d.CorrelationId != "" {
		attrs = append(attrs, keyConversationID.String(d.CorrelationId))
	}
	attrs = append(attrs, i.serverAttributes()...)

	name := operationProcess
	if template != "" {
		name += " " + template
	}
	start := time.Now()
	startOpts := []trace.SpanStartOption{
		trace.WithSpanKind(trace.SpanKindConsumer),
		trace.WithTimestamp(start),
		trace.WithAttributes(attrs...),
	}
	if len(links) > 0 {
		startOpts = append(startOpts, trace.WithLinks(links...))
	}
	sctx, span := i.tracer.Start(startCtx, name, startOpts...)

	ps := &processState{span: span, ack: d.Acknowledger, tag: d.DeliveryTag, active: true}
	if st != nil {
		st.add(d.DeliveryTag, ps)
	}
	// The handler's context: the span, the extracted baggage, the state.
	handlerCtx := context.WithValue(sctx, keyProcessState, ps)
	if bag.Len() > 0 {
		handlerCtx = baggage.ContextWithBaggage(handlerCtx, bag)
	}
	p := processEnd{i: i, ctx: handlerCtx, ps: ps, st: st, start: start, template: template, destName: destName, exchange: d.Exchange}

	returned := false
	defer func() {
		if returned {
			return
		}
		// recover() is nil on runtime.Goexit: the span ends Unset.
		if r := recover(); r != nil {
			p.finish(panicFailure(r))
			panic(r)
		}
		p.finish(nil)
	}()
	err = fn(handlerCtx)
	returned = true
	p.finish(err)
	return err
}

// headerCopy is a shallow copy of h, so the propagator never sees the
// application's table.
func headerCopy(h amqp.Table) amqp.Table {
	out := make(amqp.Table, len(h))
	for k, v := range h {
		out[k] = v
	}
	return out
}

type processEnd struct {
	i        *Instrumentation
	ctx      context.Context
	ps       *processState
	st       *settlements
	start    time.Time
	template string
	destName string
	exchange string
}

// finish ends the process span with the outcome of err, writes the failure
// record and records the two points in the span's context.
func (p processEnd) finish(err error) {
	if p.st != nil {
		p.st.remove(p.ps.tag, p.ps)
	}
	p.ps.end()
	span := p.ps.span
	var failure []attribute.KeyValue
	if classify(err) == outcomeFailure {
		typ := d15Type(err)
		failure = []attribute.KeyValue{keyErrorType.String(typ)}
		span.SetAttributes(failure...)
		span.SetStatus(codes.Error, "")
		rec := []attribute.KeyValue{keySystemName.String(systemRabbitMQ)}
		if p.destName != "" {
			rec = append(rec, keyDestinationName.String(p.destName))
		}
		rec = append(rec, keyOperationName.String(operationProcess), keyErrorType.String(typ))
		writeRecord(p.ctx, err, rec)
	}
	end := time.Now()
	span.End(trace.WithTimestamp(end))
	elapsed := end.Sub(p.start)
	if elapsed < 0 {
		elapsed = 0
	}
	attrs := concat(
		[]attribute.KeyValue{keySystemName.String(systemRabbitMQ), keyOperationName.String(operationProcess)},
		metricDestination(p.template, p.exchange),
		p.i.serverAttributes(),
	)
	p.i.consumed.Add(p.ctx, 1, metric.WithAttributeSet(attribute.NewSet(attrs...)))
	p.i.procDuration.Record(p.ctx, elapsed.Seconds(), metric.WithAttributeSet(attribute.NewSet(concat(attrs, failure)...)))
}

// writeRecord writes the failure record of a process span (MQ12, design
// MQ-D11 item 4) through the helper's record channel, under this package's
// scope; a panic in the channel is contained.
func writeRecord(ctx context.Context, err error, attrs []attribute.KeyValue) {
	defer func() {
		if r := recover(); r != nil {
			warnContained("failure-record", r)
		}
	}()
	exclog.Record(ctx, err, exclog.WithRecordAttributes(attrs...), exclog.WithScope(ScopeName, Version))
}
