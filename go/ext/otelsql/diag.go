package otelsql

import (
	"fmt"
	"log/slog"
	"os"
	"reflect"
	"sync"
)

// diagLogger is this module's channel for its own diagnostics (the core
// helper's pattern, design D6): stderr, never slog.Default(), which the
// application may have pointed at the OTel bridge. A package variable so
// tests can hook it.
var diagLogger = slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))

// containedMax bounds how many different (site, type) pairs warnContained
// reports per process (design D16 amendment 2026-12-09, task A70).
const containedMax = 64

var (
	containedMu   sync.Mutex
	containedSeen = map[string]bool{}
)

// warnContained reports, once per process for each site and type of v, that
// this module contained a failure (a recovered panic) and wrote less
// telemetry, at WARN with the type only: a panic value or an error text may
// quote the statement. Never panics.
func warnContained(site string, v any, msg string) {
	defer func() { _ = recover() }()
	typ := fmt.Sprintf("%T", v)
	key := site + ":" + containedKey(v)
	containedMu.Lock()
	if containedSeen[key] || len(containedSeen) > containedMax {
		containedMu.Unlock()
		return
	}
	overflow := len(containedSeen) == containedMax
	containedSeen[key] = true
	containedMu.Unlock()
	if overflow {
		diagLogger.Warn("otelsql: further failures of the helper's own code are not reported in this process",
			"limit", containedMax)
		return
	}
	diagLogger.Warn(msg, "error_type", typ)
}

// containedKey is the full name of v's type for a once-key: the package path,
// not only the package name %T prints ("*rand.Rand" is both math/rand's and
// math/rand/v2's), so two types never share a key.
func containedKey(v any) string {
	t := reflect.TypeOf(v)
	if t == nil {
		return "nil"
	}
	prefix := ""
	for t.Kind() == reflect.Pointer {
		prefix += "*"
		t = t.Elem()
	}
	if t.Name() != "" && t.PkgPath() != "" {
		return prefix + t.PkgPath() + "." + t.Name()
	}
	return fmt.Sprintf("%T", v)
}
