// Parity harness for .NET (design D-NET12): fixture schema and well-formedness
// rules, placeholders, child execution and the matcher. Follows
// nodejs/test/parity/harness.cjs; format and semantics: parity/README.md.
// The tests live in ParityTests.cs.

using System.Diagnostics;
using System.Net;
using System.Reflection;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace StaffOps.OtelHelper.Tests;

/// <summary>Outcome of one case in its child process.</summary>
internal sealed record ParityResult(JsonObject? Snapshot, string? Crash = null, string? Needs = null, string? NeedsMongo = null,
    string? NeedsBroker = null)
{
    public static ParityResult Crashed(string why) => new(null, Crash: why);
    public static ParityResult NeedsReceiver(string what) => new(null, Needs: what);

    /// <summary>A mongo_command case without PARITY_MONGO_URI (design MG-D8): never spawned.</summary>
    public static ParityResult MongoUnavailable(string what) => new(null, NeedsMongo: what);

    /// <summary>A kafka_message / amqp_message case without its broker address (design MQ-D21): never spawned.</summary>
    public static ParityResult BrokerUnavailable(string kind) => new(null, NeedsBroker: kind);
}

/// <summary>Result of matching a snapshot against a case.</summary>
internal enum ParityVerdict
{
    Pass,
    ExpectedFailure,
    NeedsReceiver,
    NeedsMongo,
    NeedsBroker,
    Failed,
}

internal static class ParityHarness
{
    private static readonly string[] Languages = { "go", "python", "dotnet", "nodejs" };

    private static readonly HashSet<string> CommonExpect = new(StringComparer.Ordinal)
    {
        "error", "warning", "warning_count", "log", "diagnostics", "helper_log", "console",
    };

    private static readonly HashSet<string> CaseKeys = new(StringComparer.Ordinal)
    {
        "id", "kind", "requirement", "note", "env", "code", "input", "expect", "status",
    };

    private static readonly string[] RequiredKeys = { "id", "kind", "env", "code", "expect", "status" };

    // Declared before Schema and InputSchema, which read them: static fields initialize in textual order.
    private static readonly string[] MqExpectKeys =
    {
        "span_names", "spans", "records", "record_count", "metrics", "message_headers", "handler_baggage", "dump",
    };

    /// <summary>Input keys of both messaging kinds; each kind adds its own in InputSchema (MQ-D21).</summary>
    private static readonly string[] MqInput =
    {
        "scenario", "parent", "process_parent", "link_only", "extra_links", "template", "error_type", "handler_error",
        "stored_context", "preset_traceparent", "sentinels",
    };

    private static readonly Dictionary<string, string[]> Schema = new(StringComparer.Ordinal)
    {
        ["resolve"] = new[] { "resource", "metric_exporters", "metric_export_interval_ms", "log_level", "prometheus_metrics_port", "prometheus_metrics_host", "exemplar_filter", "http_opt_in_metrics" },
        ["export"] = new[] { "received" },
        ["sampler"] = new[] { "sampled", "attributes" },
        ["propagation"] = new[] { "headers", "traceparent", "tracestate" },
        ["http_server"] = new[] { "server_spans", "server_continues_inbound", "response_statuses", "requests_counted", "handler_child_spans", "scrape", "server_span_error_type", "server_span_attrs", "resource_schema_url" },
        ["grpc_server"] = new[] { "server_spans", "rpcs_counted", "call_ok", "server_span_status", "server_span_name", "client_span_name", "server_span_error_type", "client_span_error_type", "server_span_attrs", "client_span_attrs" },
        ["logging"] = Array.Empty<string>(),
        ["metrics_scrape"] = new[] { "scrape", "scrape_status" },
        ["metrics_listener"] = new[] { "listener_statuses" },
        ["fork"] = new[] { "instance_ids", "instance_ids_distinct" },
        // scope_filter: design SF-D8 of specs/scope-filter (SFT3, 2026-12-10).
        ["scope_filter"] = new[] { "span_names", "child_parent", "injected_parent", "metric_names" },
        // mongo_command: design MG-D8 of specs/mongodb-instrumentation (MT3, 2026-12-10).
        ["mongo_command"] = new[] { "span_names", "spans", "app_span_attribute_keys", "records", "record_count", "metric", "operation_names" },
        // kafka_message / amqp_message: design MQ-D21 of specs/messaging-instrumentation (MX4, 2026-12-12).
        ["kafka_message"] = MqExpectKeys,
        ["amqp_message"] = MqExpectKeys,
    };

    private static readonly Dictionary<string, string[]> InputSchema = new(StringComparer.Ordinal)
    {
        ["sampler"] = new[] { "scenario" },
        ["propagation"] = new[] { "traceparent", "tracestate" }, // task C22 (contract A49)
        ["http_server"] = new[] { "requests", "traceparent", "child_span", "allow_server_error", "response_status" },
        ["grpc_server"] = new[] { "method" },
        ["metrics_listener"] = new[] { "requests", "connect_host" },
        ["logging"] = new[] { "attributes", "in_span" },
        ["scope_filter"] = new[] { "scope", "obtain", "parent", "explicit_context", "subscribe", "library_meter" },
        ["mongo_command"] = new[] { "scenario", "failpoint", "client_timeout_ms", "retry_reads", "metric_target", "parent" },
        ["kafka_message"] = MqInput.Concat(new[] { "duplicate_traceparent", "message_key", "key_option", "oversize", "no_ack", "tombstone" }).ToArray(),
        ["amqp_message"] = MqInput.Concat(new[] { "queue", "exchange", "settlement", "requeue", "missing_queue" }).ToArray(),
    };

    // scope_filter value sets (SF-D8). An expectation outside them, or an unsorted list, could never match the
    // sorted snapshot and would satisfy an xfail silently, so it is a fixture error (same rules in the four runners).
    private static readonly string[] SfSpanNames = { "parity-child", "parity-library", "parity-parent" };
    private static readonly string[] SfChildParent = { "library", "parent", "remote", "root", "other", "not_recorded" };
    private static readonly string[] SfInjected = { "library", "parent", "remote", "root", "other" };
    private static readonly Dictionary<string, string[]> SfInputEnums = new(StringComparer.Ordinal)
    {
        ["obtain"] = new[] { "before_setup", "after_setup" },
        ["parent"] = new[] { "local", "remote", "none" },
    };

    // mongo_command value sets (MG-D8, parity/README.md). Same rules in the four runners: a shape no snapshot can
    // have would fail every run and so satisfy an xfail silently, so it is a fixture error.
    private static readonly string[] MgScenarios =
    {
        "find", "find_one", "find_one_cancelled", "cursor_batches", "insert_many_ordered_duplicate",
        "insert_many_unordered_duplicate", "bulk_write_mixed_ordered_duplicate", "bulk_write_unordered_duplicate_update",
        "insert_many_two_batches", "bulk_names_and_size", "client_bulk_write", "client_bulk_write_errors", "change_stream_resume",
        "count_names", "cleanup_commands", "sensitive_command", "operation_name_table",
    };

    private static readonly HashSet<string> MgSpanFields = new(StringComparer.Ordinal)
    {
        "name", "kind", "scope", "status", "status_description", "server_address", "status_code_consistent",
        "attributes", "event_names", "events", "links", "parent", "duration_s",
    };

    private static readonly HashSet<string> MgEventFields = new(StringComparer.Ordinal) { "name", "attributes" };
    private static readonly HashSet<string> MgRecordFields = new(StringComparer.Ordinal) { "scope", "severity", "body", "attributes", "context" };
    private static readonly HashSet<string> MgMetricFields = new(StringComparer.Ordinal) { "scope", "unit", "count", "series" };
    private static readonly HashSet<string> MgSeriesFields = new(StringComparer.Ordinal) { "attributes", "count", "exemplar", "server_address" };

    private static readonly Dictionary<string, string[]> MgEnums = new(StringComparer.Ordinal)
    {
        ["status"] = new[] { "UNSET", "ERROR", "OK" },
        ["kind"] = new[] { "CLIENT", "INTERNAL", "SERVER", "PRODUCER", "CONSUMER" },
        ["server_address"] = new[] { "configured", "other", "absent" },
    };

    /// <summary>The named references of each field, plus "span:&lt;index&gt;".</summary>
    private static readonly Dictionary<string, string[]> MgRefs = new(StringComparer.Ordinal)
    {
        ["parent"] = new[] { "app", "root", "other" },
        ["links"] = new[] { "app", "other" },
        ["context"] = new[] { "app", "other", "none" },
        ["exemplar"] = new[] { "app", "other", "none" },
    };

    // \z, not $: .NET's $ also matches before a final newline.
    private static readonly Regex MgIndexRe = new(@"^(0|[1-9][0-9]*)\z");
    private static readonly Regex MgSpanRefRe = new(@"^span:(0|[1-9][0-9]*)\z");

    // failCommand data keys the fixture may set (appName is the driver's): integers, flags, the rest any JSON.
    private static readonly string[] MgFailpointInts = { "errorCode", "blockTimeMS" };
    private static readonly string[] MgFailpointFlags = { "closeConnection", "blockConnection", "failInternalCommands" };
    private static readonly string[] MgFailpointOther = { "failCommands", "errorLabels", "writeConcernError", "errorExtraInfo" };

    // kafka_message / amqp_message value sets (MQ-D21, parity/README.md). Same rules in the four runners, for the
    // reason of the mongo_command ones.
    private static readonly Dictionary<string, string[]> MqScenarios = new(StringComparer.Ordinal)
    {
        ["kafka_message"] = new[] { "send_then_process", "send_fire_and_forget", "outbox_relay", "handler_failure", "broker_failure" },
        ["amqp_message"] = new[] { "send_then_process", "outbox_relay", "handler_failure", "broker_failure", "nack", "queue_depth", "closed_channel", "returned_message" },
    };

    private static readonly Dictionary<string, string[]> MqInputEnums = new(StringComparer.Ordinal)
    {
        ["parent"] = new[] { "app", "none" },
        ["process_parent"] = new[] { "none", "consumer" },
        ["handler_error"] = new[] { "exception", "cancelled" },
        ["stored_context"] = new[] { "valid", "missing_traceparent", "malformed_traceparent" },
        ["queue"] = new[] { "named", "anonymous", "temporary" },
        ["exchange"] = new[] { "named", "default" },
        ["settlement"] = new[] { "nack", "reject" },
    };

    private static readonly string[] MqInputBools =
    {
        "link_only", "preset_traceparent", "sentinels", "duplicate_traceparent", "key_option", "oversize", "requeue", "missing_queue",
        "no_ack", "tombstone",
    };

    private static readonly string[] MqInputStrings = { "template", "error_type", "message_key" }; // non-empty

    /// <summary>Keys that mean something only in some scenarios; anywhere else they would be ignored, so they are fixture errors.</summary>
    private static readonly Dictionary<string, string[]> MqScenarioKeys = new(StringComparer.Ordinal)
    {
        ["error_type"] = new[] { "handler_failure" },
        ["handler_error"] = new[] { "handler_failure" },
        ["stored_context"] = new[] { "outbox_relay" },
        ["duplicate_traceparent"] = new[] { "send_then_process" },
        ["oversize"] = new[] { "send_fire_and_forget" },
        ["no_ack"] = new[] { "send_fire_and_forget" },
        ["tombstone"] = new[] { "send_then_process" },
        ["missing_queue"] = new[] { "queue_depth" },
        ["settlement"] = new[] { "nack", "handler_failure" },
    };

    private static readonly HashSet<string> MqSpanFields = new(StringComparer.Ordinal)
    {
        "name", "kind", "scope", "schema_url", "status", "status_description", "server_address", "attributes", "event_names", "links", "parent",
    };

    private static readonly HashSet<string> MqRecordFields = new(StringComparer.Ordinal) { "severity", "body", "attributes", "context" };
    private static readonly HashSet<string> MqMetricFields = new(StringComparer.Ordinal) { "scope", "schema_url", "unit", "count", "series" };
    private static readonly HashSet<string> MqSeriesFields = new(StringComparer.Ordinal) { "attributes", "count", "value", "exemplar", "server_address" };

    private static readonly string[] MqMetrics =
    {
        "messaging.client.operation.duration", "messaging.client.sent.messages", "messaging.client.consumed.messages", "messaging.process.duration",
    };

    private static readonly Dictionary<string, string[]> MqMetricNames = new(StringComparer.Ordinal)
    {
        ["kafka_message"] = MqMetrics,
        ["amqp_message"] = MqMetrics.Append("otelhelper.rabbitmq.queue.messages").ToArray(),
    };

    /// <summary>The named references of each field, plus "span:&lt;index&gt;"; links also "extra:&lt;index&gt;".</summary>
    private static readonly Dictionary<string, string[]> MqRefs = new(StringComparer.Ordinal)
    {
        ["parent"] = new[] { "app", "consumer", "stored", "root", "other" },
        ["links"] = new[] { "app", "consumer", "stored", "other" },
        ["context"] = new[] { "app", "consumer", "other", "none" },
        ["exemplar"] = new[] { "app", "consumer", "other", "none" },
    };

    private static readonly Regex MqExtraRefRe = new(@"^extra:(0|[1-9][0-9]*)\z");

    /// <summary>MQ-D21 broker gates, per kind: the broker address variable, and the one (set in CI) that makes a missing address a failure.</summary>
    internal static readonly Dictionary<string, (string Address, string Require)> BrokerGates = new(StringComparer.Ordinal)
    {
        ["kafka_message"] = ("PARITY_KAFKA_BOOTSTRAP", "PARITY_REQUIRE_KAFKA"),
        ["amqp_message"] = ("PARITY_RABBITMQ_URI", "PARITY_REQUIRE_RABBITMQ"),
    };

    private static readonly HashSet<string> Signals = new(StringComparer.Ordinal) { "traces", "metrics", "logs" };

    private static readonly HashSet<string> RecordFields = new(StringComparer.Ordinal)
    {
        "proto", "tls", "port", "path", "raw_path", "encoding", "headers", "timeout_ms", "absent",
    };

    private static readonly HashSet<string> MatcherKeys = new(StringComparer.Ordinal)
    {
        "prefix", "regex", "absent", "not_contains", "all", "lte", "gte",
    };

    private static readonly HashSet<string> TextOps = new(StringComparer.Ordinal) { "prefix", "regex", "not_contains" };
    private static readonly Regex StatusRe = new("^(pass|xfail:[A-Za-z0-9.-]+|skip:[A-Za-z0-9._-]+)$");
    private static readonly Regex OverrideRe = new(@"^python@sdk>=[\d.]+$");
    private static readonly Regex TaskSkipRe = new(@"^skip:(C\d+[a-z]?)-[A-Za-z0-9._-]+$");

    /// <summary>D-NET15 differences, not waiting for a task (exact statuses).</summary>
    private static readonly HashSet<string> PermanentSkips = new(StringComparer.Ordinal)
    {
        "skip:no-prefork-model",
        "skip:no-detector-variable",
        "skip:no-upstream-rpc-metrics",
        "skip:no-upstream-dotnet-attribute-limit",
        "skip:no-upstream-dotnet-grpc-tls-files",
        "skip:no-upstream-dotnet-http-body-size",
        // scope-filter SF-D8 (SFT3, 2026-12-10): .NET matches case-insensitively; the variable is Python-only.
        "skip:dotnet-case-insensitive",
        "skip:python-only-variable",
        // mongodb-instrumentation MG-D8 (MT3, 2026-12-10): the .NET differences of the MG-D8 table.
        // skip:dotnet-mongo-no-failed-bulk-size is gone (MT9c, 2026-12-11): the owner ruling of 2026-12-11 sets the
        // batch size on a failed bulk too, so mongo.client_bulk_error_batch_size runs.
        "skip:dotnet-mongo-native-span-scope",
        "skip:dotnet-mongo-no-getmore-link",
        "skip:dotnet-mongo-no-insert-batch-size",
        "skip:dotnet-mongo-no-sensitive-code",
    };

    /// <summary>The one documented family: Prometheus exporter differences (D-NET15 "other metrics.scrape_*").</summary>
    private static readonly Regex PromSkipRe = new(@"^skip:no-upstream-dotnet-prom-[a-z0-9-]+$");

    public const string MissingFixtureMessage = "parity/cases.json not found; mount the repo root or set PARITY_CASES";

    private static readonly Lazy<string?> CasesPathLazy = new(ResolveCasesPath);
    private static readonly Lazy<IReadOnlyList<JsonObject>> AllCasesLazy = new(() =>
        CasesPathLazy.Value is { } path ? LoadCases(path) : Array.Empty<JsonObject>());

    /// <summary>The fixture path, or null when none is found (unit-only members never need it).</summary>
    public static string? CasesPath => CasesPathLazy.Value;

    /// <summary>The fixture cases; empty when the fixture is missing (one test then fails, see ParityTests).</summary>
    public static IReadOnlyList<JsonObject> AllCases => AllCasesLazy.Value;

    private static string? ResolveCasesPath()
    {
        var overridePath = Environment.GetEnvironmentVariable("PARITY_CASES");
        if (!string.IsNullOrEmpty(overridePath))
        {
            return File.Exists(overridePath) ? overridePath : null;
        }

        var directory = Path.GetDirectoryName(typeof(ParityHarness).Assembly.Location);
        while (!string.IsNullOrEmpty(directory))
        {
            var candidate = Path.Combine(directory, "parity", "cases.json");
            if (File.Exists(candidate))
            {
                return candidate;
            }

            directory = Path.GetDirectoryName(directory);
        }

        return null;
    }

    public static string TasksPath =>
        Environment.GetEnvironmentVariable("PARITY_TASKS")
        ?? Path.GetFullPath(Path.Combine(Path.GetDirectoryName(CasesPath ?? throw new InvalidOperationException(MissingFixtureMessage))!,
            "..", "specs", "dotnet-otel-helper", "tasks.md"));

    private static IReadOnlyList<JsonObject> LoadCases(string file)
    {
        var root = JsonNode.Parse(File.ReadAllText(file))!.AsObject();
        return root["cases"]!.AsArray().Select(c => c!.AsObject()).ToList();
    }

    /// <summary>The dotnet status (no per-version override exists for .NET).</summary>
    public static string StatusOf(JsonObject c) => (string?)c["status"]?["dotnet"] ?? "";

    public static string IdOf(JsonObject c) => (string?)c["id"] ?? "<no id>";

    /// <summary>Whether a dotnet skip status is acceptable (open task or D-NET15 difference).</summary>
    public static bool IsPermanentSkip(string status) =>
        PermanentSkips.Contains(status) || PromSkipRe.IsMatch(status);

    public static string? TaskOfSkip(string status)
    {
        var m = TaskSkipRe.Match(status);
        return m.Success ? m.Groups[1].Value : null;
    }

    // ── fixture validation ──────────────────────────────────────────────

    public static List<string> ValidateCase(JsonObject c)
    {
        var errs = RequiredKeys.Where(k => !c.ContainsKey(k)).Order(StringComparer.Ordinal)
            .Select(k => $"missing key \"{k}\"").ToList();
        errs.AddRange(c.Select(kv => kv.Key).Where(k => !CaseKeys.Contains(k)).Order(StringComparer.Ordinal)
            .Select(k => $"unknown top-level key \"{k}\""));

        var kind = (string?)c["kind"] ?? "";
        if (!Schema.TryGetValue(kind, out var allowed))
        {
            errs.Add($"unknown kind \"{kind}\"");
            return errs;
        }

        if (c["expect"] is not JsonObject expect)
        {
            errs.Add("expect must be an object");
            return errs;
        }

        foreach (var (key, _) in expect)
        {
            if (!allowed.Contains(key) && !CommonExpect.Contains(key))
            {
                errs.Add($"expect key \"{key}\" is not in the {kind} snapshot schema");
            }
        }

        ValidateInput(c, kind, errs);

        if (expect["warning_count"] is { } wc && !(wc is JsonObject wo && wo.All(kv => IsNumber(kv.Value))))
        {
            errs.Add("warning_count must map substrings to numbers");
        }

        if (expect.ContainsKey("warning") && !IsWarningShape(expect["warning"]))
        {
            errs.Add("warning must be a string or list of strings");
        }

        if (expect.ContainsKey("received"))
        {
            ValidateReceived(expect["received"], errs);
        }

        foreach (var key in new[] { "server_span_attrs", "client_span_attrs" })
        {
            // Not a matcher on the whole object: the runners disagree on its text form.
            if (expect.ContainsKey(key)
                && !(expect[key] is JsonObject { Count: > 0 } attrs && !attrs.Any(kv => MatcherKeys.Contains(kv.Key))))
            {
                errs.Add($"{key} must map attribute names to values or matchers");
            }
        }

        ValidateScopeFilter(c, kind, expect, errs);
        ValidateMongo(c, kind, expect, errs);
        ValidateMessaging(c, kind, expect, errs);
        errs.AddRange(CheckMatchers("expect", expect));
        ValidateStatus(c, errs);
        WalkRegexes(expect, re =>
        {
            try
            {
                _ = new Regex(re);
            }
            catch (ArgumentException ex)
            {
                errs.Add($"regex \"{re}\" does not compile: {ex.Message}");
            }
        });
        return errs;
    }

    /// <summary>
    /// input.response_status as written: an integer literal from 200 to 599 (500.0 and 5e2 are rejected, as in
    /// the Go, Python and Node.js runners), readable as the int the driver reads (D16 parity cases, 2026-11-18).
    /// </summary>
    internal static bool IsResponseStatus(JsonNode? val) =>
        val is JsonValue n && n.GetValueKind() == JsonValueKind.Number
        && Regex.IsMatch(n.ToJsonString(), "^-?[0-9]+$")
        && n.TryGetValue<int>(out var status) && status is >= 200 and <= 599;

    private static void ValidateInput(JsonObject c, string kind, List<string> errs)
    {
        var input = c["input"] as JsonObject ?? new JsonObject();
        foreach (var (key, val) in input)
        {
            if (!InputSchema.TryGetValue(kind, out var fields) || !fields.Contains(key))
            {
                errs.Add($"input key \"{key}\" is not valid for kind {kind}");
            }
            else if (key == "requests" && !(val is JsonArray a && a.All(x => x is JsonValue v && v.TryGetValue<string>(out _))))
            {
                errs.Add("input.requests must be a list of strings");
            }
            else if (key is "method" or "scenario" or "traceparent" or "tracestate" && !(val is JsonValue s && s.TryGetValue<string>(out _)))
            {
                errs.Add($"input.{key} must be a string");
            }
            else if ((key is "child_span" or "allow_server_error" or "in_span") && !(val is JsonValue b && b.TryGetValue<bool>(out _)))
            {
                errs.Add($"input.{key} must be a boolean");
            }
            else if (key == "response_status" && !IsResponseStatus(val))
            {
                errs.Add("input.response_status must be an integer literal from 200 to 599");
            }
            else if (key == "attributes" && !(val is JsonObject attrs && attrs.All(kv => kv.Value is JsonValue v && v.TryGetValue<string>(out _))))
            {
                errs.Add("input.attributes must be an object of strings");
            }
        }

        if (kind == "metrics_listener")
        {
            var requests = input["requests"] as JsonArray;
            var ok = requests is { Count: > 0 } && requests.All(x =>
                x is JsonValue v && v.TryGetValue<string>(out var t) && Regex.IsMatch(t, @"^[A-Z]+ /\S*$"));
            if (!ok)
            {
                errs.Add("metrics_listener needs a non-empty input.requests of \"METHOD /path\" strings");
            }

            if (input["connect_host"] is { } connectHost
                && !(connectHost is JsonValue h && h.TryGetValue<string>(out var hostText) && hostText is "127.0.0.1" or "localhost"))
            {
                errs.Add("input.connect_host must be \"127.0.0.1\" or \"localhost\"");
            }
        }
    }

    private static bool IsStringList(JsonNode? node) =>
        node is JsonArray a && a.All(x => x is JsonValue v && v.GetValueKind() == JsonValueKind.String);

    /// <summary>A list of strings in strictly ascending ordinal order, each in <paramref name="allowed"/> (null: any).</summary>
    private static bool IsSortedStrings(JsonNode? node, string[]? allowed)
    {
        if (!IsStringList(node))
        {
            return false;
        }

        var items = node!.AsArray().Select(x => (string)x!).ToList();
        return items.Zip(items.Skip(1)).All(p => string.CompareOrdinal(p.First, p.Second) < 0)
            && (allowed is null || items.All(allowed.Contains));
    }

    /// <summary>The scope_filter input and expect values, and the code key disabled_tracers in any kind.</summary>
    private static void ValidateScopeFilter(JsonObject c, string kind, JsonObject expect, List<string> errs)
    {
        if (c["code"] is JsonObject code && code.ContainsKey("disabled_tracers") && !IsStringList(code["disabled_tracers"]))
        {
            errs.Add("code.disabled_tracers must be a list of strings");
        }

        if (kind != "scope_filter")
        {
            return;
        }

        var input = c["input"] as JsonObject ?? new JsonObject();
        foreach (var (key, val) in input)
        {
            if (key == "scope" && !(val is JsonValue s && s.GetValueKind() == JsonValueKind.String && (string)s! != ""))
            {
                errs.Add("input.scope must be a non-empty string");
            }
            else if (SfInputEnums.TryGetValue(key, out var allowed)
                && !(val is JsonValue e && e.GetValueKind() == JsonValueKind.String && allowed.Contains((string)e!)))
            {
                errs.Add($"input.{key} must be one of [{string.Join(", ", allowed)}]");
            }
            else if (key is "explicit_context" or "subscribe" or "library_meter"
                && !(val is JsonValue b && b.GetValueKind() is JsonValueKind.True or JsonValueKind.False))
            {
                errs.Add($"input.{key} must be a boolean");
            }
        }

        if (expect.ContainsKey("span_names") && !IsSortedStrings(expect["span_names"], SfSpanNames))
        {
            errs.Add($"expect.span_names must be a sorted list of [{string.Join(", ", SfSpanNames)}]");
        }

        if (expect.ContainsKey("metric_names"))
        {
            if (!IsSortedStrings(expect["metric_names"], null) || expect["metric_names"]!.AsArray().Count == 0)
            {
                errs.Add("expect.metric_names must be a non-empty sorted list of strings");
            }

            if (!(input["library_meter"] is JsonValue lm && lm.GetValueKind() == JsonValueKind.True))
            {
                errs.Add("expect.metric_names needs input.library_meter true");
            }
        }

        foreach (var (key, allowed) in new[] { ("child_parent", SfChildParent), ("injected_parent", SfInjected) })
        {
            if (expect.ContainsKey(key)
                && !(expect[key] is JsonValue v && v.GetValueKind() == JsonValueKind.String && allowed.Contains((string)v!)))
            {
                errs.Add($"expect.{key} must be one of [{string.Join(", ", allowed)}]");
            }
        }
    }

    /// <summary>A JSON integer literal (1.0 and 1e0 are rejected, as in Python) of at least <paramref name="lowest"/>.</summary>
    private static bool IsIntLiteral(JsonNode? node, long lowest) =>
        node is JsonValue n && n.GetValueKind() == JsonValueKind.Number
        && Regex.IsMatch(n.ToJsonString(), "^-?[0-9]+$")
        && n.TryGetValue<long>(out var value) && value >= lowest;

    private static string? StringOf(JsonNode? node) =>
        node is JsonValue v && v.GetValueKind() == JsonValueKind.String ? v.GetValue<string>() : null;

    private static bool IsMatcherObject(JsonNode? node) =>
        node is JsonObject { Count: > 0 } o && o.All(kv => MatcherKeys.Contains(kv.Key));

    private static string FieldList(IEnumerable<string> fields) => $"[{string.Join(", ", fields.Order(StringComparer.Ordinal))}]";

    /// <summary>An object of known fields (not a matcher); each field is checked by <see cref="MgField"/>.</summary>
    private static List<string> MgObject(string path, JsonNode? node, HashSet<string> fields)
    {
        if (node is not JsonObject { Count: > 0 } o || o.Any(kv => MatcherKeys.Contains(kv.Key)))
        {
            return new List<string> { $"{path} must be an object of {FieldList(fields)}" };
        }

        var errs = new List<string>();
        foreach (var (key, value) in o)
        {
            if (!fields.Contains(key))
            {
                errs.Add($"{path}.{key} is not a field ({FieldList(fields)})");
            }
            else
            {
                errs.AddRange(MgField(key, value, $"{path}.{key}"));
            }
        }

        return errs;
    }

    /// <summary>A non-empty object keyed by decimal indexes ("0", "1", ...), each an object of known fields.</summary>
    private static List<string> MgIndexed(string path, JsonNode? node, HashSet<string> fields)
    {
        if (node is not JsonObject { Count: > 0 } o || !o.All(kv => MgIndexRe.IsMatch(kv.Key)))
        {
            return new List<string> { $"{path} must be a non-empty object keyed by decimal indexes" };
        }

        return o.SelectMany(kv => MgObject($"{path}.{kv.Key}", kv.Value, fields)).ToList();
    }

    private static List<string> MgRef(string path, JsonNode? node, string field)
    {
        var text = StringOf(node);
        return text is not null && (MgRefs[field].Contains(text) || MgSpanRefRe.IsMatch(text))
            ? new List<string>()
            : new List<string> { $"{path} must be one of [{string.Join(", ", MgRefs[field])}] or span:<index>" };
    }

    /// <summary>One field of a span, event, record, metric or series.</summary>
    private static List<string> MgField(string key, JsonNode? x, string path)
    {
        var errs = new List<string>();
        if (MgEnums.TryGetValue(key, out var allowed))
        {
            var text = StringOf(x);
            if (text is null || !allowed.Contains(text))
            {
                errs.Add($"{path} must be one of [{string.Join(", ", allowed)}]");
            }
        }
        else if (key is "parent" or "context" or "exemplar")
        {
            errs.AddRange(MgRef(path, x, key));
        }
        else if (key == "links")
        {
            if (x is JsonArray links)
            {
                for (var i = 0; i < links.Count; i++)
                {
                    errs.AddRange(MgRef($"{path}[{i}]", links[i], "links"));
                }
            }
            else
            {
                errs.Add($"{path} must be a list");
            }
        }
        else if (key == "attributes")
        {
            if (!(x is JsonObject { Count: > 0 } attrs && !attrs.Any(kv => MatcherKeys.Contains(kv.Key))))
            {
                errs.Add($"{path} must map attribute names to values or matchers");
            }
        }
        else if (key == "event_names")
        {
            if (!IsStringList(x))
            {
                errs.Add($"{path} must be a list of strings");
            }
        }
        else if (key == "status_code_consistent")
        {
            if (!(x is JsonValue flag && flag.GetValueKind() is JsonValueKind.True or JsonValueKind.False))
            {
                errs.Add($"{path} must be a boolean");
            }
        }
        else if (key == "events")
        {
            errs.AddRange(MgIndexed(path, x, MgEventFields));
        }
        else if (key == "series")
        {
            errs.AddRange(MgIndexed(path, x, MgSeriesFields));
        }
        else if (x is JsonArray || (x is JsonObject && !IsMatcherObject(x)))
        {
            // A leaf field: a JSON scalar or a matcher object (a plain object would be matched key by key and never hold).
            errs.Add($"{path} must be a value or a matcher object");
        }

        return errs;
    }

    /// <summary>The mongo_command input and expect values (design MG-D8; the same rules in the four runners).</summary>
    private static void ValidateMongo(JsonObject c, string kind, JsonObject expect, List<string> errs)
    {
        if (kind != "mongo_command")
        {
            return;
        }

        var input = c["input"] as JsonObject ?? new JsonObject();
        var scenario = StringOf(input["scenario"]);
        if (scenario is null || !MgScenarios.Contains(scenario))
        {
            errs.Add($"input.scenario must be one of [{string.Join(", ", MgScenarios)}]");
        }

        if (input.ContainsKey("failpoint"))
        {
            var failpoint = input["failpoint"] as JsonObject;
            if (failpoint is null || failpoint.Count != 2 || !failpoint.ContainsKey("mode") || !failpoint.ContainsKey("data"))
            {
                errs.Add("input.failpoint must be an object with exactly mode and data");
            }

            var mode = failpoint?["mode"];
            var modeOk = StringOf(mode) == "alwaysOn"
                || (mode is JsonObject { Count: 1 } times && times.ContainsKey("times") && IsIntLiteral(times["times"], 1));
            if (!modeOk)
            {
                errs.Add("input.failpoint.mode must be \"alwaysOn\" or {\"times\": <positive integer>}");
            }

            var data = failpoint?["data"] as JsonObject;
            var commands = data?["failCommands"] as JsonArray;
            if (!(commands is { Count: > 0 } && IsStringList(commands) && commands.All(x => StringOf(x) is { Length: > 0 })))
            {
                errs.Add("input.failpoint.data must be an object with a non-empty failCommands list of strings");
            }

            if (data is not null && data.ContainsKey("appName"))
            {
                errs.Add("input.failpoint.data.appName is set by the driver (the case's client), not by the fixture");
            }
            else if (data is not null)
            {
                foreach (var (dataKey, dataValue) in data.OrderBy(kv => kv.Key, StringComparer.Ordinal))
                {
                    if (MgFailpointInts.Contains(dataKey))
                    {
                        if (!IsIntLiteral(dataValue, 0))
                        {
                            errs.Add($"input.failpoint.data.{dataKey} must be an integer >= 0");
                        }
                    }
                    else if (MgFailpointFlags.Contains(dataKey))
                    {
                        if (!(dataValue is JsonValue dataFlag && dataFlag.GetValueKind() is JsonValueKind.True or JsonValueKind.False))
                        {
                            errs.Add($"input.failpoint.data.{dataKey} must be a boolean");
                        }
                    }
                    else if (!MgFailpointOther.Contains(dataKey))
                    {
                        errs.Add($"input.failpoint.data.{dataKey} is not a failCommand key");
                    }
                }
            }
        }

        if (input.ContainsKey("client_timeout_ms") && !IsIntLiteral(input["client_timeout_ms"], 1))
        {
            errs.Add("input.client_timeout_ms must be a positive integer");
        }

        foreach (var key in new[] { "retry_reads", "metric_target" })
        {
            if (input.ContainsKey(key) && !(input[key] is JsonValue flag && flag.GetValueKind() is JsonValueKind.True or JsonValueKind.False))
            {
                errs.Add($"input.{key} must be a boolean");
            }
        }

        if (input.ContainsKey("parent") && StringOf(input["parent"]) is not ("app" or "none"))
        {
            errs.Add("input.parent must be \"app\" or \"none\"");
        }

        if (expect.ContainsKey("span_names") && !IsStringList(expect["span_names"]))
        {
            errs.Add("expect.span_names must be a list of strings");
        }

        if (expect.ContainsKey("app_span_attribute_keys") && !IsSortedStrings(expect["app_span_attribute_keys"], null))
        {
            errs.Add("expect.app_span_attribute_keys must be a sorted list of strings");
        }

        if (expect.ContainsKey("record_count") && !IsIntLiteral(expect["record_count"], 0))
        {
            errs.Add("expect.record_count must be a non-negative integer");
        }

        if (expect.ContainsKey("operation_names"))
        {
            if (!(expect["operation_names"] is JsonObject { Count: > 0 } names
                && !names.Any(kv => MatcherKeys.Contains(kv.Key)) && names.All(kv => StringOf(kv.Value) is not null)))
            {
                errs.Add("expect.operation_names must be a non-empty object of strings");
            }

            if (scenario != "operation_name_table")
            {
                errs.Add("expect.operation_names needs input.scenario operation_name_table");
            }
        }

        if (expect.ContainsKey("spans"))
        {
            errs.AddRange(MgIndexed("expect.spans", expect["spans"], MgSpanFields));
        }

        if (expect.ContainsKey("records"))
        {
            errs.AddRange(MgIndexed("expect.records", expect["records"], MgRecordFields));
        }

        if (expect.ContainsKey("metric"))
        {
            errs.AddRange(MgObject("expect.metric", expect["metric"], MgMetricFields));
        }
    }

    private static List<string> MqRef(string path, JsonNode? node, string field)
    {
        var text = StringOf(node);
        if (text is not null
            && (MqRefs[field].Contains(text) || MgSpanRefRe.IsMatch(text) || (field == "links" && MqExtraRefRe.IsMatch(text))))
        {
            return new List<string>();
        }

        var extra = field == "links" ? ", extra:<index>" : "";
        return new List<string> { $"{path} must be one of [{string.Join(", ", MqRefs[field])}], span:<index>{extra}" };
    }

    /// <summary>An object of known fields (not a matcher); each field is checked by <see cref="MqField"/>.</summary>
    private static List<string> MqObject(string path, JsonNode? node, HashSet<string> fields)
    {
        if (node is not JsonObject { Count: > 0 } o || o.Any(kv => MatcherKeys.Contains(kv.Key)))
        {
            return new List<string> { $"{path} must be an object of {FieldList(fields)}" };
        }

        var errs = new List<string>();
        foreach (var (key, value) in o)
        {
            if (!fields.Contains(key))
            {
                errs.Add($"{path}.{key} is not a field ({FieldList(fields)})");
            }
            else
            {
                errs.AddRange(MqField(key, value, $"{path}.{key}"));
            }
        }

        return errs;
    }

    /// <summary>A non-empty object keyed by decimal indexes, each an object of known fields.</summary>
    private static List<string> MqIndexed(string path, JsonNode? node, HashSet<string> fields)
    {
        if (node is not JsonObject { Count: > 0 } o || !o.All(kv => MgIndexRe.IsMatch(kv.Key)))
        {
            return new List<string> { $"{path} must be a non-empty object keyed by decimal indexes" };
        }

        return o.SelectMany(kv => MqObject($"{path}.{kv.Key}", kv.Value, fields)).ToList();
    }

    /// <summary>One field of a messaging span, record, metric or series.</summary>
    private static List<string> MqField(string key, JsonNode? x, string path)
    {
        var errs = new List<string>();
        if (MgEnums.TryGetValue(key, out var allowed))
        {
            var text = StringOf(x);
            if (text is null || !allowed.Contains(text))
            {
                errs.Add($"{path} must be one of [{string.Join(", ", allowed)}]");
            }
        }
        else if (key is "parent" or "context" or "exemplar")
        {
            errs.AddRange(MqRef(path, x, key));
        }
        else if (key == "links")
        {
            if (x is JsonArray links)
            {
                for (var i = 0; i < links.Count; i++)
                {
                    errs.AddRange(MqRef($"{path}[{i}]", links[i], "links"));
                }
            }
            else
            {
                errs.Add($"{path} must be a list");
            }
        }
        else if (key == "attributes")
        {
            if (!(x is JsonObject { Count: > 0 } attrs && !attrs.Any(kv => MatcherKeys.Contains(kv.Key))))
            {
                errs.Add($"{path} must map attribute names to values or matchers");
            }
        }
        else if (key == "event_names")
        {
            if (!IsStringList(x))
            {
                errs.Add($"{path} must be a list of strings");
            }
        }
        else if (key == "series")
        {
            errs.AddRange(MqIndexed(path, x, MqSeriesFields));
        }
        else if (x is JsonArray || (x is JsonObject && !IsMatcherObject(x)))
        {
            // A leaf field: a JSON scalar or a matcher object (a plain object would be matched key by key and never hold).
            errs.Add($"{path} must be a value or a matcher object");
        }

        return errs;
    }

    /// <summary>The kafka_message / amqp_message input and expect values (design MQ-D21; the same rules in the four runners).</summary>
    private static void ValidateMessaging(JsonObject c, string kind, JsonObject expect, List<string> errs)
    {
        if (!MqScenarios.TryGetValue(kind, out var scenarios))
        {
            return;
        }

        var input = c["input"] as JsonObject ?? new JsonObject();
        var scenario = StringOf(input["scenario"]);
        if (scenario is null || !scenarios.Contains(scenario))
        {
            errs.Add($"input.scenario must be one of [{string.Join(", ", scenarios)}]");
        }

        foreach (var (key, val) in input.OrderBy(kv => kv.Key, StringComparer.Ordinal))
        {
            if (MqInputEnums.TryGetValue(key, out var allowed))
            {
                var text = StringOf(val);
                if (text is null || !allowed.Contains(text))
                {
                    errs.Add($"input.{key} must be one of [{string.Join(", ", allowed)}]");
                }
            }
            else if (MqInputBools.Contains(key))
            {
                if (!(val is JsonValue flag && flag.GetValueKind() is JsonValueKind.True or JsonValueKind.False))
                {
                    errs.Add($"input.{key} must be a boolean");
                }
            }
            else if (MqInputStrings.Contains(key))
            {
                if (StringOf(val) is not { Length: > 0 })
                {
                    errs.Add($"input.{key} must be a non-empty string");
                }
            }
            else if (key == "extra_links" && !IsIntLiteral(val, 0))
            {
                errs.Add("input.extra_links must be a non-negative integer");
            }

            if (MqScenarioKeys.TryGetValue(key, out var only) && (scenario is null || !only.Contains(scenario)))
            {
                errs.Add($"input.{key} needs input.scenario in [{string.Join(", ", only)}]");
            }
        }

        if (input.ContainsKey("requeue") && !input.ContainsKey("settlement"))
        {
            errs.Add("input.requeue needs input.settlement");
        }

        if (expect.ContainsKey("span_names") && !IsStringList(expect["span_names"]))
        {
            errs.Add("expect.span_names must be a list of strings");
        }

        if (expect.ContainsKey("record_count") && !IsIntLiteral(expect["record_count"], 0))
        {
            errs.Add("expect.record_count must be a non-negative integer");
        }

        if (expect.ContainsKey("spans"))
        {
            errs.AddRange(MqIndexed("expect.spans", expect["spans"], MqSpanFields));
        }

        if (expect.ContainsKey("records"))
        {
            errs.AddRange(MqIndexed("expect.records", expect["records"], MqRecordFields));
        }

        if (expect.ContainsKey("metrics"))
        {
            var names = MqMetricNames[kind];
            if (expect["metrics"] is JsonObject { Count: > 0 } metrics && metrics.All(kv => names.Contains(kv.Key)))
            {
                foreach (var (name, metric) in metrics)
                {
                    errs.AddRange(MqObject($"expect.metrics.{name}", metric, MqMetricFields));
                }
            }
            else
            {
                errs.Add($"expect.metrics must be a non-empty object keyed by [{string.Join(", ", names)}]");
            }
        }

        if (expect.ContainsKey("message_headers"))
        {
            // Sorted, repeats kept: a header sent twice is listed twice.
            var headers = expect["message_headers"];
            var sorted = IsStringList(headers);
            if (sorted)
            {
                var items = headers!.AsArray().Select(x => (string)x!).ToList();
                sorted = items.Zip(items.Skip(1)).All(p => string.CompareOrdinal(p.First, p.Second) <= 0);
            }

            if (!sorted)
            {
                errs.Add("expect.message_headers must be a sorted list of strings (repeats kept)");
            }
        }

        if (expect.ContainsKey("handler_baggage")
            && (expect["handler_baggage"] is JsonArray || (expect["handler_baggage"] is JsonObject && !IsMatcherObject(expect["handler_baggage"]))))
        {
            errs.Add("expect.handler_baggage must be a value or a matcher object");
        }

        if (expect.ContainsKey("dump") && !IsMatcherObject(expect["dump"]))
        {
            errs.Add("expect.dump must be a matcher object");
        }
    }

    private static bool IsWarningShape(JsonNode? warning) => warning switch
    {
        JsonValue v => v.TryGetValue<string>(out _),
        JsonArray a => a.All(x => x is JsonValue v2 && v2.TryGetValue<string>(out _)),
        _ => false,
    };

    private static void ValidateReceived(JsonNode? received, List<string> errs)
    {
        if (received is not JsonObject recv)
        {
            errs.Add("expect.received must be an object");
            return;
        }

        foreach (var (signal, want) in recv)
        {
            if (!Signals.Contains(signal))
            {
                errs.Add($"received signal \"{signal}\" unknown");
            }

            if (want is not JsonObject wantObj)
            {
                errs.Add($"received.{signal} must be an object");
                continue;
            }

            foreach (var (field, _) in wantObj)
            {
                if (!RecordFields.Contains(field))
                {
                    errs.Add($"received.{signal} field \"{field}\" unknown");
                }
            }
        }
    }

    private static void ValidateStatus(JsonObject c, List<string> errs)
    {
        var status = c["status"] as JsonObject ?? new JsonObject();
        foreach (var lang in Languages)
        {
            if (!StatusRe.IsMatch((string?)status[lang] ?? ""))
            {
                errs.Add($"status.{lang} invalid");
            }
        }

        foreach (var (key, val) in status)
        {
            if (!Languages.Contains(key)
                && !(OverrideRe.IsMatch(key) && val is JsonValue v && v.TryGetValue<string>(out var text) && StatusRe.IsMatch(text)))
            {
                errs.Add($"status override \"{key}\": {val} invalid");
            }
        }
    }

    /// <summary>Objects that contain a matcher op may contain only matcher ops.</summary>
    private static List<string> CheckMatchers(string path, JsonNode? value)
    {
        var errs = new List<string>();
        switch (value)
        {
            case JsonObject o when o.Any(kv => MatcherKeys.Contains(kv.Key)):
                foreach (var (key, _) in o)
                {
                    if (!MatcherKeys.Contains(key))
                    {
                        errs.Add($"{path}: \"{key}\" is not a matcher op");
                    }
                }

                if (o.ContainsKey("all"))
                {
                    if (o["all"] is not JsonArray all)
                    {
                        errs.Add($"{path}.all must be a list");
                    }
                    else
                    {
                        for (var i = 0; i < all.Count; i++)
                        {
                            errs.AddRange(CheckMatchers($"{path}.all[{i}]", all[i]));
                        }
                    }
                }

                foreach (var op in new[] { "lte", "gte" })
                {
                    if (o.ContainsKey(op) && !IsNumber(o[op]))
                    {
                        errs.Add($"{path}.{op} must be a number");
                    }
                }

                break;
            case JsonObject o:
                foreach (var (key, x) in o)
                {
                    errs.AddRange(CheckMatchers($"{path}.{key}", x));
                }

                break;
            case JsonArray a:
                for (var i = 0; i < a.Count; i++)
                {
                    errs.AddRange(CheckMatchers($"{path}[{i}]", a[i]));
                }

                break;
        }

        return errs;
    }

    private static void WalkRegexes(JsonNode? value, Action<string> onRegex)
    {
        switch (value)
        {
            case JsonObject o:
                foreach (var (key, x) in o)
                {
                    if (key == "regex" && x is JsonValue v && v.TryGetValue<string>(out var re))
                    {
                        onRegex(re);
                    }
                    else
                    {
                        WalkRegexes(x, onRegex);
                    }
                }

                break;
            case JsonArray a:
                foreach (var x in a)
                {
                    WalkRegexes(x, onRegex);
                }

                break;
        }
    }

    private static bool IsNumber(JsonNode? node) =>
        node is JsonValue v && v.GetValueKind() == JsonValueKind.Number;

    private static bool IsString(JsonNode? node) =>
        node is JsonValue v && v.GetValueKind() == JsonValueKind.String;

    private static string Repr(JsonNode? value, bool present) =>
        !present ? "<absent>" : value?.ToJsonString() ?? "null";

    private static double AsDouble(JsonNode? node) => node!.GetValue<double>();

    private static bool DeepEquals(JsonNode? a, JsonNode? b)
    {
        if (a is null || b is null)
        {
            return a is null && b is null;
        }

        if (IsNumber(a) && IsNumber(b))
        {
            return AsDouble(a).Equals(AsDouble(b));
        }

        // Numbers compare as floats at any depth (1 equals 1.0), so no raw-text DeepEquals.
        return (a, b) switch
        {
            (JsonObject oa, JsonObject ob) => oa.Count == ob.Count
                && oa.All(kv => ob.ContainsKey(kv.Key) && DeepEquals(kv.Value, ob[kv.Key])),
            (JsonArray xa, JsonArray xb) => xa.Count == xb.Count && xa.Zip(xb).All(p => DeepEquals(p.First, p.Second)),
            (JsonValue va, JsonValue vb) => va.GetValueKind() == vb.GetValueKind() && JsonNode.DeepEquals(va, vb),
            _ => false,
        };
    }

    // ── matching (mirrors harness.cjs) ──────────────────────────────────

    public static List<string> MatchValue(string path, JsonNode? want, JsonNode? got, bool present)
    {
        if (want is not JsonObject wantObj)
        {
            if (!present)
            {
                return new List<string> { $"{path}: want {Repr(want, true)}, got <absent>" };
            }

            return DeepEquals(want, got) ? new List<string>() : new List<string> { $"{path}: want {Repr(want, true)}, got {Repr(got, true)}" };
        }

        if (!wantObj.Any(kv => MatcherKeys.Contains(kv.Key)))
        {
            var gotObj = got as JsonObject ?? new JsonObject();
            return wantObj.OrderBy(kv => kv.Key, StringComparer.Ordinal)
                .SelectMany(kv => MatchValue($"{path}.{kv.Key}", kv.Value, gotObj[kv.Key], gotObj.ContainsKey(kv.Key))).ToList();
        }

        var mismatches = new List<string>();
        var text = IsString(got) ? got!.GetValue<string>() : "";
        foreach (var (op, arg) in wantObj.OrderBy(kv => kv.Key, StringComparer.Ordinal))
        {
            if (TextOps.Contains(op) && present && !IsString(got))
            {
                mismatches.Add($"{path}: {op} applies to strings, got {Repr(got, present)}");
            }
            else if (op == "absent")
            {
                var wantAbsent = arg!.GetValue<bool>();
                if (wantAbsent && present)
                {
                    mismatches.Add($"{path}: want absent, got {Repr(got, present)}");
                }

                if (!wantAbsent && !present)
                {
                    mismatches.Add($"{path}: want present");
                }
            }
            else if (op == "prefix")
            {
                var prefix = arg!.GetValue<string>();
                if (!present || !text.StartsWith(prefix, StringComparison.Ordinal))
                {
                    mismatches.Add($"{path}: want prefix {Repr(arg, true)}, got {Repr(got, present)}");
                }
            }
            else if (op == "regex")
            {
                var pattern = arg!.GetValue<string>();
                Regex regex;
                try
                {
                    regex = new Regex(pattern);
                }
                catch (ArgumentException ex)
                {
                    mismatches.Add($"{path}: bad regex {Repr(arg, true)}: {ex.Message}");
                    continue;
                }

                if (!present || !regex.IsMatch(text))
                {
                    mismatches.Add($"{path}: want /{pattern}/, got {Truncate(text, 300)}");
                }
            }
            else if (op == "not_contains")
            {
                var needle = arg!.GetValue<string>();
                if (present && text.Contains(needle, StringComparison.Ordinal))
                {
                    mismatches.Add($"{path}: must not contain {Repr(arg, true)}");
                }
            }
            else if (op is "lte" or "gte")
            {
                var bound = AsDouble(arg);
                if (!present || !IsNumber(got) || (op == "lte" && AsDouble(got) > bound) || (op == "gte" && AsDouble(got) < bound))
                {
                    mismatches.Add($"{path}: want {op} {bound}, got {Repr(got, present)}");
                }
            }
            else if (op == "all")
            {
                foreach (var sub in arg!.AsArray())
                {
                    mismatches.AddRange(MatchValue(path, sub, got, present));
                }
            }
        }

        return mismatches;
    }

    private static string Truncate(string text, int length) => text.Length <= length ? text : text[..length];

    private static List<string> MatchReceived(JsonObject want, JsonNode? received)
    {
        var recv = received as JsonObject ?? new JsonObject();
        var mismatches = new List<string>();
        foreach (var (signal, wantNode) in want.OrderBy(kv => kv.Key, StringComparer.Ordinal))
        {
            var w = wantNode!.AsObject();
            var records = recv[signal] as JsonArray ?? new JsonArray();
            if (w.ContainsKey("absent") && w["absent"]!.GetValue<bool>())
            {
                if (records.Count > 0)
                {
                    mismatches.Add($"received.{signal}: want none, got {records.ToJsonString()}");
                }

                continue;
            }

            if (records.Count == 0)
            {
                mismatches.Add($"received.{signal}: nothing received (all: {recv.ToJsonString()})");
                continue;
            }

            for (var i = 0; i < records.Count; i++)
            {
                var rec = records[i]!.AsObject();
                foreach (var (field, wantField) in w.OrderBy(kv => kv.Key, StringComparer.Ordinal))
                {
                    mismatches.AddRange(MatchValue($"received.{signal}[{i}].{field}", wantField, rec[field], rec.ContainsKey(field)));
                }
            }
        }

        return mismatches;
    }

    /// <summary>Behavior mismatches of a snapshot against a case's expect.</summary>
    public static List<string> MatchExpect(JsonObject expect, JsonObject snap)
    {
        var mismatches = new List<string>();
        if (!expect.ContainsKey("error") && snap.ContainsKey("error"))
        {
            mismatches.Add($"unexpected error: {(string?)snap["error"]}");
        }

        foreach (var (key, want) in expect.OrderBy(kv => kv.Key, StringComparer.Ordinal))
        {
            switch (key)
            {
                case "error":
                    if (want is JsonValue errorValue && errorValue.TryGetValue<string>(out var substring))
                    {
                        var error = (string?)snap["error"];
                        if (!snap.ContainsKey("error") || error is null || !error.Contains(substring, StringComparison.Ordinal))
                        {
                            mismatches.Add($"error: want substring \"{substring}\", got {Repr(snap["error"], snap.ContainsKey("error"))}");
                        }
                    }
                    else
                    {
                        mismatches.AddRange(MatchValue("error", want, snap["error"], snap.ContainsKey("error")));
                    }

                    break;
                case "warning":
                    var log = (string?)snap["log"] ?? "";
                    foreach (var sub in WarningSubstrings(want))
                    {
                        if (!log.Contains(sub, StringComparison.Ordinal))
                        {
                            mismatches.Add($"warning: no diagnostic contains \"{sub}\" (log: {Truncate(log, 300)})");
                        }
                    }

                    break;
                case "warning_count":
                    var lines = ((string?)snap["diagnostics"] ?? "").Split('\n');
                    foreach (var (sub, n) in want!.AsObject().OrderBy(kv => kv.Key, StringComparer.Ordinal))
                    {
                        var count = lines.Count(line => line.Contains(sub, StringComparison.Ordinal));
                        if (count != AsDouble(n))
                        {
                            mismatches.Add($"warning_count[\"{sub}\"]: want {AsDouble(n)}, got {count}");
                        }
                    }

                    break;
                case "received":
                    mismatches.AddRange(MatchReceived(want!.AsObject(), snap["received"]));
                    break;
                default:
                    mismatches.AddRange(MatchValue(key, want, snap[key], snap.ContainsKey(key)));
                    break;
            }
        }

        return mismatches;
    }

    private static IEnumerable<string> WarningSubstrings(JsonNode? want) =>
        want is JsonArray a ? a.Select(x => x!.GetValue<string>()) : new[] { want!.GetValue<string>() };

    /// <summary>Verdict of one case under its status (strict xfail, the Node rules).</summary>
    public static (ParityVerdict Verdict, string Reason) Evaluate(JsonObject c, ParityResult result) =>
        Evaluate(c, result, !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PARITY_REQUIRE_FAKEOTLP")));

    public static (ParityVerdict Verdict, string Reason) Evaluate(JsonObject c, ParityResult result, bool requireReceiver,
        bool? requireMongo = null, bool? requireBroker = null)
    {
        var errs = ValidateCase(c);
        if (errs.Count > 0)
        {
            return (ParityVerdict.Failed, $"fixture error (fails regardless of status): {string.Join("; ", errs)}");
        }

        if (result.Crash is not null)
        {
            return (ParityVerdict.Failed, result.Crash);
        }

        if (result.Needs is not null)
        {
            if (requireReceiver)
            {
                return (ParityVerdict.Failed, $"PARITY_REQUIRE_FAKEOTLP is set but {result.Needs} is not: export cases must run");
            }

            return (ParityVerdict.NeedsReceiver, $"case needs the fake OTLP receiver ({result.Needs} unset; see testing/README.md)");
        }

        if (result.NeedsMongo is not null)
        {
            // MG-D8 gate: without the URI a mongo_command case is not run; PARITY_REQUIRE_MONGO (CI) makes that a failure.
            if (requireMongo ?? !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PARITY_REQUIRE_MONGO")))
            {
                return (ParityVerdict.Failed, $"PARITY_REQUIRE_MONGO is set but {result.NeedsMongo} is not: mongo_command cases must run");
            }

            return (ParityVerdict.NeedsMongo, $"case needs a MongoDB replica set ({result.NeedsMongo} unset; see parity/README.md)");
        }

        if (result.NeedsBroker is not null)
        {
            // MQ-D21 gate: without its broker address a messaging case is not run; the require variable (CI) makes that a failure.
            var (address, require) = BrokerGates[result.NeedsBroker];
            if (requireBroker ?? !string.IsNullOrEmpty(Environment.GetEnvironmentVariable(require)))
            {
                return (ParityVerdict.Failed, $"{require} is set but {address} is not: {result.NeedsBroker} cases must run");
            }

            return (ParityVerdict.NeedsBroker, $"case needs a broker ({address} unset; see parity/README.md)");
        }

        var snap = result.Snapshot!;
        if (snap.ContainsKey("adapter_error"))
        {
            return (ParityVerdict.Failed, $"adapter error (fails regardless of status): {(string?)snap["adapter_error"]}");
        }

        if (snap.ContainsKey("driver_crash"))
        {
            return (ParityVerdict.Failed, $"driver crashed: {(string?)snap["driver_crash"]}");
        }

        var mismatches = MatchExpect(c["expect"]!.AsObject(), snap);
        var status = StatusOf(c);
        if (status.StartsWith("xfail:", StringComparison.Ordinal))
        {
            if (mismatches.Count == 0)
            {
                return (ParityVerdict.Failed, $"unexpected pass: {IdOf(c)} is {status}; flip it to pass");
            }

            return (ParityVerdict.ExpectedFailure, string.Join("; ", mismatches));
        }

        if (mismatches.Count > 0)
        {
            return (ParityVerdict.Failed, $"parity case {IdOf(c)} failed:\n  {string.Join("\n  ", mismatches)}");
        }

        return (ParityVerdict.Pass, "");
    }

    // ── receiver and environment ────────────────────────────────────────

    private static readonly Dictionary<string, string> PlaceholderEnv = new(StringComparer.Ordinal)
    {
        ["{receiver_ipv6}"] = "FAKEOTLP_HOST_IPV6",
        ["{receiver_tls}"] = "FAKEOTLP_HOST_TLS",
    };

    /// <summary>Placeholder values, specific placeholders first; null without a receiver.</summary>
    public static (string Placeholder, string Value)[]? Receiver()
    {
        var host = Environment.GetEnvironmentVariable("FAKEOTLP_HOST");
        if (string.IsNullOrEmpty(host))
        {
            return null;
        }

        return new[]
        {
            ("{receiver_ipv6}", Environment.GetEnvironmentVariable("FAKEOTLP_HOST_IPV6") ?? ""),
            ("{receiver_tls}", Environment.GetEnvironmentVariable("FAKEOTLP_HOST_TLS") ?? ""),
            ("{receiver_ca}", Environment.GetEnvironmentVariable("FAKEOTLP_CA") ?? ""),
            ("{receiver}", host),
        };
    }

    private sealed class NeedsReceiverException : Exception
    {
        public NeedsReceiverException(string what) : base(what)
        {
        }
    }

    public static string Expand(string value, (string Placeholder, string Value)[]? receiver)
    {
        if (!value.Contains("{receiver", StringComparison.Ordinal))
        {
            return value;
        }

        if (receiver is null)
        {
            throw new NeedsReceiverException("FAKEOTLP_HOST");
        }

        foreach (var (placeholder, variable) in PlaceholderEnv)
        {
            if (value.Contains(placeholder, StringComparison.Ordinal)
                && receiver.First(r => r.Placeholder == placeholder).Value.Length == 0)
            {
                throw new NeedsReceiverException(variable);
            }
        }

        foreach (var (placeholder, real) in receiver)
        {
            value = value.Replace(placeholder, real, StringComparison.Ordinal);
        }

        return value;
    }

    private static JsonNode? ExpandNode(JsonNode? value, (string Placeholder, string Value)[]? receiver) => value switch
    {
        JsonValue v when v.TryGetValue<string>(out var text) => JsonValue.Create(Expand(text, receiver)),
        JsonArray a => new JsonArray(a.Select(x => ExpandNode(x, receiver)).ToArray()),
        JsonObject o => ExpandObject(o, receiver),
        null => null,
        _ => value.DeepClone(),
    };

    private static JsonObject ExpandObject(JsonObject o, (string Placeholder, string Value)[]? receiver)
    {
        var copy = new JsonObject();
        foreach (var (key, x) in o)
        {
            copy[key] = ExpandNode(x, receiver);
        }

        return copy;
    }

    private static async Task<string> DestIpsAsync((string Placeholder, string Value)[] receiver)
    {
        var ips = new SortedSet<string>(StringComparer.Ordinal);
        foreach (var key in new[] { "{receiver}", "{receiver_tls}", "{receiver_ipv6}" })
        {
            var host = receiver.First(r => r.Placeholder == key).Value.Trim('[', ']');
            if (host.Length == 0)
            {
                continue;
            }

            foreach (var address in await Dns.GetHostAddressesAsync(host))
            {
                ips.Add(address.ToString());
            }
        }

        return string.Join(",", ips);
    }

    // ── child execution ─────────────────────────────────────────────────

    /// <summary>Child kill timeout; the driver gives export cases 75 s to shut down.</summary>
    private const int ChildTimeoutMs = 120_000;

    private static string DriverPath =>
        Path.Combine(Path.GetDirectoryName(typeof(ParityHarness).Assembly.Location)!, "StaffOps.OtelHelper.ParityDriver.dll");

    /// <summary>Runs one case in a child process; never throws for case outcomes.</summary>
    public static async Task<ParityResult> RunCaseAsync(JsonObject c)
    {
        // MG-D8: the URI reaches the driver through the environment (PARITY_* is not reset).
        if ((string?)c["kind"] == "mongo_command" && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PARITY_MONGO_URI")))
        {
            return ParityResult.MongoUnavailable("PARITY_MONGO_URI");
        }

        // MQ-D21: the same rule for the messaging kinds' broker addresses.
        if ((string?)c["kind"] is { } brokerKind && BrokerGates.TryGetValue(brokerKind, out var gate)
            && string.IsNullOrEmpty(Environment.GetEnvironmentVariable(gate.Address)))
        {
            return ParityResult.BrokerUnavailable(brokerKind);
        }

        var tmp = Directory.CreateTempSubdirectory("parity-");
        try
        {
            var receiver = Receiver();
            JsonObject prepared;
            Dictionary<string, string> environment;
            try
            {
                environment = await ChildEnvironmentAsync(c, receiver);
                prepared = c.DeepClone().AsObject();
                prepared["code"] = ExpandObject(c["code"]!.AsObject(), receiver);
            }
            catch (NeedsReceiverException ex)
            {
                return ParityResult.NeedsReceiver(ex.Message);
            }

            var caseFile = Path.Combine(tmp.FullName, "case.json");
            await File.WriteAllTextAsync(caseFile, prepared.ToJsonString());
            return await SpawnDriverAsync(caseFile, environment);
        }
        catch (Exception ex)
        {
            return ParityResult.Crashed($"harness error: {ex}");
        }
        finally
        {
            tmp.Delete(recursive: true);
        }
    }

    /// <summary>
    /// Variables the reset removes from the parent environment: OTEL_*, SERVICE_NAME and
    /// ENVIRONMENT, also with the DOTNET_ / ASPNETCORE_ prefixes the .NET host maps into
    /// IConfiguration (OTel .NET reads settings from IConfiguration), and Logging__*.
    /// </summary>
    private static readonly Regex ResetVariableRe = new(
        "^((DOTNET_|ASPNETCORE_)?(OTEL_|SERVICE_NAME$|ENVIRONMENT$)|LOGGING__)", RegexOptions.IgnoreCase);

    /// <summary>The child environment: the parent's minus the reset set, the port default, then the case env.</summary>
    public static Dictionary<string, string> BaseChildEnvironment(IEnumerable<KeyValuePair<string, string>> parent,
        JsonObject caseEnv, (string Placeholder, string Value)[]? receiver)
    {
        var environment = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var (key, value) in parent)
        {
            if (!ResetVariableRe.IsMatch(key))
            {
                environment[key] = value;
            }
        }

        // Never bind :9464 in tests; cases may override.
        environment["OTEL_HELPER_METRICS_PORT"] = "0";
        foreach (var (key, value) in caseEnv)
        {
            environment[key] = Expand(value!.GetValue<string>(), receiver);
        }

        return environment;
    }

    private static async Task<Dictionary<string, string>> ChildEnvironmentAsync(JsonObject c, (string Placeholder, string Value)[]? receiver)
    {
        var parent = Environment.GetEnvironmentVariables().Cast<System.Collections.DictionaryEntry>()
            .Select(e => new KeyValuePair<string, string>((string)e.Key, (string?)e.Value ?? ""));
        var environment = BaseChildEnvironment(parent, c["env"]!.AsObject(), receiver);

        if ((string?)c["kind"] == "export")
        {
            if (receiver is null)
            {
                throw new NeedsReceiverException("FAKEOTLP_HOST");
            }

            environment["FAKEOTLP_DEST_IPS"] = await DestIpsAsync(receiver);
        }

        return environment;
    }

    private static Task<ParityResult> SpawnDriverAsync(string caseFile, Dictionary<string, string> environment)
    {
        var dotnetHost = Environment.GetEnvironmentVariable("DOTNET_HOST_PATH");
        return SpawnAsync(string.IsNullOrEmpty(dotnetHost) ? "dotnet" : dotnetHost, new[] { DriverPath, caseFile }, environment, ChildTimeoutMs);
    }

    /// <summary>Runs a child and turns its output into a result (injectable for the harness tests).</summary>
    internal static async Task<ParityResult> SpawnAsync(string file, IEnumerable<string> arguments,
        IReadOnlyDictionary<string, string> environment, int timeoutMs)
    {
        var startInfo = new ProcessStartInfo(file)
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
        };
        foreach (var argument in arguments)
        {
            startInfo.ArgumentList.Add(argument);
        }

        startInfo.Environment.Clear();
        foreach (var (key, value) in environment)
        {
            startInfo.Environment[key] = value;
        }

        using var process = Process.Start(startInfo) ?? throw new InvalidOperationException("driver failed to start");
        var stdout = process.StandardOutput.ReadToEndAsync();
        var stderr = process.StandardError.ReadToEndAsync();
        using var timeout = new CancellationTokenSource(timeoutMs);
        try
        {
            await process.WaitForExitAsync(timeout.Token);
        }
        catch (OperationCanceledException)
        {
            process.Kill(entireProcessTree: true);
            await process.WaitForExitAsync();
            return ParityResult.Crashed($"driver killed after {timeoutMs} ms:\n{Tail(await stderr)}");
        }

        var output = await stdout;
        var errorOutput = await stderr;
        if (process.ExitCode != 0)
        {
            // The driver always exits 0 (coverage); any other code is a crash, even with a parsable stdout.
            return ParityResult.Crashed($"driver exited with rc={process.ExitCode}; stderr:\n{Tail(errorOutput)}");
        }

        JsonObject snap;
        try
        {
            snap = JsonNode.Parse(output)!.AsObject();
        }
        catch (Exception ex) when (ex is JsonException or InvalidOperationException)
        {
            return ParityResult.Crashed($"driver stdout is not one JSON snapshot ({ex.Message}); rc={process.ExitCode}; stdout: {Tail(output)}; stderr:\n{Tail(errorOutput)}");
        }

        var diagnostics = (string?)snap["diagnostics"] ?? "";
        snap["console"] = errorOutput;
        snap["log"] = string.Join("\n", new[] { diagnostics, errorOutput }.Where(s => s.Length > 0));
        return new ParityResult(snap);
    }

    private static string Tail(string text) => text.Length <= 3000 ? text : text[^3000..];
}

/// <summary>Runs the cases once for the whole class (non-export first; export cases one by one).</summary>
internal static class ParityRun
{
    private static readonly Lazy<IReadOnlyDictionary<string, ParityResult>> AllResults = new(RunAll, LazyThreadSafetyMode.ExecutionAndPublication);

    private static readonly string? Only = Environment.GetEnvironmentVariable("PARITY_ONLY");

    public static IReadOnlyList<JsonObject> SelectedCases => ParityHarness.AllCases
        .Where(c => string.IsNullOrEmpty(Only) || Only.Split(',', StringSplitOptions.TrimEntries).Contains(ParityHarness.IdOf(c)))
        .ToList();

    public static IReadOnlyList<JsonObject> RunnableCases => SelectedCases
        .Where(c => !ParityHarness.StatusOf(c).StartsWith("skip:", StringComparison.Ordinal))
        .ToList();

    public static ParityResult Result(string id) => AllResults.Value[id];

    /// <summary>Whether a case binds a fixed listener port (never run those concurrently).</summary>
    internal static bool BindsFixedPort(JsonObject c)
    {
        var env = c["env"] as JsonObject ?? new JsonObject();
        var code = c["code"] as JsonObject ?? new JsonObject();
        var helperPort = env.TryGetPropertyValue("OTEL_HELPER_METRICS_PORT", out var h) ? (string?)h : null;
        var standardPort = env.TryGetPropertyValue("OTEL_EXPORTER_PROMETHEUS_PORT", out var p) ? (string?)p : null;
        var codePort = code.TryGetPropertyValue("prometheus_metrics_port", out var q) && q is JsonValue v && v.TryGetValue<int>(out var n) ? n : 0;
        return (!string.IsNullOrEmpty(helperPort) && helperPort != "0") || !string.IsNullOrEmpty(standardPort) || codePort > 0;
    }

    private static IReadOnlyDictionary<string, ParityResult> RunAll()
    {
        var results = new System.Collections.Concurrent.ConcurrentDictionary<string, ParityResult>(StringComparer.Ordinal);
        var cases = RunnableCases;
        // One at a time: export cases share the receiver's log, mongo_command cases the server's single failCommand
        // failpoint (MG-D8), the messaging cases the broker's fixed topics and queues (MQ-D21), and fixed-port cases
        // their port.
        var parallel = cases.Where(c => (string?)c["kind"] is not ("export" or "mongo_command" or "kafka_message" or "amqp_message")
            && !BindsFixedPort(c)).ToList();
        var serial = cases.Except(parallel).OrderBy(c => (string?)c["kind"] == "export" ? 1 : 0).ToList();

        var options = new ParallelOptions { MaxDegreeOfParallelism = Math.Max(1, Math.Min(8, Environment.ProcessorCount * 2)) };
        Parallel.ForEachAsync(parallel, options, async (c, _) =>
        {
            results[ParityHarness.IdOf(c)] = await ParityHarness.RunCaseAsync(c);
        }).GetAwaiter().GetResult();

        foreach (var c in serial)
        {
            // Off the test thread's synchronization context.
            results[ParityHarness.IdOf(c)] = Task.Run(() => ParityHarness.RunCaseAsync(c)).GetAwaiter().GetResult();
        }

        var dictionary = results.ToDictionary(kv => kv.Key, kv => kv.Value, StringComparer.Ordinal);
        WriteResultsFile(dictionary);
        return dictionary;
    }

    /// <summary>PARITY_RESULTS=path writes every outcome as JSON, for recording statuses.</summary>
    private static void WriteResultsFile(IReadOnlyDictionary<string, ParityResult> results)
    {
        var path = Environment.GetEnvironmentVariable("PARITY_RESULTS");
        if (string.IsNullOrEmpty(path))
        {
            return;
        }

        var outcomes = new JsonObject();
        foreach (var c in ParityHarness.AllCases)
        {
            var id = ParityHarness.IdOf(c);
            if (!results.TryGetValue(id, out var result))
            {
                continue;
            }

            var (verdict, reason) = ParityHarness.Evaluate(c, result);
            var outcome = new JsonObject { ["verdict"] = verdict.ToString(), ["reason"] = reason };
            outcome["behavior_matches"] = result.Snapshot is not null && ParityHarness.MatchExpect(c["expect"]!.AsObject(), result.Snapshot).Count == 0;
            outcome["snapshot"] = result.Snapshot?.DeepClone();
            outcomes[id] = outcome;
        }

        File.WriteAllText(path, outcomes.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
    }
}
