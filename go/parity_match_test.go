package otelhelper

// Fixture schema, expectation matching and status helpers for the parity
// runner (parity_test.go) live in internal/paritytest (task MT4, design MG-D8,
// owner question Q4), so the runner of go/ext/otelmongo shares them; their
// tests are in that package. These names keep the core's tests unchanged.

import (
	"os"
	"testing"

	"github.com/staffops/otel-libs/go/internal/paritytest"
)

type parityCase = paritytest.Case

func validateCase(c parityCase) []string { return paritytest.ValidateCase(c) }

func matchExpect(expect, snap map[string]any) []string { return paritytest.MatchExpect(expect, snap) }

func sortedKeys(m map[string]any) []string { return paritytest.SortedKeys(m) }

func contains(list []string, s string) bool { return paritytest.Contains(list, s) }

func truncate(s string) string { return paritytest.Truncate(s) }

// TestParitySkipsNameTaskOrRecordedDifference: in every run, a go skip names a
// task or is a recorded difference (paritytest.RecordedSkips).
func TestParitySkipsNameTaskOrRecordedDifference(t *testing.T) {
	for _, c := range loadParityCases(t) {
		if st := c.Status["go"]; paritytest.UnrecordedSkip(st) && !paritytest.TaskSkip.MatchString(st) {
			t.Errorf("%s: status.go %q names no task and no recorded difference", c.ID, st)
		}
	}
}

// TestParityNoTaskSkipsAtRelease fails a release build (PARITY_RELEASE=1)
// while any go status is an xfail or a skip that is not a recorded difference
// (SM1). The other languages' gates check their own statuses. The go status
// of the mongo_command cases, which go/ext/otelmongo runs, is checked here too.
func TestParityNoTaskSkipsAtRelease(t *testing.T) {
	if os.Getenv("PARITY_RELEASE") == "" {
		t.Skip("set PARITY_RELEASE=1 for the release gate")
	}
	for _, p := range paritytest.PendingAtRelease(loadParityCases(t)) {
		t.Errorf("%s must not ship", p)
	}
}

func TestParityFixtureWellFormed(t *testing.T) {
	seen := map[string]bool{}
	for _, c := range loadParityCases(t) {
		if seen[c.ID] {
			t.Errorf("duplicate case id %q", c.ID)
		}
		seen[c.ID] = true
		for _, e := range validateCase(c) {
			t.Errorf("%s: %s", c.ID, e)
		}
	}
}
