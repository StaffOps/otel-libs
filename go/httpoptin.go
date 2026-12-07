package otelhelper

// The HTTP opt-in metrics switch on otelhttp v0.73.0 (contract D1 "HTTP opt-in
// metrics", A30; specs/semconv-v1.45 design SV-D14 item 4, task SM17).
//
// otelhttp creates an opt-in instrument only when
// OTEL_GO_X_HTTP_METRICS_OPTIN lists its name at the moment a handler or a
// transport is constructed. The order, per metric name: the code option
// (WithHTTPOptInMetrics) > the names the user lists in that variable >
// OTEL_HELPER_HTTP_OPT_IN_METRICS > off.

import (
	"os"
	"strings"
	"sync"
)

// envOtelhttpMetricsOptIn is otelhttp's own (experimental) variable: a
// comma-separated list of metric names.
const envOtelhttpMetricsOptIn = "OTEL_GO_X_HTTP_METRICS_OPTIN"

// The helper writes its additions between these two entries, so that it, and a
// helper in a child process that inherits the variable, can tell them from the
// user's. otelhttp compares whole entries with metric names and ignores these.
const (
	optInAddedBegin = "otelhelper-added"
	optInAddedEnd   = "otelhelper-end"
)

// The opt-in metrics otelhttp v0.73.0 can record, by the constructor that reads the variable.
var (
	otelhttpServerOptIn = []string{"http.server.request.body.size", "http.server.response.body.size"}
	otelhttpClientOptIn = []string{"http.client.request.body.size", "http.client.active_requests"}
)

// otelhttpOptIn is what the helper knows about envOtelhttpMetricsOptIn.
var otelhttpOptIn httpOptInState

type httpOptInState struct {
	mu           sync.Mutex
	resolved     bool // a Setup resolved the switch: constructors leave the variable alone
	builtWithout bool // a handler or transport was built without its opt-in names
}

// listsMetric reports whether list holds name, read as otelhttp reads it
// (internal/x ListFeature.Enabled).
func listsMetric(list, name string) bool {
	for _, v := range strings.Split(list, ",") {
		if strings.TrimSpace(v) == name {
			return true
		}
	}
	return false
}

// userOptIn is the variable without the helper's own additions, whoever made
// them: an earlier Setup or constructor, or the parent process. Entries the
// application adds before or after them are the user's.
func userOptIn() string {
	var user []string
	entries := strings.Split(os.Getenv(envOtelhttpMetricsOptIn), ",")
	for i := 0; i < len(entries); i++ {
		if strings.TrimSpace(entries[i]) == optInAddedBegin {
			if n := indexEntry(entries[i:], optInAddedEnd); n > 0 {
				i += n
				continue
			}
		}
		user = append(user, entries[i])
	}
	return strings.Join(user, ",")
}

func indexEntry(entries []string, want string) int {
	for i, e := range entries {
		if strings.TrimSpace(e) == want {
			return i
		}
	}
	return -1
}

// enableOptIn adds the names otelhttp can record and the user does not list to
// the variable, keeping the user's entries.
func enableOptIn() {
	value := userOptIn()
	var added []string
	for _, names := range [][]string{otelhttpServerOptIn, otelhttpClientOptIn} {
		for _, name := range names {
			if !listsMetric(value, name) {
				added = append(added, name)
			}
		}
	}
	if len(added) > 0 {
		if value != "" {
			value += ","
		}
		value += optInAddedBegin + "," + strings.Join(added, ",") + "," + optInAddedEnd
	}
	if value != os.Getenv(envOtelhttpMetricsOptIn) {
		_ = os.Setenv(envOtelhttpMetricsOptIn, value) // fails only for an invalid name or a NUL byte
	}
}

// resolve applies the switch a Setup resolved and returns the user's own
// value of the variable.
func (s *httpOptInState) resolve(on bool) (user string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.resolved = true
	user = userOptIn()
	if !on {
		return user
	}
	enableOptIn()
	if s.builtWithout {
		warnOncePerProcess("http-opt-in-built-early",
			"otelhelper: HTTP opt-in metrics were turned on after NewHTTPHandler or NewHTTPTransport was called: what was built before records only the metrics "+
				envOtelhttpMetricsOptIn+" listed then; call Setup first, or set "+EnvHTTPOptInMetrics+"=true in the environment")
	}
	return user
}

// prepare runs before a constructor that records names. Before any Setup, a
// handler or client built at package level still follows
// OTEL_HELPER_HTTP_OPT_IN_METRICS.
func (s *httpOptInState) prepare(names []string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.resolved && asciiLower(trimWS(os.Getenv(EnvHTTPOptInMetrics))) == "true" {
		enableOptIn()
	}
	current := os.Getenv(envOtelhttpMetricsOptIn)
	for _, name := range names {
		if !listsMetric(current, name) {
			s.builtWithout = true
		}
	}
}
