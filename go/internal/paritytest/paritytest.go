// Package paritytest is the parity fixture's loader, format validator,
// expectation matcher and status helpers (ADR-008; format in
// parity/README.md), shared by the core module's runner (go/parity_test.go)
// and the runner of go/ext/otelmongo (specs/mongodb-instrumentation design
// MG-D8, owner question Q4, task MT4), which cannot import the core's test
// files. Internal to the otel-libs Go modules; test support only, never
// imported by library code. Semantics mirror python/tests/test_parity.py.
package paritytest

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"reflect"
	"regexp"
	"sort"
	"strings"
)

// Case is one fixture case. Raw is the case as decoded with json.UseNumber,
// for the key-level and integer-literal checks of ValidateCase.
type Case struct {
	ID     string            `json:"id"`
	Kind   string            `json:"kind"`
	Env    map[string]string `json:"env"`
	Code   map[string]any    `json:"code"`
	Input  map[string]any    `json:"input"`
	Expect map[string]any    `json:"expect"`
	Status map[string]string `json:"status"`

	Raw map[string]any `json:"-"`
}

// Load reads the fixture at path. A case whose shape does not decode (e.g.
// env not an object) becomes a case of kind "<malformed>", a per-case fixture
// error, instead of failing the whole load.
func Load(path string) ([]Case, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read fixture: %w", err)
	}
	var f struct {
		Cases []json.RawMessage `json:"cases"`
	}
	if err := json.Unmarshal(raw, &f); err != nil {
		return nil, fmt.Errorf("parse fixture: %w", err)
	}
	cases := make([]Case, 0, len(f.Cases))
	for i, rc := range f.Cases {
		c, err := DecodeCase(rc)
		if err != nil {
			c = Case{ID: fmt.Sprintf("malformed-case-%d", i), Kind: "<malformed>"}
			c.Raw, _ = decodeRaw(rc)
		}
		cases = append(cases, c)
	}
	return cases, nil
}

// DecodeCase decodes one case: the typed fields, and Raw with UseNumber, so
// number literals are kept as written (input.response_status must be an
// integer literal: 500.0 and 5e2 are rejected, as in the other runners).
func DecodeCase(src []byte) (Case, error) {
	var c Case
	if err := json.Unmarshal(src, &c); err != nil {
		return Case{}, err
	}
	raw, err := decodeRaw(src)
	if err != nil {
		return Case{}, err
	}
	c.Raw = raw
	return c, nil
}

func decodeRaw(src []byte) (map[string]any, error) {
	dec := json.NewDecoder(bytes.NewReader(src))
	dec.UseNumber()
	var raw map[string]any
	err := dec.Decode(&raw)
	return raw, err
}

// Contains reports whether list holds s.
func Contains(list []string, s string) bool {
	for _, e := range list {
		if e == s {
			return true
		}
	}
	return false
}

// Truncate cuts s to 300 bytes for a mismatch message.
func Truncate(s string) string {
	if len(s) > 300 {
		return s[:300] + "…"
	}
	return s
}

// SortedKeys returns the keys of m in order.
func SortedKeys(m map[string]any) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

// snapshotSchema lists, per kind, the expect keys a case may use. An expect
// key outside the schema is a fixture bug and fails the case hard (it would
// otherwise "fail as expected" and satisfy an xfail).
var commonExpectKeys = []string{"error", "warning", "warning_count", "log", "diagnostics", "helper_log", "console"}

// caseKeys are the only top-level keys a case may have; requiredCaseKeys must
// all be present (same set as python/tests/test_parity.py).
var (
	caseKeys         = []string{"id", "kind", "requirement", "note", "env", "code", "input", "expect", "status"}
	requiredCaseKeys = []string{"id", "kind", "env", "code", "expect", "status"}
	statusOverride   = regexp.MustCompile(`^python@sdk>=[\d.]+$`)
)

var snapshotSchema = map[string][]string{
	"resolve":          {"resource", "metric_exporters", "metric_export_interval_ms", "log_level", "prometheus_metrics_port", "prometheus_metrics_host", "http_opt_in_metrics", "exemplar_filter"},
	"export":           {"received"},
	"sampler":          {"sampled", "attributes"},
	"propagation":      {"headers", "traceparent", "tracestate"},
	"http_server":      {"server_spans", "server_continues_inbound", "response_statuses", "requests_counted", "handler_child_spans", "scrape", "server_span_error_type", "server_span_attrs", "resource_schema_url"},
	"grpc_server":      {"server_spans", "rpcs_counted", "call_ok", "server_span_status", "server_span_name", "client_span_name", "server_span_error_type", "client_span_error_type", "server_span_attrs", "client_span_attrs"},
	"logging":          {},
	"metrics_scrape":   {"scrape", "scrape_status"},
	"metrics_listener": {"listener_statuses"},
	"fork":             {"instance_ids", "instance_ids_distinct"},
	// scope_filter: design SF-D8 of specs/scope-filter (SFT3, 2026-12-10).
	"scope_filter": {"span_names", "child_parent", "injected_parent", "metric_names"},
	// mongo_command: design MG-D8 of specs/mongodb-instrumentation (MT3, 2026-12-10).
	// The core runner validates it and skips it; the runner of go/ext/otelmongo runs it (task MT4).
	"mongo_command": {"span_names", "spans", "app_span_attribute_keys", "records", "record_count", "metric", "operation_names"},
	// kafka_message / amqp_message: design MQ-D21 of specs/messaging-instrumentation (MX4, 2026-12-12).
	// The core runner validates them and skips them; the runners of go/ext/otelkafka and
	// go/ext/otelrabbitmq run them (tasks MX5, MX6) through RunBrokerCases.
	"kafka_message": messagingExpectKeys,
	"amqp_message":  messagingExpectKeys,
}

var messagingExpectKeys = []string{"span_names", "spans", "records", "record_count", "metrics", "message_headers", "handler_baggage", "dump"}

// messagingInput: the input keys of both messaging kinds; each kind adds its own in inputSchema.
var messagingInput = []string{"scenario", "parent", "process_parent", "link_only", "extra_links", "template", "error_type",
	"handler_error", "stored_context", "preset_traceparent", "sentinels"}

// listenerRequestRe is one metrics_listener request: "METHOD /path".
var listenerRequestRe = regexp.MustCompile(`^[A-Z]+ /\S*$`)

var inputSchema = map[string][]string{
	"sampler":          {"scenario"},
	"propagation":      {"traceparent", "tracestate"},
	"http_server":      {"requests", "traceparent", "child_span", "allow_server_error", "response_status"},
	"grpc_server":      {"method"},
	"metrics_listener": {"requests", "connect_host"},
	"logging":          {"attributes", "in_span"},
	"scope_filter":     {"scope", "obtain", "parent", "explicit_context", "subscribe", "library_meter"},
	"mongo_command":    {"scenario", "failpoint", "client_timeout_ms", "retry_reads", "metric_target", "parent"},
	"kafka_message":    append(append([]string{}, messagingInput...), "duplicate_traceparent", "message_key", "key_option", "oversize", "no_ack", "tombstone"),
	"amqp_message":     append(append([]string{}, messagingInput...), "queue", "exchange", "settlement", "requeue", "missing_queue"),
}

// scope_filter value sets (SF-D8). An expectation outside them, or an unsorted
// list, could never match the sorted snapshot and would satisfy an xfail
// silently, so it is a fixture error.
var (
	scopeFilterSpanNames   = []string{"parity-child", "parity-library", "parity-parent"}
	scopeFilterChildParent = []string{"library", "parent", "remote", "root", "other", "not_recorded"}
	scopeFilterInjected    = []string{"library", "parent", "remote", "root", "other"}
	scopeFilterInputEnums  = map[string][]string{"obtain": {"before_setup", "after_setup"}, "parent": {"local", "remote", "none"}}
)

// sortedStrings reports whether v is a list of strings in strictly ascending
// order, each in allowed (nil: any string).
func sortedStrings(v any, allowed []string) bool {
	list, ok := v.([]any)
	if !ok {
		return false
	}
	prev := ""
	for i, e := range list {
		s, isStr := e.(string)
		if !isStr || (i > 0 && s <= prev) || (allowed != nil && !Contains(allowed, s)) {
			return false
		}
		prev = s
	}
	return true
}

// validateScopeFilter checks the scope_filter input and expect values, and the
// code key disabled_tracers in any kind (a list of strings).
func validateScopeFilter(c Case) []string {
	var errs []string
	if v, ok := c.Code["disabled_tracers"]; ok && !isStringList(v) {
		errs = append(errs, "code.disabled_tracers must be a list of strings")
	}
	if c.Kind != "scope_filter" {
		return errs
	}
	for k, v := range c.Input {
		switch k {
		case "scope":
			if s, ok := v.(string); !ok || s == "" {
				errs = append(errs, "input.scope must be a non-empty string")
			}
		case "obtain", "parent":
			if s, _ := v.(string); !Contains(scopeFilterInputEnums[k], s) {
				errs = append(errs, fmt.Sprintf("input.%s must be one of %v", k, scopeFilterInputEnums[k]))
			}
		case "explicit_context", "subscribe", "library_meter":
			if _, ok := v.(bool); !ok {
				errs = append(errs, fmt.Sprintf("input.%s must be a boolean", k))
			}
		}
	}
	if v, ok := c.Expect["span_names"]; ok && !sortedStrings(v, scopeFilterSpanNames) {
		errs = append(errs, fmt.Sprintf("expect.span_names must be a sorted list of %v", scopeFilterSpanNames))
	}
	if v, ok := c.Expect["metric_names"]; ok {
		if list, _ := v.([]any); !sortedStrings(v, nil) || len(list) == 0 {
			errs = append(errs, "expect.metric_names must be a non-empty sorted list of strings")
		}
		if lm, _ := c.Input["library_meter"].(bool); !lm {
			errs = append(errs, "expect.metric_names needs input.library_meter true")
		}
	}
	for k, allowed := range map[string][]string{"child_parent": scopeFilterChildParent, "injected_parent": scopeFilterInjected} {
		if v, ok := c.Expect[k]; ok {
			if s, _ := v.(string); !Contains(allowed, s) {
				errs = append(errs, fmt.Sprintf("expect.%s must be one of %v", k, allowed))
			}
		}
	}
	return errs
}

// mongo_command value sets (MG-D8, parity/README.md). Same rules in the four
// runners: a shape no snapshot can have would fail every run and so satisfy an
// xfail silently, so it is a fixture error.
var (
	mongoScenarios = []string{"find", "find_one", "find_one_cancelled", "cursor_batches", "insert_many_ordered_duplicate",
		"insert_many_unordered_duplicate", "bulk_write_mixed_ordered_duplicate", "bulk_write_unordered_duplicate_update",
		"insert_many_two_batches", "bulk_names_and_size", "client_bulk_write", "client_bulk_write_errors", "change_stream_resume",
		"count_names", "cleanup_commands", "sensitive_command", "operation_name_table"}
	mongoSpanFields = []string{"name", "kind", "scope", "status", "status_description", "server_address", "status_code_consistent",
		"attributes", "event_names", "events", "links", "parent", "duration_s"}
	mongoEventFields  = []string{"name", "attributes"}
	mongoRecordFields = []string{"scope", "severity", "body", "attributes", "context"}
	mongoMetricFields = []string{"scope", "unit", "count", "series"}
	mongoSeriesFields = []string{"attributes", "count", "exemplar", "server_address"}
	mongoEnums        = map[string][]string{
		"status":         {"UNSET", "ERROR", "OK"},
		"kind":           {"CLIENT", "INTERNAL", "SERVER", "PRODUCER", "CONSUMER"},
		"server_address": {"configured", "other", "absent"},
	}
	// mongoRefs: the named references of each field, plus "span:<index>".
	mongoRefs = map[string][]string{
		"parent":   {"app", "root", "other"},
		"links":    {"app", "other"},
		"context":  {"app", "other", "none"},
		"exemplar": {"app", "other", "none"},
	}
	mongoIndexRe   = regexp.MustCompile(`^(0|[1-9][0-9]*)$`)
	mongoSpanRefRe = regexp.MustCompile(`^span:(0|[1-9][0-9]*)$`)
	// failCommand data keys the fixture may set (appName is the driver's):
	// integers, flags, the rest any JSON.
	mongoFailpointInts  = []string{"errorCode", "blockTimeMS"}
	mongoFailpointFlags = []string{"closeConnection", "blockConnection", "failInternalCommands"}
	mongoFailpointOther = []string{"failCommands", "errorLabels", "writeConcernError", "errorExtraInfo"}
)

// intLiteral reports whether v (decoded with UseNumber, from c.Raw) is an
// integer literal of at least lowest: 1.0 and 1e0 are rejected, as in Python.
func intLiteral(v any, lowest int64) bool {
	n, ok := v.(json.Number)
	if !ok || !integerLiteral.MatchString(n.String()) {
		return false
	}
	i, err := n.Int64()
	return err == nil && i >= lowest
}

// mongoLeaf: a JSON scalar or a matcher object (a plain object would be
// matched key by key and never hold).
func mongoLeaf(path string, v any) []string {
	switch x := v.(type) {
	case []any:
		return []string{path + " must be a value or a matcher object"}
	case map[string]any:
		for k := range x {
			if !matcherKeys[k] {
				return []string{path + " must be a value or a matcher object"}
			}
		}
		if len(x) == 0 {
			return []string{path + " must be a value or a matcher object"}
		}
	}
	return nil
}

func mongoAttrs(path string, v any) []string {
	if m, ok := v.(map[string]any); !ok || len(m) == 0 || isMatcher(m) {
		return []string{path + " must map attribute names to values or matchers"}
	}
	return nil
}

func mongoRef(path string, v any, field string) []string {
	if s, ok := v.(string); ok && (Contains(mongoRefs[field], s) || mongoSpanRefRe.MatchString(s)) {
		return nil
	}
	return []string{fmt.Sprintf("%s must be one of %v or span:<index>", path, mongoRefs[field])}
}

// mongoObject checks an object of known fields (not a matcher), each field
// with mongoField.
func mongoObject(path string, v any, fields []string) []string {
	m, ok := v.(map[string]any)
	if !ok || len(m) == 0 || isMatcher(m) {
		return []string{fmt.Sprintf("%s must be an object of %v", path, fields)}
	}
	var errs []string
	for _, k := range SortedKeys(m) {
		if !Contains(fields, k) {
			errs = append(errs, fmt.Sprintf("%s.%s is not a field (%v)", path, k, fields))
			continue
		}
		errs = append(errs, mongoField(k, m[k], path+"."+k)...)
	}
	return errs
}

// mongoIndexed checks a non-empty object keyed by decimal indexes ("0", "1",
// ...), each an object of known fields.
func mongoIndexed(path string, v any, fields []string) []string {
	m, ok := v.(map[string]any)
	ok = ok && len(m) > 0
	for k := range m {
		ok = ok && mongoIndexRe.MatchString(k)
	}
	if !ok {
		return []string{path + " must be a non-empty object keyed by decimal indexes"}
	}
	var errs []string
	for _, k := range SortedKeys(m) {
		errs = append(errs, mongoObject(path+"."+k, m[k], fields)...)
	}
	return errs
}

// mongoField checks one field of a span, event, record, metric or series.
func mongoField(k string, x any, path string) []string {
	if allowed, ok := mongoEnums[k]; ok {
		if s, isStr := x.(string); isStr && Contains(allowed, s) {
			return nil
		}
		return []string{fmt.Sprintf("%s must be one of %v", path, allowed)}
	}
	switch k {
	case "parent", "context", "exemplar":
		return mongoRef(path, x, k)
	case "links":
		list, ok := x.([]any)
		if !ok {
			return []string{path + " must be a list"}
		}
		var errs []string
		for i, r := range list {
			errs = append(errs, mongoRef(fmt.Sprintf("%s[%d]", path, i), r, "links")...)
		}
		return errs
	case "attributes":
		return mongoAttrs(path, x)
	case "event_names":
		if !isStringList(x) {
			return []string{path + " must be a list of strings"}
		}
		return nil
	case "status_code_consistent":
		if _, ok := x.(bool); !ok {
			return []string{path + " must be a boolean"}
		}
		return nil
	case "events":
		return mongoIndexed(path, x, mongoEventFields)
	case "series":
		return mongoIndexed(path, x, mongoSeriesFields)
	}
	return mongoLeaf(path, x)
}

// validateMongo checks the mongo_command input and expect values (design
// MG-D8; the same rules in the four runners).
func validateMongo(c Case) []string {
	if c.Kind != "mongo_command" {
		return nil
	}
	var errs []string
	rawInput, _ := c.Raw["input"].(map[string]any)
	rawExpect, _ := c.Raw["expect"].(map[string]any)
	if s, _ := c.Input["scenario"].(string); !Contains(mongoScenarios, s) {
		errs = append(errs, fmt.Sprintf("input.scenario must be one of %v", mongoScenarios))
	}
	if fp, has := c.Input["failpoint"]; has {
		m, isMap := fp.(map[string]any)
		_, hasMode := m["mode"]
		_, hasData := m["data"]
		if !isMap || len(m) != 2 || !hasMode || !hasData {
			errs = append(errs, "input.failpoint must be an object with exactly mode and data")
		}
		rawFP, _ := rawInput["failpoint"].(map[string]any)
		rawMode, _ := rawFP["mode"].(map[string]any)
		modeOK := m["mode"] == "alwaysOn"
		if _, hasTimes := rawMode["times"]; hasTimes && len(rawMode) == 1 && intLiteral(rawMode["times"], 1) {
			modeOK = true
		}
		if !modeOK {
			errs = append(errs, `input.failpoint.mode must be "alwaysOn" or {"times": <positive integer>}`)
		}
		data, _ := m["data"].(map[string]any)
		commands, _ := data["failCommands"].([]any)
		commandsOK := isStringList(data["failCommands"]) && len(commands) > 0
		for _, e := range commands {
			commandsOK = commandsOK && e != ""
		}
		if !commandsOK {
			errs = append(errs, "input.failpoint.data must be an object with a non-empty failCommands list of strings")
		}
		if _, hasApp := data["appName"]; hasApp {
			errs = append(errs, "input.failpoint.data.appName is set by the driver (the case's client), not by the fixture")
		} else {
			rawData, _ := rawFP["data"].(map[string]any)
			for _, k := range SortedKeys(data) {
				switch {
				case Contains(mongoFailpointInts, k):
					if !intLiteral(rawData[k], 0) {
						errs = append(errs, fmt.Sprintf("input.failpoint.data.%s must be an integer >= 0", k))
					}
				case Contains(mongoFailpointFlags, k):
					if _, isBool := data[k].(bool); !isBool {
						errs = append(errs, fmt.Sprintf("input.failpoint.data.%s must be a boolean", k))
					}
				case !Contains(mongoFailpointOther, k):
					errs = append(errs, fmt.Sprintf("input.failpoint.data.%s is not a failCommand key", k))
				}
			}
		}
	}
	if v, has := rawInput["client_timeout_ms"]; has && !intLiteral(v, 1) {
		errs = append(errs, "input.client_timeout_ms must be a positive integer")
	}
	for _, k := range []string{"retry_reads", "metric_target"} {
		if v, has := c.Input[k]; has {
			if _, isBool := v.(bool); !isBool {
				errs = append(errs, fmt.Sprintf("input.%s must be a boolean", k))
			}
		}
	}
	if v, has := c.Input["parent"]; has && v != "app" && v != "none" {
		errs = append(errs, `input.parent must be "app" or "none"`)
	}
	if v, has := c.Expect["span_names"]; has && !isStringList(v) {
		errs = append(errs, "expect.span_names must be a list of strings")
	}
	if v, has := c.Expect["app_span_attribute_keys"]; has && !sortedStrings(v, nil) {
		errs = append(errs, "expect.app_span_attribute_keys must be a sorted list of strings")
	}
	if v, has := rawExpect["record_count"]; has && !intLiteral(v, 0) {
		errs = append(errs, "expect.record_count must be a non-negative integer")
	}
	if v, has := c.Expect["operation_names"]; has {
		names, ok := v.(map[string]any)
		ok = ok && len(names) > 0 && !isMatcher(names)
		for _, n := range names {
			_, isStr := n.(string)
			ok = ok && isStr
		}
		if !ok {
			errs = append(errs, "expect.operation_names must be a non-empty object of strings")
		}
		if c.Input["scenario"] != "operation_name_table" {
			errs = append(errs, "expect.operation_names needs input.scenario operation_name_table")
		}
	}
	if v, has := c.Expect["spans"]; has {
		errs = append(errs, mongoIndexed("expect.spans", v, mongoSpanFields)...)
	}
	if v, has := c.Expect["records"]; has {
		errs = append(errs, mongoIndexed("expect.records", v, mongoRecordFields)...)
	}
	if v, has := c.Expect["metric"]; has {
		errs = append(errs, mongoObject("expect.metric", v, mongoMetricFields)...)
	}
	return errs
}

// kafka_message / amqp_message value sets (MQ-D21, parity/README.md). Same
// rules in the four runners, for the reason of the mongo_command ones.
var (
	messagingScenarios = map[string][]string{
		"kafka_message": {"send_then_process", "send_fire_and_forget", "outbox_relay", "handler_failure", "broker_failure"},
		"amqp_message":  {"send_then_process", "outbox_relay", "handler_failure", "broker_failure", "nack", "queue_depth", "closed_channel", "returned_message"},
	}
	messagingInputEnums = map[string][]string{
		"parent":         {"app", "none"},
		"process_parent": {"none", "consumer"},
		"handler_error":  {"exception", "cancelled"},
		"stored_context": {"valid", "missing_traceparent", "malformed_traceparent"},
		"queue":          {"named", "anonymous", "temporary"},
		"exchange":       {"named", "default"},
		"settlement":     {"nack", "reject"},
	}
	messagingInputBools = []string{"link_only", "preset_traceparent", "sentinels", "duplicate_traceparent", "key_option",
		"oversize", "requeue", "missing_queue", "no_ack", "tombstone"}
	messagingInputStrings = []string{"template", "error_type", "message_key"} // non-empty
	// messagingScenarioKeys: keys that mean something only in some scenarios;
	// anywhere else they would be ignored, so they are fixture errors.
	messagingScenarioKeys = map[string][]string{
		"error_type":            {"handler_failure"},
		"handler_error":         {"handler_failure"},
		"stored_context":        {"outbox_relay"},
		"duplicate_traceparent": {"send_then_process"},
		"oversize":              {"send_fire_and_forget"},
		"no_ack":                {"send_fire_and_forget"},
		"tombstone":             {"send_then_process"},
		"missing_queue":         {"queue_depth"},
		"settlement":            {"nack", "handler_failure"},
	}
	messagingSpanFields   = []string{"name", "kind", "scope", "schema_url", "status", "status_description", "server_address", "attributes", "event_names", "links", "parent"}
	messagingRecordFields = []string{"severity", "body", "attributes", "context"}
	messagingMetricFields = []string{"scope", "schema_url", "unit", "count", "series"}
	messagingSeriesFields = []string{"attributes", "count", "value", "exemplar", "server_address"}
	messagingMetrics      = []string{"messaging.client.operation.duration", "messaging.client.sent.messages",
		"messaging.client.consumed.messages", "messaging.process.duration"}
	messagingMetricNames = map[string][]string{
		"kafka_message": messagingMetrics,
		"amqp_message":  append(append([]string{}, messagingMetrics...), "otelhelper.rabbitmq.queue.messages"),
	}
	// messagingRefs: the named references of each field, plus "span:<index>";
	// links also take "extra:<index>".
	messagingRefs = map[string][]string{
		"parent":   {"app", "consumer", "stored", "root", "other"},
		"links":    {"app", "consumer", "stored", "other"},
		"context":  {"app", "consumer", "other", "none"},
		"exemplar": {"app", "consumer", "other", "none"},
	}
	messagingExtraRefRe = regexp.MustCompile(`^extra:(0|[1-9][0-9]*)$`)
)

func messagingRef(path string, v any, field string) []string {
	s, ok := v.(string)
	if ok && (Contains(messagingRefs[field], s) || mongoSpanRefRe.MatchString(s) || (field == "links" && messagingExtraRefRe.MatchString(s))) {
		return nil
	}
	extra := ""
	if field == "links" {
		extra = ", extra:<index>"
	}
	return []string{fmt.Sprintf("%s must be one of %v, span:<index>%s", path, messagingRefs[field], extra)}
}

// messagingObject checks an object of known fields (not a matcher), each field
// with messagingField.
func messagingObject(path string, v any, fields []string) []string {
	m, ok := v.(map[string]any)
	if !ok || len(m) == 0 || isMatcher(m) {
		return []string{fmt.Sprintf("%s must be an object of %v", path, fields)}
	}
	var errs []string
	for _, k := range SortedKeys(m) {
		if !Contains(fields, k) {
			errs = append(errs, fmt.Sprintf("%s.%s is not a field (%v)", path, k, fields))
			continue
		}
		errs = append(errs, messagingField(k, m[k], path+"."+k)...)
	}
	return errs
}

// messagingIndexed checks a non-empty object keyed by decimal indexes, each an
// object of known fields.
func messagingIndexed(path string, v any, fields []string) []string {
	m, ok := v.(map[string]any)
	ok = ok && len(m) > 0
	for k := range m {
		ok = ok && mongoIndexRe.MatchString(k)
	}
	if !ok {
		return []string{path + " must be a non-empty object keyed by decimal indexes"}
	}
	var errs []string
	for _, k := range SortedKeys(m) {
		errs = append(errs, messagingObject(path+"."+k, m[k], fields)...)
	}
	return errs
}

// messagingField checks one field of a messaging span, record, metric or series.
func messagingField(k string, x any, path string) []string {
	if allowed, ok := mongoEnums[k]; ok {
		if s, isStr := x.(string); isStr && Contains(allowed, s) {
			return nil
		}
		return []string{fmt.Sprintf("%s must be one of %v", path, allowed)}
	}
	switch k {
	case "parent", "context", "exemplar":
		return messagingRef(path, x, k)
	case "links":
		list, ok := x.([]any)
		if !ok {
			return []string{path + " must be a list"}
		}
		var errs []string
		for i, r := range list {
			errs = append(errs, messagingRef(fmt.Sprintf("%s[%d]", path, i), r, "links")...)
		}
		return errs
	case "attributes":
		return mongoAttrs(path, x)
	case "event_names":
		if !isStringList(x) {
			return []string{path + " must be a list of strings"}
		}
		return nil
	case "series":
		return messagingIndexed(path, x, messagingSeriesFields)
	}
	return mongoLeaf(path, x)
}

// validateMessaging checks the kafka_message / amqp_message input and expect
// values (design MQ-D21; the same rules in the four runners).
func validateMessaging(c Case) []string {
	scenarios, ok := messagingScenarios[c.Kind]
	if !ok {
		return nil
	}
	var errs []string
	rawInput, _ := c.Raw["input"].(map[string]any)
	rawExpect, _ := c.Raw["expect"].(map[string]any)
	scenario, _ := c.Input["scenario"].(string)
	if !Contains(scenarios, scenario) {
		errs = append(errs, fmt.Sprintf("input.scenario must be one of %v", scenarios))
	}
	for _, k := range SortedKeys(c.Input) {
		v := c.Input[k]
		if allowed, isEnum := messagingInputEnums[k]; isEnum {
			if s, _ := v.(string); !Contains(allowed, s) {
				errs = append(errs, fmt.Sprintf("input.%s must be one of %v", k, allowed))
			}
		} else if Contains(messagingInputBools, k) {
			if _, isBool := v.(bool); !isBool {
				errs = append(errs, fmt.Sprintf("input.%s must be a boolean", k))
			}
		} else if Contains(messagingInputStrings, k) {
			if s, _ := v.(string); s == "" {
				errs = append(errs, fmt.Sprintf("input.%s must be a non-empty string", k))
			}
		} else if k == "extra_links" && !intLiteral(rawInput[k], 0) {
			errs = append(errs, "input.extra_links must be a non-negative integer")
		}
		if only, scoped := messagingScenarioKeys[k]; scoped && !Contains(only, scenario) {
			errs = append(errs, fmt.Sprintf("input.%s needs input.scenario in %v", k, only))
		}
	}
	if _, hasRequeue := c.Input["requeue"]; hasRequeue {
		if _, hasSettlement := c.Input["settlement"]; !hasSettlement {
			errs = append(errs, "input.requeue needs input.settlement")
		}
	}
	if v, has := c.Expect["span_names"]; has && !isStringList(v) {
		errs = append(errs, "expect.span_names must be a list of strings")
	}
	if v, has := rawExpect["record_count"]; has && !intLiteral(v, 0) {
		errs = append(errs, "expect.record_count must be a non-negative integer")
	}
	if v, has := c.Expect["spans"]; has {
		errs = append(errs, messagingIndexed("expect.spans", v, messagingSpanFields)...)
	}
	if v, has := c.Expect["records"]; has {
		errs = append(errs, messagingIndexed("expect.records", v, messagingRecordFields)...)
	}
	if v, has := c.Expect["metrics"]; has {
		metrics, isMap := v.(map[string]any)
		known := isMap && len(metrics) > 0
		for name := range metrics {
			known = known && Contains(messagingMetricNames[c.Kind], name)
		}
		if !known {
			errs = append(errs, fmt.Sprintf("expect.metrics must be a non-empty object keyed by %v", messagingMetricNames[c.Kind]))
		} else {
			for _, name := range SortedKeys(metrics) {
				errs = append(errs, messagingObject("expect.metrics."+name, metrics[name], messagingMetricFields)...)
			}
		}
	}
	if v, has := c.Expect["message_headers"]; has {
		// Sorted, repeats kept: a header sent twice is listed twice.
		list, isList := v.([]any)
		sorted := isList && isStringList(v)
		for i := 1; sorted && i < len(list); i++ {
			sorted = list[i-1].(string) <= list[i].(string)
		}
		if !sorted {
			errs = append(errs, "expect.message_headers must be a sorted list of strings (repeats kept)")
		}
	}
	if v, has := c.Expect["handler_baggage"]; has {
		errs = append(errs, mongoLeaf("expect.handler_baggage", v)...)
	}
	if v, has := c.Expect["dump"]; has {
		m, isMap := v.(map[string]any)
		matcherOnly := isMap && len(m) > 0
		for k := range m {
			matcherOnly = matcherOnly && matcherKeys[k]
		}
		if !matcherOnly {
			errs = append(errs, "expect.dump must be a matcher object")
		}
	}
	return errs
}

// isStringList reports whether v is a list of strings (any order).
func isStringList(v any) bool {
	list, ok := v.([]any)
	for _, e := range list {
		if _, isStr := e.(string); !isStr {
			return false
		}
	}
	return ok
}

var (
	receivedSignals = map[string]bool{"traces": true, "metrics": true, "logs": true}
	recordFields    = map[string]bool{"proto": true, "tls": true, "port": true, "path": true, "raw_path": true, "encoding": true, "headers": true, "timeout_ms": true, "absent": true}
	matcherKeys     = map[string]bool{"prefix": true, "regex": true, "absent": true, "not_contains": true, "all": true, "lte": true, "gte": true}
	validStatus     = regexp.MustCompile(`^(pass|xfail:[A-Za-z0-9.-]+|skip:[A-Za-z0-9._-]+)$`)
)

// integerLiteral is a JSON number written without fraction or exponent.
var integerLiteral = regexp.MustCompile(`^-?[0-9]+$`)

// validResponseStatus checks input.response_status as written in the fixture
// (c.Raw is decoded with UseNumber): an integer literal from 200 to 599, so
// 500.0 and 5e2 are rejected as in the Python, Node.js and .NET runners.
func validResponseStatus(c Case) bool {
	in, _ := c.Raw["input"].(map[string]any)
	n, ok := in["response_status"].(json.Number)
	if !ok || !integerLiteral.MatchString(n.String()) {
		return false
	}
	v, err := n.Int64()
	return err == nil && v >= 200 && v <= 599
}

// ValidateCase returns fixture-format errors (not behavior mismatches). It
// type-checks every shape the runner later asserts on, so a malformed case
// fails on its own instead of panicking the parent test.
func ValidateCase(c Case) []string {
	var errs []string
	for _, k := range requiredCaseKeys {
		if _, ok := c.Raw[k]; !ok {
			errs = append(errs, fmt.Sprintf("missing key %q", k))
		}
	}
	for k := range c.Raw {
		if !Contains(caseKeys, k) {
			errs = append(errs, fmt.Sprintf("unknown top-level key %q", k))
		}
	}
	allowed, ok := snapshotSchema[c.Kind]
	if !ok {
		return append(errs, fmt.Sprintf("unknown kind %q", c.Kind))
	}
	for k := range c.Expect {
		if !Contains(allowed, k) && !Contains(commonExpectKeys, k) {
			errs = append(errs, fmt.Sprintf("expect key %q is not in the %s snapshot schema", k, c.Kind))
		}
	}
	for k, v := range c.Input {
		if !Contains(inputSchema[c.Kind], k) {
			errs = append(errs, fmt.Sprintf("input key %q is not valid for kind %s", k, c.Kind))
			continue
		}
		switch k {
		case "requests":
			list, ok := v.([]any)
			for _, e := range list {
				if _, isStr := e.(string); !isStr {
					ok = false
				}
			}
			if !ok {
				errs = append(errs, "input.requests must be a list of strings")
			}
		case "method", "scenario", "traceparent", "tracestate":
			if _, ok := v.(string); !ok {
				errs = append(errs, fmt.Sprintf("input.%s must be a string", k))
			}
		case "child_span", "allow_server_error", "in_span":
			if _, ok := v.(bool); !ok {
				errs = append(errs, fmt.Sprintf("input.%s must be a boolean", k))
			}
		case "response_status":
			if !validResponseStatus(c) {
				errs = append(errs, "input.response_status must be an integer literal from 200 to 599")
			}
		case "connect_host":
			if h, _ := v.(string); h != "127.0.0.1" && h != "localhost" {
				errs = append(errs, `input.connect_host must be "127.0.0.1" or "localhost"`)
			}
		case "attributes":
			m, ok := v.(map[string]any)
			for _, e := range m {
				if _, isStr := e.(string); !isStr {
					ok = false
				}
			}
			if !ok {
				errs = append(errs, "input.attributes must be an object of strings")
			}
		}
	}
	if c.Kind == "metrics_listener" {
		reqs, ok := c.Input["requests"].([]any)
		ok = ok && len(reqs) > 0
		for _, r := range reqs {
			if s, isStr := r.(string); !isStr || !listenerRequestRe.MatchString(s) {
				ok = false
			}
		}
		if !ok {
			errs = append(errs, `metrics_listener needs a non-empty input.requests of "METHOD /path" strings`)
		}
	}
	if w, ok := c.Expect["warning_count"]; ok {
		m, isMap := w.(map[string]any)
		for _, n := range m {
			if _, isNum := n.(float64); !isNum {
				isMap = false
			}
		}
		if !isMap {
			errs = append(errs, "warning_count must map substrings to numbers")
		}
	}
	if w, ok := c.Expect["warning"]; ok {
		if _, isStr := w.(string); !isStr {
			list, isList := w.([]any)
			for _, e := range list {
				if _, s := e.(string); !s {
					isList = false
				}
			}
			if !isList {
				errs = append(errs, "warning must be a string or list of strings")
			}
		}
	}
	if r, ok := c.Expect["received"]; ok {
		rec, isMap := r.(map[string]any)
		if !isMap {
			errs = append(errs, "expect.received must be an object")
		}
		for sig, w := range rec {
			if !receivedSignals[sig] {
				errs = append(errs, fmt.Sprintf("received signal %q unknown", sig))
			}
			wm, isMap := w.(map[string]any)
			if !isMap {
				errs = append(errs, fmt.Sprintf("received.%s must be an object", sig))
				continue
			}
			for f := range wm {
				if !recordFields[f] {
					errs = append(errs, fmt.Sprintf("received.%s field %q unknown", sig, f))
				}
			}
		}
	}
	for _, k := range []string{"server_span_attrs", "client_span_attrs"} {
		if v, ok := c.Expect[k]; ok {
			// Not a matcher on the whole object: the runners disagree on its text form.
			if m, isMap := v.(map[string]any); !isMap || len(m) == 0 || isMatcher(m) {
				errs = append(errs, fmt.Sprintf("%s must map attribute names to values or matchers", k))
			}
		}
	}
	errs = append(errs, validateScopeFilter(c)...)
	errs = append(errs, validateMongo(c)...)
	errs = append(errs, validateMessaging(c)...)
	errs = append(errs, checkMatcherDicts("expect", anyMapOf(c.Expect))...)
	for _, lang := range []string{"go", "python", "dotnet", "nodejs"} {
		if !validStatus.MatchString(c.Status[lang]) {
			errs = append(errs, fmt.Sprintf("status.%s %q invalid", lang, c.Status[lang]))
		}
	}
	for k, v := range c.Status {
		if Contains([]string{"go", "python", "dotnet", "nodejs"}, k) {
			continue
		}
		if !statusOverride.MatchString(k) || !validStatus.MatchString(v) {
			errs = append(errs, fmt.Sprintf("status override %q: %q invalid", k, v))
		}
	}
	walkRegexes(c.Expect, func(re string) {
		if _, err := regexp.Compile(re); err != nil {
			errs = append(errs, fmt.Sprintf("regex %q does not compile: %v", re, err))
		}
	})
	return errs
}

func anyMapOf(m map[string]any) any { return m }

// checkMatcherDicts rejects objects mixing matcher ops with other keys (a typo
// like "contians" next to "regex" would otherwise be ignored).
func checkMatcherDicts(path string, v any) []string {
	var errs []string
	switch x := v.(type) {
	case map[string]any:
		if isMatcher(x) {
			for k := range x {
				if !matcherKeys[k] {
					errs = append(errs, fmt.Sprintf("%s: %q is not a matcher op (allowed: prefix, regex, absent, not_contains, all, lte, gte)", path, k))
				}
			}
			if subs, ok := x["all"]; ok {
				list, isList := subs.([]any)
				if !isList {
					errs = append(errs, path+".all must be a list")
				}
				for i, e := range list {
					errs = append(errs, checkMatcherDicts(fmt.Sprintf("%s.all[%d]", path, i), e)...)
				}
			}
			for _, op := range []string{"lte", "gte"} {
				if a, ok := x[op]; ok {
					if _, isNum := a.(float64); !isNum {
						errs = append(errs, fmt.Sprintf("%s.%s must be a number", path, op))
					}
				}
			}
			return errs
		}
		for k, e := range x {
			errs = append(errs, checkMatcherDicts(path+"."+k, e)...)
		}
	case []any:
		for i, e := range x {
			errs = append(errs, checkMatcherDicts(fmt.Sprintf("%s[%d]", path, i), e)...)
		}
	}
	return errs
}

func walkRegexes(v any, fn func(string)) {
	switch x := v.(type) {
	case map[string]any:
		for k, e := range x {
			if s, ok := e.(string); ok && k == "regex" {
				fn(s)
			} else {
				walkRegexes(e, fn)
			}
		}
	case []any:
		for _, e := range x {
			walkRegexes(e, fn)
		}
	}
}

// RecordedSkips are the accepted go differences (parity/README.md): no task
// flips them, so they may ship. Every other skip must name a task.
var RecordedSkips = map[string]bool{
	"skip:no-prefork-model":                        true,
	"skip:no-detector-variable":                    true,
	"skip:no-logger-name":                          true,
	"skip:go-sdk-logs-env-values":                  true,
	"skip:no-upstream-go-http-raw-path":            true,
	"skip:no-upstream-go-otelhttp-active-requests": true,
	"skip:no-upstream-go-otlptranslator-tokens":    true,
	"skip:no-upstream-go-resource-env-merge":       true,
	// scope-filter SF-D8 (SFT3, 2026-12-10): .NET-only and Python-only behavior.
	"skip:case-sensitive-languages": true,
	"skip:python-only-variable":     true,
	// MG-D8 (MT3, 2026-12-10): the .NET-only span-scope case. Applies to the
	// shared go status, which the go/ext/otelmongo runner reads (task MT4).
	"skip:mongo-helper-span-scope": true,
}

// TaskSkip is a skip naming the task that flips it, of any spec: skip:A19-no-api, skip:SM3.
var TaskSkip = regexp.MustCompile(`^skip:[A-Z]+[0-9]+[a-z]?(-[A-Za-z0-9._-]+)?$`)

// UnrecordedSkip reports whether status is a skip that is not a recorded
// difference (it must name a task, and must not ship).
func UnrecordedSkip(status string) bool {
	return strings.HasPrefix(status, "skip:") && !RecordedSkips[status]
}

// PendingAtRelease lists the go statuses that must not ship: every xfail and
// every skip that is not a recorded difference.
func PendingAtRelease(cases []Case) []string {
	var out []string
	for _, c := range cases {
		if st := c.Status["go"]; strings.HasPrefix(st, "xfail:") || UnrecordedSkip(st) {
			out = append(out, fmt.Sprintf("%s: status.go %q", c.ID, st))
		}
	}
	return out
}

// ── matching ──────────────────────────────────────────────────────────────

func isMatcher(m map[string]any) bool {
	for k := range m {
		if matcherKeys[k] {
			return true
		}
	}
	return false
}

// MatchExpect returns the mismatches between a case's expect object and a
// runner's snapshot (parity/README.md, "Matchers"); none means the case passes.
func MatchExpect(expect map[string]any, snap map[string]any) []string {
	var out []string
	if _, ok := expect["error"]; !ok {
		if e, has := snap["error"]; has {
			out = append(out, fmt.Sprintf("unexpected error: %v", e))
		}
	}
	for _, k := range SortedKeys(expect) {
		want := expect[k]
		switch k {
		case "error":
			got, has := snap["error"]
			if s, ok := want.(string); ok {
				if !has || !strings.Contains(fmt.Sprint(got), s) {
					out = append(out, fmt.Sprintf("error: want substring %q, got %v", s, got))
				}
				continue
			}
			out = append(out, matchValue("error", want, got, has)...)
		case "warning":
			log := fmt.Sprint(snap["log"])
			for _, s := range asStrings(want) {
				if !strings.Contains(log, s) {
					out = append(out, fmt.Sprintf("warning: no diagnostic contains %q (log: %q)", s, Truncate(log)))
				}
			}
		case "warning_count":
			diag := fmt.Sprint(snap["diagnostics"])
			for _, sub := range SortedKeys(want.(map[string]any)) {
				n := 0
				for _, line := range strings.Split(diag, "\n") {
					if strings.Contains(line, sub) {
						n++
					}
				}
				if float64(n) != want.(map[string]any)[sub] {
					out = append(out, fmt.Sprintf("warning_count[%q]: want %v, got %d", sub, want.(map[string]any)[sub], n))
				}
			}
		case "received":
			out = append(out, matchReceived(want.(map[string]any), snap["received"])...)
		default:
			got, has := snap[k]
			out = append(out, matchValue(k, want, got, has)...)
		}
	}
	return out
}

func matchReceived(want map[string]any, got any) []string {
	recv, _ := got.(map[string]any)
	var out []string
	for _, sig := range SortedKeys(want) {
		w := want[sig].(map[string]any)
		recs, _ := recv[sig].([]any)
		if a, ok := w["absent"]; ok && a == true {
			if len(recs) > 0 {
				out = append(out, fmt.Sprintf("received.%s: want none, got %v", sig, recs))
			}
			continue
		}
		if len(recs) == 0 {
			out = append(out, fmt.Sprintf("received.%s: nothing received (all: %v)", sig, recv))
			continue
		}
		for i, r := range recs {
			rm := r.(map[string]any)
			for _, f := range SortedKeys(w) {
				fv, has := rm[f]
				out = append(out, matchValue(fmt.Sprintf("received.%s[%d].%s", sig, i, f), w[f], fv, has)...)
			}
		}
	}
	return out
}

func matchValue(path string, want, got any, has bool) []string {
	m, ok := want.(map[string]any)
	if !ok {
		if !has {
			return []string{fmt.Sprintf("%s: want %v, got <absent>", path, want)}
		}
		if !reflect.DeepEqual(normalize(want), normalize(got)) {
			return []string{fmt.Sprintf("%s: want %v, got %v", path, want, got)}
		}
		return nil
	}
	var out []string
	if !isMatcher(m) {
		gm, _ := got.(map[string]any)
		for _, k := range SortedKeys(m) {
			v, h := gm[k]
			out = append(out, matchValue(path+"."+k, m[k], v, h)...)
		}
		return out
	}
	// Text matchers apply to strings only: a present value of another type is a
	// mismatch, never stringified (parity/README.md).
	s, isStr := got.(string)
	for _, op := range SortedKeys(m) {
		arg := m[op]
		if (op == "prefix" || op == "regex" || op == "not_contains") && has && !isStr {
			out = append(out, fmt.Sprintf("%s: %s applies to strings, got %v", path, op, got))
			continue
		}
		switch op {
		case "absent":
			if arg == true && has {
				out = append(out, fmt.Sprintf("%s: want absent, got %v", path, got))
			}
			if arg == false && !has {
				out = append(out, fmt.Sprintf("%s: want present", path))
			}
		case "prefix":
			if !has || !strings.HasPrefix(s, fmt.Sprint(arg)) {
				out = append(out, fmt.Sprintf("%s: want prefix %q, got %v", path, arg, got))
			}
		case "regex":
			re, err := regexp.Compile(fmt.Sprint(arg))
			if err != nil {
				out = append(out, fmt.Sprintf("%s: bad regex %q: %v", path, arg, err))
			} else if !has || !re.MatchString(s) {
				out = append(out, fmt.Sprintf("%s: want /%s/, got %q", path, arg, Truncate(s)))
			}
		case "not_contains":
			if has && strings.Contains(s, fmt.Sprint(arg)) {
				out = append(out, fmt.Sprintf("%s: must not contain %q", path, arg))
			}
		case "lte", "gte":
			n, isNum := got.(float64)
			lim, _ := arg.(float64)
			if !has || !isNum || (op == "lte" && n > lim) || (op == "gte" && n < lim) {
				out = append(out, fmt.Sprintf("%s: want %s %v, got %v", path, op, arg, got))
			}
		case "all":
			subs, _ := arg.([]any)
			for _, sub := range subs {
				out = append(out, matchValue(path, sub, got, has)...)
			}
		}
	}
	return out
}

func normalize(v any) any {
	switch x := v.(type) {
	case int:
		return float64(x)
	case int64:
		return float64(x)
	case []any:
		out := make([]any, len(x))
		for i := range x {
			out[i] = normalize(x[i])
		}
		return out
	}
	return v
}

func asStrings(v any) []string {
	if s, ok := v.(string); ok {
		return []string{s}
	}
	var out []string
	for _, e := range v.([]any) {
		out = append(out, fmt.Sprint(e))
	}
	return out
}
