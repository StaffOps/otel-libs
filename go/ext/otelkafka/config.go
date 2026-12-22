package otelkafka

import (
	"errors"
	"strings"

	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"
)

// Option configures New.
type Option func(*config)

type config struct {
	tp         trace.TracerProvider
	mp         metric.MeterProvider
	messageKey bool
	linkOnly   bool
	template   func(topic string) string
	host       string
	port       int
	hasAddr    bool
	err        error
}

// errServerAddress is returned by New for an invalid WithServerAddress.
var errServerAddress = errors.New("otelkafka: WithServerAddress needs a host and a port between 1 and 65535")

// WithTracerProvider sets the TracerProvider of the spans (default: the
// global one when New runs, which otelhelper.Setup installs). nil is ignored.
func WithTracerProvider(tp trace.TracerProvider) Option {
	return func(c *config) {
		if tp != nil {
			c.tp = tp
		}
	}
}

// WithMeterProvider sets the MeterProvider of the four messaging metrics
// (default: the global one when New runs). nil is ignored.
func WithMeterProvider(mp metric.MeterProvider) Option {
	return func(c *config) {
		if mp != nil {
			c.mp = mp
		}
	}
}

// WithMessageKey records kafka.message.key on the send and process spans
// (specs/messaging-instrumentation MQ15, design MQ-D15): a key whose bytes are
// valid UTF-8, cut to its first 256 code points. Off by default: keys often
// carry business identifiers. Metrics and records never carry it.
func WithMessageKey() Option {
	return func(c *config) { c.messageKey = true }
}

// WithLinkOnly makes link-only the default of every Process call of this
// instrumentation (MQ7, design MQ-D8): the process span is a child of the
// ambient context (a root without one) and links to the creation context.
func WithLinkOnly() Option {
	return func(c *config) { c.linkOnly = true }
}

// WithDestinationTemplate sets the destination template of a topic: f gets
// the topic and returns its low-cardinality template, or "" for none. A
// template is set as messaging.destination.template and replaces the topic in
// the span names and on the metrics (MQ3, design MQ-D6). Topics have no
// template by default. nil is ignored; a panic in f counts as "".
func WithDestinationTemplate(f func(topic string) string) Option {
	return func(c *config) {
		if f != nil {
			c.template = f
		}
	}
}

// WithServerAddress sets server.address and server.port of every span and
// point, instead of the first seed broker of the client (design MQ-D6). The
// host must not be empty and the port must be in 1-65535, else New fails.
func WithServerAddress(host string, port int) Option {
	return func(c *config) {
		host = strings.TrimSpace(host)
		if host == "" || port < 1 || port > 65535 {
			c.err = errServerAddress
			return
		}
		c.host, c.port, c.hasAddr = host, port, true
	}
}

// ProcessOption configures one Process call.
type ProcessOption func(*processConfig)

type processConfig struct {
	linkOnly bool
	links    []trace.Link
}

// LinkOnly makes this Process call link-only (MQ7): the process span is a
// child of the ambient context (a root without one) and links to the
// creation context of the record's headers.
func LinkOnly() ProcessOption {
	return func(c *processConfig) { c.linkOnly = true }
}

// WithLinks adds links to the process span, at its start, after the creation
// and ambient links (MQ9, design MQ-D10). Links with an invalid span context
// are dropped.
func WithLinks(links ...trace.Link) ProcessOption {
	return func(c *processConfig) { c.links = append(c.links, validLinks(links)...) }
}

// validLinks returns the links whose span context is valid.
func validLinks(links []trace.Link) []trace.Link {
	var out []trace.Link
	for _, l := range links {
		if l.SpanContext.IsValid() {
			out = append(out, l)
		}
	}
	return out
}
