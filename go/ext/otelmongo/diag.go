package otelmongo

import (
	"fmt"
	"log/slog"
	"os"
	"sync"
)

// diagLogger is this module's channel for its own diagnostics (the core
// helper's pattern, design D6; go/diag_channel_test.go allows the std streams
// and slog.New only in a diag.go): stderr, never slog.Default(). A package
// variable so tests can hook it.
var diagLogger = slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))

// warnOnce reports each site once per process, with the type of v only (a
// panic value or an error text may quote a document).
var warnOnce sync.Map

func warnContained(site string, v any) {
	defer func() { _ = recover() }()
	if _, seen := warnOnce.LoadOrStore(site, true); seen {
		return
	}
	diagLogger.Warn("otelmongo: the helper's MongoDB instrumentation contained a failure and wrote less telemetry",
		"site", site, "error_type", fmt.Sprintf("%T", v))
}
