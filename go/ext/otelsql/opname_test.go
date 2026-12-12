package otelsql

import (
	"context"
	"encoding/hex"
	"errors"
	"strings"
	"testing"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/metric/noop"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
)

// Owner ruling R1 (2026-12-01): the SQL duration metric has no
// db.operation.name; everything else XSAM and the helper write is kept.
func TestDurationMetricHasNoOperationName(t *testing.T) {
	_, reader := installProviders(t)
	db, closeDB, err := Open("sqlite", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer closeDB()
	ctx := context.Background()
	if _, err := db.ExecContext(ctx, "CREATE TABLE t (id INTEGER)"); err != nil {
		t.Fatal(err)
	}
	var n int
	if err := db.QueryRowContext(ctx, "SELECT count(*) FROM t").Scan(&n); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, "SELECT * FROM missing_table"); err == nil {
		t.Fatal("want an error")
	}

	points := durationPoints(t, reader)
	if len(points) == 0 {
		t.Fatal("no db.client.operation.duration points")
	}
	failed := false
	for _, p := range points {
		if p.HasValue(semconv.DBOperationNameKey) {
			t.Errorf("point carries db.operation.name: %v", p.ToSlice())
		}
		if v, _ := p.Value("db.system.name"); v.AsString() != "sqlite" {
			t.Errorf("db.system.name = %q, want sqlite (%v)", v.AsString(), p.ToSlice())
		}
		if v, _ := p.Value("db.system"); v.AsString() != "sqlite" {
			t.Errorf("legacy db.system = %q, want sqlite", v.AsString())
		}
		if _, ok := p.Value("error.type"); ok {
			failed = true
		}
	}
	if !failed {
		t.Error("no failed point (error.type) kept")
	}
	// One series for the successful statements (R1: no method attribute).
	ok := 0
	for _, p := range points {
		if _, f := p.Value("error.type"); !f {
			ok++
		}
	}
	if ok != 1 {
		t.Errorf("%d successful series, want 1 (methods merged)", ok)
	}
}

// Task A43: the exemplar is the statement's own span, not its parent.
// specs/semconv-v1.45 SV6: the duration point is recorded in the statement span's context.
func TestDurationExemplarIsTheStatementSpan(t *testing.T) {
	exp, reader := installProviders(t)
	db, closeDB, err := Open("sqlite", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer closeDB()
	ctx, parent := otel.Tracer("test").Start(context.Background(), "parent")
	if _, err := db.ExecContext(ctx, "CREATE TABLE t (id INTEGER)"); err != nil {
		t.Fatal(err)
	}
	parent.End()

	statement := execSpan(t, exp)
	found := 0
	for _, dp := range durationData(t, reader) {
		for _, ex := range dp.Exemplars {
			found++
			if got, want := hex.EncodeToString(ex.SpanID), statement.SpanContext.SpanID().String(); got != want {
				t.Errorf("exemplar span = %s, want the statement span %s (the parent is %s)", got, want, parent.SpanContext().SpanID())
			}
			if got, want := hex.EncodeToString(ex.TraceID), statement.SpanContext.TraceID().String(); got != want {
				t.Errorf("exemplar trace = %s, want %s", got, want)
			}
		}
	}
	if found != 1 {
		t.Errorf("%d exemplars on db.client.operation.duration, want 1", found)
	}
}

// The meters XSAM gets drop its duration histogram and pass every other
// instrument through unchanged.
func TestNoDurationMeterPassThrough(t *testing.T) {
	reader := sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	t.Cleanup(func() { _ = mp.Shutdown(context.Background()) })
	meter := noDurationMeterProvider{mp: mp}.Meter("github.com/XSAM/otelsql")
	ctx := context.Background()

	other, err := meter.Float64Histogram("other.duration")
	if err != nil {
		t.Fatal(err)
	}
	other.Record(ctx, 1, metric.WithAttributes(semconv.DBOperationName("kept")))
	counter, err := meter.Int64Counter("db.sql.calls")
	if err != nil {
		t.Fatal(err)
	}
	counter.Add(ctx, 1, metric.WithAttributes(semconv.DBOperationName("kept")))
	duration, err := meter.Float64Histogram(operationDurationName)
	if err != nil {
		t.Fatal(err)
	}
	duration.Record(ctx, 0.5, metric.WithAttributes(semconv.DBOperationName("sql.conn.query")))

	var rm metricdata.ResourceMetrics
	if err := reader.Collect(ctx, &rm); err != nil {
		t.Fatal(err)
	}
	got := map[string]attribute.Set{}
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			switch d := m.Data.(type) {
			case metricdata.Histogram[float64]:
				got[m.Name] = d.DataPoints[0].Attributes
			case metricdata.Sum[int64]:
				got[m.Name] = d.DataPoints[0].Attributes
			}
		}
	}
	if len(got) != 2 {
		t.Errorf("metrics = %v, want other.duration and db.sql.calls only", got)
	}
	for _, name := range []string{"other.duration", "db.sql.calls"} {
		if set := got[name]; !set.HasValue(semconv.DBOperationNameKey) {
			t.Errorf("%s = %v, want it unchanged", name, set.ToSlice())
		}
	}
}

// failingHistProvider's meters cannot create a histogram.
type failingHistProvider struct{ noop.MeterProvider }

func (failingHistProvider) Meter(string, ...metric.MeterOption) metric.Meter {
	return failingHistMeter{}
}

type failingHistMeter struct{ noop.Meter }

func (failingHistMeter) Float64Histogram(string, ...metric.Float64HistogramOption) (metric.Float64Histogram, error) {
	return nil, errors.New("boom")
}

// A duration instrument that cannot be created is reported and the database
// calls go on. (Before, XSAM kept a nil instrument and the first call
// panicked.)
func TestDurationInstrumentErrorIsReported(t *testing.T) {
	prev := otel.GetMeterProvider()
	otel.SetMeterProvider(failingHistProvider{})
	t.Cleanup(func() { otel.SetMeterProvider(prev) })
	buf := captureDiag(t)
	db := openFake(t, WithDBNamespace("orders"))
	if out := buf.String(); strings.Count(out, "\n") != 1 || !strings.Contains(out, operationDurationName) || !strings.Contains(out, "boom") {
		t.Errorf("diagnostics = %q, want one line with the instrument and the error", out)
	}
	if _, err := db.ExecContext(context.Background(), "ok"); err != nil {
		t.Fatal(err)
	}
}
