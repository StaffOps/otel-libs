package otelkafka

import (
	"context"
	"errors"
	"strconv"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

// Errors of Process for invalid arguments (R8: fail fast in code).
var (
	errNilHandler = errors.New("otelkafka: Process needs a handler")
	errNilRecord  = errors.New("otelkafka: Process needs a record")
)

// processKey marks the context of a running Process call with its record:
// a nested call for the same record reuses the span (design MQ-D17, "All").
type processKey struct{}

// Process runs fn for one consumed record inside a CONSUMER span
// "process {topic}" and returns fn's error unchanged (MQ2, MQ7, MQ10-MQ12):
//
//   - the creation context and baggage come from rec's headers through the
//     global propagator (the last value of a repeated header wins); fn runs
//     with that baggage;
//   - by default the span is a child of the creation context and links to
//     it, then to the span current in ctx when that one is valid and
//     different; with LinkOnly (or WithLinkOnly on New) it is a child of
//     ctx's span (a root without one) and links to the creation context;
//     without a valid creation context it is a child of ctx's span, without a
//     creation link; WithLinks adds links after those;
//   - messaging.client.consumed.messages is counted at start and
//     messaging.process.duration recorded at the end, with the span current;
//   - an error (or a panic, re-raised after the span ended) sets status ERROR
//     without description and error.type (the D15 type, an ErrorType() string
//     override first), and writes one ERROR record in the span's context,
//     sampled or not, under this package's scope; the caller's cancellation
//     (context.Canceled) leaves the span Unset without a record.
//
// A Process call for the same record inside a running one runs fn in the
// running span. A nil fn or rec is an error, fn is not called.
func (k *Kafka) Process(ctx context.Context, rec *kgo.Record, fn func(context.Context) error, opts ...ProcessOption) (err error) {
	if fn == nil {
		return errNilHandler
	}
	if rec == nil {
		return errNilRecord
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if active, _ := ctx.Value(processKey{}).(*kgo.Record); active == rec {
		return fn(ctx)
	}
	pc := processConfig{linkOnly: k.cfg.linkOnly}
	for _, o := range opts {
		if o != nil {
			o(&pc)
		}
	}
	b := k.current()
	ext := otel.GetTextMapPropagator().Extract(context.Background(), headerCarrier(rec.Headers))
	creation := trace.SpanContextFromContext(ext)
	if bag := baggage.FromContext(ext); bag.Len() > 0 {
		ctx = baggage.ContextWithBaggage(ctx, bag)
	}
	ambient := trace.SpanContextFromContext(ctx)
	parent := ctx
	var links []trace.Link
	if creation.IsValid() {
		links = append(links, trace.Link{SpanContext: creation})
		if !pc.linkOnly {
			parent = trace.ContextWithRemoteSpanContext(ctx, creation)
			if ambient.IsValid() && !ambient.Equal(creation) {
				links = append(links, trace.Link{SpanContext: ambient})
			}
		}
	}
	links = append(links, pc.links...)
	dest, isTemplate := k.destination(rec.Topic)
	start := time.Now()
	opts2 := []trace.SpanStartOption{
		trace.WithSpanKind(trace.SpanKindConsumer),
		trace.WithTimestamp(start),
		trace.WithAttributes(k.processAttributes(b, rec, dest, isTemplate)...),
	}
	if len(links) > 0 {
		opts2 = append(opts2, trace.WithLinks(links...))
	}
	sctx, span := k.tracer.Start(parent, spanName(opProcess, dest), opts2...)
	sctx = context.WithValue(sctx, processKey{}, rec)
	base := []attribute.KeyValue{
		semconv.MessagingSystemNameKey.String(systemKafka),
		semconv.MessagingOperationNameKey.String(opProcess),
		destinationAttribute(dest, isTemplate),
	}
	if b.group != "" {
		base = append(base, semconv.MessagingConsumerGroupNameKey.String(b.group))
	}
	base = append(base, b.serverAttributes()...)
	k.inst.consumed.Add(sctx, 1, metric.WithAttributeSet(attribute.NewSet(base...)))

	returned := false
	// The span is ended from this closure, never by a deferred span.End: the
	// SDK's End, run directly by defer, would recover the panic and add an
	// exception event with its message (ADR-014).
	defer func() {
		if returned {
			return
		}
		p := recover()
		if p == nil { // runtime.Goexit
			k.endProcess(sctx, span, rec.Topic, base, start, nil)
			return
		}
		k.endProcess(sctx, span, rec.Topic, base, start, panicError(p))
		panic(p)
	}()
	err = fn(sctx)
	returned = true
	k.endProcess(sctx, span, rec.Topic, base, start, err)
	return err
}

// processAttributes are the process span's attributes at start (MQ3, MQ4).
func (k *Kafka) processAttributes(b *binding, rec *kgo.Record, dest string, isTemplate bool) []attribute.KeyValue {
	attrs := []attribute.KeyValue{
		semconv.MessagingSystemNameKey.String(systemKafka),
		semconv.MessagingOperationNameKey.String(opProcess),
		semconv.MessagingOperationTypeKey.String(opProcess),
		semconv.MessagingDestinationNameKey.String(rec.Topic),
	}
	if isTemplate {
		attrs = append(attrs, semconv.MessagingDestinationTemplateKey.String(dest))
	}
	if b.group != "" {
		attrs = append(attrs, semconv.MessagingConsumerGroupNameKey.String(b.group))
	}
	attrs = append(attrs,
		semconv.MessagingDestinationPartitionIDKey.String(strconv.Itoa(int(rec.Partition))),
		semconv.KafkaOffsetKey.Int64(rec.Offset))
	return append(attrs, k.recordAttributes(b, rec)...)
}

// endProcess applies the outcome of err to the process span, writes the
// failure record and records messaging.process.duration (equal to the span's
// duration) with the span current, then ends the span.
func (k *Kafka) endProcess(ctx context.Context, span trace.Span, topic string, base []attribute.KeyValue, start time.Time, err error) {
	attrs := base
	if classify(err) == outcomeFailure {
		failure := semconv.ErrorTypeKey.String(errorType(err))
		span.SetAttributes(failure)
		span.SetStatus(codes.Error, "")
		exclog.Record(ctx, err,
			exclog.WithRecordAttributes(
				semconv.MessagingSystemNameKey.String(systemKafka),
				semconv.MessagingDestinationNameKey.String(topic),
				semconv.MessagingOperationNameKey.String(opProcess),
				failure),
			exclog.WithScope(ScopeName, Version))
		attrs = append(append([]attribute.KeyValue(nil), base...), failure)
	}
	end := time.Now()
	elapsed := end.Sub(start)
	if elapsed < 0 {
		elapsed = 0
	}
	k.inst.procDuration.Record(ctx, elapsed.Seconds(), metric.WithAttributeSet(attribute.NewSet(attrs...)))
	span.End(trace.WithTimestamp(end))
}
