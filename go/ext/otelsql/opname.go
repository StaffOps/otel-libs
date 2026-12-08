package otelsql

import (
	"context"
	"slices"
	"time"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/metric/embedded"
	"go.opentelemetry.io/otel/metric/noop"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
	"go.opentelemetry.io/otel/semconv/v1.45.0/dbconv"
)

// operationDurationName is the semconv database duration instrument.
const operationDurationName = "db.client.operation.duration"

// scopeName is the instrumentation scope of the instruments this package owns
// (specs/semconv-v1.45 SV-D11).
const scopeName = "StaffOps.OtelHelper.Sql"

// operationDuration is the helper's db.client.operation.duration histogram of
// one pool. The span layer records one point per statement in the context of
// its span (spans.go). Its attributes are the pool's (owner rulings R1, R5 and
// R6 of 2026-12-01): no db.operation.name; on a failure
// db.response.status_code when the server sent a code, and error.type = that
// code, else _OTHER, as on the span.
type operationDuration struct {
	hist    metric.Float64Histogram
	base    []attribute.KeyValue
	success []metric.RecordOption // base as a set, built once
}

func newOperationDuration(mp metric.MeterProvider, base []attribute.KeyValue) *operationDuration {
	d, err := dbconv.NewClientOperationDuration(
		mp.Meter(scopeName, metric.WithSchemaURL(semconv.SchemaURL)),
		metric.WithExplicitBucketBoundaries(0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10))
	base = slices.Clone(base) // NewSet sorts its argument
	var hist metric.Float64Histogram = noop.Float64Histogram{}
	if err != nil {
		diagLogger.Error("otelhelper: "+operationDurationName+" is not recorded: the instrument could not be created", "error", err)
	} else if h := d.Inst(); h != nil {
		hist = h
	}
	return &operationDuration{
		hist: hist, base: base,
		success: []metric.RecordOption{metric.WithAttributeSet(attribute.NewSet(base...))},
	}
}

// record adds the point of one statement; failure is nil for a success.
func (d *operationDuration) record(ctx context.Context, elapsed time.Duration, failure []attribute.KeyValue) {
	opts := d.success
	if failure != nil {
		kvs := append(d.base[:len(d.base):len(d.base)], failure...)
		opts = []metric.RecordOption{metric.WithAttributeSet(attribute.NewSet(kvs...))}
	}
	d.hist.Record(ctx, elapsed.Seconds(), opts...)
}

// noDurationMeterProvider is the MeterProvider handed to XSAM. XSAM records
// its own db.client.operation.duration for every method it wraps, in the
// caller's context; the helper's histogram replaces it, so its meters return
// a no-op one. Every other instrument is passed through.
type noDurationMeterProvider struct {
	embedded.MeterProvider
	mp metric.MeterProvider
}

func (p noDurationMeterProvider) Meter(name string, opts ...metric.MeterOption) metric.Meter {
	return noDurationMeter{Meter: p.mp.Meter(name, opts...)}
}

// noDurationMeter replaces only the duration histogram; the embedded Meter
// provides every other method unchanged.
type noDurationMeter struct {
	metric.Meter
}

func (m noDurationMeter) Float64Histogram(name string, opts ...metric.Float64HistogramOption) (metric.Float64Histogram, error) {
	if name == operationDurationName {
		return noop.Float64Histogram{}, nil
	}
	return m.Meter.Float64Histogram(name, opts...)
}
