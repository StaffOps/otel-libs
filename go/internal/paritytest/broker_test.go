package paritytest

// Tests of the messaging kinds' schema (design MQ-D21, task MX4), the broker
// gates and the shared runner loop of broker.go. The schema rows are the same
// as in the Python, Node.js and .NET schema tests.

import (
	"encoding/json"
	"strings"
	"testing"
)

// messagingCase decodes one messaging case as Load does (typed fields and the
// UseNumber raw map), so integer literals are checked as written.
func messagingCase(t *testing.T, kind, input, expect string) Case {
	t.Helper()
	src := `{"id": "x", "kind": "` + kind + `", "env": {}, "code": {}, "input": ` + input + `, "expect": ` + expect +
		`, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}}`
	var c Case
	if err := json.Unmarshal([]byte(src), &c); err != nil {
		t.Fatalf("decode %s: %v", src, err)
	}
	dec := json.NewDecoder(strings.NewReader(src))
	dec.UseNumber()
	if err := dec.Decode(&c.Raw); err != nil {
		t.Fatalf("decode raw %s: %v", src, err)
	}
	return c
}

// TestParityMessagingSchema: malformed kafka_message / amqp_message input or
// expect values are fixture errors, never an xfail (MX4, MQ-D21).
func TestParityMessagingSchema(t *testing.T) {
	const k, a = "kafka_message", "amqp_message"
	good := [][3]string{
		{k, `{"scenario": "handler_failure", "parent": "none", "process_parent": "consumer", "link_only": true,
		   "extra_links": 0, "template": "t", "error_type": "e", "handler_error": "cancelled",
		   "preset_traceparent": false, "sentinels": true, "message_key": "k", "key_option": true}`,
			`{"span_names": ["send t"], "record_count": 0,
		   "message_headers": ["baggage", "traceparent", "traceparent"], "handler_baggage": {"absent": true},
		   "dump": {"not_contains": "secret"},
		   "spans": {"0": {"name": "send t", "kind": "PRODUCER", "scope": "s", "schema_url": "u", "status": "ERROR",
		     "status_description": "", "server_address": "configured", "attributes": {"error.type": "x"},
		     "event_names": [], "links": ["span:0", "extra:1", "consumer", "stored"], "parent": "stored"}},
		   "records": {"0": {"severity": "ERROR", "body": "b", "context": "span:1", "attributes": {"error.type": "x"}}},
		   "metrics": {"messaging.process.duration": {"scope": "s", "schema_url": "u", "unit": "s", "count": 1,
		     "series": {"0": {"count": 1, "value": {"gte": 0}, "exemplar": "none", "server_address": "absent",
		       "attributes": {"error.type": "x"}}}}}}`},
		{a, `{"scenario": "nack", "settlement": "reject", "requeue": true, "queue": "temporary", "exchange": "default"}`,
			`{"metrics": {"otelhelper.rabbitmq.queue.messages": {"series": {"0": {"value": 3}}}}}`},
		{a, `{"scenario": "queue_depth", "missing_queue": false}`, `{}`},
		{k, `{"scenario": "outbox_relay", "stored_context": "missing_traceparent"}`, `{}`},
		{k, `{"scenario": "send_fire_and_forget", "oversize": true}`, `{}`},
		{k, `{"scenario": "send_then_process", "duplicate_traceparent": true}`, `{}`},
		{k, `{"scenario": "send_fire_and_forget", "no_ack": true}`, `{}`},
		{k, `{"scenario": "send_then_process", "tombstone": true}`, `{}`},
		{a, `{"scenario": "closed_channel"}`, `{}`},
		{a, `{"scenario": "returned_message"}`, `{}`},
	}
	for i, g := range good {
		if errs := ValidateCase(messagingCase(t, g[0], g[1], g[2])); len(errs) != 0 {
			t.Errorf("good row %d rejected: %v", i, errs)
		}
	}
	const stp = `{"scenario": "send_then_process"}`
	bad := [][3]string{
		{k, `{}`, `{}`},
		{k, `{"scenario": "nack"}`, `{}`},
		{a, `{"scenario": "send_fire_and_forget"}`, `{}`},
		{k, `{"scenario": "closed_channel"}`, `{}`},
		{k, `{"scenario": "returned_message"}`, `{}`},
		{a, `{"scenario": "send_then_process", "tombstone": true}`, `{}`},
		{k, `{"scenario": "send_then_process", "no_ack": true}`, `{}`},
		{k, `{"scenario": "handler_failure", "tombstone": true}`, `{}`},
		{k, `{"scenario": "send_fire_and_forget", "no_ack": "yes"}`, `{}`},
		{k, `{"scenario": "send_then_process", "queue": "named"}`, `{}`},
		{a, `{"scenario": "send_then_process", "key_option": true}`, `{}`},
		{k, `{"scenario": "send_then_process", "parent": "local"}`, `{}`},
		{k, `{"scenario": "send_then_process", "link_only": "true"}`, `{}`},
		{k, `{"scenario": "send_then_process", "extra_links": -1}`, `{}`},
		{k, `{"scenario": "send_then_process", "extra_links": 1.0}`, `{}`},
		{k, `{"scenario": "send_then_process", "template": ""}`, `{}`},
		{k, `{"scenario": "send_then_process", "error_type": "e"}`, `{}`},
		{k, `{"scenario": "handler_failure", "handler_error": "timeout"}`, `{}`},
		{k, `{"scenario": "send_then_process", "stored_context": "valid"}`, `{}`},
		{a, `{"scenario": "handler_failure", "requeue": true}`, `{}`},
		{a, `{"scenario": "send_then_process", "settlement": "nack"}`, `{}`},
		{k, stp, `{"metric": {"count": 1}}`},
		{k, stp, `{"spans": {"0": {"links": ["extra:x"]}}}`},
		{k, stp, `{"spans": {"0": {"parent": "extra:0"}}}`},
		{k, stp, `{"spans": {"0": {"duration_s": 1}}}`},
		{k, stp, `{"records": {"0": {"scope": "s"}}}`},
		{k, stp, `{"records": {"0": {"context": "stored"}}}`},
		{k, stp, `{"metrics": {}}`},
		{k, stp, `{"metrics": {"otelhelper.rabbitmq.queue.messages": {"count": 1}}}`},
		{k, stp, `{"metrics": {"messaging.process.duration": {"points": 1}}}`},
		{k, stp, `{"metrics": {"messaging.process.duration": {"series": {"0": {"exemplar": "root"}}}}}`},
		{k, stp, `{"message_headers": ["traceparent", "baggage"]}`},
		{k, stp, `{"message_headers": "traceparent"}`},
		{k, stp, `{"handler_baggage": {"value": "1"}}`},
		{k, stp, `{"dump": "x"}`},
		{k, stp, `{"dump": {"text": "x"}}`},
		{k, stp, `{"record_count": -1}`},
		{k, stp, `{"span_names": "send"}`},
	}
	for i, b := range bad {
		if errs := ValidateCase(messagingCase(t, b[0], b[1], b[2])); len(errs) == 0 {
			t.Errorf("bad row %d accepted: %s input %s expect %s", i, b[0], b[1], b[2])
		}
	}
}

func TestBrokerAddress(t *testing.T) {
	env := func(vars map[string]string) func(string) string {
		return func(k string) string { return vars[k] }
	}
	for _, tt := range []struct {
		name, kind             string
		vars                   map[string]string
		wantAddr, wantSkip, ok string
	}{
		{"kafka address", "kafka_message", map[string]string{"PARITY_KAFKA_BOOTSTRAP": "localhost:9092"}, "localhost:9092", "", "addr"},
		{"rabbitmq address", "amqp_message", map[string]string{"PARITY_RABBITMQ_URI": "amqp://localhost/"}, "amqp://localhost/", "", "addr"},
		{"kafka missing", "kafka_message", nil, "", "PARITY_KAFKA_BOOTSTRAP unset", "skip"},
		{"rabbitmq missing, required", "amqp_message", map[string]string{"PARITY_REQUIRE_RABBITMQ": "1"}, "", "", "fail"},
		{"another kind", "mongo_command", map[string]string{"PARITY_KAFKA_BOOTSTRAP": "x"}, "", "", "fail"},
	} {
		addr, skip, fail := BrokerAddress(tt.kind, env(tt.vars))
		switch tt.ok {
		case "addr":
			if addr != tt.wantAddr || skip != "" || fail != "" {
				t.Errorf("%s: got %q %q %q", tt.name, addr, skip, fail)
			}
		case "skip":
			if addr != "" || !strings.Contains(skip, tt.wantSkip) || fail != "" {
				t.Errorf("%s: got %q %q %q", tt.name, addr, skip, fail)
			}
		case "fail":
			if addr != "" || skip != "" || fail == "" {
				t.Errorf("%s: got %q %q %q", tt.name, addr, skip, fail)
			}
		}
	}
}

func TestJudge(t *testing.T) {
	for _, tt := range []struct {
		name, status, adapterErr string
		mismatches               []string
		want                     Outcome
		msg                      string
	}{
		{"pass", "pass", "", nil, OutcomePass, ""},
		{"pass with mismatch", "pass", "", []string{"m"}, OutcomeFail, "failed"},
		{"xfail holds", "xfail:MX5", "", []string{"m"}, OutcomeXFail, "XFAIL xfail:MX5"},
		{"strict xpass", "xfail:MX5", "", nil, OutcomeFail, "XPASS (strict)"},
		{"adapter error beats xfail", "xfail:MX5", "boom", []string{"m"}, OutcomeFail, "adapter error"},
		{"skip reaching Judge", "skip:MX5-broker", "", []string{"m"}, OutcomeFail, "not pass or xfail"},
	} {
		got, msg := Judge("kafka.x", tt.status, tt.adapterErr, tt.mismatches)
		if got != tt.want || !strings.Contains(msg, tt.msg) {
			t.Errorf("%s: got %v %q, want %v containing %q", tt.name, got, msg, tt.want, tt.msg)
		}
	}
}

// TestRunBrokerCasesPlaceholderIsAnXFail: until a package lands, its runner
// answers with a setup error, which is a behavior mismatch: the strict xfail
// holds and the run stays green (MX4), and the runner gets the gate's address.
func TestRunBrokerCasesPlaceholderIsAnXFail(t *testing.T) {
	t.Setenv("PARITY_KAFKA_BOOTSTRAP", "localhost:9092")
	c := messagingCase(t, "kafka_message", `{"scenario": "send_then_process"}`, `{"span_names": []}`)
	c.ID = "kafka.placeholder"
	c.Status["go"] = "xfail:MX5"
	skipped := messagingCase(t, "kafka_message", `{"scenario": "send_then_process"}`, `{}`)
	skipped.ID = "kafka.skipped"
	skipped.Status["go"] = "skip:MX5-broker"
	other := messagingCase(t, "amqp_message", `{"scenario": "send_then_process"}`, `{}`)
	calls := 0
	RunBrokerCases(t, []Case{c, skipped, other}, "kafka_message", func(_ *testing.T, got Case, addr string) (map[string]any, string) {
		calls++
		if got.ID != "kafka.placeholder" || addr != "localhost:9092" {
			t.Errorf("runner called with %s at %q", got.ID, addr)
		}
		return map[string]any{"error": "kafka_message: no package yet (task MX5)"}, ""
	})
	if calls != 1 {
		t.Errorf("runner called %d times, want 1 (the skip status runs nothing)", calls)
	}
}

// TestMessagingCasesInFixture: the fixture has cases of both kinds, and every
// one is well formed (the core runner validates them too, then skips them).
func TestMessagingCasesInFixture(t *testing.T) {
	counts := map[string]int{}
	for _, c := range loadFixture(t) {
		if _, ok := BrokerGates[c.Kind]; !ok {
			continue
		}
		counts[c.Kind]++
		if errs := ValidateCase(c); len(errs) != 0 {
			t.Errorf("%s: %v", c.ID, errs)
		}
	}
	for kind := range BrokerGates {
		if counts[kind] == 0 {
			t.Errorf("the fixture has no %s case", kind)
		}
	}
}
