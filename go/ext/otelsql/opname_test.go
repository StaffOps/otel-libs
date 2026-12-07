package otelsql

import (
	"context"
	"errors"
	"testing"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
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

// The wrapper keeps the measurement's context: the exemplar is the span the
// measurement was taken in (A43 unchanged).
func TestDurationMetricKeepsExemplarContext(t *testing.T) {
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

	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	spanIDs := map[string]bool{}
	for _, s := range exp.GetSpans() {
		spanIDs[s.SpanContext.SpanID().String()] = true
	}
	found := 0
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			h, isHist := m.Data.(metricdata.Histogram[float64])
			if !isHist || m.Name != operationDurationName {
				continue
			}
			for _, dp := range h.DataPoints {
				for _, ex := range dp.Exemplars {
					found++
					if got := string(ex.TraceID); len(got) == 0 {
						t.Error("exemplar without trace id")
					}
					var sid [8]byte
					copy(sid[:], ex.SpanID)
					if !spanIDs[spanIDString(sid)] {
						t.Errorf("exemplar span %x is not a recorded span", ex.SpanID)
					}
				}
			}
		}
	}
	if found == 0 {
		t.Error("no exemplar on db.client.operation.duration")
	}
}

func spanIDString(b [8]byte) string {
	const hex = "0123456789abcdef"
	out := make([]byte, 16)
	for i, c := range b {
		out[2*i], out[2*i+1] = hex[c>>4], hex[c&0x0f]
	}
	return string(out)
}

// A meter of the wrapped provider passes every other instrument, and a
// measurement without db.operation.name, through unchanged.
func TestNoOperationNameMeterPassThrough(t *testing.T) {
	reader := sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	t.Cleanup(func() { _ = mp.Shutdown(context.Background()) })
	meter := noOperationNameMeterProvider{mp: mp}.Meter("github.com/XSAM/otelsql")
	ctx := context.Background()

	other, err := meter.Float64Histogram("other.duration")
	if err != nil {
		t.Fatal(err)
	}
	if _, wrapped := other.(noOperationNameHistogram); wrapped {
		t.Error("another histogram is wrapped")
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
	duration.Record(ctx, 0.5, metric.WithAttributes(semconv.DBSystemNameSQLite))
	duration.Record(ctx, 0.25, metric.WithAttributes(semconv.DBSystemNameSQLite, semconv.DBOperationName("sql.rows")))
	duration.Record(ctx, 0.125)

	var rm metricdata.ResourceMetrics
	if err := reader.Collect(ctx, &rm); err != nil {
		t.Fatal(err)
	}
	byName := map[string][]attribute.Set{}
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			switch d := m.Data.(type) {
			case metricdata.Histogram[float64]:
				for _, dp := range d.DataPoints {
					byName[m.Name] = append(byName[m.Name], dp.Attributes)
				}
			case metricdata.Sum[int64]:
				for _, dp := range d.DataPoints {
					byName[m.Name] = append(byName[m.Name], dp.Attributes)
				}
			}
		}
	}
	for _, name := range []string{"other.duration", "db.sql.calls"} {
		if len(byName[name]) != 1 || !byName[name][0].HasValue(semconv.DBOperationNameKey) {
			t.Errorf("%s points = %v, want one with db.operation.name", name, byName[name])
		}
	}
	// sql.rows is not a statement method (dropped, R5); the measurement without
	// a method passes through, as does the empty set.
	if got := len(byName[operationDurationName]); got != 2 {
		t.Fatalf("duration series = %d, want 2: %v", got, byName[operationDurationName])
	}
	for _, s := range byName[operationDurationName] {
		if s.HasValue(semconv.DBOperationNameKey) {
			t.Errorf("duration series keeps db.operation.name: %v", s.ToSlice())
		}
	}
}

type failingHistMeter struct{ metric.Meter }

func (failingHistMeter) Float64Histogram(string, ...metric.Float64HistogramOption) (metric.Float64Histogram, error) {
	return nil, errors.New("boom")
}

// An instrument error is returned as is, never wrapped.
func TestNoOperationNameMeterReturnsErrors(t *testing.T) {
	m := noOperationNameMeter{Meter: failingHistMeter{}}
	h, err := m.Float64Histogram(operationDurationName)
	if err == nil || h != nil {
		t.Errorf("got %v, %v; want nil, error", h, err)
	}
}

// Owner rulings R5 and R6 (2026-12-01): only statement methods are measured,
// and error.type is the response status code, else _OTHER.
func TestStatementMethodsOnlyAndCodeAsErrorType(t *testing.T) {
	reader := sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	t.Cleanup(func() { _ = mp.Shutdown(context.Background()) })
	duration, err := noOperationNameMeterProvider{mp: mp}.Meter("github.com/XSAM/otelsql").Float64Histogram(operationDurationName)
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	sys := semconv.DBSystemNameSQLite
	for _, m := range []string{"sql.connector.connect", "sql.conn.ping", "sql.conn.prepare", "sql.conn.begin_tx",
		"sql.conn.reset_session", "sql.tx.commit", "sql.tx.rollback", "sql.rows"} {
		duration.Record(ctx, 1, metric.WithAttributes(sys, semconv.DBOperationName(m)))
	}
	duration.Record(ctx, 1, metric.WithAttributes(sys, semconv.DBOperationName("sql.conn.exec"), errSkipMarker))
	for _, m := range []string{"sql.conn.query", "sql.conn.exec", "sql.stmt.query", "sql.stmt.exec"} {
		duration.Record(ctx, 1, metric.WithAttributes(sys, semconv.DBOperationName(m)))
	}
	duration.Record(ctx, 1, metric.WithAttributes(sys, semconv.DBOperationName("sql.conn.exec"),
		semconv.DBResponseStatusCode("23505"), semconv.ErrorTypeKey.String("*pgconn.PgError")))
	duration.Record(ctx, 1, metric.WithAttributes(sys, semconv.DBOperationName("sql.conn.query"),
		semconv.ErrorTypeKey.String("*errors.errorString")))

	var rm metricdata.ResourceMetrics
	if err := reader.Collect(ctx, &rm); err != nil {
		t.Fatal(err)
	}
	counts := map[string]uint64{}
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			for _, dp := range m.Data.(metricdata.Histogram[float64]).DataPoints {
				et, _ := dp.Attributes.Value(semconv.ErrorTypeKey)
				counts[et.AsString()] += dp.Count
				if dp.Attributes.HasValue(semconv.DBOperationNameKey) || dp.Attributes.HasValue(errSkipMarker.Key) {
					t.Errorf("point keeps an internal or operation key: %v", dp.Attributes.ToSlice())
				}
			}
		}
	}
	want := map[string]uint64{"": 4, "23505": 1, "_OTHER": 1}
	if len(counts) != len(want) || counts[""] != 4 || counts["23505"] != 1 || counts["_OTHER"] != 1 {
		t.Errorf("counts by error.type = %v, want %v", counts, want)
	}
}
