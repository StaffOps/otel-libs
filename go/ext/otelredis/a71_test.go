package otelredis

import (
	"strings"
	"testing"
)

// Task A71 (design D15, amendment 2026-12-09): the cut of a record text is
// never inside a percent escape.
func TestA71CutNotInsideAPercentEscape(t *testing.T) {
	x := strings.Repeat("x", maxRecordText-1)
	for in, want := range map[string]string{
		x + "%41" + "yyyy":      x + cutMarker,
		x[1:] + "%41" + "yyyy":  x[1:] + cutMarker,
		x[2:] + "%41" + "yyyy":  x[2:] + "%41" + cutMarker,
		x + "y" + "%41" + "yyy": x + "y" + cutMarker,
		x[1:] + "%%" + "yyyy":   x[1:] + cutMarker,
	} {
		if got := cleanText(in); got != want {
			t.Errorf("cleanText(...%q) = ...%q, want ...%q", in[len(in)-12:], got[len(got)-30:], want[len(want)-30:])
		}
	}
}
