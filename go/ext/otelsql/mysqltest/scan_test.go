package mysqltest

// A value that Scan cannot convert is not a database failure (owner ruling of
// 2026-12-08), on every Go version: up to 1.26 database/sql converts, on 1.27
// pgx and go-sql-driver/mysql do. scan_go1.27_test.go has the other side.

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/otel/codes"
)

const secret = "secret-value"

// refuse is an application Scanner; its error quotes the value.
type refuse struct{ err error }

func (r refuse) Scan(v any) error {
	if b, ok := v.([]byte); ok {
		v = string(b)
	}
	return fmt.Errorf("refused %v: %w", v, r.err)
}

// noSecret fails if a span holds the row's value.
func (tel telemetry) noSecret(t *testing.T) {
	t.Helper()
	for _, s := range tel.spans.GetSpans() {
		if strings.Contains(fmt.Sprintf("%+v", s), secret) {
			t.Errorf("span %s holds the row's value", s.Name)
		}
	}
}

// failures is the names of the ERROR spans.
func (tel telemetry) failures() []string {
	var out []string
	for _, s := range tel.spans.GetSpans() {
		if s.Status.Code == codes.Error {
			out = append(out, s.Name)
		}
	}
	return out
}

func TestScanConversionErrorIsNotADatabaseFailure(t *testing.T) {
	refused := errors.New("not today")
	dests := map[string]func() any{
		"int":     func() any { return new(int) },
		"time":    func() any { return new(time.Time) },
		"scanner": func() any { return refuse{refused} },
		// Errors that look like a lost connection but come from the application.
		"scanner cancelled": func() any { return refuse{context.Canceled} },
		"scanner deadline":  func() any { return refuse{context.DeadlineExceeded} },
	}
	for name, mk := range databases {
		for _, sampled := range []bool{true, false} {
			for destName, dest := range dests {
				for _, withArg := range []bool{false, true} { // MySQL: the text and the binary protocol
					t.Run(fmt.Sprintf("%s/sampled=%v/%s/argument=%v", name, sampled, destName, withArg), func(t *testing.T) {
						d := mk(t)
						plain := plainDB(t, d)
						if _, err := plain.Exec("INSERT INTO sm7 (id, v) VALUES (1, '" + secret + "')"); err != nil {
							t.Fatal(err)
						}
						query, args := "SELECT v FROM sm7", []any(nil)
						if withArg {
							query, args = query+" WHERE id = "+d.ph(1), []any{1}
						}
						scan := func(db *sql.DB) error {
							return db.QueryRowContext(context.Background(), query, args...).Scan(dest())
						}
						want := scan(plain)

						tel := install(t, sampled)
						db := openHelper(t, d, d.dsn)
						read := captureRecords(t)
						err := scan(db)
						records := read()
						if err == nil || want == nil || err.Error() != want.Error() {
							t.Errorf("error = %v, without the helper %v", err, want)
						}
						if strings.HasPrefix(destName, "scanner") && !errors.Is(err, dest().(refuse).err) {
							t.Errorf("error = %v does not wrap the Scanner's", err)
						}
						if len(records) != 0 {
							t.Errorf("records = %v, want none", records)
						}
						wantSpans := 0
						if sampled {
							wantSpans = 1
						}
						if n := len(tel.spans.GetSpans()); n != wantSpans || len(tel.failures()) != 0 {
							t.Errorf("%d spans, ERROR spans %q; want %d and none", n, tel.failures(), wantSpans)
						}
						tel.noSecret(t)
						if got := tel.points(t); !equal(got, map[string]uint64{"": 1}) {
							t.Errorf("points = %v, want one success", got)
						}
					})
				}
			}
		}
	}
}
