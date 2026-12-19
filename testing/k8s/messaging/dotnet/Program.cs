// .NET messaging probe (specs/messaging-instrumentation MX15, design MQ-D22): one process of one leg of
// testing/k8s/messaging/probe.sh. It drives Kafka through StaffOps.OtelHelper.Kafka (Confluent.Kafka:
// OtelHelperProducerBuilder / OtelHelperConsumerBuilder, ProcessAsync, LinkOnly) or RabbitMQ through
// StaffOps.OtelHelper.RabbitMQ (RabbitMQ.Client 7: UseOtelHelper, CreateOtelHelperChannelAsync, the publish
// extension with publisher confirms, OtelHelperAsyncConsumer, NackAsync, RabbitMQQueueDepth), following the
// probe contract that `verify.py messaging` (testing/k8s/messagingprobe.py) checks.
//
// Environment: PROBE_LANG, PROBE_SYSTEM (kafka|rabbitmq), PROBE_ROLE (producer|producer-off|consumer|
// linkonly|ring), PROBE_RUN, PROBE_PREFIX, PROBE_DELAY_S (40), PROBE_TIMEOUT_S (240), PROBE_LINGER_S (6),
// PROBE_SYNC_DIR (/sync); Kafka: KAFKA_BOOTSTRAP, KAFKA_GROUP; RabbitMQ: RABBITMQ_HOST, RABBITMQ_PORT,
// RABBITMQ_USER, RABBITMQ_PASSWORD, RABBITMQ_VHOST; ring: PROBE_RING_PREFIX, PROBE_RING_IN, PROBE_RING_OUT,
// PROBE_RING_START, PROBE_RING_MESSAGES (2), PROBE_RING_PEERS; and the standard OTEL_* variables. The
// credentials, payloads and header values are never printed: log lines name queues, topics, cases and
// error types only. Exit 0 when the role did what the contract says and the telemetry flush succeeded.
using System.Diagnostics;
using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;
using Confluent.Kafka;
using RabbitMQ.Client;
using RabbitMQ.Client.Events;
using RabbitMQ.Client.Exceptions;
using StaffOps.OtelHelper;
using StaffOps.OtelHelper.Kafka;
using StaffOps.OtelHelper.RabbitMQ;

ProbeSettings settings;
try
{
    settings = ProbeSettings.FromEnvironment();
}
catch (ArgumentException ex)
{
    // The messages name variables only, never their values.
    Console.Error.WriteLine($"mqprobe: configuration: {ex.Message}");
    return 1;
}

var builder = Host.CreateApplicationBuilder(args);
// The helper's exporter is the only log output; probe lines go to standard output.
builder.Logging.ClearProviders();
builder.Services.AddOtelHelper(o => o.AdditionalActivitySources.Add(Probe.Scope));
if (settings.System == "kafka")
{
    builder.Services.AddOtelHelperKafka();
}
else
{
    builder.Services.AddOtelHelperRabbitMQ();
}

var probe = new Probe(settings);
using (var host = builder.Build())
{
    await host.StartAsync();
    using (var deadline = new CancellationTokenSource(settings.Timeout))
    {
        try
        {
            await probe.RunAsync(deadline.Token);
        }
        catch (OperationCanceledException) when (deadline.IsCancellationRequested)
        {
            probe.Fail("deadline reached");
        }
        catch (Exception ex)
        {
            // Type only: no broker text, no address.
            probe.Fail($"role failed error={ex.GetType().Name}");
        }
    }

    await host.StopAsync();
    if (!host.Services.ForceFlushOtelHelper(15_000))
    {
        probe.Fail("telemetry flush incomplete");
    }
}

Probe.Log(probe.Failures == 0 ? "done" : $"done with {probe.Failures} failure(s)");
return probe.Failures == 0 ? 0 : 1;

/// <summary>The validated environment of one probe process.</summary>
internal sealed record ProbeSettings(
    string Lang, string System, string Role, string Run, string Prefix,
    TimeSpan Delay, TimeSpan Timeout, TimeSpan Linger, string SyncDir,
    string KafkaBootstrap, string KafkaGroup,
    string RabbitHost, int RabbitPort, string RabbitUser, string RabbitPassword, string RabbitVhost,
    string RingPrefix, int? RingIn, int? RingOut, int? RingStart, int RingMessages, string[] RingPeers)
{
    private static readonly Regex Name = new("^[a-z0-9-]{1,64}$", RegexOptions.CultureInvariant);

    public static ProbeSettings FromEnvironment()
    {
        var lang = Required("PROBE_LANG");
        if (lang is not ("go" or "python" or "node" or "dotnet"))
        {
            throw new ArgumentException("PROBE_LANG must be go, python, node or dotnet");
        }

        var system = Required("PROBE_SYSTEM");
        if (system is not ("kafka" or "rabbitmq"))
        {
            throw new ArgumentException("PROBE_SYSTEM must be kafka or rabbitmq");
        }

        var role = Required("PROBE_ROLE");
        if (role is not ("producer" or "producer-off" or "consumer" or "linkonly" or "ring"))
        {
            throw new ArgumentException("PROBE_ROLE must be producer, producer-off, consumer, linkonly or ring");
        }

        var run = Required("PROBE_RUN");
        if (!Name.IsMatch(run))
        {
            throw new ArgumentException("PROBE_RUN must be 1-64 characters of [a-z0-9-]");
        }

        var ring = role == "ring";
        var prefix = ring ? "" : Env("PROBE_PREFIX", $"mq.{run}.{lang}");
        var ringPrefix = ring ? Env("PROBE_RING_PREFIX", $"mq.{run}.ring") : "";
        int? ringIn = ring ? OptionalIndex("PROBE_RING_IN") : null;
        int? ringOut = ring ? OptionalIndex("PROBE_RING_OUT") : null;
        int? ringStart = ring ? OptionalIndex("PROBE_RING_START") : null;
        if (ring && ringIn is null)
        {
            throw new ArgumentException("PROBE_RING_IN must be set for the ring role");
        }

        var peers = Env("PROBE_RING_PEERS", "").Split(new[] { ' ', ',' }, StringSplitOptions.RemoveEmptyEntries);
        if (peers.Any(p => !Name.IsMatch(p)))
        {
            throw new ArgumentException("PROBE_RING_PEERS must list names of [a-z0-9-]");
        }

        var kafka = system == "kafka";
        var consumes = role is "consumer" or "linkonly" or "ring";
        return new ProbeSettings(
            lang, system, role, run, prefix,
            TimeSpan.FromSeconds(Positive("PROBE_DELAY_S", "40")),
            TimeSpan.FromSeconds(Positive("PROBE_TIMEOUT_S", "240")),
            TimeSpan.FromSeconds(Positive("PROBE_LINGER_S", "6")),
            Env("PROBE_SYNC_DIR", "/sync"),
            kafka ? Required("KAFKA_BOOTSTRAP") : "",
            kafka && consumes ? Required("KAFKA_GROUP") : "",
            kafka ? "" : Required("RABBITMQ_HOST"),
            kafka ? 0 : Port("RABBITMQ_PORT"),
            kafka ? "" : Required("RABBITMQ_USER"),
            kafka ? "" : Required("RABBITMQ_PASSWORD"),
            kafka ? "" : Required("RABBITMQ_VHOST"),
            ringPrefix, ringIn, ringOut, ringStart,
            ring ? Positive("PROBE_RING_MESSAGES", "2") : 0,
            peers);
    }

    private static string Env(string name, string fallback)
        => Environment.GetEnvironmentVariable(name) is { Length: > 0 } value ? value : fallback;

    private static string Required(string name)
        => Environment.GetEnvironmentVariable(name) is { Length: > 0 } value ? value : throw new ArgumentException($"{name} is not set");

    private static int Positive(string name, string fallback)
    {
        if (!int.TryParse(Env(name, fallback), NumberStyles.None, CultureInfo.InvariantCulture, out var n) || n <= 0)
        {
            throw new ArgumentException($"{name} must be a positive whole number");
        }

        return n;
    }

    private static int Port(string name)
    {
        var n = Positive(name, "5672");
        return n <= 65535 ? n : throw new ArgumentException($"{name} must be in 1-65535");
    }

    private static int? OptionalIndex(string name)
    {
        var text = Environment.GetEnvironmentVariable(name);
        if (string.IsNullOrEmpty(text))
        {
            return null;
        }

        if (!int.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out var n) || n > 99)
        {
            throw new ArgumentException($"{name} must be empty or a ring index");
        }

        return n;
    }
}

/// <summary>An expected handler failure: <c>error.type</c> comes from the D15 override in <c>Exception.Data</c>.</summary>
internal sealed class ProbeCaseException : Exception
{
    public ProbeCaseException(string errorType)
        : base("probe handler failure for an expected case")
    {
        ErrorType = errorType;
        Data[Failures.ErrorTypeKey] = errorType;
    }

    public string ErrorType { get; }
}

/// <summary>One probe process: the role's work, its counters and its failures.</summary>
internal sealed class Probe
{
    public const string Scope = "mq-probe";
    private const string RootSpan = "mq.probe";
    private const string StepSpan = "mq.probe.step";
    private const string RingSpan = "mq.probe.ring";
    private const string CaseHeader = "x-probe-case";
    private const string SecretHeader = "x-probe-secret";
    private const string SecretHeaderValue = "parity-secret-header";
    private const string SecretPayload = "parity-secret-payload";
    private const string KafkaKey = "parity-secret-key";
    private const int BigPayloadBytes = 4096;

    private static readonly ActivitySource Source = new(Scope);

    private readonly ProbeSettings _s;
    private readonly object _gate = new();
    private readonly Dictionary<string, Dictionary<string, int>> _seen = new(StringComparer.Ordinal);
    private int _failures;

    public Probe(ProbeSettings settings) => _s = settings;

    public int Failures => Volatile.Read(ref _failures);

    public static void Log(string line) => Console.Out.WriteLine("mqprobe: " + line);

    public void Fail(string line)
    {
        Interlocked.Increment(ref _failures);
        Log("FAIL " + line);
    }

    public Task RunAsync(CancellationToken ct) => (_s.System, _s.Role) switch
    {
        ("kafka", "producer") => KafkaProducerAsync(off: false, ct),
        ("kafka", "producer-off") => KafkaProducerAsync(off: true, ct),
        ("kafka", "consumer") => KafkaConsumerAsync(_s.Prefix + ".main", linkOnly: false, "consumer-ready", MainCases("ok-acks0"), ct),
        ("kafka", "linkonly") => KafkaConsumerAsync(_s.Prefix + ".linkonly", linkOnly: true, "linkonly-ready", Cases(("linkonly", 2)), ct),
        ("kafka", "ring") => KafkaRingAsync(ct),
        ("rabbitmq", "producer") => RabbitProducerAsync(off: false, ct),
        ("rabbitmq", "producer-off") => RabbitProducerAsync(off: true, ct),
        ("rabbitmq", "consumer") => RabbitConsumerAsync(ct),
        ("rabbitmq", "linkonly") => RabbitLinkOnlyAsync(ct),
        _ => RabbitRingAsync(ct),
    };

    // ---- shared pieces ----

    private static Dictionary<string, int> Cases(params (string Case, int Count)[] cases)
        => cases.ToDictionary(c => c.Case, c => c.Count, StringComparer.Ordinal);

    /// <summary>The 7 messages of a main queue/topic: ok x3, fail, delayed, unsampled and the system's own case.</summary>
    private static Dictionary<string, int> MainCases(string own)
        => Cases(("ok", 3), ("fail", 1), (own, 1), ("delayed", 1), ("unsampled", 1));

    private static byte[] Utf8(string text) => Encoding.UTF8.GetBytes(text);

    /// <summary>The JSON payload; the big case is padded with spaces to 4096 bytes.</summary>
    private static byte[] Payload(string kase, bool big = false)
    {
        var json = "{\"case\":\"" + kase + "\",\"secret\":\"" + SecretPayload + "\"}";
        return Utf8(big ? json.PadRight(BigPayloadBytes, ' ') : json);
    }

    private void Seen(string stream, string kase)
    {
        lock (_gate)
        {
            if (!_seen.TryGetValue(stream, out var cases))
            {
                cases = new Dictionary<string, int>(StringComparer.Ordinal);
                _seen[stream] = cases;
            }

            cases[kase] = cases.TryGetValue(kase, out var n) ? n + 1 : 1;
        }
    }

    private int Total(string stream)
    {
        lock (_gate)
        {
            return _seen.TryGetValue(stream, out var cases) ? cases.Values.Sum() : 0;
        }
    }

    /// <summary>Compares what <paramref name="stream"/> processed with the expected cases.</summary>
    private void Verify(string stream, Dictionary<string, int> expected)
    {
        Dictionary<string, int> got;
        lock (_gate)
        {
            got = _seen.TryGetValue(stream, out var cases) ? new Dictionary<string, int>(cases, StringComparer.Ordinal) : new();
        }

        var keys = expected.Keys.Union(got.Keys, StringComparer.Ordinal).Order(StringComparer.Ordinal);
        foreach (var key in keys)
        {
            var want = expected.TryGetValue(key, out var w) ? w : 0;
            var have = got.TryGetValue(key, out var h) ? h : 0;
            if (want != have)
            {
                Fail($"stream={stream} case={key} processed={have} want={want}");
            }
        }
    }

    /// <summary>The handler outcome shared by every system and role (contract "Handler outcomes").</summary>
    private async Task HandleAsync(string kase, CancellationToken ct)
    {
        switch (kase)
        {
            case "ok" or "ok-acks0" or "linkonly" or "ring" or "rpc-reply":
                return;
            case "fail":
                throw new ProbeCaseException("ProbeHandlerError");
            case "unsampled":
                throw new ProbeCaseException("ProbeUnsampledError");
            case "delayed":
                await Task.Delay(_s.Delay, ct);
                return;
            default:
                Fail($"unexpected case={(kase.Length <= 32 ? kase : "?")}");
                return;
        }
    }

    private string SyncPath(string file) => Path.Combine(_s.SyncDir, file);

    private void Touch(string file)
    {
        File.Create(SyncPath(file)).Dispose();
        Log($"ready file={file}");
    }

    private async Task WaitFilesAsync(IEnumerable<string> files, CancellationToken ct)
    {
        var names = files.ToArray();
        while (!names.All(f => File.Exists(SyncPath(f))))
        {
            await Task.Delay(200, ct);
        }
    }

    private static async Task WaitUntilAsync(Func<bool> done, CancellationToken ct)
    {
        while (!done())
        {
            await Task.Delay(200, ct);
        }
    }

    private Task LingerAsync(CancellationToken ct) => Task.Delay(_s.Linger, ct);

    /// <summary>The root span of a producer run (no parent).</summary>
    private Activity? StartRoot()
    {
        Activity.Current = null;
        var root = Source.StartActivity(RootSpan, ActivityKind.Internal, default(ActivityContext));
        root?.SetTag("probe.lang", _s.Lang);
        root?.SetTag("probe.system", _s.System);
        return root;
    }

    /// <summary>One step under its span; an unexpected error is a probe failure, the run goes on.</summary>
    private async Task StepAsync(string name, Func<Task> body)
    {
        using var step = Source.StartActivity(StepSpan, ActivityKind.Internal);
        step?.SetTag("probe.step", name);
        try
        {
            await body();
            Log($"step={name} done");
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            Fail($"step={name} error={ex.GetType().Name}");
        }
    }

    // ---- Kafka ----

    private Dictionary<string, string> KafkaProducerConfig(bool noAck) => new(StringComparer.Ordinal)
    {
        ["bootstrap.servers"] = _s.KafkaBootstrap,
        // acks=0 is Confluent.Kafka's Acks.None.
        ["acks"] = noAck ? "0" : "all",
        ["enable.idempotence"] = "false",
        // No compression: the 4096-byte case must reach the broker's 1024-byte limit as it is.
        ["compression.type"] = "none",
    };

    private Dictionary<string, string> KafkaConsumerConfig() => new(StringComparer.Ordinal)
    {
        ["bootstrap.servers"] = _s.KafkaBootstrap,
        ["group.id"] = _s.KafkaGroup,
        ["auto.offset.reset"] = "earliest",
        ["enable.auto.commit"] = "false",
    };

    private static Message<string?, byte[]> KafkaMessage(string kase, bool big = false) => new()
    {
        Key = KafkaKey,
        Value = Payload(kase, big),
        Headers = new Confluent.Kafka.Headers { { CaseHeader, Utf8(kase) }, { SecretHeader, Utf8(SecretHeaderValue) } },
    };

    private static string KafkaCase(ConsumeResult<string?, byte[]> result)
        => result.Message?.Headers?.LastOrDefault(h => h.Key == CaseHeader) is { } header ? Encoding.UTF8.GetString(header.GetValueBytes()) : "";

    private static async Task KafkaSendAsync(IProducer<string?, byte[]> producer, string topic, string kase, CancellationToken ct, bool big = false)
    {
        await producer.ProduceAsync(topic, KafkaMessage(kase, big), ct);
        Log($"sent topic={topic} case={kase}");
    }

    private void KafkaFlush(IProducer<string?, byte[]> producer)
    {
        if (producer.Flush(TimeSpan.FromSeconds(15)) > 0)
        {
            Fail("producer flush left messages queued");
        }
    }

    private async Task KafkaProducerAsync(bool off, CancellationToken ct)
    {
        await WaitFilesAsync(new[] { "consumer-ready", "linkonly-ready" }, ct);
        var main = _s.Prefix + ".main";
        using var producer = new OtelHelperProducerBuilder<string?, byte[]>(KafkaProducerConfig(noAck: false)).Build();
        if (off)
        {
            using (StartRoot())
            {
                await StepAsync("unsampled", () => KafkaSendAsync(producer, main, "unsampled", ct));
            }
        }
        else
        {
            using var noAck = new OtelHelperProducerBuilder<string?, byte[]>(KafkaProducerConfig(noAck: true)).Build();
            using (StartRoot())
            {
                await StepAsync("send", async () =>
                {
                    for (var i = 0; i < 3; i++)
                    {
                        await KafkaSendAsync(producer, main, "ok", ct);
                    }
                });
                await StepAsync("fail", () => KafkaSendAsync(producer, main, "fail", ct));
                await StepAsync("acks0", () => KafkaSendAsync(noAck, main, "ok-acks0", ct));
                await StepAsync("linkonly", async () =>
                {
                    for (var i = 0; i < 2; i++)
                    {
                        await KafkaSendAsync(producer, _s.Prefix + ".linkonly", "linkonly", ct);
                    }
                });
                await StepAsync("broker_error", async () =>
                {
                    try
                    {
                        await KafkaSendAsync(producer, _s.Prefix + ".big", "big", ct, big: true);
                        Fail("step=broker_error the oversized send succeeded");
                    }
                    catch (ProduceException<string?, byte[]> ex)
                    {
                        Log($"step=broker_error expected error={ex.Error.Code}");
                    }
                });
                await StepAsync("delayed", () => KafkaSendAsync(producer, main, "delayed", ct));
            }

            KafkaFlush(noAck);
        }

        KafkaFlush(producer);
        await LingerAsync(ct);
    }

    private async Task KafkaConsumerAsync(string topic, bool linkOnly, string readyFile, Dictionary<string, int> expected, CancellationToken ct)
    {
        var ready = false;
        using var consumer = new OtelHelperConsumerBuilder<string?, byte[]>(KafkaConsumerConfig(), new KafkaOptions { LinkOnly = linkOnly })
            .SetPartitionsAssignedHandler((_, _) =>
            {
                if (!ready)
                {
                    ready = true;
                    Touch(readyFile);
                }
            })
            .Build();
        consumer.Subscribe(topic);
        var target = expected.Values.Sum();
        while (Total(topic) < target)
        {
            ct.ThrowIfCancellationRequested();
            var result = consumer.Consume(TimeSpan.FromMilliseconds(500));
            if (result is null || result.IsPartitionEOF)
            {
                continue;
            }

            await KafkaProcessAsync(consumer, result, topic, (_, token) => HandleAsync(KafkaCase(result), token), ct);
        }

        Verify(topic, expected);
        await LingerAsync(ct);
        consumer.Close();
    }

    /// <summary>One message through the helper's process wrapper, then its commit.</summary>
    private async Task KafkaProcessAsync(IConsumer<string?, byte[]> consumer, ConsumeResult<string?, byte[]> result, string topic,
        Func<ConsumeResult<string?, byte[]>, CancellationToken, Task> handler, CancellationToken ct)
    {
        var kase = KafkaCase(result);
        try
        {
            await consumer.ProcessAsync(result, handler, null, ct);
            Log($"processed topic={topic} case={kase} outcome=ok");
        }
        catch (ProbeCaseException ex)
        {
            Log($"processed topic={topic} case={kase} outcome=expected-error error.type={ex.ErrorType}");
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            Fail($"processed topic={topic} case={kase} error={ex.GetType().Name}");
        }

        Seen(topic, kase);
        consumer.Commit(result);
    }

    private async Task KafkaRingAsync(CancellationToken ct)
    {
        var inTopic = $"{_s.RingPrefix}.{_s.RingIn}";
        string? outTopic = _s.RingOut is { } o ? $"{_s.RingPrefix}.{o}" : null;
        using var producer = new OtelHelperProducerBuilder<string?, byte[]>(KafkaProducerConfig(noAck: false)).Build();
        var ready = false;
        using var consumer = new OtelHelperConsumerBuilder<string?, byte[]>(KafkaConsumerConfig())
            .SetPartitionsAssignedHandler((_, _) =>
            {
                if (!ready)
                {
                    ready = true;
                    Touch("ring-ready-" + _s.Lang);
                }
            })
            .Build();
        consumer.Subscribe(inTopic);
        var started = _s.RingStart is null;
        while (Total(inTopic) < _s.RingMessages)
        {
            ct.ThrowIfCancellationRequested();
            if (!started && ready && _s.RingPeers.All(p => File.Exists(SyncPath("ring-ready-" + p))))
            {
                started = true;
                await RingStartAsync(topic => KafkaSendAsync(producer, topic, "ring", ct));
            }

            var result = consumer.Consume(TimeSpan.FromMilliseconds(500));
            if (result is null || result.IsPartitionEOF)
            {
                continue;
            }

            await KafkaProcessAsync(consumer, result, inTopic, async (r, token) =>
            {
                await HandleAsync(KafkaCase(r), token);
                if (outTopic is not null)
                {
                    await KafkaSendAsync(producer, outTopic, "ring", token);
                }
            }, ct);
        }

        Verify(inTopic, Cases(("ring", _s.RingMessages)));
        KafkaFlush(producer);
        await LingerAsync(ct);
        consumer.Close();
    }

    /// <summary>The ring starter: each message under its own root span.</summary>
    private async Task RingStartAsync(Func<string, Task> send)
    {
        var topic = $"{_s.RingPrefix}.{_s.RingStart}";
        for (var i = 1; i <= _s.RingMessages; i++)
        {
            Activity.Current = null;
            using var root = Source.StartActivity(RingSpan, ActivityKind.Internal, default(ActivityContext));
            root?.SetTag("probe.ring.message", i);
            await send(topic);
        }
    }

    // ---- RabbitMQ ----

    private async Task<(ConnectionFactory Factory, IConnection Connection)> RabbitConnectAsync(CancellationToken ct)
    {
        var factory = new ConnectionFactory
        {
            HostName = _s.RabbitHost,
            Port = _s.RabbitPort,
            UserName = _s.RabbitUser,
            Password = _s.RabbitPassword,
            VirtualHost = _s.RabbitVhost,
        }.UseOtelHelper();
        var limit = DateTime.UtcNow.AddSeconds(60);
        while (true)
        {
            try
            {
                return (factory, await factory.CreateConnectionAsync(ct));
            }
            catch (BrokerUnreachableException) when (DateTime.UtcNow < limit)
            {
                Log("broker not reachable yet");
                await Task.Delay(TimeSpan.FromSeconds(2), ct);
            }
        }
    }

    private static Task<IChannel> ConfirmChannelAsync(IConnection connection)
        => connection.CreateOtelHelperChannelAsync(new CreateChannelOptions(true, true));

    private static async Task RabbitPublishAsync(IChannel channel, string exchange, string routingKey, string kase,
        string? replyTo = null, string? correlationId = null)
    {
        var properties = new BasicProperties
        {
            Headers = new Dictionary<string, object?> { [CaseHeader] = kase, [SecretHeader] = SecretHeaderValue },
            ReplyTo = replyTo,
            CorrelationId = correlationId,
        };
        await channel.PublishAsync(exchange, routingKey, false, properties, Payload(kase));
        Log($"published exchange={(exchange.Length == 0 ? "(default)" : exchange)} routing_key={routingKey} case={kase}");
    }

    private static string RabbitCase(IReadOnlyBasicProperties? properties)
    {
        if (properties?.Headers is { } headers && headers.TryGetValue(CaseHeader, out var value))
        {
            return value switch
            {
                byte[] bytes => Encoding.UTF8.GetString(bytes),
                string text => text,
                _ => "",
            };
        }

        return "";
    }

    /// <summary>
    /// The helper's consumer decorator over the probe's handler, inside the settling consumer: the handler's
    /// expected failure ends the process span with the error, then the delivery is nacked without requeue.
    /// </summary>
    private SettlingConsumer RabbitConsumer(IChannel channel, string queue, Func<ulong, IReadOnlyBasicProperties, CancellationToken, Task> handler,
        RabbitMQProcessOptions? options = null, string? stream = null)
        => new(this, new OtelHelperAsyncConsumer(new ProbeConsumer(channel, handler), queue, options), stream ?? queue);

    private static async Task DisposeQuietlyAsync(IChannel channel)
    {
        try
        {
            await channel.DisposeAsync();
        }
        catch (Exception ex) when (ex is OperationInterruptedException or ObjectDisposedException)
        {
            // The broker or the probe already closed it.
        }
    }

    private async Task RabbitProducerAsync(bool off, CancellationToken ct)
    {
        await WaitFilesAsync(new[] { "consumer-ready", "linkonly-ready" }, ct);
        var main = _s.Prefix + ".main";
        var (_, connection) = await RabbitConnectAsync(ct);
        await using (connection)
        {
            var publisher = await ConfirmChannelAsync(connection);
            try
            {
                if (off)
                {
                    using (StartRoot())
                    {
                        await StepAsync("unsampled", () => RabbitPublishAsync(publisher, "", main, "unsampled"));
                    }
                }
                else
                {
                    await RabbitProducerStepsAsync(connection, publisher, main, ct);
                }

                await LingerAsync(ct);
            }
            finally
            {
                await DisposeQuietlyAsync(publisher);
            }
        }
    }

    private async Task RabbitProducerStepsAsync(IConnection connection, IChannel publisher, string main, CancellationToken ct)
    {
        var replyChannel = await connection.CreateOtelHelperChannelAsync();
        try
        {
            using (StartRoot())
            {
                await StepAsync("send", async () =>
                {
                    for (var i = 0; i < 3; i++)
                    {
                        await RabbitPublishAsync(publisher, "", main, "ok");
                    }
                });
                await StepAsync("fail", () => RabbitPublishAsync(publisher, "", main, "fail"));
                await StepAsync("nack", () => RabbitPublishAsync(publisher, "", main, "nack"));
                await StepAsync("rpc", async () =>
                {
                    // A server-named exclusive auto-delete queue, consumed through the helper (anonymous).
                    var replyQueue = (await replyChannel.QueueDeclareAsync("", durable: false, exclusive: true, autoDelete: true)).QueueName;
                    var correlationId = Guid.NewGuid().ToString("N");
                    await replyChannel.BasicConsumeAsync(replyQueue, false, RabbitConsumer(replyChannel, replyQueue, async (tag, properties, token) =>
                    {
                        var kase = RabbitCase(properties);
                        if (kase != "rpc-reply" || properties.CorrelationId != correlationId)
                        {
                            Fail($"reply case={(kase.Length <= 32 ? kase : "?")} or correlation id not the request's");
                        }

                        await replyChannel.BasicAckAsync(tag, false, token);
                    }, new RabbitMQProcessOptions { Anonymous = true }, stream: "(reply)"));
                    await RabbitPublishAsync(publisher, "", _s.Prefix + ".rpc", "rpc", replyQueue, correlationId);
                    using var wait = CancellationTokenSource.CreateLinkedTokenSource(ct);
                    wait.CancelAfter(TimeSpan.FromSeconds(30));
                    try
                    {
                        await WaitUntilAsync(() => Total("(reply)") >= 1, wait.Token);
                    }
                    catch (OperationCanceledException) when (!ct.IsCancellationRequested)
                    {
                        throw new TimeoutException("no reply processed within 30 s");
                    }
                });
                await StepAsync("linkonly", async () =>
                {
                    for (var i = 0; i < 2; i++)
                    {
                        await RabbitPublishAsync(publisher, "", _s.Prefix + ".linkonly", "linkonly");
                    }
                });
                await StepAsync("broker_error", async () =>
                {
                    var channel = await ConfirmChannelAsync(connection);
                    try
                    {
                        await RabbitPublishAsync(channel, _s.Prefix + ".no-such-exchange", main, "ok");
                        Fail("step=broker_error the publish to a missing exchange succeeded");
                    }
                    catch (Exception ex) when (ex is OperationInterruptedException or PublishException)
                    {
                        var code = ex is OperationInterruptedException { ShutdownReason: { } reason } ? reason.ReplyCode.ToString(CultureInfo.InvariantCulture) : "-";
                        Log($"step=broker_error expected error={ex.GetType().Name} reply_code={code}");
                    }
                    finally
                    {
                        await DisposeQuietlyAsync(channel);
                    }
                });
                await StepAsync("closed_channel", async () =>
                {
                    var channel = await connection.CreateOtelHelperChannelAsync();
                    try
                    {
                        await channel.CloseAsync();
                        await RabbitPublishAsync(channel, "", main, "ok");
                        Fail("step=closed_channel the publish on a closed channel succeeded");
                    }
                    catch (OperationInterruptedException ex)
                    {
                        Log($"step=closed_channel expected error={ex.GetType().Name}");
                    }
                    finally
                    {
                        await DisposeQuietlyAsync(channel);
                    }
                });
                await StepAsync("delayed", () => RabbitPublishAsync(publisher, "", main, "delayed"));
            }

            Verify("(reply)", Cases(("rpc-reply", 1)));
        }
        finally
        {
            await DisposeQuietlyAsync(replyChannel);
        }
    }

    private async Task RabbitConsumerAsync(CancellationToken ct)
    {
        var main = _s.Prefix + ".main";
        var rpc = _s.Prefix + ".rpc";
        var dlq = _s.Prefix + ".dlq";
        var (factory, connection) = await RabbitConnectAsync(ct);
        await using (connection)
        {
            var mainChannel = await connection.CreateOtelHelperChannelAsync();
            var rpcChannel = await connection.CreateOtelHelperChannelAsync();
            var replyPublisher = await ConfirmChannelAsync(connection);
            try
            {
                await mainChannel.QueueDeclareAsync(dlq, durable: true, exclusive: false, autoDelete: false);
                await mainChannel.QueueDeclareAsync(main, durable: true, exclusive: false, autoDelete: false,
                    arguments: new Dictionary<string, object?> { ["x-dead-letter-exchange"] = "", ["x-dead-letter-routing-key"] = dlq });
                await mainChannel.QueueDeclareAsync(_s.Prefix + ".linkonly", durable: true, exclusive: false, autoDelete: false);
                await mainChannel.QueueDeclareAsync(rpc, durable: true, exclusive: false, autoDelete: false);

                // The missing queue is never declared: no point for it, one diagnostics line.
                using var gauge = RabbitMQQueueDepth.Register(connection, factory.VirtualHost, new[] { dlq, _s.Prefix + ".missing" });

                await mainChannel.BasicQosAsync(0, 1, false);
                await rpcChannel.BasicQosAsync(0, 1, false);
                await mainChannel.BasicConsumeAsync(main, false, RabbitConsumer(mainChannel, main, async (tag, properties, token) =>
                {
                    var kase = RabbitCase(properties);
                    if (kase == "nack")
                    {
                        // Settled inside the process span through the package: settlement=nack, no error.
                        await mainChannel.NackAsync(tag, false, false, token);
                        return;
                    }

                    await HandleAsync(kase, ct);
                    await mainChannel.BasicAckAsync(tag, false, token);
                }));
                await rpcChannel.BasicConsumeAsync(rpc, false, RabbitConsumer(rpcChannel, rpc, async (tag, properties, token) =>
                {
                    var kase = RabbitCase(properties);
                    if (kase == "rpc" && properties.ReplyTo is { Length: > 0 } replyTo)
                    {
                        await RabbitPublishAsync(replyPublisher, "", replyTo, "rpc-reply", correlationId: properties.CorrelationId);
                    }
                    else
                    {
                        Fail($"rpc request case={(kase.Length <= 32 ? kase : "?")} or no reply_to");
                    }

                    await rpcChannel.BasicAckAsync(tag, false, token);
                }));
                Touch("consumer-ready");

                await WaitUntilAsync(() => Total(main) >= 7 && Total(rpc) >= 1, ct);
                Verify(main, MainCases("nack"));
                Verify(rpc, Cases(("rpc", 1)));
                // The gauge exports the final DLQ depth (3) during the linger.
                await LingerAsync(ct);
            }
            finally
            {
                await DisposeQuietlyAsync(replyPublisher);
                await DisposeQuietlyAsync(rpcChannel);
                await DisposeQuietlyAsync(mainChannel);
            }
        }
    }

    private async Task RabbitLinkOnlyAsync(CancellationToken ct)
    {
        var queue = _s.Prefix + ".linkonly";
        var (_, connection) = await RabbitConnectAsync(ct);
        await using (connection)
        {
            var channel = await connection.CreateOtelHelperChannelAsync();
            try
            {
                await channel.QueueDeclareAsync(queue, durable: true, exclusive: false, autoDelete: false);
                await channel.BasicQosAsync(0, 1, false);
                await channel.BasicConsumeAsync(queue, false, RabbitConsumer(channel, queue, async (tag, properties, token) =>
                {
                    await HandleAsync(RabbitCase(properties), ct);
                    await channel.BasicAckAsync(tag, false, token);
                }, new RabbitMQProcessOptions { LinkOnly = true }));
                Touch("linkonly-ready");
                await WaitUntilAsync(() => Total(queue) >= 2, ct);
                Verify(queue, Cases(("linkonly", 2)));
                await LingerAsync(ct);
            }
            finally
            {
                await DisposeQuietlyAsync(channel);
            }
        }
    }

    private async Task RabbitRingAsync(CancellationToken ct)
    {
        var inQueue = $"{_s.RingPrefix}.{_s.RingIn}";
        string? outQueue = _s.RingOut is { } o ? $"{_s.RingPrefix}.{o}" : null;
        var (_, connection) = await RabbitConnectAsync(ct);
        await using (connection)
        {
            var channel = await connection.CreateOtelHelperChannelAsync();
            var publisher = await ConfirmChannelAsync(connection);
            try
            {
                await channel.QueueDeclareAsync(inQueue, durable: true, exclusive: false, autoDelete: false);
                if (outQueue is not null)
                {
                    await channel.QueueDeclareAsync(outQueue, durable: true, exclusive: false, autoDelete: false);
                }

                await channel.BasicQosAsync(0, 1, false);
                await channel.BasicConsumeAsync(inQueue, false, RabbitConsumer(channel, inQueue, async (tag, properties, token) =>
                {
                    await HandleAsync(RabbitCase(properties), ct);
                    if (outQueue is not null)
                    {
                        await RabbitPublishAsync(publisher, "", outQueue, "ring");
                    }

                    await channel.BasicAckAsync(tag, false, token);
                }));
                Touch("ring-ready-" + _s.Lang);
                if (_s.RingStart is not null)
                {
                    await WaitFilesAsync(_s.RingPeers.Select(p => "ring-ready-" + p), ct);
                    await RingStartAsync(queue => RabbitPublishAsync(publisher, "", queue, "ring"));
                }

                await WaitUntilAsync(() => Total(inQueue) >= _s.RingMessages, ct);
                Verify(inQueue, Cases(("ring", _s.RingMessages)));
                await LingerAsync(ct);
            }
            finally
            {
                await DisposeQuietlyAsync(publisher);
                await DisposeQuietlyAsync(channel);
            }
        }
    }

    /// <summary>
    /// Wraps the helper's <see cref="OtelHelperAsyncConsumer"/>: after the process span ended with an expected
    /// handler failure, nacks the delivery without requeue (it dead-letters); counts every processed delivery.
    /// </summary>
    private sealed class SettlingConsumer : IAsyncBasicConsumer
    {
        private readonly Probe _probe;
        private readonly OtelHelperAsyncConsumer _decorated;
        private readonly string _stream;

        public SettlingConsumer(Probe probe, OtelHelperAsyncConsumer decorated, string stream)
        {
            _probe = probe;
            _decorated = decorated;
            _stream = stream;
        }

        public IChannel? Channel => _decorated.Channel;

        public Task HandleBasicCancelAsync(string consumerTag, CancellationToken cancellationToken = default)
            => _decorated.HandleBasicCancelAsync(consumerTag, cancellationToken);

        public Task HandleBasicCancelOkAsync(string consumerTag, CancellationToken cancellationToken = default)
            => _decorated.HandleBasicCancelOkAsync(consumerTag, cancellationToken);

        public Task HandleBasicConsumeOkAsync(string consumerTag, CancellationToken cancellationToken = default)
            => _decorated.HandleBasicConsumeOkAsync(consumerTag, cancellationToken);

        public async Task HandleBasicDeliverAsync(string consumerTag, ulong deliveryTag, bool redelivered, string exchange, string routingKey,
            IReadOnlyBasicProperties properties, ReadOnlyMemory<byte> body, CancellationToken cancellationToken = default)
        {
            var kase = RabbitCase(properties);
            var nack = false;
            try
            {
                await _decorated.HandleBasicDeliverAsync(consumerTag, deliveryTag, redelivered, exchange, routingKey, properties, body, cancellationToken);
                Log($"processed queue={_stream} case={kase} outcome=ok");
            }
            catch (ProbeCaseException ex)
            {
                Log($"processed queue={_stream} case={kase} outcome=expected-error error.type={ex.ErrorType}");
                nack = true;
            }
            catch (Exception ex)
            {
                _probe.Fail($"processed queue={_stream} case={kase} error={ex.GetType().Name}");
                nack = true;
            }

            if (nack && Channel is { } channel)
            {
                try
                {
                    await channel.BasicNackAsync(deliveryTag, false, false, CancellationToken.None);
                }
                catch (Exception ex) when (ex is OperationInterruptedException or ObjectDisposedException)
                {
                    _probe.Fail($"nack queue={_stream} error={ex.GetType().Name}");
                }
            }

            _probe.Seen(_stream, kase);
        }

        public Task HandleChannelShutdownAsync(object channel, ShutdownEventArgs reason)
            => _decorated.HandleChannelShutdownAsync(channel, reason);
    }

    /// <summary>The probe's own consumer: a plain callback per delivery, exceptions propagate to the decorator.</summary>
    private sealed class ProbeConsumer : IAsyncBasicConsumer
    {
        private readonly Func<ulong, IReadOnlyBasicProperties, CancellationToken, Task> _handler;

        public ProbeConsumer(IChannel channel, Func<ulong, IReadOnlyBasicProperties, CancellationToken, Task> handler)
        {
            Channel = channel;
            _handler = handler;
        }

        public IChannel? Channel { get; }

        public Task HandleBasicCancelAsync(string consumerTag, CancellationToken cancellationToken = default) => Task.CompletedTask;

        public Task HandleBasicCancelOkAsync(string consumerTag, CancellationToken cancellationToken = default) => Task.CompletedTask;

        public Task HandleBasicConsumeOkAsync(string consumerTag, CancellationToken cancellationToken = default) => Task.CompletedTask;

        public Task HandleBasicDeliverAsync(string consumerTag, ulong deliveryTag, bool redelivered, string exchange, string routingKey,
            IReadOnlyBasicProperties properties, ReadOnlyMemory<byte> body, CancellationToken cancellationToken = default)
            => _handler(deliveryTag, properties, cancellationToken);

        public Task HandleChannelShutdownAsync(object channel, ShutdownEventArgs reason) => Task.CompletedTask;
    }
}
