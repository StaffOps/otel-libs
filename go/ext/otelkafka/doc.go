// Package otelkafka provides OpenTelemetry instrumentation for the franz-go
// Kafka client (github.com/twmb/franz-go/pkg/kgo): the send span of every
// produced record through the client's hooks, and a process span through
// Process (specs/messaging-instrumentation, design MQ-D2 and MQ-D3; franz-go's
// kotel plugin is not used).
//
// Usage:
//
//	shutdown, err := otelhelper.Setup(ctx) // first: New takes the global providers
//	k, err := otelkafka.New()
//	cl, err := kgo.NewClient(append([]kgo.Opt{
//		kgo.SeedBrokers("kafka.example.com:9092"),
//		kgo.ClientID("orders"),
//		kgo.ConsumerGroup("billing"), kgo.ConsumeTopics("orders"),
//	}, k.ClientOpts()...)...)
//	cl.ProduceSync(ctx, &kgo.Record{Topic: "orders", Value: v}) // send span
//	fetches := cl.PollFetches(ctx)
//	fetches.EachRecord(func(r *kgo.Record) {
//		_ = k.Process(ctx, r, handle) // process span around handle
//	})
//
// Create one Kafka per kgo.Client: it reads the client's first seed broker
// (server.address, server.port), client id and consumer group when the
// client is created. Options: WithTracerProvider, WithMeterProvider,
// WithMessageKey, WithLinkOnly, WithDestinationTemplate, WithServerAddress.
// franz-go's default client id "kgo" is not recorded.
//
// Spans (semantic conventions v1.45.0, scope StaffOps.OtelHelper.Kafka with
// the schema URL https://opentelemetry.io/schemas/1.45.0): one PRODUCER span
// "send {topic}" per record, started when the record is buffered (under the
// record's Context, else the Produce context) and ended when the client is
// about to call the record's promise, so it includes the linger time and the
// broker's acknowledgement; after a success it carries
// messaging.destination.partition.id and kafka.offset (no offset when the
// client produces with acks=0, kgo.NoAck, whose offsets franz-go makes up, or
// when it is unknown). One CONSUMER span
// "process {topic}" per Process call, from the call to fn's return. Both
// carry messaging.system.name=kafka, messaging.operation.name and .type,
// messaging.destination.name, server.address / server.port,
// messaging.client.id (when configured), kafka.message.tombstone=true for a
// null value, and the process span messaging.consumer.group.name (when the
// client has a group), the partition and the offset. kafka.message.key only
// with WithMessageKey (its first 256 code points, valid UTF-8 only).
// No receive or settle span is created, and no older key is emitted
// (OTEL_SEMCONV_STABILITY_OPT_IN is ignored by this package). A record
// produced by a client without ClientOpts gets no span and no propagation.
//
// Propagation: the send injects the send span's context and the baggage with
// the global propagator (OTEL_PROPAGATORS) into a new header slice: existing
// headers with a key the propagator owns (traceparent, tracestate, baggage)
// are dropped, even when the context has no value for that key, and the
// injected ones appended; other headers are kept.
// Process extracts them, the last value of a repeated header winning, and
// runs fn with the extracted baggage. By default the process span is a child
// of the creation context and links to it (and to the span current in ctx,
// when it is another one), which gives one trace per message chain; with
// LinkOnly / WithLinkOnly it is a child of ctx's span and links to the
// creation context (the semconv default).
//
// Outbox: StoreContext returns the current context as a map for an outbox
// row; the sends made with WithOutbox(ctx, stored) are children of the stored
// context and link to the relay's span (a deviation from semconv, which keeps
// a stored creation context unchanged). WithSendLinks adds links to the send
// spans made with its context.
//
// Failures: a send that fails ends ERROR without description, with
// error.type = a franz-go client error's stable name (RECORD_TIMEOUT,
// RECORD_RETRIES, MAX_BUFFERED, CLIENT_CLOSED), else the Kafka protocol error
// name (MESSAGE_TOO_LARGE, also for franz-go's own size check;
// UNKNOWN_SERVER_ERROR for a code franz-go does not know), else the Go D15
// type of the error; it writes no
// record (the error goes back to the caller). A handler that returns an error
// or panics ends the process span ERROR with the handler error's D15 type (an
// ErrorType() string method first) and writes one ERROR log record in the
// span's context, sampled or not, with the message, exception.*,
// messaging.system.name, messaging.destination.name, messaging.operation.name
// and error.type; a panic is re-raised. An error whose every leaf is
// context.Canceled (or a gRPC Canceled status) is not a failure (the core's
// D15 rule): errors.Join(ctx.Err(), err) is one.
// No exception event is added.
//
// Metrics (recorded sampled or not, with the span current, so an exemplar
// names the span): messaging.client.operation.duration and
// messaging.client.sent.messages per send (failures included),
// messaging.client.consumed.messages and messaging.process.duration per
// Process call, with messaging.system.name, messaging.operation.name, the
// destination template or name, the consumer group (consumed and process),
// server.address / server.port and error.type on a failure; never the
// partition, the offset, the key or the client id.
//
// Double instrumentation: when the client also has franz-go's kotel hooks,
// the helper writes no send span for it, and one diagnostics line says so.
// SASL and TLS settings, header values other than the propagation fields and
// payloads are never read into telemetry.
//
// Dependencies: this module requires the helper's core module
// (github.com/staffops/otel-libs/go) for the failure-record channel.
package otelkafka
