package otelsql

import (
	"context"
	"testing"
	"time"

	otelhelper "github.com/staffops/otel-libs/go"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

// TestDisabledTracersKeepRescopedSQLSpans (specs/scope-filter SF10, SF-D11; the
// SM14 hand-off): a pattern on the former upstream scope name
// (github.com/XSAM/otelsql) and one on the helper's own prefix leave this
// package's spans recorded: they are created under ScopeName, which is
// protected.
func TestDisabledTracersKeepRescopedSQLSpans(t *testing.T) {
	// SF10: the helper's own scopes stay enabled, whatever the patterns.
	for _, patterns := range [][]string{
		{"github.com/XSAM/otelsql"},
		{"github.com/XSAM/*", "StaffOps.OtelHelper.*"},
	} {
		t.Run(patterns[0], func(t *testing.T) {
			shutdown, err := otelhelper.Setup(context.Background(),
				otelhelper.WithServiceName("sf-sql"), otelhelper.WithEndpoint("http://127.0.0.1:1"),
				otelhelper.WithMetricExporters("none"), otelhelper.WithDisabledSignals([]string{"logs"}),
				otelhelper.WithDisabledTracers(patterns))
			if err != nil {
				t.Fatal(err)
			}
			defer func() {
				ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
				defer cancel()
				_ = shutdown(ctx) // the endpoint refuses: the export error is expected
			}()
			tp, ok := otelhelper.SDKTracerProvider()
			if !ok {
				t.Fatal("no SDK tracer provider installed")
			}
			exp := tracetest.NewInMemoryExporter()
			tp.RegisterSpanProcessor(sdktrace.NewSimpleSpanProcessor(exp))
			db, closeDB, err := Open("sqlite", ":memory:")
			if err != nil {
				t.Fatal(err)
			}
			defer closeDB()
			if _, err := db.ExecContext(context.Background(), "CREATE TABLE t (id INTEGER)"); err != nil {
				t.Fatal(err)
			}
			spans := exp.GetSpans()
			if len(spans) == 0 {
				t.Fatal("no SQL span recorded: the pattern disabled the helper's re-scoped spans")
			}
			for _, s := range spans {
				if s.InstrumentationScope.Name != ScopeName {
					t.Errorf("span %q scope %q, want %q", s.Name, s.InstrumentationScope.Name, ScopeName)
				}
			}
		})
	}
}
