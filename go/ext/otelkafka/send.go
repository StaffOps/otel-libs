package otelkafka

import (
	"context"
	"sort"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/propagation"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
	"go.opentelemetry.io/otel/trace"
)

// sendState is the open send span of one record, kept in the record's
// Context between the two produce hooks.
type sendState struct {
	span       trace.Span
	start      time.Time
	dest       string
	isTemplate bool
	ended      atomic.Bool
}

// sendStateKey is the context key of a record's sendState; it names the
// instrumentation, so two instrumentations never end each other's spans.
type sendStateKey struct{ k *Kafka }

// Context keys of the outbox and send-links scopes (MQ8, MQ9).
type (
	outboxKey    struct{}
	sendLinksKey struct{}
)

// outboxScope is a stored context declared for the sends made inside it.
type outboxScope struct {
	stored trace.SpanContext
	bag    baggage.Baggage
	relay  trace.SpanContext
}

// startSend starts the PRODUCER span of r under r.Context (franz-go sets it to
// the Produce context when the record has none) and injects the span's
// context into r's headers (design MQ-D2, MQ-D7, MQ-D9, MQ-D10).
func (k *Kafka) startSend(r *kgo.Record) {
	b := k.current()
	if b.disabled {
		return
	}
	ctx := r.Context
	if ctx == nil {
		ctx = context.Background()
	}
	parent := ctx
	var links []trace.Link
	if ob, _ := ctx.Value(outboxKey{}).(*outboxScope); ob != nil {
		if ob.stored.IsValid() {
			// R5: the send span is a child of the stored context and carries the
			// stored baggage, as is.
			parent = baggage.ContextWithBaggage(trace.ContextWithRemoteSpanContext(ctx, ob.stored), ob.bag)
		}
		if ob.relay.IsValid() {
			links = append(links, trace.Link{SpanContext: ob.relay})
		}
	}
	if extra, _ := ctx.Value(sendLinksKey{}).([]trace.Link); len(extra) > 0 {
		links = append(links, extra...)
	}
	dest, isTemplate := k.destination(r.Topic)
	start := time.Now()
	opts := []trace.SpanStartOption{
		trace.WithSpanKind(trace.SpanKindProducer),
		trace.WithTimestamp(start),
		trace.WithAttributes(k.sendAttributes(b, r, dest, isTemplate)...),
	}
	if len(links) > 0 {
		opts = append(opts, trace.WithLinks(links...))
	}
	sctx, span := k.tracer.Start(parent, spanName(opSend, dest), opts...)
	// A record produced from this context (a promise that produces with
	// r.Context) does not inherit the scopes again.
	sctx = context.WithValue(sctx, outboxKey{}, (*outboxScope)(nil))
	sctx = context.WithValue(sctx, sendLinksKey{}, []trace.Link(nil))
	sctx = context.WithValue(sctx, sendStateKey{k}, &sendState{span: span, start: start, dest: dest, isTemplate: isTemplate})
	r.Context = sctx
	injectHeaders(sctx, r)
}

// sendAttributes are the send span's attributes at start (MQ3, MQ4).
func (k *Kafka) sendAttributes(b *binding, r *kgo.Record, dest string, isTemplate bool) []attribute.KeyValue {
	attrs := []attribute.KeyValue{
		semconv.MessagingSystemNameKey.String(systemKafka),
		semconv.MessagingOperationNameKey.String(opSend),
		semconv.MessagingOperationTypeKey.String(opSend),
		semconv.MessagingDestinationNameKey.String(r.Topic),
	}
	if isTemplate {
		attrs = append(attrs, semconv.MessagingDestinationTemplateKey.String(dest))
	}
	return append(attrs, k.recordAttributes(b, r)...)
}

// recordAttributes are the attributes a send and a process span share: the
// server, the client id, the tombstone flag and the key option.
func (k *Kafka) recordAttributes(b *binding, r *kgo.Record) []attribute.KeyValue {
	attrs := b.serverAttributes()
	if b.clientID != "" {
		attrs = append(attrs, semconv.MessagingClientIDKey.String(b.clientID))
	}
	if r.Value == nil {
		attrs = append(attrs, semconv.KafkaMessageTombstoneKey.Bool(true))
	}
	if k.cfg.messageKey {
		if key, ok := messageKey(r.Key); ok {
			attrs = append(attrs, semconv.KafkaMessageKeyKey.String(key))
		}
	}
	return attrs
}

// endSend ends the send span of r when its promise is about to be called:
// partition and offset after a success (no offset under acks=0 or when it is
// unknown), the failure rule otherwise
// (MQ11), and the two send metrics recorded with the span current (MQ10).
func (k *Kafka) endSend(r *kgo.Record, err error) {
	if r.Context == nil {
		return
	}
	st, _ := r.Context.Value(sendStateKey{k}).(*sendState)
	if st == nil || !st.ended.CompareAndSwap(false, true) {
		return
	}
	b := k.current()
	var failure []attribute.KeyValue
	switch classify(err) {
	case outcomeSuccess:
		// With acks=0 the broker never answers and franz-go counts offsets
		// from 0, so kafka.offset is left out; so is an unknown (-1) offset.
		// The partition is the client's choice and stays (MX14 review M1).
		st.span.SetAttributes(semconv.MessagingDestinationPartitionIDKey.String(strconv.Itoa(int(r.Partition))))
		if !b.noAck && r.Offset >= 0 {
			st.span.SetAttributes(semconv.KafkaOffsetKey.Int64(r.Offset))
		}
	case outcomeFailure:
		failure = []attribute.KeyValue{semconv.ErrorTypeKey.String(sendErrorType(err))}
		st.span.SetAttributes(failure...)
		st.span.SetStatus(codes.Error, "")
	}
	common := []attribute.KeyValue{
		semconv.MessagingSystemNameKey.String(systemKafka),
		semconv.MessagingOperationNameKey.String(opSend),
		destinationAttribute(st.dest, st.isTemplate),
	}
	common = append(common, b.serverAttributes()...)
	common = append(common, failure...)
	durationAttrs := append([]attribute.KeyValue{semconv.MessagingOperationTypeKey.String(opSend)}, common...)
	end := time.Now()
	elapsed := end.Sub(st.start)
	if elapsed < 0 {
		elapsed = 0
	}
	k.inst.opDuration.Record(r.Context, elapsed.Seconds(), metric.WithAttributeSet(attribute.NewSet(durationAttrs...)))
	k.inst.sent.Add(r.Context, 1, metric.WithAttributeSet(attribute.NewSet(common...)))
	st.span.End(trace.WithTimestamp(end))
}

// injectHeaders writes the global propagator's fields for ctx into a new
// header slice of r: every existing header with a key the propagator owns
// (its Fields, e.g. a stale tracestate when ctx has none) is dropped, the
// injected values are appended, the others are kept in order, and the
// caller's backing array is never written (MQ6, design MQ-D7).
func injectHeaders(ctx context.Context, r *kgo.Record) {
	prop := otel.GetTextMapPropagator()
	m := propagation.MapCarrier{}
	prop.Inject(ctx, m)
	if len(m) == 0 {
		return
	}
	owned := map[string]struct{}{}
	for _, f := range prop.Fields() {
		owned[f] = struct{}{}
	}
	for key := range m {
		owned[key] = struct{}{}
	}
	keys := make([]string, 0, len(m))
	for key := range m {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	out := make([]kgo.RecordHeader, 0, len(r.Headers)+len(keys))
	for _, h := range r.Headers {
		if _, replaced := owned[h.Key]; !replaced {
			out = append(out, h)
		}
	}
	for _, key := range keys {
		out = append(out, kgo.RecordHeader{Key: key, Value: []byte(m[key])})
	}
	r.Headers = out
}

// headerCarrier reads record headers for the propagator: for a repeated key
// the last value wins (design MQ-D7). It never writes.
type headerCarrier []kgo.RecordHeader

// Get returns the value of the last header named key, else "".
func (c headerCarrier) Get(key string) string {
	for i := len(c) - 1; i >= 0; i-- {
		if c[i].Key == key {
			return string(c[i].Value)
		}
	}
	return ""
}

// Set does nothing: extraction never writes the record's headers.
func (c headerCarrier) Set(string, string) {}

// Keys returns each header name once, in first-seen order.
func (c headerCarrier) Keys() []string {
	seen := map[string]bool{}
	var keys []string
	for _, h := range c {
		if !seen[h.Key] {
			seen[h.Key] = true
			keys = append(keys, h.Key)
		}
	}
	return keys
}

// StoreContext returns the current context of ctx as a string map
// (traceparent, and tracestate and baggage when not empty) written by the
// global propagator, for storage with an outbox row (MQ8, design MQ-D9).
func StoreContext(ctx context.Context) map[string]string {
	if ctx == nil {
		ctx = context.Background()
	}
	m := propagation.MapCarrier{}
	otel.GetTextMapPropagator().Inject(ctx, m)
	return map[string]string(m)
}

// WithOutbox returns a context in which every send of an instrumented client
// is made under stored, a map from StoreContext (MQ8, design MQ-D9): the send
// span is a child of the stored context, links to the span current in ctx
// (the relay's span, when valid), injects its own context and the stored
// baggage. When stored holds no valid trace context, the send span is a child
// of ctx's context, keeps the relay link, and a diagnostics line names the
// reason ("missing traceparent", "malformed traceparent"): the first time in
// the process, then at most once per five minutes with the count since the
// last line. The map's values are never printed.
func WithOutbox(ctx context.Context, stored map[string]string) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	prop := otel.GetTextMapPropagator()
	ext := prop.Extract(context.Background(), propagation.MapCarrier(stored))
	s := &outboxScope{
		stored: trace.SpanContextFromContext(ext),
		bag:    baggage.FromContext(ext),
		relay:  trace.SpanContextFromContext(ctx),
	}
	if !s.stored.IsValid() {
		if reason := invalidStoredReason(prop, stored); reason != "" {
			noteInvalidOutbox(reason)
		}
	}
	return context.WithValue(ctx, outboxKey{}, s)
}

// invalidStoredReason is why stored gave no trace context, or "" when the
// propagator reads no traceparent at all (OTEL_PROPAGATORS=none).
func invalidStoredReason(prop propagation.TextMapPropagator, stored map[string]string) string {
	reads := false
	for _, f := range prop.Fields() {
		if f == "traceparent" {
			reads = true
		}
	}
	switch {
	case !reads:
		return ""
	case strings.TrimSpace(stored["traceparent"]) == "":
		return reasonMissingTraceparent
	}
	return reasonMalformedTraceparent
}

// WithSendLinks returns a context in which every send span of an
// instrumented client also links to links, added at start after the outbox
// relay link (MQ9, design MQ-D10). Links with an invalid span context are
// dropped; nested scopes add up.
func WithSendLinks(ctx context.Context, links ...trace.Link) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	prev, _ := ctx.Value(sendLinksKey{}).([]trace.Link)
	out := append(append([]trace.Link(nil), prev...), validLinks(links)...)
	return context.WithValue(ctx, sendLinksKey{}, out)
}
