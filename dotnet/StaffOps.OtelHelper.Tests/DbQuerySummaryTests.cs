using System.Diagnostics;
using System.Text.Json;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Task A57 (contract design D16, amendment of 2026-12-01): SQL query span names per semconv
/// v1.45 (unchanged since v1.43). <see cref="DbQuerySummary"/> against the shared vectors (<c>parity/sql-query-summary.json</c>,
/// read by every language's tests) and lexer edges, and <see cref="DbSpanRules.NameQuerySpan"/> on
/// activities of the driver sources.
/// </summary>
[Collection("EnvVarTests")]
public sealed class DbQuerySummaryTests
{
    private static JsonElement Vectors()
    {
        // dotnet-tests copies dotnet/ out of the repository: PARITY_CASES names the fixture directory.
        var cases = Environment.GetEnvironmentVariable("PARITY_CASES");
        string? dir = cases is { Length: > 0 } ? Path.GetDirectoryName(cases) : null;
        if (dir is null)
        {
            for (var d = new DirectoryInfo(AppContext.BaseDirectory); d is not null; d = d.Parent)
            {
                if (File.Exists(Path.Combine(d.FullName, "parity", "sql-query-summary.json")))
                {
                    dir = Path.Combine(d.FullName, "parity");
                    break;
                }
            }
        }

        Assert.NotNull(dir);
        using var doc = JsonDocument.Parse(File.ReadAllText(Path.Combine(dir!, "sql-query-summary.json")));
        return doc.RootElement.Clone();
    }

    public static IEnumerable<object[]> Summaries()
        => Vectors().GetProperty("summaries").EnumerateArray().Select(c => new object[]
        {
            c.GetProperty("id").GetString()!,
            c.GetProperty("system").GetString()!,
            c.TryGetProperty("repeat", out var repeat)
                ? string.Concat(repeat.EnumerateArray().Select(r => string.Concat(Enumerable.Repeat(r[0].GetString()!, r[1].GetInt32()))))
                : c.GetProperty("query").GetString()!,
            c.GetProperty("summary").ValueKind == JsonValueKind.Null ? string.Empty : c.GetProperty("summary").GetString()!,
        });

    public static IEnumerable<object[]> Names()
        => Vectors().GetProperty("names").EnumerateArray().Select(c => new object[]
        {
            c.GetProperty("id").GetString()!,
            c.GetProperty("attributes").EnumerateObject().ToDictionary(p => p.Name, p => p.Value.GetString()),
            c.GetProperty("name").GetString()!,
        });

    [Theory]
    [MemberData(nameof(Summaries))]
    public void Summary_Shared_Vectors(string id, string system, string query, string summary)
    {
        var got = DbQuerySummary.Summarize(query, system);
        Assert.True(summary == got, $"{id}: got '{got}', want '{summary}'");
    }

    [Theory]
    [MemberData(nameof(Names))]
    public void SpanName_Shared_Vectors(string id, Dictionary<string, string?> attributes, string name)
        => Assert.True(name == DbQuerySummary.SpanName(k => attributes.GetValueOrDefault(k)), id);

    [Fact]
    public void Summary_And_Name_Edge_Inputs()
    {
        // The language-neutral edges are shared vectors; these inputs exist only in .NET (null, typed ports).
        Assert.Equal(string.Empty, DbQuerySummary.Summarize(null, "postgresql"));
        var port = new Dictionary<string, object?> { ["db.system.name"] = "postgresql", ["server.address"] = "db", ["server.port"] = 5432 };
        Assert.Equal("db:5432", DbQuerySummary.SpanName(k => port.GetValueOrDefault(k)));
        port["server.port"] = 5432L;
        Assert.Equal("db:5432", DbQuerySummary.SpanName(k => port.GetValueOrDefault(k)));
        port["server.port"] = true; // not a port value
        Assert.Equal("db", DbQuerySummary.SpanName(k => port.GetValueOrDefault(k)));
        Assert.Equal(string.Empty, DbQuerySummary.SpanName(_ => null));
    }

    private static Activity Span(string name, params (string Key, object? Value)[] tags)
    {
        var activity = new Activity(name);
        foreach (var (key, value) in tags)
        {
            activity.SetTag(key, value);
        }

        return activity;
    }

    [Fact]
    public void NameQuerySpan_Names_By_Summary_Else_Target_And_Is_Idempotent()
    {
        var insert = Span("postgresql", ("db.system.name", "postgresql"), ("db.namespace", "demo_dotnet"),
            ("db.query.text", "INSERT INTO orders (id) VALUES ($1) ON CONFLICT (id) DO UPDATE SET id = EXCLUDED.id"));
        DbSpanRules.NameQuerySpan(insert);
        Assert.Equal("INSERT orders", insert.DisplayName);
        Assert.Equal("INSERT orders", insert.GetTagItem("db.query.summary"));
        DbSpanRules.NameQuerySpan(insert); // a second pass changes nothing
        Assert.Equal("INSERT orders", insert.DisplayName);

        var legacy = Span("Execute", ("db.system.name", "mysql"), ("db.statement", "SELECT ?, ?, ? "));
        DbSpanRules.NameQuerySpan(legacy);
        Assert.Equal("SELECT", legacy.DisplayName);

        var none = Span("postgresql", ("db.system.name", "postgresql"), ("db.namespace", "demo_dotnet"), ("server.address", "db"), ("db.query.text", "VALUES (1)"));
        DbSpanRules.NameQuerySpan(none);
        Assert.Equal("demo_dotnet", none.DisplayName);
        Assert.Null(none.GetTagItem("db.query.summary"));

        var driver = Span("x", ("db.system.name", "postgresql"), ("db.query.summary", "get order"), ("db.query.text", "SELECT * FROM orders"));
        DbSpanRules.NameQuerySpan(driver);
        Assert.Equal("get order", driver.DisplayName); // a driver's summary is kept

        var open = Span("Open", ("db.system.name", "mysql"), ("db.namespace", "shop"));
        DbSpanRules.NameQuerySpan(open);
        Assert.Equal("Open", open.DisplayName); // no text: name kept

        var nothing = Span("kept", ("db.query.text", "VALUES (1)"));
        DbSpanRules.NameQuerySpan(nothing);
        Assert.Equal("kept", nothing.DisplayName); // no summary, no target, no system
    }

    /// <summary>
    /// SqlClient 1.21 writes its own <c>db.query.summary</c> (and names the span by it) when
    /// <c>OTEL_SEMCONV_STABILITY_OPT_IN</c> holds <c>database</c>; that summary wins. In the default mode it
    /// writes none and the helper's applies.
    /// </summary>
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void Apply_SqlClient_Summary_Per_Semconv_Mode(bool stableMode)
    {
        var sqlClient = new ActivitySource(DbSpanRules.SqlClientSource);
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s == sqlClient,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        using (var span = sqlClient.StartActivity(stableMode ? "SELECT dbo.orders" : "shop", ActivityKind.Client)!)
        {
            span.SetTag("db.system.name", "microsoft.sql_server");
            span.SetTag("db.namespace", "shop");
            span.SetTag("db.query.text", "SELECT TOP 1 * FROM dbo.orders WITH (NOLOCK)");
            if (stableMode)
            {
                span.SetTag("db.query.summary", "SELECT dbo.orders"); // SqlClient's own
            }

            DbSpanRules.Apply(span, legacyKeys: !stableMode);
            Assert.Equal("SELECT dbo.orders", span.DisplayName);
            Assert.Equal("SELECT dbo.orders", span.GetTagItem("db.query.summary"));
        }

        sqlClient.Dispose();
    }

    [Fact]
    public void Apply_Sanitized_And_Raw_Text_Give_The_Same_Summary_For_A_Backslash_String()
    {
        // DbQuerySanitizer drops what follows a PostgreSQL '...' with a backslash; rule QS ends its token
        // stream there too, so the sanitized and the raw text agree (and a value never becomes a target).
        const string raw = "UPDATE t SET v = 'a\\b' FROM u WHERE x = 1";
        Assert.Equal("UPDATE t", DbQuerySummary.Summarize(raw, "postgresql"));
        var npgsql = new ActivitySource(DbSpanRules.NpgsqlSource);
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s == npgsql,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        using (var span = npgsql.StartActivity("postgresql", ActivityKind.Client)!)
        {
            span.SetTag("db.system.name", "postgresql");
            span.SetTag("db.query.text", raw);
            DbSpanRules.Apply(span, legacyKeys: true);
            Assert.Equal("UPDATE t", span.DisplayName);
            Assert.DoesNotContain("a\\b", (string)span.GetTagItem("db.query.text")!, StringComparison.Ordinal);
        }

        npgsql.Dispose();
    }

    public static IEnumerable<object[]> RawTextCases() => new[]
    {
        new object[] { DbSpanRules.MySqlConnectorSource, "db.statement", "SELECT 1--2 FROM t", "SELECT t" },
        new object[] { DbSpanRules.NpgsqlSource, "db.query.text", "SELECT * FROM t /*" + new string('a', 65509) + "*/ JOIN u", "SELECT t u" },
        new object[] { DbSpanRules.NpgsqlSource, "db.query.text", "SELECT * FROM t /*" + new string('a', 65510) + "*/ JOIN u", "SELECT t" },
        new object[] { DbSpanRules.NpgsqlSource, "db.query.text", "DROP \"Q\" RETURNING 'x'", "DROP \"Q\"" },
        new object[] { DbSpanRules.MySqlConnectorSource, "db.statement", "SELECT * FROM a WHERE b = 'x' AND c IN (SELECT 1 FROM d)", "SELECT a SELECT d" },
    };

    /// <summary>
    /// Task A57 re-review: the summary is taken from the raw text before the sanitizer rewrites it,
    /// so .NET matches the other languages (the shared rule on the same input); a second pass (the
    /// exporters') keeps it.
    /// </summary>
    [Theory]
    [MemberData(nameof(RawTextCases))]
    public void Apply_Summarizes_The_Raw_Text_Before_Sanitizing(string sourceName, string key, string raw, string want)
    {
        var system = sourceName == DbSpanRules.NpgsqlSource ? "postgresql" : "mysql";
        Assert.Equal(want, DbQuerySummary.Summarize(raw, system));
        var source = new ActivitySource(sourceName);
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s == source,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        using (var span = source.StartActivity("driver-name", ActivityKind.Client)!)
        {
            if (sourceName == DbSpanRules.NpgsqlSource)
            {
                span.SetTag("db.system.name", system);
            }
            else
            {
                span.SetTag("db.system", system); // MySqlConnector's legacy keys: db.system.name comes later
            }

            span.SetTag(key, raw);
            DbSpanRules.Apply(span, legacyKeys: true);
            Assert.Equal(want, span.DisplayName);
            Assert.Equal(want, span.GetTagItem("db.query.summary"));
            DbSpanRules.Apply(span, legacyKeys: true); // the exporters' pass over the sanitized span
            Assert.Equal(want, span.DisplayName);
        }

        source.Dispose();
    }

    [Fact]
    public void Apply_Names_Sql_Spans_But_Not_Redis_Spans()
    {
        var npgsql = new ActivitySource(DbSpanRules.NpgsqlSource);
        var redis = new ActivitySource(DbSpanRules.StackExchangeRedisSource);
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s == npgsql || s == redis,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        using (var sql = npgsql.StartActivity("postgresql", ActivityKind.Client)!)
        {
            sql.SetTag("db.system.name", "postgresql");
            sql.SetTag("db.query.text", "SELECT id FROM orders WHERE id = 'x'");
            DbSpanRules.Apply(sql, legacyKeys: true);
            Assert.Equal("SELECT orders", sql.DisplayName);
            Assert.Equal("SELECT id FROM orders WHERE id = ?", sql.GetTagItem("db.query.text")); // sanitized first
        }

        using (var cmd = redis.StartActivity("GET", ActivityKind.Client)!)
        {
            cmd.SetTag("db.system", "redis");
            cmd.SetTag("db.statement", "GET");
            DbSpanRules.Apply(cmd, legacyKeys: true);
            Assert.Equal("GET", cmd.DisplayName);
            Assert.Null(cmd.GetTagItem("db.query.summary"));
        }

        npgsql.Dispose();
        redis.Dispose();
    }
}
