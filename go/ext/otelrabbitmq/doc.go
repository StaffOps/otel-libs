// Package otelrabbitmq provides OpenTelemetry instrumentation for the RabbitMQ
// client github.com/rabbitmq/amqp091-go (v1.17.0 or later), which has no OTel
// code of its own (specs/messaging-instrumentation, design MQ-D2, MQ-D23).
//
// Usage:
//
//	shutdown, err := otelhelper.Setup(ctx) // first: New and Dial take the global providers
//	conn, rmq, err := otelrabbitmq.Dial("amqp://user:password@rabbit.example.com:5672/vhost")
//	ch, err := conn.Channel()
//	err = rmq.Publish(ctx, ch, "orders", "order.created", false, false, amqp.Publishing{Body: body})
//
//	deliveries, err := otelrabbitmq.Consume(ch, "orders.billing", "", false, false, false, false, nil)
//	for d := range deliveries {
//		err := rmq.Process(ctx, d, func(ctx context.Context) error { return handle(ctx, d) })
//		if err != nil { _ = d.Nack(false, false) } else { _ = d.Ack(false) }
//	}
//
// Dial and DialConfig take the server.address and server.port of every span and
// point from the URL's host and port (never its userinfo or vhost); for a
// connection made otherwise, New(WithServerAddress(host, port)). Without either
// there is no server.*. Options: WithTracerProvider, WithMeterProvider,
// WithConfirmTimeout, WithLinkOnly. Invalid option values make New fail.
//
// Spans (semantic conventions v1.45.0 keys only, schema URL 1.45.0;
// OTEL_SEMCONV_STABILITY_OPT_IN changes nothing in this package): Publish and
// PublishWithDeferredConfirm make one PRODUCER span "publish {exchange}" (for
// the default exchange "publish {routing key}", the target queue, except an
// empty key, an amq.gen- queue or amq.rabbitmq.reply-to, which give
// amq.default) with messaging.system.name=rabbitmq,
// messaging.operation.name=publish, messaging.operation.type=send,
// messaging.destination.name ("{exchange}:{routing key}"),
// messaging.destination.template (the same value), rabbitmq.destination.routing_key,
// messaging.message.id and messaging.message.conversation_id (the MessageId and
// CorrelationId properties: an application that puts business identifiers in them
// exports those identifiers), server.address and server.port. The span's
// context and the baggage are injected with the global propagator
// (OTEL_PROPAGATORS) into a copy of the message headers: the propagator's
// existing keys are replaced, other headers kept, the caller's table untouched.
// A publish made with the channel's own methods has no span and no propagation.
//
// Process makes one CONSUMER span "process {queue}" around the handler: a child
// of the message's creation context with a link to it, and a link to the span
// of the caller's context when it is valid and different (design MQ-D8, the
// owner's ruling R4; semconv's default is link-only, available as
// WithLinkOnly or LinkOnly). It carries messaging.destination.name
// ("{exchange}:{routing key}:{queue}", the routing key left out when it equals
// the queue), messaging.destination.template (the queue),
// rabbitmq.message.delivery_tag and the ids. The queue comes from Consume, or
// WithQueue for a delivery that did not come through it; a server-named queue
// (amq.gen-*) or WithQueueFlags marks messaging.destination.anonymous /
// temporary and leaves the queue out of the name ("process"). The handler runs
// with the extracted baggage. Process never acknowledges, nacks or rejects.
//
// Settlement (design MQ-D12, ruling R8): a Nack or Reject on a delivery from
// Consume while its process span is active sets otelhelper.messaging.settlement
// (nack, reject) and otelhelper.messaging.requeue on it, and leaves its status
// alone; with multiple=true every active span of the channel with a lower or
// equal delivery tag gets it. For other deliveries use the Nack and Reject
// functions with the handler's context.
//
// Outbox (design MQ-D9, ruling R5): StoreContext returns the context to save
// with an outbox row; WithOutbox makes the relay's publishes children of the
// stored context with a link to the relay's span, injecting the send span's
// context and the stored baggage (semconv would keep the stored context
// unmodified: a recorded deviation). A stored map without a valid trace context
// writes one diagnostics line per reason at once, then at most one per reason
// every 5 minutes with the count since the last line (none with
// OTEL_PROPAGATORS=none). WithSendLinks adds links to the send spans of a
// context; WithLinks to a process span.
//
// Failures (design MQ-D11): a failed publish ends ERROR without description,
// with error.type the lower-hyphen AMQP name of a channel or connection
// exception (not-found, access-refused, connection-forced, channel-error, ...),
// else the Go error type; no log record is written for it (the error is
// returned). With PublishWithDeferredConfirm on a channel in confirm mode the
// span ends when the confirm resolves (design MQ-D24): a nack is broker-nack; a
// confirm lost to a close ends the span with the close reason as soon as the
// close is notified, with or without Config.Recovery (never broker-nack); no
// confirm within WithConfirmTimeout (default 30 s) is confirm-timeout, even if
// the broker confirms later. A mandatory message the broker returns
// (basic.return) ends ERROR at its confirm with the reply code's name, no-route
// (312) or no-consumers (313), else _OTHER: the helper registers its own
// NotifyReturn listener on the channel and matches the span id in the returned
// message's traceparent header (design MQ-D11, MX22). A return without that
// header (propagation off, or removed by the application) leaves the confirm's
// result; with Publish the span ends at the write and a later return does not
// change it. A handler error or panic ends the process span
// ERROR with error.type its D15 type (an ErrorType() string method wins) and
// writes one ERROR log record in the span's context, sampled or not, with
// exception.*, messaging.system.name, messaging.destination.name,
// messaging.operation.name and error.type; a panic goes on to the caller. An
// error whose every leaf is context.Canceled is not a failure. No exception
// event, message, stack or broker text is put on a span.
//
// Metrics (recorded sampled or not, each in its span's context so its exemplar
// names that span): messaging.client.operation.duration and
// messaging.client.sent.messages per publish, messaging.client.consumed.messages
// and messaging.process.duration (equal to the span's duration) per Process
// call, with messaging.destination.template as destination (the span's template,
// else the exchange, amq.default for the default exchange) and never the composite
// destination name, the routing key, the delivery tag or the ids. RegisterQueueDepth adds the gauge
// otelhelper.rabbitmq.queue.messages (ready messages, from a passive queue
// declare on a channel of its own; maps to the Collector receiver's
// rabbitmq.message.current{state="ready"}).
//
// Scope: every span, instrument and record is under StaffOps.OtelHelper.RabbitMQ
// (ScopeName) with the module version. Never recorded: payloads, header values
// other than the propagation keys, URLs, userinfo, passwords, the vhost (except
// on the gauge).
//
// Limits (recorded, design MQ-D24): a real nack followed at once by a close can
// be reported with the close reason; a publish made while the library recovers
// the channel's topology can be reported as broker-nack (the library sends no
// close notification then); each channel that uses deferred confirms has one
// goroutine until the channel or its connection closes, which never happens on a
// connection whose ConnectionRecovery gave up without cleanup; a confirm that
// arrives after the timeout leaves an ERROR span for a message the broker took;
// a return the helper's listener cannot take within amqp091's 5 s notify bound
// (its buffer full and the tracker's goroutine held) is lost to the helper only,
// and the span keeps the confirm's result.
// Socket-level instrumentation (eBPF) that injects headers cannot be detected.
//
// Dependencies: this module requires the helper's core module
// (github.com/staffops/otel-libs/go) for the record channel.
package otelrabbitmq
