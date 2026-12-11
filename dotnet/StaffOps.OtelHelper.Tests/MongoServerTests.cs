using System.Diagnostics;
using MongoDB.Bson;
using MongoDB.Driver;
using StaffOps.OtelHelper.Logging;
using StaffOps.OtelHelper.Mongo;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Skipped unless <c>PARITY_MONGO_URI</c> is set (a single-member replica set started with
/// <c>--setParameter enableTestCommands=1</c>, the CI step <c>.github/actions/mongo</c>); with
/// <c>PARITY_REQUIRE_MONGO</c> set a missing URI fails the test instead (parity/README.md).
/// </summary>
public sealed class MongoFactAttribute : FactAttribute
{
    public const string Variable = "PARITY_MONGO_URI";

    public MongoFactAttribute()
    {
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable(Variable)) && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("PARITY_REQUIRE_MONGO")))
        {
            Skip = $"{Variable} is not set (the CI mongo step sets it)";
        }
    }
}

/// <summary>
/// Task MT9b (specs/mongodb-instrumentation, design MG-D7; MG1–MG6, MG8) against a real replica set:
/// MongoDB.Driver through <c>AddOtelHelper</c> + <c>AddOtelHelperMongo</c> and a client configured
/// with <c>WithOtelHelper()</c>. Set-up (seed, failpoints) runs on an uninstrumented client before the
/// pipeline is built, and failpoints target the test client's application name.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class MongoServerTests : IDisposable
{
    private const string Db = "mt9b_mongo";
    private const string BulkException = "MongoDB.Driver.Core.Operations.MongoBulkWriteOperationException";

    private readonly MongoClient? _admin;

    public MongoServerTests()
    {
        MongoCommandEvents.ResetForTests();
        if (Environment.GetEnvironmentVariable(MongoFactAttribute.Variable) is { Length: > 0 } uri)
        {
            _admin = new MongoClient(uri);
            FailPointOff();
            _admin.DropDatabase(Db);
            _admin.GetDatabase(Db).CreateCollection("items");
        }
    }

    public void Dispose()
    {
        if (_admin is not null)
        {
            FailPointOff();
            _admin.DropDatabase(Db);
            _admin.Dispose();
        }

        MongoCommandEvents.ResetForTests();
        Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", null);
    }

    private static string Uri()
    {
        var uri = Environment.GetEnvironmentVariable(MongoFactAttribute.Variable);
        Assert.False(string.IsNullOrEmpty(uri), $"{MongoFactAttribute.Variable} is required (PARITY_REQUIRE_MONGO is set)");
        return uri!;
    }

    private IMongoCollection<BsonDocument> AdminItems(string name = "items") => _admin!.GetDatabase(Db).GetCollection<BsonDocument>(name);

    private void Seed(params int[] ids) => AdminItems().InsertMany(ids.Select(i => new BsonDocument("_id", i)));

    private void FailPoint(string app, BsonDocument data, BsonValue? mode = null)
    {
        data["appName"] = app;
        _admin!.GetDatabase("admin").RunCommand<BsonDocument>(new BsonDocument
        {
            { "configureFailPoint", "failCommand" }, { "mode", mode ?? new BsonDocument("times", 1) }, { "data", data },
        });
    }

    private void FailPointOff()
        => _admin!.GetDatabase("admin").RunCommand<BsonDocument>(new BsonDocument { { "configureFailPoint", "failCommand" }, { "mode", "off" } });

    private static MongoClientSettings Settings(string app, bool extension = true)
    {
        var settings = MongoClientSettings.FromConnectionString(Uri());
        settings.ApplicationName = app;
        return extension ? settings.WithOtelHelper() : settings;
    }

    private static IMongoCollection<BsonDocument> Items(IMongoClient client, string name = "items") => client.GetDatabase(Db).GetCollection<BsonDocument>(name);

    private static void AssertUnset(Activity span)
    {
        Assert.Equal(ActivityStatusCode.Unset, span.Status);
        Assert.Null(span.GetTagItem("error.type"));
    }

    private static void AssertFailed(Activity span, string errorType, string? code)
    {
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Null(span.StatusDescription);
        Assert.Equal(errorType, span.GetTagItem("error.type"));
        Assert.Equal(code, span.GetTagItem("db.response.status_code"));
        Assert.Null(span.GetTagItem("exception.message"));
        Assert.Null(span.GetTagItem("exception.type"));
        MongoSpanRulesTests.AssertTypeOnlyExceptionEvents(span);
    }

    /// <summary>The span and record describe the error the caller caught (MG-D7 item 1, r4.4).</summary>
    private static void AssertDescribes(Activity span, FailureHelperTests.LogEntry record, Exception caught)
    {
        var culture = System.Globalization.CultureInfo.InvariantCulture;
        switch (caught)
        {
            case MongoBulkWriteException<BsonDocument> bulk:
                var code = bulk.WriteErrors.OrderBy(e => e.Index).First().Code.ToString(culture);
                AssertFailed(span, code, code);
                break;
            case MongoCommandException command:
                AssertFailed(span, command.Code.ToString(culture), command.Code.ToString(culture));
                Assert.Equal(caught.GetType().FullName, record.Attributes["exception.type"]);
                Assert.Equal(caught.Message, record.Message);
                break;
            default:
                Assert.Fail("unexpected exception " + caught.GetType().FullName);
                break;
        }
    }

    // ── one span per call ────────────────────────────────────────────────

    [MongoFact]
    public void Find_Is_One_Operation_Span_Without_Command_Span_With_Its_Point_And_Exemplar()
    {
        Seed(1, 2, 3);
        var settings = Settings("mt9b-find");
        var expected = MongoConfiguredAddress.Of(settings).Address;
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(settings))
        {
            using var cursor = Items(client).Find(FilterDefinition<BsonDocument>.Empty, new FindOptions { BatchSize = 2 }).ToCursor();
            Assert.True(cursor.MoveNext());
        }

        var spans = p.Spans();
        var span = spans[0];
        Assert.Equal("find items", span.DisplayName);
        Assert.Equal(MongoSpanRules.Source, span.Source.Name);
        Assert.Equal(ActivityKind.Client, span.Kind);
        AssertUnset(span);
        Assert.NotNull(expected);
        Assert.Equal(expected, span.GetTagItem("server.address"));
        Assert.Equal("find", span.GetTagItem("db.operation.name"));
        Assert.NotNull(span.GetTagItem("db.mongodb.cursor_id"));
        Assert.NotNull(span.GetTagItem("network.peer.address"));
        Assert.All(spans, s => Assert.Null(s.GetTagItem("db.command.name")));
        Assert.DoesNotContain(spans, s => s.DisplayName is "killCursors" or "endSessions" || s.DisplayName.StartsWith("killCursors", StringComparison.Ordinal));
        var point = Assert.Single(p.Points(), x => (string?)x.Tags["db.operation.name"] == "find");
        Assert.Equal(new[] { span.SpanId }, point.Exemplars);
        Assert.Empty(p.Records());
    }

    [MongoFact]
    public void Retried_Find_Is_One_Unset_Span_With_One_Attempt_Event()
    {
        Seed(1);
        FailPoint("mt9b-retry", new BsonDocument { { "failCommands", new BsonArray { "find" } }, { "errorCode", 6 } });
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-retry")))
        {
            Assert.NotNull(Items(client).Find(new BsonDocument("_id", 1)).FirstOrDefault());
        }

        var span = Assert.Single(p.Spans());
        AssertUnset(span);
        var e = Assert.Single(span.Events);
        Assert.Equal(MongoSpanRules.AttemptEventName, e.Name);
        Assert.Equal("6", e.Tags.Single(t => t.Key == "error.type").Value);
        Assert.Empty(p.Records());
    }

    [MongoFact]
    public void Duplicate_Key_Is_Error_11000_With_One_Record()
    {
        Seed(1);
        using var p = MongoSpanRulesTests.Build();
        MongoWriteException caught;
        using (var client = new MongoClient(Settings("mt9b-dup")))
        {
            caught = Assert.Throws<MongoWriteException>(() => Items(client).InsertOne(new BsonDocument("_id", 1)));
        }

        var span = Assert.Single(p.Spans());
        Assert.Equal("insert items", span.DisplayName);
        AssertFailed(span, "11000", "11000");
        MongoSpanRulesTests.AssertExceptionEvent(span, BulkException);
        Assert.Equal(caught.WriteError.Code.ToString(System.Globalization.CultureInfo.InvariantCulture), span.GetTagItem("error.type"));
        var record = Assert.Single(p.Records());
        Assert.Contains("E11000", record.Message, StringComparison.Ordinal);
        Assert.Equal(BulkException, record.Attributes["exception.type"]);
        Assert.Equal(span.SpanId.ToHexString(), record.Attributes[DbExceptionLog.SpanIdKey]);
        Assert.Equal("11000", Assert.Single(p.Points()).Tags["error.type"]);
    }

    [MongoFact]
    public void Bulk_Names_Follow_The_Request_Types_And_Batch_Size_Counts_Requests()
    {
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-bulk")))
        {
            var items = Items(client);
            items.BulkWrite(new WriteModel<BsonDocument>[] { new InsertOneModel<BsonDocument>(new BsonDocument("_id", 1)), new InsertOneModel<BsonDocument>(new BsonDocument("_id", 2)) });
            items.BulkWrite(new WriteModel<BsonDocument>[]
            {
                new InsertOneModel<BsonDocument>(new BsonDocument("_id", 3)),
                new UpdateOneModel<BsonDocument>(new BsonDocument("_id", 3), new BsonDocument("$set", new BsonDocument("n", 1))),
            });
        }

        var spans = p.Spans();
        Assert.Equal(new[] { "insert items", "bulkWrite items" }, spans.Select(s => s.DisplayName));
        Assert.Null(spans[0].GetTagItem("db.operation.batch.size"));
        Assert.Equal(2, spans[1].GetTagItem("db.operation.batch.size"));
        Assert.All(spans, AssertUnset);
    }

    [MongoFact]
    public void Caller_Driven_GetMore_Is_A_Promoted_Sibling_With_The_Cursor_Id()
    {
        Seed(1, 2, 3);
        using var p = MongoSpanRulesTests.Build();
        using var app = new System.Diagnostics.ActivitySource("mt9-svc");
        using (var client = new MongoClient(Settings("mt9b-getmore")))
        using (var parent = app.StartActivity("app"))
        {
            using var cursor = Items(client).Find(FilterDefinition<BsonDocument>.Empty, new FindOptions { BatchSize = 1 }).ToCursor();
            while (cursor.MoveNext())
            {
            }
        }

        var spans = p.Spans();
        Assert.Equal("find items", spans[0].DisplayName);
        var getMores = spans.Where(s => s.DisplayName == "getMore items").ToList();
        Assert.NotEmpty(getMores);
        Assert.All(getMores, s =>
        {
            Assert.Equal(spans[0].ParentSpanId, s.ParentSpanId);
            Assert.Equal(spans[0].GetTagItem("db.mongodb.cursor_id"), s.GetTagItem("db.mongodb.cursor_id"));
            Assert.Equal("getMore", s.GetTagItem("db.operation.name"));
            AssertUnset(s);
        });
    }

    [MongoFact]
    public void Unsampled_GetMore_Is_Not_Exported_But_Has_Its_Point()
    {
        Seed(1, 2);
        using var p = MongoSpanRulesTests.Build(sampler: "always_off");
        using (var client = new MongoClient(Settings("mt9b-unsampled-getmore")))
        {
            using var cursor = Items(client).Find(FilterDefinition<BsonDocument>.Empty, new FindOptions { BatchSize = 1 }).ToCursor();
            while (cursor.MoveNext())
            {
            }
        }

        Assert.Empty(p.Spans());
        var points = p.Points();
        Assert.Contains(points, x => (string?)x.Tags["db.operation.name"] == "getMore" && (string?)x.Tags["db.collection.name"] == "items");
    }

    [MongoFact]
    public void Change_Stream_Resume_Failed_GetMore_Has_One_Record_And_The_Resume_Is_A_New_Span()
    {
        FailPoint("mt9b-stream", new BsonDocument { { "failCommands", new BsonArray { "getMore" } }, { "errorCode", 43 } });
        using var p = MongoSpanRulesTests.Build();
        var change = false;
        using (var client = new MongoClient(Settings("mt9b-stream")))
        {
            var items = Items(client);
            using var stream = items.Watch(new ChangeStreamOptions { MaxAwaitTime = TimeSpan.FromMilliseconds(200) });
            items.InsertOne(new BsonDocument("_id", 1));
            var deadline = DateTime.UtcNow.AddSeconds(30);
            while (!change && DateTime.UtcNow < deadline && stream.MoveNext())
            {
                change = stream.Current.Any();
            }
        }

        Assert.True(change);
        var spans = p.Spans();
        var failed = Assert.Single(spans, s => s.DisplayName == "getMore items" && s.Status == ActivityStatusCode.Error);
        AssertFailed(failed, "43", "43");
        Assert.True(spans.Count(s => s.DisplayName == "aggregate items") >= 2, string.Join(", ", spans.Select(s => s.DisplayName)));
        Assert.Single(p.Records());
    }

    [MongoFact]
    public void Client_Bulk_Write_Is_BulkWrite_Admin_And_Reports_The_Lowest_Index_Code()
    {
        _admin!.GetDatabase(Db).CreateCollection("items2", new CreateCollectionOptions<BsonDocument>
        {
            Validator = new BsonDocument("$jsonSchema", new BsonDocument("required", new BsonArray { "x" })),
        });
        Seed(1);
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-client-bulk")))
        {
            client.BulkWrite(new BulkWriteModel[]
            {
                new BulkWriteInsertOneModel<BsonDocument>($"{Db}.items", new BsonDocument("_id", 7)),
                new BulkWriteInsertOneModel<BsonDocument>($"{Db}.items2", new BsonDocument { { "_id", 7 }, { "x", 1 } }),
            });
            Assert.Throws<ClientBulkWriteException>(() => client.BulkWrite(new BulkWriteModel[]
            {
                new BulkWriteInsertOneModel<BsonDocument>($"{Db}.items2", new BsonDocument("_id", 5)),
                new BulkWriteInsertOneModel<BsonDocument>($"{Db}.items", new BsonDocument("_id", 1)),
            }, new ClientBulkWriteOptions { IsOrdered = false }));
        }

        var spans = p.Spans();
        Assert.Equal(new[] { "bulkWrite admin", "bulkWrite admin" }, spans.Select(s => s.DisplayName));
        Assert.All(spans, s => Assert.Null(s.GetTagItem("db.collection.name")));
        AssertUnset(spans[0]);
        Assert.Equal(2, spans[0].GetTagItem("db.operation.batch.size"));
        AssertFailed(spans[1], "121", "121");
    }

    // ── the error rules of MG-D7 item 1 against the server ───────────────

    [MongoFact]
    public void Unordered_Insert_Duplicate_Then_Update_Is_11000_Outside_And_Inside_A_Transaction()
    {
        Seed(1);
        using var p = MongoSpanRulesTests.Build();
        var models = new WriteModel<BsonDocument>[]
        {
            new InsertOneModel<BsonDocument>(new BsonDocument("_id", 1)),
            new UpdateOneModel<BsonDocument>(new BsonDocument("_id", 1), new BsonDocument("$set", new BsonDocument("n", 1))),
        };
        Exception outside, inside;
        using (var client = new MongoClient(Settings("mt9b-unordered")))
        {
            var items = Items(client);
            outside = Assert.Throws<MongoBulkWriteException<BsonDocument>>(() => items.BulkWrite(models, new BulkWriteOptions { IsOrdered = false }));
            using var session = client.StartSession();
            session.StartTransaction();
            // In a transaction the server aborts it at the write error, so the update may fail as a command.
            inside = Assert.ThrowsAny<MongoException>(() => items.BulkWrite(session, models, new BulkWriteOptions { IsOrdered = false }));
            session.AbortTransaction();
        }

        Assert.Equal(11000, ((MongoBulkWriteException<BsonDocument>)outside).WriteErrors[0].Code);
        var bulks = p.Spans().Where(s => s.DisplayName == "bulkWrite items").ToList();
        var records = p.Records();
        Assert.Equal(2, bulks.Count);
        Assert.Equal(2, records.Count);
        AssertDescribes(bulks[0], records[0], outside);
        AssertDescribes(bulks[1], records[1], inside);
    }

    [MongoFact]
    public void Failpoint_On_The_Update_Reports_The_Error_The_Caller_Catches()
    {
        Seed(1);
        FailPoint("mt9b-update-fail", new BsonDocument { { "failCommands", new BsonArray { "update" } }, { "errorCode", 2 } });
        using var p = MongoSpanRulesTests.Build();
        Exception caught;
        using (var client = new MongoClient(Settings("mt9b-update-fail")))
        {
            caught = Assert.ThrowsAny<MongoException>(() => Items(client).BulkWrite(new WriteModel<BsonDocument>[]
            {
                new InsertOneModel<BsonDocument>(new BsonDocument("_id", 1)),
                new UpdateOneModel<BsonDocument>(new BsonDocument("_id", 1), new BsonDocument("$set", new BsonDocument("n", 1))),
            }, new BulkWriteOptions { IsOrdered = false }));
        }

        AssertDescribes(Assert.Single(p.Spans()), Assert.Single(p.Records()), caught);
    }

    [MongoFact]
    public void Retried_Insert_Batch_Gives_One_Attempt_Event_And_Keeps_The_Write_Error()
    {
        Seed(1);
        FailPoint("mt9b-retried-insert", new BsonDocument
        {
            { "failCommands", new BsonArray { "insert" } }, { "errorCode", 6 }, { "errorLabels", new BsonArray { "RetryableWriteError" } },
        });
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-retried-insert")))
        {
            Assert.Throws<MongoBulkWriteException<BsonDocument>>(() => Items(client).InsertMany(new[] { new BsonDocument("_id", 1) }));
        }

        var span = Assert.Single(p.Spans());
        AssertFailed(span, "11000", "11000");
        Assert.Single(MongoSpanRulesTests.Attempts(span));
    }

    [MongoFact]
    public void C1_A_Client_Without_The_Extension_Reports_The_Exception_Type_And_No_Code()
    {
        Seed(1);
        FailPoint("mt9b-c1", new BsonDocument
        {
            { "failCommands", new BsonArray { "insert" } }, { "errorCode", 6 }, { "errorLabels", new BsonArray { "RetryableWriteError" } },
        });
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-c1", extension: false)))
        {
            Assert.Throws<MongoBulkWriteException<BsonDocument>>(() => Items(client).InsertMany(new[] { new BsonDocument("_id", 1) }));
        }

        var span = Assert.Single(p.Spans());
        AssertFailed(span, BulkException, null);
        Assert.Null(span.GetTagItem("server.address"));
        Assert.Contains(p.Diagnostics.Lines, l => l.Contains("settings extension", StringComparison.Ordinal));
    }

    // ── transactions ─────────────────────────────────────────────────────

    private static void InsertInTransaction(IMongoClient client, int id, bool commit = true)
    {
        using var session = client.StartSession();
        session.StartTransaction();
        Items(client).InsertOne(session, new BsonDocument("_id", id));
        if (commit)
        {
            session.CommitTransaction();
        }
        else
        {
            session.AbortTransaction();
        }
    }

    [MongoFact]
    public void Transaction_Span_Parents_The_Operations_Without_A_Database_System()
    {
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-tx")))
        {
            InsertInTransaction(client, 1);
            InsertInTransaction(client, 2, commit: false);
        }

        var spans = p.Spans();
        Assert.Contains(spans, s => s.DisplayName == "commitTransaction admin");
        Assert.Contains(spans, s => s.DisplayName == "abortTransaction admin");
        var transactions = spans.Where(s => s.DisplayName == "transaction").ToList();
        Assert.NotEmpty(transactions);
        Assert.All(transactions, t => Assert.Null(t.GetTagItem("db.system.name")));
        // Owner ruling 2026-12-11 (run mt7a): INTERNAL, so no service-graph edge to an `unknown` node; Ok mapped to Unset.
        Assert.All(transactions, t => Assert.Equal(ActivityKind.Internal, t.Kind));
        Assert.All(transactions, t => Assert.Equal(ActivityStatusCode.Unset, t.Status));
        var insert = spans.First(s => s.DisplayName == "insert items");
        Assert.Contains(transactions, t => t.SpanId == insert.ParentSpanId);
        Assert.All(spans.Where(s => s.DisplayName != "transaction"), AssertUnset);
        Assert.Empty(p.Records());
    }

    [MongoFact]
    public void Failed_Sensitive_Command_Has_The_Peer_And_A_Type_Only_Exception_Event()
    {
        FailPoint("mt9e-sensitive", new BsonDocument { { "failCommands", new BsonArray { "createUser" } }, { "errorCode", 2 } });
        var settings = Settings("mt9e-sensitive");
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(settings))
        {
            Assert.Throws<MongoCommandException>(() => client.GetDatabase(Db).RunCommand<BsonDocument>(new BsonDocument
            {
                { "createUser", "mt9e_user" }, { "pwd", "test-only" }, { "roles", new BsonArray() },
            }));
        }

        var span = Assert.Single(p.Spans(), s => (string?)s.GetTagItem("db.operation.name") == "createUser");
        AssertFailed(span, "MongoDB.Driver.MongoCommandException", null);
        MongoSpanRulesTests.AssertExceptionEvent(span, "MongoDB.Driver.MongoCommandException");
        // Review L2 (run mt7a): the started event's connection gives the peer, as the command span does elsewhere.
        Assert.NotNull(span.GetTagItem("network.peer.address"));
        Assert.NotNull(span.GetTagItem("network.peer.port"));
        Assert.Equal(MongoConfiguredAddress.Of(settings).Address, span.GetTagItem("server.address"));
    }

    [MongoFact]
    public void Failed_Commit_Is_An_Error_With_Its_Record()
    {
        FailPoint("mt9b-commit-fail", new BsonDocument { { "failCommands", new BsonArray { "commitTransaction" } }, { "errorCode", 2 } });
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-commit-fail")))
        {
            Assert.ThrowsAny<MongoException>(() => InsertInTransaction(client, 1));
        }

        var commit = Assert.Single(p.Spans(), s => s.DisplayName == "commitTransaction admin");
        AssertFailed(commit, "2", "2");
        Assert.Single(p.Records());
    }

    [MongoFact]
    public void Commit_With_A_Write_Concern_Error_Fails_From_The_Reply()
    {
        FailPoint("mt9b-commit-wce", new BsonDocument
        {
            { "failCommands", new BsonArray { "commitTransaction" } },
            { "writeConcernError", new BsonDocument { { "code", 64 }, { "errmsg", "waiting for replication timed out" } } },
        });
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-commit-wce")))
        {
            Assert.ThrowsAny<MongoWriteConcernException>(() => InsertInTransaction(client, 1));
        }

        var commit = Assert.Single(p.Spans(), s => s.DisplayName == "commitTransaction admin");
        AssertFailed(commit, "64", "64");
        var record = Assert.Single(p.Records());
        Assert.Equal("waiting for replication timed out", record.Message);
        Assert.Equal(MongoSpanRules.WriteConcernException, record.Attributes["exception.type"]);
    }

    [MongoFact]
    public void Commit_Write_Concern_Error_Recovered_By_A_Retry_Is_Unset()
    {
        FailPoint("mt9b-commit-retry", new BsonDocument
        {
            { "failCommands", new BsonArray { "commitTransaction" } },
            { "writeConcernError", new BsonDocument { { "code", 91 }, { "errmsg", "shutting down" } } },
            { "errorLabels", new BsonArray { "RetryableWriteError" } },
        });
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-commit-retry")))
        {
            InsertInTransaction(client, 1);
        }

        // From MongoDB.Driver 3.8 the commit retry runs inside one operation (CoreSession.cs 275-290 and 531-541
        // at v3.9.0): one span, Unset; a write-concern error reply gives no attempt event (MG-D2).
        var commit = Assert.Single(p.Spans(), s => s.DisplayName == "commitTransaction admin");
        AssertUnset(commit);
        Assert.Empty(commit.Events);
        Assert.Empty(p.Records());
    }

    // ── sampling, cancellation, timeouts ─────────────────────────────────

    [MongoFact]
    public void Unsampled_Failure_Keeps_Its_Record_And_Point()
    {
        FailPoint("mt9b-unsampled", new BsonDocument { { "failCommands", new BsonArray { "find" } }, { "errorCode", 2 } });
        using var p = MongoSpanRulesTests.Build(sampler: "always_off");
        using (var client = new MongoClient(Settings("mt9b-unsampled")))
        {
            Assert.ThrowsAny<MongoException>(() => Items(client).Find(new BsonDocument("_id", 1)).FirstOrDefault());
        }

        Assert.Empty(p.Spans());
        var record = Assert.Single(p.Records());
        Assert.Equal("00", record.Attributes[DbExceptionLog.TraceFlagsKey]);
        Assert.Equal("2", record.Attributes["error.type"]);
        var point = Assert.Single(p.Points());
        Assert.Equal("2", point.Tags["error.type"]);
        Assert.Empty(point.Exemplars);
    }

    [MongoFact]
    public void Caller_Cancellation_Is_Not_A_Failure()
    {
        Seed(1);
        FailPoint("mt9b-cancel", new BsonDocument
        {
            { "failCommands", new BsonArray { "find" } }, { "blockConnection", true }, { "blockTimeMS", 2000 },
        });
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-cancel")))
        {
            using var cts = new CancellationTokenSource(TimeSpan.FromMilliseconds(200));
            Assert.ThrowsAny<OperationCanceledException>(() => Items(client).Find(new BsonDocument("_id", 1)).FirstOrDefault(cts.Token));
        }

        var span = Assert.Single(p.Spans(), s => s.DisplayName == "find items");
        AssertUnset(span);
        Assert.Empty(p.Records());
    }

    [MongoFact]
    public void Server_Time_Limit_Is_A_Failure_With_Code_50()
    {
        FailPoint("mt9b-maxtime", new BsonDocument { { "failCommands", new BsonArray { "find" } }, { "errorCode", 50 } });
        using var p = MongoSpanRulesTests.Build();
        using (var client = new MongoClient(Settings("mt9b-maxtime")))
        {
            Assert.ThrowsAny<MongoException>(() => Items(client).Find(new BsonDocument("_id", 1)).FirstOrDefault());
        }

        AssertFailed(Assert.Single(p.Spans()), "50", "50");
        Assert.Single(p.Records());
    }
}
