using System.Diagnostics;
using System.Diagnostics.Metrics;
using System.Globalization;
using System.Text;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Logging;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// The package's scope, its <see cref="ActivitySource"/> and <see cref="Meter"/>, the four messaging
    /// instruments and the semantic-convention keys (v1.45, specs/messaging-instrumentation MQ2–MQ4, MQ10,
    /// MQ16; design MQ-D4, MQ-D14, MQ-D16). The keys are local constants, so no semantic-conventions package is
    /// referenced and no pre-v1.45 key exists here.
    /// </summary>
    internal static class KafkaTelemetry
    {
        internal const string ScopeName = "StaffOps.OtelHelper.Kafka";
        internal const string SchemaUrl = "https://opentelemetry.io/schemas/1.45.0";

        internal const string SystemName = "messaging.system.name";
        internal const string OperationName = "messaging.operation.name";
        internal const string OperationType = "messaging.operation.type";
        internal const string DestinationName = "messaging.destination.name";
        internal const string DestinationTemplate = "messaging.destination.template";
        internal const string PartitionId = "messaging.destination.partition.id";
        internal const string ConsumerGroup = "messaging.consumer.group.name";
        internal const string ClientId = "messaging.client.id";
        internal const string Offset = "kafka.offset";
        internal const string Tombstone = "kafka.message.tombstone";
        internal const string MessageKeyAttribute = "kafka.message.key";
        internal const string ServerAddress = "server.address";
        internal const string ServerPort = "server.port";
        internal const string ErrorType = "error.type";

        internal const string OperationDurationName = "messaging.client.operation.duration";
        internal const string SentMessagesName = "messaging.client.sent.messages";
        internal const string ConsumedMessagesName = "messaging.client.consumed.messages";
        internal const string ProcessDurationName = "messaging.process.duration";

        internal const string SystemKafka = "kafka";
        internal const string Send = "send";
        internal const string Process = "process";

        internal const int DefaultPort = 9092;
        internal const int MaxKeyCodePoints = 256;

        /// <summary>The package version (the scope version), without build metadata.</summary>
        internal static readonly string? Version = HelperVersion.Of(typeof(KafkaTelemetry).Assembly);

        /// <summary>The semconv advisory buckets of the two duration histograms (SC45/messaging-metrics.md).</summary>
        internal static readonly double[] Buckets = { 0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10 };

        /// <summary>The source of every send and process span; the OTLP exporter writes its schema URL (MQ-D16, checked at core-1.21.0).</summary>
        internal static readonly ActivitySource Source = new(new ActivitySourceOptions(ScopeName) { Version = Version, TelemetrySchemaUrl = SchemaUrl });

        /// <summary>The meter of the four instruments.</summary>
        internal static readonly Meter Meter = new(new MeterOptions(ScopeName) { Version = Version, TelemetrySchemaUrl = SchemaUrl });

        internal static readonly Histogram<double> OperationDuration = Meter.CreateHistogram<double>(OperationDurationName, "s",
            "Duration of messaging operation initiated by a producer or consumer client.", null,
            new InstrumentAdvice<double> { HistogramBucketBoundaries = Buckets });

        internal static readonly Counter<long> SentMessages = Meter.CreateCounter<long>(SentMessagesName, "{message}",
            "Number of messages producer attempted to send to the broker.");

        internal static readonly Counter<long> ConsumedMessages = Meter.CreateCounter<long>(ConsumedMessagesName, "{message}",
            "Number of messages that were delivered to the application.");

        internal static readonly Histogram<double> ProcessDuration = Meter.CreateHistogram<double>(ProcessDurationName, "s",
            "Duration of processing operation.", null,
            new InstrumentAdvice<double> { HistogramBucketBoundaries = Buckets });

        private static readonly UTF8Encoding StrictUtf8 = new(encoderShouldEmitUTF8Identifier: false, throwOnInvalidBytes: true);

        /// <summary>The container's diagnostics sink (the process's failure channel), else the fallback sink.</summary>
        internal static IOtelHelperDiagnostics Sink => FailureChannel.Current?.Diagnostics ?? OtelHelperDiagnostics.Fallback;

        /// <summary>"{operation} {destination}", or the operation alone without a destination (MQ-D6).</summary>
        internal static string SpanName(string operation, string? destination)
            => string.IsNullOrEmpty(destination) ? operation : operation + " " + destination;

        /// <summary>
        /// <c>kafka.message.key</c> of a key (MQ15, MQ-D15): a <see cref="string"/> or valid UTF-8 bytes, cut to
        /// its first 256 code points without splitting one; null for a null key, bytes that are not UTF-8, a
        /// string with a lone surrogate (not encodable as UTF-8) or any other key type.
        /// </summary>
        internal static string? MessageKey(object? key)
        {
            string? text;
            switch (key)
            {
                case string s:
                    text = s;
                    break;
                case byte[] bytes:
                    try
                    {
                        text = StrictUtf8.GetString(bytes);
                    }
                    catch (ArgumentException)
                    {
                        return null;
                    }

                    break;
                default:
                    return null;
            }

            var count = 0;
            for (var i = 0; i < text.Length;)
            {
                if (count == MaxKeyCodePoints)
                {
                    return text[..i];
                }

                if (char.IsSurrogatePair(text, i))
                {
                    i += 2;
                }
                else if (char.IsSurrogate(text[i]))
                {
                    return null;
                }
                else
                {
                    i++;
                }

                count++;
            }

            return text;
        }

        /// <summary>
        /// Puts <paramref name="saved"/> back as <see cref="Activity.Current"/> (design MQ-D24 restore rule):
        /// clear first, then set it only when it is not null and not stopped. The runtime refuses a stopped
        /// activity (<c>Activity.ValidateSetCurrent</c>), so restoring one unconditionally would leave the
        /// activity <c>Stop()</c> just made current.
        /// </summary>
        internal static void RestoreCurrent(Activity? saved)
        {
            Activity.Current = null;
            if (saved is not null && !saved.IsStopped)
            {
                Activity.Current = saved;
            }
        }

        /// <summary>
        /// Reports, once per sink and site, that the package contained an exception of its own (or of an
        /// application callback it wraps) and wrote less telemetry. Only the exception's type is printed.
        /// </summary>
        internal static void Contained(string site, Exception exception)
        {
            try
            {
                Sink.ReportOnce("kafka-contained:" + site, DiagnosticLevel.Warn,
                    "Kafka: the helper's instrumentation contained a failure and wrote less telemetry",
                    ("site", site), ("error", exception.GetType().Name));
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }

        internal static string Text(long value) => value.ToString(CultureInfo.InvariantCulture);
    }

    /// <summary>
    /// The diagnostics line of an outbox scope entered with a stored map that holds no valid trace context
    /// (MQ8; design MQ-D9 item 4, owner ruling 2026-12-12): the first occurrence of a reason writes its line at
    /// once; later ones are counted and written at most once per reason every five minutes, with the count since
    /// the last line. The map's values are never printed. Process-wide, as in Go and Python.
    /// </summary>
    internal static class KafkaOutboxDiagnostics
    {
        internal const string MissingTraceparent = "missing traceparent";
        internal const string MalformedTraceparent = "malformed traceparent";

        internal static readonly TimeSpan Interval = TimeSpan.FromMinutes(5);

        private static readonly object Gate = new();
        private static readonly Dictionary<string, State> States = new(StringComparer.Ordinal);

        /// <summary>The clock of the lines (tests replace it).</summary>
        internal static TimeProvider Clock { get; set; } = TimeProvider.System;

        /// <summary>Counts one occurrence of <paramref name="reason"/> and writes a line when one is due.</summary>
        internal static void Note(string reason)
        {
            long count;
            lock (Gate)
            {
                if (!States.TryGetValue(reason, out var state))
                {
                    state = new State();
                    States[reason] = state;
                }

                state.Count++;
                var now = Clock.GetTimestamp();
                if (state.Written && Clock.GetElapsedTime(state.Last, now) < Interval)
                {
                    return;
                }

                count = state.Count;
                state.Count = 0;
                state.Last = now;
                state.Written = true;
            }

            try
            {
                KafkaTelemetry.Sink.Report(DiagnosticLevel.Warn,
                    "Kafka: an outbox scope's stored map holds no valid trace context; its sends are children of the current context",
                    ("reason", reason), ("count", KafkaTelemetry.Text(count)));
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }

        internal static void ResetForTests()
        {
            lock (Gate)
            {
                States.Clear();
            }

            Clock = TimeProvider.System;
        }

        private sealed class State
        {
            public long Count;
            public long Last;
            public bool Written;
        }
    }
}
