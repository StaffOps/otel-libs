using System.Diagnostics;
using System.Globalization;
using System.Reflection;
using System.Text.Json.Nodes;
using Microsoft.Extensions.DependencyInjection;
using MongoDB.Bson;
using MongoDB.Driver;
using OpenTelemetry;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Mongo;
using LogLevel = Microsoft.Extensions.Logging.LogLevel;

namespace StaffOps.OtelHelper.ParityDriver;

/// <summary>
/// Kind <c>mongo_command</c> (specs/mongodb-instrumentation design MG-D8, task MT9c; format, order and
/// scenarios: parity/README.md "mongo_command"). Readers: spans through a start-order processor on the
/// helper's tracer provider, kept when they end recorded with <c>db.system.name</c> (the driver's operation
/// spans and the promoted spans of MG-D7: command spans have <c>Recorded</c> cleared, the transaction pseudo
/// span loses <c>db.system.name</c>); records through an <see cref="Microsoft.Extensions.Logging.ILoggerProvider"/>
/// on the host's logger factory, category <c>StaffOps.OtelHelper.Mongo</c>, the context from the record's
/// <c>span_id</c> transport attribute (what the helper's correlation processor and stdout line read); the
/// metric through an in-memory reader on the installed <c>MeterProvider</c> (the <c>scope_filter</c> seam),
/// collected once at step 4.
/// </summary>
internal static partial class CaseKinds
{
    private const string MgDatabase = "parity_mongo";
    private const string MgCollection = "items";
    private const string MgCollection2 = "items2";
    private const string MgInstrument = "db.client.operation.duration";
    private const string MgCursorKey = "db.mongodb.cursor_id";

    /// <summary>The record attributes that carry the span context (DbExceptionLog transport keys), not record attributes.</summary>
    private static readonly HashSet<string> MgTransportKeys = new(StringComparer.Ordinal)
    {
        "trace_id", "span_id", "otelhelper.event_time", "otelhelper.trace_flags", "{OriginalFormat}",
    };

    /// <summary>
    /// <see cref="ChangeStreamOptions.BatchSize"/> rejects 0 (<c>Ensure.IsNullOrGreaterThanZero</c>), but the
    /// scenario needs an empty first batch on the first and the resumed aggregate, as the other runners send
    /// <c>cursor: {batchSize: 0}</c>. The field is copied unchecked to the change-stream operation and its
    /// aggregate, which accept 0 (MongoDB.Driver 3.x <c>ChangeStreamHelper.cs</c>, <c>AggregateOperation.cs</c>).
    /// </summary>
    private static readonly FieldInfo? ChangeStreamBatchSizeField =
        typeof(ChangeStreamOptions).GetField("_batchSize", BindingFlags.Instance | BindingFlags.NonPublic);

    /// <summary>All activities of the driver's source, in start order.</summary>
    private sealed class MongoStartOrder : BaseProcessor<Activity>
    {
        private readonly List<Activity> _started = new();

        public int Count
        {
            get
            {
                lock (_started)
                {
                    return _started.Count;
                }
            }
        }

        public override void OnStart(Activity data)
        {
            if (data.Source.Name == OtelMongoExtensions.ActivitySourceName)
            {
                lock (_started)
                {
                    _started.Add(data);
                }
            }
        }

        public Activity[] Started()
        {
            lock (_started)
            {
                return _started.ToArray();
            }
        }
    }

    private sealed record MongoLogRecord(string Category, LogLevel Level, string Body, List<KeyValuePair<string, object?>> Attributes);

    /// <summary>The records of the package scope's logger, in emit order.</summary>
    private sealed class MongoRecordCapture : Microsoft.Extensions.Logging.ILoggerProvider
    {
        private readonly List<MongoLogRecord> _records = new();

        public Microsoft.Extensions.Logging.ILogger CreateLogger(string categoryName) => new Logger(this, categoryName);

        public void Dispose()
        {
        }

        public MongoLogRecord[] Records()
        {
            lock (_records)
            {
                return _records.ToArray();
            }
        }

        private void Add(MongoLogRecord record)
        {
            lock (_records)
            {
                _records.Add(record);
            }
        }

        private sealed class Logger : Microsoft.Extensions.Logging.ILogger
        {
            private readonly MongoRecordCapture _owner;
            private readonly string _category;

            public Logger(MongoRecordCapture owner, string category)
            {
                _owner = owner;
                _category = category;
            }

            public IDisposable? BeginScope<TState>(TState state)
                where TState : notnull => null;

            public bool IsEnabled(LogLevel logLevel) => logLevel != LogLevel.None && _category == OtelMongoExtensions.ScopeName;

            public void Log<TState>(LogLevel logLevel, Microsoft.Extensions.Logging.EventId eventId, TState state, Exception? exception,
                Func<TState, Exception?, string> formatter)
            {
                if (!IsEnabled(logLevel))
                {
                    return;
                }

                var attributes = state is IEnumerable<KeyValuePair<string, object?>> pairs ? pairs.ToList() : new List<KeyValuePair<string, object?>>();
                _owner.Add(new MongoLogRecord(_category, logLevel, formatter(state, exception), attributes));
            }
        }
    }

    private sealed record MongoPoint(KeyValuePair<string, object?>[] Tags, long Count, ActivitySpanId? Exemplar);

    /// <summary>The <c>db.client.operation.duration</c> points of the package meter at the one collection.</summary>
    private sealed class MongoMetricCapture : BaseExporter<Metric>
    {
        public string? Scope { get; private set; }

        public string? Unit { get; private set; }

        public List<MongoPoint> Points { get; } = new();

        public override ExportResult Export(in OpenTelemetry.Batch<Metric> batch)
        {
            foreach (var metric in batch)
            {
                if (metric.MeterName != OtelMongoExtensions.ScopeName || metric.Name != MgInstrument)
                {
                    continue;
                }

                Scope = metric.MeterName;
                Unit = metric.Unit;
                foreach (ref readonly var point in metric.GetMetricPoints())
                {
                    var tags = new List<KeyValuePair<string, object?>>();
                    foreach (var tag in point.Tags)
                    {
                        tags.Add(tag);
                    }

                    ActivitySpanId? exemplar = null;
                    if (point.TryGetExemplars(out var exemplars))
                    {
                        foreach (ref readonly var e in exemplars)
                        {
                            exemplar = e.SpanId;
                            break;
                        }
                    }

                    Points.Add(new MongoPoint(tags.ToArray(), point.GetHistogramCount(), exemplar));
                }
            }

            return ExportResult.Success;
        }
    }

    /// <summary>What a scenario reads and writes besides the client.</summary>
    private sealed class MongoScenario
    {
        public required IMongoClient Client { get; init; }

        public required MongoStartOrder Spans { get; init; }

        public required JsonObject Input { get; init; }

        public BsonTimestamp? OperationTime { get; init; }

        public List<(string Label, int First, int End)> Labels { get; } = new();

        public bool ClientDisposed { get; set; }

        public IMongoDatabase Database => Client.GetDatabase(MgDatabase);

        public IMongoCollection<BsonDocument> Items => Database.GetCollection<BsonDocument>(MgCollection);
    }

    private static async Task<JsonObject> MongoCommandAsync(JsonObject c)
    {
        var uri = Environment.GetEnvironmentVariable("PARITY_MONGO_URI");
        if (string.IsNullOrEmpty(uri))
        {
            throw new AdapterException("mongo_command: PARITY_MONGO_URI is not set (the harness spawns the case only with it)");
        }

        var input = c["input"] as JsonObject ?? new JsonObject();
        var scenario = (string?)input["scenario"] ?? "";
        var appName = "parity-" + ((string?)c["id"] ?? "case");
        if (appName.Length > 128)
        {
            appName = appName[..128];
        }

        // (1) Seed with a client the helper does not instrument, before the helper exists (no listener yet).
        BsonTimestamp? operationTime;
        try
        {
            using var admin = new MongoClient(uri);
            MongoFailPointOff(admin);
            admin.DropDatabase(MgDatabase);
            operationTime = MongoSeed(admin, scenario);
            if (input["failpoint"] is JsonObject failpoint)
            {
                MongoFailPoint(admin, appName, failpoint);
            }
        }
        catch (Exception ex)
        {
            return new JsonObject { ["adapter_error"] = $"mongo seed: {ex.GetType().Name}: {ex.Message}" };
        }

        // (2) The helper with the case's env and code, the package, the instrumented client.
        var snap = new JsonObject();
        var spans = new MongoStartOrder();
        var records = new MongoRecordCapture();
        var metric = new MongoMetricCapture();
        var reader = new BaseExportingMetricReader(metric);
        var run = await SetupAsync(c, snap,
            configureMeters: b => b.AddReader(reader),
            configureServices: services =>
            {
                services.AddOtelHelperMongo();
                services.AddSingleton<Microsoft.Extensions.Logging.ILoggerProvider>(records);
                services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(spans));
            });
        if (run is null)
        {
            MongoCleanup(uri);
            return snap;
        }

        MongoClient client;
        try
        {
            var settings = MongoClientSettings.FromConnectionString(uri);
            settings.ApplicationName = appName;
            settings.RetryReads = input["retry_reads"] is not JsonValue retry || retry.GetValue<bool>();
            if (input["client_timeout_ms"] is JsonValue timeout)
            {
                // A client-side deadline that is not a cancellation (parity/README.md): the operation timeout
                // (CSOT) is internal in MongoDB.Driver 3.x, so the socket read timeout, as the Node.js runner
                // uses socketTimeoutMS; it surfaces as MongoConnectionException (a TimeoutException inside).
                settings.SocketTimeout = TimeSpan.FromMilliseconds(timeout.GetValue<int>());
            }

            var metricTarget = input["metric_target"] is not JsonValue target || target.GetValue<bool>();
            settings.WithOtelHelper(o => o.MetricTarget = metricTarget);
            client = new MongoClient(settings);
        }
        catch (Exception ex)
        {
            snap["error"] = DescribeSetupFailure(ex);
            await ShutdownAsync(run);
            MongoCleanup(uri);
            return snap;
        }

        // (3) The scenario inside parity-parent (unless parent is none).
        var context = new MongoScenario { Client = client, Spans = spans, Input = input, OperationTime = operationTime };
        using var appSource = new ActivitySource(ParityScope);
        Activity? parent = null;
        string problem;
        var previous = Activity.Current;
        try
        {
            Activity.Current = null;
            if ((string?)input["parent"] != "none")
            {
                parent = appSource.StartActivity("parity-parent", ActivityKind.Internal);
            }

            problem = MongoRun(scenario, context);
        }
        catch (Exception ex)
        {
            problem = $"scenario {scenario}: {ex.GetType().Name}: {ex.Message}";
        }
        finally
        {
            parent?.Stop();
            Activity.Current = previous;
        }

        // (4) The snapshot from what the helper's providers recorded, then the clean-up.
        if (problem.Length == 0 && !reader.Collect())
        {
            problem = "meter reader: MetricReader.Collect() returned false";
        }

        if (problem.Length == 0)
        {
            foreach (var (key, value) in MongoSnapshot(spans, parent, MongoHost(uri), records.Records(), metric, context.Labels, scenario))
            {
                snap[key] = value?.DeepClone();
            }
        }

        if (!context.ClientDisposed)
        {
            client.Dispose();
        }

        await ShutdownAsync(run);
        MongoCleanup(uri);
        return problem.Length == 0 ? snap : new JsonObject { ["adapter_error"] = problem };
    }

    /// <summary>The host of PARITY_MONGO_URI as a configured <c>server.address</c> (one host, the default port dropped).</summary>
    private static string MongoHost(string uri)
    {
        var rest = uri.Contains("://", StringComparison.Ordinal) ? uri[(uri.IndexOf("://", StringComparison.Ordinal) + 3)..] : uri;
        var hosts = rest.Split('/', 2)[0].Split('?', 2)[0];
        var at = hosts.LastIndexOf('@');
        if (at >= 0)
        {
            hosts = hosts[(at + 1)..];
        }

        return hosts.EndsWith(":27017", StringComparison.Ordinal) ? hosts[..^":27017".Length] : hosts;
    }

    private static void MongoFailPointOff(IMongoClient admin)
        => admin.GetDatabase("admin").RunCommand<BsonDocument>(new BsonDocument { { "configureFailPoint", "failCommand" }, { "mode", "off" } });

    /// <summary>The case's failpoint, its data with the case's application name (the fixture never sets it).</summary>
    private static void MongoFailPoint(IMongoClient admin, string appName, JsonObject failpoint)
    {
        BsonValue mode = failpoint["mode"] is JsonObject times
            ? BsonDocument.Parse(times.ToJsonString())
            : new BsonString((string?)failpoint["mode"] ?? throw new AdapterException("failpoint.mode is neither an object nor a string"));
        var data = BsonDocument.Parse((failpoint["data"] as JsonObject ?? new JsonObject()).ToJsonString());
        data["appName"] = appName;
        admin.GetDatabase("admin").RunCommand<BsonDocument>(new BsonDocument
        {
            { "configureFailPoint", "failCommand" }, { "mode", mode }, { "data", data },
        });
    }

    /// <summary>Seeds the scenario (step 1); returns the cluster time read before the documents (change_stream_resume).</summary>
    private static BsonTimestamp? MongoSeed(IMongoClient admin, string scenario)
    {
        var db = admin.GetDatabase(MgDatabase);
        var count = scenario switch
        {
            "find" or "cleanup_commands" or "operation_name_table" => 3,
            "cursor_batches" => 5,
            "count_names" => 2,
            "find_one" or "find_one_cancelled" or "insert_many_ordered_duplicate" or "insert_many_unordered_duplicate"
                or "bulk_write_mixed_ordered_duplicate" or "bulk_write_unordered_duplicate_update" or "client_bulk_write_errors"
                or "change_stream_resume" => 1,
            _ => 0,
        };
        var docs = Enumerable.Range(1, count).Select(i => new BsonDocument("_id", i)).ToList();
        BsonTimestamp? operationTime = null;
        if (scenario == "bulk_names_and_size")
        {
            docs = new List<BsonDocument> { new BsonDocument { { "_id", 1 }, { "n", 0 } }, new BsonDocument { { "_id", 2 }, { "n", 0 } } };
        }
        else if (scenario == "client_bulk_write_errors")
        {
            db.CreateCollection(MgCollection2, new CreateCollectionOptions<BsonDocument>
            {
                Validator = new BsonDocument("$jsonSchema", new BsonDocument("required", new BsonArray { "x" })),
            });
        }
        else if (scenario == "change_stream_resume")
        {
            // The session's operation time after a ping: the cluster time before the document is inserted.
            using var session = admin.StartSession();
            db.RunCommand<BsonDocument>(session, new BsonDocument("ping", 1));
            operationTime = session.OperationTime ?? throw new InvalidOperationException("ping left no operation time (not a replica set?)");
        }

        if (docs.Count > 0)
        {
            db.GetCollection<BsonDocument>(MgCollection).InsertMany(docs);
        }

        return operationTime;
    }

    /// <summary>Failpoint off and the database dropped, with an uninstrumented client; never fails the case.</summary>
    private static void MongoCleanup(string uri)
    {
        try
        {
            using var cleanup = new MongoClient(uri);
            MongoFailPointOff(cleanup);
            cleanup.DropDatabase(MgDatabase);
        }
        catch (Exception)
        {
            // The next case starts by resetting both.
        }
    }

    private static FilterDefinition<BsonDocument> MgId(int id) => new BsonDocument("_id", id);

    private static BsonDocument MgDoc(int id) => new("_id", id);

    private static UpdateDefinition<BsonDocument> MgSet(int n) => new BsonDocument("$set", new BsonDocument("n", n));

    /// <summary>Runs a call whose own error is what the case measures.</summary>
    private static void MgQuiet(Action call)
    {
        try
        {
            call();
        }
        catch (Exception ex) when (ex is MongoException or TimeoutException or OperationCanceledException)
        {
            // Measured by the spans, records and metric.
        }
    }

    /// <summary>Step 3: the scenario's calls. Returns an adapter error, or "" when the calls ran as the scenario says.</summary>
    private static string MongoRun(string scenario, MongoScenario s)
    {
        var items = s.Items;
        var empty = FilterDefinition<BsonDocument>.Empty;
        var byId = Builders<BsonDocument>.Sort.Ascending("_id");
        switch (scenario)
        {
            case "find":
                using (var cursor = items.Find(empty, new FindOptions { BatchSize = 2 }).Sort(byId).ToCursor())
                {
                    if (!cursor.MoveNext() || cursor.Current.Count() != 2)
                    {
                        return "find: the first batch does not hold 2 documents";
                    }
                }

                break;
            case "find_one":
                MgQuiet(() => items.Find(MgId(1)).FirstOrDefault());
                break;
            case "find_one_cancelled":
                using (var cancel = new CancellationTokenSource(TimeSpan.FromMilliseconds(200)))
                {
                    MgQuiet(() => items.Find(MgId(1)).FirstOrDefault(cancel.Token));
                }

                break;
            case "cursor_batches":
                if (items.Find(empty, new FindOptions { BatchSize = 2 }).Sort(byId).ToList().Count != 5)
                {
                    return "cursor_batches: the cursor did not return 5 documents";
                }

                break;
            case "insert_many_ordered_duplicate":
                MgQuiet(() => items.InsertMany(new[] { MgDoc(2), MgDoc(1), MgDoc(3) }));
                break;
            case "insert_many_unordered_duplicate":
                MgQuiet(() => items.InsertMany(new[] { MgDoc(1), MgDoc(2), MgDoc(2) }, new InsertManyOptions { IsOrdered = false }));
                break;
            case "bulk_write_mixed_ordered_duplicate":
                MgQuiet(() => items.BulkWrite(new WriteModel<BsonDocument>[]
                {
                    new InsertOneModel<BsonDocument>(MgDoc(2)), new UpdateOneModel<BsonDocument>(MgId(2), MgSet(1)), new InsertOneModel<BsonDocument>(MgDoc(1)),
                }));
                break;
            case "bulk_write_unordered_duplicate_update":
                MgQuiet(() => items.BulkWrite(new WriteModel<BsonDocument>[]
                {
                    new InsertOneModel<BsonDocument>(MgDoc(1)), new UpdateOneModel<BsonDocument>(MgId(1), MgSet(1)),
                }, new BulkWriteOptions { IsOrdered = false }));
                break;
            case "insert_many_two_batches":
                items.InsertMany(Enumerable.Range(0, 100_001).Select(MgDoc));
                break;
            case "bulk_names_and_size":
                MongoBulkNames(items);
                break;
            case "client_bulk_write":
                s.Client.BulkWrite(new BulkWriteModel[]
                {
                    new BulkWriteInsertOneModel<BsonDocument>($"{MgDatabase}.{MgCollection}", MgDoc(1)),
                    new BulkWriteInsertOneModel<BsonDocument>($"{MgDatabase}.{MgCollection2}", MgDoc(1)),
                });
                break;
            case "client_bulk_write_errors":
                MgQuiet(() => s.Client.BulkWrite(new BulkWriteModel[]
                {
                    new BulkWriteInsertOneModel<BsonDocument>($"{MgDatabase}.{MgCollection2}", MgDoc(5)),
                    new BulkWriteInsertOneModel<BsonDocument>($"{MgDatabase}.{MgCollection}", MgDoc(1)),
                }, new ClientBulkWriteOptions { IsOrdered = false }));
                break;
            case "change_stream_resume":
                return MongoChangeStream(s);
            case "count_names":
                items.CountDocuments(empty);
                items.EstimatedDocumentCount();
                break;
            case "cleanup_commands":
                using (var cursor = items.Find(empty, new FindOptions { BatchSize = 1 }).ToCursor())
                {
                    if (!cursor.MoveNext())
                    {
                        return "cleanup_commands: the find returned no batch";
                    }
                }

                using (var session = s.Client.StartSession())
                {
                    items.Find(session, MgId(1)).FirstOrDefault();
                }

                // Closing the client sends endSessions.
                s.Client.Dispose();
                s.ClientDisposed = true;
                break;
            case "sensitive_command":
                MgQuiet(() => s.Database.RunCommand<BsonDocument>(new BsonDocument
                {
                    { "createUser", "parity_user" }, { "pwd", "parity-test-only" }, { "roles", new BsonArray() },
                }));
                break;
            case "operation_name_table":
                MongoOperationTable(s);
                break;
            default:
                return $"unknown scenario \"{scenario}\"";
        }

        return "";
    }

    private static void MongoBulkNames(IMongoCollection<BsonDocument> items)
    {
        WriteModel<BsonDocument> Insert(int id) => new InsertOneModel<BsonDocument>(MgDoc(id));
        WriteModel<BsonDocument> Update(int id) => new UpdateOneModel<BsonDocument>(MgId(id), MgSet(2));
        WriteModel<BsonDocument> Replace(int id) => new ReplaceOneModel<BsonDocument>(MgId(id), new BsonDocument("n", 1));
        var bulks = new[]
        {
            new[] { Insert(10), Insert(11) },
            new[] { Update(1), Update(2) },
            new[] { Replace(1), Replace(2) },
            new[] { Update(1), new UpdateManyModel<BsonDocument>(FilterDefinition<BsonDocument>.Empty, MgSet(2)) },
            new[] { Update(1), Replace(2) },
            new[] { Insert(12) },
        };
        foreach (var models in bulks)
        {
            items.BulkWrite(models);
        }

        items.InsertMany(new[] { MgDoc(13), MgDoc(14) });
    }

    private static string MongoChangeStream(MongoScenario s)
    {
        if (s.OperationTime is null)
        {
            return "change_stream_resume: the seed read no operation time";
        }

        if (ChangeStreamBatchSizeField is null)
        {
            return "change_stream_resume: ChangeStreamOptions has no _batchSize field in this MongoDB.Driver (the empty first batch cannot be requested)";
        }

        var options = new ChangeStreamOptions { StartAtOperationTime = s.OperationTime };
        ChangeStreamBatchSizeField.SetValue(options, (int?)0);
        var change = false;
        using (var stream = s.Items.Watch(options))
        {
            var deadline = DateTime.UtcNow.AddSeconds(30);
            while (!change && DateTime.UtcNow < deadline && stream.MoveNext())
            {
                change = stream.Current.Any();
            }
        }

        return change ? "" : "change_stream_resume: no change event within 30 s";
    }

    /// <summary>One call per key of case mongo.operation_names, in that order (parity/README.md).</summary>
    private static void MongoOperationTable(MongoScenario s)
    {
        var client = s.Client;
        var db = s.Database;
        var items = s.Items;
        var empty = FilterDefinition<BsonDocument>.Empty;

        void Label(string name, Action call)
        {
            var first = s.Spans.Count;
            try
            {
                call();
            }
            catch (Exception)
            {
                // The call's own error is part of what is measured.
            }

            s.Labels.Add((name, first, s.Spans.Count));
        }

        Label("find", () =>
        {
            using var cursor = items.Find(empty).ToCursor();
            cursor.MoveNext();
        });
        Label("findOne", () => items.Find(MgId(1)).FirstOrDefault());
        Label("insertOne", () => items.InsertOne(MgDoc(10)));
        Label("insertMany", () => items.InsertMany(new[] { MgDoc(11), MgDoc(12) }));
        Label("updateOne", () => items.UpdateOne(MgId(1), MgSet(1)));
        Label("updateMany", () => items.UpdateMany(empty, MgSet(2)));
        Label("replaceOne", () => items.ReplaceOne(MgId(1), new BsonDocument("n", 3)));
        Label("deleteOne", () => items.DeleteOne(MgId(10)));
        Label("deleteMany", () => items.DeleteMany(new BsonDocument("_id", new BsonDocument("$in", new BsonArray { 11, 12 }))));
        Label("findOneAndUpdate", () => items.FindOneAndUpdate(MgId(1), MgSet(4)));
        Label("findOneAndReplace", () => items.FindOneAndReplace(MgId(1), new BsonDocument("n", 5)));
        Label("findOneAndDelete", () => items.FindOneAndDelete(MgId(3)));
        Label("countDocuments", () => items.CountDocuments(empty));
        Label("estimatedDocumentCount", () => items.EstimatedDocumentCount());
        Label("distinct", () => items.Distinct(new StringFieldDefinition<BsonDocument, BsonValue>("_id"), empty).ToList());
        Label("aggregate", () => items.Aggregate().ToCursor().Dispose());
        Label("createIndex", () => items.Indexes.CreateOne(new CreateIndexModel<BsonDocument>(Builders<BsonDocument>.IndexKeys.Ascending("n"))));
        Label("listIndexes", () => items.Indexes.List().Dispose());
        Label("dropIndex", () => items.Indexes.DropOne("n_1"));
        Label("listCollections", () => db.ListCollections().Dispose());
        Label("listDatabases", () => client.ListDatabases().Dispose());
        Label("createCollection", () => db.CreateCollection("c2"));
        Label("createView", () => db.CreateView<BsonDocument, BsonDocument>("v2", MgCollection, new EmptyPipelineDefinition<BsonDocument>()));
        Label("renameCollection", () => db.RenameCollection("c2", "c3"));
        Label("dropCollection", () => db.DropCollection("c3"));
        Label("bulkWriteOneType", () => items.BulkWrite(new WriteModel<BsonDocument>[]
        {
            new InsertOneModel<BsonDocument>(MgDoc(20)), new InsertOneModel<BsonDocument>(MgDoc(21)),
        }));
        Label("bulkWriteMixed", () => items.BulkWrite(new WriteModel<BsonDocument>[]
        {
            new InsertOneModel<BsonDocument>(MgDoc(22)), new UpdateOneModel<BsonDocument>(MgId(22), MgSet(1)),
        }));
        Label("runCommand", () => db.RunCommand<BsonDocument>(new BsonDocument("ping", 1)));
        // The label covers the watch call only (parity/README.md, corrected 2026-12-10).
        Label("watch", () => items.Watch().Dispose());
        foreach (var (offset, outcome) in new[] { (0, "commitTransaction"), (1, "abortTransaction") })
        {
            using var session = client.StartSession();
            session.StartTransaction();
            items.InsertOne(session, MgDoc(30 + offset));
            Label(outcome, () =>
            {
                if (offset == 0)
                {
                    session.CommitTransaction();
                }
                else
                {
                    session.AbortTransaction();
                }
            });
        }
    }

    /// <summary>A recorded database span: ended recorded (not a dropped command span) and still a database span (not the transaction pseudo span).</summary>
    private static bool IsMongoDatabaseSpan(Activity activity)
        => activity.Recorded && activity.GetTagItem("db.system.name") is not null;

    private static JsonObject MongoSnapshot(MongoStartOrder order, Activity? parent, string configured, MongoLogRecord[] records,
        MongoMetricCapture metric, List<(string Label, int First, int End)> labels, string scenario)
    {
        var started = order.Started();
        var spans = started.Where(IsMongoDatabaseSpan).ToList();
        var index = new Dictionary<ActivitySpanId, int>();
        for (var i = 0; i < spans.Count; i++)
        {
            index.TryAdd(spans[i].SpanId, i);
        }

        string Ref(ActivitySpanId id, string named)
        {
            if (id == default)
            {
                return named;
            }

            if (parent is not null && id == parent.SpanId)
            {
                return "app";
            }

            return index.TryGetValue(id, out var i) ? $"span:{i}" : "other";
        }

        var cursors = new Dictionary<long, int>();
        JsonNode? CursorRef(object? value)
        {
            if (value is not (sbyte or byte or short or ushort or int or uint or long))
            {
                return JsonValue.Create($"<non-int:{value?.GetType().Name.ToLowerInvariant() ?? "null"}>");
            }

            var id = Convert.ToInt64(value, CultureInfo.InvariantCulture);
            if (id == 0)
            {
                return JsonValue.Create("cursor:0");
            }

            if (!cursors.TryGetValue(id, out var k))
            {
                k = cursors.Count + 1;
                cursors[id] = k;
            }

            return JsonValue.Create($"cursor:{k}");
        }

        JsonObject Attributes(IEnumerable<KeyValuePair<string, object?>> tags, bool isRecord = false)
        {
            var result = new JsonObject();
            foreach (var (key, value) in tags)
            {
                if (isRecord && MgTransportKeys.Contains(key))
                {
                    continue;
                }

                result[key] = key == MgCursorKey ? CursorRef(value) : AttrNode(value);
            }

            return result;
        }

        string ServerAddress(JsonObject attributes)
        {
            if (!attributes.TryGetPropertyValue("server.address", out var address))
            {
                return "absent";
            }

            return address is JsonValue v && v.TryGetValue<string>(out var text) && text == configured ? "configured" : "other";
        }

        static bool CodeConsistent(JsonObject attributes)
        {
            if (!attributes.TryGetPropertyValue("db.response.status_code", out var code))
            {
                return true;
            }

            return code is JsonValue v && v.TryGetValue<string>(out var text) && text.Length > 0 && text.All(char.IsAsciiDigit)
                && attributes["error.type"] is JsonValue e && e.TryGetValue<string>(out var errorType) && errorType == text;
        }

        var snap = new JsonObject
        {
            ["span_names"] = ToJsonArray(spans.Select(a => a.DisplayName)),
        };
        var spanObjects = new JsonObject();
        for (var i = 0; i < spans.Count; i++)
        {
            var a = spans[i];
            var attributes = Attributes(a.TagObjects);
            var events = new JsonObject();
            var j = 0;
            foreach (var e in a.Events)
            {
                events[(j++).ToString(CultureInfo.InvariantCulture)] = new JsonObject { ["name"] = e.Name, ["attributes"] = Attributes(e.Tags) };
            }

            spanObjects[i.ToString(CultureInfo.InvariantCulture)] = new JsonObject
            {
                ["name"] = a.DisplayName,
                ["kind"] = a.Kind.ToString().ToUpperInvariant(),
                ["scope"] = a.Source.Name,
                ["status"] = a.Status.ToString().ToUpperInvariant(),
                ["status_description"] = a.StatusDescription ?? "",
                ["server_address"] = ServerAddress(attributes),
                ["status_code_consistent"] = CodeConsistent(attributes),
                ["attributes"] = attributes,
                ["event_names"] = ToJsonArray(a.Events.Select(e => e.Name)),
                ["events"] = events,
                ["links"] = ToJsonArray(a.Links.Select(l => Ref(l.Context.SpanId, "other"))),
                ["parent"] = Ref(a.ParentSpanId, "root"),
                ["duration_s"] = a.Duration.TotalSeconds,
            };
        }

        snap["spans"] = spanObjects;
        if (parent is not null)
        {
            snap["app_span_attribute_keys"] = ToJsonArray(parent.TagObjects.Select(t => t.Key).OrderBy(k => k, StringComparer.Ordinal));
        }

        var recordObjects = new JsonObject();
        for (var i = 0; i < records.Length; i++)
        {
            var record = records[i];
            var spanId = record.Attributes.FirstOrDefault(kv => kv.Key == "span_id").Value as string;
            var context = spanId is { Length: 16 } && spanId.All(char.IsAsciiHexDigitLower)
                ? Ref(ActivitySpanId.CreateFromString(spanId), "none")
                : "none";
            recordObjects[i.ToString(CultureInfo.InvariantCulture)] = new JsonObject
            {
                ["scope"] = record.Category,
                ["severity"] = record.Level switch
                {
                    LogLevel.Trace => "TRACE",
                    LogLevel.Debug => "DEBUG",
                    LogLevel.Information => "INFO",
                    LogLevel.Warning => "WARN",
                    LogLevel.Error => "ERROR",
                    LogLevel.Critical => "FATAL",
                    _ => record.Level.ToString().ToUpperInvariant(),
                },
                ["body"] = record.Body,
                ["attributes"] = Attributes(record.Attributes, isRecord: true),
                ["context"] = context,
            };
        }

        snap["records"] = recordObjects;
        snap["record_count"] = records.Length;

        var series = new List<(string Key, JsonObject Value, long Count)>();
        foreach (var point in metric.Points)
        {
            var attributes = Attributes(point.Tags);
            var key = string.Join("\u0000", attributes.Select(kv => $"{kv.Key}={kv.Value?.ToJsonString()}").OrderBy(x => x, StringComparer.Ordinal));
            var exemplar = point.Exemplar is { } spanId && spanId != default ? Ref(spanId, "none") : "none";
            series.Add((key, new JsonObject
            {
                ["attributes"] = attributes,
                ["count"] = point.Count,
                ["server_address"] = ServerAddress(attributes),
                ["exemplar"] = exemplar,
            }, point.Count));
        }

        if (metric.Scope is null)
        {
            snap["metric"] = new JsonObject { ["count"] = 0 };
        }
        else
        {
            var seriesObject = new JsonObject();
            var k = 0;
            foreach (var (_, value, _) in series.OrderBy(x => x.Key, StringComparer.Ordinal))
            {
                seriesObject[(k++).ToString(CultureInfo.InvariantCulture)] = value;
            }

            snap["metric"] = new JsonObject
            {
                ["scope"] = metric.Scope,
                ["unit"] = metric.Unit,
                ["count"] = series.Sum(x => x.Count),
                ["series"] = seriesObject,
            };
        }

        if (scenario == "operation_name_table")
        {
            var table = new JsonObject();
            foreach (var (label, first, end) in labels)
            {
                var names = started.Skip(first).Take(end - first)
                    .Where(IsMongoDatabaseSpan)
                    .Select(a => a.GetTagItem("db.operation.name"))
                    .Where(n => n is not null)
                    .Select(n => Convert.ToString(n, CultureInfo.InvariantCulture))
                    .ToList();
                table[label] = names.Count > 0 ? string.Join(",", names) : "<none>";
            }

            snap["operation_names"] = table;
        }

        return snap;
    }
}
