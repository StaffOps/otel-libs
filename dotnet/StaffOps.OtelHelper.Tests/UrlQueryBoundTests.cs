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
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>Contract task A69 (design D1, amendment 2026-12-09): a query has at most 2048 bytes, cut between two parameters only.</summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public class UrlQueryBoundTests
{
    private const int Max = UrlQueryRedaction.MaxQuery;
    private const string ServerSwitch = "OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_DISABLE_URL_QUERY_REDACTION";

    private static string Repeat(string text, int count) => new StringBuilder(text.Length * count).Insert(0, text, count).ToString();

    private static int Size(string text) => Encoding.UTF8.GetByteCount(text);

    [Theory]
    [InlineData("sig=")]
    [InlineData("sig=s3cr3t")]
    [InlineData("a=Redacted")]
    [InlineData("a")]
    [InlineData("")]
    [InlineData("é=ü€")]
    [InlineData("%73ig=s3cr3t")]
    public void Every_Result_Is_Whole_Parameters(string part)
    {
        var want = UrlQueryRedaction.RedactQuery(part);
        foreach (var repeat in new[] { 1, 2, 150, 157, 158, 200, 400, 1_000_000 / (Size(part) + 1) })
        {
            var query = Repeat(part + "&", repeat);
            var watch = Stopwatch.StartNew();
            var got = UrlQueryRedaction.RedactQuery(query);
            Assert.True(watch.Elapsed < TimeSpan.FromSeconds(2), $"{repeat}: {watch.Elapsed}");
            Assert.True(Size(got) <= Max, $"{repeat}: {Size(got)}");
            var whole = Repeat(want + "&", repeat);
            if (Size(whole) <= Max)
            {
                Assert.Equal(whole, got);
            }
            else
            {
                var parts = got.Split('&');
                Assert.Equal("REDACTED", parts[^1]);
                Assert.All(parts[..^1], p => Assert.Equal(want, p));
            }

            Assert.Same(got, UrlQueryRedaction.RedactQuery(got)); // the exporter runs the rule again
        }
    }

    [Fact]
    public void Every_Length_Around_The_Limit()
    {
        for (var n = Max - 30; n <= Max + 10; n++)
        {
            var query = "page=2&v=" + new string('x', n - 9);
            Assert.Equal(n <= Max ? query : "page=2&REDACTED", UrlQueryRedaction.RedactQuery(query));
            var more = UrlQueryRedaction.RedactQuery(query + "&sig=s3cr3t");
            Assert.True(Size(more) <= Max);
            Assert.DoesNotContain("s3cr3t", more, StringComparison.Ordinal);
        }

        Assert.Equal("sig=REDACTED&a=1", UrlQueryRedaction.RedactQuery("sig=" + new string('s', 1_000_000) + "&a=1"));
        Assert.Equal(new string('é', 1024), UrlQueryRedaction.RedactQuery(new string('é', 1024)));
        Assert.Equal("REDACTED", UrlQueryRedaction.RedactQuery(new string('é', 1025)));
    }

    [Fact]
    public void Urls_And_Fragments()
    {
        var hostile = Repeat("sig=&", 1000);
        foreach (var (url, want) in new[]
        {
            ($"https://h/p?a=1#{hostile}", "https://h/p?a=1#REDACTED"),
            ($"https://h/p#{hostile}", "https://h/p#REDACTED"),
            ($"https://h/p#{hostile}?sig=s", "https://h/p#REDACTED?sig=REDACTED"),
            ("https://h/#/cb?access_token=t", "https://h/#/cb?access_token=REDACTED"),
            ($"https://h/p?a=1#{hostile[..Max]}", $"https://h/p?a=1#{hostile[..Max]}"),
            ($"https://h/{hostile}?a=1", "https://h/REDACTED?a=1"), // one path segment above 2048 bytes (A71)
            ($"https://h/p?{new string('a', 3000)}", "https://h/p?REDACTED"),
        })
        {
            Assert.Equal(want, UrlQueryRedaction.RedactUrl(url));
        }

        Assert.Equal("/p#x?REDACTED", UrlQueryRedaction.RedactUrl("/p#x?" + new string('a', 3000), keepFragment: false));
        Assert.Equal("?REDACTED", UrlQueryRedaction.RedactQueryValue("?" + new string('a', 3000)));
    }

    private sealed class Capture : BaseProcessor<Activity>
    {
        internal ConcurrentQueue<Activity> Ended { get; } = new();

        public override void OnEnd(Activity data) => Ended.Enqueue(data);
    }

    /// <summary>Kestrel with a 2 MB request line, requests of 1 MB: upstream's rewrite (values <c>Redacted</c>) and, with it off, the values as sent.</summary>
    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task A_Real_Server_Exports_A_Bounded_Query(bool upstreamOff)
    {
        Environment.SetEnvironmentVariable(ServerSwitch, upstreamOff ? "true" : null);
        var capture = new Capture();
        var builder = WebApplication.CreateBuilder();
        builder.Logging.ClearProviders();
        builder.WebHost.ConfigureKestrel(k =>
        {
            k.Listen(IPAddress.Loopback, 0);
            k.Limits.MaxRequestLineSize = 2_000_000;
            k.Limits.MaxRequestBufferSize = 4_000_000;
        });
        builder.Services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        builder.Services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = "a69";
            o.PrometheusMetricsPort = 0;
        });
        builder.Services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(capture));
        await using var app = builder.Build();
        app.Run(context => context.Response.WriteAsync(context.Request.QueryString.Value!.Length.ToString(System.Globalization.CultureInfo.InvariantCulture)));
        await app.StartAsync();
        try
        {
            var port = new Uri(app.Urls.First()).Port;
            foreach (var unit in new[] { "a=&", "sig=&", "a&", "&", "a=s3cr3t&", "%41=&" })
            {
                var query = "?sig=s3cr3t&" + Repeat(unit, 1_000_000 / unit.Length);
                var watch = Stopwatch.StartNew();
                using var client = new TcpClient();
                await client.ConnectAsync(IPAddress.Loopback, port);
                var stream = client.GetStream();
                await stream.WriteAsync(Encoding.ASCII.GetBytes($"GET /o{query} HTTP/1.1\r\nHost: h\r\nConnection: close\r\n\r\n"));
                var answer = await new StreamReader(stream).ReadToEndAsync();
                Assert.StartsWith("HTTP/1.1 200", answer, StringComparison.Ordinal);
                Assert.Contains(query.Length.ToString(System.Globalization.CultureInfo.InvariantCulture), answer, StringComparison.Ordinal); // the application gets all of it

                Activity? server;
                while (!capture.Ended.TryDequeue(out server) && watch.Elapsed < TimeSpan.FromSeconds(10))
                {
                    await Task.Delay(10);
                }

                Assert.True(watch.Elapsed < TimeSpan.FromSeconds(5), $"{unit}: {watch.Elapsed}");
                var exported = Assert.IsType<string>(Assert.IsType<Activity>(server).GetTagItem("url.query"));
                Assert.True(Size(exported) <= Max + 1, $"{unit}: {Size(exported)}");
                Assert.StartsWith(upstreamOff ? "?sig=REDACTED&" : "?sig=Redacted&", exported, StringComparison.Ordinal);
                Assert.EndsWith("&REDACTED", exported, StringComparison.Ordinal);
                Assert.All(server!.TagObjects, tag => Assert.True(Size(tag.Value?.ToString() ?? string.Empty) <= Max + 1, $"{unit}: {tag.Key}"));
            }
        }
        finally
        {
            Environment.SetEnvironmentVariable(ServerSwitch, null);
            await app.StopAsync();
        }
    }
}
