package otelhelper

// Fixture schema, expectation matching and well-formedness checks for the
// parity runner (parity_test.go). Semantics mirror python/tests/test_parity.py;
// the format is documented in parity/README.md.

import (
	"encoding/json"
	"fmt"
	"os"
	"reflect"
	"regexp"
	"sort"
	"strings"
	"testing"
)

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
}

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
		if !isStr || (i > 0 && s <= prev) || (allowed != nil && !contains(allowed, s)) {
			return false
		}
		prev = s
	}
	return true
}

// validateScopeFilter checks the scope_filter input and expect values, and the
// code key disabled_tracers in any kind (a list of strings).
func validateScopeFilter(c parityCase) []string {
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
			if s, _ := v.(string); !contains(scopeFilterInputEnums[k], s) {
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
			if s, _ := v.(string); !contains(allowed, s) {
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

// intLiteral reports whether v (decoded with UseNumber, from c.raw) is an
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
	if s, ok := v.(string); ok && (contains(mongoRefs[field], s) || mongoSpanRefRe.MatchString(s)) {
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
	for _, k := range sortedKeys(m) {
		if !contains(fields, k) {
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
	for _, k := range sortedKeys(m) {
		errs = append(errs, mongoObject(path+"."+k, m[k], fields)...)
	}
	return errs
}

// mongoField checks one field of a span, event, record, metric or series.
func mongoField(k string, x any, path string) []string {
	if allowed, ok := mongoEnums[k]; ok {
		if s, isStr := x.(string); isStr && contains(allowed, s) {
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
func validateMongo(c parityCase) []string {
	if c.Kind != "mongo_command" {
		return nil
	}
	var errs []string
	rawInput, _ := c.raw["input"].(map[string]any)
	rawExpect, _ := c.raw["expect"].(map[string]any)
	if s, _ := c.Input["scenario"].(string); !contains(mongoScenarios, s) {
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
			for _, k := range sortedKeys(data) {
				switch {
				case contains(mongoFailpointInts, k):
					if !intLiteral(rawData[k], 0) {
						errs = append(errs, fmt.Sprintf("input.failpoint.data.%s must be an integer >= 0", k))
					}
				case contains(mongoFailpointFlags, k):
					if _, isBool := data[k].(bool); !isBool {
						errs = append(errs, fmt.Sprintf("input.failpoint.data.%s must be a boolean", k))
					}
				case !contains(mongoFailpointOther, k):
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

func contains(list []string, s string) bool {
	for _, e := range list {
		if e == s {
			return true
		}
	}
	return false
}

// integerLiteral is a JSON number written without fraction or exponent.
var integerLiteral = regexp.MustCompile(`^-?[0-9]+$`)

// validResponseStatus checks input.response_status as written in the fixture
// (c.raw is decoded with UseNumber): an integer literal from 200 to 599, so
// 500.0 and 5e2 are rejected as in the Python, Node.js and .NET runners.
func validResponseStatus(c parityCase) bool {
	in, _ := c.raw["input"].(map[string]any)
	n, ok := in["response_status"].(json.Number)
	if !ok || !integerLiteral.MatchString(n.String()) {
		return false
	}
	v, err := n.Int64()
	return err == nil && v >= 200 && v <= 599
}

// validateCase returns fixture-format errors (not behavior mismatches). It
// type-checks every shape the runner later asserts on, so a malformed case
// fails on its own instead of panicking the parent test.
func validateCase(c parityCase) []string {
	var errs []string
	for _, k := range requiredCaseKeys {
		if _, ok := c.raw[k]; !ok {
			errs = append(errs, fmt.Sprintf("missing key %q", k))
		}
	}
	for k := range c.raw {
		if !contains(caseKeys, k) {
			errs = append(errs, fmt.Sprintf("unknown top-level key %q", k))
		}
	}
	allowed, ok := snapshotSchema[c.Kind]
	if !ok {
		return append(errs, fmt.Sprintf("unknown kind %q", c.Kind))
	}
	for k := range c.Expect {
		if !contains(allowed, k) && !contains(commonExpectKeys, k) {
			errs = append(errs, fmt.Sprintf("expect key %q is not in the %s snapshot schema", k, c.Kind))
		}
	}
	for k, v := range c.Input {
		if !contains(inputSchema[c.Kind], k) {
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
	errs = append(errs, checkMatcherDicts("expect", anyMapOf(c.Expect))...)
	for _, lang := range []string{"go", "python", "dotnet", "nodejs"} {
		if !validStatus.MatchString(c.Status[lang]) {
			errs = append(errs, fmt.Sprintf("status.%s %q invalid", lang, c.Status[lang]))
		}
	}
	for k, v := range c.Status {
		if contains([]string{"go", "python", "dotnet", "nodejs"}, k) {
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

// recordedSkips are the accepted go differences (parity/README.md): no task
// flips them, so they may ship. Every other skip must name a task.
var recordedSkips = map[string]bool{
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

// taskSkip is a skip naming the task that flips it, of any spec: skip:A19-no-api, skip:SM3.
var taskSkip = regexp.MustCompile(`^skip:[A-Z]+[0-9]+[a-z]?(-[A-Za-z0-9._-]+)?$`)

func unrecordedSkip(status string) bool {
	return strings.HasPrefix(status, "skip:") && !recordedSkips[status]
}

// pendingAtRelease lists the go statuses that must not ship: every xfail and
// every skip that is not a recorded difference.
func pendingAtRelease(cases []parityCase) []string {
	var out []string
	for _, c := range cases {
		if st := c.Status["go"]; strings.HasPrefix(st, "xfail:") || unrecordedSkip(st) {
			out = append(out, fmt.Sprintf("%s: status.go %q", c.ID, st))
		}
	}
	return out
}

// TestParitySkipsNameTaskOrRecordedDifference: in every run, a go skip names a
// task or is on the list above.
func TestParitySkipsNameTaskOrRecordedDifference(t *testing.T) {
	for _, c := range loadParityCases(t) {
		if st := c.Status["go"]; unrecordedSkip(st) && !taskSkip.MatchString(st) {
			t.Errorf("%s: status.go %q names no task and no recorded difference", c.ID, st)
		}
	}
	for status, task := range map[string]bool{
		"skip:A19-no-api": true, "skip:SM3": true, "skip:MT9c-driver": true, "skip:SFT4-no-api": true,
		"skip:no-rpc-status-yet": false, "skip:pending-SM3": false, "skip:phase-b": false,
	} {
		if got := taskSkip.MatchString(status); got != task {
			t.Errorf("%s: task skip=%v, want %v", status, got, task)
		}
	}
}

// TestParityNoTaskSkipsAtRelease fails a release build (PARITY_RELEASE=1)
// while any go status is an xfail or a skip that is not a recorded difference
// (SM1). The other languages' gates check their own statuses.
func TestParityNoTaskSkipsAtRelease(t *testing.T) {
	if os.Getenv("PARITY_RELEASE") == "" {
		t.Skip("set PARITY_RELEASE=1 for the release gate")
	}
	for _, p := range pendingAtRelease(loadParityCases(t)) {
		t.Errorf("%s must not ship", p)
	}
}

// TestParityReleaseGateStatuses: what the release gate rejects, on synthetic
// cases (SM1); task prefixes of later specs need no change here.
func TestParityReleaseGateStatuses(t *testing.T) {
	for status, pending := range map[string]bool{
		"xfail:A51": true, "xfail:SM3": true, "xfail:MT4": true, "xfail:MX5": true, "xfail:SFT4": true, "xfail:phase-c": true,
		"skip:A19-no-api": true, "skip:SM3": true, "skip:MT4-driver": true, "skip:MX5-broker": true, "skip:SFT4-no-api": true,
		"skip:phase-b": true, "skip:no-rpc-status-yet": true, "skip:pending-SM3": true,
		"pass": false, "skip:no-prefork-model": false, "skip:go-sdk-logs-env-values": false,
		"skip:case-sensitive-languages": false, "skip:python-only-variable": false,
		"skip:mongo-helper-span-scope": false, "skip:dotnet-mongo-no-getmore-link": true, "xfail:MT9c": true,
	} {
		if got := len(pendingAtRelease([]parityCase{{ID: "x", Status: map[string]string{"go": status, "python": "pass"}}})) == 1; got != pending {
			t.Errorf("%s: pending=%v, want %v", status, got, pending)
		}
		if p := pendingAtRelease([]parityCase{{ID: "x", Status: map[string]string{"go": "pass", "python": status}}}); len(p) != 0 {
			t.Errorf("%s: another language's status is reported: %v", status, p)
		}
	}
}

// mongoCase decodes one mongo_command case as loadParityCases does (typed
// fields and the UseNumber raw map), so integer literals are checked as written.
func mongoCase(t *testing.T, input, expect string) parityCase {
	t.Helper()
	src := `{"id": "x", "kind": "mongo_command", "env": {}, "code": {}, "input": ` + input + `, "expect": ` + expect +
		`, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}}`
	var c parityCase
	if err := json.Unmarshal([]byte(src), &c); err != nil {
		t.Fatalf("decode %s: %v", src, err)
	}
	dec := json.NewDecoder(strings.NewReader(src))
	dec.UseNumber()
	if err := dec.Decode(&c.raw); err != nil {
		t.Fatalf("decode raw %s: %v", src, err)
	}
	return c
}

// TestParityMongoCommandSchema: the mongo_command kind of design MG-D8 (task
// MT3): malformed input or expect values are fixture errors, never an xfail.
func TestParityMongoCommandSchema(t *testing.T) {
	good := [][2]string{
		{`{"scenario": "find_one", "retry_reads": false, "metric_target": true, "parent": "none", "client_timeout_ms": 300,
		   "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCode": 6}}}`,
			`{"span_names": ["find items"], "app_span_attribute_keys": [], "record_count": 1,
		   "spans": {"0": {"name": "find items", "kind": "CLIENT", "scope": {"prefix": "StaffOps."}, "status": "ERROR",
		     "status_description": "", "server_address": "configured", "status_code_consistent": true,
		     "attributes": {"error.type": {"absent": true}}, "event_names": ["otelhelper.db.attempt_failed"],
		     "events": {"0": {"name": "otelhelper.db.attempt_failed", "attributes": {"error.type": "6"}}},
		     "links": ["span:0", "app"], "parent": "app", "duration_s": {"gte": 0.2}}},
		   "records": {"0": {"scope": "s", "severity": "ERROR", "body": "", "context": "none", "attributes": {"exception.message": ""}}},
		   "metric": {"scope": "s", "unit": "s", "count": 1, "series": {"0": {"count": 1, "exemplar": "span:0",
		     "server_address": "absent", "attributes": {"db.namespace": {"absent": true}}}}}}`},
		{`{"scenario": "find", "failpoint": {"mode": "alwaysOn", "data": {"failCommands": ["find"]}}}`, `{}`},
		{`{"scenario": "operation_name_table"}`, `{"operation_names": {"find": "find"}}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 2}, "data": {"failCommands": ["find"], "closeConnection": false,
		   "errorCode": 0, "blockConnection": true, "blockTimeMS": 0, "errorLabels": ["RetryableWriteError"],
		   "writeConcernError": {"code": 91}, "errorExtraInfo": {}, "failInternalCommands": false}}}`, `{}`},
	}
	for i, g := range good {
		if errs := validateCase(mongoCase(t, g[0], g[1])); len(errs) != 0 {
			t.Errorf("good row %d rejected: %v", i, errs)
		}
	}
	bad := [][2]string{
		{`{}`, `{}`},
		{`{"scenario": "fnd"}`, `{}`},
		{`{"scenario": 1}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 0}, "data": {"failCommands": ["find"]}}}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 1.0}, "data": {"failCommands": ["find"]}}}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": []}}}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": "off", "data": {"failCommands": ["find"]}}}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 1}}}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "appName": "a"}}}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCod": 2}}}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCode": -1}}}`, `{}`},
		{`{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "closeConnection": 1}}}`, `{}`},
		{`{"scenario": "find", "client_timeout_ms": 0}`, `{}`},
		{`{"scenario": "find", "client_timeout_ms": 1.5}`, `{}`},
		{`{"scenario": "find", "retry_reads": "false"}`, `{}`},
		{`{"scenario": "find", "parent": "local"}`, `{}`},
		{`{"scenario": "find", "scope": "x"}`, `{}`},
		{`{"scenario": "find"}`, `{"span_names": "find items"}`},
		{`{"scenario": "find"}`, `{"app_span_attribute_keys": ["b", "a"]}`},
		{`{"scenario": "find"}`, `{"record_count": -1}`},
		{`{"scenario": "find"}`, `{"record_count": true}`},
		{`{"scenario": "find"}`, `{"operation_names": {"find": "find"}}`},
		{`{"scenario": "operation_name_table"}`, `{"operation_names": {"find": 1}}`},
		{`{"scenario": "find"}`, `{"spans": [{"name": "x"}]}`},
		{`{"scenario": "find"}`, `{"spans": {}}`},
		{`{"scenario": "find"}`, `{"spans": {"first": {"name": "x"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"01": {"name": "x"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"nmae": "x"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"status": "Error"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"kind": "client"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"server_address": "configured_address"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"parent": "span:x"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"parent": "none"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"links": "span:0"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"links": ["root"]}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"attributes": {}}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"attributes": {"absent": true}}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"name": {"value": "x"}}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"status_code_consistent": "true"}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"event_names": [1]}}}`},
		{`{"scenario": "find"}`, `{"spans": {"0": {"events": {"0": {"time": 1}}}}}`},
		{`{"scenario": "find"}`, `{"records": {"0": {"context": "parent"}}}`},
		{`{"scenario": "find"}`, `{"records": {"0": {"trace_id": "x"}}}`},
		{`{"scenario": "find"}`, `{"metric": {"points": 1}}`},
		{`{"scenario": "find"}`, `{"metric": {"absent": true}}`},
		{`{"scenario": "find"}`, `{"metric": {"series": {"0": {"exemplar": "root"}}}}`},
		{`{"scenario": "find"}`, `{"metric": {"series": {"0": {"attributes": []}}}}`},
		{`{"scenario": "find"}`, `{"sampled": true}`},
	}
	for i, b := range bad {
		if errs := validateCase(mongoCase(t, b[0], b[1])); len(errs) == 0 {
			t.Errorf("bad row %d accepted: input %s expect %s", i, b[0], b[1])
		}
	}
}

// TestParityScopeFilterSchema: the scope_filter kind of design SF-D8 (SF9):
// malformed input or expect values are fixture errors, never an xfail.
func TestParityScopeFilterSchema(t *testing.T) {
	status := map[string]string{"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}
	raw := map[string]any{"id": 1, "kind": 1, "env": 1, "code": 1, "expect": 1, "status": 1}
	list := func(s ...string) []any {
		out := []any{}
		for _, e := range s {
			out = append(out, e)
		}
		return out
	}
	for i, tt := range []struct {
		code   map[string]any
		input  map[string]any
		expect map[string]any
		valid  bool
	}{
		{nil, map[string]any{"scope": "a/b.c", "obtain": "before_setup", "parent": "remote", "explicit_context": true, "subscribe": false, "library_meter": true},
			map[string]any{"span_names": list("parity-child", "parity-parent"), "child_parent": "not_recorded", "injected_parent": "root", "metric_names": list("parity.lib.calls")}, true},
		{map[string]any{"disabled_tracers": list("", "x")}, nil, map[string]any{"span_names": list()}, true},
		{map[string]any{"disabled_tracers": "parity.lib"}, nil, nil, false},
		{map[string]any{"disabled_tracers": []any{1.0}}, nil, nil, false},
		{nil, map[string]any{"scope": ""}, nil, false},
		{nil, map[string]any{"scope": 1.0}, nil, false},
		{nil, map[string]any{"obtain": "later"}, nil, false},
		{nil, map[string]any{"parent": "Local"}, nil, false},
		{nil, map[string]any{"subscribe": "true"}, nil, false},
		{nil, map[string]any{"scenario": "root"}, nil, false},
		{nil, nil, map[string]any{"span_names": list("parity-parent", "parity-child")}, false},
		{nil, nil, map[string]any{"span_names": list("parity-child", "parity-child")}, false},
		{nil, nil, map[string]any{"span_names": list("parity-libary")}, false},
		{nil, nil, map[string]any{"span_names": map[string]any{"absent": true}}, false},
		{nil, nil, map[string]any{"child_parent": "lib"}, false},
		{nil, nil, map[string]any{"injected_parent": "not_recorded"}, false},
		{nil, nil, map[string]any{"metric_names": list("parity.lib.calls")}, false},
		{nil, map[string]any{"library_meter": true}, map[string]any{"metric_names": list("b", "a")}, false},
		{nil, map[string]any{"library_meter": true}, map[string]any{"metric_names": list()}, false},
		{nil, nil, map[string]any{"sampled": true}, false},
	} {
		c := parityCase{ID: "x", Kind: "scope_filter", Code: tt.code, Input: tt.input, Expect: tt.expect, Status: status, raw: raw}
		if errs := validateCase(c); (len(errs) == 0) != tt.valid {
			t.Errorf("row %d: valid=%v, want %v (%v)", i, len(errs) == 0, tt.valid, errs)
		}
	}
	// The code key is checked in every kind.
	c := parityCase{ID: "x", Kind: "resolve", Code: map[string]any{"disabled_tracers": map[string]any{}}, Status: status, raw: raw}
	if len(validateCase(c)) == 0 {
		t.Error("resolve: a disabled_tracers object is accepted")
	}
}

// TestParitySpanAttrsSchema: the span-attribute expect keys map attribute
// names to values or matchers; a matcher on the whole object is a fixture error.
func TestParitySpanAttrsSchema(t *testing.T) {
	status := map[string]string{"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}
	raw := map[string]any{"id": 1, "kind": 1, "env": 1, "code": 1, "expect": 1, "status": 1}
	attrs := map[string]any{"rpc.status_code": "OK", "rpc.system": map[string]any{"absent": true}}
	for _, tt := range []struct {
		kind, key string
		value     any
		valid     bool
	}{
		{"grpc_server", "server_span_attrs", attrs, true},
		{"grpc_server", "client_span_attrs", attrs, true},
		{"http_server", "server_span_attrs", attrs, true},
		{"http_server", "resource_schema_url", "https://example.com/1", true},
		{"http_server", "client_span_attrs", attrs, false},
		{"grpc_server", "resource_schema_url", "https://example.com/1", false},
		{"resolve", "server_span_attrs", attrs, false},
		{"grpc_server", "server_span_attrs", "OK", false},
		{"grpc_server", "server_span_attrs", map[string]any{}, false},
		{"http_server", "server_span_attrs", map[string]any{"not_contains": "x"}, false},
	} {
		c := parityCase{ID: "x", Kind: tt.kind, Expect: map[string]any{tt.key: tt.value}, Status: status, raw: raw}
		if errs := validateCase(c); (len(errs) == 0) != tt.valid {
			t.Errorf("%s %s=%v: valid=%v, want %v (%v)", tt.kind, tt.key, tt.value, len(errs) == 0, tt.valid, errs)
		}
	}
}

func TestParityFixtureWellFormed(t *testing.T) {
	seen := map[string]bool{}
	for _, c := range loadParityCases(t) {
		if seen[c.ID] {
			t.Errorf("duplicate case id %q", c.ID)
		}
		seen[c.ID] = true
		for _, e := range validateCase(c) {
			t.Errorf("%s: %s", c.ID, e)
		}
	}
}

func TestParityMatcher(t *testing.T) {
	snap := map[string]any{"a": "unknown_service:x", "n": float64(3), "log": "x OTEL_FOO y", "diagnostics": "OTEL_FOO\nOTEL_FOO"}
	ok := []map[string]any{
		{"a": map[string]any{"prefix": "unknown_service"}, "n": float64(3), "warning": "OTEL_FOO"},
		{"b": map[string]any{"absent": true}},
		{"b": map[string]any{"not_contains": "x"}}, // holds on an absent field
		{"a": map[string]any{"all": []any{map[string]any{"regex": "x$"}, map[string]any{"not_contains": "go"}}}},
		{"warning_count": map[string]any{"OTEL_FOO": float64(2)}},
	}
	for i, e := range ok {
		if m := matchExpect(e, snap); len(m) > 0 {
			t.Errorf("ok[%d]: %v", i, m)
		}
	}
	bad := []map[string]any{
		{"a": map[string]any{"not_contains": "unknown"}},
		{"n": float64(4)},
		{"n": map[string]any{"prefix": "3"}}, // text matchers apply to strings only
		{"n": map[string]any{"regex": "3"}},
		{"n": map[string]any{"not_contains": "x"}},
		{"a": map[string]any{"regex": "("}}, // compile error → mismatch, not panic
		{"warning_count": map[string]any{"OTEL_FOO": float64(1)}},
	}
	for i, e := range bad {
		if m := matchExpect(e, snap); len(m) == 0 {
			t.Errorf("bad[%d] matched", i)
		}
	}
	if m := matchExpect(map[string]any{}, map[string]any{"error": "boom"}); len(m) != 1 {
		t.Errorf("unexpected error not reported: %v", m)
	}
	okStatus := map[string]string{"go": "pass", "python": "pass", "dotnet": "xfail:phase-c", "nodejs": "skip:phase-b"}
	raw := map[string]any{"id": 1, "kind": 1, "env": 1, "code": 1, "expect": 1, "status": 1}
	mk := func(kind string, expect map[string]any) parityCase {
		return parityCase{ID: "x", Kind: kind, Expect: expect, Status: okStatus, raw: raw}
	}
	if errs := validateCase(mk("bogus", map[string]any{})); len(errs) == 0 {
		t.Error("unknown kind accepted")
	}
	if errs := validateCase(mk("resolve", map[string]any{"resorce": float64(1)})); len(errs) != 1 {
		t.Errorf("misspelled expect key: %v", errs)
	}
	if errs := validateCase(mk("resolve", map[string]any{"log": map[string]any{"regex": "x", "contians": "y"}})); len(errs) != 1 {
		t.Errorf("misspelled matcher op: %v", errs)
	}
	if errs := validateCase(mk("export", map[string]any{"received": "nope"})); len(errs) == 0 {
		t.Error("non-object received accepted")
	}
	if errs := validateCase(mk("resolve", map[string]any{"warning_count": map[string]any{"x": "1"}})); len(errs) == 0 {
		t.Error("non-numeric warning_count accepted")
	}
	badOverride := mk("resolve", map[string]any{})
	badOverride.Status = map[string]string{"go": "pass", "python": "pass", "dotnet": "xfail:phase-c", "nodejs": "skip:phase-b", "python@sdk>=x": "pass"}
	if errs := validateCase(badOverride); len(errs) != 1 {
		t.Errorf("bad override key: %v", errs)
	}
	noKeys := mk("resolve", map[string]any{})
	noKeys.raw = map[string]any{"id": 1, "kind": 1, "expect": 1, "status": 1, "stauts": 1}
	if errs := validateCase(noKeys); len(errs) != 3 {
		t.Errorf("missing env/code + unknown top-level key: %v", errs)
	}
	if m := matchExpect(map[string]any{"t": map[string]any{"lte": float64(500), "gte": float64(1)}}, map[string]any{"t": float64(499)}); len(m) > 0 {
		t.Errorf("lte/gte: %v", m)
	}
	if m := matchExpect(map[string]any{"t": map[string]any{"lte": float64(500)}}, map[string]any{"t": float64(9999)}); len(m) == 0 {
		t.Error("lte did not reject")
	}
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

func matchExpect(expect map[string]any, snap map[string]any) []string {
	var out []string
	if _, ok := expect["error"]; !ok {
		if e, has := snap["error"]; has {
			out = append(out, fmt.Sprintf("unexpected error: %v", e))
		}
	}
	for _, k := range sortedKeys(expect) {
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
					out = append(out, fmt.Sprintf("warning: no diagnostic contains %q (log: %q)", s, truncate(log)))
				}
			}
		case "warning_count":
			diag := fmt.Sprint(snap["diagnostics"])
			for _, sub := range sortedKeys(want.(map[string]any)) {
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
	for _, sig := range sortedKeys(want) {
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
			for _, f := range sortedKeys(w) {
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
		for _, k := range sortedKeys(m) {
			v, h := gm[k]
			out = append(out, matchValue(path+"."+k, m[k], v, h)...)
		}
		return out
	}
	// Text matchers apply to strings only: a present value of another type is a
	// mismatch, never stringified (parity/README.md).
	s, isStr := got.(string)
	for _, op := range sortedKeys(m) {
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
				out = append(out, fmt.Sprintf("%s: want /%s/, got %q", path, arg, truncate(s)))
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

func sortedKeys(m map[string]any) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

func truncate(s string) string {
	if len(s) > 300 {
		return s[:300] + "…"
	}
	return s
}

// TestParityResponseStatusLiteral: input.response_status is accepted only as an
// integer literal from 200 to 599 (D16 parity cases, 2026-11-18).
func TestParityResponseStatusLiteral(t *testing.T) {
	for literal, want := range map[string]bool{
		"200": true, "404": true, "500": true, "599": true,
		"199": false, "600": false, "500.0": false, "5e2": false, `"500"`: false, "true": false,
	} {
		text := `{"id": "x", "kind": "http_server", "env": {}, "code": {}, "input": {"requests": ["/"], "response_status": ` +
			literal + `}, "expect": {}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}}`
		var c parityCase
		if err := json.Unmarshal([]byte(text), &c); err != nil {
			t.Fatalf("%s: %v", literal, err)
		}
		dec := json.NewDecoder(strings.NewReader(text))
		dec.UseNumber()
		if err := dec.Decode(&c.raw); err != nil {
			t.Fatalf("%s: %v", literal, err)
		}
		if got := len(validateCase(c)) == 0; got != want {
			t.Errorf("response_status %s: valid=%v, want %v (%v)", literal, got, want, validateCase(c))
		}
	}
}
