package otelrabbitmq

import (
	"fmt"
	"log/slog"
	"os"
	"sync"
	"time"
)

// diagLogger is this module's channel for its own diagnostics (the core
// helper's pattern, design D6; go/diag_channel_test.go allows the std streams
// and slog.New only in a diag.go): stderr, never slog.Default(). A package
// variable so tests can hook it. Lines name queues, exchanges and failure
// kinds, never URLs, credentials, header values or payloads (MQ18).
var diagLogger = slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))

// warnOnce reports each site once per process, with the type of v only (a
// panic value may quote a message).
var warnOnce sync.Map

func warnContained(site string, v any) {
	defer func() { _ = recover() }()
	if _, seen := warnOnce.LoadOrStore(site, true); seen {
		return
	}
	diagLogger.Warn("otelrabbitmq: the helper's RabbitMQ instrumentation contained a failure and wrote less telemetry",
		"site", site, "error_type", fmt.Sprintf("%T", v))
}

// rateLimitedReason writes one diagnostics line when its reason first occurs,
// then at most one per interval, each carrying the number of occurrences since
// the previous line (design MQ-D9 item 4: once per process per reason, with a
// count, so a relay with many invalid rows writes a few lines, not one per row).
type rateLimitedReason struct {
	mu       sync.Mutex
	last     time.Time
	pending  int64
	interval time.Duration
	now      func() time.Time
}

// occur counts one occurrence and reports whether a line is due, with the
// count it carries.
func (r *rateLimitedReason) occur() (int64, bool) {
	r.mu.Lock()
	defer r.mu.Unlock()
	now := time.Now()
	if r.now != nil {
		now = r.now()
	}
	r.pending++
	if !r.last.IsZero() && now.Sub(r.last) < r.interval {
		return 0, false
	}
	n := r.pending
	r.pending = 0
	r.last = now
	return n, true
}
