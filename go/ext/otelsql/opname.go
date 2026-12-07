package otelsql

import (
	"context"

	"github.com/XSAM/otelsql"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/metric/embedded"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
)

// operationDurationName is the semconv database duration instrument XSAM
// records (dbconv.ClientOperationDuration).
const operationDurationName = "db.client.operation.duration"

// errSkipMarker marks an XSAM measurement of a call that returned
// driver.ErrSkip (instrumentErrorAttributes); the wrapper drops it and the
// key never reaches an exporter.
var errSkipMarker = attribute.Bool("otelhelper.internal.errskip", true)

// statementMethods are the XSAM methods that run one statement: the only ones
// kept on the duration metric (owner ruling R5 of 2026-12-01), so it has one
// point per statement, as Python, Node.js and .NET.
var statementMethods = map[string]bool{
	string(otelsql.MethodConnQuery): true, string(otelsql.MethodConnExec): true,
	string(otelsql.MethodStmtQuery): true, string(otelsql.MethodStmtExec): true,
}

// noOperationNameMeterProvider is the MeterProvider handed to XSAM (contract
// design D16 amendment "SQL duration metric in Go and Node.js", owner rulings
// R1, R5, R6 of 2026-12-01). XSAM v0.44.0 appends db.operation.name = its
// method name (sql.conn.query, sql.rows, ...) and error.type = the Go error
// type name after every getter (utils.go:70-72), so no option changes them.
// The db.client.operation.duration histogram of its meters records each
// measurement again, same context (the exemplar):
//   - only for the statement methods (statementMethods); connect, ping,
//     prepare, reset_session, begin_tx, commit, rollback and rows record nothing;
//   - without db.operation.name (R1);
//   - with error.type = db.response.status_code (the SQLSTATE or MySQL error
//     number the helper's getter adds), else _OTHER (R6, the D16 span rule).
//
// Every other instrument and attribute is passed through. A view could not do
// it: one stream per matching view would bring the instrument back when
// OTEL_HELPER_DISABLED_METRICS drops it.
type noOperationNameMeterProvider struct {
	embedded.MeterProvider
	mp metric.MeterProvider
}

func (p noOperationNameMeterProvider) Meter(name string, opts ...metric.MeterOption) metric.Meter {
	return noOperationNameMeter{Meter: p.mp.Meter(name, opts...)}
}

// noOperationNameMeter wraps only Float64Histogram; the embedded Meter
// provides every other method unchanged.
type noOperationNameMeter struct {
	metric.Meter
}

func (m noOperationNameMeter) Float64Histogram(name string, opts ...metric.Float64HistogramOption) (metric.Float64Histogram, error) {
	h, err := m.Meter.Float64Histogram(name, opts...)
	if err != nil || name != operationDurationName {
		return h, err
	}
	return noOperationNameHistogram{Float64Histogram: h}, nil
}

type noOperationNameHistogram struct {
	metric.Float64Histogram
}

func (h noOperationNameHistogram) Record(ctx context.Context, value float64, opts ...metric.RecordOption) {
	set := metric.NewRecordConfig(opts).Attributes()
	method, ok := set.Value(semconv.DBOperationNameKey)
	if !ok {
		// Not XSAM's measurement shape: passed through.
		h.Float64Histogram.Record(ctx, value, opts...)
		return
	}
	if !statementMethods[method.AsString()] || set.HasValue(errSkipMarker.Key) {
		return
	}
	code, hasCode := set.Value(semconv.DBResponseStatusCodeKey)
	kvs := make([]attribute.KeyValue, 0, set.Len())
	for iter := set.Iter(); iter.Next(); {
		kv := iter.Attribute()
		switch kv.Key {
		case semconv.DBOperationNameKey:
			continue
		case semconv.ErrorTypeKey:
			if hasCode {
				kv = semconv.ErrorTypeKey.String(code.AsString())
			} else {
				kv = semconv.ErrorTypeOther
			}
		}
		kvs = append(kvs, kv)
	}
	h.Float64Histogram.Record(ctx, value, metric.WithAttributeSet(attribute.NewSet(kvs...)))
}
