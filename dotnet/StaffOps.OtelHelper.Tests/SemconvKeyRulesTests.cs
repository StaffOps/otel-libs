using System.Diagnostics;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// Semantic conventions v1.45 key rules of the sanitizing processor (specs/semconv-v1.45 SV2 to SV4,
/// task SM6) on hand-built activities; the instrumentations themselves are driven in
/// <see cref="HttpGrpcInstrumentationTests"/>, <see cref="AwsTests"/>, <see cref="SqlDriverIntegrationTests"/>
/// and the parity cases.
/// </summary>
public sealed class SemconvKeyRulesTests
{
    private static Activity Ended(string source, string operation, ActivityKind kind, params (string Key, object? Value)[] tags)
        => EndedAt(null, source, operation, kind, tags);

    private static Activity EndedAt(string? version, string source, string operation, ActivityKind kind, params (string Key, object? Value)[] tags)
    {
        using var activitySource = new ActivitySource(source, version);
        using var listener = new ActivityListener
        {
            ShouldListenTo = s => s == activitySource,
            Sample = (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.AllDataAndRecorded,
        };
        ActivitySource.AddActivityListener(listener);
        var activity = activitySource.StartActivity(operation, kind)!;
        foreach (var (key, value) in tags)
        {
            activity.SetTag(key, value);
        }

        activity.Stop();
        return activity;
    }

    private static Dictionary<string, object?> Tags(Activity activity) => activity.TagObjects.ToDictionary(t => t.Key, t => t.Value);

    /// <summary>The processor's pass at the span's end, then the exporter's: the second must change nothing.</summary>
    private static Dictionary<string, object?> Processed(Activity activity, string? optIn = null)
    {
        var processor = new SanitizingProcessor(new TestDiagnostics().Sink, optIn);
        processor.OnEnd(activity);
        var first = Tags(activity);
        processor.Sanitize(new OpenTelemetry.Batch<Activity>(new[] { activity }, 1));
        Assert.Equal(first.OrderBy(t => t.Key), Tags(activity).OrderBy(t => t.Key));
        return first;
    }

    // ── OTEL_SEMCONV_STABILITY_OPT_IN ──────────────────────────────────────

    [Theory]
    [InlineData(null, SemconvMode.Default)]
    [InlineData("", SemconvMode.Default)]
    [InlineData("http,database", SemconvMode.Default)]
    [InlineData("rpcx,rpc/dupx,x/rpc", SemconvMode.Default)]
    [InlineData("rpc", SemconvMode.Current)]
    [InlineData(" http ,\tRPC ", SemconvMode.Current)]
    [InlineData("rpc/dup", SemconvMode.Both)]
    [InlineData("rpc,Rpc/Dup", SemconvMode.Both)]
    [InlineData("rpc/dup,rpc", SemconvMode.Both)]
    public void Opt_In_Mode_Of_A_Category(string? value, object expected)
        => Assert.Equal((SemconvMode)expected, SemconvOptIn.Mode(value, "rpc"));

    // ── gRPC (SV2) ─────────────────────────────────────────────────────────

    [Theory]
    [InlineData(HttpExceptionDetail.GrpcClientOperation, ActivityKind.Client)]
    [InlineData(HttpExceptionDetail.ServerOperation, ActivityKind.Server)]
    public void Grpc_Status_Key_Is_Renamed(string operation, ActivityKind kind)
    {
        var tags = Processed(Ended("sm6-grpc", operation, kind, ("rpc.system.name", "grpc"), ("rpc.response.status_code", "NOT_FOUND")));

        Assert.Equal("NOT_FOUND", tags["rpc.status_code"]);
        Assert.DoesNotContain("rpc.response.status_code", tags.Keys);
        Assert.Equal("grpc", tags["rpc.system.name"]);
    }

    [Fact]
    public void Grpc_Status_Key_Already_Current_Wins_Over_The_Old_One()
    {
        var tags = Processed(Ended("sm6-grpc", HttpExceptionDetail.GrpcClientOperation, ActivityKind.Client, ("rpc.status_code", "OK"), ("rpc.response.status_code", "UNKNOWN")));

        Assert.Equal("OK", tags["rpc.status_code"]);
        Assert.DoesNotContain("rpc.response.status_code", tags.Keys);
    }

    [Fact]
    public void Other_Spans_Keep_Their_Rpc_Keys_And_Http_Spans_Get_None()
    {
        var own = Processed(Ended("sm6-app", "app-rpc", ActivityKind.Client, ("rpc.response.status_code", "7"), ("grpc.status_code", "5")));
        Assert.Equal("7", own["rpc.response.status_code"]);
        Assert.DoesNotContain("rpc.status_code", own.Keys);

        var http = Processed(Ended("sm6-http", HttpExceptionDetail.ServerOperation, ActivityKind.Server, ("http.response.status_code", 200)));
        Assert.Equal(new[] { "http.response.status_code" }, http.Keys);
    }

    /// <summary>grpc-dotnet's endpoints for unknown methods and services write no gRPC tag: the route names them. Status and error.type as for an UNIMPLEMENTED of a handler in that mode.</summary>
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public void Unimplemented_Route_Gives_The_Status(bool rpcSpans)
    {
        var processor = new SanitizingProcessor(new TestDiagnostics().Sink) { GrpcServerSpans = rpcSpans };
        var span = Ended("sm6-grpc", HttpExceptionDetail.ServerOperation, ActivityKind.Server,
            ("http.route", "p.Echo/{unimplementedMethod:grpcunimplemented}"), ("http.request.method", "POST"), ("http.response.status_code", 200));
        processor.OnEnd(span);
        processor.Sanitize(BatchOf(span));
        Assert.Equal("UNIMPLEMENTED", span.GetTagItem("rpc.status_code"));
        Assert.Equal("grpc", span.GetTagItem("rpc.system.name"));
        Assert.Equal(rpcSpans ? "UNIMPLEMENTED" : null, span.GetTagItem("error.type"));
        Assert.Equal(rpcSpans ? ActivityStatusCode.Error : ActivityStatusCode.Unset, span.Status);

        var other = Ended("sm6-grpc", HttpExceptionDetail.ServerOperation, ActivityKind.Server, ("http.route", "/orders/{id:int}"));
        processor.OnEnd(other);
        Assert.Equal(new[] { "http.route" }, Tags(other).Keys);
    }

    [Theory]
    [InlineData("0", "OK")]
    [InlineData("5", "NOT_FOUND")]
    [InlineData(16, "UNAUTHENTICATED")]
    [InlineData(13L, "INTERNAL")]
    [InlineData("17", "17")]
    [InlineData("-1", null)]
    [InlineData("NOT_FOUND", null)]
    [InlineData(1.5, null)]
    [InlineData(null, null)]
    public void Grpc_Code_Name(object? code, string? expected) => Assert.Equal(expected, GrpcSpanRules.NameOf(code));

    // ── MySqlConnector error (Q6) ──────────────────────────────────────────

    [Theory]
    [InlineData(1146, "1146", "1146")]     // 2.6, legacy conventions
    [InlineData("1062", "1062", "1062")]   // 2.6 stable conventions, 3.0
    [InlineData(-1, "timeout", null)]      // CommandTimeoutExpired
    [InlineData("-1", "timeout", null)]
    [InlineData(-4, "MySqlConnector.MySqlException", null)]
    [InlineData(0, "MySqlConnector.MySqlException", null)]
    [InlineData(1042, "_OTHER", null)]     // UnableToConnectToHost: no server answered (contract D16 value table)
    [InlineData("1042", "_OTHER", null)]
    [InlineData(1999, "1999", "1999")]
    [InlineData(2000, "_OTHER", null)]     // the client range
    [InlineData("2013", "_OTHER", null)]
    [InlineData(2999, "_OTHER", null)]
    [InlineData(3000, "3000", "3000")]
    [InlineData(65535, "65535", "65535")]
    [InlineData(65536, "_OTHER", null)]
    public void MySql_Error_Number_Is_The_Error_Type(object code, string errorType, string? status)
    {
        Assert.Equal((errorType, status), DbSpanRules.MySqlError(code));

        var tags = Processed(Ended(DbSpanRules.MySqlConnectorSource, "Execute", ActivityKind.Client,
            ("error.type", "MySqlConnector.MySqlException"), ("db.response.status_code", code)));
        Assert.Equal(errorType, tags["error.type"]);
        Assert.Equal(status, tags.GetValueOrDefault("db.response.status_code"));
    }

    [Fact]
    public void MySql_Error_Without_A_Number_And_Other_Drivers_Are_Left_Alone()
    {
        Assert.Null(DbSpanRules.MySqlError("22P02"));
        var network = Processed(Ended(DbSpanRules.MySqlConnectorSource, "Open", ActivityKind.Client, ("error.type", "System.Net.Sockets.SocketException")));
        Assert.Equal("System.Net.Sockets.SocketException", network["error.type"]);
        var npgsql = Processed(Ended(DbSpanRules.NpgsqlSource, "x", ActivityKind.Client, ("error.type", "57014"), ("db.response.status_code", "57014")));
        Assert.Equal("57014", npgsql["error.type"]);
    }

    private static (SanitizingProcessor Processor, FailureHelperTests.RecordProvider Records) Logging()
    {
        var records = new FailureHelperTests.RecordProvider();
        var logger = records.CreateLogger(StaffOps.OtelHelper.Logging.FailureLog.Category);
        return (new SanitizingProcessor(new TestDiagnostics().Sink) { ExceptionLogger = () => logger }, records);
    }

    private static OpenTelemetry.Batch<Activity> BatchOf(Activity activity) => new(new[] { activity }, 1);

    /// <summary>MySqlConnector 3.0, and 2.6 with the stable conventions: the description is the only detail, so it becomes the ADR-014 record, once over every pass.</summary>
    [Theory]
    [InlineData("1146", "NoSuchTable", "MySqlConnector.MySqlException")]
    [InlineData("timeout", "The Command Timeout expired", "MySqlConnector.MySqlException")]
    [InlineData("_OTHER", "x", "MySqlConnector.MySqlException")]
    [InlineData(null, "x", "MySqlConnector.MySqlException")]
    [InlineData("System.NotSupportedException", "Value: 1.2.3.4", "System.NotSupportedException")]
    [InlineData("PlainException", "x", "PlainException")]
    [InlineData("-1", "CommandTimeoutExpired", "MySqlConnector.MySqlException")] // 2.6 with the stable conventions
    [InlineData("-4", "ProvidePasswordCallbackFailed", "MySqlConnector.MySqlException")]
    [InlineData("0", "None", "MySqlConnector.MySqlException")]
    public void MySql_Description_Without_An_Event_Becomes_One_Record(string? errorType, string description, string exceptionType)
    {
        var (processor, records) = Logging();
        var span = Ended(DbSpanRules.MySqlConnectorSource, "Execute", ActivityKind.Client, ("error.type", errorType));
        processor.OnEnd(span); // 2.6 sets the status after the stop
        Assert.Empty(records.Records());
        span.SetStatus(ActivityStatusCode.Error, description);
        processor.Sanitize(BatchOf(span));
        processor.Sanitize(BatchOf(span));

        var record = Assert.Single(records.Records());
        Assert.Equal(description, record.Attr("exception.message"));
        Assert.Equal(exceptionType, record.Attr("exception.type"));
        Assert.Equal(span.SpanId.ToHexString(), record.Attr("span_id"));
        Assert.False(record.Attributes.ContainsKey("exception.stacktrace"));
        Assert.Null(span.StatusDescription);
    }

    /// <summary>MySqlConnector 2.6, legacy conventions (<c>thread.id</c>): the event follows the description, so a pass between the two must not write a record of its own.</summary>
    [Fact]
    public void MySql_Description_With_A_Late_Event_Gives_The_Events_Record_Only()
    {
        var (processor, records) = Logging();
        var span = EndedAt("2.6.2.0", DbSpanRules.MySqlConnectorSource, "Execute", ActivityKind.Client, ("thread.id", "4"), ("db.system", "mysql"));
        processor.OnEnd(span);
        span.SetStatus(ActivityStatusCode.Error, "DuplicateKeyEntry");
        processor.Sanitize(BatchOf(span));
        Assert.Empty(records.Records());
        span.AddEvent(new ActivityEvent("exception", tags: new ActivityTagsCollection { { "exception.type", "T" }, { "exception.message", "Duplicate entry 'x'" }, { "exception.stacktrace", "at" } }));
        processor.Sanitize(BatchOf(span));
        processor.Sanitize(BatchOf(span));
        Assert.Equal("Duplicate entry 'x'", Assert.Single(records.Records()).Attr("exception.message"));

        // Both there at once: the event's record only.
        var (both, bothRecords) = Logging();
        var second = Ended(DbSpanRules.MySqlConnectorSource, "Execute", ActivityKind.Client);
        second.SetStatus(ActivityStatusCode.Error, "NoSuchTable");
        second.AddEvent(new ActivityEvent("exception", tags: new ActivityTagsCollection { { "exception.message", "from the event" } }));
        both.OnEnd(second);
        Assert.Equal("from the event", Assert.Single(bothRecords.Records()).Attr("exception.message"));

        // And an event after the description's record adds none.
        var (late, lateRecords) = Logging();
        var third = Ended(DbSpanRules.MySqlConnectorSource, "Execute", ActivityKind.Client);
        third.SetStatus(ActivityStatusCode.Error, "NoSuchTable");
        late.OnEnd(third);
        third.AddEvent(new ActivityEvent("exception", tags: new ActivityTagsCollection { { "exception.message", "again" } }));
        late.Sanitize(BatchOf(third));
        Assert.Equal("NoSuchTable", Assert.Single(lateRecords.Records()).Attr("exception.message"));
        Assert.Empty(third.Events.Single().Tags);
    }

    /// <summary>An application's <c>thread.id</c> does not cost the record; an unknown driver version writes it too, and a late event adds no second one.</summary>
    [Theory]
    [InlineData("3.0.0.0", 4)]
    [InlineData("3.0.0.0", "4")]
    [InlineData("2.6.2.0", 4)]
    [InlineData("", "4")]
    [InlineData(null, "4")]
    [InlineData("not-a-version", "4")]
    public void A_Thread_Id_Of_The_Application_Does_Not_Suppress_The_Record(string? version, object threadId)
    {
        var (processor, records) = Logging();
        var span = EndedAt(version, DbSpanRules.MySqlConnectorSource, "Execute", ActivityKind.Client, ("thread.id", threadId));
        span.SetStatus(ActivityStatusCode.Error, "NoSuchTable");
        processor.OnEnd(span);
        span.AddEvent(new ActivityEvent("exception", tags: new ActivityTagsCollection { { "exception.message", "late" } }));
        processor.Sanitize(BatchOf(span));
        Assert.Equal("NoSuchTable", Assert.Single(records.Records()).Attr("exception.message"));
    }

    /// <summary>The existing rules hold: no record for a span only the duration listener asked for, nor for another driver's description.</summary>
    [Fact]
    public void Description_Records_Follow_The_Existing_Span_Rules()
    {
        var (processor, records) = Logging();
        var forced = Ended(DbSpanRules.MySqlConnectorSource, "Execute", ActivityKind.Client);
        forced.SetCustomProperty(StaffOps.OtelHelper.Metrics.DbOperationDuration.ForcedProperty, true);
        forced.SetStatus(ActivityStatusCode.Error, "Value: 1.2.3.4");
        processor.OnEnd(forced);
        Assert.Null(forced.StatusDescription);
        var npgsql = Ended(DbSpanRules.NpgsqlSource, "x", ActivityKind.Client);
        npgsql.SetStatus(ActivityStatusCode.Error, "57014");
        processor.OnEnd(npgsql);
        Assert.Empty(records.Records());
    }

    // ── AWS (SV3, A30) ─────────────────────────────────────────────────────

    private static readonly (string, object?)[] Rpc = { ("rpc.system", "aws-api"), ("rpc.service", "SQS"), ("rpc.method", "SendMessage") };

    [Theory]
    [InlineData(null, "aws_sqs")]
    [InlineData("messaging/dup", "aws_sqs")]
    [InlineData("messaging,messaging/dup", "aws_sqs")]
    [InlineData("messaging", null)]
    public void Sqs_Messaging_System_Keys(string? optIn, string? legacy)
    {
        // Whatever the instrumentation version or option wrote: nothing, the old key in either spelling, the new one.
        foreach (var written in new (string, object?)[] { ("x", "y"), ("messaging.system", "aws_sqs"), ("messaging.system", "aws.sqs"), ("messaging.system.name", "aws.sqs") })
        {
            var tags = Processed(Ended("AWSSDK.SQS", "SQS.SendMessage", ActivityKind.Producer, Rpc.Append(written).ToArray()), optIn);
            Assert.Equal("aws.sqs", tags["messaging.system.name"]);
            Assert.Equal(legacy, tags.GetValueOrDefault("messaging.system"));
        }

        var sns = Processed(Ended("AWSSDK.SNS", "SNS.Publish", ActivityKind.Producer), optIn);
        Assert.Equal("aws.sns", sns["messaging.system.name"]);
        Assert.Equal(legacy is null ? null : "aws.sns", sns.GetValueOrDefault("messaging.system"));
    }

    [Theory]
    [InlineData("AWSSDK.S3", "S3.PutObject")]
    [InlineData("AWSSDK.SQS", "HttpRequest")] // the SDK's internal span shares the source
    [InlineData("AWSSDK.SNS", "CredentialsRetrieval")]
    [InlineData("other", "SQS.SendMessage")]
    public void Only_Sqs_And_Sns_Calls_Are_Messaging_Spans(string source, string operation)
        => Assert.DoesNotContain(Processed(Ended(source, operation, ActivityKind.Client)).Keys, k => k.StartsWith("messaging.", StringComparison.Ordinal));

    [Theory]
    [InlineData(null, "aws-api", null, "SQS", "SendMessage")]
    [InlineData("http,rpc", null, "aws-api", null, "SQS/SendMessage")]
    [InlineData("http,rpc/dup", "aws-api", "aws-api", "SQS", "SQS/SendMessage")]
    public void Aws_Rpc_Keys_Follow_The_Opt_In(string? optIn, string? system, string? systemName, string? service, string method)
    {
        // V1_45_0 writes rpc.system.name next to the legacy keys; V1_28_0 does not.
        foreach (var both in new[] { true, false })
        {
            var tags = Processed(Ended("AWSSDK.SQS", "SQS.SendMessage", ActivityKind.Producer, both ? Rpc.Append(("rpc.system.name", "aws-api")).ToArray() : Rpc), optIn);
            Assert.Equal(system, tags.GetValueOrDefault("rpc.system"));
            Assert.Equal(systemName, tags.GetValueOrDefault("rpc.system.name"));
            Assert.Equal(service, tags.GetValueOrDefault("rpc.service"));
            Assert.Equal(method, tags["rpc.method"]);
        }
    }

    [Theory]
    [InlineData(null, "dynamodb")]
    [InlineData("database/dup", "dynamodb")]
    [InlineData("database", null)]
    public void DynamoDb_System_Keys(string? optIn, string? legacy)
    {
        foreach (var written in new[] { ("db.system", "dynamodb"), ("db.system.name", "dynamodb"), ("db.system.name", "aws.dynamodb") })
        {
            var tags = Processed(Ended("AWSSDK.DynamoDB", "DynamoDB.GetItem", ActivityKind.Client, written), optIn);
            Assert.Equal("aws.dynamodb", tags["db.system.name"]);
            Assert.Equal(legacy, tags.GetValueOrDefault("db.system"));
        }
    }

    [Fact]
    public void Older_Aws_Keys_Are_Mapped_And_A_Zero_Status_Is_Dropped()
    {
        var tags = Processed(Ended("AWSSDK.SQS", "SQS.SendMessage", ActivityKind.Client,
            ("http.status_code", 404), ("aws.queue_url", "https://sqs.us-east-1.amazonaws.com/123456789012/orders"), ("server.address", "sqs.us-east-1.amazonaws.com")));
        Assert.Equal(404, tags["http.response.status_code"]);
        Assert.Equal("https://sqs.us-east-1.amazonaws.com/123456789012/orders", tags["aws.sqs.queue.url"]);
        Assert.Equal(443, tags["server.port"]);
        Assert.DoesNotContain("http.status_code", tags.Keys);
        Assert.DoesNotContain("aws.queue_url", tags.Keys);

        // No response (a transport error): AWSSDK.Core writes 0, which is no HTTP status.
        var none = Processed(Ended("AWSSDK.S3", "S3.GetObject", ActivityKind.Client, ("http.status_code", 0)));
        Assert.Empty(none);

        // Another host than the queue's, or a value already there, is not completed or replaced.
        var kept = Processed(Ended("AWSSDK.SQS", "SQS.SendMessage", ActivityKind.Client, ("http.status_code", 404), ("http.response.status_code", 500),
            ("aws.queue_url", "https://old/q"), ("aws.sqs.queue.url", "https://new/q"), ("server.address", "proxy")));
        Assert.Equal(500, kept["http.response.status_code"]);
        Assert.Equal("https://new/q", kept["aws.sqs.queue.url"]);
        Assert.DoesNotContain("server.port", kept.Keys);
    }
}
