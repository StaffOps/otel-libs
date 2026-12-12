namespace StaffOps.OtelLibs.Demo.Tests;

public class DemoSettingsTests
{
    private static Func<string, string?> Env(params (string Key, string Value)[] vars)
    {
        var map = vars.ToDictionary(v => v.Key, v => v.Value);
        return name => map.GetValueOrDefault(name);
    }

    [Fact]
    public void Get_TrimsAndFallsBackOnBlank()
    {
        Assert.Equal("x", DemoSettings.Get("A", "d", Env(("A", " x "))));
        Assert.Equal("d", DemoSettings.Get("A", "d", Env(("A", "  "))));
        Assert.Equal("d", DemoSettings.Get("A", "d", Env()));
    }

    // Parity table of the seconds rule (DE-D7 amendment 2026-12-01); Go, Python and Node.js test the
    // same inputs. expected -1 = the default (7 s).
    [Theory]
    [InlineData("", -1, false)]
    [InlineData("   ", -1, false)]
    [InlineData("5", 5, false)]
    [InlineData(" 0.5 ", 0.5, false)]
    [InlineData("10800", 10800, false)]
    [InlineData("21600", 21600, false)]
    [InlineData(".25", 0.25, false)]
    [InlineData("3.", 3, false)]
    [InlineData("1e3", 1000, false)]
    [InlineData("0.001", 0.001, false)]
    [InlineData("2147483", 2147483, false)]
    [InlineData("2147484", 2147483, true)]
    [InlineData("1e999", 2147483, true)]
    [InlineData("0", -1, true)]
    [InlineData("0.0009", -1, true)]
    [InlineData("1e-10", -1, true)]
    [InlineData("-1", -1, true)]
    [InlineData("+5", -1, true)]
    [InlineData("NaN", -1, true)]
    [InlineData("inf", -1, true)]
    [InlineData("Infinity", -1, true)]
    [InlineData("0x10", -1, true)]
    [InlineData("1_000", -1, true)]
    [InlineData("5s", -1, true)]
    [InlineData("x", -1, true)]
    [InlineData("1e", -1, true)]
    [InlineData("\t5\n", 5, false)]
    [InlineData("\v5\f\r", 5, false)]
    [InlineData("\u00855", -1, true)]
    [InlineData("\u001c5", -1, true)]
    [InlineData("\u00a05", -1, true)]
    [InlineData("\ufeff5", -1, true)]
    [InlineData("\u20035", -1, true)]
    public void Seconds_FollowsTheSharedParityTable(string raw, double expected, bool warns)
    {
        var lines = new List<string>();
        var name = "S_" + Guid.NewGuid().ToString("N");
        var got = DemoSettings.Seconds(name, 7, Env((name, raw)), lines.Add);
        Assert.Equal(TimeSpan.FromSeconds(expected < 0 ? 7 : expected), got);
        Assert.Equal(warns ? 1 : 0, lines.Count);
    }

    [Theory]
    [InlineData("", 8080, false)]
    [InlineData("1", 1, false)]
    [InlineData(" 9000 ", 9000, false)]
    [InlineData("65535", 65535, false)]
    [InlineData("0", 8080, true)]
    [InlineData("65536", 8080, true)]
    [InlineData("-1", 8080, true)]
    [InlineData("+80", 8080, true)]
    [InlineData("80.0", 8080, true)]
    [InlineData("http", 8080, true)]
    [InlineData("99999999999999999999", 8080, true)]
    public void Port_FollowsTheSharedParityTable(string raw, int expected, bool warns)
    {
        var lines = new List<string>();
        var name = "P_" + Guid.NewGuid().ToString("N");
        Assert.Equal(expected, DemoSettings.Port(name, 8080, Env((name, raw)), lines.Add));
        Assert.Equal(warns ? 1 : 0, lines.Count);
    }

    [Fact]
    public void Warnings_OncePerVariable_NameAndValueUsed_NeverTheValueTyped()
    {
        DemoSettings.ResetWarnings();
        var lines = new List<string>();
        DemoSettings.Seconds("DEMO_POLL_SECONDS", 2, Env(("DEMO_POLL_SECONDS", "two")), lines.Add);
        DemoSettings.Seconds("DEMO_POLL_SECONDS", 2, Env(("DEMO_POLL_SECONDS", "-1")), lines.Add);
        DemoSettings.Port("DEMO_HTTP_PORT", 8080, Env(("DEMO_HTTP_PORT", "0")), lines.Add);
        DemoSettings.Seconds("DEMO_INTERVAL_SECONDS", 5, Env(("DEMO_INTERVAL_SECONDS", "9e9")), lines.Add);
        Assert.Equal(
            [
                "invalid value for DEMO_POLL_SECONDS, using the default 2",
                "invalid value for DEMO_HTTP_PORT, using the default 8080",
                "DEMO_INTERVAL_SECONDS is above the maximum of 2147483 s, using 2147483",
            ],
            lines);
        Assert.Equal(2147483, DemoSettings.MaxSeconds);
    }

    [Fact]
    public void Warnings_GoToStandardErrorByDefault()
    {
        var name = "S_" + Guid.NewGuid().ToString("N");
        var previous = Console.Error;
        using var captured = new StringWriter();
        Console.SetError(captured);
        try
        {
            DemoSettings.Seconds(name, 5, Env((name, "x")));
        }
        finally
        {
            Console.SetError(previous);
        }

        Assert.Contains($"demo-config: invalid value for {name}, using the default 5{Environment.NewLine}", captured.ToString(), StringComparison.Ordinal);
    }

    [Fact]
    public void ReadSecretFile_TrimsTheTrailingNewline()
    {
        var path = Path.GetTempFileName();
        try
        {
            File.WriteAllText(path, "s3cr3t-value\n");
            Assert.Equal("s3cr3t-value", DemoSettings.ReadSecretFile("PW_FILE", Env(("PW_FILE", path))));
        }
        finally
        {
            File.Delete(path);
        }
    }

    [Fact]
    public void ReadSecretFile_FailsWithoutRevealingAnything()
    {
        var unset = Assert.Throws<InvalidOperationException>(() => DemoSettings.ReadSecretFile("PW_FILE", Env()));
        Assert.Equal("PW_FILE is not set", unset.Message);

        var missing = Assert.Throws<InvalidOperationException>(() =>
            DemoSettings.ReadSecretFile("PW_FILE", Env(("PW_FILE", "/nonexistent/secret-path"))));
        Assert.DoesNotContain("secret-path", missing.Message);

        var path = Path.GetTempFileName();
        try
        {
            File.WriteAllText(path, "\n");
            var empty = Assert.Throws<InvalidOperationException>(() => DemoSettings.ReadSecretFile("PW_FILE", Env(("PW_FILE", path))));
            Assert.Equal("PW_FILE: the file is empty", empty.Message);
        }
        finally
        {
            File.Delete(path);
        }
    }

    [Theory]
    [InlineData("demo-redis:6380", "demo-redis", 6380)]
    [InlineData("demo-redis", "demo-redis", 6379)]
    [InlineData("demo-redis:bad", "demo-redis", 6379)]
    [InlineData("[::1]:7000", "::1", 7000)]
    [InlineData("[::1]", "::1", 6379)]
    [InlineData("::1", "::1", 6379)]
    [InlineData("demo-redis:0", "demo-redis", 6379)]
    [InlineData("demo-redis:+80", "demo-redis", 6379)]
    [InlineData("[::1]:99999", "::1", 6379)]
    [InlineData(" 10.0.0.1:1 ", "10.0.0.1", 1)]
    public void HostPort_SplitsHostAndPort(string address, string host, int port) =>
        Assert.Equal((host, port), DemoSettings.HostPort(address, 6379));

    [Theory]
    [InlineData(null, "local")]
    [InlineData("", "local")]
    [InlineData("deployment.environment.name=dev", "local")]
    [InlineData("deployment.environment.name=dev,otel_libs.run=20261116t1812", "20261116t1812")]
    [InlineData("otel_libs.run = r%2D1 ,x=y", "r-1")]
    [InlineData("otel_libs.run=", "local")]
    [InlineData("otel_libs.run=%zz,otel_libs.run=second", "%zz")]
    [InlineData("broken,otel_libs.run=ok1", "ok1")]
    public void RunId_ReadsOtelLibsRunFromResourceAttributes(string? attributes, string expected) =>
        Assert.Equal(expected, DemoSettings.RunId(attributes));

    [Fact]
    public void ApiBase_EndsWithOneSlashAndRejectsOtherSchemes()
    {
        Assert.Equal("http://api:8080/", DemoSettings.ApiBase("http://api:8080").ToString());
        Assert.Equal("http://api:8080/", DemoSettings.ApiBase("http://api:8080//").ToString());
        Assert.Equal(new Uri("http://api:8080/orders"), new Uri(DemoSettings.ApiBase("http://api:8080"), "orders"));
        Assert.Throws<InvalidOperationException>(() => DemoSettings.ApiBase("ftp://api"));
        Assert.Throws<InvalidOperationException>(() => DemoSettings.ApiBase("api:8080/x y"));
    }

    [Fact]
    public void BackendUri_AddsPlaintextSchemeWhenMissing()
    {
        Assert.Equal(new Uri("http://backend:50051"), DemoSettings.BackendUri("backend:50051"));
        Assert.Equal(new Uri("https://backend:443"), DemoSettings.BackendUri("https://backend:443"));
        Assert.Throws<InvalidOperationException>(() => DemoSettings.BackendUri("ftp://backend"));
    }

    [Theory]
    [InlineData("true", true)]
    [InlineData("TRUE", true)]
    [InlineData("false", false)]
    [InlineData("1", false)]
    public void SuppressFrameworkExceptions_OnlyForTrue(string raw, bool expected) =>
        Assert.Equal(expected, DemoSettings.SuppressFrameworkExceptions(Env(("DEMO_SUPPRESS_FRAMEWORK_EXCEPTIONS", raw))));

    [Fact]
    public void Keys_ArePerLanguage()
    {
        Assert.Equal("demo:dotnet:orders", DemoSettings.StreamKey);
        Assert.Equal("demo:dotnet:quote:alice", DemoSettings.QuoteKey("alice"));
        Assert.Equal("demo-workers", DemoSettings.ConsumerGroup);
    }

    [Fact]
    public void RedisOptions_CarryEndpointAndDoNotAbortOnConnectFail()
    {
        var options = DemoRedis.Options("demo-redis:6380", "pw");
        Assert.False(options.AbortOnConnectFail);
        Assert.Equal("pw", options.Password);
        var endpoint = Assert.IsType<System.Net.DnsEndPoint>(Assert.Single(options.EndPoints));
        Assert.Equal(("demo-redis", 6380), (endpoint.Host, endpoint.Port));
        Assert.DoesNotContain("pw", options.ToString(includePassword: false));
        Assert.Equal(("demo-redis", 6379), DemoRedis.ServerOf("demo-redis"));
    }

    // SV-D4: the old key stays unless the variable holds messaging without messaging/dup; Go,
    // Python and Node.js test the same 13 inputs. null = unset.
    [Theory]
    [InlineData(null, true)]
    [InlineData("", true)]
    [InlineData("http,database", true)]
    [InlineData("messaging/dup", true)]
    [InlineData("messaging,messaging/dup", true)]
    [InlineData("messaging", false)]
    [InlineData(" MESSAGING \t", false)]
    [InlineData("http, Messaging ,rpc", false)]
    [InlineData("messagingx", true)]
    [InlineData("messaging/old", true)]
    [InlineData("messaging,,", false)]
    [InlineData(",messaging", false)]
    [InlineData("messaging,messaging", false)]
    public void MessagingSystemTags_FollowTheOptIn(string? optIn, bool oldKey)
    {
        var env = optIn is null ? Env() : Env(("OTEL_SEMCONV_STABILITY_OPT_IN", optIn));
        var tags = DemoTelemetry.MessagingSystemTags("redis", env);
        Assert.Equal(new KeyValuePair<string, object?>("messaging.system.name", "redis"), tags[0]);
        if (oldKey)
        {
            Assert.Equal(2, tags.Length);
            Assert.Equal(new KeyValuePair<string, object?>("messaging.system", "redis"), tags[1]);
        }
        else
        {
            Assert.Single(tags);
        }
    }

    [Fact]
    public void MessagingSystemTags_WithoutEnvAnswerTheSameEveryCall()
    {
        // The process environment is read once (SV-D3): two calls agree.
        Assert.Equal(DemoTelemetry.MessagingSystemTags("redis"), DemoTelemetry.MessagingSystemTags("redis"));
    }
}
