//go:build go1.27

package mysqltest

// The other side of scan_test.go on Go 1.27, where the driver converts the
// columns (driver.RowsColumnScanner): a real failure is still reported, once.

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"fmt"
	"io"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/staffops/otel-libs/go/ext/otelsql"
)

// slowRows is a query that sends a large row every 50 ms, so that the client
// is waiting for a row most of the time.
var slowRows = map[string]string{
	"mysql": "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c WHERE x<100) SELECT CONCAT(x, REPEAT('x', 40000), SLEEP(0.05)) FROM c",
	"pgx":   "SELECT repeat('x', 40000) || pg_sleep(0.05)::text FROM generate_series(1, 100) g",
}

var connectionID = map[string]string{"mysql": "SELECT CONNECTION_ID()", "pgx": "SELECT pg_backend_pid()"}
var kill = map[string]string{"mysql": "KILL %d", "pgx": "SELECT pg_terminate_backend(%d)"}

// scanAll reads every row into a time.Time, which no column here converts to,
// goes on after each error, and returns the number of conversion errors and
// Rows.Err.
func scanAll(rows *sql.Rows, each func(row int)) (conversions int, err error) {
	defer rows.Close()
	for row := 1; rows.Next(); row++ {
		if rows.Scan(new(time.Time)) != nil {
			conversions++
		}
		if each != nil {
			each(row)
		}
	}
	return conversions, rows.Err()
}

func TestFetchFailureAfterAConversionError(t *testing.T) {
	for name, mk := range databases {
		if name == "sqlite" { // does not convert itself: the shared matrix covers it
			continue
		}
		for _, sampled := range []bool{true, false} {
			for _, tt := range []struct {
				name    string
				run     func(*testing.T, database, *sql.DB, *sql.DB) (int, error)
				records int
			}{
				{"server error in the third row", func(t *testing.T, d database, _, db *sql.DB) (int, error) {
					rows, err := db.Query(d.fetchError)
					if err != nil {
						t.Fatal(err)
					}
					return scanAll(rows, nil)
				}, 1},
				{"connection lost", func(t *testing.T, d database, admin, db *sql.DB) (int, error) {
					conn, err := db.Conn(context.Background())
					if err != nil {
						t.Fatal(err)
					}
					defer conn.Close()
					var id int
					if err := conn.QueryRowContext(context.Background(), connectionID[d.driver]).Scan(&id); err != nil {
						t.Fatal(err)
					}
					rows, err := conn.QueryContext(context.Background(), slowRows[d.driver])
					if err != nil {
						t.Fatal(err)
					}
					return scanAll(rows, func(row int) {
						if row == 1 {
							if _, err := admin.Exec(fmt.Sprintf(kill[d.driver], id)); err != nil {
								t.Error(err)
							}
						}
					})
				}, 1},
				{"deadline", func(t *testing.T, d database, _, db *sql.DB) (int, error) {
					ctx, cancel := context.WithTimeout(context.Background(), 400*time.Millisecond)
					defer cancel()
					rows, err := db.QueryContext(ctx, slowRows[d.driver])
					if err != nil {
						t.Fatal(err)
					}
					return scanAll(rows, nil)
				}, 1},
				// The span is ERROR and, as for any cancellation, there is no record.
				{"cancelled", func(t *testing.T, d database, _, db *sql.DB) (int, error) {
					ctx, cancel := context.WithCancel(context.Background())
					defer cancel()
					rows, err := db.QueryContext(ctx, slowRows[d.driver])
					if err != nil {
						t.Fatal(err)
					}
					return scanAll(rows, func(row int) {
						if row == 1 {
							time.AfterFunc(20*time.Millisecond, cancel)
						}
					})
				}, 0},
			} {
				t.Run(fmt.Sprintf("%s/sampled=%v/%s", name, sampled, tt.name), func(t *testing.T) {
					d := mk(t)
					admin := plainDB(t, d)
					tel := install(t, sampled)
					db := openHelper(t, d, d.dsn)
					read := captureRecords(t)
					conversions, err := tt.run(t, d, admin, db)
					records := read()
					if conversions == 0 || err == nil {
						t.Fatalf("%d conversion errors, Rows.Err = %v; want both", conversions, err)
					}
					if len(records) != tt.records {
						t.Fatalf("%d records, want %d: %v", len(records), tt.records, records)
					}
					for _, r := range records {
						if msg := r["msg"].(string); strings.Contains(msg, "time.Time") {
							t.Errorf("the record is the conversion error: %s", msg)
						}
					}
					if got := tel.failures(); sampled && !slices.Equal(got, []string{"sql.rows"}) {
						t.Errorf("ERROR spans = %q, want sql.rows", got)
					}
					if got := tel.points(t); len(got) != 1 || got[""] == 0 {
						t.Errorf("points = %v, want successes only", got)
					}
				})
			}
		}
	}
}

// nested is a Scanner that runs a failing statement.
type nested struct{ db *sql.DB }

func (n nested) Scan(any) error {
	_, err := n.db.Exec("DELETE FROM sm7_missing")
	return err
}

// A statement that fails inside a Scanner is a failure of its own.
func TestFailedStatementInsideAScanner(t *testing.T) {
	for _, name := range []string{"mysql", "postgresql"} {
		t.Run(name, func(t *testing.T) {
			d := databases[name](t)
			tel := install(t, true)
			db := openHelper(t, d, d.dsn)
			read := captureRecords(t)
			err := db.QueryRow("SELECT 1").Scan(nested{db})
			records := read()
			if err == nil || len(records) != 1 {
				t.Errorf("error %v, %d records; want the statement's", err, len(records))
			}
			if got := tel.failures(); !slices.Equal(got, []string{"DELETE sm7_missing"}) {
				t.Errorf("ERROR spans = %q", got)
			}
			if got := tel.points(t); !equal(got, map[string]uint64{"": 1, d.missingTable: 1}) {
				t.Errorf("points = %v", got)
			}
		})
	}
}

// lazyDriver is a driver the helper does not know; its ScanColumn may read from
// the network, so its errors are all reported.
type lazyDriver struct{}

var lazyError error

func init() { sql.Register("mysqltest-lazy", lazyDriver{}) }

func (lazyDriver) Open(string) (driver.Conn, error)    { return lazyDriver{}, nil }
func (lazyDriver) Prepare(string) (driver.Stmt, error) { return nil, errors.New("unused") }
func (lazyDriver) Begin() (driver.Tx, error)           { return nil, errors.New("unused") }
func (lazyDriver) Close() error                        { return nil }
func (lazyDriver) QueryContext(context.Context, string, []driver.NamedValue) (driver.Rows, error) {
	return &lazyRows{}, nil
}

type lazyRows struct{ row int }

func (*lazyRows) Columns() []string         { return []string{"v"} }
func (*lazyRows) Close() error              { return nil }
func (*lazyRows) Next([]driver.Value) error { return errors.New("unused") }
func (r *lazyRows) NextRow() error {
	if r.row++; r.row > 1 {
		return io.EOF
	}
	return nil
}
func (*lazyRows) ScanColumn(driver.ScanContext, int, any) error { return lazyError }

func TestScanColumnErrorsOfAnUnknownDriverAreReported(t *testing.T) {
	for _, err := range []error{driver.ErrBadConn, io.ErrUnexpectedEOF, context.DeadlineExceeded, errors.New("converting")} {
		for _, sampled := range []bool{true, false} {
			t.Run(fmt.Sprintf("%v/sampled=%v", err, sampled), func(t *testing.T) {
				lazyError = err
				tel := install(t, sampled)
				db, closeDB, openErr := otelsql.Open("mysqltest-lazy", "x", otelsql.WithDBNamespace("orders"))
				if openErr != nil {
					t.Fatal(openErr)
				}
				defer closeDB()
				read := captureRecords(t)
				got := db.QueryRow("SELECT 1").Scan(new(int))
				records := read()
				if !errors.Is(got, err) || len(records) != 1 {
					t.Errorf("error %v, %d records; want %v and 1", got, len(records), err)
				}
				if f := tel.failures(); sampled && !slices.Equal(f, []string{"sql.rows"}) {
					t.Errorf("ERROR spans = %q", f)
				}
			})
		}
	}
}
