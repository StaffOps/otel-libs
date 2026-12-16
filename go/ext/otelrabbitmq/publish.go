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
)

var errNilChannel = errors.New("otelrabbitmq: nil channel")

// Publish publishes msg with ch.PublishWithContext inside a PRODUCER send span
// "publish {exchange}" (for the default exchange the routing key, which is the
// target queue, or amq.default for an empty key, a server-named amq.gen- queue
// or amq.rabbitmq.reply-to; or the WithDestinationTemplate value), injecting the span's context and the
// baggage into a copy of msg.Headers with the global propagator (MQ2, MQ5,
// MQ6). The span and messaging.client.operation.duration end when
// PublishWithContext returns (design MQ-D24). A publish made with
// ch.PublishWithContext directly has no span and no propagation.
func (i *Instrumentation) Publish(ctx context.Context, ch *amqp.Channel, exchange, key string, mandatory, immediate bool, msg amqp.Publishing, opts ...CallOption) error {
	if ch == nil {
		return errNilChannel
	}
	if err := newCallConfig(false, opts).err; err != nil {
		return err
	}
	return i.publish(ctx, exchange, key, msg, opts, func(ctx context.Context, m amqp.Publishing) error {
		return ch.PublishWithContext(ctx, exchange, key, mandatory, immediate, m)
	})
}

// PublishWithDeferredConfirm is Publish over
// ch.PublishWithDeferredConfirmWithContext. On a channel in confirm mode the
// span ends when the broker's confirm resolves (design MQ-D24): an ack leaves
// it Unset, a nack ends it ERROR with error.type=broker-nack, a confirm lost
// to a channel or connection close ends it with the close reason (for example
// connection-forced, or channel-error when the application closed the channel)
// as soon as the close is notified, with or without Config.Recovery, and no
// confirm within WithConfirmTimeout ends it with confirm-timeout. A mandatory
// message the broker returns (basic.return) ends ERROR with the reply code's
// name, no-route (312) or no-consumers (313), else _OTHER, at its confirm:
// the helper reads the span id in the returned message's traceparent header,
// so a return without that header (propagation off, or removed by the
// application) leaves the confirm's result. The helper registers its own
// NotifyReturn listener on the channel; the application's listeners still
// receive every return. The returned DeferredConfirmation is the library's,
// untouched. On a channel not in confirm mode (a nil DeferredConfirmation) the
// span ends at return, and a later return does not change it.
func (i *Instrumentation) PublishWithDeferredConfirm(ctx context.Context, ch *amqp.Channel, exchange, key string, mandatory, immediate bool, msg amqp.Publishing, opts ...CallOption) (*amqp.DeferredConfirmation, error) {
	if ch == nil {
		return nil, errNilChannel
	}
	if err := newCallConfig(false, opts).err; err != nil {
		return nil, err
	}
	var dc *amqp.DeferredConfirmation
	err := i.publishConfirm(ctx, ch, ch.NotifyClose, ch.NotifyReturn, mandatory, exchange, key, msg, opts, func(ctx context.Context, m amqp.Publishing) (confirmation, error) {
		d, err := ch.PublishWithDeferredConfirmWithContext(ctx, exchange, key, mandatory, immediate, m)
		dc = d
		if d == nil {
			return nil, err
		}
		return d, err
	})
	return dc, err
}

// sendSpan is one send span between its start and its end.
type sendSpan struct {
	i        *Instrumentation
	ctx      context.Context // the span's context: measurements are taken in it
	span     trace.Span
	start    time.Time
	template string
	destName string
	gen      uint64
	// mandatory, id and traceID: a deferred-confirm publish whose message the
	// broker can return, and the span's ids to match the return's traceparent.
	mandatory bool
	id        trace.SpanID
	traceID   trace.TraceID
	once      sync.Once
	ended     chan struct{}
}

// startSend starts the send span of a publish and returns it with the message
// to publish: msg with a copy of its headers carrying the injected context.
func (i *Instrumentation) startSend(ctx context.Context, exchange, key string, msg amqp.Publishing, opts []CallOption) (*sendSpan, amqp.Publishing) {
	cc := newCallConfig(false, opts)
	template := cc.template
	if template == "" {
		template = sendTemplate(exchange, key)
	}
	s := &sendSpan{i: i, template: template, destName: sendDestination(exchange, key), ended: make(chan struct{})}

	parent := ctx
	injectBaggage := baggage.FromContext(ctx)
	var links []trace.Link
	if scope, ok := ctx.Value(keyOutboxScope).(*outboxScope); ok {
		if scope.relay.IsValid() {
			links = append(links, trace.Link{SpanContext: scope.relay})
		}
		if scope.stored.IsValid() {
			parent = trace.ContextWithRemoteSpanContext(ctx, scope.stored)
		}
		injectBaggage = scope.bag
	}
	links = append(links, sendLinksFrom(ctx)...)

	attrs := make([]attribute.KeyValue, 0, 10)
	attrs = append(attrs,
		keySystemName.String(systemRabbitMQ),
		keyOperationName.String(operationPublish),
		keyOperationType.String(operationTypeSend),
		keyDestinationName.String(s.destName),
		keyDestinationTmpl.String(template),
	)
	if key != "" {
		attrs = append(attrs, keyRoutingKey.String(key))
	}
	if msg.MessageId != "" {
		attrs = append(attrs, keyMessageID.String(msg.MessageId))
	}
	if msg.CorrelationId != "" {
		attrs = append(attrs, keyConversationID.String(msg.CorrelationId))
	}
	attrs = append(attrs, i.serverAttributes()...)

	s.start = time.Now()
	startOpts := []trace.SpanStartOption{
		trace.WithSpanKind(trace.SpanKindProducer),
		trace.WithTimestamp(s.start),
		trace.WithAttributes(attrs...),
	}
	if len(links) > 0 {
		startOpts = append(startOpts, trace.WithLinks(links...))
	}
	s.ctx, s.span = i.tracer.Start(parent, operationPublish+" "+template, startOpts...)

	msg.Headers = injectHeaders(baggage.ContextWithBaggage(s.ctx, injectBaggage), msg.Headers)
	return s, msg
}

// injectHeaders returns a copy of headers in which the propagator's fields are
// replaced by what it injects from ctx (MQ6: no stale traceparent left, other
// headers kept, the caller's table untouched). nil stays nil when nothing is
// injected.
func injectHeaders(ctx context.Context, headers amqp.Table) amqp.Table {
	prop := otel.GetTextMapPropagator()
	out := make(amqp.Table, len(headers)+3)
	for k, v := range headers {
		out[k] = v
	}
	for _, f := range prop.Fields() {
		delete(out, f)
	}
	prop.Inject(ctx, tableCarrier(out))
	if headers == nil && len(out) == 0 {
		return nil
	}
	return out
}

// finish ends the span once: Unset on success or cancellation, ERROR with
// errType on a failure (errType "" with err set derives it from err). The
// duration point and the sent count are recorded in the span's context.
func (s *sendSpan) finish(err error, errType string) {
	s.once.Do(func() {
		close(s.ended)
		if errType == "" && err != nil && classify(err) == outcomeFailure {
			errType = sendErrorType(err)
		}
		end := time.Now()
		if errType != "" {
			s.span.SetAttributes(keyErrorType.String(errType))
			s.span.SetStatus(codes.Error, "")
		}
		s.span.End(trace.WithTimestamp(end))
		elapsed := end.Sub(s.start)
		if elapsed < 0 {
			elapsed = 0
		}
		base := []attribute.KeyValue{keySystemName.String(systemRabbitMQ), keyOperationName.String(operationPublish)}
		dest := metricDestination(s.template, "")
		server := s.i.serverAttributes()
		var failure []attribute.KeyValue
		if errType != "" {
			failure = []attribute.KeyValue{keyErrorType.String(errType)}
		}
		durAttrs := concat(base, []attribute.KeyValue{keyOperationType.String(operationTypeSend)}, dest, server, failure)
		sentAttrs := concat(base, dest, server, failure)
		s.i.opDuration.Record(s.ctx, elapsed.Seconds(), metric.WithAttributeSet(attribute.NewSet(durAttrs...)))
		s.i.sent.Add(s.ctx, 1, metric.WithAttributeSet(attribute.NewSet(sentAttrs...)))
	})
}

func concat(parts ...[]attribute.KeyValue) []attribute.KeyValue {
	n := 0
	for _, p := range parts {
		n += len(p)
	}
	out := make([]attribute.KeyValue, 0, n)
	for _, p := range parts {
		out = append(out, p...)
	}
	return out
}

// publish runs a publish that ends at return.
func (i *Instrumentation) publish(ctx context.Context, exchange, key string, msg amqp.Publishing, opts []CallOption,
	do func(context.Context, amqp.Publishing) error) (err error) {
	s, out := i.startSend(ctx, exchange, key, msg, opts)
	ended := false
	defer func() {
		if !ended {
			// A panic in the client: the span ends ERROR, the panic goes on.
			if r := recover(); r != nil {
				s.finish(panicFailure(r), "")
				panic(r)
			}
			s.finish(nil, "")
		}
	}()
	err = do(ctx, out)
	ended = true
	s.finish(err, "")
	return err
}

// confirmation is the part of amqp.DeferredConfirmation the helper reads.
type confirmation interface {
	Done() <-chan struct{}
	Acked() bool
}

// publishConfirm runs a deferred-confirm publish on the channel key, whose
// close and return listeners notifyClose and notifyReturn register (design
// MQ-D24 "Go deferred confirms"; MQ-D11, MX22, for returns of a mandatory
// publish).
func (i *Instrumentation) publishConfirm(ctx context.Context, key any, notifyClose func(chan *amqp.Error) chan *amqp.Error,
	notifyReturn func(chan amqp.Return) chan amqp.Return, mandatory bool,
	exchange, rk string, msg amqp.Publishing, opts []CallOption,
	do func(context.Context, amqp.Publishing) (confirmation, error)) (err error) {
	t := trackerFor(key, notifyClose, notifyReturn)
	s, out := i.startSend(ctx, exchange, rk, msg, opts)
	if mandatory {
		sc := s.span.SpanContext()
		s.mandatory, s.id, s.traceID = true, sc.SpanID(), sc.TraceID()
	}
	t.add(s)
	ended := false
	defer func() {
		if !ended {
			t.remove(s)
			if r := recover(); r != nil {
				s.finish(panicFailure(r), "")
				panic(r)
			}
			s.finish(nil, "")
		}
	}()
	conf, err := do(ctx, out)
	ended = true
	if err != nil || conf == nil {
		t.remove(s)
		s.finish(err, "")
		return err
	}
	helperGoroutines.Add(1)
	go t.watch(s, conf, i.confirmTimeout)
	return nil
}
