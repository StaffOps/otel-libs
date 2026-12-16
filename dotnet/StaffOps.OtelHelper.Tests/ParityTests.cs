// Parity fixture runner for .NET (design D-NET12; ADR-008; format and
// semantics: parity/README.md). Each case in parity/cases.json runs in its own
// process (StaffOps.OtelHelper.ParityDriver); status `pass` must pass,
// `xfail:C<n>` must fail on a behavior mismatch (strict), `skip:<reason>` is
// never spawned. Fixture and adapter errors fail whatever the status.
//
//   dotnet test --filter "FullyQualifiedName~ParityTests"
//   PARITY_ONLY=export.grpc_plaintext,svc.code_beats_env dotnet test --filter ...
//
// Environment: FAKEOTLP_* (testing/README.md), PARITY_CASES (fixture path),
// PARITY_TASKS (tasks.md path), PARITY_REQUIRE_FAKEOTLP (a receiver-dependent
// case fails instead of being reported as not run), PARITY_MONGO_URI and
// PARITY_REQUIRE_MONGO (mongo_command cases, design MG-D8: not run without the
// URI, a failure when required), PARITY_KAFKA_BOOTSTRAP / PARITY_REQUIRE_KAFKA and
// PARITY_RABBITMQ_URI / PARITY_REQUIRE_RABBITMQ (kafka_message / amqp_message
// cases, design MQ-D21, the same rule), PARITY_RELEASE (release
// gate), PARITY_ONLY (comma-separated ids to run), PARITY_RESULTS (write every
// outcome as JSON to this path). Requirement: DN11.

using System.Text.Json.Nodes;
using Xunit;
using Xunit.Abstractions;

namespace StaffOps.OtelHelper.Tests;

public class ParityTests
{
    private readonly ITestOutputHelper _output;

    public ParityTests(ITestOutputHelper output)
    {
        _output = output;
    }

    private const string FixtureMissingRow = "<parity fixture missing>";

    public static IEnumerable<object[]> CaseIds() =>
        ParityHarness.CasesPath is null
            ? new[] { new object[] { FixtureMissingRow } }
            : ParityRun.RunnableCases.Select(c => new object[] { ParityHarness.IdOf(c) });

    [Fact]
    public void Fixture_is_found()
    {
        Assert.True(ParityHarness.CasesPath is not null, ParityHarness.MissingFixtureMessage);
    }

    /// <summary>Skipped cases are never spawned; this lists them with their reasons.</summary>
    [Fact]
    public void Skipped_cases_are_listed_with_their_reasons()
    {
        foreach (var c in ParityRun.SelectedCases.Where(c => ParityHarness.StatusOf(c).StartsWith("skip:", StringComparison.Ordinal)))
        {
            _output.WriteLine($"skipped {ParityHarness.IdOf(c)}: {ParityHarness.StatusOf(c)}");
        }
    }

    /// <summary>DN11: every non-skipped fixture case, in its own process, under its status.</summary>
    [Theory]
    [MemberData(nameof(CaseIds))]
    public void Case(string id)
    {
        Assert.False(id == FixtureMissingRow, ParityHarness.MissingFixtureMessage);
        var testCase = ParityHarness.AllCases.Single(c => ParityHarness.IdOf(c) == id);
        var (verdict, reason) = ParityHarness.Evaluate(testCase, ParityRun.Result(id));
        switch (verdict)
        {
            case ParityVerdict.NeedsReceiver:
            case ParityVerdict.NeedsMongo:
            case ParityVerdict.NeedsBroker:
                _output.WriteLine($"not run: {reason}");
                break;
            case ParityVerdict.ExpectedFailure:
                _output.WriteLine($"expected failure ({ParityHarness.StatusOf(testCase)}): {reason}");
                break;
            case ParityVerdict.Failed:
                Assert.Fail(reason);
                break;
        }
    }

    [Fact]
    public void Fixture_is_well_formed_ids_unique_every_case_valid()
    {
        var ids = ParityHarness.AllCases.Select(ParityHarness.IdOf).ToList();
        Assert.Equal(ids.Count, ids.Distinct(StringComparer.Ordinal).Count());
        var problems = ParityHarness.AllCases
            .Select(c => (Id: ParityHarness.IdOf(c), Errors: ParityHarness.ValidateCase(c)))
            .Where(p => p.Errors.Count > 0)
            .Select(p => $"{p.Id}: {string.Join("; ", p.Errors)}")
            .ToList();
        Assert.True(problems.Count == 0, string.Join("\n", problems));
    }

    [Fact]
    public void Every_dotnet_skip_names_an_open_task_or_a_recorded_difference()
    {
        if (ParityHarness.CasesPath is null)
        {
            return; // Fixture_is_found reports the missing fixture once.
        }

        var openTasks = OpenTasks(out var doneTasks);
        var bad = new List<string>();
        foreach (var c in ParityHarness.AllCases)
        {
            var status = ParityHarness.StatusOf(c);
            if (!status.StartsWith("skip:", StringComparison.Ordinal))
            {
                continue;
            }

            var task = ParityHarness.TaskOfSkip(status);
            if (task is null)
            {
                if (!ParityHarness.IsPermanentSkip(status))
                {
                    bad.Add($"{ParityHarness.IdOf(c)}: {status} names no task and no D-NET15 difference");
                }
            }
            else if (doneTasks.Contains(task))
            {
                bad.Add($"{ParityHarness.IdOf(c)}: {status} names task {task}, which is done");
            }
            else if (!openTasks.Contains(task))
            {
                bad.Add($"{ParityHarness.IdOf(c)}: {status} names task {task}, which is not in tasks.md");
            }
        }

        Assert.True(bad.Count == 0, string.Join("\n", bad));
    }

    [Fact]
    public void Release_gate_no_dotnet_case_still_xfail_or_skipped_pending_a_task()
    {
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PARITY_RELEASE")))
        {
            _output.WriteLine("set PARITY_RELEASE=1 for the release gate");
            return;
        }

        // DN11: no xfail, no skip:phase-c and no skip:C<n>-… left at a release.
        var pending = ParityHarness.AllCases
            .Where(c => ParityHarness.StatusOf(c) is var s
                && (s.StartsWith("xfail:", StringComparison.Ordinal) || s == "skip:phase-c" || ParityHarness.TaskOfSkip(s) is not null))
            .Select(c => $"{ParityHarness.IdOf(c)}: {ParityHarness.StatusOf(c)}")
            .ToList();
        Assert.True(pending.Count == 0, string.Join("\n", pending));
    }

    /// <summary>Task ids from the tasks.md table: `| C4 ...` rows; a row with ✅ is done.</summary>
    private static HashSet<string> OpenTasks(out HashSet<string> done)
    {
        var open = new HashSet<string>(StringComparer.Ordinal);
        done = new HashSet<string>(StringComparer.Ordinal);
        foreach (var line in File.ReadAllLines(ParityHarness.TasksPath))
        {
            var m = System.Text.RegularExpressions.Regex.Match(line, @"^\| (C\d+[a-z]?)[ -]");
            if (!m.Success)
            {
                continue;
            }

            var finishedRow = line.TrimEnd().TrimEnd('|').TrimEnd().EndsWith("✅", StringComparison.Ordinal)
                || line.Contains("| ✅", StringComparison.Ordinal);
            (finishedRow ? done : open).Add(m.Groups[1].Value);
        }

        Assert.True(open.Count + done.Count > 0, $"no task rows found in {ParityHarness.TasksPath}");
        return open;
    }
}

/// <summary>The matcher and schema are test infrastructure; they are tested too (Node harness tests).</summary>
public class ParityHarnessTests
{
    private static JsonObject Obj(string json) => JsonNode.Parse(json)!.AsObject();

    [Theory]
    [InlineData("""{"a": {"prefix": "unknown_service"}, "n": 3, "warning": "OTEL_FOO"}""", true)]
    [InlineData("""{"b": {"absent": true}}""", true)]
    [InlineData("""{"a": {"absent": false}, "n": {"absent": false}}""", true)]
    [InlineData("""{"zz": {"absent": false}}""", false)]
    [InlineData("""{"a": {"all": [{"regex": "node$"}, {"not_contains": "go"}]}}""", true)]
    [InlineData("""{"warning_count": {"OTEL_FOO": 2}}""", true)]
    [InlineData("""{"warning_count": {"OTEL_FOO": 1}}""", false)]
    [InlineData("""{"a": {"not_contains": "node"}}""", false)]
    [InlineData("""{"a": {"regex": "("}}""", false)]
    [InlineData("""{"n": 4}""", false)]
    [InlineData("""{"n": 3}""", true)]
    [InlineData("""{"warning": ["OTEL_FOO", "OTEL_BAR"]}""", false)]
    [InlineData("""{"n": {"prefix": "3"}}""", false)]
    [InlineData("""{"n": {"not_contains": "x"}}""", false)]
    [InlineData("""{"zz": {"not_contains": "x"}}""", true)]
    [InlineData("""{"t": {"lte": 500, "gte": 1}}""", true)]
    [InlineData("""{"t": {"lte": 100}}""", false)]
    [InlineData("""{"r": {"service.name": "x"}}""", true)]
    [InlineData("""{"l": ["a", "b"]}""", true)]
    [InlineData("""{"l": ["b", "a"]}""", false)]
    [InlineData("""{"m": [1.0, {"a": 1.0}]}""", true)]
    [InlineData("""{"m": [1, {"a": 2}]}""", false)]
    public void MatchExpect_operators(string expect, bool matches)
    {
        var snap = Obj("""{"a": "unknown_service:node", "n": 3, "t": 499, "r": {"service.name": "x", "other": "y"}, "m": [1, {"a": 1}], "l": ["a", "b"], "log": "x OTEL_FOO y", "diagnostics": "OTEL_FOO\nOTEL_FOO"}""");
        var mismatches = ParityHarness.MatchExpect(Obj(expect), snap);
        Assert.Equal(matches, mismatches.Count == 0);
    }

    [Fact]
    public void MatchExpect_an_unexpected_error_fails_unless_expected()
    {
        Assert.Single(ParityHarness.MatchExpect(new JsonObject(), Obj("""{"error": "boom"}""")));
        Assert.Empty(ParityHarness.MatchExpect(Obj("""{"error": "boo"}"""), Obj("""{"error": "boom"}""")));
        Assert.NotEmpty(ParityHarness.MatchExpect(Obj("""{"error": "zzz"}"""), Obj("""{"error": "boom"}""")));
    }

    /// <summary>MT3, design MG-D8: malformed mongo_command input or expect values are fixture errors, never an xfail.</summary>
    [Fact]
    public void MongoCommand_schema_rejects_malformed_cases()
    {
        const string Status = """{"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}""";
        JsonObject Case(string input, string expect) =>
            Obj($$"""{"id": "x", "kind": "mongo_command", "env": {}, "code": {}, "input": {{input}}, "expect": {{expect}}, "status": {{Status}}}""");

        Assert.Empty(ParityHarness.ValidateCase(Case(
            """{"scenario": "find_one", "retry_reads": false, "metric_target": true, "parent": "none", "client_timeout_ms": 300, "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCode": 6}}}""",
            """
            {"span_names": ["find items"], "app_span_attribute_keys": [], "record_count": 1,
             "spans": {"0": {"name": "find items", "kind": "CLIENT", "scope": {"prefix": "StaffOps."}, "status": "ERROR",
               "status_description": "", "server_address": "configured", "status_code_consistent": true,
               "attributes": {"error.type": {"absent": true}}, "event_names": ["otelhelper.db.attempt_failed"],
               "events": {"0": {"name": "otelhelper.db.attempt_failed", "attributes": {"error.type": "6"}}},
               "links": ["span:0", "app"], "parent": "app", "duration_s": {"gte": 0.2}}},
             "records": {"0": {"scope": "s", "severity": "ERROR", "body": "", "context": "none", "attributes": {"exception.message": ""}}},
             "metric": {"scope": "s", "unit": "s", "count": 1, "series": {"0": {"count": 1, "exemplar": "span:0",
               "server_address": "absent", "attributes": {"db.namespace": {"absent": true}}}}}}
            """)));
        Assert.Empty(ParityHarness.ValidateCase(Case("""{"scenario": "find", "failpoint": {"mode": "alwaysOn", "data": {"failCommands": ["find"]}}}""", "{}")));
        Assert.Empty(ParityHarness.ValidateCase(Case("""{"scenario": "operation_name_table"}""", """{"operation_names": {"find": "find"}}""")));
        Assert.Empty(ParityHarness.ValidateCase(Case(
            """{"scenario": "find", "failpoint": {"mode": {"times": 2}, "data": {"failCommands": ["find"], "closeConnection": false, "errorCode": 0, "blockConnection": true, "blockTimeMS": 0, "errorLabels": ["RetryableWriteError"], "writeConcernError": {"code": 91}, "errorExtraInfo": {}, "failInternalCommands": false}}}""",
            "{}")));
        foreach (var (input, expect) in new[]
        {
            ("{}", "{}"),
            ("""{"scenario": "fnd"}""", "{}"),
            ("""{"scenario": 1}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": {"times": 0}, "data": {"failCommands": ["find"]}}}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": {"times": 1.0}, "data": {"failCommands": ["find"]}}}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": []}}}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": "off", "data": {"failCommands": ["find"]}}}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": {"times": 1}}}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "appName": "a"}}}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCod": 2}}}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCode": -1}}}""", "{}"),
            ("""{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "closeConnection": 1}}}""", "{}"),
            ("""{"scenario": "find", "client_timeout_ms": 0}""", "{}"),
            ("""{"scenario": "find", "client_timeout_ms": 1.5}""", "{}"),
            ("""{"scenario": "find", "retry_reads": "false"}""", "{}"),
            ("""{"scenario": "find", "parent": "local"}""", "{}"),
            ("""{"scenario": "find", "scope": "x"}""", "{}"),
            ("""{"scenario": "find"}""", """{"span_names": "find items"}"""),
            ("""{"scenario": "find"}""", """{"app_span_attribute_keys": ["b", "a"]}"""),
            ("""{"scenario": "find"}""", """{"record_count": -1}"""),
            ("""{"scenario": "find"}""", """{"record_count": true}"""),
            ("""{"scenario": "find"}""", """{"operation_names": {"find": "find"}}"""),
            ("""{"scenario": "operation_name_table"}""", """{"operation_names": {"find": 1}}"""),
            ("""{"scenario": "find"}""", """{"spans": [{"name": "x"}]}"""),
            ("""{"scenario": "find"}""", """{"spans": {}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"first": {"name": "x"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"01": {"name": "x"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"nmae": "x"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"status": "Error"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"kind": "client"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"server_address": "configured_address"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"parent": "span:x"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"parent": "none"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"links": "span:0"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"links": ["root"]}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"attributes": {}}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"attributes": {"absent": true}}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"name": {"value": "x"}}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"status_code_consistent": "true"}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"event_names": [1]}}}"""),
            ("""{"scenario": "find"}""", """{"spans": {"0": {"events": {"0": {"time": 1}}}}}"""),
            ("""{"scenario": "find"}""", """{"records": {"0": {"context": "parent"}}}"""),
            ("""{"scenario": "find"}""", """{"records": {"0": {"trace_id": "x"}}}"""),
            ("""{"scenario": "find"}""", """{"metric": {"points": 1}}"""),
            ("""{"scenario": "find"}""", """{"metric": {"absent": true}}"""),
            ("""{"scenario": "find"}""", """{"metric": {"series": {"0": {"exemplar": "root"}}}}"""),
            ("""{"scenario": "find"}""", """{"metric": {"series": {"0": {"attributes": []}}}}"""),
            ("""{"scenario": "find"}""", """{"sampled": true}"""),
        })
        {
            Assert.True(ParityHarness.ValidateCase(Case(input, expect)).Count > 0, $"{input} {expect}");
        }

        // The gate: without PARITY_MONGO_URI the case is not run; PARITY_REQUIRE_MONGO turns that into a failure.
        var valid = Case("""{"scenario": "find"}""", "{}");
        Assert.Equal(ParityVerdict.NeedsMongo, ParityHarness.Evaluate(valid, ParityResult.MongoUnavailable("PARITY_MONGO_URI"), false, requireMongo: false).Verdict);
        Assert.Equal(ParityVerdict.Failed, ParityHarness.Evaluate(valid, ParityResult.MongoUnavailable("PARITY_MONGO_URI"), false, requireMongo: true).Verdict);
    }

    /// <summary>
    /// MX4, design MQ-D21: malformed kafka_message / amqp_message values are fixture errors, never an xfail. The same
    /// rows as the Go, Python and Node.js schema tests.
    /// </summary>
    [Fact]
    public void Messaging_schema_rejects_malformed_cases()
    {
        const string Status = """{"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}""";
        const string K = "kafka_message";
        const string A = "amqp_message";
        JsonObject Case(string kind, string input, string expect) =>
            Obj($$"""{"id": "x", "kind": "{{kind}}", "env": {}, "code": {}, "input": {{input}}, "expect": {{expect}}, "status": {{Status}}}""");

        foreach (var (kind, input, expect) in new[]
        {
            (K,
                """
                {"scenario": "handler_failure", "parent": "none", "process_parent": "consumer", "link_only": true,
                 "extra_links": 0, "template": "t", "error_type": "e", "handler_error": "cancelled",
                 "preset_traceparent": false, "sentinels": true, "message_key": "k", "key_option": true}
                """,
                """
                {"span_names": ["send t"], "record_count": 0,
                 "message_headers": ["baggage", "traceparent", "traceparent"], "handler_baggage": {"absent": true},
                 "dump": {"not_contains": "secret"},
                 "spans": {"0": {"name": "send t", "kind": "PRODUCER", "scope": "s", "schema_url": "u", "status": "ERROR",
                   "status_description": "", "server_address": "configured", "attributes": {"error.type": "x"},
                   "event_names": [], "links": ["span:0", "extra:1", "consumer", "stored"], "parent": "stored"}},
                 "records": {"0": {"severity": "ERROR", "body": "b", "context": "span:1", "attributes": {"error.type": "x"}}},
                 "metrics": {"messaging.process.duration": {"scope": "s", "schema_url": "u", "unit": "s", "count": 1,
                   "series": {"0": {"count": 1, "value": {"gte": 0}, "exemplar": "none", "server_address": "absent",
                     "attributes": {"error.type": "x"}}}}}}
                """),
            (A, """{"scenario": "nack", "settlement": "reject", "requeue": true, "queue": "temporary", "exchange": "default"}""",
                """{"metrics": {"otelhelper.rabbitmq.queue.messages": {"series": {"0": {"value": 3}}}}}"""),
            (A, """{"scenario": "queue_depth", "missing_queue": false}""", "{}"),
            (K, """{"scenario": "outbox_relay", "stored_context": "missing_traceparent"}""", "{}"),
            (K, """{"scenario": "send_fire_and_forget", "oversize": true}""", "{}"),
            (K, """{"scenario": "send_then_process", "duplicate_traceparent": true}""", "{}"),
            (K, """{"scenario": "send_fire_and_forget", "no_ack": true}""", "{}"),
            (K, """{"scenario": "send_then_process", "tombstone": true}""", "{}"),
            (A, """{"scenario": "closed_channel"}""", "{}"),
            (A, """{"scenario": "returned_message"}""", "{}"),
        })
        {
            var errs = ParityHarness.ValidateCase(Case(kind, input, expect));
            Assert.True(errs.Count == 0, $"{input} {expect}: {string.Join("; ", errs)}");
        }

        const string Stp = """{"scenario": "send_then_process"}""";
        foreach (var (kind, input, expect) in new[]
        {
            (K, "{}", "{}"),
            (K, """{"scenario": "nack"}""", "{}"),
            (A, """{"scenario": "send_fire_and_forget"}""", "{}"),
            (K, """{"scenario": "closed_channel"}""", "{}"),
            (K, """{"scenario": "returned_message"}""", "{}"),
            (A, """{"scenario": "send_then_process", "tombstone": true}""", "{}"),
            (K, """{"scenario": "send_then_process", "no_ack": true}""", "{}"),
            (K, """{"scenario": "handler_failure", "tombstone": true}""", "{}"),
            (K, """{"scenario": "send_fire_and_forget", "no_ack": "yes"}""", "{}"),
            (K, """{"scenario": "send_then_process", "queue": "named"}""", "{}"),
            (A, """{"scenario": "send_then_process", "key_option": true}""", "{}"),
            (K, """{"scenario": "send_then_process", "parent": "local"}""", "{}"),
            (K, """{"scenario": "send_then_process", "link_only": "true"}""", "{}"),
            (K, """{"scenario": "send_then_process", "extra_links": -1}""", "{}"),
            (K, """{"scenario": "send_then_process", "extra_links": 1.0}""", "{}"),
            (K, """{"scenario": "send_then_process", "template": ""}""", "{}"),
            (K, """{"scenario": "send_then_process", "error_type": "e"}""", "{}"),
            (K, """{"scenario": "handler_failure", "handler_error": "timeout"}""", "{}"),
            (K, """{"scenario": "send_then_process", "stored_context": "valid"}""", "{}"),
            (A, """{"scenario": "handler_failure", "requeue": true}""", "{}"),
            (A, """{"scenario": "send_then_process", "settlement": "nack"}""", "{}"),
            (K, Stp, """{"metric": {"count": 1}}"""),
            (K, Stp, """{"spans": {"0": {"links": ["extra:x"]}}}"""),
            (K, Stp, """{"spans": {"0": {"parent": "extra:0"}}}"""),
            (K, Stp, """{"spans": {"0": {"duration_s": 1}}}"""),
            (K, Stp, """{"records": {"0": {"scope": "s"}}}"""),
            (K, Stp, """{"records": {"0": {"context": "stored"}}}"""),
            (K, Stp, """{"metrics": {}}"""),
            (K, Stp, """{"metrics": {"otelhelper.rabbitmq.queue.messages": {"count": 1}}}"""),
            (K, Stp, """{"metrics": {"messaging.process.duration": {"points": 1}}}"""),
            (K, Stp, """{"metrics": {"messaging.process.duration": {"series": {"0": {"exemplar": "root"}}}}}"""),
            (K, Stp, """{"message_headers": ["traceparent", "baggage"]}"""),
            (K, Stp, """{"message_headers": "traceparent"}"""),
            (K, Stp, """{"handler_baggage": {"value": "1"}}"""),
            (K, Stp, """{"dump": "x"}"""),
            (K, Stp, """{"dump": {"text": "x"}}"""),
            (K, Stp, """{"record_count": -1}"""),
            (K, Stp, """{"span_names": "send"}"""),
        })
        {
            Assert.True(ParityHarness.ValidateCase(Case(kind, input, expect)).Count > 0, $"{kind} {input} {expect}");
        }

        // The gate: without the broker address the case is not run; the require variable turns that into a failure.
        var valid = Case(K, Stp, "{}");
        Assert.Equal(ParityVerdict.NeedsBroker, ParityHarness.Evaluate(valid, ParityResult.BrokerUnavailable(K), false, requireBroker: false).Verdict);
        Assert.Equal(ParityVerdict.Failed, ParityHarness.Evaluate(valid, ParityResult.BrokerUnavailable(K), false, requireBroker: true).Verdict);
        var amqp = Case(A, Stp, "{}");
        Assert.Contains("PARITY_RABBITMQ_URI", ParityHarness.Evaluate(amqp, ParityResult.BrokerUnavailable(A), false, requireBroker: false).Reason);
        Assert.Contains("PARITY_REQUIRE_RABBITMQ", ParityHarness.Evaluate(amqp, ParityResult.BrokerUnavailable(A), false, requireBroker: true).Reason);

        // A setup error is a behavior mismatch, so a strict xfail holds (runners: KafkaMessage.cs, AmqpMessage.cs).
        var xfail = Obj($$"""{"id": "x", "kind": "{{K}}", "env": {}, "code": {}, "input": {{Stp}}, "expect": {"span_names": []}, "status": {"go": "pass", "python": "pass", "dotnet": "xfail:MX11", "nodejs": "pass"} }""");
        Assert.Equal(ParityVerdict.ExpectedFailure, ParityHarness.Evaluate(xfail, new ParityResult(Obj("""{"error": "kafka_message: no package yet (task MX11)"}"""))).Verdict);
    }

    /// <summary>SF9: the scope_filter kind of design SF-D8; malformed values are fixture errors, never an xfail.</summary>
    [Fact]
    public void ScopeFilter_schema_rejects_malformed_cases()
    {
        const string Status = """{"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}""";
        JsonObject Case(string code, string input, string expect, string kind = "scope_filter") =>
            Obj($$"""{"id": "x", "kind": "{{kind}}", "env": {}, "code": {{code}}, "input": {{input}}, "expect": {{expect}}, "status": {{Status}}}""");

        Assert.Empty(ParityHarness.ValidateCase(Case("{}",
            """{"scope": "a/b.c", "obtain": "before_setup", "parent": "remote", "explicit_context": true, "subscribe": false, "library_meter": true}""",
            """{"span_names": ["parity-child", "parity-parent"], "child_parent": "not_recorded", "injected_parent": "root", "metric_names": ["parity.lib.calls"]}""")));
        Assert.Empty(ParityHarness.ValidateCase(Case("""{"disabled_tracers": ["", "x"]}""", "{}", """{"span_names": []}""")));
        foreach (var (code, input, expect) in new[]
        {
            ("""{"disabled_tracers": "parity.lib"}""", "{}", "{}"),
            ("""{"disabled_tracers": [1]}""", "{}", "{}"),
            ("{}", """{"scope": ""}""", "{}"),
            ("{}", """{"scope": 1}""", "{}"),
            ("{}", """{"obtain": "later"}""", "{}"),
            ("{}", """{"parent": "Local"}""", "{}"),
            ("{}", """{"subscribe": "true"}""", "{}"),
            ("{}", """{"scenario": "root"}""", "{}"),
            ("{}", "{}", """{"span_names": ["parity-parent", "parity-child"]}"""),
            ("{}", "{}", """{"span_names": ["parity-child", "parity-child"]}"""),
            ("{}", "{}", """{"span_names": ["parity-libary"]}"""),
            ("{}", "{}", """{"span_names": {"absent": true}}"""),
            ("{}", "{}", """{"child_parent": "lib"}"""),
            ("{}", "{}", """{"injected_parent": "not_recorded"}"""),
            ("{}", "{}", """{"metric_names": ["parity.lib.calls"]}"""),
            ("{}", """{"library_meter": true}""", """{"metric_names": ["b", "a"]}"""),
            ("{}", """{"library_meter": true}""", """{"metric_names": []}"""),
            ("{}", "{}", """{"sampled": true}"""),
        })
        {
            Assert.True(ParityHarness.ValidateCase(Case(code, input, expect)).Count > 0, $"{code} {input} {expect}");
        }

        // The code key is checked in every kind.
        Assert.NotEmpty(ParityHarness.ValidateCase(Case("""{"disabled_tracers": {}}""", "{}", "{}", kind: "resolve")));
    }

    [Fact]
    public void Evaluate_strict_xfail_only_a_behavior_mismatch_satisfies_it()
    {
        var xfail = Obj("""{"id": "x", "kind": "resolve", "env": {}, "code": {}, "expect": {"log_level": "INFO"}, "status": {"go": "pass", "python": "pass", "dotnet": "xfail:C5", "nodejs": "pass"}}""");
        Assert.Equal(ParityVerdict.Failed, ParityHarness.Evaluate(xfail, new ParityResult(Obj("""{"log_level": "INFO"}"""))).Verdict);
        Assert.Equal(ParityVerdict.ExpectedFailure, ParityHarness.Evaluate(xfail, new ParityResult(Obj("""{"log_level": "WARN"}"""))).Verdict);
        Assert.Equal(ParityVerdict.Failed, ParityHarness.Evaluate(xfail, ParityResult.Crashed("boom")).Verdict);
    }

    [Theory]
    [InlineData("""{"id": "a", "kind": "nope", "env": {}, "code": {}, "expect": {}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}}""", "unknown kind")]
    [InlineData("""{"id": "a", "kind": "resolve", "env": {}, "code": {}, "expect": {"bogus": 1}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}}""", "not in the resolve snapshot schema")]
    [InlineData("""{"id": "a", "kind": "resolve", "env": {}, "code": {}, "expect": {"log_level": {"regex": ".", "contians": "x"}}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}}""", "is not a matcher op")]
    [InlineData("""{"id": "a", "kind": "resolve", "env": {}, "code": {}, "expect": {}, "status": {"go": "pass", "python": "pass", "dotnet": "bad status", "nodejs": "pass"}}""", "status.dotnet invalid")]
    public void ValidateCase_reports_malformed_cases(string json, string error)
    {
        Assert.Contains(ParityHarness.ValidateCase(Obj(json)), e => e.Contains(error, StringComparison.Ordinal));
    }

    // SM1 (2026-12-07): the same rules in the Go, Python and Node.js runners.
    [Theory]
    [InlineData("grpc_server", "server_span_attrs", """{"rpc.status_code": "OK", "rpc.system": {"absent": true}}""", true)]
    [InlineData("grpc_server", "client_span_attrs", """{"rpc.status_code": "OK"}""", true)]
    [InlineData("http_server", "server_span_attrs", """{"url.query": {"not_contains": "x"}}""", true)]
    [InlineData("http_server", "resource_schema_url", "\"https://example.com/1\"", true)]
    [InlineData("http_server", "client_span_attrs", """{"rpc.status_code": "OK"}""", false)]
    [InlineData("grpc_server", "resource_schema_url", "\"https://example.com/1\"", false)]
    [InlineData("resolve", "server_span_attrs", """{"rpc.status_code": "OK"}""", false)]
    [InlineData("grpc_server", "server_span_attrs", "\"OK\"", false)]
    [InlineData("grpc_server", "server_span_attrs", "null", false)]
    [InlineData("grpc_server", "server_span_attrs", "{}", false)]
    [InlineData("http_server", "server_span_attrs", """{"not_contains": "x"}""", false)]
    public void ValidateCase_span_attribute_keys_map_names_to_values(string kind, string key, string value, bool valid)
    {
        var c = Obj("""{"id": "x", "env": {}, "code": {}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}}""");
        c["kind"] = kind;
        c["expect"] = new JsonObject { [key] = JsonNode.Parse(value) };
        Assert.Equal(valid, ParityHarness.ValidateCase(c).Count == 0);
    }

    // D16 parity cases (2026-11-18): the same rule in the Go, Python and Node.js runners.
    [Theory]
    [InlineData("200", true)]
    [InlineData("404", true)]
    [InlineData("500", true)]
    [InlineData("599", true)]
    [InlineData("199", false)]
    [InlineData("600", false)]
    [InlineData("500.0", false)]
    [InlineData("5e2", false)]
    [InlineData("\"500\"", false)]
    [InlineData("true", false)]
    public void ValidateCase_response_status_is_an_integer_literal_200_to_599(string literal, bool valid)
    {
        var c = Obj("""{"id": "x", "kind": "http_server", "env": {}, "code": {}, "expect": {}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}, "input": {"requests": ["/"], "response_status": """ + literal + "}}");
        Assert.Equal(valid, ParityHarness.ValidateCase(c).Count == 0);
    }

    [Fact]
    public void BaseChildEnvironment_resets_otel_identity_and_host_mapped_keys()
    {
        var parent = new Dictionary<string, string>
        {
            ["OTEL_SERVICE_NAME"] = "x", ["otel_traces_sampler"] = "x", ["SERVICE_NAME"] = "x", ["ENVIRONMENT"] = "x",
            ["DOTNET_OTEL_SDK_DISABLED"] = "true", ["ASPNETCORE_ENVIRONMENT"] = "x", ["ASPNETCORE_OTEL_SERVICE_NAME"] = "x",
            ["Logging__LogLevel__Default"] = "None", ["PATH"] = "/bin", ["SERVICE_NAMES"] = "kept", ["DOTNET_ROLL_FORWARD"] = "Major",
        };
        var env = ParityHarness.BaseChildEnvironment(parent, Obj("""{"OTEL_SERVICE_NAME": "case"}"""), null);
        Assert.Equal(new[] { "DOTNET_ROLL_FORWARD", "OTEL_HELPER_METRICS_PORT", "OTEL_SERVICE_NAME", "PATH", "SERVICE_NAMES" },
            env.Keys.Order(StringComparer.Ordinal).ToArray());
        Assert.Equal("case", env["OTEL_SERVICE_NAME"]);
        Assert.Equal("0", env["OTEL_HELPER_METRICS_PORT"]);
        Assert.Equal("9100", ParityHarness.BaseChildEnvironment(parent, Obj("""{"OTEL_HELPER_METRICS_PORT": "9100"}"""), null)["OTEL_HELPER_METRICS_PORT"]);
    }

    private static Dictionary<string, string> ShellEnv() => new() { ["PATH"] = Environment.GetEnvironmentVariable("PATH") ?? "/usr/bin:/bin" };

    [Fact]
    public async Task SpawnAsync_non_json_stdout_is_a_crash()
    {
        var result = await ParityHarness.SpawnAsync("sh", new[] { "-c", "echo not-json" }, ShellEnv(), 10_000);
        Assert.Contains("not one JSON snapshot", result.Crash);
    }

    [Fact]
    public async Task SpawnAsync_nonzero_exit_is_a_crash_even_with_json_stdout()
    {
        var result = await ParityHarness.SpawnAsync("sh", new[] { "-c", "echo '{}'; exit 3" }, ShellEnv(), 10_000);
        Assert.Contains("rc=3", result.Crash);
    }

    [Fact]
    public async Task SpawnAsync_snapshot_gets_console_and_log()
    {
        var result = await ParityHarness.SpawnAsync("sh", new[] { "-c", "echo '{\"diagnostics\": \"d\"}'; echo err >&2" }, ShellEnv(), 10_000);
        Assert.Null(result.Crash);
        Assert.Equal("err\n", (string?)result.Snapshot!["console"]);
        Assert.Equal("d\nerr\n", (string?)result.Snapshot!["log"]);
    }

    [Fact]
    public async Task SpawnAsync_kills_a_child_past_its_timeout()
    {
        var result = await ParityHarness.SpawnAsync("sh", new[] { "-c", "sleep 30" }, ShellEnv(), 300);
        Assert.Contains("killed after 300 ms", result.Crash);
    }

    [Fact]
    public void Evaluate_missing_receiver_fails_only_when_required()
    {
        var c = Obj("""{"id": "x", "kind": "export", "env": {}, "code": {}, "expect": {}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}}""");
        Assert.Equal(ParityVerdict.Failed, ParityHarness.Evaluate(c, ParityResult.NeedsReceiver("FAKEOTLP_HOST"), requireReceiver: true).Verdict);
        Assert.Equal(ParityVerdict.NeedsReceiver, ParityHarness.Evaluate(c, ParityResult.NeedsReceiver("FAKEOTLP_HOST"), requireReceiver: false).Verdict);
    }

    [Theory]
    [InlineData("skip:no-prefork-model", true)]
    [InlineData("skip:no-upstream-dotnet-prom-mounted-handler", true)]
    [InlineData("skip:no-upstream-dotnet-http-body-size-x", false)]
    [InlineData("skip:dotnet-case-insensitive", true)]
    [InlineData("skip:python-only-variable", true)]
    [InlineData("skip:case-sensitive-languages", false)]
    [InlineData("skip:dotnet-mongo-native-span-scope", true)]
    [InlineData("skip:dotnet-mongo-no-getmore-link", true)]
    [InlineData("skip:dotnet-mongo-no-insert-batch-size", true)]
    [InlineData("skip:dotnet-mongo-no-failed-bulk-size", false)] // superseded 2026-12-11 (MT9c)
    [InlineData("skip:dotnet-mongo-no-sensitive-code", true)]
    [InlineData("skip:mongo-helper-span-scope", false)]
    [InlineData("skip:no-upstream-node-exemplars", false)]
    [InlineData("skip:no-whatever", false)]
    public void IsPermanentSkip_exact_set_and_prom_family(string status, bool expected)
    {
        Assert.Equal(expected, ParityHarness.IsPermanentSkip(status));
    }

    [Fact]
    public void BindsFixedPort_reads_env_and_code_ports()
    {
        Assert.True(ParityRun.BindsFixedPort(Obj("""{"env": {"OTEL_HELPER_METRICS_PORT": "9100"}, "code": {}}""")));
        Assert.True(ParityRun.BindsFixedPort(Obj("""{"env": {"OTEL_EXPORTER_PROMETHEUS_PORT": "0"}, "code": {}}""")));
        Assert.True(ParityRun.BindsFixedPort(Obj("""{"env": {}, "code": {"prometheus_metrics_port": 9200}}""")));
        Assert.False(ParityRun.BindsFixedPort(Obj("""{"env": {"OTEL_HELPER_METRICS_PORT": "0"}, "code": {}}""")));
    }

    [Fact]
    public void Expand_replaces_placeholders_and_requires_the_receiver()
    {
        (string, string)[] receiver = { ("{receiver_ipv6}", "[::1]"), ("{receiver_tls}", "127.0.0.3"), ("{receiver_ca}", "/ca.pem"), ("{receiver}", "127.0.0.2") };
        Assert.Equal("http://127.0.0.2:4317", ParityHarness.Expand("http://{receiver}:4317", receiver));
        Assert.Equal("https://127.0.0.3", ParityHarness.Expand("https://{receiver_tls}", receiver));
        Assert.ThrowsAny<Exception>(() => ParityHarness.Expand("x {receiver}", null));
    }
}
