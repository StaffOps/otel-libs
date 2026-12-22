package paritytest

// Broker gates and the shared runner loop of the messaging kinds kafka_message
// and amqp_message (parity/README.md; design MQ-D21 of
// specs/messaging-instrumentation, task MX4). The core runner
// (go/parity_test.go) validates these cases and skips them, so the core never
// requires a Kafka or RabbitMQ client; the parity tests of go/ext/otelkafka
// (task MX5) and go/ext/otelrabbitmq (task MX6) call RunBrokerCases with their
// scenario runner, as go/ext/otelmongo does for mongo_command.

import (
	"fmt"
	"os"
	"strings"
	"testing"
)

// BrokerGate names the environment variables of one messaging kind's broker.
type BrokerGate struct {
	// Address holds the broker's address, passed to the scenario runner.
	Address string
	// Require, when set (CI), makes a missing Address a failure instead of a skip.
	Require string
}

// BrokerGates are the gates of the messaging kinds, the same variables in the
// four runners.
var BrokerGates = map[string]BrokerGate{
	"kafka_message": {Address: "PARITY_KAFKA_BOOTSTRAP", Require: "PARITY_REQUIRE_KAFKA"},
	"amqp_message":  {Address: "PARITY_RABBITMQ_URI", Require: "PARITY_REQUIRE_RABBITMQ"},
}

// BrokerAddress resolves the gate of kind through getenv. Exactly one result
// is non-empty: the broker's address, a skip reason (no address), or a
// failure (Require set without an address, or a kind without a gate).
func BrokerAddress(kind string, getenv func(string) string) (addr, skip, fail string) {
	g, ok := BrokerGates[kind]
	if !ok {
		return "", "", fmt.Sprintf("%q is not a broker kind", kind)
	}
	if a := getenv(g.Address); a != "" {
		return a, "", ""
	}
	if getenv(g.Require) != "" {
		return "", "", fmt.Sprintf("%s is set but %s is not: the %s cases cannot run", g.Require, g.Address, kind)
	}
	return "", fmt.Sprintf("case needs a broker (%s unset; see parity/README.md)", g.Address), ""
}

// Outcome is the result of one case under its status.
type Outcome int

const (
	// OutcomePass: status pass and no mismatch.
	OutcomePass Outcome = iota
	// OutcomeXFail: status xfail and a behavior mismatch, as expected.
	OutcomeXFail
	// OutcomeFail fails the run.
	OutcomeFail
)

// Judge applies a case's go status to its result (parity/README.md
// "status"): an adapter error fails whatever the status, only a behavior
// mismatch satisfies an xfail, and an xfail without one fails (strict). Skip
// statuses are handled before the case runs, so here they fail.
func Judge(id, status, adapterErr string, mismatches []string) (Outcome, string) {
	switch {
	case adapterErr != "":
		return OutcomeFail, "adapter error (fails regardless of status): " + adapterErr
	case status == "pass" && len(mismatches) > 0:
		return OutcomeFail, fmt.Sprintf("parity case %s failed:\n  %s", id, strings.Join(mismatches, "\n  "))
	case status == "pass":
		return OutcomePass, ""
	case !strings.HasPrefix(status, "xfail:"):
		return OutcomeFail, fmt.Sprintf("%s: status %q is not pass or xfail", id, status)
	case len(mismatches) == 0:
		return OutcomeFail, fmt.Sprintf("XPASS (strict): %s passes but is marked %q; flip its go status to \"pass\"", id, status)
	}
	return OutcomeXFail, fmt.Sprintf("XFAIL %s (expected): %s", status, strings.Join(mismatches, "; "))
}

// RunBrokerCases runs every case of kind, one at a time (the cases share the
// broker's fixed topics and queues), with the shared go status. run gets the
// broker address of the kind's gate and returns the case's snapshot, or an
// adapter error. A fixture without a case of kind fails.
func RunBrokerCases(t *testing.T, cases []Case, kind string, run func(t *testing.T, c Case, addr string) (map[string]any, string)) {
	t.Helper()
	ran := 0
	for _, c := range cases {
		if c.Kind != kind {
			continue
		}
		ran++
		t.Run(c.ID, func(t *testing.T) {
			if errs := ValidateCase(c); len(errs) > 0 {
				t.Fatalf("fixture error (fails regardless of status): %s", strings.Join(errs, "; "))
			}
			status := c.Status["go"]
			if strings.HasPrefix(status, "skip:") {
				t.Skip(status)
			}
			addr, skip, fail := BrokerAddress(kind, os.Getenv)
			if fail != "" {
				t.Fatal(fail)
			}
			if skip != "" {
				t.Skip(skip)
			}
			snap, adapterErr := run(t, c, addr)
			var mismatches []string
			if adapterErr == "" {
				mismatches = MatchExpect(c.Expect, snap)
			}
			switch outcome, msg := Judge(c.ID, status, adapterErr, mismatches); outcome {
			case OutcomeFail:
				t.Error(msg)
			case OutcomeXFail:
				t.Skip(msg)
			}
		})
	}
	if ran == 0 {
		t.Fatalf("the fixture has no %s case", kind)
	}
}
