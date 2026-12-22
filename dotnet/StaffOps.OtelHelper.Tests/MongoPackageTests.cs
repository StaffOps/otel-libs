using System.Net;
using System.Reflection;
using System.Runtime.CompilerServices;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Options;
using MongoDB.Bson;
using MongoDB.Driver;
using MongoDB.Driver.Core.Clusters;
using MongoDB.Driver.Core.Configuration;
using MongoDB.Driver.Core.Connections;
using MongoDB.Driver.Core.Events;
using MongoDB.Driver.Core.Servers;
using StaffOps.OtelHelper.Mongo;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Task MT9b (specs/mongodb-instrumentation, design MG-D7; MG1, MG2): the
/// <c>StaffOps.OtelHelper.Mongo</c> package without a server — the settings extension, the configured
/// address, the command-event subscriber's readings, and the completeness of the native-name map
/// against the referenced MongoDB.Driver. In the <c>EnvVarTests</c> collection: the client registry
/// and the subscriber slot are process-wide.
/// </summary>
[Collection("EnvVarTests")]
public sealed class MongoPackageTests : IDisposable
{
    public MongoPackageTests() => MongoCommandEvents.ResetForTests();

    public void Dispose() => MongoCommandEvents.ResetForTests();

    // ── configured address ───────────────────────────────────────────────

    [Theory]
    [InlineData("mongodb://db.example.com", "db.example.com", null)]
    [InlineData("mongodb://user:secret@db.example.com:27017/shop?authSource=admin", "db.example.com", null)]
    [InlineData("mongodb://db.example.com:27018", "db.example.com", 27018)]
    [InlineData("mongodb://b.example.com,a.example.com/?replicaSet=rs0", "a.example.com,b.example.com", null)]
    [InlineData("mongodb://b.example.com:27017,a.example.com:27018", "a.example.com:27018,b.example.com:27017", null)]
    [InlineData("mongodb://h6,h5,h4,h3,h2,h1", "h1,h2,h3,h4,h5", null)]
    [InlineData("mongodb://[::1]:27018", "::1", 27018)]
    [InlineData("mongodb://[::1]:27018,[::2]", "[::1]:27018,[::2]:27017", null)]
    public void Configured_Address_Follows_The_Connection_String(string uri, string address, int? port)
    {
        var (actualAddress, actualPort) = MongoConfiguredAddress.Of(MongoClientSettings.FromConnectionString(uri));
        Assert.Equal(address, actualAddress);
        Assert.Equal(port, actualPort);
        Assert.DoesNotContain("secret", actualAddress, StringComparison.Ordinal);
    }

    [Fact]
    public void Srv_Settings_Give_The_Srv_Name()
    {
        // FromConnectionString("mongodb+srv://…") keeps the SRV name with the MongoDBPlusSrv scheme
        // (it looks up TXT records, so the test builds the same settings by hand).
        var settings = new MongoClientSettings { Scheme = ConnectionStringScheme.MongoDBPlusSrv, Servers = new[] { new MongoServerAddress("cluster0.example.com") } };
        var (address, port) = MongoConfiguredAddress.Of(settings);
        Assert.Equal("mongodb+srv://cluster0.example.com", address);
        Assert.Null(port);
    }

    [Fact]
    public void Socket_And_Empty_Server_Lists()
    {
        // MongoDB.Driver 3.9 accepts a socket path as a host; 3.14.1 rejects it in MongoServerAddress
        // (EnsureHostIsValid, CI leg of task MT9d), so there is no socket endpoint to map there.
        MongoServerAddress? socketServer = null;
        try
        {
            socketServer = new MongoServerAddress("/tmp/mongodb-27017.sock", 1234);
        }
        catch (ArgumentException)
        {
        }

        if (socketServer is not null)
        {
            var socket = new MongoClientSettings { Servers = new[] { socketServer } };
            var (address, port) = MongoConfiguredAddress.Of(socket);
            Assert.Equal("/tmp/mongodb-27017.sock", address);
            Assert.Null(port);
        }

        var none = new MongoClientSettings { Servers = Array.Empty<MongoServerAddress>() };
        var (noAddress, noPort) = MongoConfiguredAddress.Of(none);
        Assert.Null(noAddress);
        Assert.Null(noPort);
    }

    // ── the settings extension and the DI extension ──────────────────────

    [Fact]
    public void WithOtelHelper_Registers_The_Client_And_Keeps_The_Previous_Configurator()
    {
        var called = 0;
        var settings = MongoClientSettings.FromConnectionString("mongodb://db.example.com:27019");
        settings.ClusterConfigurator = _ => called++;
        Assert.Same(settings, settings.WithOtelHelper(o => o.MetricTarget = false));

        var client = MongoCommandEvents.SingleClient();
        Assert.NotNull(client);
        Assert.Equal("db.example.com", client!.Address);
        Assert.Equal(27019, client.Port);
        Assert.False(client.MetricTarget);

        settings.ClusterConfigurator!(new ClusterBuilder());
        Assert.Equal(1, called);
    }

    [Fact]
    public void WithOtelHelper_Fails_Fast_On_Null_Or_Frozen_Settings()
    {
        Assert.Throws<ArgumentNullException>(() => OtelMongoExtensions.WithOtelHelper(null!));
        var frozen = MongoClientSettings.FromConnectionString("mongodb://db.example.com").Freeze();
        var e = Assert.Throws<InvalidOperationException>(() => frozen.WithOtelHelper());
        Assert.Contains("frozen", e.Message, StringComparison.Ordinal);
        Assert.Null(MongoCommandEvents.SingleClient());
    }

    [Fact]
    public void AddOtelHelperMongo_Adds_The_Meter_Once_And_Names_The_Scopes()
    {
        Assert.Throws<ArgumentNullException>(() => OtelMongoExtensions.AddOtelHelperMongo(null!));
        var services = new ServiceCollection();
        services.AddOtelHelper(o => TestDiagnostics.Identified(o));
        services.AddOtelHelperMongo();
        services.AddOtelHelperMongo();
        using var provider = services.BuildServiceProvider();
        var options = provider.GetRequiredService<IOptions<TelemetryOptions>>().Value;
        Assert.Single(options.AdditionalMeters, m => m == "StaffOps.OtelHelper.Mongo");
        Assert.NotNull(provider.GetService<MongoRulesMarker>());
        Assert.Equal("MongoDB.Driver", OtelMongoExtensions.ActivitySourceName);
        Assert.Equal("StaffOps.OtelHelper.Mongo", OtelMongoExtensions.ScopeName);
        Assert.Equal(MongoDB.Driver.MongoTelemetry.ActivitySourceName, OtelMongoExtensions.ActivitySourceName);
    }

    // ── the subscriber ───────────────────────────────────────────────────

    private static readonly ConnectionId Connection = new(new ServerId(new ClusterId(), new DnsEndPoint("db.example.com", 27017)));

    [Fact]
    public void Started_Values_Are_Read_From_The_Command_Document()
    {
        var client = new MongoClientInfo("db.example.com", null, true);
        var insert = MongoCommandSubscriber.Read("insert", "shop", 5, new BsonDocument
        {
            { "insert", "items" }, { "documents", new BsonArray { new BsonDocument("_id", 1), new BsonDocument("_id", 2) } },
            { "txnNumber", 7L }, { "autocommit", false },
        }, client);
        Assert.Equal("insert", insert.CommandName);
        Assert.Equal("shop", insert.Database);
        Assert.Equal(5, insert.RequestId);
        Assert.Equal(2, insert.RequestCount);
        Assert.Equal(7L, insert.TxnNumber);
        Assert.True(insert.InTransaction);
        Assert.Same(client, insert.Client);
        Assert.False(insert.Sensitive);

        var getMore = MongoCommandSubscriber.Read("getMore", "shop", 6, new BsonDocument { { "getMore", 99L }, { "collection", "items" } }, client);
        Assert.Equal(99L, getMore.CursorId);
        Assert.Equal("items", getMore.Collection);
        Assert.Null(getMore.TxnNumber);
        Assert.False(getMore.InTransaction);

        Assert.True(MongoCommandSubscriber.Read("aggregate", "shop", 7, new BsonDocument
        {
            { "aggregate", "items" }, { "pipeline", new BsonArray { new BsonDocument("$match", new BsonDocument()), new BsonDocument("$merge", "other") } },
        }, null).AggregateWrites);
        Assert.False(MongoCommandSubscriber.Read("aggregate", "shop", 8, new BsonDocument { { "aggregate", 1 }, { "pipeline", new BsonArray() } }, null).AggregateWrites);
        Assert.Equal(3, MongoCommandSubscriber.Read("bulkWrite", "admin", 9, new BsonDocument { { "bulkWrite", 1 }, { "ops", new BsonArray { 1, 2, 3 } } }, null).RequestCount);
        Assert.Equal(1, MongoCommandSubscriber.Read("update", "shop", 10, new BsonDocument { { "update", "items" }, { "updates", new BsonArray { 1 } } }, null).RequestCount);
        Assert.Equal(2, MongoCommandSubscriber.Read("delete", "shop", 11, new BsonDocument { { "delete", "items" }, { "deletes", new BsonArray { 1, 2 } } }, null).RequestCount);

        var redacted = MongoCommandSubscriber.Read("createUser", "shop", 12, new BsonDocument(), null);
        Assert.True(redacted.Sensitive);
        Assert.Equal(0, redacted.RequestCount);
        Assert.False(MongoCommandSubscriber.IsSensitive("saslStart"));
        Assert.True(MongoCommandSubscriber.IsSensitive("updateuser"));
        Assert.Equal(string.Empty, MongoCommandSubscriber.Read("ping", null, 13, null, null).Database);
    }

    [Fact]
    public void Reply_Errors_Take_The_Lowest_Index_And_The_Write_Concern_Error()
    {
        var reply = new BsonDocument
        {
            { "ok", 1 }, { "n", 1 },
            { "writeErrors", new BsonArray { new BsonDocument { { "index", 3 }, { "code", 121 } }, new BsonDocument { { "index", 1 }, { "code", 11000 } } } },
            { "writeConcernError", new BsonDocument { { "code", 64 }, { "errmsg", "waiting for replication timed out" } } },
        };
        var errors = MongoCommandSubscriber.ReplyErrors("insert", reply)!;
        Assert.Equal(11000, errors.WriteErrorCode);
        Assert.Equal(64, errors.WriteConcernCode);
        Assert.Equal("waiting for replication timed out", errors.WriteConcernMessage);
        Assert.Null(errors.CursorWriteErrorCode);

        var clientBulk = new BsonDocument
        {
            { "ok", 1 },
            { "cursor", new BsonDocument { { "id", 0L }, { "firstBatch", new BsonArray
            {
                new BsonDocument { { "ok", 1 }, { "idx", 0 } },
                new BsonDocument { { "ok", 0 }, { "idx", 2 }, { "code", 11000 } },
                new BsonDocument { { "ok", 0.0 }, { "idx", 1 }, { "code", 121 } },
            } } } },
        };
        Assert.Equal(121, MongoCommandSubscriber.ReplyErrors("bulkWrite", clientBulk)!.CursorWriteErrorCode);
        var next = new BsonDocument { { "ok", 1 }, { "cursor", new BsonDocument { { "id", 0L }, { "nextBatch", new BsonArray { new BsonDocument { { "ok", 0 }, { "idx", 4 }, { "code", 2 } } } } } } };
        Assert.Equal(2, MongoCommandSubscriber.ReplyErrors("getMore", next)!.CursorWriteErrorCode);
        Assert.Null(MongoCommandSubscriber.ReplyErrors("find", clientBulk));
        Assert.Null(MongoCommandSubscriber.ReplyErrors("insert", new BsonDocument { { "ok", 1 }, { "n", 2 } }));
        Assert.Null(MongoCommandSubscriber.ReplyErrors("insert", null));
    }

    [Fact]
    public void Subscriber_Handlers_Feed_The_Slot_And_The_Requests_And_Never_Throw()
    {
        var subscriber = new MongoCommandSubscriber(new MongoClientInfo("db.example.com", null, true));
        var db = new DatabaseNamespace("shop");
        subscriber.Started(new CommandStartedEvent("find", new BsonDocument { { "find", "items" } }, db, null, 21, Connection));
        var taken = MongoCommandEvents.Take("find", "shop");
        Assert.NotNull(taken);
        Assert.Equal(21, taken!.RequestId);

        // A tracked request receives its reply errors and labels, then is forgotten.
        var owner = new MongoActivityState(new System.Diagnostics.Activity("op"), MongoSpanKind.Operation);
        var entry = new MongoCommandEntry(owner, "insert");
        MongoCommandEvents.Track(22, entry);
        subscriber.Succeeded(new CommandSucceededEvent("insert", new BsonDocument
        {
            { "ok", 1 }, { "writeErrors", new BsonArray { new BsonDocument { { "index", 0 }, { "code", 11000 } } } },
        }, db, null, 22, Connection, TimeSpan.Zero));
        Assert.Equal(11000, entry.WriteErrorCode);
        Assert.Equal(0, MongoCommandEvents.OpenRequests);

        var failed = new MongoCommandEntry(owner, "insert");
        MongoCommandEvents.Track(23, failed);
        var exception = new MongoCommandException(Connection, "insert failed", new BsonDocument());
        exception.AddErrorLabel(MongoCommandSubscriber.NoWritesPerformed);
        subscriber.Failed(new CommandFailedEvent("insert", db, exception, null, 23, Connection, TimeSpan.Zero));
        Assert.True(failed.NoWritesPerformed);
        Assert.Null(failed.Error);

        // Untracked ids and odd documents are ignored.
        subscriber.Succeeded(new CommandSucceededEvent("insert", new BsonDocument("ok", 1), db, null, 24, Connection, TimeSpan.Zero));
        subscriber.Failed(new CommandFailedEvent("insert", db, new InvalidOperationException("x"), null, 25, Connection, TimeSpan.Zero));
        subscriber.Started(new CommandStartedEvent("insert", new BsonDocument { { "insert", "items" }, { "documents", "not an array" } }, db, null, 26, Connection));
        Assert.Equal(0, MongoCommandEvents.Take("insert", "shop")!.RequestCount);
    }

    [Fact]
    public void Sensitive_Started_Event_Leaves_No_Slot_Value()
    {
        var subscriber = new MongoCommandSubscriber(new MongoClientInfo("db.example.com", null, true));
        subscriber.Started(new CommandStartedEvent("createUser", new BsonDocument(), new DatabaseNamespace("shop"), null, 31, Connection));
        Assert.Null(MongoCommandEvents.Take("createUser", "shop"));
    }

    [Fact]
    public void Sensitive_Command_Takes_Its_Peer_From_The_Connection_Endpoint()
    {
        // Review L2 (run mt7a): the peer as the driver writes server.address on a command span.
        var dns = MongoCommandSubscriber.Read("createUser", "shop", 32, new BsonDocument(), null, new DnsEndPoint("m.example", 27018));
        Assert.Equal("m.example", dns.PeerAddress);
        Assert.Equal(27018, dns.PeerPort);
        var ip = MongoCommandSubscriber.Read("updateUser", "shop", 33, new BsonDocument(), null, new IPEndPoint(IPAddress.Parse("10.0.0.9"), 27017));
        Assert.Equal("10.0.0.9", ip.PeerAddress);
        Assert.Equal(27017, ip.PeerPort);
        Assert.Equal(((string?)null, (int?)null), MongoCommandSubscriber.Peer(null));
        var unix = MongoCommandSubscriber.Peer(new System.Net.Sockets.UnixDomainSocketEndPoint("/tmp/mongodb-27017.sock"));
        Assert.Equal("/tmp/mongodb-27017.sock", unix.Address);
        Assert.Null(unix.Port);

        // Other commands get theirs from the command span: none read here.
        var find = MongoCommandSubscriber.Read("find", "shop", 34, new BsonDocument { { "find", "items" } }, null, new DnsEndPoint("m.example", 27018));
        Assert.Null(find.PeerAddress);
        Assert.Null(find.PeerPort);
    }

    // ── completeness of the name map ─────────────────────────────────────

    /// <summary>
    /// Every native operation name the referenced driver can put on its operation span is a command name,
    /// a mapped name or <c>runCommand</c> (MG-D7 item 2): read from each type's <c>OperationName</c> on an
    /// uninitialized instance (the getters return literals), so a new native name fails here.
    /// </summary>
    [Fact]
    public void Every_Native_Operation_Name_Of_The_Driver_Is_Known()
    {
        Type?[] types;
        try
        {
            types = typeof(MongoClient).Assembly.GetTypes();
        }
        catch (ReflectionTypeLoadException e)
        {
            types = e.Types;
        }

        var names = new SortedSet<string>(StringComparer.Ordinal);
        foreach (var candidate in types)
        {
            if (candidate is null || candidate.IsAbstract || candidate.IsInterface || Close(candidate) is not { } type)
            {
                continue;
            }

            PropertyInfo? property;
            try
            {
                property = type.GetProperty("OperationName", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
            }
            catch (AmbiguousMatchException)
            {
                continue;
            }

            if (property is null || property.PropertyType != typeof(string) || property.GetMethod is null)
            {
                continue;
            }

            try
            {
                if (property.GetValue(RuntimeHelpers.GetUninitializedObject(type)) is string name)
                {
                    names.Add(name);
                }
            }
            catch (Exception)
            {
                // A getter that reads an unset field: not a literal name.
            }
        }

        Assert.True(names.Count >= 20, "found only: " + string.Join(", ", names));
        var unknown = names.Where(n => !MongoSpanRules.CommandNames.Contains(n) && !MongoSpanRules.NameMap.ContainsKey(n) && n != MongoSpanRules.RunCommand).ToList();
        Assert.True(unknown.Count == 0, "native operation names without a mapping: " + string.Join(", ", unknown));
        foreach (var expected in new[] { "countDocuments", "changeStream", "createCollection", "createView", "dropCollection", "find", "bulkWrite" })
        {
            Assert.Contains(expected, names);
        }
    }

    private static Type? Close(Type type)
    {
        if (!type.ContainsGenericParameters)
        {
            return type;
        }

        try
        {
            return type.MakeGenericType(type.GetGenericArguments().Select(_ => typeof(BsonDocument)).ToArray());
        }
        catch (ArgumentException)
        {
            return null;
        }
    }
}
