package otelmongo

import (
	"go.mongodb.org/mongo-driver/v2/mongo/options"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"
)

// Option configures Connect.
type Option func(*config)

type config struct {
	tp           trace.TracerProvider
	mp           metric.MeterProvider
	metricTarget bool
	clientOpts   []*options.ClientOptions
}

func newConfig(opts []Option) *config {
	cfg := &config{metricTarget: true}
	for _, o := range opts {
		if o != nil {
			o(cfg)
		}
	}
	return cfg
}

// WithClientOptions passes driver client options to mongo.Connect, after the
// connection string of Connect (so they win over it, as the driver merges
// them). A command monitor among them keeps receiving every event: the
// helper's monitor runs first and then calls it.
func WithClientOptions(opts ...*options.ClientOptions) Option {
	return func(c *config) { c.clientOpts = append(c.clientOpts, opts...) }
}

// WithTracerProvider sets the TracerProvider of the spans (default: the
// global one when Connect runs, which otelhelper.Setup installs). nil is
// ignored.
func WithTracerProvider(tp trace.TracerProvider) Option {
	return func(c *config) {
		if tp != nil {
			c.tp = tp
		}
	}
}

// WithMeterProvider sets the MeterProvider of db.client.operation.duration
// (default: the global one when Connect runs). nil is ignored.
func WithMeterProvider(mp metric.MeterProvider) Option {
	return func(c *config) {
		if mp != nil {
			c.mp = mp
		}
	}
}

// WithoutMetricTarget drops db.collection.name and db.namespace from the
// db.client.operation.duration points (the spans keep them), for schemas with a
// database or a collection per tenant (specs/mongodb-instrumentation MG6).
func WithoutMetricTarget() Option {
	return func(c *config) { c.metricTarget = false }
}
