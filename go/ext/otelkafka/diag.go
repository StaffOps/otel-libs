package otelkafka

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
// variable so tests can hook it. Lines name topics, reasons and Go types,
// never configuration maps, header values or payloads (MQ18).
var diagLogger = slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))

// warnOnce holds the keys of the lines written once per process.
var warnOnce sync.Map

// warnOnceAt writes msg once per process for key.
func warnOnceAt(key, msg string, args ...any) {
	if _, seen := warnOnce.LoadOrStore(key, true); seen {
		return
	}
	diagLogger.Warn(msg, args...)
}

// warnContained reports, once per process for each site, that the
// instrumentation recovered a panic of its own (or of an application
// callback) and wrote less telemetry. Only the type of v is printed.
func warnContained(site string, v any) {
	defer func() { _ = recover() }()
	warnOnceAt("contained:"+site, "otelkafka: the helper's Kafka instrumentation contained a failure and wrote less telemetry",
		"site", site, "error_type", fmt.Sprintf("%T", v))
}

// contain is deferred by the franz-go hooks: a panic there would crash the
// client's goroutine, so it is recovered and reported.
func contain(site string) {
	if p := recover(); p != nil {
		warnContained(site, p)
	}
}

// Reasons of an outbox map without a valid trace context (MQ8, design MQ-D9
// item 4). The texts are shared with the other languages (parity/README.md
// "Messaging cases").
const (
	reasonMissingTraceparent   = "missing traceparent"
	reasonMalformedTraceparent = "malformed traceparent"
)

// outboxDiagInterval is the shortest time between two lines for one reason.
// The first occurrence in a process writes a line at once; later ones are
// counted and reported, with their count, at most once per interval.
const outboxDiagInterval = 5 * time.Minute

// reasonCounter counts the occurrences of one reason since its last line.
type reasonCounter struct {
	mu      sync.Mutex
	count   int64
	last    time.Time
	written bool
}

// outboxReasons maps a reason to its *reasonCounter.
var outboxReasons sync.Map

// diagNow is the clock of the outbox lines (a variable for tests).
var diagNow = time.Now

// noteInvalidOutbox counts one outbox scope entered with an invalid stored
// map and writes a line when one is due. The map's values are never printed.
func noteInvalidOutbox(reason string) {
	v, _ := outboxReasons.LoadOrStore(reason, &reasonCounter{})
	c := v.(*reasonCounter)
	c.mu.Lock()
	c.count++
	now := diagNow()
	if c.written && now.Sub(c.last) < outboxDiagInterval {
		c.mu.Unlock()
		return
	}
	n := c.count
	c.count, c.last, c.written = 0, now, true
	c.mu.Unlock()
	diagLogger.Warn("otelkafka: an outbox scope's stored map holds no valid trace context; its sends are children of the current context",
		"reason", reason, "count", n)
}
