package otelhelper

import (
	"fmt"
	"log/slog"
	"os"
	"reflect"
	"sync"
)

// diagLogger is the single channel for the helper's own diagnostics
// (configuration warnings, deprecations, resolution notes) — design D6.
//
// It writes to stderr on purpose: slog.Default() may have been pointed at the
// OTel bridge by the application, and a config warning about the exporter must
// not depend on that exporter working. otel.Handle stays reserved for errors
// raised by the SDK pipeline at runtime (see diag_channel_test.go for the
// allow-list). It is a package variable so tests can hook it.
var diagLogger = slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))

// maxEchoedValue is the number of characters of an env value a warning
// echoes (design D1 row "Echoed values are truncated", A19; Node
// MAX_ECHOED_VALUE).
const maxEchoedValue = 64

// truncateValue cuts value to maxEchoedValue code points plus "…" when longer.
func truncateValue(value string) string {
	n := 0
	for i := range value {
		if n == maxEchoedValue {
			return value[:i] + "…"
		}
		n++
	}
	return value
}

// warnEnv reports an environment value the helper ignored or corrected.
// value must already be safe to print (see redactURL); secrets never reach
// here. It is truncated to maxEchoedValue code points.
func warnEnv(msg, variable, value, using string) {
	diagLogger.Warn("otelhelper: "+msg, "variable", variable, "value", truncateValue(value), "using", using)
}

// deprecationsWarned records which once-per-process diagnostics this process
// already emitted, keyed by kind ("deprecated:", "env:", "once:", "unused:",
// "redirect:" for the A31 redirect ERROR): each is logged once per process
// (design D8), however many times Setup runs. The name predates the wider
// use. Tests reset it with resetDeprecationsForTest.
var deprecationsWarned sync.Map

// warnDeprecated logs, once per process, that variable is deprecated and names
// its replacement. Only the variable name is printed, never its value.
func warnDeprecated(variable, replacement string) {
	if _, seen := deprecationsWarned.LoadOrStore("deprecated:"+variable, true); seen {
		return
	}
	diagLogger.Warn("otelhelper: "+variable+" is deprecated and will be removed in 1.0; use "+replacement,
		"variable", variable, "replacement", replacement)
}

// warnEnvOncePerProcess is warnEnv deduplicated per process by key (used for
// deprecations that also carry a value, such as a schemeless endpoint).
func warnEnvOncePerProcess(key, msg, variable, value, using string) {
	if _, seen := deprecationsWarned.LoadOrStore("env:"+key, true); seen {
		return
	}
	warnEnv(msg, variable, value, using)
}

// warnOncePerProcess is diagLogger.Warn deduplicated per process by key (the
// identity and OTEL_RESOURCE_ATTRIBUTES warnings, design D1 cadence row).
// args must already be safe to print.
func warnOncePerProcess(key, msg string, args ...any) {
	if _, seen := deprecationsWarned.LoadOrStore("once:"+key, true); seen {
		return
	}
	diagLogger.Warn(msg, args...)
}

// containedMax bounds how many different (site, type) pairs warnContained
// reports per process: the sites are constants, but a panic or error value
// can be of any type. Past the bound one last line says so (design D16
// amendment 2026-12-09, task A70).
const containedMax = 128

var (
	containedMu    sync.Mutex
	containedCount int
)

// warnContained reports, once per process for each site and type of v, that
// the helper's own code failed and the failure was contained (never passed to
// the application), at WARN with the type only: the text of a panic or an
// error may quote the call. Keying on the type keeps a first failure from
// hiding a later, different one at the same site. args must be safe to print.
func warnContained(site string, v any, msg string, args ...any) {
	typ := fmt.Sprintf("%T", v)
	key := "contained:" + site + ":" + containedKey(v)
	containedMu.Lock()
	if _, seen := deprecationsWarned.Load(key); seen {
		containedMu.Unlock()
		return
	}
	if containedCount >= containedMax {
		_, seen := deprecationsWarned.LoadOrStore("contained:overflow", true)
		containedMu.Unlock()
		if !seen {
			diagLogger.Warn("otelhelper: further failures of the helper's own code are not reported in this process",
				"limit", containedMax)
		}
		return
	}
	containedCount++
	deprecationsWarned.Store(key, true)
	containedMu.Unlock()
	diagLogger.Warn(msg, append(args, "error_type", typ)...)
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

// resetContained forgets the warnContained count (tests, with the map).
func resetContained() {
	containedMu.Lock()
	containedCount = 0
	containedMu.Unlock()
}

// infoOncePerProcess is diagLogger.Info deduplicated per process by key.
func infoOncePerProcess(key, msg string, args ...any) {
	if _, seen := deprecationsWarned.LoadOrStore("once:"+key, true); seen {
		return
	}
	diagLogger.Info(msg, args...)
}

// warnUnsupported logs msg once per process for a set variable that is not
// supported, naming the variable only (never its value).
func warnUnsupported(variable, msg string) {
	if _, seen := deprecationsWarned.LoadOrStore("unused:"+variable, true); seen {
		return
	}
	diagLogger.Warn(msg, "variable", variable)
}

// warnUnused logs, once per process, that variable is set but has no effect.
func warnUnused(variable, why string) {
	if _, seen := deprecationsWarned.LoadOrStore("unused:"+variable, true); seen {
		return
	}
	diagLogger.Warn("otelhelper: "+variable+" has no effect in Go and is ignored; "+why,
		"variable", variable)
}
