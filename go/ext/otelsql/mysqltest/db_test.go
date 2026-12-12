package mysqltest

import (
	"bufio"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/go-sql-driver/mysql"
	"github.com/jackc/pgx/v5/pgconn"
	_ "github.com/jackc/pgx/v5/stdlib" // registers driver "pgx"
	"github.com/staffops/otel-libs/go/ext/otelsql"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	_ "modernc.org/sqlite" // registers driver "sqlite"
)

// database is one database and how the cases are written for it.
type database struct {
	name, driver, dsn string
	ph                func(n int) string // the n-th placeholder
	slow              string             // a statement that runs for seconds
	fetchError        string             // a query whose third row fails
	missingTable      string             // error.type of a missing table
	syntaxError       string
	fetchCode         string
	refused           string // the dsn of a server that is not there
}

func testURL(t testing.TB, env string) *url.URL {
	t.Helper()
	raw := os.Getenv(env)
	if raw == "" {
		if os.Getenv("SQL_TEST_REQUIRE") == "1" {
			t.Fatalf("%s is not set and SQL_TEST_REQUIRE=1", env)
		}
		t.Skipf("%s is not set", env)
	}
	u, err := url.Parse(raw)
	if err != nil {
		t.Fatalf("%s is not a URL", env)
	}
	return u
}

func mysqlDSN(t testing.TB, params string) string {
	u := testURL(t, "SQL_TEST_MYSQL")
	cfg := mysql.NewConfig()
	cfg.User, cfg.Net, cfg.Addr, cfg.DBName = u.User.Username(), "tcp", u.Host, strings.TrimPrefix(u.Path, "/")
	cfg.Passwd, _ = u.User.Password()
	dsn := cfg.FormatDSN()
	if params != "" {
		sep := "?"
		if strings.Contains(dsn, "?") {
			sep = "&"
		}
		dsn += sep + params
	}
	return dsn
}

func mysqlDB(t testing.TB, params string) database {
	return database{
		name: "mysql " + params, driver: "mysql", dsn: mysqlDSN(t, params),
		ph:   func(int) string { return "?" },
		slow: "SELECT SLEEP(5)",
		// JSON_EXTRACT fails on the third row, after two were sent.
		fetchError: "SELECT JSON_EXTRACT(v, '$') FROM (SELECT '1' AS v UNION ALL SELECT '2' UNION ALL SELECT '{') t",
		fetchCode:  "3141", missingTable: "1146", syntaxError: "1064",
		refused: "u:p@tcp(127.0.0.1:1)/orders",
	}
}

func postgresDB(t testing.TB) database {
	return database{
		name: "postgresql", driver: "pgx", dsn: testURL(t, "SQL_TEST_POSTGRES").String(),
		ph:         func(n int) string { return fmt.Sprintf("$%d", n) },
		slow:       "SELECT pg_sleep(5)",
		fetchError: "SELECT 1/(3-g) FROM generate_series(1,5) g",
		fetchCode:  "22012", missingTable: "42P01", syntaxError: "42601",
		refused: "postgres://u:p@127.0.0.1:1/orders",
	}
}

func sqliteDB(testing.TB) database {
	return database{
		name: "sqlite", driver: "sqlite", dsn: "file:mysqltest?mode=memory&cache=shared",
		ph:         func(int) string { return "?" },
		slow:       "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c",
		fetchError: "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<5) SELECT abs(CASE x WHEN 3 THEN -9223372036854775808 ELSE x END) FROM c",
		fetchCode:  "_OTHER", missingTable: "_OTHER", syntaxError: "_OTHER",
		refused: "file:/no/such/directory/x.db",
	}
}

// databases are the servers of the matrix; MySQL with and without
// interpolateParams, which decides whether it skips a call with arguments.
var databases = map[string]func(testing.TB) database{
	"mysql":              func(t testing.TB) database { return mysqlDB(t, "") },
	"mysql interpolated": func(t testing.TB) database { return mysqlDB(t, "interpolateParams=true") },
	"postgresql":         postgresDB,
	"sqlite":             sqliteDB,
}

type telemetry struct {
	spans  *tracetest.InMemoryExporter
	reader *sdkmetric.ManualReader
	tracer *sdktrace.TracerProvider
}

func install(t testing.TB, sampled bool) telemetry {
	t.Helper()
	sampler := sdktrace.NeverSample()
	if sampled {
		sampler = sdktrace.AlwaysSample()
	}
	tel := telemetry{spans: tracetest.NewInMemoryExporter(), reader: sdkmetric.NewManualReader()}
	tel.tracer = sdktrace.NewTracerProvider(sdktrace.WithSyncer(tel.spans), sdktrace.WithSampler(sampler))
	prevTP, prevMP := otel.GetTracerProvider(), otel.GetMeterProvider()
	otel.SetTracerProvider(tel.tracer)
	otel.SetMeterProvider(sdkmetric.NewMeterProvider(sdkmetric.WithReader(tel.reader)))
	t.Cleanup(func() { otel.SetTracerProvider(prevTP); otel.SetMeterProvider(prevMP) })
	return tel
}

// points is the duration histogram's count per error.type ("" = success) and
// checks the label set: nothing taken from a statement.
func (tel telemetry) points(t testing.TB) map[string]uint64 {
	t.Helper()
	var rm metricdata.ResourceMetrics
	if err := tel.reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	allowed := map[attribute.Key]bool{"db.system.name": true, "db.system": true, "db.namespace": true, "db.name": true,
		"error.type": true, "db.response.status_code": true,
		// From the DSN's endpoint (semconv-v1.45 B84); none for SQLite.
		"server.address": true, "server.port": true}
	got := map[string]uint64{}
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			h, ok := m.Data.(metricdata.Histogram[float64])
			if !ok || m.Name != "db.client.operation.duration" {
				continue
			}
			for _, dp := range h.DataPoints {
				for _, kv := range dp.Attributes.ToSlice() {
					if !allowed[kv.Key] {
						t.Errorf("label %s on the duration metric", kv.Key)
					}
				}
				et, _ := dp.Attributes.Value("error.type")
				got[et.AsString()] += dp.Count
			}
		}
	}
	return got
}

// captureRecords returns the failure records written to stdout until the
// returned function is called.
func captureRecords(t testing.TB) func() []map[string]any {
	t.Helper()
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	prev := os.Stdout
	os.Stdout = w
	done := make(chan []map[string]any)
	go func() {
		var out []map[string]any
		sc := bufio.NewScanner(r)
		sc.Buffer(nil, 1<<20)
		for sc.Scan() {
			var m map[string]any
			if json.Unmarshal(sc.Bytes(), &m) == nil && m["exception.type"] != nil {
				out = append(out, m)
			}
		}
		done <- out
	}()
	return func() []map[string]any {
		os.Stdout = prev
		_ = w.Close()
		return <-done
	}
}

// want is the telemetry of one case.
type want struct {
	points  map[string]uint64
	spans   int // CLIENT spans when sampled, transactions included; -1: either is right
	errors  int // of them, ERROR spans
	records int
}

type call struct {
	name string
	run  func(context.Context, *sql.DB) error
	want want
	fail bool
}

func readAll(ctx context.Context, db *sql.DB, q string, args ...any) error {
	rows, err := db.QueryContext(ctx, q, args...)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		var v any
		if err := rows.Scan(&v); err != nil {
			return err
		}
	}
	return rows.Err()
}

func calls(d database) []call {
	exec := func(q string, args ...any) func(context.Context, *sql.DB) error {
		return func(ctx context.Context, db *sql.DB) error { _, err := db.ExecContext(ctx, q, args...); return err }
	}
	p := d.ph
	insert := "INSERT INTO sm7 (id, v) VALUES (" + p(1) + ", " + p(2) + ")"
	ok := func(n uint64) map[string]uint64 { return map[string]uint64{"": n} }
	failed := func(code string) want { return want{map[string]uint64{code: 1}, 1, 1, 1} }
	return []call{
		{name: "exec without arguments", run: exec("DELETE FROM sm7"), want: want{ok(1), 1, 0, 0}},
		{name: "exec with arguments", run: exec(insert, 1, "a"), want: want{ok(1), 1, 0, 0}},
		{name: "query, all rows", want: want{ok(1), 1, 0, 0},
			run: func(ctx context.Context, db *sql.DB) error {
				return readAll(ctx, db, "SELECT id FROM sm7 WHERE id > "+p(1), 0)
			}},
		{name: "query, closed after one row", want: want{ok(1), 1, 0, 0},
			run: func(ctx context.Context, db *sql.DB) error {
				rows, err := db.QueryContext(ctx, "SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3")
				if err != nil {
					return err
				}
				rows.Next()
				return rows.Close()
			}},
		{name: "QueryRow with an argument", want: want{ok(1), 1, 0, 0},
			run: func(ctx context.Context, db *sql.DB) error {
				var n int
				return db.QueryRowContext(ctx, "SELECT count(*) FROM sm7 WHERE id = "+p(1), 1).Scan(&n)
			}},
		{name: "missing table with an argument", run: exec("DELETE FROM sm7_missing WHERE id = "+p(1), 1), fail: true, want: failed(d.missingTable)},
		{name: "missing table without arguments", run: exec("DELETE FROM sm7_missing"), fail: true, want: failed(d.missingTable)},
		{name: "syntax error with an argument", run: exec("SELEC "+p(1), 1), fail: true, want: failed(d.syntaxError)},
		{name: "prepare, two executions, one query", want: want{ok(3), 3, 0, 0},
			run: func(ctx context.Context, db *sql.DB) error {
				st, err := db.PrepareContext(ctx, insert)
				if err != nil {
					return err
				}
				defer st.Close()
				_, e1 := st.ExecContext(ctx, 10, "x")
				_, e2 := st.ExecContext(ctx, 11, "y")
				q, err := db.PrepareContext(ctx, "SELECT v FROM sm7 WHERE id = "+p(1))
				if err != nil {
					return err
				}
				defer q.Close()
				var v string
				return errors.Join(e1, e2, q.QueryRowContext(ctx, 10).Scan(&v))
			}},
		{name: "prepare fails", fail: true, want: failed(d.missingTable),
			run: func(ctx context.Context, db *sql.DB) error {
				st, err := db.PrepareContext(ctx, "DELETE FROM sm7_missing WHERE id = "+p(1))
				if err == nil {
					_ = st.Close()
				}
				return err
			}},
		{name: "transaction, two statements, commit", want: want{ok(2), 4, 0, 0},
			run: func(ctx context.Context, db *sql.DB) error {
				tx, err := db.BeginTx(ctx, nil)
				if err != nil {
					return err
				}
				_, e1 := tx.ExecContext(ctx, insert, 20, "a")
				_, e2 := tx.ExecContext(ctx, "DELETE FROM sm7")
				return errors.Join(e1, e2, tx.Commit())
			}},
		{name: "transaction, failed statement, rollback", fail: true, want: want{map[string]uint64{d.missingTable: 1}, 3, 1, 1},
			run: func(ctx context.Context, db *sql.DB) error {
				tx, err := db.BeginTx(ctx, nil)
				if err != nil {
					return err
				}
				_, err = tx.ExecContext(ctx, "DELETE FROM sm7_missing WHERE id = "+p(1), 1)
				return errors.Join(err, tx.Rollback())
			}},
		{name: "third row fails", fail: true, want: want{ok(1), 2, 1, 1},
			run: func(ctx context.Context, db *sql.DB) error { return readAll(ctx, db, d.fetchError) }},
		// database/sql closes the rows; the driver may or may not see the cancellation.
		{name: "cancel between two rows", fail: true, want: want{ok(1), -1, 0, 0},
			run: func(ctx context.Context, db *sql.DB) error {
				ctx, cancel := context.WithCancel(ctx)
				defer cancel()
				rows, err := db.QueryContext(ctx, "SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3")
				if err != nil {
					return err
				}
				defer rows.Close()
				rows.Next()
				cancel()
				time.Sleep(20 * time.Millisecond)
				for rows.Next() {
				}
				return rows.Err()
			}},
		// database/sql answers before it calls the driver.
		{name: "context cancelled before the call", fail: true,
			run: func(ctx context.Context, db *sql.DB) error {
				ctx, cancel := context.WithCancel(ctx)
				cancel()
				return exec("DELETE FROM sm7")(ctx, db)
			}},
		{name: "deadline during the statement", fail: true, want: failed("_OTHER"),
			run: func(ctx context.Context, db *sql.DB) error {
				ctx, cancel := context.WithTimeout(ctx, 100*time.Millisecond)
				defer cancel()
				return exec(d.slow)(ctx, db)
			}},
		{name: "cancel during the statement", fail: true, want: want{map[string]uint64{"_OTHER": 1}, 1, 1, 0},
			run: func(ctx context.Context, db *sql.DB) error {
				ctx, cancel := context.WithCancel(ctx)
				time.AfterFunc(100*time.Millisecond, cancel)
				return exec(d.slow)(ctx, db)
			}},
	}
}

func equal(a, b map[string]uint64) bool {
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

// plainDB opens the same database without the helper, for the fixtures.
func plainDB(t testing.TB, d database) *sql.DB {
	t.Helper()
	db, err := sql.Open(d.driver, d.dsn)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = db.Close() })
	for _, q := range []string{"DROP TABLE IF EXISTS sm7", "CREATE TABLE sm7 (id INTEGER, v VARCHAR(50))"} {
		if _, err := db.Exec(q); err != nil {
			t.Fatalf("%s: %v", q, err)
		}
	}
	return db
}

func openHelper(t testing.TB, d database, dsn string) *sql.DB {
	t.Helper()
	db, closeDB, err := otelsql.Open(d.driver, dsn)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = closeDB() })
	return db
}

// TestOneSpanAndPointPerCall compares the histogram's count, the spans and the
// failure records with the calls the application made.
func TestOneSpanAndPointPerCall(t *testing.T) {
	// SV12 (SM15 measurement, design SV-D12 Go row): one CLIENT span and one
	// point per statement call; a failed fetch adds its error-only sql.rows
	// span; a successful prepare, fetch, connect or session reset adds none;
	// a refused connect gives one ERROR span and one record, no point.
	for dbName, mk := range databases {
		for _, sampled := range []bool{true, false} {
			t.Run(fmt.Sprintf("%s/sampled=%v", dbName, sampled), func(t *testing.T) {
				d := mk(t)
				plainDB(t, d)
				cases := append(calls(d), call{name: "connection refused", fail: true, want: want{nil, 1, 1, 1},
					run: func(ctx context.Context, _ *sql.DB) error {
						_, err := openHelper(t, d, d.refused).ExecContext(ctx, "DELETE FROM sm7")
						return err
					}})
				for _, c := range cases {
					t.Run(c.name, func(t *testing.T) {
						tel := install(t, sampled)
						db := openHelper(t, d, d.dsn)
						read := captureRecords(t)
						ctx, parent := tel.tracer.Tracer("app").Start(context.Background(), "parent")
						err := c.run(ctx, db)
						parent.End()
						records := read()
						if (err != nil) != c.fail {
							t.Fatalf("error = %v, want a failure: %v", err, c.fail)
						}
						spans, failed := 0, 0
						for _, s := range tel.spans.GetSpans() {
							if s.Name == "parent" {
								continue
							}
							spans++
							if s.Status.Code == codes.Error {
								failed++
							}
							if set := attribute.NewSet(s.Attributes...); s.Name == "sql.rows" && c.want.spans >= 0 {
								if v, _ := set.Value("error.type"); v.AsString() != d.fetchCode {
									t.Errorf("sql.rows error.type = %q, want %q", v.AsString(), d.fetchCode)
								}
							}
							if s.Parent.SpanID() != parent.SpanContext().SpanID() {
								t.Errorf("span %s is not a child of the caller's", s.Name)
							}
						}
						points := tel.points(t)
						if !equal(points, c.want.points) {
							t.Errorf("points by error.type = %v, want %v", points, c.want.points)
						}
						if len(records) != c.want.records {
							t.Errorf("records = %d, want %d: %v", len(records), c.want.records, records)
						}
						for _, r := range records {
							if r["trace_id"] != parent.SpanContext().TraceID().String() || r["span_id"] == parent.SpanContext().SpanID().String() {
								t.Errorf("record ids %v/%v: want the database span's", r["trace_id"], r["span_id"])
							}
						}
						if sampled && c.want.spans >= 0 && (spans != c.want.spans || failed != c.want.errors) {
							t.Errorf("%d spans, %d failed; want %d, %d: %v", spans, failed, c.want.spans, c.want.errors, tel.spans.GetSpans().Snapshots())
						}
						if !sampled && spans != 0 {
							t.Errorf("%d spans without sampling", spans)
						}
						t.Logf("TABLE|%s|%s|sampled=%v|points=%v|spans=%d|failed=%d|records=%d", dbName, c.name, sampled, points, spans, failed, len(records))
					})
				}
			})
		}
	}
}

// The driver refuses a call for more reasons than arguments without
// interpolation, and some come before that check: a prediction from the DSN
// would hide them.
func TestMySQLErrorsBeforeTheSkip(t *testing.T) {
	d := mysqlDB(t, "")
	admin := plainDB(t, d)
	for _, tt := range []struct {
		name  string
		run   func(*testing.T, context.Context, *sql.DB) error
		check func(error) bool
		want  want
	}{
		{"named parameter", func(_ *testing.T, ctx context.Context, db *sql.DB) error {
			_, err := db.ExecContext(ctx, "DO ?", sql.Named("a", 1))
			return err
		}, func(err error) bool { return strings.Contains(err.Error(), "Named Parameters") }, want{map[string]uint64{"_OTHER": 1}, 1, 1, 1}},
		{"closed connection", func(t *testing.T, ctx context.Context, db *sql.DB) error {
			conn, err := db.Conn(ctx)
			if err != nil {
				t.Fatal(err)
			}
			defer conn.Close()
			var id int
			if err := conn.QueryRowContext(ctx, "SELECT CONNECTION_ID()").Scan(&id); err != nil {
				t.Fatal(err)
			}
			if _, err := admin.Exec(fmt.Sprintf("KILL %d", id)); err != nil {
				t.Fatal(err)
			}
			_, first := conn.ExecContext(ctx, "DO 1")
			_, second := conn.ExecContext(ctx, "DO ?", 1)
			return errors.Join(first, second)
		}, func(err error) bool { return err != nil }, want{map[string]uint64{"": 1, "_OTHER": 2}, 3, 2, 2}},
	} {
		t.Run(tt.name, func(t *testing.T) {
			tel := install(t, true)
			db := openHelper(t, d, d.dsn)
			_ = mysql.SetLogger(discardLogger{})
			read := captureRecords(t)
			err := tt.run(t, context.Background(), db)
			records := read()
			if err == nil || !tt.check(err) {
				t.Errorf("error = %v", err)
			}
			if got := tel.points(t); !equal(got, tt.want.points) || len(tel.spans.GetSpans()) != tt.want.spans || len(records) != tt.want.records {
				t.Errorf("points %v, %d spans, %d records; want %+v", got, len(tel.spans.GetSpans()), len(records), tt.want)
			}
		})
	}
}

type discardLogger struct{}

func (discardLogger) Print(...any) {}

// With interpolateParams the driver still skips what it cannot interpolate,
// here a statement over maxAllowedPacket: one span and one point all the same.
func TestMySQLSkipsWithInterpolation(t *testing.T) {
	d := mysqlDB(t, "interpolateParams=true&maxAllowedPacket=1024")
	tel := install(t, true)
	db := openHelper(t, d, d.dsn)
	if _, err := db.Exec("DO LENGTH(?)", strings.Repeat("x", 2000)); err != nil {
		t.Fatal(err)
	}
	if n := len(tel.spans.GetSpans()); n != 1 {
		t.Errorf("%d spans, want 1: %v", n, tel.spans.GetSpans().Snapshots())
	}
	if got := tel.points(t); !equal(got, map[string]uint64{"": 1}) {
		t.Errorf("points = %v, want 1", got)
	}
}

// The drivers' own error types and results pass through.
func TestErrorsAndResultsPassThrough(t *testing.T) {
	ctx := context.Background()
	t.Run("mysql", func(t *testing.T) {
		d := mysqlDB(t, "")
		plainDB(t, d)
		install(t, true)
		db := openHelper(t, d, d.dsn)
		read := captureRecords(t)
		_, err := db.ExecContext(ctx, "DELETE FROM sm7_missing WHERE id = ?", 1)
		read()
		var my *mysql.MySQLError
		if !errors.As(err, &my) || my.Number != 1146 {
			t.Errorf("error = %#v, want *mysql.MySQLError 1146", err)
		}
		res, err := db.ExecContext(ctx, "INSERT INTO sm7 VALUES (?, ?), (?, ?)", 1, "a", 2, "b")
		if err != nil {
			t.Fatal(err)
		}
		if n, err := res.RowsAffected(); n != 2 || err != nil {
			t.Errorf("rows affected = %d, %v", n, err)
		}
	})
	t.Run("postgresql", func(t *testing.T) {
		d := postgresDB(t)
		plainDB(t, d)
		install(t, true)
		db := openHelper(t, d, d.dsn)
		read := captureRecords(t)
		_, err := db.ExecContext(ctx, "DELETE FROM sm7_missing WHERE id = $1", 1)
		read()
		var pg *pgconn.PgError
		if !errors.As(err, &pg) || pg.Code != "42P01" {
			t.Errorf("error = %#v, want *pgconn.PgError 42P01", err)
		}
		// An optional interface: pgx checks the values itself (a slice is a valid argument).
		var n int
		if err := db.QueryRowContext(ctx, "SELECT cardinality($1::int[])", []int32{1, 2, 3}).Scan(&n); err != nil || n != 3 {
			t.Errorf("array argument: %d, %v", n, err)
		}
	})
}
