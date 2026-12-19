// .NET MongoDB probe (specs/mongodb-instrumentation MT7 / MT9e, design MG-D8): one run of the
// MT7 calls against a real replica set through MongoDB.Driver and StaffOps.OtelHelper.Mongo
// (AddOtelHelperMongo() and MongoClientSettings.WithOtelHelper()). It runs as a Kubernetes Job
// (testing/k8s/mongo/probe.sh); `verify.py mongo` checks what reached Tempo, Loki and Prometheus.
//
// Trace layout (testing/k8s/mongoprobe.py): one root span "mongo.probe", one "mongo.probe.step"
// span (tag probe.step) per step and one "mongo.probe.control" span (tag probe.control) per
// failpoint command, which runs on database admin through the same instrumented client. The
// failpoints carry the client's application name, so they only hit this probe. The spans under
// the steps are the driver's own (scope MongoDB.Driver); a transaction also has the driver's
// "transaction" pseudo span (design MG-D7 item 3).
//
// Environment: MONGO_URI (no credentials; never printed), MONGO_DATABASE (otelmongo_probe),
// PROBE_LANG (collection items_<lang>, default dotnet), PROBE_IDLE_SECONDS (10) and
// PROBE_MAX_AWAIT_MS (1000) for the change-stream idle, and the standard OTEL_* variables; the
// application name is OTEL_SERVICE_NAME. Exit 0 when every step had its expected outcome and the
// telemetry flush succeeded, 1 otherwise.
using System.Diagnostics;
using System.Globalization;
using System.Net.Sockets;
using System.Text.RegularExpressions;
using MongoDB.Bson;
using MongoDB.Driver;
using StaffOps.OtelHelper;
using StaffOps.OtelHelper.Mongo;

// Span names and tags that verify.py mongo looks for (testing/k8s/mongoprobe.py).
const string RootSpan = "mongo.probe";
const string StepSpan = "mongo.probe.step";
const string StepKey = "probe.step";
const string ControlSpan = "mongo.probe.control";
const string ControlKey = "probe.control";
const string Scope = "mongo-probe";

string Env(string name, string fallback) =>
    Environment.GetEnvironmentVariable(name) is { Length: > 0 } v ? v : fallback;

string uri;
string database;
string collection;
string appName;
TimeSpan idle;
TimeSpan maxAwait;
try
{
    var lang = Env("PROBE_LANG", "dotnet");
    if (!Regex.IsMatch(lang, "^[a-z0-9-]{1,64}$"))
    {
        throw new ArgumentException("PROBE_LANG must be 1-64 characters of [a-z0-9-]");
    }

    uri = Env("MONGO_URI", "");
    if (uri.Length == 0)
    {
        throw new ArgumentException("MONGO_URI is not set");
    }

    database = Env("MONGO_DATABASE", "otelmongo_probe");
    collection = "items_" + lang.Replace('-', '_');
    appName = Env("OTEL_SERVICE_NAME", "mongo-probe-" + lang);
    if (appName.Length > 128)
    {
        appName = appName[..128];
    }

    idle = TimeSpan.FromSeconds(Positive(Env("PROBE_IDLE_SECONDS", "10"), "PROBE_IDLE_SECONDS"));
    maxAwait = TimeSpan.FromMilliseconds(Positive(Env("PROBE_MAX_AWAIT_MS", "1000"), "PROBE_MAX_AWAIT_MS"));
    var (host, port) = FirstHost(uri);
    await WaitTcp(host, port, TimeSpan.FromSeconds(120));
}
catch (Exception ex) when (ex is ArgumentException or FormatException or OverflowException or SocketException or OperationCanceledException)
{
    Console.Error.WriteLine($"mongoprobe: configuration or server: {ex.GetType().Name}");
    return 1;
}

var builder = Host.CreateApplicationBuilder(args);
// The helper's exporter is the only log output.
builder.Logging.ClearProviders();
builder.Services.AddOtelHelper(o => o.AdditionalActivitySources.Add(Scope));
builder.Services.AddOtelHelperMongo();

var failures = 0;
using (var host = builder.Build())
{
    await host.StartAsync();
    using var source = new ActivitySource(Scope);
    try
    {
        failures += await Probe(source, uri, database, collection, appName, idle, maxAwait);
    }
    catch (Exception ex) when (ex is MongoException or TimeoutException or InvalidOperationException or SocketException)
    {
        // Type only: no connection string, no driver text.
        Console.Error.WriteLine($"mongoprobe: probe failed: {ex.GetType().Name}");
        failures++;
    }

    await host.StopAsync();
    if (!host.Services.ForceFlushOtelHelper(15_000))
    {
        Console.Error.WriteLine("mongoprobe: telemetry flush incomplete");
        failures++;
    }
}

Console.Error.WriteLine(failures == 0 ? "mongoprobe: done" : $"mongoprobe: done with {failures} failure(s)");
return failures == 0 ? 0 : 1;

// The MT7 calls under one root span; returns the number of unexpected outcomes.
static async Task<int> Probe(ActivitySource source, string uri, string database, string collection, string appName,
    TimeSpan idle, TimeSpan maxAwait)
{
    var failures = 0;
    using var root = source.StartActivity(RootSpan, ActivityKind.Internal);

    var settings = MongoClientSettings.FromConnectionString(uri);
    settings.ApplicationName = appName;
    settings.WithOtelHelper();
    using var client = new MongoClient(settings);
    var admin = client.GetDatabase("admin");
    var db = client.GetDatabase(database);
    var items = db.GetCollection<BsonDocument>(collection);
    var empty = FilterDefinition<BsonDocument>.Empty;
    var byId = Builders<BsonDocument>.Sort.Ascending("_id");
    FilterDefinition<BsonDocument> Id(int id) => new BsonDocument("_id", id);
    UpdateDefinition<BsonDocument> SetN(int n) => new BsonDocument("$set", new BsonDocument("n", n));
    var once = new BsonDocument("times", 1);

    // A step: the body's outcome against the expected one ("ok", a server code, or a name).
    async Task Step(string name, Func<Task> body, Func<string, bool> expected, string want)
    {
        using var step = source.StartActivity(StepSpan, ActivityKind.Internal);
        step?.SetTag(StepKey, name);
        string got;
        try
        {
            await body();
            got = "ok";
        }
        catch (Exception ex) when (ex is MongoException or TimeoutException or OperationCanceledException or InvalidOperationException)
        {
            got = Outcome(ex);
        }

        if (!expected(got))
        {
            Console.Error.WriteLine($"mongoprobe: unexpected outcome step={name} want={want} got={got}");
            failures++;
        }
    }

    Task Ok(string name, Func<Task> body) => Step(name, body, got => got == "ok", "ok");
    Task Code(string name, int code, Func<Task> body) =>
        Step(name, body, got => got == code.ToString(CultureInfo.InvariantCulture), code.ToString(CultureInfo.InvariantCulture));

    // The failCommand failpoint, set (or cleared) through the same client on admin.
    async Task Control(string name, BsonValue mode, BsonDocument? data)
    {
        using var span = source.StartActivity(ControlSpan, ActivityKind.Internal);
        span?.SetTag(ControlKey, name);
        var command = new BsonDocument { { "configureFailPoint", "failCommand" }, { "mode", mode } };
        if (data is not null)
        {
            data["appName"] = appName;
            command["data"] = data;
        }

        try
        {
            await admin.RunCommandAsync<BsonDocument>(command);
        }
        catch (MongoException ex)
        {
            Console.Error.WriteLine($"mongoprobe: failpoint control={name} got={Outcome(ex)}");
            failures++;
        }
    }

    async Task FindAll(FindOptions? options, int want)
    {
        var docs = await items.Find(empty, options ?? new FindOptions()).Sort(byId).ToListAsync();
        if (docs.Count != want)
        {
            throw new InvalidOperationException($"find returned {docs.Count} documents, want {want}");
        }
    }

    // 1. reset
    await Control("reset", "off", null);
    // 2. seed
    await Ok("seed", async () =>
    {
        await items.DeleteManyAsync(empty);
        await items.InsertManyAsync(Enumerable.Range(1, 5).Select(i => new BsonDocument { { "_id", i }, { "n", 0 } }));
    });
    // 3. find: one batch, no getMore.
    await Ok("find", () => FindAll(null, 5));
    // 4. cursor: batch size 2, find + two getMore.
    await Ok("cursor", () => FindAll(new FindOptions { BatchSize = 2 }, 5));
    // 5-6. retried find: HostUnreachable (6) once, the retry succeeds.
    await Control("retry_find", once, new BsonDocument
    {
        { "failCommands", new BsonArray { "find" } }, { "blockConnection", true }, { "blockTimeMS", 200 }, { "errorCode", 6 },
    });
    await Ok("retry_find", async () =>
    {
        if (await items.Find(Id(1)).FirstOrDefaultAsync() is null)
        {
            throw new InvalidOperationException("the retried find returned no document");
        }
    });
    // 7-8. failpoint error: BadValue (2), not retryable.
    await Control("failpoint_error", once, new BsonDocument
    {
        { "failCommands", new BsonArray { "find" } }, { "errorCode", 2 },
    });
    await Code("failpoint_error", 2, () => items.Find(Id(1)).FirstOrDefaultAsync());
    // 9. duplicate key on a single insert.
    await Code("duplicate_insert", 11000, () => items.InsertOneAsync(new BsonDocument("_id", 1)));
    // 10. duplicate key in an ordered mixed bulk.
    await Code("duplicate_bulk", 11000, () => items.BulkWriteAsync(new WriteModel<BsonDocument>[]
    {
        new InsertOneModel<BsonDocument>(new BsonDocument("_id", 6)),
        new UpdateOneModel<BsonDocument>(Id(6), SetN(1)),
        new InsertOneModel<BsonDocument>(new BsonDocument("_id", 1)),
    }));
    // 11. a committed transaction.
    await Ok("transaction", async () =>
    {
        using var session = await client.StartSessionAsync();
        session.StartTransaction();
        await items.InsertOneAsync(session, new BsonDocument { { "_id", 100 }, { "n", 0 } });
        await items.UpdateOneAsync(session, Id(100), SetN(1));
        await session.CommitTransactionAsync();
    });
    // 12. an aborted transaction.
    await Ok("abort", async () =>
    {
        using var session = await client.StartSessionAsync();
        session.StartTransaction();
        await items.InsertOneAsync(session, new BsonDocument("_id", 200));
        await session.AbortTransactionAsync();
    });
    // 13. a change stream left idle: about one getMore per await period.
    await Ok("change_stream", async () =>
    {
        var events = 0;
        using var stream = await items.WatchAsync(new ChangeStreamOptions { MaxAwaitTime = maxAwait });
        var deadline = DateTime.UtcNow + idle;
        while (DateTime.UtcNow < deadline && await stream.MoveNextAsync())
        {
            events += stream.Current.Count();
        }

        if (events > 0)
        {
            Console.Error.WriteLine($"mongoprobe: {events} change event(s) while idle");
        }
    });
    // 14-15. a find blocked on the server, cancelled by the caller after 200 ms.
    await Control("cancelled_find", once, new BsonDocument
    {
        { "failCommands", new BsonArray { "find" } }, { "blockConnection", true }, { "blockTimeMS", 2000 },
    });
    await Step("cancelled_find", async () =>
    {
        using var cancel = new CancellationTokenSource(TimeSpan.FromMilliseconds(200));
        await items.Find(Id(1)).FirstOrDefaultAsync(cancel.Token);
    }, got => got == "canceled", "canceled");
    // 16. a server-side timeout: maxTimeMS 300 over a 1 s scan (5 documents, 200 ms each).
    await Code("timeout", 50, async () =>
    {
#pragma warning disable CS0618 // MaxTime may be marked obsolete in favour of CSOT in a later driver.
        var options = new FindOptions { MaxTime = TimeSpan.FromMilliseconds(300) };
#pragma warning restore CS0618
        await items.Find(new BsonDocument("$where", "sleep(200) || false"), options).ToListAsync();
    });
    // 17-18. a failed sensitive command: no text may be recorded.
    await Control("sensitive", once, new BsonDocument
    {
        { "failCommands", new BsonArray { "createUser" } }, { "errorCode", 2 },
    });
    await Code("sensitive", 2, () => db.RunCommandAsync<BsonDocument>(new BsonDocument
    {
        { "createUser", "probe_user" }, { "pwd", "probe-test-only" }, { "roles", new BsonArray() },
    }));
    return failures;
}

// "ok" is never returned here: the server code, "canceled", or the exception type name. Never the text.
static string Outcome(Exception ex)
{
    var code = ex switch
    {
        MongoBulkWriteException bulk when bulk.WriteErrors.Count > 0 => bulk.WriteErrors[0].Code,
        MongoWriteException write when write.WriteError is not null => write.WriteError.Code,
        MongoCommandException command => command.Code,
        MongoExecutionTimeoutException timeout => timeout.Code,
        _ => (int?)null,
    };
    if (code is int c)
    {
        return c.ToString(CultureInfo.InvariantCulture);
    }

    return ex is OperationCanceledException ? "canceled" : ex.GetType().Name;
}

static int Positive(string text, string name)
{
    if (!int.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out var n) || n <= 0)
    {
        throw new ArgumentException($"{name} must be a positive whole number");
    }

    return n;
}

// The first host:port of a mongodb:// connection string (27017 when it names no port).
static (string Host, int Port) FirstHost(string uri)
{
    var rest = uri.Contains("://", StringComparison.Ordinal) ? uri[(uri.IndexOf("://", StringComparison.Ordinal) + 3)..] : uri;
    rest = rest.Split('/', 2)[0].Split('?', 2)[0];
    var at = rest.LastIndexOf('@');
    if (at >= 0)
    {
        rest = rest[(at + 1)..];
    }

    var first = rest.Split(',', 2)[0];
    var colon = first.LastIndexOf(':');
    if (colon > 0 && int.TryParse(first[(colon + 1)..], NumberStyles.None, CultureInfo.InvariantCulture, out var port))
    {
        return (first[..colon], port);
    }

    return (first, 27017);
}

// Waits for the server without the driver, so no span precedes the probe trace.
static async Task WaitTcp(string host, int port, TimeSpan limit)
{
    var deadline = DateTime.UtcNow + limit;
    while (true)
    {
        try
        {
            using var client = new TcpClient();
            using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(3));
            await client.ConnectAsync(host, port, cts.Token);
            return;
        }
        catch (Exception ex) when ((ex is SocketException or OperationCanceledException) && DateTime.UtcNow < deadline)
        {
            await Task.Delay(TimeSpan.FromSeconds(2));
        }
    }
}
