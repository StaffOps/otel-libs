using System.Diagnostics;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using OpenTelemetry;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;
using StaffOps.OtelHelper.Metrics;
using StaffOps.OtelHelper.Mongo;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// The MongoDB activities of the driver as MongoDB.Driver 3.9–3.14 writes them
/// (<c>MongoTelemetry.cs</c>: operation span tags at start, command span tags at start, the
/// operation-level <c>RecordException</c> that skips a command error), from a test source of the same
/// name, plus the package subscriber's values through <see cref="MongoCommandEvents"/>.
/// </summary>
internal sealed class FakeMongoDriver
{
    internal const string Peer = "10.0.0.5";

    internal static readonly ActivitySource Source = new(MongoSpanRules.Source, "3.14.1");

    private int _requestId = 1_000_000;

    /// <summary>The subscriber's client; null = a client without the settings extension (no started values).</summary>
    internal MongoClientInfo? Client { get; set; } = new("db.example.com", null, metricTarget: true);

    internal Activity? Operation(string native, string? database = "shop", string? collection = "items")
    {
        var tags = new List<KeyValuePair<string, object?>>
        {
            new("db.system.name", "mongodb"), new("db.operation.name", native), new("db.operation.summary", $"{native} {database}.{collection}"),
        };
        if (database is not null)
        {
            tags.Add(new("db.namespace", database));
        }

        if (collection is not null)
        {
            tags.Add(new("db.collection.name", collection));
        }

        var name = collection is not null ? $"{native} {database}.{collection}" : database is not null ? $"{native} {database}" : native;
        return Source.StartActivity(ActivityKind.Client, tags: tags, name: name);
    }

    internal Activity? Transaction()
        => Source.StartActivity(ActivityKind.Client, tags: new List<KeyValuePair<string, object?>> { new("db.system.name", "mongodb") }, name: "transaction");

    /// <summary>The driver's operation-level failure: a command error leaves only the status; another exception its tags.</summary>
    internal static void Fail(Activity? operation, string? exceptionType, string? message = "operation failed")
    {
        if (operation is null)
        {
            return;
        }

        if (exceptionType is not null)
        {
            operation.SetTag("exception.type", exceptionType);
            operation.SetTag("exception.message", message);
            operation.SetTag("exception.stacktrace", "   at Driver.Operation()");
        }

        operation.SetStatus(ActivityStatusCode.Error);
    }

    internal sealed record Cmd
    {
        public string Name { get; init; } = "find";
        public string Database { get; init; } = "shop";
        public string? Collection { get; init; } = "items";
        public long? Txn { get; init; }
        public bool InTransaction { get; init; }
        public int? FailCode { get; init; }
        public string? FailType { get; init; }
        public string FailMessage { get; init; } = "command failed: secret-value";
        public bool NoWrites { get; init; }
        public int? WriteError { get; init; }
        public int? CursorWriteError { get; init; }
        public int? WriteConcern { get; init; }
        public string? WriteConcernMessage { get; init; }
        public long? ReplyCursor { get; init; }
        public long? GetMoreCursor { get; init; }
        public string? GetMoreCollection { get; init; }
        public int Requests { get; init; }
        public string Peer { get; init; } = FakeMongoDriver.Peer;
        public int PeerPort { get; init; } = 27017;
    }

    internal Activity? Command(Cmd c)
    {
        var id = Interlocked.Increment(ref _requestId);
        if (Client is { } client)
        {
            MongoCommandEvents.Started(new MongoStartedCommand
            {
                CommandName = c.Name,
                Database = c.Database,
                RequestId = id,
                Client = client,
                TxnNumber = c.Txn,
                InTransaction = c.InTransaction,
                CursorId = c.GetMoreCursor,
                Collection = c.GetMoreCollection,
                RequestCount = c.Requests,
            });
        }

        var tags = new List<KeyValuePair<string, object?>>
        {
            new("db.system.name", "mongodb"), new("db.command.name", c.Name), new("db.namespace", c.Database),
            new("db.query.summary", $"{c.Name} {c.Database}"), new("server.address", c.Peer), new("server.port", (long)c.PeerPort),
            new("network.transport", "tcp"),
        };
        if (c.Collection is not null)
        {
            tags.Add(new("db.collection.name", c.Collection));
        }

        var activity = Source.StartActivity(ActivityKind.Client, tags: tags, name: c.Name);
        if (activity?.IsAllDataRequested == true)
        {
            activity.SetTag("db.mongodb.lsid", "{ \"id\" : 1 }");
            if (c.InTransaction && c.Txn is { } txn)
            {
                activity.SetTag("db.mongodb.txn_number", txn);
            }
        }

        if (c.FailCode is not null || c.FailType is not null)
        {
            var type = c.FailType ?? "MongoDB.Driver.MongoCommandException";
            if (Client is not null)
            {
                MongoCommandEvents.Failed(id, type, c.NoWrites);
            }

            if (activity is not null)
            {
                activity.SetTag("exception.type", type);
                activity.SetTag("exception.message", c.FailMessage);
                activity.SetTag("exception.stacktrace", "   at Driver.Command()");
                if (c.FailCode is { } code)
                {
                    activity.SetTag("db.response.status_code", code.ToString(System.Globalization.CultureInfo.InvariantCulture));
                }

                activity.SetStatus(ActivityStatusCode.Error);
                activity.Dispose();
            }

            return activity;
        }

        if (activity is not null)
        {
            if (c.ReplyCursor is { } cursor)
            {
                activity.SetTag("db.mongodb.cursor_id", cursor);
            }

            activity.SetStatus(ActivityStatusCode.Ok);
            activity.Dispose();
        }

        if (Client is not null)
        {
            var errors = c.WriteError is null && c.CursorWriteError is null && c.WriteConcern is null
                ? null
                : new MongoReplyErrors { WriteErrorCode = c.WriteError, CursorWriteErrorCode = c.CursorWriteError, WriteConcernCode = c.WriteConcern, WriteConcernMessage = c.WriteConcernMessage };
            MongoCommandEvents.Succeeded(id, errors);
        }

        return activity;
    }
}

/// <summary>
/// Task MT9a (specs/mongodb-instrumentation, design MG-D7; MG2, MG4–MG6, MG8): the core's rules on the
/// MongoDB driver's spans through <c>AddOtelHelper</c> + <c>AddOtelHelperMongo</c>, with synthetic
/// activities (<see cref="FakeMongoDriver"/>). The real driver runs in <see cref="MongoServerTests"/>.
/// In the <c>EnvVarTests</c> collection: the duration listener and the client registry are process-wide.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class MongoSpanRulesTests : IDisposable
{
    private const string Scope = MongoSpanRules.MeterName;
    private const string BulkException = "MongoDB.Driver.Core.Operations.MongoBulkWriteOperationException";

    public MongoSpanRulesTests()
    {
        Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", null);
        Environment.SetEnvironmentVariable("OTEL_SEMCONV_STABILITY_OPT_IN", null);
        MongoCommandEvents.ResetForTests();
    }

    public void Dispose()
    {
        Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", null);
        Environment.SetEnvironmentVariable("OTEL_SEMCONV_STABILITY_OPT_IN", null);
        MongoCommandEvents.ResetForTests();
    }

    internal sealed class Pipeline : IDisposable
    {
        public required ServiceProvider Provider { get; init; }

        public required List<Activity> Exported { get; init; }

        public required List<Metric> Metrics { get; init; }

        public required FailureHelperTests.RecordProvider Logs { get; init; }

        public required TestDiagnostics Diagnostics { get; init; }

        public List<Activity> Spans()
        {
            Provider.GetRequiredService<TracerProvider>().ForceFlush();
            return Exported.Where(a => a.Source.Name == MongoSpanRules.Source).ToList();
        }

        public IReadOnlyList<FailureHelperTests.LogEntry> Records() => Logs.Records(DbExceptionLog.MongoCategory);

        /// <summary>The MongoDB duration points: tags, count and exemplar span ids.</summary>
        public List<(Dictionary<string, object?> Tags, long Count, List<ActivitySpanId> Exemplars)> Points()
        {
            Metrics.Clear();
            Provider.GetRequiredService<MeterProvider>().ForceFlush();
            var result = new List<(Dictionary<string, object?>, long, List<ActivitySpanId>)>();
            foreach (var metric in Metrics.Where(m => m.Name == DbOperationDuration.InstrumentName && m.MeterName == Scope))
            {
                foreach (ref readonly var point in metric.GetMetricPoints())
                {
                    var tags = new Dictionary<string, object?>();
                    foreach (var tag in point.Tags)
                    {
                        tags[tag.Key] = tag.Value;
                    }

                    var exemplars = new List<ActivitySpanId>();
                    if (point.TryGetExemplars(out var collection))
                    {
                        foreach (ref readonly var exemplar in collection)
                        {
                            exemplars.Add(exemplar.SpanId);
                        }
                    }

                    result.Add((tags, point.GetHistogramCount(), exemplars));
                }
            }

            return result;
        }

        public void Dispose() => Provider.Dispose();
    }

    internal static Pipeline Build(string? sampler = null, bool meterFirst = false, Action<TelemetryOptions>? configure = null)
    {
        Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", sampler);
        var exported = new List<Activity>();
        var metrics = new List<Metric>();
        var logs = new FailureHelperTests.RecordProvider();
        var diagnostics = new TestDiagnostics();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        services.AddLogging(b => b.AddProvider(logs));
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "mt9-svc";
            o.OtelCollectorEndpoint = "http://127.0.0.1:4317";
            o.PrometheusMetricsPort = 0;
            configure?.Invoke(o);
        });
        services.AddOtelHelperMongo();
        services.ConfigureOpenTelemetryTracerProvider(b => b.AddInMemoryExporter(exported));
        services.ConfigureOpenTelemetryMeterProvider(b => b.AddInMemoryExporter(metrics));
        var provider = services.BuildServiceProvider();
        if (meterFirst)
        {
            provider.GetRequiredService<MeterProvider>();
            provider.GetRequiredService<TracerProvider>();
        }
        else
        {
            provider.GetRequiredService<TracerProvider>();
            provider.GetRequiredService<MeterProvider>();
        }

        return new Pipeline { Provider = provider, Exported = exported, Metrics = metrics, Logs = logs, Diagnostics = diagnostics };
    }

    private static void AssertUnset(Activity span)
    {
        Assert.Equal(ActivityStatusCode.Unset, span.Status);
        Assert.Null(span.GetTagItem("error.type"));
        Assert.Null(span.GetTagItem("db.response.status_code"));
    }

    private static void AssertFailed(Activity span, string errorType, string? code)
    {
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Null(span.StatusDescription);
        Assert.Equal(errorType, span.GetTagItem("error.type"));
        Assert.Equal(code, span.GetTagItem("db.response.status_code"));
        Assert.Null(span.GetTagItem("exception.type"));
        Assert.Null(span.GetTagItem("exception.message"));
        Assert.Null(span.GetTagItem("exception.stacktrace"));
        AssertTypeOnlyExceptionEvents(span);
    }

    /// <summary>The retried attempts' events of <paramref name="span"/> (the type-only <c>exception</c> event left out).</summary>
    internal static List<ActivityEvent> Attempts(Activity span)
        => span.Events.Where(e => e.Name == MongoSpanRules.AttemptEventName).ToList();

    /// <summary>MG5, ADR-014, review L3 (run mt7a): at most one <c>exception</c> event, carrying only <c>exception.type</c>.</summary>
    internal static void AssertTypeOnlyExceptionEvents(Activity span)
    {
        var events = span.Events.Where(e => e.Name == "exception").ToList();
        Assert.True(events.Count <= 1, $"{events.Count} exception events");
        foreach (var e in events)
        {
            Assert.Equal(new[] { "exception.type" }, e.Tags.Select(t => t.Key).ToArray());
        }
    }

    /// <summary>The failure type is one type-only <c>exception</c> event, not a span attribute (review L3, run mt7a).</summary>
    internal static void AssertExceptionEvent(Activity span, string type)
    {
        Assert.Null(span.GetTagItem("exception.type"));
        var e = Assert.Single(span.Events, x => x.Name == "exception");
        var tag = Assert.Single(e.Tags);
        Assert.Equal("exception.type", tag.Key);
        Assert.Equal(type, tag.Value);
    }

    // ── one span per call, its shape, metric and exemplar ──────────────

    [Fact]
    public void Find_Is_One_Exported_Operation_Span_With_The_Fixed_Shape_Metric_And_Exemplar()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("find");
        var command = driver.Command(new FakeMongoDriver.Cmd { ReplyCursor = 42 });
        op!.SetStatus(ActivityStatusCode.Ok);
        op.Dispose();

        var span = Assert.Single(p.Spans());
        Assert.Same(op, span);
        Assert.Equal(ActivityKind.Client, span.Kind);
        Assert.False(command!.Recorded);
        Assert.DoesNotContain(p.Spans(), s => ReferenceEquals(s, command));
        Assert.Equal("find items", span.DisplayName);
        Assert.Equal(MongoSpanRules.Source, span.Source.Name);
        AssertUnset(span);
        Assert.Equal("mongodb", span.GetTagItem("db.system.name"));
        Assert.Equal("mongodb", span.GetTagItem("db.system"));
        Assert.Equal("find", span.GetTagItem("db.operation.name"));
        Assert.Equal("shop", span.GetTagItem("db.namespace"));
        Assert.Equal("items", span.GetTagItem("db.collection.name"));
        Assert.Equal("db.example.com", span.GetTagItem("server.address"));
        Assert.Null(span.GetTagItem("server.port"));
        Assert.Equal(FakeMongoDriver.Peer, span.GetTagItem("network.peer.address"));
        Assert.Equal(27017, span.GetTagItem("network.peer.port"));
        Assert.Equal(42L, span.GetTagItem("db.mongodb.cursor_id"));
        foreach (var key in new[] { "db.operation.summary", "db.query.summary", "db.query.text", "db.command.name", "db.operation.batch.size" })
        {
            Assert.Null(span.GetTagItem(key));
        }

        Assert.Empty(span.Events);
        var point = Assert.Single(p.Points());
        Assert.Equal(1, point.Count);
        Assert.Equal(new Dictionary<string, object?>
        {
            ["db.system.name"] = "mongodb", ["db.namespace"] = "shop", ["db.collection.name"] = "items",
            ["db.operation.name"] = "find", ["server.address"] = "db.example.com",
        }, point.Tags);
        Assert.Equal(new[] { span.SpanId }, point.Exemplars);
        Assert.Empty(p.Records());
    }

    [Fact]
    public void Stable_Semconv_Mode_Drops_The_Legacy_System_Key()
    {
        Environment.SetEnvironmentVariable("OTEL_SEMCONV_STABILITY_OPT_IN", "database");
        using var p = Build();
        var driver = new FakeMongoDriver();
        using (var op = driver.Operation("find"))
        {
            driver.Command(new FakeMongoDriver.Cmd());
        }

        var span = Assert.Single(p.Spans());
        Assert.Equal("mongodb", span.GetTagItem("db.system.name"));
        Assert.Null(span.GetTagItem("db.system"));
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void Unsampled_Failed_Find_Writes_Exactly_One_Record_And_A_Point_In_Both_Listener_Orders(bool meterFirst)
    {
        using var p = Build(sampler: "always_off", meterFirst: meterFirst);
        var driver = new FakeMongoDriver();
        var op = driver.Operation("find");
        driver.Command(new FakeMongoDriver.Cmd { FailCode = 2, FailMessage = "bad query: secret-value" });
        FakeMongoDriver.Fail(op, exceptionType: null);
        op!.Dispose();

        Assert.False(op.Recorded);
        Assert.Empty(p.Spans());
        var record = Assert.Single(p.Records());
        Assert.Equal("bad query: secret-value", record.Message);
        Assert.Equal("2", record.Attributes["error.type"]);
        Assert.Equal("2", record.Attributes["db.response.status_code"]);
        Assert.Equal("mongodb", record.Attributes["db.system.name"]);
        Assert.Equal("MongoDB.Driver.MongoCommandException", record.Attributes["exception.type"]);
        Assert.Equal("00", record.Attributes[DbExceptionLog.TraceFlagsKey]);
        Assert.Equal(op.SpanId.ToHexString(), record.Attributes[DbExceptionLog.SpanIdKey]);
        var point = Assert.Single(p.Points());
        Assert.Equal("2", point.Tags["error.type"]);
        Assert.Equal("2", point.Tags["db.response.status_code"]);
        Assert.Empty(point.Exemplars);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void Unsampled_Caller_Driven_GetMore_Is_Promoted_With_The_Request_Collection_In_Both_Listener_Orders(bool meterFirst)
    {
        using var p = Build(sampler: "always_off", meterFirst: meterFirst);
        var driver = new FakeMongoDriver();
        var getMore = driver.Command(new FakeMongoDriver.Cmd { Name = "getMore", Collection = null, GetMoreCollection = "items", GetMoreCursor = 77, ReplyCursor = 77 });

        Assert.Empty(p.Spans());
        var point = Assert.Single(p.Points());
        Assert.Equal("getMore", point.Tags["db.operation.name"]);
        Assert.Equal("items", point.Tags["db.collection.name"]);
        Assert.False(getMore!.Recorded);
    }

    [Fact]
    public void Sampled_GetMore_Orphan_Is_Exported_As_An_Operation_Span()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        using var app = new ActivitySource("mt9-svc");
        using (app.StartActivity("app"))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "getMore", Collection = null, GetMoreCollection = "items", GetMoreCursor = 77, ReplyCursor = 0 });
        }

        var span = Assert.Single(p.Spans());
        Assert.Equal("getMore items", span.DisplayName);
        Assert.Equal("getMore", span.GetTagItem("db.operation.name"));
        Assert.Equal(77L, span.GetTagItem("db.mongodb.cursor_id"));
        Assert.Equal("db.example.com", span.GetTagItem("server.address"));
        Assert.Equal(FakeMongoDriver.Peer, span.GetTagItem("network.peer.address"));
        Assert.Null(span.GetTagItem("db.command.name"));
        Assert.Null(span.GetTagItem("network.transport"));
        Assert.Null(span.GetTagItem("db.mongodb.lsid"));
        AssertUnset(span);
    }

    [Fact]
    public void GetMore_Of_A_Client_Without_The_Extension_Is_Named_By_The_Namespace()
    {
        using var p = Build();
        var driver = new FakeMongoDriver { Client = null };
        driver.Command(new FakeMongoDriver.Cmd { Name = "getMore", Collection = null, ReplyCursor = 77 });

        var span = Assert.Single(p.Spans());
        Assert.Equal("getMore shop", span.DisplayName);
        Assert.Equal(77L, span.GetTagItem("db.mongodb.cursor_id"));
        Assert.Null(span.GetTagItem("server.address"));
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("settings extension", StringComparison.Ordinal));
    }

    [Fact]
    public void Change_Stream_Resume_Aggregate_Is_Promoted_And_A_Failed_GetMore_Has_Its_Record()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        driver.Command(new FakeMongoDriver.Cmd { Name = "getMore", Collection = null, GetMoreCollection = "items", GetMoreCursor = 5, FailCode = 43, FailMessage = "cursor not found" });
        driver.Command(new FakeMongoDriver.Cmd { Name = "aggregate", ReplyCursor = 6 });

        var spans = p.Spans();
        Assert.Equal(new[] { "getMore items", "aggregate items" }, spans.Select(s => s.DisplayName));
        AssertFailed(spans[0], "43", "43");
        AssertUnset(spans[1]);
        Assert.Equal(6L, spans[1].GetTagItem("db.mongodb.cursor_id"));
        Assert.Single(p.Records());
    }

    [Fact]
    public void Cleanup_Commands_Are_Dropped_And_Make_No_Point()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var kill = driver.Command(new FakeMongoDriver.Cmd { Name = "killCursors" });
        var end = driver.Command(new FakeMongoDriver.Cmd { Name = "endSessions", Database = "admin", Collection = null });
        var other = driver.Command(new FakeMongoDriver.Cmd { Name = "ping", Database = "admin", Collection = null });

        Assert.Empty(p.Spans());
        Assert.Empty(p.Points());
        Assert.False(kill!.Recorded);
        Assert.False(end!.Recorded);
        Assert.False(other!.Recorded);
    }

    [Fact]
    public void Transaction_Pseudo_Span_Keeps_Parenting_Without_A_Database_System()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        Activity? insert;
        using (var transaction = driver.Transaction())
        {
            // Owner ruling 2026-12-11 (run mt7a): INTERNAL from the start step, so the operations inside see it.
            Assert.Equal(ActivityKind.Internal, transaction!.Kind);
            using (insert = driver.Operation("insert"))
            {
                driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 1, InTransaction = true, Requests = 1 });
            }

            using (driver.Operation("commitTransaction", "admin", null))
            {
                driver.Command(new FakeMongoDriver.Cmd { Name = "commitTransaction", Database = "admin", Collection = null, Txn = 1, InTransaction = true });
            }

            // The driver ends it Ok (CoreTransaction.EndTransactionActivity).
            transaction.SetStatus(ActivityStatusCode.Ok);
        }

        var spans = p.Spans();
        var tx = Assert.Single(spans, s => s.DisplayName == "transaction");
        Assert.Null(tx.GetTagItem("db.system.name"));
        Assert.Null(tx.GetTagItem("db.system"));
        Assert.Equal(ActivityKind.Internal, tx.Kind);
        Assert.Equal(ActivityStatusCode.Unset, tx.Status);
        Assert.True(tx.Recorded);
        Assert.Empty(tx.Events);
        Assert.Equal(tx.SpanId, insert!.ParentSpanId);
        Assert.True(insert.Recorded);
        Assert.Contains(spans, s => s.DisplayName == "commitTransaction admin");
        Assert.All(spans.Where(s => s != tx), AssertUnset);
        Assert.Equal(2, p.Points().Count);
    }

    [Fact]
    public void Transaction_Kind_Setter_Exists_On_This_Runtime()
    {
        // Canary: Activity.Kind is { get; private set; } (dotnet/runtime release/10.0 Activity.cs 170).
        Assert.NotNull(MongoSpanRules.KindSetter);
        var activity = new Activity("transaction");
        Assert.True(MongoSpanRules.MakeInternal(activity, MongoSpanRules.KindSetter));
        MongoSpanRules.KindSetter!(activity, ActivityKind.Client);
        Assert.Equal(ActivityKind.Client, activity.Kind);
        Assert.True(MongoSpanRules.MakeInternal(activity, MongoSpanRules.KindSetter));
        Assert.Equal(ActivityKind.Internal, activity.Kind);
    }

    [Fact]
    public void Transaction_Without_A_Kind_Setter_Is_Not_Exported_And_Keeps_Its_Kind()
    {
        using var source = new ActivitySource("mt9e-transaction-fallback");
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s == source,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        using var transaction = source.StartActivity("transaction", ActivityKind.Client)!;
        transaction.SetTag("db.system.name", "mongodb");
        transaction.SetStatus(ActivityStatusCode.Ok);
        transaction.Stop();

        Assert.False(MongoSpanRules.ApplyTransaction(transaction, setter: null));
        Assert.False(transaction.Recorded);
        Assert.Equal(ActivityKind.Client, transaction.Kind);
        Assert.Equal(ActivityStatusCode.Unset, transaction.Status);
        Assert.Null(transaction.GetTagItem("db.system.name"));
    }

    [Fact]
    public void Transaction_With_The_Kind_Setter_Stays_Exported_And_Is_Internal()
    {
        using var source = new ActivitySource("mt9e-transaction-setter");
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s == source,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        using var transaction = source.StartActivity("transaction", ActivityKind.Client)!;
        transaction.Stop();

        Assert.True(MongoSpanRules.ApplyTransaction(transaction, MongoSpanRules.KindSetter));
        Assert.True(transaction.Recorded);
        Assert.Equal(ActivityKind.Internal, transaction.Kind);
        Assert.Equal(ActivityStatusCode.Unset, transaction.Status);
    }

    // ── retries, attempt events and the error rules (r4.4, r4.5) ─────────

    [Fact]
    public void Retried_Find_Recovered_Is_Unset_With_One_Attempt_Event_And_No_Record()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        using (driver.Operation("find"))
        {
            driver.Command(new FakeMongoDriver.Cmd { FailCode = 6, Peer = "10.0.0.6", PeerPort = 27018 });
            driver.Command(new FakeMongoDriver.Cmd { ReplyCursor = 0 });
        }

        var span = Assert.Single(p.Spans());
        AssertUnset(span);
        var e = Assert.Single(span.Events);
        Assert.Equal(MongoSpanRules.AttemptEventName, e.Name);
        var tags = e.Tags.ToDictionary(t => t.Key, t => t.Value);
        Assert.Equal("6", tags["error.type"]);
        Assert.Equal("6", tags["db.response.status_code"]);
        Assert.Equal("10.0.0.6", tags["network.peer.address"]);
        Assert.Equal(27018, tags["network.peer.port"]);
        Assert.False(tags.ContainsKey("exception.message"));
        Assert.Empty(p.Records());
        Assert.Equal(FakeMongoDriver.Peer, span.GetTagItem("network.peer.address"));
    }

    [Fact]
    public void Retried_Insert_Batch_With_The_Same_TxnNumber_Gives_One_Attempt_Event()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        using (driver.Operation("insert"))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 3, FailCode = 91, Requests = 1 });
            driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 3, Requests = 1 });
        }

        var span = Assert.Single(p.Spans());
        AssertUnset(span);
        Assert.Single(span.Events);
    }

    [Fact]
    public void Two_Batches_Without_Numbers_Keep_The_First_Write_Error_And_Give_No_Event()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("insert");
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", WriteError = 11000, Requests = 2 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Requests = 1 });
        FakeMongoDriver.Fail(op, BulkException, "E11000 duplicate key { _id: secret-value }");
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        AssertFailed(span, "11000", "11000");
        AssertExceptionEvent(span, BulkException);
        Assert.Empty(Attempts(span));
        Assert.Null(span.GetTagItem("db.operation.batch.size"));
        // The exporter's second pass adds no second event.
        MongoSpanRules.Apply(span, legacyKeys: false);
        AssertExceptionEvent(span, BulkException);
        var record = Assert.Single(p.Records());
        Assert.Equal("E11000 duplicate key { _id: secret-value }", record.Message);
        Assert.Equal(BulkException, record.Attributes["exception.type"]);
    }

    [Fact]
    public void Unordered_Batch_One_Duplicate_And_Batch_Two_Retried_And_Recovered_Is_Error_11000()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("insert");
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 1, WriteError = 11000 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 2, FailCode = 91 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 2 });
        FakeMongoDriver.Fail(op, BulkException);
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        AssertFailed(span, "11000", "11000");
        Assert.Single(Attempts(span));
        AssertExceptionEvent(span, BulkException);
    }

    [Fact]
    public void Insert_Duplicate_Then_Update_In_A_Transaction_Reports_The_Write_Error()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("bulkWrite");
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 5, InTransaction = true, WriteError = 11000, Requests = 1 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "update", Txn = 5, InTransaction = true, Requests = 1 });
        FakeMongoDriver.Fail(op, BulkException, "E11000 duplicate key");
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        AssertFailed(span, "11000", "11000");
        Assert.Equal("bulkWrite items", span.DisplayName);
        Assert.Equal("E11000 duplicate key", Assert.Single(p.Records()).Message);
    }

    [Fact]
    public void Failpoint_On_The_Update_Outside_A_Transaction_Reports_The_Command_Error_Of_The_Last_Batch()
    {
        // The update's command error leaves the bulk at once (not a bulk exception): the operation span has
        // only the status, the code and message are the update's (the error the caller catches).
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("bulkWrite");
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 1, WriteError = 11000, Requests = 1 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "update", Txn = 2, FailCode = 2, FailMessage = "failpoint update", Requests = 1 });
        FakeMongoDriver.Fail(op, exceptionType: null);
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        AssertFailed(span, "2", "2");
        var record = Assert.Single(p.Records());
        Assert.Equal("failpoint update", record.Message);
        Assert.Equal("MongoDB.Driver.MongoCommandException", record.Attributes["exception.type"]);
        Assert.Equal("   at Driver.Command()", record.Attributes["exception.stacktrace"]);
    }

    [Fact]
    public void A_Read_Whose_Two_Attempts_Fail_Reports_The_First_Code()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("find");
        driver.Command(new FakeMongoDriver.Cmd { FailCode = 6, FailMessage = "first" });
        driver.Command(new FakeMongoDriver.Cmd { FailCode = 91, FailMessage = "second" });
        FakeMongoDriver.Fail(op, exceptionType: null);
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        AssertFailed(span, "6", "6");
        Assert.Single(Attempts(span));
        AssertExceptionEvent(span, "MongoDB.Driver.MongoCommandException");
        Assert.Equal("first", Assert.Single(p.Records()).Message);
    }

    [Fact]
    public void A_Write_Retry_Labelled_NoWritesPerformed_Keeps_The_First_Error()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("insert");
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 9, FailCode = 91, FailMessage = "first" });
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 9, FailCode = 10107, FailMessage = "second", NoWrites = true });
        FakeMongoDriver.Fail(op, exceptionType: null);
        op!.Dispose();

        AssertFailed(Assert.Single(p.Spans()), "91", "91");
        Assert.Equal("first", Assert.Single(p.Records()).Message);
    }

    [Fact]
    public void A_Write_Retry_Without_The_Label_Reports_The_Last_Error()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("delete");
        driver.Command(new FakeMongoDriver.Cmd { Name = "delete", Txn = 9, FailCode = 91 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "delete", Txn = 9, FailCode = 189 });
        FakeMongoDriver.Fail(op, exceptionType: null);
        op!.Dispose();

        AssertFailed(Assert.Single(p.Spans()), "189", "189");
    }

    [Fact]
    public void A_Network_Error_In_Batch_Two_After_A_Write_Error_Reports_The_Network_Type_And_No_Code()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("insert");
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 1, WriteError = 11000 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Txn = 2, FailType = "MongoDB.Driver.MongoConnectionException" });
        FakeMongoDriver.Fail(op, "MongoDB.Driver.MongoConnectionException", "connection reset");
        op!.Dispose();

        AssertFailed(Assert.Single(p.Spans()), "MongoDB.Driver.MongoConnectionException", null);
        var record = Assert.Single(p.Records());
        Assert.Equal("connection reset", record.Message);
        Assert.False(record.Attributes.ContainsKey("db.response.status_code"));
    }

    [Fact]
    public void C1_No_Subscriber_Recovered_Insert_And_A_Bulk_Exception_Has_The_Exception_Type_And_No_Code()
    {
        using var p = Build();
        var driver = new FakeMongoDriver { Client = null };
        var op = driver.Operation("insert");
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", FailCode = 91 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert" });
        FakeMongoDriver.Fail(op, BulkException);
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        AssertFailed(span, BulkException, null);
        Assert.Empty(Attempts(span));
        AssertExceptionEvent(span, BulkException);
        Assert.Null(span.GetTagItem("server.address"));
    }

    [Fact]
    public void Client_Bulk_Reports_The_Lowest_Index_Of_Its_Result_Cursor_Then_The_Top_Level_Cause()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var first = driver.Operation("bulkWrite", "admin", null);
        driver.Command(new FakeMongoDriver.Cmd { Name = "bulkWrite", Database = "admin", Collection = null, CursorWriteError = 121, Requests = 2 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "getMore", Database = "admin", Collection = null, CursorWriteError = 11000 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "killCursors", Database = "admin", Collection = null });
        FakeMongoDriver.Fail(first, "MongoDB.Driver.ClientBulkWriteException", "See InnerException");
        first!.Dispose();

        var second = driver.Operation("bulkWrite", "admin", null);
        driver.Command(new FakeMongoDriver.Cmd { Name = "bulkWrite", Database = "admin", Collection = null, FailCode = 8000, FailMessage = "top-level cause", Requests = 2 });
        FakeMongoDriver.Fail(second, "MongoDB.Driver.ClientBulkWriteException", "See InnerException");
        second!.Dispose();

        var ok = driver.Operation("bulkWrite", "admin", null);
        driver.Command(new FakeMongoDriver.Cmd { Name = "bulkWrite", Database = "admin", Collection = null, Requests = 2 });
        ok!.Dispose();

        var spans = p.Spans();
        Assert.All(spans, s => Assert.Equal("bulkWrite admin", s.DisplayName));
        AssertFailed(spans[0], "121", "121");
        AssertFailed(spans[1], "8000", "8000");
        AssertUnset(spans[2]);
        // Requests sent, failed bulks included (review M5).
        Assert.Equal(new object?[] { 2, 2, 2 }, spans.Select(s => s.GetTagItem("db.operation.batch.size")));
        var records = p.Records();
        Assert.Equal("See InnerException", records[0].Message);
        Assert.Equal("top-level cause", records[1].Message);
        Assert.Equal("MongoDB.Driver.MongoCommandException", records[1].Attributes["exception.type"]);
    }

    [Fact]
    public void Collection_Bulk_Write_Concern_Error_Is_The_Last_Entrys()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("insert");
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", WriteConcern = 64 });
        driver.Command(new FakeMongoDriver.Cmd { Name = "insert", WriteConcern = 100 });
        FakeMongoDriver.Fail(op, BulkException);
        op!.Dispose();

        AssertFailed(Assert.Single(p.Spans()), "100", "100");
    }

    // ── commit, abort, cancellation, sensitive commands ──────────────────

    [Fact]
    public void Commit_With_A_Write_Concern_Error_Fails_From_The_Reply_And_A_Retry_Recovers_It()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        using (driver.Operation("commitTransaction", "admin", null))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "commitTransaction", Database = "admin", Collection = null, Txn = 1, InTransaction = true, WriteConcern = 64, WriteConcernMessage = "waiting for replication timed out" });
        }

        using (driver.Operation("commitTransaction", "admin", null))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "commitTransaction", Database = "admin", Collection = null, Txn = 2, InTransaction = true, WriteConcern = 64 });
            driver.Command(new FakeMongoDriver.Cmd { Name = "commitTransaction", Database = "admin", Collection = null, Txn = 2, InTransaction = true });
        }

        using (driver.Operation("commitTransaction", "admin", null))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "commitTransaction", Database = "admin", Collection = null, Txn = 3, InTransaction = true, FailCode = 251, FailMessage = "no such transaction" });
        }

        var spans = p.Spans();
        AssertFailed(spans[0], "64", "64");
        AssertExceptionEvent(spans[0], MongoSpanRules.WriteConcernException);
        AssertUnset(spans[1]);
        AssertFailed(spans[2], "251", "251");
        var records = p.Records();
        Assert.Equal(2, records.Count);
        Assert.Equal("waiting for replication timed out", records[0].Message);
        Assert.Equal(MongoSpanRules.WriteConcernException, records[0].Attributes["exception.type"]);
        Assert.False(records[0].Attributes.ContainsKey("exception.stacktrace"));
        Assert.Equal("no such transaction", records[1].Message);
    }

    [Fact]
    public void Abort_Is_Unset_Whatever_Its_Command_Did()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        using (driver.Operation("abortTransaction", "admin", null))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "abortTransaction", Database = "admin", Collection = null, FailCode = 2 });
        }

        AssertUnset(Assert.Single(p.Spans()));
        Assert.Empty(p.Records());
    }

    [Theory]
    [InlineData("System.OperationCanceledException")]
    [InlineData("System.Threading.Tasks.TaskCanceledException")]
    public void Caller_Cancellation_Is_Unset_Without_Record_And_Without_Error_Type_On_The_Point(string type)
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("find");
        driver.Command(new FakeMongoDriver.Cmd { FailType = type });
        FakeMongoDriver.Fail(op, type, "The operation was canceled.");
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        AssertUnset(span);
        Assert.Null(span.GetTagItem("exception.type"));
        Assert.Empty(p.Records());
        Assert.False(Assert.Single(p.Points()).Tags.ContainsKey("error.type"));
    }

    [Fact]
    public void Driver_Timeout_Is_A_Failure_With_Its_Type()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("find");
        FakeMongoDriver.Fail(op, "System.TimeoutException", "The operation has timed out.");
        op!.Dispose();

        AssertFailed(Assert.Single(p.Spans()), "System.TimeoutException", null);
        Assert.Single(p.Records());
    }

    [Fact]
    public void Sensitive_Command_Failure_Has_The_Event_Type_And_No_Message()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        var op = driver.Operation("runCommand", "shop", null);
        MongoCommandEvents.Started(new MongoStartedCommand
        {
            CommandName = "createUser", Database = "shop", RequestId = 42, Client = driver.Client, Sensitive = true, PeerAddress = "10.0.0.7", PeerPort = 27019,
        });
        MongoCommandEvents.Failed(42, "MongoDB.Driver.MongoCommandException", noWritesPerformed: false);
        FakeMongoDriver.Fail(op, exceptionType: null);
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        Assert.Equal("createUser shop", span.DisplayName);
        Assert.Equal("createUser", span.GetTagItem("db.operation.name"));
        AssertFailed(span, "MongoDB.Driver.MongoCommandException", null);
        AssertExceptionEvent(span, "MongoDB.Driver.MongoCommandException");
        // Review L2 (run mt7a): the peer of the started event's connection, as on the other spans.
        Assert.Equal("10.0.0.7", span.GetTagItem("network.peer.address"));
        Assert.Equal(27019, span.GetTagItem("network.peer.port"));
        Assert.Equal("db.example.com", span.GetTagItem("server.address"));
        // MG3, MG5: no message; the body and exception.message are empty, the type stays (MT9c, 2026-12-11).
        var record = Assert.Single(p.Records());
        Assert.Equal(string.Empty, record.Message);
        Assert.Equal(string.Empty, record.Attributes["exception.message"]);
        Assert.Equal("MongoDB.Driver.MongoCommandException", record.Attributes["exception.type"]);
        Assert.False(record.Attributes.ContainsKey("exception.stacktrace"));
    }

    // ── names, address, batch size, metric target ────────────────────────

    [Theory]
    [InlineData("countDocuments", "aggregate", "aggregate")]
    [InlineData("changeStream", "aggregate", "aggregate")]
    [InlineData("createCollection", "create", "create")]
    [InlineData("createView", "create", "create")]
    [InlineData("dropCollection", "drop", "drop")]
    [InlineData("count", "count", "count")]
    [InlineData("runCommand", "ping", "ping")]
    public void Native_Names_Become_The_Command_Name(string native, string command, string expected)
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        using (driver.Operation(native))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = command });
        }

        var span = Assert.Single(p.Spans());
        Assert.Equal(expected, span.GetTagItem("db.operation.name"));
        Assert.Equal(expected + " items", span.DisplayName);
    }

    [Fact]
    public void RunCommand_Without_A_Command_Keeps_Its_Name_And_The_Only_Registered_Address()
    {
        using var p = Build();
        MongoCommandEvents.RegisterClient(new MongoClientInfo("only.example.com", 27018, metricTarget: true));
        var driver = new FakeMongoDriver();
        var op = driver.Operation("runCommand", null, null);
        FakeMongoDriver.Fail(op, "System.TimeoutException");
        op!.Dispose();

        var span = Assert.Single(p.Spans());
        Assert.Equal("runCommand only.example.com:27018", span.DisplayName);
        Assert.Equal("only.example.com", span.GetTagItem("server.address"));
        Assert.Equal(27018, span.GetTagItem("server.port"));
        Assert.Equal("runCommand", span.GetTagItem("db.operation.name"));
    }

    [Fact]
    public void A_Call_Without_Command_And_Several_Clients_Has_No_Address_And_One_Line()
    {
        using var p = Build();
        MongoCommandEvents.RegisterClient(new MongoClientInfo("a.example.com", null, metricTarget: true));
        MongoCommandEvents.RegisterClient(new MongoClientInfo("b.example.com", null, metricTarget: true));
        var driver = new FakeMongoDriver();
        for (var i = 0; i < 2; i++)
        {
            var op = driver.Operation("find");
            FakeMongoDriver.Fail(op, "System.TimeoutException");
            op!.Dispose();
        }

        Assert.All(p.Spans(), s => Assert.Null(s.GetTagItem("server.address")));
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("sent no command", StringComparison.Ordinal));
    }

    [Fact]
    public void A_Stale_Subscriber_Value_Is_Not_Used()
    {
        using var p = Build();
        var driver = new FakeMongoDriver { Client = null };
        MongoCommandEvents.Started(new MongoStartedCommand { CommandName = "find", Database = "other", RequestId = 7, Client = new MongoClientInfo("stale.example.com", null, true) });
        using (driver.Operation("find"))
        {
            driver.Command(new FakeMongoDriver.Cmd());
        }

        // Consumed and discarded by the mismatching start, so a later matching start does not see it either.
        Assert.Null(MongoCommandEvents.Take("find", "other"));
        Assert.Null(Assert.Single(p.Spans()).GetTagItem("server.address"));
    }

    [Fact]
    public void Batch_Size_Counts_Requests_Sent_Only_For_A_Successful_Bulk_Other_Than_Insert()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        using (driver.Operation("update"))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "update", Txn = 1, Requests = 2 });
            driver.Command(new FakeMongoDriver.Cmd { Name = "update", Txn = 2, FailCode = 91, Requests = 1 });
            driver.Command(new FakeMongoDriver.Cmd { Name = "update", Txn = 2, Requests = 1 });
        }

        using (driver.Operation("insert"))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "insert", Requests = 3 });
        }

        using (driver.Operation("delete"))
        {
            driver.Command(new FakeMongoDriver.Cmd { Name = "delete", Requests = 1 });
        }

        var spans = p.Spans();
        Assert.Equal(3, spans[0].GetTagItem("db.operation.batch.size"));
        Assert.Null(spans[1].GetTagItem("db.operation.batch.size"));
        Assert.Null(spans[2].GetTagItem("db.operation.batch.size"));
    }

    [Fact]
    public void Metric_Target_Off_Drops_Namespace_And_Collection_From_The_Point_Only()
    {
        using var p = Build();
        var driver = new FakeMongoDriver { Client = new MongoClientInfo("db.example.com", 27999, metricTarget: false) };
        using (driver.Operation("find"))
        {
            driver.Command(new FakeMongoDriver.Cmd());
        }

        var span = Assert.Single(p.Spans());
        Assert.Equal("items", span.GetTagItem("db.collection.name"));
        Assert.Equal(27999, span.GetTagItem("server.port"));
        Assert.Equal(new Dictionary<string, object?>
        {
            ["db.system.name"] = "mongodb", ["db.operation.name"] = "find", ["server.address"] = "db.example.com", ["server.port"] = 27999,
        }, Assert.Single(p.Points()).Tags);
    }

    // ── wiring: lease, disabled tracers, record category ─────────────────

    [Fact]
    public void Without_The_Mongo_Meter_The_Recorder_Is_Not_Leased_For_The_Driver()
    {
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.OtelCollectorEndpoint = "http://127.0.0.1:4317";
            o.PrometheusMetricsPort = 0;
        });
        using (var provider = services.BuildServiceProvider())
        {
            provider.GetRequiredService<MeterProvider>();
            Assert.DoesNotContain(MongoSpanRules.Source, DbOperationDuration.Current?.ActiveDrivers ?? Array.Empty<string>());
        }

        using var p = Build();
        Assert.Contains(MongoSpanRules.Source, DbOperationDuration.Current!.ActiveDrivers);
        Assert.True(DbOperationDuration.Current.ListensToMongo);
        Assert.Equal(MongoSpanRules.Source, DbOperationDuration.MeterSources[MongoSpanRules.MeterName]);
        Assert.DoesNotContain(MongoSpanRules.Source, DbMetricViews.Drivers);
    }

    [Fact]
    public void A_Disabled_Tracer_Pattern_On_The_Driver_Warns_And_The_Source_Stays_Subscribed()
    {
        using var p = Build(configure: o => o.DisabledTracers = new() { "MongoDB.*" });
        Assert.Contains(p.Diagnostics.Lines, l => l.Contains(DisabledTracers.InstrumentationText, StringComparison.Ordinal) && l.Contains("source=MongoDB.Driver", StringComparison.Ordinal));
        var driver = new FakeMongoDriver();
        using (driver.Operation("find"))
        {
            driver.Command(new FakeMongoDriver.Cmd());
        }

        Assert.Single(p.Spans());
    }

    [Fact]
    public void The_Mongo_Record_Category_Is_An_Adr014_Category()
    {
        Assert.Equal("StaffOps.OtelHelper.Mongo", DbExceptionLog.MongoCategory);
        Assert.True(DbExceptionLog.IsRecordCategory(DbExceptionLog.MongoCategory));
        Assert.True(DbSpanRules.IsDbSource(MongoSpanRules.Source));
    }

    // ── units ────────────────────────────────────────────────────────────

    [Theory]
    [InlineData("find", "items", "shop", null, null, "find items")]
    [InlineData("find", null, "shop", null, null, "find shop")]
    [InlineData("ping", null, null, "h", 27018, "ping h:27018")]
    [InlineData("ping", null, null, "::1", 27018, "ping [::1]:27018")]
    [InlineData("ping", null, null, "::1", null, "ping ::1")]
    [InlineData("ping", null, null, "h", null, "ping h")]
    [InlineData("ping", null, null, null, null, "ping")]
    [InlineData("", null, null, null, null, "mongodb")]
    public void Span_Name_Fallbacks(string op, string? collection, string? database, string? address, int? port, string expected)
        => Assert.Equal(expected, MongoSpanRules.SpanName(op, collection, database, address, port));

    [Theory]
    [InlineData("11000", 11000)]
    [InlineData(11000L, 11000)]
    [InlineData(11000, 11000)]
    [InlineData("0", null)]
    [InlineData("-1", null)]
    [InlineData("x", null)]
    [InlineData(null, null)]
    public void Positive_Code_Reads_Text_And_Numbers(object? value, int? expected)
        => Assert.Equal(expected, MongoSpanRules.PositiveCode(value));

    [Fact]
    public void Retry_Rule_Needs_Equal_Present_Numbers_Outside_A_Transaction_For_Writes()
    {
        var owner = new MongoActivityState(new Activity("x"), MongoSpanKind.Operation);
        MongoCommandEntry Failed(string name, long? txn, bool inTx = false)
            => new(owner, name) { TxnNumber = txn, InTransaction = inTx, Error = new MongoError { Code = 91 } };
        MongoStartedCommand Next(string name, long? txn, bool inTx = false)
            => new() { CommandName = name, Database = "d", TxnNumber = txn, InTransaction = inTx };

        Assert.True(MongoSpanRules.IsRetry(Failed("insert", 1), "insert", Next("insert", 1)));
        Assert.False(MongoSpanRules.IsRetry(Failed("insert", null), "insert", Next("insert", null)));
        Assert.False(MongoSpanRules.IsRetry(Failed("insert", 1), "insert", Next("insert", 2)));
        Assert.False(MongoSpanRules.IsRetry(Failed("insert", 1, true), "insert", Next("insert", 1, true)));
        Assert.False(MongoSpanRules.IsRetry(Failed("insert", 1), "update", Next("update", 1)));
        Assert.False(MongoSpanRules.IsRetry(Failed("insert", 1), "insert", null));
        Assert.True(MongoSpanRules.IsRetry(Failed("commitTransaction", 1, true), "commitTransaction", Next("commitTransaction", 1, true)));
        Assert.True(MongoSpanRules.IsRetry(Failed("find", null), "find", null));
        Assert.False(MongoSpanRules.IsRetry(new MongoCommandEntry(owner, "find"), "find", null));
        Assert.True(MongoSpanRules.IsRetry(new MongoCommandEntry(owner, "insert") { TxnNumber = 4, WriteConcernCode = 64 }, "insert", Next("insert", 4)));
    }

    [Fact]
    public void Open_Requests_Are_Forgotten_When_The_Operation_Ends()
    {
        using var p = Build();
        var driver = new FakeMongoDriver();
        using (driver.Operation("find"))
        {
            MongoCommandEvents.Started(new MongoStartedCommand { CommandName = "find", Database = "shop", RequestId = 99, Client = driver.Client });
            using var command = FakeMongoDriver.Source.StartActivity(ActivityKind.Client,
                tags: new List<KeyValuePair<string, object?>> { new("db.command.name", "find"), new("db.namespace", "shop") }, name: "find");
            Assert.Equal(1, MongoCommandEvents.OpenRequests);
        }

        Assert.Equal(0, MongoCommandEvents.OpenRequests);
    }

    // ── review fixes of 2026-12-11 (M1–M5, L1, L4, L5) ───────────────────

    [Fact]
    public void A_Start_Step_That_Throws_Keeps_A_Command_Span_From_Export_And_Warns_Once()
    {
        var diagnostics = new TestDiagnostics();
        var processor = new SanitizingProcessor(diagnostics.Sink)
        {
            MongoRules = true,
            MongoStart = _ => throw new InvalidOperationException("boom"),
        };
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s.Name == MongoSpanRules.Source,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        var driver = new FakeMongoDriver { Client = null };
        using var op = driver.Operation("find");
        processor.OnStart(op!);
        Assert.True(op!.Recorded);

        using var command = FakeMongoDriver.Source.StartActivity(ActivityKind.Client,
            tags: new List<KeyValuePair<string, object?>> { new("db.command.name", "find"), new("db.namespace", "shop") }, name: "find");
        processor.OnStart(command!);
        Assert.False(command!.Recorded);
        Assert.Single(diagnostics.Lines, l => l.Contains("could not be classified", StringComparison.Ordinal));
    }

    [Fact]
    public void Strip_Removes_The_Driver_Exception_Detail_And_Session_Id_From_MongoDB_Spans_Only()
    {
        using var listener = new ActivityListener
        {
            ShouldListenTo = _ => true,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        using var other = new ActivitySource("mt9-review-other");
        foreach (var source in new[] { FakeMongoDriver.Source, other })
        {
            using var span = source.StartActivity("x")!;
            span.SetTag("exception.message", "secret-value");
            span.SetTag("exception.stacktrace", "at X");
            span.SetTag("db.mongodb.lsid", "{ id: 1 }");
            DbSpanRules.Strip(span);
            var mongo = source == FakeMongoDriver.Source;
            // The exception detail is stripped from every span Strip sees; the session id from MongoDB spans only.
            Assert.Null(span.GetTagItem("exception.message"));
            Assert.Null(span.GetTagItem("exception.stacktrace"));
            Assert.Equal(mongo, span.GetTagItem("db.mongodb.lsid") is null);
        }
    }

    [Fact]
    public void A_Sql_Lease_Does_Not_Listen_To_The_MongoDB_Driver_Source()
    {
        using (var sql = DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter }))
        {
            Assert.False(sql.Recorder.ListensToMongo);
            using (var mongo = DbOperationDuration.Acquire(new[] { MongoSpanRules.Source }))
            {
                Assert.True(sql.Recorder.ListensToMongo);
            }

            Assert.False(sql.Recorder.ListensToMongo);
        }
    }

    [Fact]
    public void Without_The_Package_A_Self_Subscribed_Driver_Source_Keeps_The_Upstream_Spans()
    {
        var exported = new List<Activity>();
        var diagnostics = new TestDiagnostics();
        var logs = new FailureHelperTests.RecordProvider();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        services.AddLogging(b => b.AddProvider(logs));
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "mt9-svc";
            o.OtelCollectorEndpoint = "http://127.0.0.1:4317";
            o.PrometheusMetricsPort = 0;
        });
        services.ConfigureOpenTelemetryTracerProvider(b => b.AddSource(MongoSpanRules.Source).AddInMemoryExporter(exported));
        using var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();
        provider.GetRequiredService<MeterProvider>();

        var driver = new FakeMongoDriver { Client = null };
        var op = driver.Operation("find");
        var command = driver.Command(new FakeMongoDriver.Cmd { FailCode = 2 });
        FakeMongoDriver.Fail(op, exceptionType: null);
        op!.Dispose();
        provider.GetRequiredService<TracerProvider>().ForceFlush();

        Assert.True(command!.Recorded);
        Assert.Contains(exported, a => ReferenceEquals(a, command));
        Assert.Equal("find shop.items", op.DisplayName);
        Assert.Equal("find shop.items", op.GetTagItem("db.operation.summary"));
        Assert.Equal(ActivityStatusCode.Error, op.Status);
        Assert.Null(op.GetTagItem("error.type"));
        Assert.Equal("command failed: secret-value", command.GetTagItem("exception.message"));
        Assert.Null(MongoSpanRules.StateOf(op));
        Assert.Empty(logs.Records(DbExceptionLog.MongoCategory));
        Assert.DoesNotContain(diagnostics.Lines, l => l.Contains("MongoDB", StringComparison.Ordinal));
        Assert.Null(provider.GetService<MongoRulesMarker>());
    }

    [Fact]
    public void With_The_Package_The_Marker_Is_Registered()
    {
        using var p = Build();
        Assert.NotNull(p.Provider.GetService<MongoRulesMarker>());
    }

    [Fact]
    public void Open_Requests_Are_Counted_And_An_Overflow_Is_Reported_Once()
    {
        var owner = new MongoActivityState(new Activity("op"), MongoSpanKind.Operation);
        for (var i = 0; i <= MongoCommandEvents.MaxRequests; i++)
        {
            MongoCommandEvents.Track(i, new MongoCommandEntry(owner, "insert"));
        }

        Assert.Equal(MongoCommandEvents.MaxRequests, MongoCommandEvents.OpenRequests);
        MongoCommandEvents.Forget(0);
        MongoCommandEvents.Forget(0);
        Assert.Equal(MongoCommandEvents.MaxRequests - 1, MongoCommandEvents.OpenRequests);
        var diagnostics = new TestDiagnostics();
        MongoCommandEvents.ReportFailures(diagnostics.Sink);
        MongoCommandEvents.ReportFailures(diagnostics.Sink);
        Assert.Single(diagnostics.Lines, l => l.Contains("more commands were open", StringComparison.Ordinal));
    }

    [Fact]
    public void A_Swallowed_Subscriber_Exception_Is_Reported_Once_With_Its_Type_Only()
    {
        MongoCommandEvents.MarkSubscriberFailed(new InvalidOperationException("secret-value"));
        MongoCommandEvents.MarkSubscriberFailed(new FormatException());
        var diagnostics = new TestDiagnostics();
        MongoCommandEvents.ReportFailures(diagnostics.Sink);
        var line = Assert.Single(diagnostics.Lines, l => l.Contains("command event could not be read", StringComparison.Ordinal));
        Assert.Contains("InvalidOperationException", line, StringComparison.Ordinal);
        Assert.DoesNotContain("secret-value", line, StringComparison.Ordinal);
    }

    [Fact]
    public void Clients_With_One_Address_And_Different_Options_Give_The_Defaults()
    {
        MongoCommandEvents.RegisterClient(new MongoClientInfo("db.example.com", null, metricTarget: false));
        Assert.False(MongoCommandEvents.SingleClient(out var ambiguous)!.MetricTarget);
        Assert.False(ambiguous);
        MongoCommandEvents.RegisterClient(new MongoClientInfo("db.example.com", null, metricTarget: true));
        var client = MongoCommandEvents.SingleClient(out ambiguous);
        Assert.True(ambiguous);
        Assert.True(client!.MetricTarget);
        Assert.Equal("db.example.com", client.Address);
        MongoCommandEvents.RegisterClient(new MongoClientInfo("other.example.com", null, metricTarget: true));
        Assert.Null(MongoCommandEvents.SingleClient());
    }

    [Fact]
    public void Ambiguous_Client_Options_Are_Reported_Once_For_A_Call_Without_Command()
    {
        using var p = Build();
        MongoCommandEvents.RegisterClient(new MongoClientInfo("db.example.com", null, metricTarget: false));
        MongoCommandEvents.RegisterClient(new MongoClientInfo("db.example.com", null, metricTarget: true));
        var driver = new FakeMongoDriver();
        var op = driver.Operation("find");
        FakeMongoDriver.Fail(op, "System.TimeoutException");
        op!.Dispose();

        Assert.Equal("db.example.com", Assert.Single(p.Spans()).GetTagItem("server.address"));
        Assert.Equal("items", Assert.Single(p.Points()).Tags["db.collection.name"]);
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("different settings-extension options", StringComparison.Ordinal));
    }
}
