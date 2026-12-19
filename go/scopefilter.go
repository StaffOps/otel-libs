package otelhelper

// Disabled tracers (specs/scope-filter, design SF-D6.a, SF-D9, SF-D11, task SFT4).

import (
	"context"
	"strconv"
	"strings"
	"sync/atomic"

	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/embedded"

	"github.com/staffops/otel-libs/go/internal/scopefilter"
)

// protectedScopePrefix starts the scope names of the helper's own packages
// (ADR-018 R9, semconv SM14): a tracer so named is never disabled (SF10).
const protectedScopePrefix = "StaffOps.OtelHelper."

// protectedScopePattern is the glob of the protected names, used for the
// setup-time intersection warning.
const protectedScopePattern = protectedScopePrefix + "*"

// tracerMatcher decides which tracer names are disabled. It holds the usable
// patterns only and keeps no per-name state: the answer is computed at each
// call (Kiota asks the global provider for a tracer at every span start), so
// nothing grows with the names an application or a library uses. An ASCII
// name against ASCII patterns is matched on bytes, with no allocation.
type tracerMatcher struct {
	patterns []string
	compiled []tracerPattern
}

// tracerPattern is one pattern with its runes computed once.
type tracerPattern struct {
	text  string
	runes []rune
	ascii bool
}

// newTracerMatcher returns the matcher of patterns, trimmed with the contract
// set, blank items ignored, duplicates collapsed (SF5); nil when no usable
// item is left (SF1: nothing is installed then).
func newTracerMatcher(patterns []string) *tracerMatcher {
	var out []string
	seen := map[string]bool{}
	for _, p := range trimPatterns(patterns) {
		if !seen[p] {
			seen[p] = true
			out = append(out, p)
		}
	}
	if len(out) == 0 {
		return nil
	}
	m := &tracerMatcher{patterns: out}
	for _, p := range out {
		m.compiled = append(m.compiled, tracerPattern{text: p, runes: []rune(p), ascii: isASCII(p)})
	}
	return m
}

// disabled reports whether the tracer named name is disabled: a pattern
// matches the name (case-sensitive, the contract glob, SF2) and the name is not
// protected (SF10). The version, schema URL and scope attributes do not count.
func (m *tracerMatcher) disabled(name string) bool {
	if strings.HasPrefix(name, protectedScopePrefix) {
		return false
	}
	ascii := isASCII(name)
	var nameRunes []rune // computed only for a non-ASCII name or pattern
	for _, p := range m.compiled {
		if ascii && p.ascii {
			if globMatchASCII(p.text, name) {
				return true
			}
			continue
		}
		if nameRunes == nil {
			nameRunes = []rune(name)
		}
		if globMatchRunes(p.runes, nameRunes) {
			return true
		}
	}
	return false
}

// globMatchASCII is globMatch on bytes, for an ASCII pattern and name (one
// byte = one character, so "?" stays one character).
func globMatchASCII(p, n string) bool {
	pi, ni := 0, 0
	star, mark := -1, 0
	for ni < len(n) {
		switch {
		case pi < len(p) && p[pi] == '*':
			star, mark = pi, ni
			pi++
		case pi < len(p) && (p[pi] == '?' || p[pi] == n[ni]):
			pi++
			ni++
		case star >= 0:
			pi = star + 1
			mark++
			ni = mark
		default:
			return false
		}
	}
	for pi < len(p) && p[pi] == '*' {
		pi++
	}
	return pi == len(p)
}

// globMatchRunes is globMatch on precomputed runes.
func globMatchRunes(p, n []rune) bool {
	pi, ni := 0, 0
	star, mark := -1, 0
	for ni < len(n) {
		switch {
		case pi < len(p) && p[pi] == '*':
			star, mark = pi, ni
			pi++
		case pi < len(p) && (p[pi] == '?' || p[pi] == n[ni]):
			pi++
			ni++
		case star >= 0:
			pi = star + 1
			mark++
			ni = mark
		default:
			return false
		}
	}
	for pi < len(p) && p[pi] == '*' {
		pi++
	}
	return pi == len(p)
}

// scopeFilterProvider is the global TracerProvider while the option holds a
// pattern: the SDK provider's tracers for enabled names, a disabled tracer
// otherwise. Its disabled spans report it as their provider (SF3).
type scopeFilterProvider struct {
	embedded.TracerProvider
	sdk     *sdktrace.TracerProvider
	matcher *tracerMatcher
	off     trace.Tracer // the one disabled tracer, built once (no allocation per Tracer call)
}

func newScopeFilterProvider(sdk *sdktrace.TracerProvider, m *tracerMatcher) *scopeFilterProvider {
	f := &scopeFilterProvider{sdk: sdk, matcher: m}
	f.off = scopefilter.Tracer(f)
	return f
}

// Tracer returns the SDK tracer of name, or a disabled tracer.
func (f *scopeFilterProvider) Tracer(name string, opts ...trace.TracerOption) trace.Tracer {
	if f.matcher.disabled(name) {
		return f.off
	}
	return f.sdk.Tracer(name, opts...)
}

// Unwrap returns the SDK provider the filter wraps (documented assertion:
// interface{ Unwrap() *sdktrace.TracerProvider }; prefer SDKTracerProvider).
func (f *scopeFilterProvider) Unwrap() *sdktrace.TracerProvider { return f.sdk }

// ForceFlush flushes the SDK provider.
func (f *scopeFilterProvider) ForceFlush(ctx context.Context) error { return f.sdk.ForceFlush(ctx) }

// Shutdown shuts down the SDK provider, as calling it on the unwrapped provider
// would (idempotent in the SDK). The helper's own Shutdown remains the way to
// stop the pipeline.
func (f *scopeFilterProvider) Shutdown(ctx context.Context) error { return f.sdk.Shutdown(ctx) }

// installedFilter is the filter the last successful Setup installed (nil: none).
// The helper's HTTP transport and handler read it: they may take an SDK
// provider from the parent span, which bypasses the global filter.
var installedFilter atomic.Pointer[scopeFilterProvider]

// disabledByFilter returns a disabled tracer when the installed filter disables
// name, else nil.
func disabledByFilter(name string) trace.Tracer {
	if f := installedFilter.Load(); f != nil && f.matcher.disabled(name) {
		return f.off
	}
	return nil
}

// SDKTracerProvider returns the SDK TracerProvider of the current global
// provider, unwrapped: the global itself when it is a *sdktrace.TracerProvider,
// else what its Unwrap() *sdktrace.TracerProvider method returns (the
// WithDisabledTracers wrapper has one). It reads the global, not the helper's
// state: after the helper's Shutdown it returns the shut-down provider with
// true, and when the application replaced the global with its own SDK provider
// or with a type that has such an Unwrap, it returns that provider with true.
// It returns false when the global is neither (before Setup, with traces or the
// SDK disabled) or Unwrap returns nil. Use it instead of
// otel.GetTracerProvider().(*sdktrace.TracerProvider), which fails while the
// option holds a pattern.
func SDKTracerProvider() (*sdktrace.TracerProvider, bool) {
	switch tp := otel.GetTracerProvider().(type) {
	case *sdktrace.TracerProvider:
		return tp, true
	case interface {
		Unwrap() *sdktrace.TracerProvider
	}:
		if sdk := tp.Unwrap(); sdk != nil {
			return sdk, true
		}
	}
	return nil, false
}

// tracerProviderFor is the global provider Setup installs for tp: tp itself
// without a usable pattern (SF1: the same object), else the filter around it.
// It reports the patterns and the SF7 warnings once for this Setup.
func tracerProviderFor(tp *sdktrace.TracerProvider, patterns []string) (trace.TracerProvider, *scopeFilterProvider) {
	m := newTracerMatcher(patterns)
	if m == nil {
		return tp, nil
	}
	reportDisabledTracers(m.patterns)
	f := newScopeFilterProvider(tp, m)
	return f, f
}

// reportDisabledTracers writes the INFO line and the setup-time warnings of
// SF7 (design SF-D9; fixed substrings of SF-D8). Patterns come from code and
// are not secrets.
func reportDisabledTracers(patterns []string) {
	quoted := make([]string, len(patterns))
	for i, p := range patterns {
		quoted[i] = strconv.Quote(p)
	}
	diagLogger.Info("otelhelper: disabled tracers: " + strings.Join(quoted, ", "))
	for i, p := range patterns {
		if strings.Trim(p, "*") == "" {
			diagLogger.Warn("otelhelper: tracer pattern " + quoted[i] +
				" disables every tracer except the helper's own " + protectedScopePattern + " scopes")
		}
		if globIntersect(p, protectedScopePattern) {
			diagLogger.Warn("otelhelper: tracer pattern " + quoted[i] + " can match a " +
				protectedScopePattern + " name; that helper scope stays enabled")
		}
	}
}

// globIntersect reports whether some name matches both patterns (contract glob:
// "*" any run, "?" one character, everything else literal; design SF-D4). It
// walks the product of the two patterns' automata: a state is a position in
// each, a step consumes one character both sides accept, "*" may also be
// skipped. At most (len(a)+1)*(len(b)+1) states are visited.
func globIntersect(a, b string) bool {
	p, q := []rune(a), []rune(b)
	w := len(q) + 1
	seen := make([]bool, (len(p)+1)*w)
	stack := []int{0}
	seen[0] = true
	push := func(i, j int) {
		if k := i*w + j; !seen[k] {
			seen[k] = true
			stack = append(stack, k)
		}
	}
	for len(stack) > 0 {
		k := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		i, j := k/w, k%w
		if i == len(p) && j == len(q) {
			return true
		}
		if i < len(p) && p[i] == '*' {
			push(i+1, j)
		}
		if j < len(q) && q[j] == '*' {
			push(i, j+1)
		}
		if i == len(p) || j == len(q) {
			continue
		}
		// One common character: a literal on both sides must be the same.
		if p[i] != '*' && p[i] != '?' && q[j] != '*' && q[j] != '?' && p[i] != q[j] {
			continue
		}
		ni, nj := i+1, j+1
		if p[i] == '*' {
			ni = i
		}
		if q[j] == '*' {
			nj = j
		}
		push(ni, nj)
	}
	return false
}
