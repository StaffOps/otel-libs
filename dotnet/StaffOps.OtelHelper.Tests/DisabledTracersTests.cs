using System.Collections.Concurrent;
using System.Diagnostics;
using System.Diagnostics.Metrics;
using System.Net;
using System.Net.Sockets;
using System.Text;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using OpenTelemetry;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;
using StaffOps.OtelHelper.Metrics;
using StaffOps.OtelHelper.Sql;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Task SFT7 (specs/scope-filter, design SF-D6.d, SF-D9, SF-D11, SF-D12): <c>TelemetryOptions.DisabledTracers</c>
/// leaves the matching sources out of the helper's <c>AddSource</c> list, letter case ignored as the SDK
/// subscribes them; protected names stay subscribed; everything that cannot take effect is warned once.
/// In the <c>EnvVarTests</c> collection: the DB duration recorder and activity listeners are process-wide.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class DisabledTracersTests
{
    private const string Service = "sft7-svc";
    private const string KiotaHttp = "Microsoft.Kiota.Http.HttpClientLibrary";
    private const string KiotaAbstractions = "Microsoft.Kiota.Abstractions";

    // ── harness ─────────────────────────────────────────────────────────

    private sealed class Spans : BaseProcessor<Activity>
    {
        private readonly ConcurrentQueue<Activity> _ended = new();

        public override void OnEnd(Activity data) => _ended.Enqueue(data);

        public List<Activity> Ended() => _ended.ToList();
    }

    private sealed class Pipeline : IDisposable
    {
        public required ServiceProvider Provider { get; init; }

        public required Spans Spans { get; init; }

        public required TestDiagnostics Diagnostics { get; init; }

        public required FailureHelperTests.RecordProvider Logs { get; init; }

        public required CurrentIds Ids { get; init; }

        public string[] Warnings => Diagnostics.Lines.Where(l => l.StartsWith("otelhelper: WARN ", StringComparison.Ordinal)).ToArray();

        public void Dispose() => Provider.Dispose();
    }

    /// <summary>The ids of <see cref="Activity.Current"/> when each failure record was logged (the log pipeline's correlation).</summary>
    private sealed class CurrentIds : ILoggerProvider
    {
        private readonly ConcurrentQueue<(string Message, ActivityTraceId TraceId, ActivitySpanId SpanId)> _records = new();

        public List<(string Message, ActivityTraceId TraceId, ActivitySpanId SpanId)> Records() => _records.ToList();

        public ILogger CreateLogger(string categoryName) => new Logger(this, categoryName);

        public void Dispose()
        {
        }

        private sealed class Logger(CurrentIds owner, string category) : ILogger
        {
            public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;

            public bool IsEnabled(LogLevel logLevel) => true;

            public void Log<TState>(LogLevel logLevel, EventId eventId, TState state, Exception? exception, Func<TState, Exception?, string> formatter)
            {
                if (category == FailureLog.Category)
                {
                    owner._records.Enqueue((formatter(state, exception), Activity.Current?.TraceId ?? default, Activity.Current?.SpanId ?? default));
                }
            }
        }
    }

    private static Pipeline Build(Action<TelemetryOptions> configure, Action<IServiceCollection>? before = null)
    {
        var spans = new Spans();
        var logs = new FailureHelperTests.RecordProvider();
        var ids = new CurrentIds();
        var diagnostics = new TestDiagnostics();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        services.AddLogging(b => b.AddProvider(logs).AddProvider(ids));
        before?.Invoke(services);
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = Service;
            o.OtelCollectorEndpoint = "http://127.0.0.1:4317";
            o.PrometheusMetricsPort = 0;
            configure(o);
        });
        services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(spans));
        var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();
        provider.GetRequiredService<OpenTelemetry.Metrics.MeterProvider>();
        return new Pipeline { Provider = provider, Spans = spans, Diagnostics = diagnostics, Logs = logs, Ids = ids };
    }

    private static DisabledTracers.Plan Plan(string[] patterns, string[]? sources = null, string[]? meters = null)
        => DisabledTracers.For(Service, sources ?? Array.Empty<string>(), meters ?? Array.Empty<string>(), DisabledTracers.Usable(patterns));

    private static string[] Messages(DisabledTracers.Plan plan)
        => plan.Warnings.Select(w => w.Message).ToArray();

    /// <summary>A loopback HTTP endpoint answering 200 and keeping each request's <c>traceparent</c>.</summary>
    private sealed class Echo : IDisposable
    {
        private readonly HttpListener _listener;

        public Echo()
        {
            for (var attempt = 1; ; attempt++)
            {
                Port = TestPorts.FreeTcpPort();
                _listener = new HttpListener();
                _listener.Prefixes.Add($"http://127.0.0.1:{Port}/");
                try
                {
                    _listener.Start();
                    break;
                }
                catch (HttpListenerException) when (attempt < 3)
                {
                    _listener.Close();
                }
            }

            _ = Task.Run(async () =>
            {
                while (_listener.IsListening)
                {
                    HttpListenerContext context;
                    try
                    {
                        context = await _listener.GetContextAsync();
                    }
                    catch (Exception)
                    {
                        return;
                    }

                    Traceparents.Enqueue(context.Request.Headers["traceparent"]);
                    context.Response.StatusCode = 200;
                    context.Response.Close();
                }
            });
        }

        public int Port { get; private set; }

        public ConcurrentQueue<string?> Traceparents { get; } = new();

        public void Dispose() => _listener.Close();
    }

    // ── option, validation, matching (SF1, SF2, SF5) ────────────────────

    /// <summary>SF5: items are trimmed with the contract set, blank and null items dropped, exact duplicates collapsed.</summary>
    [Fact]
    public void Usable_Trims_Drops_Blanks_And_Collapses_Duplicates()
    {
        Assert.Equal(new[] { "a.b", "A.B", "c*" }, DisabledTracers.Usable(new[] { " a.b\t", "", "  ", null, "a.b", "A.B", "\nc*" }));
        Assert.Empty(DisabledTracers.Usable(null));
        Assert.Empty(TestDiagnostics.ResolveQuiet(o => o.DisabledTracers = new() { "", " \t" }).DisabledTracers);
        Assert.Equal(new[] { "x" }, TestDiagnostics.ResolveQuiet(o => o.DisabledTracers = new() { "x", " x " }).DisabledTracers);
        Assert.Empty(TestDiagnostics.ResolveQuiet().DisabledTracers);
    }

    /// <summary>SF5 (R8): a null item fails host start through the validator, naming the option and the item.</summary>
    [Fact]
    public void A_Null_Item_Fails_Host_Start()
    {
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.DisabledTracers = new() { "ok", null! };
        });
        using var provider = services.BuildServiceProvider();
        var e = Assert.Throws<OptionsValidationException>(() => provider.GetRequiredService<IOptions<TelemetryOptions>>().Value);
        Assert.Contains("TelemetryOptions.DisabledTracers item #2 is null", e.Message, StringComparison.Ordinal);

        Assert.True(new TelemetryOptionsValidator().Validate(null, new TelemetryOptions { DisabledTracers = new() { "", " " } }).Succeeded);
        Assert.True(new TelemetryOptionsValidator().Validate(null, new TelemetryOptions()).Succeeded);
    }

    /// <summary>SF2: the contract glob on the whole name; letter case folded exactly as OrdinalIgnoreCase folds it.</summary>
    [Theory]
    [InlineData("a*c", "a/b.c", true)]
    [InlineData("a*c", "ac", true)]
    [InlineData("lib.*", "lib.parity", true)]
    [InlineData("lib.*", "parity.lib", false)]
    [InlineData("parity.li?", "parity.lib", true)]
    [InlineData("parity.li?", "parity.li", false)]
    [InlineData("parity.li", "parity.lib", false)]
    [InlineData("arity.lib", "parity.lib", false)]
    [InlineData("Parity.Lib", "parity.lib", true)]
    [InlineData("[ab]", "a", false)]
    [InlineData("[ab]", "[AB]", true)]
    [InlineData("?", "\U0001F600", true)]
    [InlineData("??", "\U0001F600", false)]
    [InlineData("*.*.*", "a.b", false)]
    [InlineData("**", "", true)]
    [InlineData("", "", true)]
    [InlineData("", "a", false)]
    public void Matches_The_Contract_Glob_Case_Insensitively(string pattern, string name, bool expected)
        => Assert.Equal(expected, DisabledTracers.Matches(pattern, name, ignoreCase: true));

    /// <summary>SF2, SF5: a literal pattern matches exactly the names <c>string.Equals(OrdinalIgnoreCase)</c> accepts, non-ASCII letters included.</summary>
    [Fact]
    public void Letter_Case_Folding_Is_Exactly_OrdinalIgnoreCase()
    {
        var samples = new[]
        {
            "a", "A", "z", "Z", "@", "`", "[", "{", "é", "É", "i", "I", "İ", "ı", "k", "K", "K", "s", "ſ", "ß", "ẞ",
            "Σ", "σ", "ς", "\U00010428", "\U00010400", "\uD800", "\uDC00",
        };
        foreach (var a in samples)
        {
            foreach (var b in samples)
            {
                Assert.True(string.Equals(a, b, StringComparison.OrdinalIgnoreCase) == DisabledTracers.Matches(a, b, ignoreCase: true), $"'{a}' vs '{b}'");
                Assert.True(string.Equals(a, b, StringComparison.Ordinal) == DisabledTracers.Matches(a, b, ignoreCase: false), $"'{a}' vs '{b}' ordinal");
            }
        }
    }

    /// <summary>
    /// SF2, SF5: multi-character names in mixed case, literal patterns against <c>string.Equals(OrdinalIgnoreCase)</c>
    /// (the fast path and the code-point decoding over whole names, not only single characters), and globs whose
    /// literal parts fold.
    /// </summary>
    [Theory]
    [InlineData("Microsoft.Kiota.Abstractions", "MICROSOFT.KIOTA.ABSTRACTIONS")]
    [InlineData("microsoft.kiota.http.httpclientlibrary", "Microsoft.Kiota.Http.HttpClientLibrary")]
    [InlineData("École.Données", "éCOLE.dONNÉES")]
    [InlineData("Σίσυφος", "ΣΊΣΥΦΟΣ")]
    [InlineData("straße", "STRASSE")]
    [InlineData("Kelvin\u212A", "kelvink")]
    [InlineData("\U00010428\U00010429.lib", "\U00010400\U00010401.LIB")]
    [InlineData("a.b.c", "a.b.c.")]
    [InlineData("İstanbul", "istanbul")]
    public void Multi_Character_Names_Fold_As_OrdinalIgnoreCase(string pattern, string name)
    {
        Assert.Equal(string.Equals(pattern, name, StringComparison.OrdinalIgnoreCase), DisabledTracers.Matches(pattern, name, ignoreCase: true));
        Assert.Equal(string.Equals(pattern, name, StringComparison.Ordinal), DisabledTracers.Matches(pattern, name, ignoreCase: false));
    }

    /// <summary>SF2: the literal parts of a glob fold too (<c>é*</c> matches <c>ÉCOLE</c>), and a fold never crosses a wildcard.</summary>
    [Theory]
    [InlineData("é*", "ÉCOLE", true)]
    [InlineData("*ÉCOLE", "l'école", true)]
    [InlineData("é?ole", "ÉCOLE", true)]
    [InlineData("é?", "ÉCOLE", false)]
    [InlineData("MICROSOFT.KIOTA.*", "microsoft.kiota.abstractions", true)]
    [InlineData("ss*", "ßa", false)]
    public void Glob_Literals_Fold_Case(string pattern, string name, bool expected)
    {
        Assert.Equal(expected, DisabledTracers.Matches(pattern, name, ignoreCase: true));
        Assert.False(DisabledTracers.Matches(pattern, name, ignoreCase: false));
    }

    /// <summary>SF7, SF-D4: two globs intersect when some name matches both.</summary>
    [Theory]
    [InlineData("*", "StaffOps.OtelHelper.*", true)]
    [InlineData("StaffOps.*", "StaffOps.OtelHelper.*", true)]
    [InlineData("staffops.otelhelper.x", "StaffOps.OtelHelper.*", true)]
    [InlineData("Microsoft.*", "StaffOps.OtelHelper.*", false)]
    [InlineData("a*", "*b", true)]
    [InlineData("a?c", "abd", false)]
    [InlineData("a?c", "a*", true)]
    [InlineData("?", "", false)]
    [InlineData("*", "", true)]
    [InlineData("AWSSDK.*", "awssdk.s3", true)]
    [InlineData("Npgsql", "MySqlConnector", false)]
    public void Intersect_Finds_A_Common_Name(string a, string b, bool expected)
    {
        Assert.Equal(expected, DisabledTracers.Intersect(a, b, ignoreCase: true));
        Assert.Equal(expected, DisabledTracers.Intersect(b, a, ignoreCase: true));
    }

    /// <summary>SF2: the case-sensitive reading, used for the letter-case warning.</summary>
    [Fact]
    public void The_Case_Sensitive_Reading_Does_Not_Fold()
    {
        Assert.False(DisabledTracers.Matches("Parity.Lib", "parity.lib", ignoreCase: false));
        Assert.False(DisabledTracers.Intersect("staffops.otelhelper.x", "StaffOps.OtelHelper.*", ignoreCase: false));
        Assert.True(DisabledTracers.Intersect("StaffOps.OtelHelper.x", "StaffOps.OtelHelper.*", ignoreCase: false));
    }

    // ── the AddSource list (SF1, SF8, SF10) ─────────────────────────────

    /// <summary>SF1: no usable item, the same AddSource list, no line.</summary>
    [Fact]
    public void Without_A_Usable_Pattern_The_Source_List_Is_Unchanged()
    {
        var sources = new[] { "a", "a", "x.*", "Npgsql" };
        foreach (var patterns in new[] { Array.Empty<string>(), new[] { "", "  " } })
        {
            var plan = Plan(patterns, sources, new[] { "Npgsql" });
            Assert.Equal(new[] { Service, "a", "a", "x.*", "Npgsql" }, plan.Sources);
            Assert.Empty(plan.Warnings);
            var diagnostics = new TestDiagnostics();
            DisabledTracers.Report(plan, diagnostics.Sink);
            Assert.Empty(diagnostics.Lines);
        }
    }

    /// <summary>SF8: a matching exact item and the service-name source are not subscribed; others are kept in order.</summary>
    [Fact]
    public void Matching_Exact_Names_And_The_Service_Source_Are_Left_Out()
    {
        var plan = Plan(new[] { "Microsoft.Kiota.*", "sft7-*" }, new[] { "app.a", KiotaHttp, KiotaAbstractions, "app.b" });
        Assert.Equal(new[] { "app.a", "app.b" }, plan.Sources);
        Assert.DoesNotContain(plan.Warnings, w => w.Message.Contains(DisabledTracers.CaseText, StringComparison.Ordinal));
    }

    /// <summary>SF8: a wildcard item is dropped only when a pattern is the same text; a different one is kept and warned when they can share a name.</summary>
    [Fact]
    public void Wildcard_Items_Are_Dropped_Only_When_Identical()
    {
        var plan = Plan(new[] { "Microsoft.Kiota.*", "zzz.*" }, new[] { "microsoft.kiota.*", "Microsoft.*", "Other.*" });
        Assert.Equal(new[] { Service, "Microsoft.*", "Other.*" }, plan.Sources);
        var wildcard = Assert.Single(plan.Warnings, w => w.Message.Contains(DisabledTracers.WildcardText, StringComparison.Ordinal));
        Assert.Equal(new[] { ("pattern", "Microsoft.Kiota.*"), ("source", "Microsoft.*") }, wildcard.Attributes);

        // Identical but for letter case: dropped, and the letter-case warning names it.
        var caseOnly = Assert.Single(plan.Warnings, w => w.Message.Contains(DisabledTracers.CaseText, StringComparison.Ordinal));
        Assert.Equal(new[] { ("pattern", "Microsoft.Kiota.*"), ("source", "microsoft.kiota.*") }, caseOnly.Attributes);
    }

    /// <summary>SF8, SF10: dropping an identical wildcard item subscribes the protected names it covered instead.</summary>
    [Fact]
    public void A_Dropped_Wildcard_Item_Keeps_The_Protected_Names_It_Covered()
    {
        var plan = Plan(new[] { "*" }, new[] { "*" }, new[] { "Npgsql", "MySqlConnector" });
        Assert.Equal(new[] { "Npgsql", "MySqlConnector", DisabledTracers.ProtectedPattern }, plan.Sources);

        // Covering only one driver and no helper name: only that driver comes back.
        Assert.Equal(new[] { Service, "Npgsql" }, Plan(new[] { "Np*" }, new[] { "Np*" }, new[] { "Npgsql", "MySqlConnector" }).Sources);

        // A driver without its meter is an ordinary name.
        Assert.DoesNotContain("Npgsql", Plan(new[] { "*" }, new[] { "*" }).Sources);

        // A wildcard item inside the helper's prefix is kept whole: everything it matches is protected.
        Assert.Equal(new[] { "StaffOps.OtelHelper.P*" }, Plan(new[] { "*", "staffops.otelhelper.p*" }, new[] { "StaffOps.OtelHelper.P*" }).Sources);
    }

    /// <summary>SF10: an exact <c>StaffOps.OtelHelper.</c> name stays subscribed (letter case ignored) and the pattern is warned.</summary>
    [Fact]
    public void Helper_Scopes_Stay_Subscribed_And_Warned()
    {
        var plan = Plan(new[] { "StaffOps.*" }, new[] { "StaffOps.OtelHelper.Parity", "staffops.otelhelper.lower", "StaffOps.Other" });
        Assert.Equal(new[] { Service, "StaffOps.OtelHelper.Parity", "staffops.otelhelper.lower" }, plan.Sources);
        Assert.Single(Messages(plan), m => m.Contains(DisabledTracers.ProtectedText, StringComparison.Ordinal));
    }

    /// <summary>SF7: the letter-case warning fires only for names the helper passes to AddSource.</summary>
    [Fact]
    public void The_Letter_Case_Warning_Covers_Only_Names_The_Helper_Adds()
    {
        var plan = Plan(new[] { "system.net.http", "APP.*" }, new[] { "app.one", "app.two" });
        Assert.Equal(new[] { Service }, plan.Sources);
        var cases = plan.Warnings.Where(w => w.Message.Contains(DisabledTracers.CaseText, StringComparison.Ordinal)).ToArray();
        Assert.Equal(new[] { "app.one", "app.two" }, cases.Select(w => w.Attributes.Single(a => a.Key == "source").Value));
        Assert.Single(Messages(plan), m => m.Contains(DisabledTracers.InstrumentationText, StringComparison.Ordinal));

        // A case-sensitive match of another pattern means no letter-case warning.
        Assert.Empty(Plan(new[] { "APP.*", "app.*" }, new[] { "app.one" }).Warnings);
    }

    /// <summary>SF7, SF8: patterns on sources the helper does not add are warned, naming the sources.</summary>
    [Fact]
    public void Instrumentation_Sources_Are_Warned_Not_Removed()
    {
        var plan = Plan(new[] { "Microsoft.AspNetCore*", "awssdk.s3", "OpenTelemetry.Instrumentation.*", "System.Net.Http" });
        var lines = plan.Warnings.Where(w => w.Message.Contains(DisabledTracers.InstrumentationText, StringComparison.Ordinal)).ToArray();
        Assert.Equal(4, lines.Length);
        Assert.Equal(new[] { "Microsoft.AspNetCore", "Microsoft.AspNetCore.SignalR.Server", "Microsoft.AspNetCore.Components", "Microsoft.AspNetCore.Components.Server.Circuits" },
            lines[0].Attributes.Where(a => a.Key == "source").Select(a => a.Value));
        Assert.Equal("AWSSDK.*", lines[1].Attributes.Single(a => a.Key == "source").Value);
        Assert.Equal(new[] { "OpenTelemetry.Instrumentation.GrpcNetClient", "OpenTelemetry.Instrumentation.SqlClient", "OpenTelemetry.Instrumentation.StackExchangeRedis" },
            lines[2].Attributes.Where(a => a.Key == "source").Select(a => a.Value));
        Assert.Equal("System.Net.Http", lines[3].Attributes.Single(a => a.Key == "source").Value);
        Assert.Empty(Plan(new[] { "Microsoft.Kiota.*" }).Warnings);
    }

    /// <summary>SF7 (design SF-D8): the .NET source warnings never contain the star-only or protected-prefix substrings.</summary>
    [Fact]
    public void Source_Warnings_Use_Their_Own_Substrings()
    {
        var plan = Plan(new[] { "*", "Np*", "Microsoft.*", "App.One" }, new[] { "*", "Other.*", "np*", "app.one" }, new[] { "Npgsql" });
        var kinds = new[] { DisabledTracers.WildcardText, DisabledTracers.DriverText, DisabledTracers.InstrumentationText, DisabledTracers.CaseText };
        foreach (var kind in kinds)
        {
            var found = Messages(plan).Where(m => m.Contains(kind, StringComparison.Ordinal)).ToArray();
            Assert.NotEmpty(found);
            Assert.All(found, m =>
            {
                Assert.DoesNotContain(DisabledTracers.StarOnlyText, m, StringComparison.Ordinal);
                Assert.DoesNotContain(DisabledTracers.ProtectedText, m, StringComparison.Ordinal);
            });
        }

        Assert.Single(Messages(plan), m => m.Contains(DisabledTracers.StarOnlyText, StringComparison.Ordinal));
        Assert.Single(Messages(plan), m => m.Contains(DisabledTracers.ProtectedText, StringComparison.Ordinal));
        Assert.Equal(2, Messages(plan).Count(m => m.Contains(DisabledTracers.DriverText, StringComparison.Ordinal)));
    }

    // ── the pipeline (SF3, SF4, SF7) ────────────────────────────────────

    /// <summary>SF7: one INFO line listing the patterns, the warnings once each, through the diagnostics sink.</summary>
    [Fact]
    public void Setup_Writes_The_Info_Line_And_Each_Warning_Once()
    {
        using var p = Build(o =>
        {
            o.AdditionalActivitySources.Add("app.lib");
            o.DisabledTracers = new() { " App.Lib ", "**", "**" };
        });
        var info = Assert.Single(p.Diagnostics.Lines, l => l.StartsWith("otelhelper: INFO ", StringComparison.Ordinal) && l.Contains(DisabledTracers.InfoText, StringComparison.Ordinal));
        Assert.EndsWith(" pattern=App.Lib pattern=**", info, StringComparison.Ordinal);
        Assert.Single(p.Warnings, l => l.Contains(DisabledTracers.StarOnlyText, StringComparison.Ordinal));
        Assert.Single(p.Warnings, l => l.Contains(DisabledTracers.ProtectedText, StringComparison.Ordinal));
        Assert.Single(p.Warnings, l => l.Contains(DisabledTracers.InstrumentationText, StringComparison.Ordinal));

        // "**" disables app.lib case-sensitively too, so the letter-case warning does not fire.
        Assert.DoesNotContain(p.Warnings, l => l.Contains(DisabledTracers.CaseText, StringComparison.Ordinal));
        Assert.Equal(3, p.Warnings.Count(l => l.Contains("tracer pattern", StringComparison.Ordinal)));
    }

    /// <summary>SF4: with traces or the SDK disabled the option is accepted and writes nothing.</summary>
    [Theory]
    [InlineData("signals")]
    [InlineData("sdk")]
    public void Traces_Or_Sdk_Off_Writes_No_Line(string off)
    {
        Environment.SetEnvironmentVariable("OTEL_SDK_DISABLED", off == "sdk" ? "true" : null);
        try
        {
            using var p = Build(o =>
            {
                o.DisabledTracers = new() { "*", "Microsoft.*" };
                if (off == "signals")
                {
                    o.DisabledSignals = "traces";
                }
            });
            Assert.DoesNotContain(p.Diagnostics.Lines, l => l.Contains("tracer", StringComparison.Ordinal));
        }
        finally
        {
            Environment.SetEnvironmentVariable("OTEL_SDK_DISABLED", null);
        }
    }

    /// <summary>
    /// SF3, SF8: a subscribed-then-disabled Kiota source yields no activity, <c>Activity.Current</c> stays the
    /// caller's, and the HttpClient CLIENT span parents to the caller (local, remote-rooted, or no parent):
    /// no exported span names a parent that is never exported.
    /// </summary>
    [Theory]
    [InlineData("local")]
    [InlineData("remote")]
    [InlineData("none")]
    public async Task The_HttpClient_Span_Parents_To_The_Caller_Under_A_Disabled_Kiota_Source(string parent)
    {
        using var echo = new Echo();
        using var p = Build(o =>
        {
            o.AdditionalActivitySources.AddRange(new[] { KiotaHttp, KiotaAbstractions, "sft7.app" });
            o.DisabledTracers = new() { "Microsoft.Kiota.*" };
        });
        using var kiota = new ActivitySource(KiotaHttp);
        using var app = new ActivitySource("sft7.app");
        var remote = new ActivityContext(ActivityTraceId.CreateRandom(), ActivitySpanId.CreateRandom(), ActivityTraceFlags.Recorded, isRemote: true);
        using var caller = parent switch
        {
            "local" => app.StartActivity("caller"),
            "remote" => app.StartActivity("caller", ActivityKind.Server, remote),
            _ => null,
        };
        Assert.Equal(parent != "none", caller is not null);
        var before = Activity.Current;

        Assert.Null(kiota.StartActivity("GET"));
        Assert.Null(kiota.StartActivity("GET", ActivityKind.Client, remote));
        Assert.Same(before, Activity.Current);

        using (var client = new HttpClient())
        {
            (await client.GetAsync($"http://127.0.0.1:{echo.Port}/kiota")).Dispose();
        }

        Assert.Same(before, Activity.Current);
        caller?.Stop();
        var exported = p.Spans.Ended();
        var http = Assert.Single(exported, a => a.Kind == ActivityKind.Client && a.Source.Name == "System.Net.Http");
        Assert.DoesNotContain(exported, a => a.Source.Name.StartsWith("Microsoft.Kiota", StringComparison.Ordinal));
        if (caller is null)
        {
            Assert.Equal(default(ActivitySpanId), http.ParentSpanId);
        }
        else
        {
            Assert.Equal(caller.SpanId, http.ParentSpanId);
            Assert.Equal(caller.TraceId, http.TraceId);
        }

        if (parent == "remote")
        {
            Assert.Equal(remote.TraceId, http.TraceId);
        }

        var known = exported.Select(a => a.SpanId).Append(remote.SpanId).Append(default(ActivitySpanId)).ToHashSet();
        Assert.All(exported, a => Assert.Contains(a.ParentSpanId, known));
        Assert.True(echo.Traceparents.TryDequeue(out var traceparent));
        // .NET 10 also sets the W3C "random trace id" flag (0x02) on a trace it starts, so the
        // flags are the CLIENT activity's own; the sampled bit must be set (CI run 48592804159).
        Assert.True(http.ActivityTraceFlags.HasFlag(ActivityTraceFlags.Recorded));
        Assert.Equal($"00-{http.TraceId.ToHexString()}-{http.SpanId.ToHexString()}-{(int)http.ActivityTraceFlags:x2}", traceparent);
    }

    /// <summary>SF8 (with the SQL package): pattern <c>Npgsql</c> keeps the driver source recorded and warns, metrics on and off.</summary>
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void Npgsql_With_The_Sql_Package_Stays_Recorded_And_Is_Warned(bool metrics)
    {
        using var p = Build(o =>
        {
            o.DisabledTracers = new() { "Npgsql" };
            if (!metrics)
            {
                o.DisabledSignals = "metrics";
            }
        }, services => services.AddOtelHelperSql());
        using var npgsql = new ActivitySource(DbSpanRules.NpgsqlSource);
        using (var activity = npgsql.StartActivity("SELECT", ActivityKind.Client))
        {
            Assert.NotNull(activity);
            Assert.True(activity!.Recorded);
        }

        Assert.Single(p.Spans.Ended(), a => a.Source.Name == DbSpanRules.NpgsqlSource);
        Assert.Single(p.Warnings, l => l.Contains(DisabledTracers.DriverText, StringComparison.Ordinal) && l.Contains("source=Npgsql", StringComparison.Ordinal));
    }

    /// <summary>
    /// SF8 (no SQL package): <c>Npgsql</c> listed as source and meter is kept and warned; as source only it is
    /// disabled (<c>StartActivity</c> returns null, <c>Activity.Current</c> unchanged).
    /// </summary>
    [Fact]
    public void Npgsql_Listed_By_The_Application_Follows_Its_Meter()
    {
        Assert.Null(DbOperationDuration.Current);
        using var npgsql = new ActivitySource(DbSpanRules.NpgsqlSource);
        using (var p = Build(o =>
        {
            o.AdditionalActivitySources.Add("Npgsql");
            o.AdditionalMeters.Add("Npgsql");
            o.DisabledTracers = new() { "npgsql" };
        }))
        {
            using (var activity = npgsql.StartActivity("SELECT", ActivityKind.Client))
            {
                Assert.True(activity is { Recorded: true });
            }

            Assert.Single(p.Warnings, l => l.Contains(DisabledTracers.DriverText, StringComparison.Ordinal));
            Assert.DoesNotContain(p.Warnings, l => l.Contains(DisabledTracers.CaseText, StringComparison.Ordinal));
        }

        Assert.Null(DbOperationDuration.Current);
        using (var p = Build(o =>
        {
            o.AdditionalActivitySources.Add("Npgsql");
            o.DisabledTracers = new() { "Npgsql" };
        }))
        {
            using var app = new ActivitySource(Service);
            using var caller = app.StartActivity("caller");
            Assert.NotNull(caller);
            Assert.Null(npgsql.StartActivity("SELECT", ActivityKind.Client));
            Assert.Same(caller, Activity.Current);
            Assert.DoesNotContain(p.Warnings, l => l.Contains(DisabledTracers.DriverText, StringComparison.Ordinal));
        }
    }

    /// <summary>SF8, SF10: wildcard item <c>*</c> with pattern <c>*</c> keeps a protected driver and the helper's scopes, and drops the rest.</summary>
    [Fact]
    public void Star_Item_With_Star_Pattern_Keeps_A_Protected_Driver()
    {
        using var p = Build(o =>
        {
            o.AdditionalActivitySources.Add("*");
            o.AdditionalMeters.Add("Npgsql");
            o.DisabledTracers = new() { "*" };
        });
        using var npgsql = new ActivitySource(DbSpanRules.NpgsqlSource);
        using var helper = new ActivitySource("StaffOps.OtelHelper.Sft7");
        using var other = new ActivitySource("sft7.other");
        using var service = new ActivitySource(Service);
        Assert.Null(other.StartActivity("x"));
        Assert.Null(service.StartActivity("x"));
        using (var a = npgsql.StartActivity("SELECT"))
        {
            Assert.True(a is { Recorded: true });
        }

        using (var a = helper.StartActivity("y"))
        {
            Assert.True(a is { Recorded: true });
        }

        Assert.Equal(new[] { "SELECT", "y" }, p.Spans.Ended().Select(a => a.DisplayName).OrderBy(n => n, StringComparer.Ordinal));
    }

    /// <summary>
    /// SF4, SF-D12 (.NET): <c>WithSpan</c> / <c>WithSpanAsync</c> on a disabled source write the record with the
    /// parent's ids and leave the parent unmarked; <c>RecordFailure(e, null)</c> and <c>RecordFailure(e)</c> mark
    /// the parent ERROR (the <c>Activity.Current</c> fallback, an accepted difference) and write one record.
    /// </summary>
    [Fact]
    public async Task Failure_Apis_On_A_Disabled_Source()
    {
        using var p = Build(o =>
        {
            o.AdditionalActivitySources.Add("sft7.lib");
            o.DisabledTracers = new() { "sft7.lib" };
        });
        using var app = new ActivitySource(Service);
        using var lib = new ActivitySource("sft7.lib");

        var parent = app.StartActivity("parent")!;
        Assert.Throws<InvalidOperationException>(() => lib.WithSpan("lib-op", a =>
        {
            Assert.Null(a);
            throw new InvalidOperationException("sync");
        }));
        await Assert.ThrowsAsync<ArgumentException>(() => lib.WithSpanAsync("lib-op-async", async a =>
        {
            Assert.Null(a);
            await Task.Yield();
            throw new ArgumentException("async");
        }));
        Assert.Same(parent, Activity.Current);
        parent.Stop();
        Assert.Equal(ActivityStatusCode.Unset, parent.Status);
        Assert.Null(parent.GetTagItem("error.type"));
        // No activity is handed to the record, so it carries no explicit ids; the log pipeline correlates it
        // with Activity.Current, the parent.
        Assert.Equal(new[] { "sync", "async" }, p.Logs.Records().Select(r => r.Message));
        var correlated = p.Ids.Records();
        Assert.Equal(new[] { "sync", "async" }, correlated.Select(r => r.Message));
        Assert.All(correlated, r =>
        {
            Assert.Equal(parent.TraceId, r.TraceId);
            Assert.Equal(parent.SpanId, r.SpanId);
        });

        foreach (var explicitNull in new[] { true, false })
        {
            var marked = app.StartActivity("marked")!;
            var activity = lib.StartActivity("lib-op");
            Assert.Null(activity);
            var before = p.Logs.Records().Count;
            if (explicitNull)
            {
                Failures.RecordFailure(new TimeoutException("handled"), activity);
            }
            else
            {
                Failures.RecordFailure(new TimeoutException("handled"));
            }

            marked.Stop();
            Assert.Equal(ActivityStatusCode.Error, marked.Status);
            Assert.Equal("System.TimeoutException", marked.GetTagItem("error.type"));
            var record = Assert.Single(p.Logs.Records().Skip(before));
            Assert.Equal(marked.SpanId.ToHexString(), record.Attr("span_id"));
        }
    }

    /// <summary>
    /// SF4 r4.2 (server failure record, owner rulings 2026-12-10): the ASP.NET Core server source is subscribed by
    /// the instrumentation package, so a pattern on it (or <c>*</c>) only warns; the server span stays and a
    /// failed request writes exactly one record.
    /// </summary>
    [Theory]
    [InlineData("Microsoft.AspNetCore")]
    [InlineData("*")]
    public async Task A_Pattern_On_The_Server_Source_Keeps_The_Server_Span_And_One_Record(string pattern)
    {
        var spans = new Spans();
        var logs = new FailureHelperTests.RecordProvider();
        var diagnostics = new TestDiagnostics();
        var builder = WebApplication.CreateBuilder();
        builder.Logging.ClearProviders();
        builder.Logging.AddProvider(logs);
        builder.WebHost.ConfigureKestrel(k => k.Listen(IPAddress.Loopback, 0));
        builder.Services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        builder.Services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = Service;
            o.PrometheusMetricsPort = 0;
            o.AdditionalActivitySources.Add("Microsoft.AspNetCore");
            o.DisabledTracers = new() { pattern };
        });
        builder.Services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(spans));
        await using var web = builder.Build();
        web.MapGet("/boom", () => { throw new InvalidOperationException("sft7 boom"); });
        await web.StartAsync();
        try
        {
            var port = new Uri(web.Urls.First()).Port;
            using (var client = new TcpClient())
            {
                await client.ConnectAsync(IPAddress.Loopback, port);
                var stream = client.GetStream();
                await stream.WriteAsync(Encoding.ASCII.GetBytes($"GET /boom HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"));
                var answer = await new StreamReader(stream).ReadToEndAsync();
                Assert.StartsWith("HTTP/1.1 500", answer, StringComparison.Ordinal);
            }

            var watch = Stopwatch.StartNew();
            while ((logs.Records().Count == 0 || !spans.Ended().Any(a => a.Kind == ActivityKind.Server)) && watch.Elapsed < TimeSpan.FromSeconds(10))
            {
                await Task.Delay(10);
            }

            await Task.Delay(100);
            var server = Assert.Single(spans.Ended(), a => a.Kind == ActivityKind.Server && Equals(a.GetTagItem("server.port"), port));
            var record = Assert.Single(logs.Records());
            Assert.Equal("sft7 boom", record.Message);
            Assert.Equal(server.SpanId.ToHexString(), record.Attr("span_id"));
            Assert.Contains(diagnostics.Lines, l => l.Contains(DisabledTracers.InstrumentationText, StringComparison.Ordinal) && l.Contains("source=Microsoft.AspNetCore", StringComparison.Ordinal));
        }
        finally
        {
            await web.StopAsync();
        }
    }

    /// <summary>SF4: a disabled source's meter still exports (traces only).</summary>
    [Fact]
    public void A_Disabled_Source_Keeps_Its_Meter()
    {
        var exported = new List<OpenTelemetry.Metrics.Metric>();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = Service;
            o.PrometheusMetricsPort = 0;
            o.MetricExporters = "prometheus";
            o.AdditionalActivitySources.Add("sft7.metered");
            o.AdditionalActivitySources.Add("other.metered");
            o.AdditionalMeters.Add("sft7.metered");
            o.DisabledTracers = new() { "sft7.*" };
        });
        services.ConfigureOpenTelemetryMeterProvider(b => b.AddInMemoryExporter(exported));
        using var provider = services.BuildServiceProvider();
        var meterProvider = provider.GetRequiredService<OpenTelemetry.Metrics.MeterProvider>();
        provider.GetRequiredService<TracerProvider>();
        using var source = new ActivitySource("sft7.metered");
        using var meter = new Meter("sft7.metered");
        using var other = new ActivitySource("other.metered");
        Assert.Null(source.StartActivity("x"));
        using (var kept = other.StartActivity("y"))
        {
            // Off twin: a listed source no pattern matches is still recorded.
            Assert.True(kept is { Recorded: true });
        }

        meter.CreateCounter<long>("sft7.calls").Add(1);
        meterProvider.ForceFlush();
        Assert.Contains(exported, m => m.Name == "sft7.calls");
    }
}
