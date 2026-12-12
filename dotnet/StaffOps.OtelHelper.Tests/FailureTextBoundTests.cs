using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Text;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using OpenTelemetry;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Contract task A71 (design D15 and D1, amendments 2026-12-09): every failure record has at most 4096
/// code units of text and 12 KiB of stack, cut never inside a surrogate pair or a percent escape; a path
/// has at most 2048 bytes, cut between two segments.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public class FailureTextBoundTests
{
    private const string M = FailureText.Marker;
    private const int Max = FailureText.MaxText;

    private static string X(int n) => new('x', n);

    private static string Repeat(string text, int count) => new StringBuilder(text.Length * count).Insert(0, text, count).ToString();

    public static TheoryData<string, string> CutCases() => new()
    {
        { "boom", "boom" },
        { string.Empty, string.Empty },
        { X(Max), X(Max) },
        { X(Max + 1), X(Max) + M },
        { X(1_000_000), X(Max) + M },
        { X(Max - 1) + "😀" + X(9), X(Max - 1) + M },
        { X(Max - 2) + "😀" + X(9), X(Max - 2) + "😀" + M },
        { X(Max - 1) + "%41x", X(Max - 1) + M },
        { X(Max - 2) + "%41x", X(Max - 2) + M },
        { X(Max - 3) + "%41x", X(Max - 3) + "%41" + M },
        { X(Max) + M, X(Max) + M },
        { X(Max - 2) + M, X(Max - 2) + M },
        { X(Max + 1) + M, X(Max) + M },
        { X(Max - 2) + "%%x", X(Max - 2) + M }, // review L5: no '%' is kept
        { X(Max - 4) + "%4%%x", X(Max - 4) + M },
        { X(Max - 5) + "%41%4x", X(Max - 5) + "%41" + M },
    };

    [Theory]
    [MemberData(nameof(CutCases))]
    public void Cut_Bounds_Marks_Backs_Off_And_Is_Stable(string text, string want)
    {
        Assert.Equal(want, FailureText.Cut(text));
        Assert.Equal(want, FailureText.Cut(want));
    }

    [Fact]
    public void Cut_Reads_No_More_Than_The_Bound()
    {
        Assert.Null(FailureText.Cut(null));
        var huge = new string('%', 50_000_000);
        var watch = Stopwatch.StartNew();
        for (var i = 0; i < 100; i++)
        {
            FailureText.Cut(huge);
        }

        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(1), watch.Elapsed.ToString());
    }

    [Fact]
    public void Stack_Keeps_The_Type_Line_And_The_Ends()
    {
        var message = X(1_000_000);
        var frames = string.Join('\n', Enumerable.Range(0, 2000).Select(i => $"   at N.C.M{i}() in f.cs:line {i}"));
        var stack = $"System.InvalidOperationException: {message}\n{frames}";
        var got = FailureText.Stack(stack, message)!;
        Assert.True(got.Length <= FailureText.MaxStack, got.Length.ToString(System.Globalization.CultureInfo.InvariantCulture));
        Assert.StartsWith($"System.InvalidOperationException: {X(Max)}{M}\n   at N.C.M0()", got, StringComparison.Ordinal);
        Assert.EndsWith("   at N.C.M1999() in f.cs:line 1999", got, StringComparison.Ordinal);
        Assert.Contains("lines elided by otel-helper", got, StringComparison.Ordinal);
        Assert.Equal(got, FailureText.Stack(got, FailureText.Cut(message)));
        Assert.Equal("short", FailureText.Stack("short", "m"));
        Assert.Null(FailureText.Stack(null, "m"));
    }

    [Fact]
    public void Stack_Keeps_The_Type_Line_When_The_Message_Is_Not_Quoted_And_Searches_Little()
    {
        var frames = string.Join('\n', Enumerable.Range(0, 2000).Select(i => $"   at N.C.M{i}()"));
        var custom = $"Custom.Error: {X(50_000)}\n{frames}";
        var got = FailureText.Stack(custom, "y" + X(10_000))!;
        Assert.StartsWith($"Custom.Error: {X(Max - 14)}{M}\n   at N.C.M0()", got, StringComparison.Ordinal);
        Assert.True(got.Length <= FailureText.MaxStack);

        // A long message that is almost everywhere in a long stack, but never whole: little work.
        var hostile = new string('a', 5_000_000);
        var watch = Stopwatch.StartNew();
        FailureText.Stack(hostile + "\n" + frames, new string('a', 1_000_000) + "b");
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(1), watch.Elapsed.ToString());
    }

    [Fact]
    public void A_Scheme_Only_At_The_Start_And_Never_In_Http_Target()
    {
        // Review M1: "x://" inside a path is no scheme.
        var target = "/" + Repeat("a/", 3000) + "x://h/y?q=1";
        var want = Repeat("/a", 1019) + "/REDACTED?q=1";
        Assert.Equal(want, UrlQueryRedaction.RedactUrl(target, keepFragment: false));
        Assert.Equal(want, UrlQueryRedaction.RedactUrl(target));
        var absolute = "http://h" + Repeat("/a", 1500);
        Assert.Equal(UrlQueryRedaction.BoundPath(absolute) + "?q=1", UrlQueryRedaction.RedactUrl(absolute + "?q=1", keepFragment: false));
        Assert.Equal("http://h" + Repeat("/a", 1019) + "/REDACTED?q=1", UrlQueryRedaction.RedactUrl(absolute + "?q=1"));
    }

    [Fact]
    public void The_Failure_Record_Is_Bounded()
    {
        var logs = new FailureHelperTests.RecordProvider();
        var logger = logs.CreateLogger(FailureLog.Category);
        var exception = new InvalidOperationException("s" + X(1_000_000));
        FailureLog.Write(logger, null, "System.InvalidOperationException", FailureLog.SafeMessage(exception), FailureLog.StackTraceOf(exception, markingStack: true));
        var record = Assert.Single(logs.Records());
        Assert.Equal("s" + X(Max - 1) + M, record.Message);
        Assert.Equal(record.Message, record.Attr("exception.message"));
        var stack = record.Attr("exception.stacktrace")!;
        Assert.True(stack.Length <= FailureText.MaxStack);
        Assert.StartsWith("System.InvalidOperationException: s", stack, StringComparison.Ordinal);
    }

    [Fact]
    public void The_Db_And_Aws_Records_Are_Bounded()
    {
        var logs = new FailureHelperTests.RecordProvider();
        var logger = logs.CreateLogger(DbExceptionLog.Category);
        using var span = new Activity("db").Start();
        var e = new ActivityEvent("exception", tags: new ActivityTagsCollection
        {
            { "exception.type", "Npgsql.PostgresException" },
            { "exception.message", "m" + X(100_000) },
            { "exception.stacktrace", "Npgsql.PostgresException: m" + X(100_000) + "\n   at A.B()" },
        });
        DbExceptionLog.Write(logger, span, e);
        var record = Assert.Single(logs.Records(DbExceptionLog.Category));
        Assert.Equal(Max + M.Length, record.Message.Length);
        Assert.Equal(record.Message, record.Attr("exception.message"));
        Assert.EndsWith("\n   at A.B()", record.Attr("exception.stacktrace"), StringComparison.Ordinal);
        Assert.StartsWith("Npgsql.PostgresException: m", record.Attr("exception.stacktrace"), StringComparison.Ordinal);
    }

    public static TheoryData<string, string> PathCases()
    {
        const string seg = "/abcdefghi";
        return new()
        {
            { "/orders/1", "/orders/1" },
            { string.Empty, string.Empty },
            { "/" + new string('a', 2047), "/" + new string('a', 2047) },
            { "/" + new string('a', 2048), "/REDACTED" },
            { "/orders" + Repeat(seg, 400), "/orders" + Repeat(seg, 203) + "/REDACTED" },
            { new string('a', 3000), "REDACTED" },
            { Repeat("/a", 1019) + "/" + new string('b', 20), Repeat("/a", 1019) + "/REDACTED" },
            { "/" + new string('a', 2039) + "/" + new string('b', 10), "/REDACTED" },
            { "/" + new string('a', 2038) + "/" + new string('b', 10), "/" + new string('a', 2038) + "/REDACTED" },
            { "/x" + Repeat("/éé", 600), "/x" + Repeat("/éé", 407) + "/REDACTED" },
            { "/x" + Repeat("/😀", 600), "/x" + Repeat("/😀", 407) + "/REDACTED" },
            { Repeat("/%E2%82%AC", 300), Repeat("/%E2%82%AC", 203) + "/REDACTED" },
        };
    }

    [Theory]
    [MemberData(nameof(PathCases))]
    public void BoundPath_Whole_Segments_Stable(string path, string want)
    {
        var got = UrlQueryRedaction.BoundPath(path);
        Assert.Equal(want, got);
        Assert.True(Encoding.UTF8.GetByteCount(got) <= UrlQueryRedaction.MaxPath);
        Assert.Same(got, UrlQueryRedaction.BoundPath(got));
    }

    [Fact]
    public void Urls_Keep_Query_And_Fragment_Next_To_A_Cut_Path()
    {
        var path = "/orders" + Repeat("/abcdefghi", 400);
        var cut = "/orders" + Repeat("/abcdefghi", 203) + "/REDACTED";
        Assert.Equal($"https://u@h{cut}?sig=REDACTED&a=1#f", UrlQueryRedaction.RedactUrl($"https://u@h{path}?sig=s3cr3t&a=1#f"));
        Assert.Equal($"{cut}?sig=REDACTED", UrlQueryRedaction.RedactUrl($"{path}?sig=s", keepFragment: false));
        var host = "http://" + new string('h', 3000);
        Assert.Same(host, UrlQueryRedaction.RedactUrl(host));
        const string ordinary = "https://h/a/b?c=1#d";
        Assert.Same(ordinary, UrlQueryRedaction.RedactUrl(ordinary));
        var watch = Stopwatch.StartNew();
        UrlQueryRedaction.BoundPath(new string('/', 1_000_000));
        UrlQueryRedaction.BoundPath(new string('é', 1_000_000));
        Assert.True(watch.Elapsed < TimeSpan.FromSeconds(1));
    }

    [Fact]
    public void Apply_Bounds_Every_Url_Key()
    {
        var path = "/orders" + Repeat("/abcdefghi", 400);
        var cut = "/orders" + Repeat("/abcdefghi", 203) + "/REDACTED";
        using var activity = new Activity("s").Start();
        activity.SetTag("url.path", path).SetTag("url.full", $"http://h{path}").SetTag("http.target", $"{path}?a=1").SetTag("http.url", $"http://h{path}?a=1");
        UrlQueryRedaction.Apply(activity);
        Assert.Equal(cut, activity.GetTagItem("url.path"));
        Assert.Equal($"http://h{cut}", activity.GetTagItem("url.full"));
        Assert.Equal($"{cut}?a=1", activity.GetTagItem("http.target"));
        Assert.Equal($"http://h{cut}?a=1", activity.GetTagItem("http.url"));
    }

    private sealed class Capture : BaseProcessor<Activity>
    {
        internal ConcurrentQueue<Activity> Ended { get; } = new();

        public override void OnEnd(Activity data) => Ended.Enqueue(data);
    }

    /// <summary>Kestrel: a 4 KB path is bounded on the span, whole for the application; the route and the span name stay.</summary>
    [Fact]
    public async Task A_Real_Server_Exports_A_Bounded_Path_And_Keeps_The_Route()
    {
        var capture = new Capture();
        var builder = WebApplication.CreateBuilder();
        builder.Logging.ClearProviders();
        builder.WebHost.ConfigureKestrel(k => k.Listen(IPAddress.Loopback, 0));
        builder.Services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        builder.Services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "a71";
            o.PrometheusMetricsPort = 0;
        });
        builder.Services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(capture));
        await using var app = builder.Build();
        app.MapGet("/files/{**rest}", (string rest) => rest.Length.ToString(System.Globalization.CultureInfo.InvariantCulture));
        await app.StartAsync();
        try
        {
            var port = new Uri(app.Urls.First()).Port;
            var path = "/files" + Repeat("/abcdefghi", 400);
            using var client = new TcpClient();
            await client.ConnectAsync(IPAddress.Loopback, port);
            var stream = client.GetStream();
            await stream.WriteAsync(Encoding.ASCII.GetBytes($"GET {path}?a=1 HTTP/1.1\r\nHost: h\r\nConnection: close\r\n\r\n"));
            var answer = await new StreamReader(stream).ReadToEndAsync();
            Assert.StartsWith("HTTP/1.1 200", answer, StringComparison.Ordinal);
            Assert.Contains("\r\n3999\r\n", answer, StringComparison.Ordinal); // the application gets all of it (chunked body)

            var watch = Stopwatch.StartNew();
            Activity? server;
            while (!capture.Ended.TryDequeue(out server) && watch.Elapsed < TimeSpan.FromSeconds(10))
            {
                await Task.Delay(10);
            }

            Assert.NotNull(server);
            Assert.Equal("/files" + Repeat("/abcdefghi", 203) + "/REDACTED", server!.GetTagItem("url.path"));
            Assert.Equal("/files/{**rest}", server.GetTagItem("http.route"));
            Assert.Equal("GET /files/{**rest}", server.DisplayName);
        }
        finally
        {
            await app.StopAsync();
        }
    }
}
