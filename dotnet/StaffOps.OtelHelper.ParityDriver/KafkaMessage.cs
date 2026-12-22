using System.Diagnostics;
using System.Globalization;
using System.Text;
using System.Text.Json.Nodes;
using Confluent.Kafka;
using Confluent.Kafka.Admin;
using Microsoft.Extensions.DependencyInjection;
using OpenTelemetry;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Kafka;
using LogLevel = Microsoft.Extensions.Logging.LogLevel;

namespace StaffOps.OtelHelper.ParityDriver;

/// <summary>
/// Kind <c>kafka_message</c> (specs/messaging-instrumentation design MQ-D21, task MX11; format, order, fixed ids
/// and scenarios: parity/README.md "Messaging cases"). Step 1 creates the topics with an uninstrumented admin
/// client. Step 2 sets the helper up with the case's env and <c>AddOtelHelperKafka()</c>, then builds the
/// producer with <see cref="OtelHelperProducerBuilder{TKey, TValue}"/>. Step 3 sends inside <c>parity-parent</c>
/// (baggage <c>parity=1</c>) and reads the sent message with a consumer of
/// <see cref="OtelHelperConsumerBuilder{TKey, TValue}"/> (group <c>parity-group</c>) that is <b>assigned</b> the sent
/// partition at the sent offset (no group join, no commit; Python's runner does the same, Go's joins the group),
/// then hands it to <c>ProcessAsync</c>. Readers: spans through a start-order processor on the helper's tracer
/// provider, kept when they end recorded and belong to the package's scope; failure records through an
/// <see cref="Microsoft.Extensions.Logging.ILoggerProvider"/> on the host's logger factory (category
/// <c>StaffOps.OtelHelper.Failure</c>, selected by <c>messaging.system.name</c>), the context from the record's
/// <c>span_id</c> transport attribute; the metrics through an in-memory reader on the installed
/// <c>MeterProvider</c>, collected once at step 4. The <c>dump</c>'s <c>console</c> is the driver's own standard
/// error text during the case (standard output is redirected there), captured by a tee.
/// </summary>
internal static partial class CaseKinds
{
    private const string KfTopic = "parity.messages";
    private const string KfSmall = "parity.small";
    private const string KfGroup = "parity-group";
    private const string KfClientId = "parity-client";
    private const string KfStoredTraceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01";
    private const string KfStoredSpan = "b7ad6b7169203331";
    private const string KfDecoyTraceparent = "00-11111111111111111111111111111111-2222222222222222-01";
    private const string KfExtraTrace = "0af7651916cd43dd8448eb211c8031a0";
    private const string KfMalformedTraceparent = "00-parity-not-a-traceparent-01";
    private const string KfFailureCategory = "StaffOps.OtelHelper.Failure";
    private const int KfWaitMs = 30_000;

    private static readonly string[] KfInstruments =
    {
        "messaging.client.operation.duration", "messaging.client.sent.messages", "messaging.client.consumed.messages", "messaging.process.duration",
    };

    /// <summary>The record attributes that carry the span context (DbExceptionLog transport keys), not record attributes.</summary>
    private static readonly HashSet<string> KfTransportKeys = new(StringComparer.Ordinal)
    {
        "trace_id", "span_id", "otelhelper.event_time", "otelhelper.trace_flags", "{OriginalFormat}",
    };

    /// <summary>The activities of the package's source, in start order.</summary>
    private sealed class KafkaStartOrder : BaseProcessor<Activity>
    {
        private readonly List<Activity> _started = new();

        public override void OnStart(Activity data)
        {
            if (data.Source.Name == OtelKafkaExtensions.ScopeName)
            {
                lock (_started)
                {
                    _started.Add(data);
                }
            }
        }

        public Activity[] Started()
        {
            lock (_started)
            {
                return _started.ToArray();
            }
        }
    }

    private sealed record KafkaLogRecord(LogLevel Level, string Body, List<KeyValuePair<string, object?>> Attributes);

    /// <summary>The failure records of Kafka spans, in emit order.</summary>
    private sealed class KafkaRecordCapture : Microsoft.Extensions.Logging.ILoggerProvider
    {
        private readonly List<KafkaLogRecord> _records = new();

        public Microsoft.Extensions.Logging.ILogger CreateLogger(string categoryName) => new Logger(this, categoryName);

        public void Dispose()
        {
        }

        public KafkaLogRecord[] Records()
        {
            lock (_records)
            {
                return _records.ToArray();
            }
        }

        private void Add(KafkaLogRecord record)
        {
            lock (_records)
            {
                _records.Add(record);
            }
        }

        private sealed class Logger : Microsoft.Extensions.Logging.ILogger
        {
            private readonly KafkaRecordCapture _owner;
            private readonly string _category;

            public Logger(KafkaRecordCapture owner, string category)
            {
                _owner = owner;
                _category = category;
            }

            public IDisposable? BeginScope<TState>(TState state)
                where TState : notnull => null;

            public bool IsEnabled(LogLevel logLevel) => logLevel != LogLevel.None && _category == KfFailureCategory;

            public void Log<TState>(LogLevel logLevel, Microsoft.Extensions.Logging.EventId eventId, TState state, Exception? exception,
                Func<TState, Exception?, string> formatter)
            {
                if (!IsEnabled(logLevel))
                {
                    return;
                }

                var attributes = state is IEnumerable<KeyValuePair<string, object?>> pairs ? pairs.ToList() : new List<KeyValuePair<string, object?>>();
                if (attributes.Any(kv => kv.Key == "messaging.system.name" && kv.Value as string == "kafka"))
                {
                    _owner.Add(new KafkaLogRecord(logLevel, formatter(state, exception), attributes));
                }
            }
        }
    }

    private sealed record KafkaPoint(KeyValuePair<string, object?>[] Tags, double Count, ActivitySpanId? Exemplar);

    private sealed record KafkaInstrument(string Scope, string SchemaUrl, string? Unit, List<KafkaPoint> Points);

    /// <summary>The instruments of the package's meter at the one collection.</summary>
    private sealed class KafkaMetricCapture : BaseExporter<Metric>
    {
        public Dictionary<string, KafkaInstrument> Instruments { get; } = new(StringComparer.Ordinal);

        public override ExportResult Export(in OpenTelemetry.Batch<Metric> batch)
        {
            foreach (var metric in batch)
            {
                if (metric.MeterName != OtelKafkaExtensions.ScopeName)
                {
                    continue;
                }

                var points = new List<KafkaPoint>();
                foreach (ref readonly var point in metric.GetMetricPoints())
                {
                    var tags = new List<KeyValuePair<string, object?>>();
                    foreach (var tag in point.Tags)
                    {
                        tags.Add(tag);
                    }

                    ActivitySpanId? exemplar = null;
                    if (point.TryGetExemplars(out var exemplars))
                    {
                        foreach (ref readonly var e in exemplars)
                        {
                            exemplar = e.SpanId;
                            break;
                        }
                    }

                    double count = metric.MetricType switch
                    {
                        MetricType.Histogram => point.GetHistogramCount(),
                        MetricType.LongSum or MetricType.LongSumNonMonotonic => point.GetSumLong(),
                        MetricType.DoubleSum or MetricType.DoubleSumNonMonotonic => point.GetSumDouble(),
                        _ => 0,
                    };
                    points.Add(new KafkaPoint(tags.ToArray(), count, exemplar));
                }

                Instruments[metric.Name] = new KafkaInstrument(metric.MeterName, metric.MeterSchemaUrl, metric.Unit, points);
            }

            return ExportResult.Success;
        }
    }

    /// <summary>Standard error during a case, kept for the dump's <c>console</c>, and still written through.</summary>
    private sealed class KafkaTee : TextWriter
    {
        private readonly TextWriter _inner;
        private readonly StringBuilder _text = new();

        public KafkaTee(TextWriter inner) => _inner = inner;

        public override Encoding Encoding => _inner.Encoding;

        public string Text
        {
            get
            {
                lock (_text)
                {
                    return _text.ToString();
                }
            }
        }

        public override void Write(char value)
        {
            lock (_text)
            {
                _text.Append(value);
            }

            _inner.Write(value);
        }

        public override void Write(string? value)
        {
            lock (_text)
            {
                _text.Append(value);
            }

            _inner.Write(value);
        }

        public override void WriteLine(string? value)
        {
            lock (_text)
            {
                _text.Append(value).Append('\n');
            }

            _inner.WriteLine(value);
        }

        public override void Flush() => _inner.Flush();
    }

    /// <summary>What step 3 saw.</summary>
    private sealed class KafkaScenario
    {
        public required JsonObject Input { get; init; }

        public required string Bootstrap { get; init; }

        public required KafkaOptions Options { get; init; }

        public required IProducer<string?, byte[]> Producer { get; init; }

        public Activity? Parent { get; set; }

        public Activity? Consumer { get; set; }

        public List<string>? Headers { get; set; }

        public string? HandlerBaggage { get; set; }
    }

    private static async Task<JsonObject> KafkaMessageAsync(JsonObject c)
    {
        var bootstrap = Environment.GetEnvironmentVariable("PARITY_KAFKA_BOOTSTRAP");
        if (string.IsNullOrEmpty(bootstrap))
        {
            throw new AdapterException("kafka_message: PARITY_KAFKA_BOOTSTRAP is not set (the harness spawns the case only with it)");
        }

        if (c["code"] is JsonObject code && code.Count > 0)
        {
            throw new AdapterException("kafka_message: unsupported code key(s) " + string.Join(", ", code.Select(kv => kv.Key).Order(StringComparer.Ordinal)));
        }

        var input = c["input"] as JsonObject ?? new JsonObject();
        var originalError = Console.Error;
        var tee = new KafkaTee(originalError);
        Console.SetError(tee);
        try
        {
            return await KafkaCaseAsync(c, input, bootstrap, tee);
        }
        finally
        {
            Console.SetError(originalError);
        }
    }

    private static async Task<JsonObject> KafkaCaseAsync(JsonObject c, JsonObject input, string bootstrap, KafkaTee tee)
    {
        // (1) The topics, with an admin client the helper does not instrument.
        try
        {
            await KafkaCreateTopicsAsync(bootstrap);
        }
        catch (Exception ex)
        {
            return new JsonObject { ["adapter_error"] = $"kafka topics: {ex.GetType().Name}: {ex.Message}" };
        }

        // (2) The helper with the case's env, the package, the producer.
        var snap = new JsonObject();
        var spans = new KafkaStartOrder();
        var records = new KafkaRecordCapture();
        var metrics = new KafkaMetricCapture();
        var reader = new BaseExportingMetricReader(metrics);
        var run = await SetupAsync(c, snap,
            configureMeters: b => b.AddReader(reader),
            configureServices: services =>
            {
                services.AddOtelHelperKafka();
                services.AddSingleton<Microsoft.Extensions.Logging.ILoggerProvider>(records);
                services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(spans));
            });
        if (run is null)
        {
            return snap;
        }

        var options = new KafkaOptions { RecordMessageKey = input["key_option"] is JsonValue key && key.GetValue<bool>() };
        if ((string?)input["template"] is { Length: > 0 } template)
        {
            options.DestinationTemplate = _ => template;
        }

        IProducer<string?, byte[]> producer;
        try
        {
            var noAck = input["no_ack"] is JsonValue ack && ack.GetValue<bool>();
            producer = new OtelHelperProducerBuilder<string?, byte[]>(KafkaProducerConfig(bootstrap, noAck), options).Build();
        }
        catch (Exception ex)
        {
            snap["error"] = DescribeSetupFailure(ex);
            await ShutdownAsync(run);
            return snap;
        }

        // (3) The scenario.
        var scenario = new KafkaScenario { Input = input, Bootstrap = bootstrap, Options = options, Producer = producer };
        string problem;
        var previous = Activity.Current;
        var previousBaggage = Baggage.Current;
        try
        {
            problem = await KafkaRunAsync(scenario);
        }
        catch (Exception ex)
        {
            problem = $"scenario {(string?)input["scenario"]}: {ex.GetType().Name}: {ex.Message}";
        }
        finally
        {
            scenario.Parent?.Stop();
            scenario.Consumer?.Stop();
            Activity.Current = previous;
            Baggage.Current = previousBaggage;
        }

        // (4) The snapshot from what the helper's providers recorded.
        if (problem.Length == 0 && !reader.Collect())
        {
            problem = "meter reader: MetricReader.Collect() returned false";
        }

        if (problem.Length == 0)
        {
            foreach (var (k, v) in KafkaSnapshot(scenario, spans, records.Records(), metrics, tee.Text))
            {
                snap[k] = v?.DeepClone();
            }
        }

        producer.Dispose();
        await ShutdownAsync(run);
        return problem.Length == 0 ? snap : new JsonObject { ["adapter_error"] = problem };
    }

    /// <summary>The producer configuration; <paramref name="noAck"/> gives <c>acks=0</c> (MX14, <c>no_ack</c>).</summary>
    private static Dictionary<string, string> KafkaProducerConfig(string bootstrap, bool noAck = false) => new(StringComparer.Ordinal)
    {
        ["bootstrap.servers"] = bootstrap,
        ["client.id"] = KfClientId,
        ["acks"] = noAck ? "0" : "all",
        ["compression.type"] = "none",
    };

    /// <summary>Creates <c>parity.messages</c> and <c>parity.small</c> (<c>max.message.bytes=1024</c>), one partition each, when missing.</summary>
    private static async Task KafkaCreateTopicsAsync(string bootstrap)
    {
        using var admin = new AdminClientBuilder(new Dictionary<string, string> { ["bootstrap.servers"] = bootstrap }).Build();
        try
        {
            await admin.CreateTopicsAsync(new[]
            {
                new TopicSpecification { Name = KfTopic, NumPartitions = 1, ReplicationFactor = 1 },
                new TopicSpecification
                {
                    Name = KfSmall, NumPartitions = 1, ReplicationFactor = 1,
                    Configs = new Dictionary<string, string> { ["max.message.bytes"] = "1024" },
                },
            });
        }
        catch (CreateTopicsException ex) when (ex.Results.All(r => r.Error.Code is ErrorCode.NoError or ErrorCode.TopicAlreadyExists))
        {
            // Created by an earlier case.
        }
    }

    /// <summary>A message of the case: the header <c>x-parity-app</c>, the sentinels, the decoy traceparent, the key.</summary>
    private static Message<string?, byte[]> KafkaMessage(KafkaScenario s, byte[]? value)
    {
        var headers = new Headers { { "x-parity-app", Encoding.UTF8.GetBytes("1") } };
        if (s.Input["sentinels"] is JsonValue sentinels && sentinels.GetValue<bool>())
        {
            headers.Add("x-parity-secret", Encoding.UTF8.GetBytes("parity-secret-header"));
        }

        if (s.Input["preset_traceparent"] is JsonValue preset && preset.GetValue<bool>())
        {
            headers.Add("traceparent", Encoding.UTF8.GetBytes(KfDecoyTraceparent));
        }

        // A null value is a tombstone (MX14, tombstone): Confluent.Kafka sends it as a null record value.
        return new Message<string?, byte[]> { Key = (string?)s.Input["message_key"], Value = value!, Headers = headers };
    }

    private static byte[]? KafkaPayload(KafkaScenario s)
    {
        if (s.Input["tombstone"] is JsonValue tombstone && tombstone.GetValue<bool>())
        {
            return null;
        }

        return Encoding.UTF8.GetBytes(s.Input["sentinels"] is JsonValue v && v.GetValue<bool>() ? "parity-secret-payload" : "parity-message");
    }

    /// <summary>2 KiB of random (incompressible) bytes.</summary>
    private static byte[] KafkaOversize()
    {
        var bytes = new byte[2048];
        Random.Shared.NextBytes(bytes);
        return bytes;
    }

    private static IReadOnlyDictionary<string, string> KafkaStoredMap(JsonObject input) => (string?)input["stored_context"] switch
    {
        "missing_traceparent" => new Dictionary<string, string> { ["baggage"] = "parity=stored" },
        "malformed_traceparent" => new Dictionary<string, string> { ["traceparent"] = KfMalformedTraceparent },
        _ => new Dictionary<string, string> { ["traceparent"] = KfStoredTraceparent, ["baggage"] = "parity=stored" },
    };

    /// <summary>The <c>extra_links</c> valid links, then one invalid link (which must be dropped).</summary>
    private static List<ActivityLink> KafkaExtraLinks(JsonObject input)
    {
        var links = new List<ActivityLink>();
        var n = input["extra_links"] is JsonValue v ? v.GetValue<int>() : 0;
        if (n <= 0)
        {
            return links;
        }

        var trace = ActivityTraceId.CreateFromString(KfExtraTrace);
        for (var i = 0; i < n; i++)
        {
            var span = ActivitySpanId.CreateFromString("e" + (i + 1).ToString("x15", CultureInfo.InvariantCulture));
            links.Add(new ActivityLink(new ActivityContext(trace, span, ActivityTraceFlags.Recorded, isRemote: true)));
        }

        links.Add(new ActivityLink(default));
        return links;
    }

    /// <summary>Step 3. Returns an adapter error, or "" when the calls ran as the scenario says.</summary>
    private static async Task<string> KafkaRunAsync(KafkaScenario s)
    {
        var input = s.Input;
        var scenarioName = (string?)input["scenario"] ?? "";
        using var appSource = new ActivitySource(ParityScope);

        Activity.Current = null;
        Baggage.Current = Baggage.Create(new Dictionary<string, string> { ["parity"] = "1" });
        if ((string?)input["parent"] != "none")
        {
            s.Parent = appSource.StartActivity("parity-parent", ActivityKind.Internal);
        }

        var links = KafkaExtraLinks(input);
        DeliveryResult<string?, byte[]>? sent = null;
        using (KafkaMessaging.BeginSendLinks(links.Count > 0 ? links : null))
        {
            switch (scenarioName)
            {
                case "send_then_process":
                case "handler_failure":
                case "outbox_relay":
                    if (input["duplicate_traceparent"] is JsonValue duplicate && duplicate.GetValue<bool>())
                    {
                        sent = await KafkaSendDuplicateAsync(s);
                    }
                    else if (scenarioName == "outbox_relay")
                    {
                        using (KafkaMessaging.BeginOutbox(KafkaStoredMap(input)))
                        {
                            sent = await s.Producer.ProduceAsync(KfTopic, KafkaMessage(s, KafkaPayload(s)));
                        }
                    }
                    else
                    {
                        sent = await s.Producer.ProduceAsync(KfTopic, KafkaMessage(s, KafkaPayload(s)));
                    }

                    break;
                case "send_fire_and_forget":
                {
                    var oversize = input["oversize"] is JsonValue o && o.GetValue<bool>();
                    var done = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
                    s.Producer.Produce(oversize ? KfSmall : KfTopic, KafkaMessage(s, oversize ? KafkaOversize() : KafkaPayload(s)), _ => done.TrySetResult());
                    if (await Task.WhenAny(done.Task, Task.Delay(KfWaitMs)) != done.Task)
                    {
                        return "fire-and-forget: the delivery handler was not called";
                    }

                    break;
                }

                case "broker_failure":
                    try
                    {
                        await s.Producer.ProduceAsync(KfSmall, KafkaMessage(s, KafkaOversize()));
                    }
                    catch (ProduceException<string?, byte[]>)
                    {
                        // Measured by the span and the metrics.
                    }

                    break;
                default:
                    return $"unsupported scenario {scenarioName}";
            }
        }

        s.Parent?.Stop();
        Activity.Current = null;
        Baggage.Current = default;
        if (sent is null)
        {
            return "";
        }

        return await KafkaProcessAsync(s, sent, appSource, links);
    }

    /// <summary>
    /// Sends, with an uninstrumented producer, a message whose <c>traceparent</c> header is there twice: the
    /// decoy first, <c>parity-parent</c> last.
    /// </summary>
    private static async Task<DeliveryResult<string?, byte[]>> KafkaSendDuplicateAsync(KafkaScenario s)
    {
        using var raw = new ProducerBuilder<string?, byte[]>(KafkaProducerConfig(s.Bootstrap)).Build();
        var message = KafkaMessage(s, KafkaPayload(s));
        message.Headers.Add("traceparent", Encoding.UTF8.GetBytes(KfDecoyTraceparent));
        var parent = s.Parent?.Context ?? default;
        var flags = (parent.TraceFlags & ActivityTraceFlags.Recorded) != 0 ? "01" : "00";
        message.Headers.Add("traceparent", Encoding.UTF8.GetBytes($"00-{parent.TraceId.ToHexString()}-{parent.SpanId.ToHexString()}-{flags}"));
        return await raw.ProduceAsync(KfTopic, message);
    }

    /// <summary>Reads the sent message with an assigned consumer and hands it to <c>ProcessAsync</c>.</summary>
    private static async Task<string> KafkaProcessAsync(KafkaScenario s, DeliveryResult<string?, byte[]> sent, ActivitySource appSource, List<ActivityLink> links)
    {
        var input = s.Input;
        var config = new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["bootstrap.servers"] = s.Bootstrap,
            ["group.id"] = KfGroup,
            ["client.id"] = KfClientId,
            ["enable.auto.commit"] = "false",
            ["auto.offset.reset"] = "earliest",
        };
        using var consumer = new OtelHelperConsumerBuilder<string?, byte[]>(config, s.Options).Build();
        consumer.Assign(new TopicPartitionOffset(sent.Topic, sent.Partition, sent.Offset));
        ConsumeResult<string?, byte[]>? got = null;
        var deadline = Stopwatch.StartNew();
        while (got is null && deadline.ElapsedMilliseconds < KfWaitMs)
        {
            var result = consumer.Consume(TimeSpan.FromMilliseconds(500));
            if (result is not null && !result.IsPartitionEOF && result.Offset == sent.Offset)
            {
                got = result;
            }
        }

        if (got is null)
        {
            return $"consume: the sent message (offset {sent.Offset.Value}) was not read in {KfWaitMs} ms";
        }

        s.Headers = (got.Message.Headers ?? new Headers()).Select(h => h.Key).Order(StringComparer.Ordinal).ToList();

        if ((string?)input["process_parent"] == "consumer")
        {
            s.Consumer = appSource.StartActivity("parity-consumer", ActivityKind.Internal);
        }

        var perCall = new KafkaProcessOptions { Links = links.Count > 0 ? links : null };
        if (input["link_only"] is JsonValue linkOnly && linkOnly.GetValue<bool>())
        {
            perCall.LinkOnly = true;
        }

        using var cancel = new CancellationTokenSource();
        try
        {
            await consumer.ProcessAsync(got, (_, token) =>
            {
                s.HandlerBaggage = Baggage.GetBaggage("parity");
                if ((string?)input["scenario"] != "handler_failure")
                {
                    return Task.CompletedTask;
                }

                if ((string?)input["handler_error"] == "cancelled")
                {
                    cancel.Cancel();
                    throw new OperationCanceledException(token);
                }

                var failure = new InvalidOperationException("parity handler failure");
                if ((string?)input["error_type"] is { Length: > 0 } errorType)
                {
                    failure.Data[Failures.ErrorTypeKey] = errorType;
                }

                throw failure;
            }, perCall, cancel.Token);
        }
        catch (Exception ex) when (ex is InvalidOperationException or OperationCanceledException)
        {
            // Measured by the span, the record and the metrics.
        }

        s.Consumer?.Stop();
        consumer.Close();
        return "";
    }

    /// <summary>Step 4: the snapshot fields of parity/README.md "Messaging cases".</summary>
    private static JsonObject KafkaSnapshot(KafkaScenario s, KafkaStartOrder order, KafkaLogRecord[] records, KafkaMetricCapture metrics, string console)
    {
        var spans = order.Started().Where(a => a.Recorded).ToList();
        var index = new Dictionary<ActivitySpanId, int>();
        for (var i = 0; i < spans.Count; i++)
        {
            index.TryAdd(spans[i].SpanId, i);
        }

        var extras = new Dictionary<string, string>(StringComparer.Ordinal);
        for (var i = 0; i < 16; i++)
        {
            extras["e" + (i + 1).ToString("x15", CultureInfo.InvariantCulture)] = "extra:" + i.ToString(CultureInfo.InvariantCulture);
        }

        string Ref(ActivitySpanId id, string named)
        {
            if (id == default)
            {
                return named;
            }

            if (s.Parent is not null && id == s.Parent.SpanId)
            {
                return "app";
            }

            if (s.Consumer is not null && id == s.Consumer.SpanId)
            {
                return "consumer";
            }

            var hex = id.ToHexString();
            if (hex == KfStoredSpan)
            {
                return "stored";
            }

            if (index.TryGetValue(id, out var i))
            {
                return $"span:{i}";
            }

            return extras.TryGetValue(hex, out var extra) ? extra : "other";
        }

        var (host, port) = KafkaGateAddress(s.Bootstrap);
        string ServerAddress(JsonObject attributes)
        {
            if (!attributes.TryGetPropertyValue("server.address", out var address))
            {
                return "absent";
            }

            return address is JsonValue a && a.TryGetValue<string>(out var text) && text == host
                && attributes["server.port"] is JsonValue p && p.TryGetValue<long>(out var number) && number == port
                ? "configured"
                : "other";
        }

        static JsonObject Attributes(IEnumerable<KeyValuePair<string, object?>> tags, bool isRecord = false)
        {
            var result = new JsonObject();
            foreach (var (key, value) in tags)
            {
                if (isRecord && KfTransportKeys.Contains(key))
                {
                    continue;
                }

                result[key] = AttrNode(value);
            }

            return result;
        }

        var dumpSpans = new JsonArray();
        var spanObjects = new JsonObject();
        for (var i = 0; i < spans.Count; i++)
        {
            var a = spans[i];
            var attributes = Attributes(a.TagObjects);
            var events = new JsonArray();
            foreach (var e in a.Events)
            {
                events.Add(new JsonObject { ["name"] = e.Name, ["attributes"] = Attributes(e.Tags) });
            }

            spanObjects[i.ToString(CultureInfo.InvariantCulture)] = new JsonObject
            {
                ["name"] = a.DisplayName,
                ["kind"] = a.Kind.ToString().ToUpperInvariant(),
                ["scope"] = a.Source.Name,
                ["schema_url"] = a.Source.TelemetrySchemaUrl ?? "",
                ["status"] = a.Status.ToString().ToUpperInvariant(),
                ["status_description"] = a.StatusDescription ?? "",
                ["server_address"] = ServerAddress(attributes),
                ["attributes"] = attributes,
                ["event_names"] = ToJsonArray(a.Events.Select(e => e.Name)),
                ["links"] = ToJsonArray(a.Links.Select(l => Ref(l.Context.SpanId, "other"))),
                ["parent"] = Ref(a.ParentSpanId, "root"),
            };
            dumpSpans.Add(new JsonObject
            {
                ["name"] = a.DisplayName,
                ["attributes"] = attributes.DeepClone(),
                ["status_description"] = a.StatusDescription ?? "",
                ["events"] = events,
            });
        }

        var snap = new JsonObject
        {
            ["span_names"] = ToJsonArray(spans.Select(a => a.DisplayName)),
            ["spans"] = spanObjects,
        };

        var dumpRecords = new JsonArray();
        var recordObjects = new JsonObject();
        for (var i = 0; i < records.Length; i++)
        {
            var record = records[i];
            var spanId = record.Attributes.FirstOrDefault(kv => kv.Key == "span_id").Value as string;
            var context = spanId is { Length: 16 } && spanId.All(char.IsAsciiHexDigitLower)
                ? Ref(ActivitySpanId.CreateFromString(spanId), "none")
                : "none";
            var attributes = Attributes(record.Attributes, isRecord: true);
            recordObjects[i.ToString(CultureInfo.InvariantCulture)] = new JsonObject
            {
                ["severity"] = record.Level switch
                {
                    LogLevel.Trace => "TRACE",
                    LogLevel.Debug => "DEBUG",
                    LogLevel.Information => "INFO",
                    LogLevel.Warning => "WARN",
                    LogLevel.Error => "ERROR",
                    LogLevel.Critical => "FATAL",
                    _ => record.Level.ToString().ToUpperInvariant(),
                },
                ["body"] = record.Body,
                ["attributes"] = attributes,
                ["context"] = context,
            };
            dumpRecords.Add(new JsonObject { ["body"] = record.Body, ["attributes"] = attributes.DeepClone() });
        }

        snap["records"] = recordObjects;
        snap["record_count"] = records.Length;

        var dumpMetrics = new JsonArray();
        var metricObjects = new JsonObject();
        foreach (var name in KfInstruments)
        {
            if (!metrics.Instruments.TryGetValue(name, out var instrument) || instrument.Points.Count == 0)
            {
                continue;
            }

            var series = new List<(string Key, JsonObject Value)>();
            double total = 0;
            foreach (var point in instrument.Points)
            {
                var attributes = Attributes(point.Tags);
                var key = string.Join("\u0000", attributes.Select(kv => $"{kv.Key}={kv.Value?.ToJsonString()}").Order(StringComparer.Ordinal));
                total += point.Count;
                series.Add((key, new JsonObject
                {
                    ["attributes"] = attributes,
                    ["count"] = point.Count,
                    ["server_address"] = ServerAddress(attributes),
                    ["exemplar"] = point.Exemplar is { } id && id != default ? Ref(id, "none") : "none",
                }));
                dumpMetrics.Add(attributes.DeepClone());
            }

            var seriesObject = new JsonObject();
            var k = 0;
            foreach (var (_, value) in series.OrderBy(x => x.Key, StringComparer.Ordinal))
            {
                seriesObject[(k++).ToString(CultureInfo.InvariantCulture)] = value;
            }

            metricObjects[name] = new JsonObject
            {
                ["scope"] = instrument.Scope,
                ["schema_url"] = instrument.SchemaUrl,
                ["unit"] = instrument.Unit,
                ["count"] = total,
                ["series"] = seriesObject,
            };
        }

        snap["metrics"] = metricObjects;
        if (s.Headers is not null)
        {
            snap["message_headers"] = ToJsonArray(s.Headers);
        }

        if (s.HandlerBaggage is not null)
        {
            snap["handler_baggage"] = s.HandlerBaggage;
        }

        var diagnostics = DriverDiagnostics.Diagnostics();
        snap["dump"] = new JsonObject
        {
            ["spans"] = dumpSpans,
            ["records"] = dumpRecords,
            ["metrics"] = dumpMetrics,
            ["diagnostics"] = diagnostics,
            ["console"] = console,
        }.ToJsonString();
        return snap;
    }

    /// <summary>The host and port of PARITY_KAFKA_BOOTSTRAP's first entry (port 9092 when absent).</summary>
    private static (string Host, long Port) KafkaGateAddress(string bootstrap)
    {
        var entry = bootstrap.Split(',')[0].Trim();
        var colon = entry.LastIndexOf(':');
        return colon > 0 && long.TryParse(entry[(colon + 1)..], NumberStyles.None, CultureInfo.InvariantCulture, out var port)
            ? (entry[..colon].Trim('[', ']'), port)
            : (entry, 9092);
    }
}
