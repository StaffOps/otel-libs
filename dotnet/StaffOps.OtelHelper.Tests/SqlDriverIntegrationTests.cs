using System.Collections.Concurrent;
using System.Diagnostics;
using Microsoft.Extensions.DependencyInjection;
using MySqlConnector;
using Npgsql;
using OpenTelemetry;
using OpenTelemetry.Logs;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Sql;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Skipped unless the database URL in <see cref="Variable"/> is set (compose <c>dotnet-tests</c>
/// sets it for <c>sql-postgres</c> / <c>sql-mysql</c>); with <c>SQL_TEST_REQUIRE=1</c> a missing URL
/// fails the test instead, as in the Node.js suite.
/// </summary>
public sealed class DatabaseFactAttribute : FactAttribute
{
    public DatabaseFactAttribute(string variable)
    {
        Variable = variable;
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable(variable)) && Environment.GetEnvironmentVariable("SQL_TEST_REQUIRE") != "1")
        {
            Skip = $"{variable} is not set (compose dotnet-tests sets it)";
        }
    }

    public string Variable { get; }
}

/// <summary>
/// Task C14a against real servers (compose <c>sql-postgres</c>, <c>sql-mysql</c>; throwaway
/// credentials): Npgsql 10.0.3 and MySqlConnector 2.6.2 (and 3.0.0, second leg) spans through <c>AddOtelHelper</c> +
/// <c>AddOtelHelperSql</c>, after the sanitizer. Each test asserts what the driver emits upstream
/// (attribute keys at the pinned version) and that no literal, password or error text of the
/// statement reaches a span attribute or the status.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class SqlDriverIntegrationTests
{
    private const string PasswordInUrl = "otel-test-only";

    private sealed class Capture : BaseProcessor<Activity>
    {
        public ConcurrentQueue<Activity> Ended { get; } = new();

        public override void OnEnd(Activity data) => Ended.Enqueue(data);
    }

    /// <summary>Log records after the helper's processors.</summary>
    private sealed class LogCapture : BaseProcessor<OpenTelemetry.Logs.LogRecord>
    {
        public ConcurrentQueue<(string? Category, ActivityTraceId TraceId, ActivitySpanId SpanId, string? Body, List<KeyValuePair<string, object?>> Attributes)> Records { get; } = new();

        public override void OnEnd(OpenTelemetry.Logs.LogRecord data)
            => Records.Enqueue((data.CategoryName, data.TraceId, data.SpanId, data.FormattedMessage ?? data.Body, data.Attributes?.ToList() ?? new()));
    }

    /// <summary>ADR-014: one correlated record per failed span, with the detail; returns it.</summary>
    private static (string? Category, ActivityTraceId TraceId, ActivitySpanId SpanId, string? Body, List<KeyValuePair<string, object?>> Attributes) AssertCorrelatedLog(LogCapture logs, Activity span, string secret)
    {
        var record = Assert.Single(logs.Records, r => r.Category == "StaffOps.OtelHelper.Database" && r.SpanId == span.SpanId);
        Assert.Equal(span.TraceId, record.TraceId);
        Assert.Contains(secret, record.Body, StringComparison.Ordinal);
        Assert.Contains(secret, (string?)record.Attributes.FirstOrDefault(a => a.Key == "exception.message").Value, StringComparison.Ordinal);
        Assert.False(string.IsNullOrEmpty((string?)record.Attributes.FirstOrDefault(a => a.Key == "exception.stacktrace").Value));
        Assert.NotNull(record.Attributes.FirstOrDefault(a => a.Key == "exception.type").Value);
        var exception = Assert.Single(span.Events, e => e.Name == "exception");
        Assert.DoesNotContain(exception.Tags, t => t.Key is "exception.message" or "exception.stacktrace");
        Assert.Contains(exception.Tags, t => t.Key == "exception.type");
        return record;
    }

    private static ServiceProvider Build(Capture capture, List<MetricSnapshot> metrics, LogCapture? logs = null, List<Activity>? exportedSpans = null, string? parentSource = null, BaseProcessor<Activity>? enricher = null)
    {
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "c14a-drivers";
            o.OtelCollectorEndpoint = "http://localhost:4317";
            o.PrometheusMetricsPort = 0;
        });
        services.AddOtelHelperSql();
        services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(capture));
        if (enricher is not null)
        {
            services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(enricher));
        }

        if (parentSource is not null)
        {
            services.ConfigureOpenTelemetryTracerProvider(b => b.AddSource(parentSource));
        }

        if (exportedSpans is not null)
        {
            services.ConfigureOpenTelemetryTracerProvider(b => b.AddInMemoryExporter(exportedSpans));
        }
        services.ConfigureOpenTelemetryMeterProvider(b => b.AddInMemoryExporter(metrics));
        if (logs is not null)
        {
            services.ConfigureOpenTelemetryLoggerProvider(b => b.AddProcessor(logs));
        }

        var provider = services.BuildServiceProvider();
        // As a host does: the logger factory exists before the tracer provider, so it outlives the
        // tracer's final export (the MySqlConnector records are written then).
        provider.GetRequiredService<Microsoft.Extensions.Logging.ILoggerFactory>();
        provider.GetRequiredService<TracerProvider>();
        provider.GetRequiredService<MeterProvider>();
        return provider;
    }

    /// <summary>The ADO.NET parts of a <c>scheme://user:password@host:port/database</c> URL.</summary>
    private static (string Host, int Port, string User, string Password, string Database) Url(string variable)
    {
        var value = Environment.GetEnvironmentVariable(variable);
        Assert.False(string.IsNullOrEmpty(value), $"{variable} is required (SQL_TEST_REQUIRE=1)");
        var uri = new Uri(value!);
        var userInfo = uri.UserInfo.Split(':', 2);
        return (uri.Host, uri.Port, Uri.UnescapeDataString(userInfo[0]), Uri.UnescapeDataString(userInfo[1]), uri.AbsolutePath.TrimStart('/'));
    }

    /// <summary>No metric point of <paramref name="meter"/> carries <paramref name="poolKey"/> or <paramref name="secret"/> (fix round 1: the pool name is a connection string).</summary>
    private static void AssertNoPoolName(List<MetricSnapshot> metrics, string meter, string poolKey, string secret)
    {
        var points = metrics.Where(m => m.MeterName == meter).SelectMany(m => m.MetricPoints).ToList();
        Assert.NotEmpty(points);
        foreach (var point in points)
        {
            foreach (var tag in point.Tags)
            {
                Assert.NotEqual(poolKey, tag.Key);
                Assert.DoesNotContain(secret, tag.Value?.ToString() ?? string.Empty, StringComparison.Ordinal);
                Assert.DoesNotContain(PasswordInUrl, tag.Value?.ToString() ?? string.Empty, StringComparison.Ordinal);
            }
        }
    }

    /// <summary>Every attribute value and the status description of <paramref name="spans"/>, as text.</summary>
    private static string Texts(IEnumerable<Activity> spans)
        => string.Join("\n", spans.SelectMany(s => s.TagObjects.Concat(s.Events.SelectMany(e => e.Tags)).Select(t => $"{t.Key}={t.Value}").Append($"status={s.StatusDescription}")));

    [DatabaseFact("SQL_TEST_POSTGRES")]
    public async Task Npgsql_Spans_Are_Sanitized_And_Metrics_Exported()
    {
        var (host, port, user, password, database) = Url("SQL_TEST_POSTGRES");
        var capture = new Capture();
        var metrics = new List<MetricSnapshot>();
        var logs = new LogCapture();
        using (var provider = Build(capture, metrics, logs))
        {
            // SSL Password is not used without a client certificate; Npgsql keeps it in the data source
            // name (the connection string without Password), which the sanitizer redacts.
            var cs = new NpgsqlConnectionStringBuilder
            {
                Host = host, Port = port, Username = user, Password = password, Database = database,
                SslPassword = "c14a-ssl-secret", Timeout = 10,
            };
            await using var dataSource = NpgsqlDataSource.Create(cs);
            await using (var connection = await dataSource.OpenConnectionAsync())
            {
                await using (var ok = new NpgsqlCommand("SELECT 'pg-literal-secret' AS v, 42 /* pg-comment-secret */", connection))
                {
                    Assert.Equal("pg-literal-secret", await ok.ExecuteScalarAsync());
                }

                await using var failing = new NpgsqlCommand("SELECT CAST('pgcastsecret' AS integer)", connection);
                var error = await Assert.ThrowsAsync<PostgresException>(() => failing.ExecuteScalarAsync());
                Assert.Equal("22P02", error.SqlState);
            }

            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }

        var spans = capture.Ended.Where(a => a.Source.Name == "Npgsql").ToList();
        var query = Assert.Single(spans, s => (s.GetTagItem("db.query.text") as string)?.StartsWith("SELECT ? AS v", StringComparison.Ordinal) == true);
        Assert.Equal("SELECT ? AS v, ? ", query.GetTagItem("db.query.text"));
        Assert.Equal("postgresql", query.GetTagItem("db.system.name"));
        Assert.Equal("postgresql", query.GetTagItem("db.system")); // added by the helper: Npgsql 10 writes the stable keys only
        Assert.Equal(database, query.GetTagItem("db.namespace"));
        // Task A57: named by db.query.summary (Npgsql 10: db.system.name, "postgresql").
        Assert.Equal("SELECT", query.DisplayName);
        Assert.Equal("SELECT", query.GetTagItem("db.query.summary"));
        var dataSourceName = Assert.IsType<string>(query.GetTagItem("db.npgsql.data_source"));
        Assert.Contains("REDACTED", dataSourceName, StringComparison.Ordinal);

        var failed = Assert.Single(spans, s => Equals(s.GetTagItem("db.query.text"), "SELECT CAST(? AS integer)"));
        Assert.Equal(ActivityStatusCode.Error, failed.Status);
        Assert.Null(failed.StatusDescription);
        Assert.Equal("22P02", failed.GetTagItem("error.type"));
        Assert.Equal("22P02", failed.GetTagItem("db.response.status_code"));
        // ADR-014: the event keeps only the type; the server text (it quotes the literal) is in a
        // correlated log record.
        AssertCorrelatedLog(logs, failed, "pgcastsecret");

        var texts = Texts(spans);
        foreach (var secret in new[] { "pg-literal-secret", "pg-comment-secret", "pgcastsecret", "c14a-ssl-secret", PasswordInUrl })
        {
            Assert.DoesNotContain(secret, texts, StringComparison.Ordinal);
        }

        // Task A55: the helper's duration replaces Npgsql's (which has no db.namespace or error.type).
        Assert.DoesNotContain(metrics, m => m.MeterName == "Npgsql" && m.Name == "db.client.operation.duration");
        var points = DurationPoints(metrics);
        Assert.Contains(points, p => p.Count == 4 && Equals(p["db.system.name"], "postgresql") && Equals(p["db.namespace"], database)
            && Equals(p["server.address"], host) && Equals(p["server.port"], port));
        Assert.Contains(points, p => Equals(p.GetValueOrDefault("error.type"), "22P02") && Equals(p.GetValueOrDefault("db.response.status_code"), "22P02")
            && Equals(p["db.namespace"], database));
        AssertNoPoolName(metrics, "Npgsql", "db.client.connection.pool.name", "c14a-ssl-secret");
    }

    /// <summary>The attribute sets of the helper's <c>db.client.operation.duration</c> in the last export (task A55); never an operation name, summary or text.</summary>
    private static List<Dictionary<string, object?>> DurationPoints(List<MetricSnapshot> metrics)
    {
        var last = metrics.LastOrDefault(m => m.MeterName == "StaffOps.OtelHelper.Sql" && m.Name == "db.client.operation.duration");
        Assert.NotNull(last);
        var sets = last!.MetricPoints.Select(p =>
        {
            var tags = new Dictionary<string, object?>();
            foreach (var tag in p.Tags)
            {
                tags[tag.Key] = tag.Value;
            }

            return tags;
        }).ToList();
        Assert.NotEmpty(sets);
        foreach (var set in sets)
        {
            Assert.DoesNotContain(set.Keys, k => k is "db.operation.name" or "db.query.summary" or "db.query.text" or "db.system" or "db.name");
        }

        return sets;
    }

    [DatabaseFact("SQL_TEST_POSTGRES")]
    public async Task Npgsql_Duration_Is_Recorded_When_No_Span_Is_Sampled()
    {
        var (host, port, user, password, database) = Url("SQL_TEST_POSTGRES");
        var capture = new Capture();
        var metrics = new List<MetricSnapshot>();
        var exported = new List<Activity>();
        Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", "always_off");
        try
        {
            using var provider = Build(capture, metrics, exportedSpans: exported);
            var cs = new NpgsqlConnectionStringBuilder { Host = host, Port = port, Username = user, Password = password, Database = database, Timeout = 10 };
            await using var dataSource = NpgsqlDataSource.Create(cs);
            await using var connection = await dataSource.OpenConnectionAsync();
            await using (var ok = new NpgsqlCommand("SELECT 1", connection))
            {
                Assert.Equal(1, await ok.ExecuteScalarAsync());
            }

            await using var failing = new NpgsqlCommand("SELECT * FROM missing_a55", connection);
            await Assert.ThrowsAsync<PostgresException>(() => failing.ExecuteScalarAsync());
            provider.GetRequiredService<TracerProvider>().ForceFlush();
            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }
        finally
        {
            Environment.SetEnvironmentVariable("OTEL_TRACES_SAMPLER", null);
        }

        // The forced activities reach the tracer's processors (record-only) but no exporter.
        Assert.Empty(exported);
        Assert.Contains(capture.Ended, a => a.Source.Name == "Npgsql" && !a.Recorded);

        Assert.DoesNotContain(capture.Ended, a => a.Source.Name == "Npgsql" && a.Recorded);
        var points = DurationPoints(metrics);
        Assert.Contains(points, p => p.Count == 4 && Equals(p["db.namespace"], database) && Equals(p["server.port"], port));
        Assert.Contains(points, p => Equals(p.GetValueOrDefault("error.type"), "42P01") && Equals(p.GetValueOrDefault("db.response.status_code"), "42P01"));
    }

    /// <summary>
    /// The suite runs with MySqlConnector 2.6 (the supported floor) and, in a second leg, with 3.0 (compose
    /// <c>MYSQLCONNECTOR_VERSION</c>, <c>dotnet/TESTS.md</c>), which removed the legacy conventions.
    /// </summary>
    private static readonly bool DriverV3 = typeof(MySqlConnection).Assembly.GetName().Version!.Major >= 3;

    /// <summary>The statement key MySqlConnector itself writes by default.</summary>
    private static readonly string TextKey = DriverV3 ? "db.query.text" : "db.statement";

    /// <summary>The one ADR-014 record of a span without an exception event: correlated, with the description as the message.</summary>
    private static void AssertDescriptionLog(LogCapture logs, Activity span, string message, string type)
    {
        var record = Assert.Single(logs.Records, r => r.Category == "StaffOps.OtelHelper.Database" && r.SpanId == span.SpanId);
        Assert.Equal(span.TraceId, record.TraceId);
        Assert.Equal(message, record.Body);
        Assert.Equal(message, record.Attributes.FirstOrDefault(a => a.Key == "exception.message").Value);
        Assert.Equal(type, record.Attributes.FirstOrDefault(a => a.Key == "exception.type").Value);
        Assert.DoesNotContain(record.Attributes, a => a.Key == "exception.stacktrace");
        Assert.Null(span.StatusDescription);
        Assert.Empty(span.Events);
    }

    /// <summary>
    /// Failures no server answered, with both driver versions: the detail (the unsupported-type message holds
    /// the parameter's value) leaves the span and is in exactly one correlated record per span.
    /// A refused connection is no server status: <c>_OTHER</c>, no status code (contract D16 value table).
    /// </summary>
    [DatabaseFact("SQL_TEST_MYSQL")]
    public Task MySqlConnector_Client_Failures_Keep_Their_Detail_In_One_Record() => ClientFailuresAsync(enrich: false);

    /// <summary>The same with an application processor that writes the semantic-convention <c>thread.id</c> in <c>OnStart</c>.</summary>
    [DatabaseFact("SQL_TEST_MYSQL")]
    public Task MySqlConnector_Client_Failures_Keep_Their_Detail_With_A_Thread_Id_Enricher() => ClientFailuresAsync(enrich: true);

    private sealed class ThreadIdEnricher : BaseProcessor<Activity>
    {
        public override void OnStart(Activity data) => data.SetTag("thread.id", Environment.CurrentManagedThreadId);
    }

    private static async Task ClientFailuresAsync(bool enrich)
    {
        var (host, port, user, password, database) = Url("SQL_TEST_MYSQL");
        var capture = new Capture();
        var logs = new LogCapture();
        using (var provider = Build(capture, new List<MetricSnapshot>(), logs, enricher: enrich ? new ThreadIdEnricher() : null))
        {
            var cs = new MySqlConnectionStringBuilder
            {
                Server = host, Port = (uint)port, UserID = user, Password = password, Database = database,
                SslMode = MySqlSslMode.None, ConnectionTimeout = 10, Pooling = false, CancellationTimeout = -1,
            };
            await using (var connection = new MySqlConnection(cs.ConnectionString))
            {
                await connection.OpenAsync();
                await using var undefined = new MySqlCommand("SELECT @h1_missing", connection);
                await Assert.ThrowsAsync<MySqlException>(() => undefined.ExecuteScalarAsync());
                await using var unsupported = new MySqlCommand("SELECT 1, @p", connection);
                unsupported.Parameters.AddWithValue("@p", new Version(91, 92, 93, 94));
                await Assert.ThrowsAsync<NotSupportedException>(() => unsupported.ExecuteScalarAsync());
                await using var slow = new MySqlCommand("SELECT SLEEP(30)", connection) { CommandTimeout = 1 };
                await Assert.ThrowsAsync<MySqlException>(() => slow.ExecuteScalarAsync());
            }

            var refused = new MySqlConnectionStringBuilder(cs.ConnectionString) { Server = "127.0.0.1", Port = (uint)TestPorts.FreeTcpPort() };
            await using (var connection = new MySqlConnection(refused.ConnectionString))
            {
                await Assert.ThrowsAsync<MySqlException>(() => connection.OpenAsync());
            }

            provider.GetRequiredService<TracerProvider>().ForceFlush();
            provider.GetRequiredService<OpenTelemetry.Logs.LoggerProvider>().ForceFlush();
        }

        var failed = capture.Ended.Where(s => s.Source.Name == "MySqlConnector" && s.Status == ActivityStatusCode.Error).ToList();
        Assert.Equal(4, failed.Count);
        Assert.DoesNotContain("91.92.93.94", Texts(failed), StringComparison.Ordinal);
        Assert.Equal(4, logs.Records.Count(r => r.Category == "StaffOps.OtelHelper.Database"));
        foreach (var (errorType, type, message) in new[]
        {
            ("MySqlConnector.MySqlException", "MySqlConnector.MySqlException", "Parameter '@h1_missing' must be defined"),
            ("System.NotSupportedException", "System.NotSupportedException", "Value: 91.92.93.94"),
            ("timeout", "MySqlConnector.MySqlException", "The Command Timeout expired"),
            ("_OTHER", "MySqlConnector.MySqlException", DriverV3 ? "UnableToConnectToHost" : "Unable to connect to any of the specified MySQL hosts"),
        })
        {
            var span = Assert.Single(failed, s => Equals(s.GetTagItem("error.type"), errorType));
            Assert.Null(span.StatusDescription);
            Assert.Null(span.GetTagItem("db.response.status_code"));
            var record = Assert.Single(logs.Records, r => r.Category == "StaffOps.OtelHelper.Database" && r.SpanId == span.SpanId);
            Assert.Equal(span.TraceId, record.TraceId);
            Assert.StartsWith(message.StartsWith("Value", StringComparison.Ordinal) ? "Parameter type Version is not supported" : message, record.Body, StringComparison.Ordinal);
            Assert.Contains(message, record.Body, StringComparison.Ordinal);
            Assert.Equal(type, record.Attributes.FirstOrDefault(a => a.Key == "exception.type").Value);
            Assert.Equal(!DriverV3, record.Attributes.Any(a => a.Key == "exception.stacktrace"));
        }
    }

    /// <summary>A command timeout raised by the driver is no server status: <c>timeout</c>, without a status code, on both driver versions.</summary>
    [DatabaseFact("SQL_TEST_MYSQL")]
    public async Task MySqlConnector_Command_Timeout_Is_Error_Type_Timeout()
    {
        var (host, port, user, password, database) = Url("SQL_TEST_MYSQL");
        var capture = new Capture();
        var metrics = new List<MetricSnapshot>();
        using (var provider = Build(capture, metrics))
        {
            // CancellationTimeout -1: the driver closes the connection at the timeout instead of sending
            // KILL QUERY, after which the server would answer with its own error 1317.
            var cs = new MySqlConnectionStringBuilder
            {
                Server = host, Port = (uint)port, UserID = user, Password = password, Database = database,
                SslMode = MySqlSslMode.None, ConnectionTimeout = 10, CancellationTimeout = -1, Pooling = false,
            };
            await using var connection = new MySqlConnection(cs.ConnectionString);
            await connection.OpenAsync();
            await using var slow = new MySqlCommand("SELECT SLEEP(30)", connection) { CommandTimeout = 1 };
            var error = await Assert.ThrowsAnyAsync<MySqlException>(() => slow.ExecuteScalarAsync());
            Assert.Equal(MySqlErrorCode.CommandTimeoutExpired, error.ErrorCode);
            provider.GetRequiredService<TracerProvider>().ForceFlush();
            provider.ForceFlushOtelHelper();
            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }

        var span = Assert.Single(capture.Ended, s => s.Source.Name == "MySqlConnector" && Equals(s.GetTagItem(TextKey), "SELECT SLEEP(?)"));
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Equal("timeout", span.GetTagItem("error.type"));
        Assert.Null(span.GetTagItem("db.response.status_code"));
        Assert.Contains(DurationPoints(metrics), p => Equals(p.GetValueOrDefault("error.type"), "timeout") && !p.ContainsKey("db.response.status_code"));
    }

    [DatabaseFact("SQL_TEST_MYSQL")]
    public async Task MySqlConnector_Spans_Are_Sanitized_And_Metrics_Exported()
    {
        var (host, port, user, password, database) = Url("SQL_TEST_MYSQL");
        var capture = new Capture();
        var metrics = new List<MetricSnapshot>();
        var logs = new LogCapture();
        using (var provider = Build(capture, metrics, logs))
        {
            var cs = new MySqlConnectionStringBuilder
            {
                Server = host, Port = (uint)port, UserID = user, Password = password, Database = database,
                CertificatePassword = "c14a-cert-secret", SslMode = MySqlSslMode.None, ConnectionTimeout = 10,
            };
            await using (var connection = new MySqlConnection(cs.ConnectionString))
            {
                await connection.OpenAsync();
                await using (var ok = new MySqlCommand("SELECT 'my-literal-secret', \"my-double-secret\", 42 # my-comment-secret", connection))
                {
                    Assert.Equal("my-literal-secret", await ok.ExecuteScalarAsync());
                }

                await using var failing = new MySqlCommand("SELECT * FROM missing_c14a WHERE a = 'my-where-secret'", connection);
                var error = await Assert.ThrowsAsync<MySqlException>(() => failing.ExecuteScalarAsync());
                Assert.Equal(MySqlErrorCode.NoSuchTable, error.ErrorCode);

                await using (var create = new MySqlCommand("CREATE TABLE IF NOT EXISTS c14a_dup (id VARCHAR(32) PRIMARY KEY); DELETE FROM c14a_dup", connection))
                {
                    await create.ExecuteNonQueryAsync();
                }

                for (var i = 0; i < 2; i++)
                {
                    await using var insert = new MySqlCommand("INSERT INTO c14a_dup VALUES ('mydupsecret')", connection);
                    if (i == 0)
                    {
                        await insert.ExecuteNonQueryAsync();
                    }
                    else
                    {
                        var duplicate = await Assert.ThrowsAsync<MySqlException>(() => insert.ExecuteNonQueryAsync());
                        Assert.Equal(MySqlErrorCode.DuplicateKeyEntry, duplicate.ErrorCode);
                        Assert.Contains("mydupsecret", duplicate.Message, StringComparison.Ordinal);
                    }
                }
            }

            // MySqlConnector 2.6 stops a failed command's activity before it sets the status (reader
            // Dispose, then CommandExecutor's catch): a processor after the helper's sees the
            // description (residual for application processors). The helper's OTLP exporter sanitizes
            // each batch again; it has not exported yet (batch delay 5 s), and does at shutdown below.
            // 3.0 sets the status first, so the helper's processor already cleaned it, and has no event.
            var late = Assert.Single(capture.Ended, s => Equals(s.GetTagItem(TextKey), "SELECT * FROM missing_c14a WHERE a = ?"));
            Assert.Equal(DriverV3 ? null : "NoSuchTable", late.StatusDescription);
            Assert.Equal(!DriverV3, late.Events.Any(e => e.Name == "exception" && e.Tags.Any(t => t.Key == "exception.message")));

            provider.GetRequiredService<TracerProvider>().ForceFlush();
            provider.GetRequiredService<OpenTelemetry.Logs.LoggerProvider>().ForceFlush();
            provider.GetRequiredService<MeterProvider>().ForceFlush();
        }

        var spans = capture.Ended.Where(a => a.Source.Name == "MySqlConnector").ToList();
        // MySqlConnector 2.6's default without OTEL_SEMCONV_STABILITY_OPT_IN: the legacy conventions only
        // (db.system, db.statement; no db.system.name): the helper adds the new keys. 3.0 writes the stable
        // keys only: the helper adds db.system (as for Npgsql), not db.statement.
        var query = Assert.Single(spans, s => Equals(s.GetTagItem(TextKey), "SELECT ?, ?, ? "));
        Assert.Equal(DriverV3 ? null : "SELECT ?, ?, ? ", query.GetTagItem("db.statement"));
        Assert.Equal("mysql", query.GetTagItem("db.system"));
        Assert.Equal("mysql", query.GetTagItem("db.system.name")); // added by the helper, with db.query.text
        Assert.Equal("SELECT ?, ?, ? ", query.GetTagItem("db.query.text"));
        Assert.Equal(database, query.GetTagItem("db.namespace")); // from db.name (round 3)
        Assert.Equal(host, query.GetTagItem("server.address")); // from net.peer.name
        Assert.Null(query.GetTagItem("db.user"));
        Assert.Null(query.GetTagItem("db.connection_string"));
        Assert.Contains(spans, s => s.DisplayName == "Open");
        Assert.Equal("SELECT", query.DisplayName); // task A57: db.query.summary
        Assert.Equal("SELECT", query.GetTagItem("db.query.summary"));

        var failed = Assert.Single(spans, s => Equals(s.GetTagItem(TextKey), "SELECT * FROM missing_c14a WHERE a = ?"));
        var dup = Assert.Single(spans, s => Equals(s.GetTagItem(TextKey), "INSERT INTO c14a_dup VALUES (?)") && s.Status == ActivityStatusCode.Error);
        Assert.Null(dup.StatusDescription);
        Assert.Equal("1062", dup.GetTagItem("error.type"));
        if (DriverV3)
        {
            // MySqlConnector 3.0 records no exception event: the record comes from the status description,
            // which for a server error is only the name of its code (no server text, no stack trace).
            AssertDescriptionLog(logs, failed, "NoSuchTable", typeof(MySqlException).FullName!);
            AssertDescriptionLog(logs, dup, "DuplicateKeyEntry", typeof(MySqlException).FullName!);
        }
        else
        {
            AssertCorrelatedLog(logs, failed, "missing_c14a");
            AssertCorrelatedLog(logs, dup, "mydupsecret");
        }

        Assert.Equal(ActivityStatusCode.Error, failed.Status);
        Assert.Null(failed.StatusDescription);
        // The MySQL error number, whatever the driver version writes (owner, Q6, 2026-12-07).
        Assert.Equal("1146", failed.GetTagItem("error.type"));
        Assert.Equal("1146", failed.GetTagItem("db.response.status_code"));

        var texts = Texts(spans);
        foreach (var secret in new[] { "my-literal-secret", "my-double-secret", "my-comment-secret", "my-where-secret", "mydupsecret", "c14a-cert-secret", PasswordInUrl })
        {
            Assert.DoesNotContain(secret, texts, StringComparison.Ordinal);
        }

        Assert.Contains(metrics, m => m.MeterName == "MySqlConnector");
        AssertNoPoolName(metrics, "MySqlConnector", "pool.name", "c14a-cert-secret");

        // Task A55: MySqlConnector has no duration of its own; the helper's carries the legacy keys'
        // values under the stable names, the default port, and the failures tagged after the stop
        // (error.type and db.response.status_code: the MySQL error number).
        var points = DurationPoints(metrics);
        Assert.Contains(points, p => p.Count == 4 && Equals(p["db.system.name"], "mysql") && Equals(p["db.namespace"], database)
            && Equals(p["server.address"], host) && Equals(p["server.port"], port));
        foreach (var code in new[] { "1146", "1062" })
        {
            Assert.Contains(points, p => Equals(p.GetValueOrDefault("db.response.status_code"), code)
                && Equals(p.GetValueOrDefault("error.type"), code));
        }
    }

    // ── exemplars (task A60) ─────────────────────────────────────────────────

    private const string ExemplarParent = "a60-integration-parent";

    /// <summary>
    /// Every exemplar of the helper's duration in the last export is the span id of an exported
    /// (recorded) DB CLIENT span of <paramref name="driver"/>; the success and the failure points
    /// each have one, and none names <paramref name="parent"/>.
    /// </summary>
    private static void AssertExemplarsAreDbClientSpans(List<MetricSnapshot> metrics, Capture capture, string driver, Activity parent)
    {
        var dbSpans = capture.Ended
            .Where(a => a.Source.Name == driver && a.Recorded && a.Kind == ActivityKind.Client
                && (a.GetTagItem("db.system.name") ?? a.GetTagItem("db.system")) is not null)
            .Select(a => a.SpanId)
            .ToHashSet();
        Assert.NotEmpty(dbSpans);
        var last = metrics.LastOrDefault(m => m.MeterName == "StaffOps.OtelHelper.Sql" && m.Name == "db.client.operation.duration");
        Assert.NotNull(last);
        var failed = 0;
        var succeeded = 0;
        foreach (var point in last!.MetricPoints)
        {
            var isFailure = false;
            foreach (var tag in point.Tags)
            {
                isFailure |= tag.Key == "error.type";
            }

            Assert.True(point.TryGetExemplars(out var exemplars));
            var count = 0;
            foreach (ref readonly var exemplar in exemplars)
            {
                count++;
                Assert.NotEqual(parent.SpanId, exemplar.SpanId);
                Assert.Contains(exemplar.SpanId, dbSpans);
                Assert.Equal(parent.TraceId, exemplar.TraceId);
            }

            Assert.True(count > 0, "a point without an exemplar");
            if (isFailure)
            {
                failed++;
            }
            else
            {
                succeeded++;
            }
        }

        Assert.True(failed > 0 && succeeded > 0, $"success points {succeeded}, failure points {failed}");
    }

    [DatabaseFact("SQL_TEST_POSTGRES")]
    public async Task Npgsql_Exemplars_Name_The_Command_Span_For_Success_And_Failure()
    {
        var (host, port, user, password, database) = Url("SQL_TEST_POSTGRES");
        var capture = new Capture();
        var metrics = new List<MetricSnapshot>();
        using var provider = Build(capture, metrics, parentSource: ExemplarParent);
        using var parentSource = new ActivitySource(ExemplarParent);
        var cs = new NpgsqlConnectionStringBuilder { Host = host, Port = port, Username = user, Password = password, Database = database, Timeout = 10 };
        await using var dataSource = NpgsqlDataSource.Create(cs);
        await using var connection = await dataSource.OpenConnectionAsync();
        Activity parent;
        using (parent = parentSource.StartActivity("demo.order.process", ActivityKind.Internal)!)
        {
            Assert.True(parent.Recorded);
            await using (var ok = new NpgsqlCommand("SELECT 1", connection))
            {
                Assert.Equal(1, await ok.ExecuteScalarAsync());
            }

            await using var failing = new NpgsqlCommand("SELECT * FROM missing_a60", connection);
            await Assert.ThrowsAsync<PostgresException>(() => failing.ExecuteScalarAsync());
        }

        // Drains the deferred points and collects the helper's readers (the OTLP export may fail:
        // no collector); the in-memory exporter's reader is collected by the provider's flush.
        provider.ForceFlushOtelHelper();
        provider.GetRequiredService<MeterProvider>().ForceFlush();
        AssertExemplarsAreDbClientSpans(metrics, capture, "Npgsql", parent);
    }

    [DatabaseFact("SQL_TEST_MYSQL")]
    public async Task MySqlConnector_Exemplars_Name_The_Command_Span_For_Success_And_Failure()
    {
        var (host, port, user, password, database) = Url("SQL_TEST_MYSQL");
        var capture = new Capture();
        var metrics = new List<MetricSnapshot>();
        using var provider = Build(capture, metrics, parentSource: ExemplarParent);
        using var parentSource = new ActivitySource(ExemplarParent);
        var cs = new MySqlConnectionStringBuilder { Server = host, Port = (uint)port, UserID = user, Password = password, Database = database, SslMode = MySqlSslMode.None, ConnectionTimeout = 10 };
        await using var connection = new MySqlConnection(cs.ConnectionString);
        await connection.OpenAsync();
        Activity parent;
        using (parent = parentSource.StartActivity("demo.order.process", ActivityKind.Internal)!)
        {
            Assert.True(parent.Recorded);
            // A success is a deferred point (recorded from the timer or the flush).
            await using (var ok = new MySqlCommand("SELECT 1", connection))
            {
                Assert.Equal(1L, Convert.ToInt64(await ok.ExecuteScalarAsync()));
            }

            await using var failing = new MySqlCommand("SELECT * FROM missing_a60", connection);
            await Assert.ThrowsAsync<MySqlException>(() => failing.ExecuteScalarAsync());
        }

        // Drains the deferred points and collects the helper's readers (the OTLP export may fail:
        // no collector); the in-memory exporter's reader is collected by the provider's flush.
        provider.ForceFlushOtelHelper();
        provider.GetRequiredService<MeterProvider>().ForceFlush();
        AssertExemplarsAreDbClientSpans(metrics, capture, "MySqlConnector", parent);
    }
}
