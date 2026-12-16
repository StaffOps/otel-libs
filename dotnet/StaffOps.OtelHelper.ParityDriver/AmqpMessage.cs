using System.Diagnostics;
using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Extensions.DependencyInjection;
using OpenTelemetry;
using OpenTelemetry.Metrics;
using OpenTelemetry.Trace;
using RabbitMQ.Client;
using RabbitMQ.Client.Exceptions;
using StaffOps.OtelHelper.RabbitMQ;
using LogLevel = Microsoft.Extensions.Logging.LogLevel;

namespace StaffOps.OtelHelper.ParityDriver;

/// <summary>
/// Kind <c>amqp_message</c> (specs/messaging-instrumentation design MQ-D21, task MX12; format, order and scenarios:
/// parity/README.md "Messaging cases"). Step 1 creates the broker objects on a connection of a factory the helper
/// did not configure, before the helper exists. Step 3 publishes with the package's <c>PublishAsync</c> on a channel
/// of <c>CreateOtelHelperChannelAsync</c> (a <c>UseOtelHelper()</c> factory), reads the message back with a raw
/// <c>BasicGetAsync</c> and hands it to <c>ProcessAsync</c>. Readers: spans through a start-order processor on the
/// helper's tracer provider (the package's scope); the failure records through an
/// <see cref="Microsoft.Extensions.Logging.ILoggerProvider"/> on the host's logger factory (category
/// <c>StaffOps.OtelHelper.Failure</c>, selected by <c>messaging.system.name</c>); the metrics through an in-memory
/// reader collected once at step 4.
/// </summary>
internal static partial class CaseKinds
{
    private const string AmqpExchange = "parity.exchange";
    private const string AmqpQueue = "parity.queue";
    private const string AmqpKey = "parity.key";
    private const string AmqpReject = "parity.reject";
    private const string AmqpUnbound = "parity.unbound"; // a direct exchange never bound (MX22)
    private const string AmqpDlq = "parity.dlq";
    private const string AmqpMissing = "parity.missing";
    private const string AmqpTemporary = "parity.temporary";
    private const string AmqpStoredTraceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01";
    private const string AmqpStoredSpan = "b7ad6b7169203331";
    private const string AmqpDecoyTraceparent = "00-11111111111111111111111111111111-2222222222222222-01";
    private const string AmqpMalformedTraceparent = "00-parity-not-a-traceparent-01";
    private const string AmqpExtraTrace = "0af7651916cd43dd8448eb211c8031a0";
    private const string AmqpFailureCategory = "StaffOps.OtelHelper.Failure";
    private const string AmqpGauge = "otelhelper.rabbitmq.queue.messages";
    private const int AmqpWaitMs = 10_000;

    private static readonly HashSet<string> AmqpTransportKeys = new(StringComparer.Ordinal)
    {
        "trace_id", "span_id", "otelhelper.event_time", "otelhelper.trace_flags", "{OriginalFormat}",
    };

    /// <summary>The package's recorded spans in start order, and the ids of those that ended.</summary>
    private sealed class AmqpStartOrder : BaseProcessor<Activity>
    {
        private readonly List<Activity> _started = new();
        private readonly HashSet<ActivitySpanId> _ended = new();

        public override void OnStart(Activity data)
        {
            if (data.Source.Name == OtelRabbitMQExtensions.ScopeName && data.Recorded)
            {
                lock (_started)
                {
                    _started.Add(data);
                }
            }
        }

        public override void OnEnd(Activity data)
        {
            lock (_started)
            {
                _ended.Add(data.SpanId);
            }
        }

        public Activity[] Started()
        {
            lock (_started)
            {
                return _started.ToArray();
            }
        }

        public bool AllEnded()
        {
            lock (_started)
            {
                return _started.All(a => _ended.Contains(a.SpanId));
            }
        }
    }

    private sealed record AmqpLogRecord(LogLevel Level, string Body, List<KeyValuePair<string, object?>> Attributes);

    /// <summary>The failure records (category <c>StaffOps.OtelHelper.Failure</c>), in emit order.</summary>
    private sealed class AmqpRecordCapture : Microsoft.Extensions.Logging.ILoggerProvider
    {
        private readonly List<AmqpLogRecord> _records = new();

        public Microsoft.Extensions.Logging.ILogger CreateLogger(string categoryName) => new Logger(this, categoryName);

        public void Dispose()
        {
        }

        public AmqpLogRecord[] Records()
        {
            lock (_records)
            {
                return _records.ToArray();
            }
        }

        private void Add(AmqpLogRecord record)
        {
            lock (_records)
            {
                _records.Add(record);
            }
        }

        private sealed class Logger : Microsoft.Extensions.Logging.ILogger
        {
            private readonly AmqpRecordCapture _owner;
            private readonly string _category;

            public Logger(AmqpRecordCapture owner, string category)
            {
                _owner = owner;
                _category = category;
            }

            public IDisposable? BeginScope<TState>(TState state)
                where TState : notnull => null;

            public bool IsEnabled(LogLevel logLevel) => logLevel != LogLevel.None && _category == AmqpFailureCategory;

            public void Log<TState>(LogLevel logLevel, Microsoft.Extensions.Logging.EventId eventId, TState state, Exception? exception,
                Func<TState, Exception?, string> formatter)
            {
                if (!IsEnabled(logLevel))
                {
                    return;
                }

                var attributes = state is IEnumerable<KeyValuePair<string, object?>> pairs ? pairs.ToList() : new List<KeyValuePair<string, object?>>();
                _owner.Add(new AmqpLogRecord(logLevel, formatter(state, exception), attributes));
            }
        }
    }

    private sealed record AmqpPoint(KeyValuePair<string, object?>[] Tags, double Count, long? Value, ActivitySpanId? Exemplar);

    private sealed record AmqpInstrument(string Scope, string SchemaUrl, string? Unit, List<AmqpPoint> Points);

    /// <summary>Every instrument of the package's meter at the one collection.</summary>
    private sealed class AmqpMetricCapture : BaseExporter<Metric>
    {
        public Dictionary<string, AmqpInstrument> Instruments { get; } = new(StringComparer.Ordinal);

        public override ExportResult Export(in OpenTelemetry.Batch<Metric> batch)
        {
            foreach (var metric in batch)
            {
                if (metric.MeterName != OtelRabbitMQExtensions.ScopeName)
                {
                    continue;
                }

                var points = new List<AmqpPoint>();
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

                    double count = 0;
                    long? value = null;
                    switch (metric.MetricType)
                    {
                        case MetricType.Histogram:
                            count = point.GetHistogramCount();
                            break;
                        case MetricType.LongSum:
                            count = point.GetSumLong();
                            break;
                        case MetricType.LongGauge:
                            count = 1;
                            value = point.GetGaugeLastValueLong();
                            break;
                    }

                    points.Add(new AmqpPoint(tags.ToArray(), count, value, exemplar));
                }

                if (points.Count > 0)
                {
                    Instruments[metric.Name] = new AmqpInstrument(metric.MeterName, metric.MeterSchemaUrl ?? "", metric.Unit, points);
                }
            }

            return ExportResult.Success;
        }
    }

    /// <summary>Standard error during a case, kept for the dump's <c>console</c>, and still written through.</summary>
    private sealed class AmqpTee : TextWriter
    {
        private readonly TextWriter _inner;
        private readonly StringBuilder _text = new();

        public AmqpTee(TextWriter inner) => _inner = inner;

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
    private sealed class AmqpScenario
    {
        public required JsonObject Input { get; init; }

        public required IConnection Connection { get; init; }

        public required string VirtualHost { get; init; }

        public List<ActivityLink> Extra { get; init; } = new();

        public Activity? Parent { get; set; }

        public Activity? Consumer { get; set; }

        public List<string>? Headers { get; set; }

        public string? HandlerBaggage { get; set; }

        public bool Settled { get; set; }

        public RabbitMQQueueDepth? Gauge { get; set; }
    }

    /// <summary>The handler's failure of <c>handler_failure</c>, with the D15 override of the case.</summary>
    private sealed class AmqpParityException : Exception
    {
        public AmqpParityException(string message)
            : base(message)
        {
        }
    }

    private static async Task<JsonObject> AmqpMessageAsync(JsonObject c)
    {
        var uri = Environment.GetEnvironmentVariable("PARITY_RABBITMQ_URI");
        if (string.IsNullOrEmpty(uri))
        {
            throw new AdapterException("amqp_message: PARITY_RABBITMQ_URI is not set (the harness spawns the case only with it)");
        }

        if (c["code"] is JsonObject code && code.Count > 0)
        {
            throw new AdapterException("amqp_message: unsupported code key(s) " + string.Join(", ", code.Select(kv => kv.Key).Order(StringComparer.Ordinal)));
        }

        var originalError = Console.Error;
        var tee = new AmqpTee(originalError);
        Console.SetError(tee);
        try
        {
            return await AmqpCaseAsync(c, c["input"] as JsonObject ?? new JsonObject(), uri, tee);
        }
        finally
        {
            Console.SetError(originalError);
        }
    }

    private static async Task<JsonObject> AmqpCaseAsync(JsonObject c, JsonObject input, string uri, AmqpTee tee)
    {
        var scenario = (string?)input["scenario"] ?? "";
        var brokerUri = new Uri(uri);

        // (1) The broker objects, on a connection of a factory the helper does not configure, before the helper exists.
        try
        {
            await AmqpBrokerAsync(brokerUri, scenario);
        }
        catch (Exception ex)
        {
            return new JsonObject { ["adapter_error"] = $"rabbitmq broker objects: {ex.GetType().Name}: {ex.Message}" };
        }

        // (2) The helper with the case's env, the package, the instrumented factory.
        var snap = new JsonObject();
        var spans = new AmqpStartOrder();
        var records = new AmqpRecordCapture();
        var metrics = new AmqpMetricCapture();
        var reader = new BaseExportingMetricReader(metrics);
        var run = await SetupAsync(c, snap,
            configureMeters: b => b.AddReader(reader),
            configureServices: services =>
            {
                services.AddOtelHelperRabbitMQ();
                services.AddSingleton<Microsoft.Extensions.Logging.ILoggerProvider>(records);
                services.ConfigureOpenTelemetryTracerProvider(b => b.AddProcessor(spans));
            });
        if (run is null)
        {
            return snap;
        }

        var factory = new ConnectionFactory { Uri = brokerUri }.UseOtelHelper();
        IConnection connection;
        try
        {
            connection = await factory.CreateConnectionAsync();
        }
        catch (Exception ex)
        {
            snap["error"] = DescribeSetupFailure(ex);
            await ShutdownAsync(run);
            return snap;
        }

        // (3) The scenario.
        var state = new AmqpScenario
        {
            Input = input,
            Connection = connection,
            VirtualHost = factory.VirtualHost,
            Extra = AmqpExtraLinks(input),
        };
        string problem;
        using var appSource = new ActivitySource(ParityScope);
        var previous = Activity.Current;
        var previousBaggage = Baggage.Current;
        try
        {
            Activity.Current = null;
            problem = scenario == "queue_depth"
                ? AmqpQueueDepth(state)
                : await AmqpRunAsync(state, appSource);
        }
        catch (Exception ex)
        {
            problem = $"scenario {scenario}: {ex.GetType().Name}: {ex.Message}";
        }
        finally
        {
            Activity.Current = previous;
            Baggage.Current = previousBaggage;
        }

        // (4) The snapshot from what the helper's providers recorded, then the clean-up.
        var deadline = Stopwatch.StartNew();
        while (!spans.AllEnded() && deadline.ElapsedMilliseconds < AmqpWaitMs)
        {
            await Task.Delay(5);
        }

        if (problem.Length == 0 && !reader.Collect())
        {
            problem = "meter reader: MetricReader.Collect() returned false";
        }

        if (problem.Length == 0)
        {
            foreach (var (key, value) in AmqpSnapshot(state, spans, records.Records(), metrics, AmqpAddress(brokerUri), tee.Text))
            {
                snap[key] = value?.DeepClone();
            }
        }

        state.Gauge?.Unregister();
        try
        {
            await connection.CloseAsync();
            connection.Dispose();
        }
        catch (Exception)
        {
            // Clean-up only.
        }

        await ShutdownAsync(run);
        return problem.Length == 0 ? snap : new JsonObject { ["adapter_error"] = problem };
    }

    /// <summary>The host and port of PARITY_RABBITMQ_URI ("configured", parity/README.md).</summary>
    private static (string Host, long Port) AmqpAddress(Uri uri)
        => (uri.Host.Trim('[', ']'), uri.Port > 0 ? uri.Port : uri.Scheme == "amqps" ? 5671 : 5672);

    /// <summary>
    /// Step 1: the exchange and the three queues (durable, not exclusive, not auto-delete; a passive check first,
    /// created when missing), the binding, the purges, and the queue_depth seed.
    /// </summary>
    private static async Task AmqpBrokerAsync(Uri uri, string scenario)
    {
        var factory = new ConnectionFactory { Uri = uri };
        await using var connection = await factory.CreateConnectionAsync();
        var channel = await connection.CreateChannelAsync();

        async Task Ensure(Func<IChannel, Task> passive, Func<IChannel, Task> declare)
        {
            try
            {
                await passive(channel);
            }
            catch (OperationInterruptedException ex) when (ex.ShutdownReason?.ReplyCode == 404)
            {
                // The 404 closed the channel.
                channel.Dispose();
                channel = await connection.CreateChannelAsync();
                await declare(channel);
            }
        }

        await Ensure(ch => ch.ExchangeDeclarePassiveAsync(AmqpExchange),
            ch => ch.ExchangeDeclareAsync(AmqpExchange, ExchangeType.Direct, durable: true, autoDelete: false));
        await Ensure(ch => ch.ExchangeDeclarePassiveAsync(AmqpUnbound),
            ch => ch.ExchangeDeclareAsync(AmqpUnbound, ExchangeType.Direct, durable: true, autoDelete: false));
        foreach (var (name, arguments) in new (string, IDictionary<string, object?>?)[]
                 {
                     (AmqpQueue, null),
                     (AmqpReject, new Dictionary<string, object?> { ["x-max-length"] = 0, ["x-overflow"] = "reject-publish" }),
                     (AmqpDlq, null),
                 })
        {
            await Ensure(ch => ch.QueueDeclarePassiveAsync(name),
                ch => ch.QueueDeclareAsync(name, durable: true, exclusive: false, autoDelete: false, arguments: arguments));
        }

        await channel.QueueBindAsync(AmqpQueue, AmqpExchange, AmqpKey);
        foreach (var name in new[] { AmqpQueue, AmqpReject, AmqpDlq })
        {
            await channel.QueuePurgeAsync(name);
        }

        if (scenario == "queue_depth")
        {
            await using var confirms = await connection.CreateChannelAsync(new CreateChannelOptions(true, true));
            for (var i = 0; i < 3; i++)
            {
                await confirms.BasicPublishAsync("", AmqpDlq, Encoding.UTF8.GetBytes("parity"));
            }
        }

        await channel.CloseAsync();
        channel.Dispose();
    }

    private static List<ActivityLink> AmqpExtraLinks(JsonObject input)
    {
        var links = new List<ActivityLink>();
        var count = input["extra_links"] is JsonValue v ? v.GetValue<int>() : 0;
        if (count == 0)
        {
            return links;
        }

        var trace = ActivityTraceId.CreateFromString(AmqpExtraTrace);
        for (var i = 0; i < count; i++)
        {
            var span = ActivitySpanId.CreateFromString("e" + (i + 1).ToString("x15", CultureInfo.InvariantCulture));
            links.Add(new ActivityLink(new ActivityContext(trace, span, ActivityTraceFlags.Recorded, isRemote: true)));
        }

        links.Add(new ActivityLink(default));
        return links;
    }

    private static IReadOnlyDictionary<string, string> AmqpStoredMap(JsonObject input) => (string?)input["stored_context"] switch
    {
        "missing_traceparent" => new Dictionary<string, string> { ["baggage"] = "parity=stored" },
        "malformed_traceparent" => new Dictionary<string, string> { ["traceparent"] = AmqpMalformedTraceparent, ["baggage"] = "parity=stored" },
        _ => new Dictionary<string, string> { ["traceparent"] = AmqpStoredTraceparent, ["baggage"] = "parity=stored" },
    };

    private static string AmqpQueueDepth(AmqpScenario s)
    {
        var queues = new List<string> { AmqpDlq };
        if (s.Input["missing_queue"] is JsonValue missing && missing.GetValue<bool>())
        {
            queues.Add(AmqpMissing);
        }

        s.Gauge = RabbitMQQueueDepth.Register(s.Connection, s.VirtualHost, queues);
        return "";
    }

    private static async Task<string> AmqpRunAsync(AmqpScenario s, ActivitySource appSource)
    {
        var input = s.Input;
        var scenario = (string?)input["scenario"] ?? "";
        var failure = scenario == "broker_failure";
        var returned = scenario == "returned_message";
        var channel = await s.Connection.CreateOtelHelperChannelAsync(failure || returned ? new CreateChannelOptions(true, true) : null);
        await using var channelScope = channel;

        var queue = AmqpQueue;
        var temporary = false;
        if ((string?)input["queue"] is "anonymous" or "temporary")
        {
            temporary = (string?)input["queue"] == "temporary";
            var declared = await channel.QueueDeclareAsync(temporary ? AmqpTemporary : "", durable: false, exclusive: true, autoDelete: true);
            queue = declared.QueueName;
            await channel.QueueBindAsync(queue, AmqpExchange, AmqpKey);
        }

        // The default exchange routes on the queue name (MX14: with an anonymous queue, the RPC-reply pattern).
        var (exchange, key) = (string?)input["exchange"] == "default" ? ("", queue) : (AmqpExchange, AmqpKey);
        var headers = new Dictionary<string, object?> { ["x-parity-app"] = "1" };
        var body = Encoding.UTF8.GetBytes("parity");
        if (input["sentinels"] is JsonValue sentinels && sentinels.GetValue<bool>())
        {
            headers["x-parity-secret"] = "parity-secret-header";
            body = Encoding.UTF8.GetBytes("parity-secret-payload");
        }

        if (input["preset_traceparent"] is JsonValue preset && preset.GetValue<bool>())
        {
            headers["traceparent"] = AmqpDecoyTraceparent;
        }

        var properties = new BasicProperties { Headers = headers, MessageId = "parity-message-id", CorrelationId = "parity-correlation-id" };

        // The send, in Go's order of scopes: baggage parity=1, parity-parent, send links, template, outbox.
        var sendBaggage = Baggage.Current;
        Baggage.Current = Baggage.SetBaggage("parity", "1");
        try
        {
            if ((string?)input["parent"] != "none")
            {
                s.Parent = appSource.StartActivity("parity-parent", ActivityKind.Internal);
            }

            using var links = s.Extra.Count > 0 ? RabbitMQMessaging.BeginSendLinks(s.Extra.ToArray()) : null;
            using var template = (string?)input["template"] is { Length: > 0 } t ? RabbitMQMessaging.BeginSendTemplate(t) : null;
            using var outbox = scenario == "outbox_relay" ? RabbitMQMessaging.BeginOutbox(AmqpStoredMap(input)) : null;
            if (scenario == "closed_channel")
            {
                // A publish on a channel the application closed (MX14): AlreadyClosedException, reply code 200.
                await using var closed = await s.Connection.CreateOtelHelperChannelAsync();
                await closed.CloseAsync();
                try
                {
                    await closed.PublishAsync(exchange, key, false, properties, body);
                }
                catch (OperationInterruptedException)
                {
                    return "";
                }

                return "closed_channel: the publish on a closed channel succeeded";
            }

            if (failure)
            {
                try
                {
                    await channel.PublishAsync("", AmqpReject, false, properties, body);
                }
                catch (PublishException)
                {
                    return "";
                }

                return "broker_failure: the publish was not nacked";
            }

            if (returned)
            {
                // A mandatory publish to an exchange with no binding (MX22), tracking on: the broker returns the
                // message (312) and the publish fails with PublishReturnException.
                try
                {
                    await channel.PublishAsync(AmqpUnbound, AmqpKey, true, properties, body);
                }
                catch (PublishException)
                {
                    return "";
                }

                return "returned_message: the publish was not returned";
            }

            await channel.PublishAsync(exchange, key, false, properties, body);
        }
        finally
        {
            s.Parent?.Stop();
            Activity.Current = null;
            Baggage.Current = sendBaggage;
        }

        // The process step: the raw get, then ProcessAsync.
        BasicGetResult? received = null;
        var deadline = Stopwatch.StartNew();
        while (received is null && deadline.ElapsedMilliseconds < AmqpWaitMs)
        {
            received = await channel.BasicGetAsync(queue, autoAck: false);
            if (received is null)
            {
                await Task.Delay(20);
            }
        }

        if (received is null)
        {
            return $"no delivery within {AmqpWaitMs / 1000} s";
        }

        BasicGetResult got = received;

        s.Headers = (got.BasicProperties.Headers?.Keys ?? Enumerable.Empty<string>()).Order(StringComparer.Ordinal).ToList();

        var options = new RabbitMQProcessOptions { Queue = queue, Links = s.Extra, Temporary = temporary };
        if (input["link_only"] is JsonValue linkOnly && linkOnly.GetValue<bool>())
        {
            options.LinkOnly = true;
        }

        if ((string?)input["template"] is { Length: > 0 } processTemplate)
        {
            options.Template = processTemplate;
        }

        var settlement = (string?)input["settlement"] ?? (scenario == "nack" ? "nack" : null);
        var requeue = input["requeue"] is JsonValue r && r.GetValue<bool>();
        using var caller = new CancellationTokenSource();
        Exception? failed = null;
        try
        {
            if ((string?)input["process_parent"] == "consumer")
            {
                s.Consumer = appSource.StartActivity("parity-consumer", ActivityKind.Internal);
            }

            await channel.ProcessAsync(RabbitMQDelivery.FromGet(got), async token =>
            {
                await Task.Yield();
                s.HandlerBaggage = Baggage.GetBaggage("parity");
                if (settlement is not null)
                {
                    if (settlement == "reject")
                    {
                        await channel.RejectAsync(got.DeliveryTag, requeue);
                    }
                    else
                    {
                        await channel.NackAsync(got.DeliveryTag, false, requeue);
                    }

                    s.Settled = true;
                }

                if (scenario == "handler_failure")
                {
                    if ((string?)input["handler_error"] == "cancelled")
                    {
                        await caller.CancelAsync();
                        token.ThrowIfCancellationRequested();
                    }

                    var error = new AmqpParityException("parity handler failure");
                    if ((string?)input["error_type"] is { Length: > 0 } errorType)
                    {
                        error.Data[Failures.ErrorTypeKey] = errorType;
                    }

                    throw error;
                }
            }, options, caller.Token);
        }
        catch (Exception ex)
        {
            failed = ex;
        }
        finally
        {
            s.Consumer?.Stop();
            Activity.Current = null;
        }

        if (!s.Settled)
        {
            if (failed is not null)
            {
                await channel.BasicNackAsync(got.DeliveryTag, false, false);
            }
            else
            {
                await channel.BasicAckAsync(got.DeliveryTag, false);
            }
        }

        if (failed is not null and not AmqpParityException and not OperationCanceledException)
        {
            return $"handler: {failed.GetType().Name}: {failed.Message}";
        }

        await channel.CloseAsync();
        return "";
    }

    private static JsonObject AmqpSnapshot(AmqpScenario s, AmqpStartOrder order, AmqpLogRecord[] records, AmqpMetricCapture metrics,
        (string Host, long Port) address, string console)
    {
        var spans = order.Started();
        var index = new Dictionary<ActivitySpanId, int>();
        for (var i = 0; i < spans.Length; i++)
        {
            index.TryAdd(spans[i].SpanId, i);
        }

        var extras = new Dictionary<ActivitySpanId, string>();
        for (var i = 0; i < s.Extra.Count; i++)
        {
            if (s.Extra[i].Context.SpanId != default)
            {
                extras.TryAdd(s.Extra[i].Context.SpanId, $"extra:{i}");
            }
        }

        var stored = ActivitySpanId.CreateFromString(AmqpStoredSpan);

        string Ref(ActivitySpanId id, string fallback)
        {
            if (id == default)
            {
                return fallback;
            }

            if (s.Parent is not null && id == s.Parent.SpanId)
            {
                return "app";
            }

            if (s.Consumer is not null && id == s.Consumer.SpanId)
            {
                return "consumer";
            }

            if (id == stored)
            {
                return "stored";
            }

            if (index.TryGetValue(id, out var i))
            {
                return $"span:{i}";
            }

            return extras.TryGetValue(id, out var extra) ? extra : "other";
        }

        JsonObject Attributes(IEnumerable<KeyValuePair<string, object?>> tags, bool isRecord = false)
        {
            var result = new JsonObject();
            foreach (var (key, value) in tags)
            {
                if (isRecord && AmqpTransportKeys.Contains(key))
                {
                    continue;
                }

                result[key] = AttrNode(value);
            }

            return result;
        }

        string ServerAddress(JsonObject attributes)
        {
            if (!attributes.TryGetPropertyValue("server.address", out var host))
            {
                return "absent";
            }

            var hostMatches = host is JsonValue h && h.TryGetValue<string>(out var text) && text == address.Host;
            var portMatches = attributes["server.port"] is JsonValue p && p.TryGetValue<long>(out var port) && port == address.Port;
            return hostMatches && portMatches ? "configured" : "other";
        }

        var dumpSpans = new JsonArray();
        var snap = new JsonObject { ["span_names"] = ToJsonArray(spans.Select(a => a.DisplayName)) };
        var spanObjects = new JsonObject();
        for (var i = 0; i < spans.Length; i++)
        {
            var a = spans[i];
            var attributes = Attributes(a.TagObjects);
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
                ["events"] = new JsonArray(a.Events.Select(e => (JsonNode)new JsonObject { ["name"] = e.Name, ["attributes"] = Attributes(e.Tags) }).ToArray()),
            });
        }

        snap["spans"] = spanObjects;

        var recordObjects = new JsonObject();
        var dumpRecords = new JsonArray();
        foreach (var record in records)
        {
            if (record.Attributes.FirstOrDefault(kv => kv.Key == "messaging.system.name").Value as string != "rabbitmq")
            {
                continue;
            }

            var spanId = record.Attributes.FirstOrDefault(kv => kv.Key == "span_id").Value as string;
            var context = spanId is { Length: 16 } && spanId.All(char.IsAsciiHexDigitLower)
                ? Ref(ActivitySpanId.CreateFromString(spanId), "none")
                : "none";
            var attributes = Attributes(record.Attributes, isRecord: true);
            recordObjects[recordObjects.Count.ToString(CultureInfo.InvariantCulture)] = new JsonObject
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
        snap["record_count"] = recordObjects.Count;

        var metricObjects = new JsonObject();
        var dumpMetrics = new JsonArray();
        foreach (var (name, instrument) in metrics.Instruments.OrderBy(kv => kv.Key, StringComparer.Ordinal))
        {
            var series = new List<(string Key, JsonObject Value, double Count)>();
            foreach (var point in instrument.Points)
            {
                var attributes = Attributes(point.Tags);
                dumpMetrics.Add(attributes.DeepClone());
                var key = string.Join("\u0000", attributes.Select(kv => $"{kv.Key}={kv.Value?.ToJsonString()}").Order(StringComparer.Ordinal));
                var entry = new JsonObject
                {
                    ["attributes"] = attributes,
                    ["count"] = point.Count,
                    ["server_address"] = ServerAddress(attributes),
                    ["exemplar"] = point.Exemplar is { } e && e != default ? Ref(e, "none") : "none",
                };
                if (name == AmqpGauge)
                {
                    entry["value"] = point.Value;
                }

                series.Add((key, entry, point.Count));
            }

            var seriesObject = new JsonObject();
            var k = 0;
            foreach (var (_, value, _) in series.OrderBy(x => x.Key, StringComparer.Ordinal))
            {
                seriesObject[(k++).ToString(CultureInfo.InvariantCulture)] = value;
            }

            metricObjects[name] = new JsonObject
            {
                ["scope"] = instrument.Scope,
                ["schema_url"] = instrument.SchemaUrl,
                ["unit"] = instrument.Unit,
                ["count"] = series.Sum(x => x.Count),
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

        snap["dump"] = new JsonObject
        {
            ["spans"] = dumpSpans,
            ["records"] = dumpRecords,
            ["metrics"] = dumpMetrics,
            ["diagnostics"] = DriverDiagnostics.Diagnostics(),
            ["console"] = console,
        }.ToJsonString(new JsonSerializerOptions { Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping });
        return snap;
    }
}
