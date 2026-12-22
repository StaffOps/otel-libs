package paritytest

// Tests of the fixture helpers, moved from go/parity_match_test.go with the
// helpers (task MT4, Q4), plus the branches the fixture alone does not reach,
// so this package keeps its own coverage (the Go coverage gate counts it).

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// loadFixture loads ../../../parity/cases.json (or PARITY_CASES).
func loadFixture(t *testing.T) []Case {
	t.Helper()
	path := os.Getenv("PARITY_CASES")
	if path == "" {
		path = filepath.Join("..", "..", "..", "parity", "cases.json")
	}
	cases, err := Load(path)
	if err != nil {
		t.Fatal(err)
	}
	return cases
}

// TestParitySkipsNameTaskOrRecordedDifference: in every run, a go skip names a
// task or is on the list above.
func TestParitySkipsNameTaskOrRecordedDifference(t *testing.T) {
	for _, c := range loadFixture(t) {
		if st := c.Status["go"]; UnrecordedSkip(st) && !TaskSkip.MatchString(st) {
			t.Errorf("%s: status.go %q names no task and no recorded difference", c.ID, st)
		}
	}
	for status, task := range map[string]bool{
		"skip:A19-no-api": true, "skip:SM3": true, "skip:MT9c-driver": true, "skip:SFT4-no-api": true,
		"skip:no-rpc-status-yet": false, "skip:pending-SM3": false, "skip:phase-b": false,
	} {
		if got := TaskSkip.MatchString(status); got != task {
			t.Errorf("%s: task skip=%v, want %v", status, got, task)
		}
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
		if got := len(PendingAtRelease([]Case{{ID: "x", Status: map[string]string{"go": status, "python": "pass"}}})) == 1; got != pending {
			t.Errorf("%s: pending=%v, want %v", status, got, pending)
		}
		if p := PendingAtRelease([]Case{{ID: "x", Status: map[string]string{"go": "pass", "python": status}}}); len(p) != 0 {
			t.Errorf("%s: another language's status is reported: %v", status, p)
		}
	}
}

// mongoCase decodes one mongo_command case as Load does (typed
// fields and the UseNumber raw map), so integer literals are checked as written.
func mongoCase(t *testing.T, input, expect string) Case {
	t.Helper()
	src := `{"id": "x", "kind": "mongo_command", "env": {}, "code": {}, "input": ` + input + `, "expect": ` + expect +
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
		if errs := ValidateCase(mongoCase(t, g[0], g[1])); len(errs) != 0 {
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
		if errs := ValidateCase(mongoCase(t, b[0], b[1])); len(errs) == 0 {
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
		c := Case{ID: "x", Kind: "scope_filter", Code: tt.code, Input: tt.input, Expect: tt.expect, Status: status, Raw: raw}
		if errs := ValidateCase(c); (len(errs) == 0) != tt.valid {
			t.Errorf("row %d: valid=%v, want %v (%v)", i, len(errs) == 0, tt.valid, errs)
		}
	}
	// The code key is checked in every kind.
	c := Case{ID: "x", Kind: "resolve", Code: map[string]any{"disabled_tracers": map[string]any{}}, Status: status, Raw: raw}
	if len(ValidateCase(c)) == 0 {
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
		c := Case{ID: "x", Kind: tt.kind, Expect: map[string]any{tt.key: tt.value}, Status: status, Raw: raw}
		if errs := ValidateCase(c); (len(errs) == 0) != tt.valid {
			t.Errorf("%s %s=%v: valid=%v, want %v (%v)", tt.kind, tt.key, tt.value, len(errs) == 0, tt.valid, errs)
		}
	}
}

func TestParityFixtureWellFormed(t *testing.T) {
	seen := map[string]bool{}
	for _, c := range loadFixture(t) {
		if seen[c.ID] {
			t.Errorf("duplicate case id %q", c.ID)
		}
		seen[c.ID] = true
		for _, e := range ValidateCase(c) {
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
		if m := MatchExpect(e, snap); len(m) > 0 {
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
		if m := MatchExpect(e, snap); len(m) == 0 {
			t.Errorf("bad[%d] matched", i)
		}
	}
	if m := MatchExpect(map[string]any{}, map[string]any{"error": "boom"}); len(m) != 1 {
		t.Errorf("unexpected error not reported: %v", m)
	}
	okStatus := map[string]string{"go": "pass", "python": "pass", "dotnet": "xfail:phase-c", "nodejs": "skip:phase-b"}
	raw := map[string]any{"id": 1, "kind": 1, "env": 1, "code": 1, "expect": 1, "status": 1}
	mk := func(kind string, expect map[string]any) Case {
		return Case{ID: "x", Kind: kind, Expect: expect, Status: okStatus, Raw: raw}
	}
	if errs := ValidateCase(mk("bogus", map[string]any{})); len(errs) == 0 {
		t.Error("unknown kind accepted")
	}
	if errs := ValidateCase(mk("resolve", map[string]any{"resorce": float64(1)})); len(errs) != 1 {
		t.Errorf("misspelled expect key: %v", errs)
	}
	if errs := ValidateCase(mk("resolve", map[string]any{"log": map[string]any{"regex": "x", "contians": "y"}})); len(errs) != 1 {
		t.Errorf("misspelled matcher op: %v", errs)
	}
	if errs := ValidateCase(mk("export", map[string]any{"received": "nope"})); len(errs) == 0 {
		t.Error("non-object received accepted")
	}
	if errs := ValidateCase(mk("resolve", map[string]any{"warning_count": map[string]any{"x": "1"}})); len(errs) == 0 {
		t.Error("non-numeric warning_count accepted")
	}
	badOverride := mk("resolve", map[string]any{})
	badOverride.Status = map[string]string{"go": "pass", "python": "pass", "dotnet": "xfail:phase-c", "nodejs": "skip:phase-b", "python@sdk>=x": "pass"}
	if errs := ValidateCase(badOverride); len(errs) != 1 {
		t.Errorf("bad override key: %v", errs)
	}
	noKeys := mk("resolve", map[string]any{})
	noKeys.Raw = map[string]any{"id": 1, "kind": 1, "expect": 1, "status": 1, "stauts": 1}
	if errs := ValidateCase(noKeys); len(errs) != 3 {
		t.Errorf("missing env/code + unknown top-level key: %v", errs)
	}
	if m := MatchExpect(map[string]any{"t": map[string]any{"lte": float64(500), "gte": float64(1)}}, map[string]any{"t": float64(499)}); len(m) > 0 {
		t.Errorf("lte/gte: %v", m)
	}
	if m := MatchExpect(map[string]any{"t": map[string]any{"lte": float64(500)}}, map[string]any{"t": float64(9999)}); len(m) == 0 {
		t.Error("lte did not reject")
	}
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
		var c Case
		if err := json.Unmarshal([]byte(text), &c); err != nil {
			t.Fatalf("%s: %v", literal, err)
		}
		dec := json.NewDecoder(strings.NewReader(text))
		dec.UseNumber()
		if err := dec.Decode(&c.Raw); err != nil {
			t.Fatalf("%s: %v", literal, err)
		}
		if got := len(ValidateCase(c)) == 0; got != want {
			t.Errorf("response_status %s: valid=%v, want %v (%v)", literal, got, want, ValidateCase(c))
		}
	}
}

func TestLoadErrorsAndMalformedCase(t *testing.T) {
	dir := t.TempDir()
	if _, err := Load(filepath.Join(dir, "missing.json")); err == nil || !strings.Contains(err.Error(), "read fixture") {
		t.Errorf("missing file: err = %v", err)
	}
	bad := filepath.Join(dir, "bad.json")
	if err := os.WriteFile(bad, []byte("{"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(bad); err == nil || !strings.Contains(err.Error(), "parse fixture") {
		t.Errorf("bad JSON: err = %v", err)
	}
	mixed := filepath.Join(dir, "mixed.json")
	src := `{"cases": [{"id": "a", "kind": "resolve", "env": "not-an-object", "code": {}, "expect": {}, "status": {}},
		{"id": "b", "kind": "resolve", "env": {}, "code": {}, "expect": {}, "status": {}, "input": {"n": 5e2}}]}`
	if err := os.WriteFile(mixed, []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	cases, err := Load(mixed)
	if err != nil {
		t.Fatal(err)
	}
	if len(cases) != 2 || cases[0].Kind != "<malformed>" || cases[0].ID != "malformed-case-0" || cases[0].Raw["id"] != "a" {
		t.Errorf("malformed case = %+v", cases[0])
	}
	if n, ok := cases[1].Raw["input"].(map[string]any)["n"].(json.Number); !ok || n.String() != "5e2" {
		t.Errorf("Raw keeps the literal: %v", cases[1].Raw["input"])
	}
	if len(ValidateCase(cases[0])) == 0 {
		t.Error("a malformed case validates")
	}
	if _, err := DecodeCase([]byte("[1]")); err == nil {
		t.Error("DecodeCase accepted a list")
	}
}

func TestHelpers(t *testing.T) {
	if !Contains([]string{"a", "b"}, "b") || Contains(nil, "a") {
		t.Error("Contains")
	}
	long := strings.Repeat("x", 400)
	if got := Truncate(long); len(got) != 300+len("…") || Truncate("short") != "short" {
		t.Errorf("Truncate = %d bytes", len(got))
	}
	if got := SortedKeys(map[string]any{"b": 1, "a": 2}); strings.Join(got, ",") != "a,b" {
		t.Errorf("SortedKeys = %v", got)
	}
	if got := normalize([]any{1, int64(2), "x"}); !jsonEqual(got, []any{1.0, 2.0, "x"}) {
		t.Errorf("normalize = %v", got)
	}
	if got := asStrings([]any{"a", 1.0}); strings.Join(got, ",") != "a,1" || asStrings("s")[0] != "s" {
		t.Errorf("asStrings = %v", got)
	}
}

func jsonEqual(a, b any) bool {
	x, _ := json.Marshal(a)
	y, _ := json.Marshal(b)
	return string(x) == string(y)
}

// The matcher branches the fixture's own cases do not reach in this package.
func TestMatchExpectBranches(t *testing.T) {
	withError := map[string]any{"error": "boom: details"}
	for _, tt := range []struct {
		want any
		n    int
	}{{"boom", 0}, {"nope", 1}, {map[string]any{"prefix": "boom"}, 0}} {
		if m := MatchExpect(map[string]any{"error": tt.want}, withError); len(m) != tt.n {
			t.Errorf("error %v: mismatches %v, want %d", tt.want, m, tt.n)
		}
	}
	snap := map[string]any{
		"log":      "a WARN-1 b WARN-2",
		"nested":   map[string]any{"k": "v", "n": 2.0},
		"received": map[string]any{"traces": []any{map[string]any{"proto": "grpc", "port": 4317.0}}},
	}
	ok := []map[string]any{
		{"warning": []any{"WARN-1", "WARN-2"}},
		{"nested": map[string]any{"k": "v", "n": map[string]any{"gte": 1.0, "lte": 3.0}}},
		{"nested": map[string]any{"k": map[string]any{"absent": false}, "x": map[string]any{"absent": true}}},
		{"received": map[string]any{"traces": map[string]any{"proto": "grpc"}, "logs": map[string]any{"absent": true}}},
	}
	for i, e := range ok {
		if m := MatchExpect(e, snap); len(m) > 0 {
			t.Errorf("ok[%d]: %v", i, m)
		}
	}
	bad := []map[string]any{
		{"warning": "WARN-3"},
		{"nested": map[string]any{"k": "w"}},
		{"nested": map[string]any{"x": map[string]any{"absent": false}}},
		{"nested": map[string]any{"k": map[string]any{"gte": 1.0}}},
		{"missing": "x"},
		{"received": map[string]any{"traces": map[string]any{"absent": true}}},
		{"received": map[string]any{"metrics": map[string]any{"proto": "grpc"}}},
		{"received": map[string]any{"traces": map[string]any{"proto": "http"}}},
	}
	for i, e := range bad {
		if m := MatchExpect(e, snap); len(m) == 0 {
			t.Errorf("bad[%d] matched", i)
		}
	}
}

// The format checks the fixture's own cases do not reach in this package.
func TestValidateCaseBranches(t *testing.T) {
	status := map[string]string{"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}
	raw := map[string]any{"id": 1, "kind": 1, "env": 1, "code": 1, "expect": 1, "status": 1}
	mk := func(kind string, input, expect map[string]any) Case {
		return Case{ID: "x", Kind: kind, Input: input, Expect: expect, Status: status, Raw: raw}
	}
	for i, tt := range []struct {
		c     Case
		valid bool
	}{
		{mk("http_server", map[string]any{"requests": []any{"/"}, "child_span": true, "traceparent": "t"}, nil), true},
		{mk("http_server", map[string]any{"requests": "/"}, nil), false},
		{mk("http_server", map[string]any{"requests": []any{1.0}}, nil), false},
		{mk("http_server", map[string]any{"child_span": "yes"}, nil), false},
		{mk("http_server", map[string]any{"traceparent": 1.0}, nil), false},
		{mk("http_server", map[string]any{"response_status": 500.0}, nil), false},
		{mk("grpc_server", map[string]any{"method": 1.0}, nil), false},
		{mk("metrics_listener", map[string]any{"requests": []any{"GET /metrics"}, "connect_host": "localhost"}, nil), true},
		{mk("metrics_listener", map[string]any{"requests": []any{"GET /metrics"}, "connect_host": "example.com"}, nil), false},
		{mk("metrics_listener", map[string]any{"requests": []any{"metrics"}}, nil), false},
		{mk("metrics_listener", nil, nil), false},
		{mk("logging", map[string]any{"attributes": map[string]any{"k": "v"}, "in_span": true}, nil), true},
		{mk("logging", map[string]any{"attributes": map[string]any{"k": 1.0}}, nil), false},
		{mk("resolve", map[string]any{"requests": []any{"/"}}, nil), false},
		{mk("resolve", nil, map[string]any{"warning": []any{"a", "b"}}), true},
		{mk("resolve", nil, map[string]any{"warning": 1.0}), false},
		{mk("resolve", nil, map[string]any{"warning": []any{1.0}}), false},
		{mk("resolve", nil, map[string]any{"log": map[string]any{"regex": "("}}), false},
		{mk("resolve", nil, map[string]any{"log": map[string]any{"all": "x"}}), false},
		{mk("resolve", nil, map[string]any{"log": map[string]any{"all": []any{map[string]any{"regex": "a", "typo": 1.0}}}}), false},
		{mk("resolve", nil, map[string]any{"log": map[string]any{"lte": "1"}}), false},
		{mk("resolve", nil, map[string]any{"resource": []any{map[string]any{"prefix": "a", "typo": 1.0}}}), false},
		{mk("export", nil, map[string]any{"received": map[string]any{"spans": map[string]any{}}}), false},
		{mk("export", nil, map[string]any{"received": map[string]any{"traces": "x"}}), false},
		{mk("export", nil, map[string]any{"received": map[string]any{"traces": map[string]any{"colour": 1.0}}}), false},
		{mk("grpc_server", nil, map[string]any{"server_span_attrs": map[string]any{"rpc.system": "grpc"}}), true},
		{mk("grpc_server", nil, map[string]any{"server_span_attrs": "grpc"}), false},
	} {
		if errs := ValidateCase(tt.c); (len(errs) == 0) != tt.valid {
			t.Errorf("row %d (%s): valid=%v, want %v (%v)", i, tt.c.Kind, len(errs) == 0, tt.valid, errs)
		}
	}
	bad := mk("resolve", nil, nil)
	bad.Status = map[string]string{"go": "maybe", "python": "pass", "dotnet": "pass", "nodejs": "pass"}
	if len(ValidateCase(bad)) == 0 {
		t.Error("an invalid status validates")
	}
}
