package otelrabbitmq

import (
	"context"
	"strings"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/metric/noop"
	"go.opentelemetry.io/otel/trace"

	// The core links the record channel of internal/exclog (ADR-014).
	_ "github.com/staffops/otel-libs/go"
)

// Instrumentation holds the spans' tracer, the metrics and the configured
// broker address of one connection. Its methods are safe for concurrent use.
type Instrumentation struct {
	tracer         trace.Tracer
	meter          metric.Meter
	host           string
	port           int
	confirmTimeout time.Duration
	linkOnly       bool

	opDuration   metric.Float64Histogram
	sent         metric.Int64Counter
	consumed     metric.Int64Counter
	procDuration metric.Float64Histogram
}

func newInstrumentation(cfg *config) *Instrumentation {
	i := &Instrumentation{
		tracer:         cfg.tp.Tracer(ScopeName, trace.WithInstrumentationVersion(Version), trace.WithSchemaURL(schemaURL)),
		meter:          cfg.mp.Meter(ScopeName, metric.WithInstrumentationVersion(Version), metric.WithSchemaURL(schemaURL)),
		confirmTimeout: cfg.confirmTimeout,
		linkOnly:       cfg.linkOnly,
	}
	if cfg.hasServer {
		i.host, i.port = cfg.host, cfg.port
	}
	i.opDuration = histogram(i.meter, metricOperationDuration, descOperationDuration)
	i.procDuration = histogram(i.meter, metricProcessDuration, descProcessDuration)
	i.sent = counter(i.meter, metricSentMessages, descSentMessages)
	i.consumed = counter(i.meter, metricConsumedMessages, descConsumedMessages)
	return i
}

// Instrument descriptions: the semconv v1.45 briefs (SC45/messaging-metrics.md,
// as messagingconv.New* sets them; MX14 review L1).
const (
	descOperationDuration = "Duration of messaging operation initiated by a producer or consumer client."
	descProcessDuration   = "Duration of processing operation."
	descSentMessages      = "Number of messages producer attempted to send to the broker."
	descConsumedMessages  = "Number of messages that were delivered to the application."
)

func histogram(m metric.Meter, name, desc string) metric.Float64Histogram {
	h, err := m.Float64Histogram(name, metric.WithUnit("s"), metric.WithDescription(desc),
		metric.WithExplicitBucketBoundaries(durationBuckets...))
	if err != nil || h == nil {
		diagLogger.Error("otelrabbitmq: "+name+" is not recorded: the instrument could not be created", "error", err)
		return noop.Float64Histogram{}
	}
	return h
}

func counter(m metric.Meter, name, desc string) metric.Int64Counter {
	c, err := m.Int64Counter(name, metric.WithUnit("{message}"), metric.WithDescription(desc))
	if err != nil || c == nil {
		diagLogger.Error("otelrabbitmq: "+name+" is not recorded: the instrument could not be created", "error", err)
		return noop.Int64Counter{}
	}
	return c
}

// serverAttributes are server.address and server.port of the configured
// broker (design MQ-D6), none without one.
func (i *Instrumentation) serverAttributes() []attribute.KeyValue {
	if i.host == "" {
		return nil
	}
	attrs := []attribute.KeyValue{keyServerAddress.String(i.host)}
	if i.port > 0 {
		attrs = append(attrs, keyServerPort.Int(i.port))
	}
	return attrs
}

// sendDestination is messaging.destination.name of a publish (MQ5):
// "{exchange}:{routing key}" when both are set, else the one that is, else
// amq.default.
func sendDestination(exchange, key string) string {
	switch {
	case exchange != "" && key != "":
		return exchange + ":" + key
	case exchange != "":
		return exchange
	case key != "":
		return key
	}
	return defaultExchangeName
}

// processDestination is messaging.destination.name of a process span (MQ5):
// "{exchange}:{routing key}:{queue}", empty parts left out, the queue left out
// when it is unknown or anonymous or temporary (queuePart empty), the routing
// key left out only when it equals the queue part actually emitted. So the
// reply of an RPC on the default exchange (routing key = an anonymous queue)
// keeps its routing key as the name (SC45/rabbitmq.md:324; MX14 review H1).
func processDestination(exchange, key, queuePart string) string {
	parts := make([]string, 0, 3)
	if exchange != "" {
		parts = append(parts, exchange)
	}
	if key != "" && key != queuePart {
		parts = append(parts, key)
	}
	if queuePart != "" {
		parts = append(parts, queuePart)
	}
	return strings.Join(parts, ":")
}

// isServerNamed reports a server-named queue (design MQ-D6).
func isServerNamed(queue string) bool {
	return strings.HasPrefix(queue, "amq.gen-")
}

// sendTemplate is the default template of a publish (design MQ-D6, owner
// ruling 2026-12-14, MX14): the exchange; for the default exchange the routing
// key, which is the target queue, except a server-named queue (amq.gen-), the
// direct reply-to pseudo-queue (amq.rabbitmq.reply-to) and an empty key,
// which keep amq.default.
func sendTemplate(exchange, key string) string {
	switch {
	case exchange != "":
		return exchange
	case key == "", isServerNamed(key), strings.HasPrefix(key, "amq.rabbitmq.reply-to"):
		return defaultExchangeName
	}
	return key
}

// metricDestination is the destination attribute of a point (design MQ-D14,
// corrected 2026-12-12 MX6): messaging.destination.template, the template when
// one applies, else the exchange (amq.default for the default exchange). Never
// the composite destination name or the routing key, whose cardinality is the
// application's (an anonymous or temporary queue, a delivery without its queue).
func metricDestination(template, exchange string) []attribute.KeyValue {
	if template == "" {
		template = exchange
		if template == "" {
			template = defaultExchangeName
		}
	}
	return []attribute.KeyValue{keyDestinationTmpl.String(template)}
}

// tableCarrier is the amqp091 header carrier (design MQ-D7): Get accepts a
// string or []byte value, Set writes a string. A Table holds one value per
// key, so a repeated key cannot occur.
type tableCarrier amqp.Table

func (c tableCarrier) Get(key string) string {
	switch v := c[key].(type) {
	case string:
		return v
	case []byte:
		return string(v)
	}
	return ""
}

func (c tableCarrier) Set(key, value string) { c[key] = value }

func (c tableCarrier) Keys() []string {
	keys := make([]string, 0, len(c))
	for k := range c {
		keys = append(keys, k)
	}
	return keys
}

// spanContextOf is ctx's span context.
func spanContextOf(ctx context.Context) trace.SpanContext { return trace.SpanContextFromContext(ctx) }
