package otelsql

// specs/semconv-v1.45 SV-D7, SV6 and SV12 (contract task A43): one span and
// one duration point per statement, recorded in the span's context; spans of
// prepare, rows and connect only when they fail.

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"runtime"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/XSAM/otelsql"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	metricnoop "go.opentelemetry.io/otel/metric/noop"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	tracenoop "go.opentelemetry.io/otel/trace/noop"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

// scriptDriver is a driver whose answers a test sets per call. It has a
// driver.DriverContext, as go-sql-driver/mysql and pgx do. Registered once as
// "mysql" (the name that turns on the MySQL rule; this module has no real
// MySQL driver) and once under a neutral name.
type scriptDriver struct{ s *script }

type script struct {
	connect  func(context.Context) error
	exec     func(context.Context, string, []driver.NamedValue) error
	prepare  func(context.Context) error
	stmtExec func(context.Context) error
	fetch    func(row int) error // nil error: a row; io.EOF: the end
	rowsEnd  error
}

const scriptDriverName = "otelsql-test-script"

var (
	mysqlScript  = &script{}
	otherScript  = &script{}
	scriptByName = map[string]*script{"mysql": mysqlScript, scriptDriverName: otherScript}
)

func init() {
	sql.Register("mysql", scriptDriver{mysqlScript})
	sql.Register(scriptDriverName, scriptDriver{otherScript})
}

func (d scriptDriver) Open(string) (driver.Conn, error) { return nil, errors.New("unused") }
func (d scriptDriver) OpenConnector(string) (driver.Connector, error) {
	return scriptConnector(d), nil
}

type scriptConnector struct{ s *script }

func (c scriptConnector) Driver() driver.Driver { return scriptDriver(c) }
func (c scriptConnector) Connect(ctx context.Context) (driver.Conn, error) {
	if c.s.connect != nil {
		if err := c.s.connect(ctx); err != nil {
			return nil, err
		}
	}
	return scriptConn(c), nil
}

type scriptConn struct{ s *script }

func (c scriptConn) Close() error                        { return nil }
func (c scriptConn) Begin() (driver.Tx, error)           { return scriptTx{}, nil }
func (c scriptConn) Prepare(string) (driver.Stmt, error) { return nil, errors.New("unused") }
func (c scriptConn) ResetSession(context.Context) error  { return nil }
func (c scriptConn) PrepareContext(ctx context.Context, _ string) (driver.Stmt, error) {
	if c.s.prepare != nil {
		if err := c.s.prepare(ctx); err != nil {
			return nil, err
		}
	}
	return scriptStmt(c), nil
}

func (c scriptConn) ExecContext(ctx context.Context, q string, args []driver.NamedValue) (driver.Result, error) {
	if c.s.exec != nil {
		if err := c.s.exec(ctx, q, args); err != nil {
			return nil, err
		}
	}
	return driver.RowsAffected(1), nil
}

func (c scriptConn) QueryContext(ctx context.Context, q string, args []driver.NamedValue) (driver.Rows, error) {
	if _, err := c.ExecContext(ctx, q, args); err != nil {
		return nil, err
	}
	return &scriptRows{s: c.s}, nil
}

type scriptTx struct{}

func (scriptTx) Commit() error   { return nil }
func (scriptTx) Rollback() error { return nil }

type scriptStmt struct{ s *script }

func (scriptStmt) Close() error                               { return nil }
func (scriptStmt) NumInput() int                              { return -1 }
func (scriptStmt) Exec([]driver.Value) (driver.Result, error) { return nil, errors.New("unused") }
func (scriptStmt) Query([]driver.Value) (driver.Rows, error)  { return nil, errors.New("unused") }
func (st scriptStmt) ExecContext(ctx context.Context, _ []driver.NamedValue) (driver.Result, error) {
	if st.s.stmtExec != nil {
		if err := st.s.stmtExec(ctx); err != nil {
			return nil, err
		}
	}
	return driver.RowsAffected(1), nil
}

func (st scriptStmt) QueryContext(ctx context.Context, a []driver.NamedValue) (driver.Rows, error) {
	if _, err := st.ExecContext(ctx, a); err != nil {
		return nil, err
	}
	return &scriptRows{s: st.s}, nil
}

type scriptRows struct {
	s   *script
	row int
}

func (*scriptRows) Columns() []string { return []string{"id"} }
func (r *scriptRows) Close() error    { return r.s.rowsEnd }
func (r *scriptRows) Next(dest []driver.Value) error {
	r.row++
	dest[0] = int64(r.row)
	if r.s.fetch != nil {
		return r.s.fetch(r.row)
	}
	if r.row > 2 {
		return io.EOF
	}
	return nil
}

// TestDriverContext pins the span the driver finds in its context: its own only
// where the span starts with the call (B55).
func TestDriverContext(t *testing.T) {
	for _, tt := range []struct {
		driver string
		own    map[string]bool
	}{
		{"mysql", map[string]bool{"connect": false, "exec": false, "prepare": false, "stmt": true}},
		{scriptDriverName, map[string]bool{"connect": false, "exec": true, "prepare": false, "stmt": true}},
	} {
		t.Run(tt.driver, func(t *testing.T) {
			exp, _ := useSampler(t, sdktrace.AlwaysSample())
			seen := map[string]trace.SpanID{}
			note := func(call string) func(context.Context) error {
				return func(ctx context.Context) error {
					seen[call] = trace.SpanContextFromContext(ctx).SpanID()
					return nil
				}
			}
			db := openScript(t, tt.driver, script{
				connect: note("connect"), prepare: note("prepare"), stmtExec: note("stmt"),
				exec: func(ctx context.Context, _ string, _ []driver.NamedValue) error { return note("exec")(ctx) },
			})
			ctx, parent := otel.Tracer("app").Start(context.Background(), "parent")
			if _, err := db.ExecContext(ctx, "DELETE FROM direct"); err != nil {
				t.Fatal(err)
			}
			st, err := db.PrepareContext(ctx, "DELETE FROM prepared")
			if err != nil {
				t.Fatal(err)
			}
			defer st.Close()
			if _, err := st.ExecContext(ctx); err != nil {
				t.Fatal(err)
			}
			ids := map[string]trace.SpanID{}
			for _, s := range exp.GetSpans() {
				ids[s.Name] = s.SpanContext.SpanID()
			}
			own := map[string]trace.SpanID{"exec": ids["DELETE direct"], "stmt": ids["DELETE prepared"]}
			for call, isOwn := range tt.own {
				want := parent.SpanContext().SpanID()
				if isOwn {
					want = own[call]
				}
				if got := seen[call]; !want.IsValid() || got != want {
					t.Errorf("%s: the driver's context has span %s, want %s (own span: %v)", call, got, want, isOwn)
				}
			}
		})
	}
}

// countingDriver counts OpenConnector.
type countingDriver struct {
	scriptDriver
	opened *int
	fail   error
}

var (
	connectorsOpened int
	counting         = &countingDriver{scriptDriver: scriptDriver{&script{}}, opened: &connectorsOpened}
)

func init() { sql.Register("otelsql-test-counting", counting) }

type countingConnector struct {
	driver.Connector
	d *countingDriver
}

func (c countingConnector) Driver() driver.Driver { return c.d }

func (d *countingDriver) OpenConnector(dsn string) (driver.Connector, error) {
	*d.opened++
	if d.fail != nil && *d.opened > 1 {
		return nil, d.fail
	}
	c, err := d.scriptDriver.OpenConnector(dsn)
	return countingConnector{c, d}, err
}

// Open builds as many connectors as otelsql.Open (sql.Open makes the first one
// to reach the driver) and gives the same db.Driver().
func TestOpenConnectorCalls(t *testing.T) {
	upstream, err := otelsql.Open("otelsql-test-counting", "x")
	if err != nil {
		t.Fatal(err)
	}
	defer upstream.Close()
	want := connectorsOpened
	connectorsOpened = 0
	db, closeDB, err := Open("otelsql-test-counting", "x", WithDBNamespace("orders"))
	if err != nil {
		t.Fatal(err)
	}
	defer closeDB()
	if connectorsOpened != want || want != 2 {
		t.Errorf("%d connectors opened, otelsql.Open opens %d", connectorsOpened, want)
	}
	if got, want := fmt.Sprintf("%T", db.Driver()), fmt.Sprintf("%T", upstream.Driver()); got != want {
		t.Errorf("db.Driver() = %s, want %s", got, want)
	}
	connectorsOpened, counting.fail = 0, errors.New("bad dsn")
	defer func() { counting.fail = nil }()
	if _, _, err := Open("otelsql-test-counting", "x", WithDBNamespace("orders")); err != counting.fail {
		t.Errorf("error = %v, want the driver's", err)
	}
}

func openScript(t testing.TB, name string, s script) *sql.DB {
	t.Helper()
	*scriptByName[name] = s
	db, closeDB, err := Open(name, "u@tcp(h)/orders", WithDBNamespace("orders"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = closeDB() })
	return db
}

// skipWithArgs is go-sql-driver/mysql without interpolateParams: named
// parameters are refused before driver.ErrSkip is considered.
func skipWithArgs(_ context.Context, _ string, args []driver.NamedValue) error {
	for _, a := range args {
		if a.Name != "" {
			return errors.New("named parameters are not supported")
		}
	}
	if len(args) > 0 {
		return driver.ErrSkip
	}
	return nil
}

// durationData returns the data points of db.client.operation.duration and
// checks that only the helper's scope has any, with its schema URL.
func durationData(t testing.TB, reader *sdkmetric.ManualReader) []metricdata.HistogramDataPoint[float64] {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	var out []metricdata.HistogramDataPoint[float64]
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			if h, ok := m.Data.(metricdata.Histogram[float64]); ok && m.Name == operationDurationName {
				if sm.Scope.Name != "StaffOps.OtelHelper.Sql" || sm.Scope.SchemaURL != "https://opentelemetry.io/schemas/1.45.0" {
					t.Errorf("duration scope = %q %q", sm.Scope.Name, sm.Scope.SchemaURL)
				}
				out = append(out, h.DataPoints...)
			}
		}
	}
	return out
}

// pointCounts is the number of points per error.type ("" = success).
func pointCounts(t testing.TB, reader *sdkmetric.ManualReader) map[string]uint64 {
	t.Helper()
	got := map[string]uint64{}
	for _, dp := range durationData(t, reader) {
		et, _ := dp.Attributes.Value("error.type")
		got[et.AsString()] += dp.Count
	}
	return got
}

// useSampler installs providers like installProviders, with a sampler.
func useSampler(t testing.TB, sampler sdktrace.Sampler) (*tracetest.InMemoryExporter, *sdkmetric.ManualReader) {
	t.Helper()
	exp := tracetest.NewInMemoryExporter()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp), sdktrace.WithSampler(sampler))
	reader := sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	useProviders(t, tp, mp)
	return exp, reader
}

func useProviders(t testing.TB, tp trace.TracerProvider, mp metric.MeterProvider) {
	t.Helper()
	prevTP, prevMP := otel.GetTracerProvider(), otel.GetMeterProvider()
	otel.SetTracerProvider(tp)
	otel.SetMeterProvider(mp)
	t.Cleanup(func() { otel.SetTracerProvider(prevTP); otel.SetMeterProvider(prevMP) })
}

func spanNames(exp *tracetest.InMemoryExporter) []string {
	var out []string
	for _, s := range exp.GetSpans() {
		out = append(out, s.Name)
	}
	return out
}

type dbCase struct {
	name, driver string
	s            script
	call         func(context.Context, *sql.DB) error
	failed       bool
	spans        []string          // sampled, in the order they end
	errorSpans   int               // of spans, those with status ERROR
	points       map[string]uint64 // per error.type
	records      int
	code         string // of the ERROR span
}

const (
	insert = "INSERT INTO orders (id) VALUES (?)"
	sel    = "SELECT id FROM orders"
)

func execArg(ctx context.Context, db *sql.DB) error {
	_, err := db.ExecContext(ctx, insert, 1)
	return err
}

func readAll(ctx context.Context, db *sql.DB, q string, args ...any) error {
	rows, err := db.QueryContext(ctx, q, args...)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var id int
		if err := rows.Scan(&id); err != nil {
			return err
		}
	}
	return rows.Err()
}

func dbCases() []dbCase {
	ok, one := map[string]uint64{"": 1}, func(et string) map[string]uint64 { return map[string]uint64{et: 1} }
	fails := func(err error) func(context.Context) error { return func(context.Context) error { return err } }
	execFails := func(err error) func(context.Context, string, []driver.NamedValue) error {
		return func(context.Context, string, []driver.NamedValue) error { return err }
	}
	no1146 := &MySQLError{Number: 1146, Message: "Table 'x.secret' doesn't exist"}
	return []dbCase{
		{name: "exec", driver: scriptDriverName, call: execArg, spans: []string{"INSERT orders"}, points: ok},
		{name: "query and rows", driver: scriptDriverName,
			call:  func(ctx context.Context, db *sql.DB) error { return readAll(ctx, db, sel, 1) },
			spans: []string{"SELECT orders"}, points: ok},
		{name: "mysql exec without arguments", driver: "mysql", s: script{exec: skipWithArgs},
			call: func(ctx context.Context, db *sql.DB) error {
				_, err := db.ExecContext(ctx, "DELETE FROM orders")
				return err
			},
			spans: []string{"DELETE orders"}, points: ok},
		{name: "mysql exec skipped", driver: "mysql", s: script{exec: skipWithArgs}, call: execArg,
			spans: []string{"INSERT orders"}, points: ok},
		{name: "mysql query skipped", driver: "mysql", s: script{exec: skipWithArgs},
			call:  func(ctx context.Context, db *sql.DB) error { return readAll(ctx, db, sel+" WHERE id = ?", 1) },
			spans: []string{"SELECT orders"}, points: ok},
		// The driver decides, not the argument count: with interpolateParams on it runs the call.
		{name: "mysql exec with arguments not skipped", driver: "mysql", call: execArg,
			spans: []string{"INSERT orders"}, points: ok},
		{name: "mysql refuses the arguments before it would skip", driver: "mysql", s: script{exec: skipWithArgs},
			call: func(ctx context.Context, db *sql.DB) error {
				_, err := db.ExecContext(ctx, insert, sql.Named("id", 1))
				return err
			},
			failed: true, spans: []string{"INSERT orders"}, errorSpans: 1, points: one("_OTHER"), records: 1},
		{name: "mysql failed statement", driver: "mysql", s: script{exec: execFails(no1146)}, call: execArg,
			failed: true, spans: []string{"INSERT orders"}, errorSpans: 1, points: one("1146"), records: 1, code: "1146"},
		{name: "mysql rejected prepare", driver: "mysql", s: script{exec: skipWithArgs, prepare: fails(no1146)}, call: execArg,
			failed: true, spans: []string{"INSERT orders"}, errorSpans: 1, points: one("1146"), records: 1, code: "1146"},
		// The accepted residual of Q10: the skipped attempt's span, unmarked.
		{name: "another driver skips", driver: scriptDriverName, s: script{exec: skipWithArgs}, call: execArg,
			spans: []string{"INSERT orders", "INSERT orders"}, points: ok},
		{name: "wrapped ErrSkip is returned to the application", driver: "mysql",
			s: script{exec: execFails(fmt.Errorf("proxy: %w", driver.ErrSkip))}, call: execArg,
			failed: true, spans: []string{"INSERT orders"}, errorSpans: 1, points: one("_OTHER"), records: 1},
		{name: "ErrSkip from a statement is returned to the application", driver: scriptDriverName,
			s: script{stmtExec: fails(driver.ErrSkip), exec: skipWithArgs}, call: execArg,
			failed: true, spans: []string{"INSERT orders", "INSERT orders"}, errorSpans: 1, points: one("_OTHER"), records: 1},
		{name: "explicit prepare and two executions", driver: scriptDriverName,
			call: func(ctx context.Context, db *sql.DB) error {
				st, err := db.PrepareContext(ctx, insert)
				if err != nil {
					return err
				}
				defer st.Close()
				_, e1 := st.ExecContext(ctx, 1)
				_, e2 := st.ExecContext(ctx, 2)
				return errors.Join(e1, e2)
			},
			spans: []string{"INSERT orders", "INSERT orders"}, points: map[string]uint64{"": 2}},
		{name: "explicit prepare fails", driver: scriptDriverName, s: script{prepare: fails(&pgError{"42P01"})},
			call: func(ctx context.Context, db *sql.DB) error {
				_, err := db.PrepareContext(ctx, insert)
				return err
			},
			failed: true, spans: []string{"INSERT orders"}, errorSpans: 1, points: one("42P01"), records: 1, code: "42P01"},
		{name: "fetch fails", driver: scriptDriverName,
			s: script{fetch: func(row int) error {
				if row == 2 {
					return &pgError{"57014"}
				}
				return nil
			}},
			call:   func(ctx context.Context, db *sql.DB) error { return readAll(ctx, db, sel) },
			failed: true, spans: []string{"SELECT orders", "sql.rows"}, errorSpans: 1, points: ok, records: 1, code: "57014"},
		{name: "fetch and close report the same error", driver: scriptDriverName,
			s:      func() script { e := &pgError{"57014"}; return script{fetch: func(int) error { return e }, rowsEnd: e} }(),
			call:   func(ctx context.Context, db *sql.DB) error { return readAll(ctx, db, sel) },
			failed: true, spans: []string{"SELECT orders", "sql.rows"}, errorSpans: 1, points: ok, records: 1, code: "57014"},
		// modernc.org/sqlite returns a new value from Close.
		{name: "fetch and close report equal errors", driver: scriptDriverName,
			s:      script{fetch: func(int) error { return &pgError{"57014"} }, rowsEnd: &pgError{"57014"}},
			call:   func(ctx context.Context, db *sql.DB) error { return readAll(ctx, db, sel) },
			failed: true, spans: []string{"SELECT orders", "sql.rows"}, errorSpans: 1, points: ok, records: 1, code: "57014"},
		{name: "connect fails", driver: scriptDriverName, s: script{connect: fails(errors.New("connection refused"))}, call: execArg,
			failed: true, spans: []string{"sql.connector.connect"}, errorSpans: 1, points: map[string]uint64{}, records: 1},
		{name: "transaction", driver: scriptDriverName,
			call: func(ctx context.Context, db *sql.DB) error {
				tx, err := db.BeginTx(ctx, nil)
				if err != nil {
					return err
				}
				if _, err := tx.ExecContext(ctx, insert, 1); err != nil {
					return err
				}
				return tx.Commit()
			},
			spans: []string{"sql.conn.begin_tx", "INSERT orders", "sql.tx.commit"}, points: ok},
		// The ERROR record of a cancellation is left out (ADR-014).
		{name: "cancelled in the driver", driver: scriptDriverName, s: script{exec: execFails(context.Canceled)}, call: execArg,
			failed: true, spans: []string{"INSERT orders"}, errorSpans: 1, points: one("_OTHER")},
		{name: "deadline in the driver", driver: "mysql", s: script{exec: execFails(context.DeadlineExceeded)}, call: execArg,
			failed: true, spans: []string{"INSERT orders"}, errorSpans: 1, points: one("_OTHER"), records: 1},
		// Accepted gap (Q10): one span and point per attempt. database/sql tries three times.
		{name: "ErrBadConn attempts", driver: scriptDriverName, s: script{exec: execFails(driver.ErrBadConn)}, call: execArg,
			failed: true, spans: []string{"INSERT orders", "INSERT orders", "INSERT orders"}, errorSpans: 3,
			points: map[string]uint64{"_OTHER": 3}, records: 3},
	}
}

func TestSpansPointsAndRecordsPerCall(t *testing.T) {
	remote := trace.ContextWithRemoteSpanContext(context.Background(), trace.NewSpanContext(trace.SpanContextConfig{
		TraceID: trace.TraceID{1}, SpanID: trace.SpanID{2}, Remote: true,
	}))
	for _, mode := range []struct {
		name    string
		ctx     context.Context
		sampled bool
	}{{"sampled", context.Background(), true}, {"unsampled remote parent", remote, false}} {
		for _, tt := range dbCases() {
			t.Run(mode.name+"/"+tt.name, func(t *testing.T) {
				exp, reader := useSampler(t, sdktrace.ParentBased(sdktrace.AlwaysSample()))
				db := openScript(t, tt.driver, tt.s)
				read := captureStdout(t)
				err := tt.call(mode.ctx, db)
				records := read()
				if (err != nil) != tt.failed {
					t.Fatalf("error = %v, want failed=%v", err, tt.failed)
				}
				if got := pointCounts(t, reader); !equalCounts(got, tt.points) {
					t.Errorf("points by error.type = %v, want %v", got, tt.points)
				}
				if len(records) != tt.records {
					t.Errorf("%d correlated records, want %d: %v", len(records), tt.records, records)
				}
				if !mode.sampled {
					if n := len(exp.GetSpans()); n != 0 {
						t.Errorf("%d spans exported under an unsampled parent", n)
					}
					for _, r := range records {
						if r["trace_id"] != (trace.TraceID{1}).String() || r["span_id"] == (trace.SpanID{2}).String() {
							t.Errorf("record ids = %v/%v, want the trace and the database span", r["trace_id"], r["span_id"])
						}
					}
					return
				}
				if got := spanNames(exp); !slices.Equal(got, tt.spans) {
					t.Errorf("spans = %q, want %q", got, tt.spans)
				}
				checkSpans(t, exp, tt, records)
			})
		}
	}
}

func equalCounts(a, b map[string]uint64) bool {
	if len(a) != len(b) {
		return false
	}
	for k, v := range a {
		if b[k] != v {
			return false
		}
	}
	return true
}

func checkSpans(t *testing.T, exp *tracetest.InMemoryExporter, tt dbCase, records []map[string]any) {
	t.Helper()
	recordSpans := map[any]bool{}
	for _, r := range records {
		recordSpans[r["span_id"]] = true
	}
	failed := failedSpans(exp)
	if len(failed) != tt.errorSpans {
		t.Errorf("%d ERROR spans, want %d", len(failed), tt.errorSpans)
	}
	for _, s := range exp.GetSpans() {
		set := attribute.NewSet(s.Attributes...)
		if s.SpanKind != trace.SpanKindClient || set.HasValue(noticeKey) {
			t.Errorf("%s: kind %v, attributes %v", s.Name, s.SpanKind, s.Attributes)
		}
		if v, _ := set.Value("db.namespace"); v.AsString() != "orders" {
			t.Errorf("%s: db.namespace = %q", s.Name, v.AsString())
		}
		if v, ok := set.Value("db.query.summary"); ok != !strings.HasPrefix(s.Name, "sql.") || ok && v.AsString() != s.Name {
			t.Errorf("%s: db.query.summary = %q (%v)", s.Name, v.AsString(), ok)
		}
		for _, v := range spanText(s) {
			if strings.Contains(v, "secret") {
				t.Errorf("%s carries the error text: %q", s.Name, v)
			}
		}
	}
	for _, s := range failed {
		set := attribute.NewSet(s.Attributes...)
		if len(s.Events) != 1 {
			t.Errorf("%s: %d events, want one exception", s.Name, len(s.Events))
		}
		if v, _ := set.Value("db.response.status_code"); v.AsString() != tt.code {
			t.Errorf("%s: status code = %q, want %q", s.Name, v.AsString(), tt.code)
		}
		if tt.records > 0 && !recordSpans[s.SpanContext.SpanID().String()] {
			t.Errorf("%s: no record names the span", s.Name)
		}
	}
}

// capturingHistogram notes the span each point is recorded in.
type capturingHistogram struct {
	metricnoop.Float64Histogram
	spans *[]trace.SpanContext
}

func (h capturingHistogram) Record(ctx context.Context, _ float64, _ ...metric.RecordOption) {
	*h.spans = append(*h.spans, trace.SpanContextFromContext(ctx))
}

type capturingMeterProvider struct {
	metricnoop.MeterProvider
	spans *[]trace.SpanContext
}

func (p capturingMeterProvider) Meter(string, ...metric.MeterOption) metric.Meter {
	return capturingMeter{spans: p.spans}
}

type capturingMeter struct {
	metricnoop.Meter
	spans *[]trace.SpanContext
}

func (m capturingMeter) Float64Histogram(string, ...metric.Float64HistogramOption) (metric.Float64Histogram, error) {
	return capturingHistogram{spans: m.spans}, nil
}

// samplerSpy sees the name of every span the SDK creates, sampled or not.
type samplerSpy struct {
	sdktrace.Sampler
	names *[]string
}

func (s samplerSpy) ShouldSample(p sdktrace.SamplingParameters) sdktrace.SamplingResult {
	*s.names = append(*s.names, p.Name)
	return s.Sampler.ShouldSample(p)
}

// Every point is recorded in the context of its own database span, sampled or
// not.
func TestPointIsRecordedInTheSpanContext(t *testing.T) {
	for _, sampled := range []bool{true, false} {
		for _, tt := range dbCases() {
			t.Run(fmt.Sprintf("sampled=%v/%s", sampled, tt.name), func(t *testing.T) {
				sampler := sdktrace.NeverSample()
				if sampled {
					sampler = sdktrace.AlwaysSample()
				}
				var points []trace.SpanContext
				var started []string
				exp := tracetest.NewInMemoryExporter()
				tp := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp), sdktrace.WithSampler(samplerSpy{sampler, &started}))
				useProviders(t, tp, capturingMeterProvider{spans: &points})
				db := openScript(t, tt.driver, tt.s)
				read := captureStdout(t)
				ctx, parent := tp.Tracer("app").Start(context.Background(), "parent")
				_ = tt.call(ctx, db)
				read()

				want := 0
				for _, n := range tt.points {
					want += int(n)
				}
				if len(points) != want {
					t.Fatalf("%d points, want %d", len(points), want)
				}
				seen := map[trace.SpanID]bool{}
				for _, sc := range points {
					if !sc.IsValid() || sc.TraceID() != parent.SpanContext().TraceID() || sc.IsSampled() != sampled {
						t.Errorf("point recorded with %v", sc)
					}
					if sc.SpanID() == parent.SpanContext().SpanID() || seen[sc.SpanID()] {
						t.Errorf("point recorded in the parent's or another statement's span")
					}
					seen[sc.SpanID()] = true
				}
				for _, s := range exp.GetSpans() {
					delete(seen, s.SpanContext.SpanID())
				}
				if sampled && len(seen) != 0 {
					t.Errorf("points of spans that were not exported: %v", seen)
				}
				// The sampler gets the final name of the spans that exist, and no other.
				if !slices.Equal(slices.Sorted(slices.Values(started[1:])), slices.Sorted(slices.Values(tt.spans))) {
					t.Errorf("the sampler saw %q, want %q", started[1:], tt.spans)
				}
			})
		}
	}
}

// With the trace_based filter (the SDK default) a sampled statement has an
// exemplar that names its span and an unsampled one has none.
func TestExemplarWithTheTraceBasedFilter(t *testing.T) {
	for _, driverName := range []string{"mysql", scriptDriverName} {
		for _, sampled := range []bool{true, false} {
			t.Run(fmt.Sprintf("%s sampled=%v", driverName, sampled), func(t *testing.T) {
				sampler := sdktrace.NeverSample()
				if sampled {
					sampler = sdktrace.AlwaysSample()
				}
				exp, reader := useSampler(t, sampler)
				s := script{}
				if driverName == "mysql" {
					s.exec = skipWithArgs
				}
				db := openScript(t, driverName, s)
				if err := execArg(context.Background(), db); err != nil {
					t.Fatal(err)
				}
				var ids []string
				for _, dp := range durationData(t, reader) {
					for _, ex := range dp.Exemplars {
						ids = append(ids, hex.EncodeToString(ex.SpanID))
					}
				}
				var want []string
				for _, s := range exp.GetSpans() {
					want = append(want, s.SpanContext.SpanID().String())
				}
				if !slices.Equal(ids, want) || sampled != (len(ids) == 1) {
					t.Errorf("exemplar spans = %v, exported spans = %v", ids, want)
				}
			})
		}
	}
}

// The instrument is the one users had: unit, description, buckets and labels.
func TestDurationInstrument(t *testing.T) {
	_, reader := useSampler(t, sdktrace.AlwaysSample())
	db := openScript(t, scriptDriverName, script{})
	if err := execArg(context.Background(), db); err != nil {
		t.Fatal(err)
	}
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			if m.Name == operationDurationName && (m.Unit != "s" || m.Description != "Duration of database client operations.") {
				t.Errorf("unit %q, description %q", m.Unit, m.Description)
			}
		}
	}
	dps := durationData(t, reader)
	if len(dps) != 1 {
		t.Fatalf("%d series, want 1", len(dps))
	}
	if want := []float64{0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10}; !slices.Equal(dps[0].Bounds, want) {
		t.Errorf("buckets = %v, want %v", dps[0].Bounds, want)
	}
	want := attribute.NewSet(attribute.String("db.system.name", "other_sql"), attribute.String("db.system", "other_sql"),
		attribute.String("db.namespace", "orders"), attribute.String("db.name", "orders"))
	if dps[0].Attributes != want {
		t.Errorf("labels = %v, want %v", dps[0].Attributes.ToSlice(), want.ToSlice())
	}
}

// A span that starts when the call returns covers the call.
func TestLateSpanCoversTheCall(t *testing.T) {
	const wait = 20 * time.Millisecond
	slow := func(context.Context, string, []driver.NamedValue) error { time.Sleep(wait); return nil }
	exp, reader := useSampler(t, sdktrace.AlwaysSample())
	db := openScript(t, "mysql", script{exec: slow})
	ctx, parent := otel.Tracer("app").Start(context.Background(), "parent")
	before := time.Now()
	if err := execArg(ctx, db); err != nil {
		t.Fatal(err)
	}
	after := time.Now()
	parent.End()
	s := exp.GetSpans()[0]
	if s.StartTime.Before(before) || s.EndTime.After(after) || s.EndTime.Sub(s.StartTime) < wait {
		t.Errorf("span %v to %v, call %v to %v", s.StartTime, s.EndTime, before, after)
	}
	if s.Parent.SpanID() != parent.SpanContext().SpanID() {
		t.Errorf("parent = %v", s.Parent.SpanID())
	}
	if dp := durationData(t, reader)[0]; dp.Sum < wait.Seconds() || dp.Sum > after.Sub(before).Seconds() {
		t.Errorf("point = %v s, the call took %v", dp.Sum, after.Sub(before))
	}
}

type panickyDriverError struct{}

func (panickyDriverError) Error() string { panic("Error") }
func (panickyDriverError) As(any) bool   { panic("As") }

// The driver's errors reach the application unchanged.
func TestDriverErrorsAreUnchanged(t *testing.T) {
	useSampler(t, sdktrace.AlwaysSample())
	read := captureStdout(t)
	defer read()
	cause := &pgError{"23505"}
	for _, name := range []string{"mysql", scriptDriverName} {
		db := openScript(t, name, script{exec: func(context.Context, string, []driver.NamedValue) error { return cause }})
		if err := execArg(context.Background(), db); err != error(cause) {
			t.Errorf("%s: error = %#v, want the driver's value", name, err)
		}
		db = openScript(t, name, script{exec: skipWithArgs, prepare: func(context.Context) error { return cause }})
		if err := execArg(context.Background(), db); err != error(cause) {
			t.Errorf("%s: prepare error = %#v, want the driver's value", name, err)
		}
	}
	if got := spanErrorAttributes(panickyDriverError{}); len(got) != 1 || got[0].Value.AsString() != "_OTHER" {
		t.Errorf("attributes of an error that panics = %v", got)
	}
	if got := errorIdentity(panickyDriverError{}); got != "otelsql.panickyDriverError: " {
		t.Errorf("identity of an error that panics = %q", got)
	}
}

// Two different failures of one Rows have two records on its one span, and the
// first decides the attributes.
func TestTwoFailuresOfOneRows(t *testing.T) {
	exp, _ := useSampler(t, sdktrace.AlwaysSample())
	read := captureStdout(t)
	tp := dbTracerProvider{TracerProvider: exclog.TracerProvider(otel.GetTracerProvider()), system: "postgresql",
		duration: newOperationDuration(otel.GetMeterProvider(), nil)}
	_, span := tp.Tracer("x").Start(context.Background(), encodeSpanName(otelsql.MethodRows, "sql.rows"))
	report := func(err error) { // as XSAM
		span.SetAttributes(errorNotice(err)...)
		span.RecordError(err)
		span.SetStatus(codes.Error, "")
	}
	report(&pgError{"22012"})
	report(&pgError{"22012"})
	report(&pgError{"57014"})
	report(&pgError{"57014"}) // equal to the last failure, not to the first
	span.End()
	if records := read(); len(records) != 2 {
		t.Errorf("%d records, want 2: %v", len(records), records)
	}
	s := exp.GetSpans()[0]
	set := attribute.NewSet(s.Attributes...)
	if v, _ := set.Value("error.type"); v.AsString() != "22012" || len(s.Events) != 2 {
		t.Errorf("error.type = %q, %d events; want the first failure's and 2", v.AsString(), len(s.Events))
	}
}

// A bad connection is replaced and the call repeated, as without the helper.
func TestErrBadConnIsRetried(t *testing.T) {
	_, reader := useSampler(t, sdktrace.AlwaysSample())
	for _, name := range []string{"mysql", scriptDriverName} {
		calls := 0
		db := openScript(t, name, script{exec: func(context.Context, string, []driver.NamedValue) error {
			if calls++; calls == 1 {
				return driver.ErrBadConn
			}
			return nil
		}})
		read := captureStdout(t)
		if err := execArg(context.Background(), db); err != nil || calls != 2 {
			t.Errorf("%s: error %v after %d calls, want success on the second", name, err, calls)
		}
		read()
	}
	if got := pointCounts(t, reader); !equalCounts(got, map[string]uint64{"": 2, "_OTHER": 2}) {
		t.Errorf("points = %v", got)
	}
}

// A driver panic is a failure: before, its span was Unset with the panic text
// in an SDK exception event, and its point was a success.
func TestDriverPanicIsAFailure(t *testing.T) {
	for _, value := range []any{"boom secret", errors.New("boom secret")} {
		for _, name := range []string{"mysql", scriptDriverName} {
			for _, sampled := range []bool{true, false} {
				t.Run(fmt.Sprintf("%T %s sampled=%v", value, name, sampled), func(t *testing.T) {
					sampler := sdktrace.NeverSample()
					if sampled {
						sampler = sdktrace.AlwaysSample()
					}
					exp, reader := useSampler(t, sampler)
					db := openScript(t, name, script{exec: func(context.Context, string, []driver.NamedValue) error { panic(value) }})
					read := captureStdout(t)
					var got any
					func() {
						defer func() { got = recover() }()
						_ = execArg(context.Background(), db)
					}()
					records := read()
					if got != value {
						t.Errorf("panic value = %v, want %v", got, value)
					}
					if p := pointCounts(t, reader); !equalCounts(p, map[string]uint64{"_OTHER": 1}) {
						t.Errorf("points = %v", p)
					}
					wantType := "string"
					if _, isErr := value.(error); isErr {
						wantType = "*errors.errorString"
					}
					if len(records) != 1 || records[0]["msg"] != "boom secret" || records[0]["exception.type"] != wantType {
						t.Errorf("records = %v", records)
					}
					if !sampled {
						return
					}
					if len(exp.GetSpans()) != 1 {
						t.Fatalf("spans = %v", spanNames(exp))
					}
					s := exp.GetSpans()[0]
					if s.Status.Code != codes.Error {
						t.Errorf("status = %v", s.Status)
					}
					assertTypeOnlyEvent(t, s, wantType)
					for _, v := range spanText(s) {
						if strings.Contains(v, "secret") {
							t.Errorf("span text %q", v)
						}
					}
				})
			}
		}
	}
}

// A panic is seen in connect, prepare and a prepared statement too, and not
// while rows are read: XSAM has no deferred End there.
func TestWhereADriverPanicIsSeen(t *testing.T) {
	boom := func(context.Context) error { panic("boom") }
	for _, tt := range []struct {
		name    string
		s       script
		span    string
		records int
		points  map[string]uint64
	}{
		{"connect", script{connect: boom}, "sql.connector.connect", 1, map[string]uint64{}},
		{"prepare", script{exec: skipWithArgs, prepare: boom}, "SELECT orders", 1, map[string]uint64{"_OTHER": 1}},
		{"statement", script{exec: skipWithArgs, stmtExec: boom}, "SELECT orders", 1, map[string]uint64{"_OTHER": 1}},
		{"rows", script{fetch: func(int) error { panic("boom") }}, "", 0, map[string]uint64{"": 1}},
	} {
		t.Run(tt.name, func(t *testing.T) {
			exp, reader := useSampler(t, sdktrace.AlwaysSample())
			db := openScript(t, "mysql", tt.s)
			read := captureStdout(t)
			var got any
			func() {
				defer func() { got = recover() }()
				_ = readAll(context.Background(), db, sel+" WHERE id = ?", 1)
			}()
			records := read()
			if got != "boom" || len(records) != tt.records {
				t.Errorf("panic value %v, %d records; want boom, %d", got, len(records), tt.records)
			}
			if p := pointCounts(t, reader); !equalCounts(p, tt.points) {
				t.Errorf("points = %v, want %v", p, tt.points)
			}
			name := ""
			if failed := failedSpans(exp); len(failed) == 1 {
				name = failed[0].Name
			}
			if name != tt.span {
				t.Errorf("ERROR span = %q, want %q (spans %q)", name, tt.span, spanNames(exp))
			}
		})
	}
}

// A driver without driver.DriverContext (modernc.org/sqlite, lib/pq) reports a
// failed connection too.
func TestConnectFailureWithoutDriverContext(t *testing.T) {
	exp, _ := useSampler(t, sdktrace.AlwaysSample())
	db, closeDB, err := Open("sqlite", "file:/no/such/directory/x.db?mode=ro")
	if err != nil {
		t.Fatal(err)
	}
	defer closeDB()
	stub, closeStub, err := Open(stubDriverName, "", WithDBNamespace("orders"))
	if err != nil {
		t.Fatal(err)
	}
	defer closeStub()
	read := captureStdout(t)
	_, errSQLite := db.ExecContext(context.Background(), "SELECT 1")
	_, errStub := stub.ExecContext(context.Background(), "SELECT 1")
	records := read()
	if errSQLite == nil || errStub == nil || errStub.Error() != "not used" {
		t.Fatalf("errors = %v, %v", errSQLite, errStub)
	}
	if len(records) != 2 || len(failedSpans(exp)) != 2 {
		t.Errorf("records = %v, spans = %v, want one failure per pool", records, spanNames(exp))
	}
	if last := exp.GetSpans()[len(exp.GetSpans())-1]; last.Name != "sql.connector.connect" {
		t.Errorf("span = %s", last.Name)
	}
}

// XSAM's behavior the layer is built on. A failure here means a new XSAM
// version needs the layer reviewed (specs/semconv-v1.45 SV-D7).
func TestXSAMContract(t *testing.T) {
	var events []string
	useProviders(t, tracenoop.NewTracerProvider(), metricnoop.NewMeterProvider())
	*otherScript = script{exec: func(context.Context, string, []driver.NamedValue) error { return &pgError{"23505"} }}
	db, err := otelsql.Open(scriptDriverName, "x",
		otelsql.WithTracerProvider(orderProvider{events: &events}),
		otelsql.WithSpanOptions(otelsql.SpanOptions{OmitConnResetSession: true, OmitConnectorConnect: true,
			RecordError: func(error) bool { events = append(events, "RecordError option"); return true }}),
		otelsql.WithSpanNameFormatter(func(_ context.Context, m otelsql.Method, _ string) string {
			events = append(events, "formatter "+string(m))
			return encodeSpanName(m, "n")
		}),
		otelsql.WithSpanErrorAttributesGetter(func(error) []attribute.KeyValue {
			events = append(events, "error getter")
			return []attribute.KeyValue{noticeKey.String("x")}
		}))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := db.ExecContext(context.Background(), insert, 1); err == nil {
		t.Fatal("want an error")
	}
	want := []string{"formatter sql.conn.exec", "Start \x00sql.conn.exec\x00n", "SetAttributes db.query.text",
		"error getter", "SetAttributes " + string(noticeKey), "RecordError option", "RecordError", "SetStatus", "End"}
	if !slices.Equal(events, want) {
		t.Errorf("XSAM calls = %q\nwant         %q", events, want)
	}
}

type orderProvider struct {
	tracenoop.TracerProvider
	events *[]string
}

func (p orderProvider) Tracer(string, ...trace.TracerOption) trace.Tracer {
	return orderTracer{events: p.events}
}

type orderTracer struct {
	tracenoop.Tracer
	events *[]string
}

func (o orderTracer) Start(ctx context.Context, name string, _ ...trace.SpanStartOption) (context.Context, trace.Span) {
	*o.events = append(*o.events, "Start "+name)
	return ctx, orderSpan{events: o.events}
}

type orderSpan struct {
	tracenoop.Span
	events *[]string
}

func (orderSpan) IsRecording() bool { return true }
func (o orderSpan) SetAttributes(kv ...attribute.KeyValue) {
	*o.events = append(*o.events, "SetAttributes "+string(kv[0].Key))
}
func (o orderSpan) RecordError(error, ...trace.EventOption) {
	*o.events = append(*o.events, "RecordError")
}
func (o orderSpan) SetStatus(codes.Code, string) { *o.events = append(*o.events, "SetStatus") }
func (o orderSpan) End(...trace.SpanEndOption)   { *o.events = append(*o.events, "End") }

func TestDecodeSpanName(t *testing.T) {
	for _, tt := range []struct {
		in     string
		method otelsql.Method
		name   string
	}{
		{encodeSpanName(otelsql.MethodConnExec, "INSERT a\x00b"), otelsql.MethodConnExec, "INSERT a\x00b"},
		{"sql.rows", "", "sql.rows"},
		{"\x00only", "", "\x00only"},
	} {
		if m, n := decodeSpanName(tt.in); m != tt.method || n != tt.name {
			t.Errorf("decodeSpanName(%q) = %q, %q", tt.in, m, n)
		}
	}
}

// The layer must not grow anything it shares between calls: 20,000 calls that
// feed the context of one call to the next keep working, count exactly, and
// leave the heap flat.
func TestManyCalls(t *testing.T) {
	const calls = 20000
	modes := map[string]func() trace.TracerProvider{
		"noop provider": func() trace.TracerProvider { return tracenoop.NewTracerProvider() },
		"unsampled": func() trace.TracerProvider {
			return sdktrace.NewTracerProvider(sdktrace.WithSampler(sdktrace.NeverSample()))
		},
		"sampled": func() trace.TracerProvider { return sdktrace.NewTracerProvider() },
	}
	for mode, provider := range modes {
		for _, name := range []string{"mysql", scriptDriverName} {
			t.Run(mode+"/"+name, func(t *testing.T) {
				reader := sdkmetric.NewManualReader()
				useProviders(t, provider(), sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader)))
				var depth int
				s := script{exec: func(ctx context.Context, _ string, args []driver.NamedValue) error {
					depth = max(depth, len(fmt.Sprint(ctx)))
					return skipWithArgs(ctx, "", args)
				}}
				db := openScript(t, name, s)
				ctx := context.Background()
				run := func(n int) {
					for range n {
						if err := readAll(ctx, db, sel+" WHERE id = ?", 1); err != nil {
							t.Fatal(err)
						}
					}
				}
				run(1000)
				first := depth
				before := heapInUse()
				run(calls)
				if grown := int64(heapInUse()) - int64(before); grown > 2<<20 {
					t.Errorf("heap grew by %d bytes over %d calls", grown, calls)
				}
				if depth > first+8 {
					t.Errorf("the driver's context grew from %d to %d characters", first, depth)
				}
				if got := pointCounts(t, reader); !equalCounts(got, map[string]uint64{"": calls + 1000}) {
					t.Errorf("points = %v, want %d", got, calls+1000)
				}
			})
		}
	}
}

func heapInUse() uint64 {
	runtime.GC()
	runtime.GC()
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	return m.HeapAlloc
}

// Run with -race: one pool used by many goroutines.
func TestConcurrentCalls(t *testing.T) {
	_, reader := useSampler(t, sdktrace.AlwaysSample())
	db := openScript(t, "mysql", script{exec: skipWithArgs})
	var wg sync.WaitGroup
	for range 8 {
		wg.Go(func() {
			for range 100 {
				ctx, cancel := context.WithCancel(context.Background())
				if err := readAll(ctx, db, sel+" WHERE id = ?", 1); err != nil {
					t.Error(err)
				}
				cancel()
			}
		})
	}
	wg.Wait()
	if got := pointCounts(t, reader); !equalCounts(got, map[string]uint64{"": 800}) {
		t.Errorf("points = %v, want 800", got)
	}
}

func BenchmarkExec(b *testing.B) {
	for _, sampled := range []bool{true, false} {
		b.Run(fmt.Sprintf("sampled=%v", sampled), func(b *testing.B) {
			sampler := sdktrace.NeverSample()
			if sampled {
				sampler = sdktrace.AlwaysSample()
			}
			useProviders(b, sdktrace.NewTracerProvider(sdktrace.WithSampler(sampler)),
				sdkmetric.NewMeterProvider(sdkmetric.WithReader(sdkmetric.NewManualReader())))
			db := openScript(b, scriptDriverName, script{})
			b.ReportAllocs()
			for b.Loop() {
				_ = execArg(context.Background(), db)
			}
		})
	}
}
