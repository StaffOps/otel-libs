using System.Collections;
using System.Diagnostics;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using OpenTelemetry;
using OpenTelemetry.Logs;
using OpenTelemetry.Trace;
using RpcException = Grpc.Core.RpcException;
using RpcStatus = Grpc.Core.Status;
using RpcStatusCode = Grpc.Core.StatusCode;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Task C23 (contract R11, design D15, ADR-016; .NET design D-NET17): the span function
/// <c>WithSpan</c> / <c>WithSpanAsync</c> and the record function <c>Failures.RecordFailure</c> — ERROR
/// without a description and <c>error.type</c> on a failure, Unset on success, never Ok, no
/// <c>exception</c> event, a cancellation Unset with no record, one correlated ERROR record per marked
/// span (category <c>StaffOps.OtelHelper.Failure</c>), the <c>Exception.Data["otel.error_type"]</c>
/// override.
/// </summary>
[Collection("EnvVarTests")]
[ResetGlobalPropagation]
public sealed class FailureHelperTests : IDisposable
{
    private const string Service = "c23-svc";

    public FailureHelperTests() => Environment.SetEnvironmentVariable("OTEL_TRACES_EXPORTER", null);

    public void Dispose() => Environment.SetEnvironmentVariable("OTEL_TRACES_EXPORTER", null);

    // ── harness ─────────────────────────────────────────────────────────

    internal sealed record LogEntry(string Category, LogLevel Level, string Message, Dictionary<string, object?> Attributes)
    {
        public string? Attr(string key) => Attributes.TryGetValue(key, out var v) ? v?.ToString() : null;
    }

    /// <summary>Every record of every category, with its state as attributes.</summary>
    internal sealed class RecordProvider : ILoggerProvider
    {
        private readonly List<LogEntry> _records = new();

        public IReadOnlyList<LogEntry> Records(string category = FailureLog.Category)
        {
            lock (_records)
            {
                return _records.Where(r => r.Category == category).ToList();
            }
        }

        public ILogger CreateLogger(string categoryName) => new RecordLogger(this, categoryName);

        public void Dispose()
        {
        }

        private sealed class RecordLogger : ILogger
        {
            private readonly RecordProvider _owner;
            private readonly string _category;

            public RecordLogger(RecordProvider owner, string category)
            {
                _owner = owner;
                _category = category;
            }

            public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;

            public bool IsEnabled(LogLevel logLevel) => true;

            public void Log<TState>(LogLevel logLevel, EventId eventId, TState state, Exception? exception, Func<TState, Exception?, string> formatter)
            {
                var attributes = new Dictionary<string, object?>();
                if (state is IEnumerable<KeyValuePair<string, object?>> pairs)
                {
                    foreach (var (k, v) in pairs)
                    {
                        attributes[k] = v;
                    }
                }

                lock (_owner._records)
                {
                    _owner._records.Add(new LogEntry(_category, logLevel, formatter(state, exception), attributes));
                }
            }
        }
    }

    private sealed class Spans : BaseProcessor<Activity>
    {
        private readonly List<Activity> _ended = new();

        public override void OnEnd(Activity data)
        {
            lock (_ended)
            {
                _ended.Add(data);
            }
        }

        public List<Activity> Ended()
        {
            lock (_ended)
            {
                return _ended.ToList();
            }
        }
    }

    private sealed class Pipeline : IDisposable
    {
        public required ServiceProvider Provider { get; init; }

        public required RecordProvider Logs { get; init; }

        public required Spans Spans { get; init; }

        public required TestDiagnostics Diagnostics { get; init; }

        public ActivitySource Source { get; } = new(Service);

        public void Dispose()
        {
            Source.Dispose();
            Provider.Dispose();
        }
    }

    private static Pipeline Build()
    {
        var logs = new RecordProvider();
        var spans = new Spans();
        var diagnostics = new TestDiagnostics();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        services.AddLogging(b => b.AddProvider(logs));
        services.AddOtelHelper(o =>
        {
            TestDiagnostics.Identified(o);
            o.ServiceName = Service;
            o.OtelCollectorEndpoint = "http://127.0.0.1:4317";
            o.PrometheusMetricsPort = 0;
        });
        services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(spans));
        var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();
        return new Pipeline { Provider = provider, Logs = logs, Spans = spans, Diagnostics = diagnostics };
    }

    private sealed class OrderRejected : Exception
    {
        public OrderRejected(string message)
            : base(message)
        {
        }
    }

    private static void AssertMarked(Activity span, string errorType)
    {
        Assert.Equal(ActivityStatusCode.Error, span.Status);
        Assert.Null(span.StatusDescription);
        Assert.Equal(errorType, span.GetTagItem("error.type"));
        Assert.Empty(span.Events);
    }

    private static void AssertRecord(LogEntry record, Activity span, string type, string message)
    {
        Assert.Equal(LogLevel.Error, record.Level);
        Assert.Equal(message, record.Message);
        Assert.Equal(type, record.Attr("exception.type"));
        Assert.Equal(message, record.Attr("exception.message"));
        Assert.Contains(type.Split('.').Last(), record.Attr("exception.stacktrace"));
        Assert.Equal(span.TraceId.ToHexString(), record.Attr("trace_id"));
        Assert.Equal(span.SpanId.ToHexString(), record.Attr("span_id"));
    }

    // ── span function ───────────────────────────────────────────────────

    [Fact]
    public void A_Failure_Marks_The_Span_Writes_One_Record_And_Propagates_By_Identity()
    {
        using var p = Build();
        var thrown = new OrderRejected("order 42 rejected");
        Activity? seen = null;
        var caught = Assert.Throws<OrderRejected>(() => p.Source.WithSpan("place-order", a =>
        {
            seen = a;
            throw thrown;
        }));

        Assert.Same(thrown, caught);
        var span = Assert.Single(p.Spans.Ended(), s => s.DisplayName == "place-order");
        Assert.Same(seen, span);
        AssertMarked(span, typeof(OrderRejected).FullName!);
        AssertRecord(Assert.Single(p.Logs.Records()), span, typeof(OrderRejected).FullName!, "order 42 rejected");
        Assert.Contains(nameof(A_Failure_Marks_The_Span_Writes_One_Record_And_Propagates_By_Identity), caught.StackTrace);
    }

    [Fact]
    public async Task An_Async_Failure_Marks_The_Span_And_Writes_One_Record()
    {
        using var p = Build();
        var ex = await Assert.ThrowsAsync<InvalidOperationException>(() => p.Source.WithSpanAsync("async-work", async _ =>
        {
            await Task.Yield();
            throw new InvalidOperationException("async boom");
        }));

        var span = Assert.Single(p.Spans.Ended(), s => s.DisplayName == "async-work");
        AssertMarked(span, "System.InvalidOperationException");
        AssertRecord(Assert.Single(p.Logs.Records()), span, "System.InvalidOperationException", "async boom");
        Assert.Equal("async boom", ex.Message);
    }

    [Fact]
    public async Task A_Value_Returning_Async_Failure_Is_Marked_Too()
    {
        using var p = Build();
        await Assert.ThrowsAsync<ArgumentException>(() => p.Source.WithSpanAsync<int>("async-value", _ => Task.FromException<int>(new ArgumentException("bad"))));
        AssertMarked(Assert.Single(p.Spans.Ended(), s => s.DisplayName == "async-value"), "System.ArgumentException");
        Assert.Single(p.Logs.Records());
    }

    [Fact]
    public async Task Success_Leaves_The_Span_Unset_With_No_Record_Never_Ok()
    {
        using var p = Build();
        p.Source.WithSpan("sync-ok", _ => { });
        Assert.Equal(7, p.Source.WithSpan("sync-value", _ => 7));
        await p.Source.WithSpanAsync("async-ok", _ => Task.CompletedTask);
        Assert.Equal("v", await p.Source.WithSpanAsync("async-value", _ => Task.FromResult("v")));

        var spans = p.Spans.Ended().Where(s => s.Source.Name == Service).ToList();
        Assert.Equal(4, spans.Count);
        Assert.All(spans, s =>
        {
            Assert.Equal(ActivityStatusCode.Unset, s.Status);
            Assert.Null(s.GetTagItem("error.type"));
        });
        Assert.Empty(p.Logs.Records());
    }

    [Fact]
    public void Kind_Tags_And_Links_Reach_The_Span_And_The_Work_Sees_It_Current()
    {
        using var p = Build();
        var link = new ActivityLink(new ActivityContext(ActivityTraceId.CreateRandom(), ActivitySpanId.CreateRandom(), ActivityTraceFlags.Recorded));
        p.Source.WithSpan("consume", a => Assert.Same(Activity.Current, a), ActivityKind.Consumer,
            tags: new[] { new KeyValuePair<string, object?>("messaging.system", "kafka") }, links: new[] { link });

        var span = Assert.Single(p.Spans.Ended(), s => s.DisplayName == "consume");
        Assert.Equal(ActivityKind.Consumer, span.Kind);
        Assert.Equal("kafka", span.GetTagItem("messaging.system"));
        Assert.Equal(link.Context.TraceId, Assert.Single(span.Links).Context.TraceId);
    }

    [Fact]
    public void Root_Starts_A_New_Trace_And_Restores_The_Previous_Activity()
    {
        using var p = Build();
        using var outer = p.Source.StartActivity("outer")!;
        Assert.Throws<InvalidOperationException>(() => p.Source.WithSpan("iteration", a =>
        {
            Assert.NotEqual(outer.TraceId, a!.TraceId);
            Assert.Equal(default, a.ParentSpanId);
            throw new InvalidOperationException("x");
        }, root: true));

        Assert.Same(outer, Activity.Current);
        var root = Assert.Single(p.Spans.Ended(), s => s.DisplayName == "iteration");
        AssertRecord(Assert.Single(p.Logs.Records()), root, "System.InvalidOperationException", "x");
    }

    [Fact]
    public async Task Async_Root_Starts_A_New_Trace()
    {
        using var p = Build();
        using var outer = p.Source.StartActivity("outer")!;
        var traceId = await p.Source.WithSpanAsync("job", a => Task.FromResult(a!.TraceId), root: true);
        Assert.NotEqual(outer.TraceId, traceId);
        Assert.Same(outer, Activity.Current);
    }

    [Fact]
    public void Nested_Spans_Each_Get_Error_And_Their_Own_Record()
    {
        using var p = Build();
        var error = new OrderRejected("deep");
        Assert.Throws<OrderRejected>(() => p.Source.WithSpan("a", _ =>
            p.Source.WithSpan("b", _ =>
                p.Source.WithSpan("c", _ => throw error))));

        var spans = p.Spans.Ended().Where(s => s.Source.Name == Service).ToDictionary(s => s.DisplayName);
        var records = p.Logs.Records();
        Assert.Equal(3, records.Count);
        foreach (var name in new[] { "a", "b", "c" })
        {
            AssertMarked(spans[name], typeof(OrderRejected).FullName!);
            Assert.Single(records, r => r.Attr("span_id") == spans[name].SpanId.ToHexString());
        }
    }

    [Fact]
    public async Task Nested_Async_Spans_Each_Get_Their_Own_Record()
    {
        using var p = Build();
        await Assert.ThrowsAsync<OrderRejected>(() => p.Source.WithSpanAsync("outer", _ =>
            p.Source.WithSpanAsync("inner", async _ =>
            {
                await Task.Yield();
                throw new OrderRejected("x");
            })));

        var ids = p.Spans.Ended().Where(s => s.Source.Name == Service).Select(s => (string?)s.SpanId.ToHexString()).OrderBy(x => x).ToList();
        Assert.Equal(ids, p.Logs.Records().Select(r => r.Attr("span_id")).OrderBy(x => x).ToList());
    }

    [Fact]
    public void The_Data_Override_Wins_And_Other_Data_Entries_Are_Ignored()
    {
        using var p = Build();
        var overridden = new InvalidOperationException("x");
        overridden.Data[Failures.ErrorTypeKey] = "OrderRejectedError";
        overridden.Data["errorType"] = "ignored";
        Assert.Throws<InvalidOperationException>(() => p.Source.WithSpan("o", _ => throw overridden));
        AssertMarked(Assert.Single(p.Spans.Ended(), s => s.DisplayName == "o"), "OrderRejectedError");
        Assert.Equal("OrderRejectedError", Assert.Single(p.Logs.Records()).Attr("exception.type"));

        foreach (var value in new object?[] { "", 42, null })
        {
            var e = new InvalidOperationException();
            e.Data[Failures.ErrorTypeKey] = value;
            Assert.Equal("System.InvalidOperationException", Failures.ErrorTypeOf(e));
        }

        var plain = new InvalidOperationException();
        plain.Data["error_type"] = "ignored";
        Assert.Equal("System.InvalidOperationException", Failures.ErrorTypeOf(plain));
    }

    [Fact]
    public void A_Throwing_Data_Falls_Back_To_The_Type_Name()
    {
        Assert.Equal(typeof(ThrowingData).FullName, Failures.ErrorTypeOf(new ThrowingData()));
        Assert.False(Failures.IsCancellation(new ThrowingData()));
    }

    private sealed class ThrowingData : Exception
    {
        public override IDictionary Data => throw new NotSupportedException("no data");

        public override string Message => throw new NotSupportedException("no message");
    }

    [Fact]
    public void An_Exception_Whose_Members_Throw_Still_Marks_And_Records()
    {
        using var p = Build();
        Assert.Throws<ThrowingData>(() => p.Source.WithSpan("t", _ => throw new ThrowingData()));
        AssertMarked(Assert.Single(p.Spans.Ended(), s => s.DisplayName == "t"), typeof(ThrowingData).FullName!);
        var record = Assert.Single(p.Logs.Records());
        Assert.Equal(string.Empty, record.Message);
    }

    [Fact]
    public async Task Cancellation_Leaves_The_Span_Unset_With_No_Record()
    {
        using var p = Build();
        Assert.Throws<OperationCanceledException>(() => p.Source.WithSpan("c1", _ => throw new OperationCanceledException()));
        await Assert.ThrowsAsync<TaskCanceledException>(() => p.Source.WithSpanAsync("c2", _ => Task.FromCanceled(new CancellationToken(true))));
        Assert.Throws<AggregateException>(() => p.Source.WithSpan("c3", _ =>
            throw new AggregateException(new OperationCanceledException(), new AggregateException(new TaskCanceledException()))));
        Assert.Throws<RpcException>(() => p.Source.WithSpan("c4", _ => throw new RpcException(new RpcStatus(RpcStatusCode.Cancelled, "gone"))));

        foreach (var name in new[] { "c1", "c2", "c3", "c4" })
        {
            var span = Assert.Single(p.Spans.Ended(), s => s.DisplayName == name);
            Assert.Equal(ActivityStatusCode.Unset, span.Status);
            Assert.Null(span.GetTagItem("error.type"));
        }

        Assert.Empty(p.Logs.Records());
    }

    [Fact]
    public void Timeouts_Mixed_Groups_Wrapped_Cancellations_And_Other_Grpc_Codes_Are_Failures()
    {
        using var p = Build();
        var cases = new (string Name, Exception Error, string Type)[]
        {
            ("http-timeout", new TaskCanceledException("timeout", new TimeoutException("elapsed")), "System.TimeoutException"),
            ("timeout", new TimeoutException("t"), "System.TimeoutException"),
            ("mixed", new AggregateException(new OperationCanceledException(), new InvalidOperationException()), "System.AggregateException"),
            ("empty-group", new AggregateException(), "System.AggregateException"),
            ("wrapped", new InvalidOperationException("w", new OperationCanceledException()), "System.InvalidOperationException"),
            ("grpc-internal", new RpcException(new RpcStatus(RpcStatusCode.Internal, "i")), "Grpc.Core.RpcException"),
        };
        foreach (var (name, error, type) in cases)
        {
            var thrown = Record.Exception(() => p.Source.WithSpan(name, _ => throw error));
            Assert.Same(error, thrown);
            AssertMarked(Assert.Single(p.Spans.Ended(), s => s.DisplayName == name), type);
        }

        Assert.Equal(cases.Length, p.Logs.Records().Count);
    }

    [Fact]
    public void A_Deep_Group_Is_Bounded_And_Is_A_Failure()
    {
        Exception e = new OperationCanceledException();
        for (var i = 0; i < 300; i++)
        {
            e = new AggregateException(e);
        }

        Assert.False(Failures.IsCancellation(e));
        Assert.True(Failures.IsCancellation(new AggregateException(new AggregateException(new OperationCanceledException()))));
    }

    [Fact]
    public void A_Sync_Span_Returning_A_Task_Warns_Once_Per_Name()
    {
        using var p = Build();
        var t1 = p.Source.WithSpan("fire-and-forget", _ => Task.CompletedTask);
        p.Source.WithSpan("fire-and-forget", _ => ValueTask.CompletedTask);
        p.Source.WithSpan("other-name", _ => new ValueTask<int>(1));
        Assert.True(t1.IsCompleted);
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("WithSpan returned a task", StringComparison.Ordinal) && l.Contains("fire-and-forget", StringComparison.Ordinal));
        Assert.Single(p.Diagnostics.Lines, l => l.Contains("other-name", StringComparison.Ordinal));
        Assert.True(ActivitySourceExtensions.IsAwaitable(typeof(Task<int>)));
        Assert.False(ActivitySourceExtensions.IsAwaitable(typeof(int)));
    }

    [Fact]
    public async Task Work_Returning_A_Null_Task_Fails_Fast_And_Is_Not_Marked()
    {
        using var p = Build();
        var e1 = await Assert.ThrowsAsync<InvalidOperationException>(() => p.Source.WithSpanAsync("null-task", _ => null!));
        Assert.Contains("null task", e1.Message);
        await Assert.ThrowsAsync<InvalidOperationException>(() => p.Source.WithSpanAsync<int>("null-task-value", _ => null!));
        Assert.All(p.Spans.Ended().Where(s => s.Source.Name == Service), s => Assert.Equal(ActivityStatusCode.Unset, s.Status));
        Assert.Empty(p.Logs.Records());
    }

    [Fact]
    public void The_Awaitable_Warning_Keys_Are_Bounded()
    {
        var names = new HashSet<string>();
        Assert.Equal("withspan-awaitable:a", ActivitySourceExtensions.AwaitableKey("a", names, 2));
        Assert.Equal("withspan-awaitable:b", ActivitySourceExtensions.AwaitableKey("b", names, 2));
        Assert.Equal("withspan-awaitable:*", ActivitySourceExtensions.AwaitableKey("c", names, 2));
        Assert.Equal("withspan-awaitable:a", ActivitySourceExtensions.AwaitableKey("a", names, 2));
        Assert.Equal(2, names.Count);
    }

    [Fact]
    public void A_Logs_Only_Container_Activates_The_Channel()
    {
        var logs = new RecordProvider();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddLogging(b => b.AddProvider(logs));
        services.AddOtelHelper(o => { TestDiagnostics.Identified(o); o.ServiceName = Service; o.PrometheusMetricsPort = 0; });
        using var provider = services.BuildServiceProvider();
        provider.GetRequiredService<ILoggerFactory>().CreateLogger("x");
        Assert.Same(provider.GetRequiredService<FailureChannel>(), FailureChannel.Current);
        Failures.RecordFailure(new InvalidOperationException("logs only"));
        Assert.Single(logs.Records());
    }

    [Fact]
    public async Task Invalid_Code_Input_Fails_Fast()
    {
        using var source = new ActivitySource("c23-null");
        Assert.Throws<ArgumentNullException>(() => Failures.RecordFailure(null!));
        Assert.Throws<ArgumentNullException>(() => ((ActivitySource)null!).WithSpan("x", _ => { }));
        Assert.Throws<ArgumentNullException>(() => source.WithSpan(null!, _ => { }));
        Assert.Throws<ArgumentNullException>(() => source.WithSpan("x", (Action<Activity?>)null!));
        Assert.Throws<ArgumentNullException>(() => source.WithSpan("x", (Func<Activity?, int>)null!));
        await Assert.ThrowsAsync<ArgumentNullException>(() => source.WithSpanAsync("x", (Func<Activity?, Task>)null!));
        await Assert.ThrowsAsync<ArgumentNullException>(() => source.WithSpanAsync("x", (Func<Activity?, Task<int>>)null!));
    }

    [Fact]
    public void Without_A_Listener_The_Work_Gets_Null_And_The_Record_Is_Still_Written()
    {
        using var p = Build();
        using var unheard = new ActivitySource("c23-not-listened");
        Activity? seen = new Activity("placeholder");
        Assert.Throws<InvalidOperationException>(() => unheard.WithSpan("w", a =>
        {
            seen = a;
            throw new InvalidOperationException("no span");
        }));

        Assert.Null(seen);
        var record = Assert.Single(p.Logs.Records());
        Assert.Equal("no span", record.Message);
        Assert.Null(record.Attr("trace_id"));
    }

    // ── record function ─────────────────────────────────────────────────

    [Fact]
    public void RecordFailure_Marks_The_Current_Span_Without_Stopping_It()
    {
        using var p = Build();
        using (var span = p.Source.StartActivity("handled")!)
        {
            Failures.RecordFailure(new OrderRejected("declined"));
            Assert.False(span.IsStopped);
            AssertMarked(span, typeof(OrderRejected).FullName!);
            var record = Assert.Single(p.Logs.Records());
            AssertRecord(record, span, typeof(OrderRejected).FullName!, "declined");
            Assert.Contains(nameof(RecordFailure_Marks_The_Current_Span_Without_Stopping_It), record.Attr("exception.stacktrace"));
        }
    }

    [Fact]
    public void RecordFailure_Marks_A_Cancellation_It_Is_Given()
    {
        using var p = Build();
        using var span = p.Source.StartActivity("cancelled-but-counted")!;
        Failures.RecordFailure(new OperationCanceledException("stop"));
        AssertMarked(span, "System.OperationCanceledException");
        Assert.Single(p.Logs.Records());
    }

    [Fact]
    public void RecordFailure_On_An_Explicit_Span_That_Is_Not_Current_Names_That_Span()
    {
        using var p = Build();
        var target = p.Source.StartActivity("target")!;
        using (var other = p.Source.StartActivity("other")!)
        {
            Failures.RecordFailure(new InvalidOperationException("x"), target);
            Assert.Equal(ActivityStatusCode.Unset, other.Status);
        }

        target.Stop();
        AssertRecord(Assert.Single(p.Logs.Records()), target, "System.InvalidOperationException", "x");
        AssertMarked(target, "System.InvalidOperationException");
    }

    [Fact]
    public void RecordFailure_On_An_Unsampled_Span_Still_Writes_The_Record_With_Its_Ids()
    {
        using var p = Build();
        var parent = new ActivityContext(ActivityTraceId.CreateRandom(), ActivitySpanId.CreateRandom(), ActivityTraceFlags.None, isRemote: true);
        using var span = p.Source.StartActivity("unsampled", ActivityKind.Server, parent)!;
        Assert.False(span.Recorded);
        Failures.RecordFailure(new InvalidOperationException("quiet"), span);
        var record = Assert.Single(p.Logs.Records());
        Assert.Equal(parent.TraceId.ToHexString(), record.Attr("trace_id"));
        Assert.Equal(span.SpanId.ToHexString(), record.Attr("span_id"));
    }

    [Fact]
    public void Ok_Is_Final_But_Error_Type_And_The_Record_Are_Added()
    {
        using var p = Build();
        using var span = p.Source.StartActivity("ok-first")!;
        span.SetStatus(ActivityStatusCode.Ok);
        Failures.RecordFailure(new InvalidOperationException("late"));
        Assert.Equal(ActivityStatusCode.Ok, span.Status);
        Assert.Equal("System.InvalidOperationException", span.GetTagItem("error.type"));
        Assert.Single(p.Logs.Records());
    }

    [Fact]
    public void RecordFailure_With_No_Activity_Writes_Only_The_Record()
    {
        using var p = Build();
        Activity.Current = null;
        Failures.RecordFailure(new InvalidOperationException("alone"));
        var record = Assert.Single(p.Logs.Records());
        Assert.Null(record.Attr("span_id"));
        Assert.Equal("System.InvalidOperationException", record.Attr("exception.type"));
    }

    [Fact]
    public void A_Thrown_Exception_Keeps_Its_Own_Stack_Without_The_Marking_Stack()
    {
        using var p = Build();
        Exception thrown;
        try
        {
            throw new InvalidOperationException("thrown");
        }
        catch (InvalidOperationException e)
        {
            thrown = e;
        }

        Failures.RecordFailure(thrown);
        var stack = Assert.Single(p.Logs.Records()).Attr("exception.stacktrace")!;
        Assert.Equal(thrown.ToString(), stack);
    }

    // ── channel ─────────────────────────────────────────────────────────

    [Fact]
    public void The_Last_Built_Container_Is_The_Channel_And_A_Disposed_One_Falls_Back()
    {
        using var first = Build();
        var second = Build();
        Assert.Same(second.Provider.GetRequiredService<FailureChannel>(), FailureChannel.Current);
        second.Dispose();
        Assert.Same(first.Provider.GetRequiredService<FailureChannel>(), FailureChannel.Current);
        Failures.RecordFailure(new InvalidOperationException("to first"));
        Assert.Single(first.Logs.Records());
    }

    [Fact]
    public void No_Logger_Drops_The_Record_With_One_Warning_On_The_Fallback_Sink()
    {
        var original = OtelHelperDiagnostics.Fallback;
        var fallback = new TestDiagnostics();
        OtelHelperDiagnostics.Fallback = fallback.Sink;
        try
        {
            using var bare = new ServiceCollection().BuildServiceProvider();
            using var channel = new FailureChannel(bare);
            Failures.WriteRecord(new InvalidOperationException("x"), "t", null, false, null, channel);
            Failures.WriteRecord(new InvalidOperationException("y"), "t", null, false, null, channel);
        }
        finally
        {
            OtelHelperDiagnostics.Fallback = original;
        }

        Assert.Single(fallback.Lines, l => l.Contains("a failure record was dropped", StringComparison.Ordinal));
    }

    [Fact]
    public void A_Throwing_Logger_Is_Reported_Once_And_Never_Reaches_The_Caller()
    {
        var diagnostics = new TestDiagnostics();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(diagnostics.Sink);
        services.AddSingleton<ILoggerFactory>(new ThrowingFactory());
        using var provider = services.BuildServiceProvider();
        using var channel = new FailureChannel(provider);
        Failures.WriteRecord(new InvalidOperationException("x"), "t", null, false, null, channel);
        Failures.WriteRecord(new InvalidOperationException("x"), "t", null, false, null, channel);
        var line = Assert.Single(diagnostics.Lines, l => l.Contains("internal error", StringComparison.Ordinal));
        Assert.Contains("FormatException", line);
        Assert.DoesNotContain("boom-text", diagnostics.Text);
    }

    [Fact]
    public void A_Logger_Factory_That_Fails_Once_Is_Retried()
    {
        var logs = new RecordProvider();
        var services = new ServiceCollection();
        services.AddSingleton<ILoggerFactory>(new FlakyFactory(logs));
        using var provider = services.BuildServiceProvider();
        using var channel = new FailureChannel(provider);
        Assert.Null(channel.Logger);
        Failures.WriteRecord(new InvalidOperationException("second try"), "t", null, false, null, channel);
        Assert.Single(logs.Records());
    }

    private sealed class FlakyFactory : ILoggerFactory
    {
        private readonly RecordProvider _logs;
        private int _calls;

        public FlakyFactory(RecordProvider logs) => _logs = logs;

        public void AddProvider(ILoggerProvider provider)
        {
        }

        public ILogger CreateLogger(string categoryName)
            => ++_calls == 1 ? throw new InvalidOperationException("not yet") : _logs.CreateLogger(categoryName);

        public void Dispose()
        {
        }
    }

    private sealed class ThrowingFactory : ILoggerFactory
    {
        public void AddProvider(ILoggerProvider provider)
        {
        }

        public ILogger CreateLogger(string categoryName) => new ThrowingLogger();

        public void Dispose()
        {
        }

        private sealed class ThrowingLogger : ILogger
        {
            public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;

            public bool IsEnabled(LogLevel logLevel) => true;

            public void Log<TState>(LogLevel logLevel, EventId eventId, TState state, Exception? exception, Func<TState, Exception?, string> formatter)
                => throw new FormatException("boom-text");
        }
    }

    [Fact]
    public void A_Disabled_Error_Level_Writes_Nothing()
    {
        var logs = new RecordProvider();
        var services = new ServiceCollection();
        services.AddLogging(b => b.AddProvider(logs).AddFilter(FailureLog.Category, LogLevel.None));
        using var provider = services.BuildServiceProvider();
        using var channel = new FailureChannel(provider);
        Failures.WriteRecord(new InvalidOperationException("x"), "t", null, false, null, channel);
        Assert.Empty(logs.Records());
    }

    [Fact]
    public void The_Marking_Stack_Starts_Outside_The_Helper()
    {
        var stack = FailureLog.MarkingStack();
        Assert.StartsWith("   at " + typeof(FailureHelperTests).FullName, stack);
        var never = new InvalidOperationException("never thrown");
        Assert.Contains("never thrown", FailureLog.StackTraceOf(never, markingStack: true));
        Assert.Equal(never.ToString(), FailureLog.StackTraceOf(never, markingStack: false));
    }

    [Fact]
    public void The_Otlp_Record_Carries_The_Marked_Span_Context()
    {
        var logs = new OtlpLogs();
        var services = new ServiceCollection();
        services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
        services.AddOtelHelper(o => { TestDiagnostics.Identified(o); o.ServiceName = Service; o.OtelCollectorEndpoint = "http://127.0.0.1:4317"; o.PrometheusMetricsPort = 0; });
        services.ConfigureOpenTelemetryLoggerProvider(b => b.AddProcessor(logs));
        using var provider = services.BuildServiceProvider();
        provider.GetRequiredService<TracerProvider>();
        provider.GetRequiredService<ILoggerFactory>();
        using var source = new ActivitySource(Service);
        var target = source.StartActivity("otlp-target")!;
        Activity.Current = null;
        Failures.RecordFailure(new InvalidOperationException("otlp"), target);
        target.Stop();

        // An unsampled span's record keeps flags 00 (fix round 2026-11-30, observability M3).
        var parent = new ActivityContext(ActivityTraceId.CreateRandom(), ActivitySpanId.CreateRandom(), ActivityTraceFlags.None, isRemote: true);
        var unsampled = source.StartActivity("otlp-unsampled", ActivityKind.Server, parent)!;
        Failures.RecordFailure(new InvalidOperationException("quiet"), unsampled);
        unsampled.Stop();

        var records = logs.Records.Where(r => r.Category == FailureLog.Category).ToList();
        Assert.Equal(2, records.Count);
        var record = records[0];
        Assert.Equal(target.TraceId, record.TraceId);
        Assert.Equal(target.SpanId, record.SpanId);
        Assert.Equal(ActivityTraceFlags.Recorded, record.Flags);
        Assert.DoesNotContain(record.Keys, k => k is "trace_id" or "span_id" or "otelhelper.event_time" or "otelhelper.trace_flags");
        Assert.Equal(parent.TraceId, records[1].TraceId);
        Assert.Equal(ActivityTraceFlags.None, records[1].Flags);
        Assert.DoesNotContain(records[1].Keys, k => k == "otelhelper.trace_flags");
    }

    [Fact]
    public void A_Record_Without_The_Flags_Key_Stays_Sampled()
    {
        var attributes = new List<KeyValuePair<string, object?>>
        {
            new("trace_id", "4bf92f3577b34da6a3ce929d0e0e4736"), new("span_id", "00f067aa0ba902b7"),
        };
        Assert.True(DbExceptionLog.TryReadContext(DbExceptionLog.Category, attributes, out _, out _, out _, out var flags));
        Assert.Equal(ActivityTraceFlags.Recorded, flags);
        attributes.Add(new(DbExceptionLog.TraceFlagsKey, "00"));
        Assert.True(DbExceptionLog.TryReadContext(FailureLog.Category, attributes, out _, out _, out _, out flags));
        Assert.Equal(ActivityTraceFlags.None, flags);
        Assert.True(DbExceptionLog.IsTransportKey(DbExceptionLog.TraceFlagsKey));
    }

    private sealed class OtlpLogs : BaseProcessor<OpenTelemetry.Logs.LogRecord>
    {
        public List<(string? Category, ActivityTraceId TraceId, ActivitySpanId SpanId, ActivityTraceFlags Flags, List<string> Keys)> Records { get; } = new();

        public override void OnEnd(OpenTelemetry.Logs.LogRecord data)
        {
            lock (Records)
            {
                Records.Add((data.CategoryName, data.TraceId, data.SpanId, data.TraceFlags, data.Attributes?.Select(a => a.Key).ToList() ?? new()));
            }
        }
    }

    [Fact]
    public void The_Stdout_Fallback_Line_Carries_The_Ids()
    {
        Environment.SetEnvironmentVariable("OTEL_TRACES_EXPORTER", "console");
        var original = Console.Out;
        var captured = new StringWriter();
        Console.SetOut(TextWriter.Synchronized(captured));
        Activity span;
        try
        {
            var services = new ServiceCollection();
            services.AddSingleton<IOtelHelperDiagnostics>(new TestDiagnostics().Sink);
            services.AddOtelHelper(o => { TestDiagnostics.Identified(o); o.ServiceName = Service; o.PrometheusMetricsPort = 0; });
            using var provider = services.BuildServiceProvider();
            provider.GetRequiredService<ILoggerFactory>();
            provider.GetRequiredService<TracerProvider>();
            using var source = new ActivitySource(Service);
            span = source.StartActivity("stdout-target")!;
            Activity.Current = null;
            Failures.RecordFailure(new InvalidOperationException("stdout detail"), span);
            span.Stop();
        }
        finally
        {
            Console.SetOut(original);
        }

        var line = Assert.Single(captured.ToString().Split('\n'), l => l.Contains(FailureLog.Category, StringComparison.Ordinal));
        Assert.Contains("\"level\":\"ERROR\"", line);
        Assert.Contains("\"msg\":\"stdout detail\"", line);
        Assert.Contains($"\"trace_id\":\"{span.TraceId.ToHexString()}\"", line);
        Assert.Contains($"\"span_id\":\"{span.SpanId.ToHexString()}\"", line);
        Assert.Contains("\"exception.type\":\"System.InvalidOperationException\"", line);
    }
}
