using System.Diagnostics;
using Confluent.Kafka;
using OpenTelemetry;
using OpenTelemetry.Context.Propagation;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// The PRODUCER span of one send and its two metric points (specs/messaging-instrumentation MQ2–MQ4,
    /// MQ6, MQ8–MQ11; design MQ-D6, MQ-D7, MQ-D9, MQ-D10, MQ-D11, MQ-D14, MQ-D24). Started before the client
    /// call, ended exactly once: at the acknowledgement (partition and offset), the failure, or the enqueue when
    /// delivery reports are off. The metrics are recorded at the end, sampled or not, with the span current
    /// when the caller made it current, and their tag lists are built for that one call.
    /// </summary>
    internal sealed class KafkaSend
    {
        private readonly Activity? _activity;
        private readonly long _start;
        private readonly string? _destination;
        private readonly bool _isTemplate;
        private readonly KafkaClientInfo _client;
        private int _ended;

        private KafkaSend(Activity? activity, string? destination, bool isTemplate, KafkaClientInfo client)
        {
            _activity = activity;
            _start = Stopwatch.GetTimestamp();
            _destination = destination;
            _isTemplate = isTemplate;
            _client = client;
        }

        /// <summary>The span (null when no listener samples the source).</summary>
        internal Activity? Activity => _activity;

        /// <summary>
        /// Starts the send span of <paramref name="message"/> to <paramref name="topic"/> and returns it with the
        /// message to give the client: a copy whose headers carry the injected context (the caller's message and
        /// headers are not changed), or <paramref name="message"/> itself when nothing is injected. Inside an
        /// outbox scope the span is a child of the stored context (when valid) and the stored baggage is
        /// injected; the relay link and the send-links scope's links are added at start. Never throws: an
        /// internal failure gives a send without telemetry (one diagnostics line).
        /// </summary>
        internal static KafkaSend Start<TKey, TValue>(KafkaClientInfo client, KafkaOptions options, string? topic,
            Message<TKey, TValue> message, out Message<TKey, TValue> toSend)
        {
            toSend = message;
            try
            {
                var outbox = KafkaMessaging.Outbox;
                ActivityContext parent = default;
                var baggage = Baggage.Current;
                var links = new List<ActivityLink>();
                if (outbox is not null)
                {
                    if (KafkaMessaging.IsValid(outbox.Stored))
                    {
                        parent = outbox.Stored;
                        baggage = outbox.Baggage;
                    }

                    if (KafkaMessaging.IsValid(outbox.Relay))
                    {
                        links.Add(new ActivityLink(outbox.Relay));
                    }
                }

                links.AddRange(KafkaMessaging.SendLinks);
                var (destination, isTemplate) = options.Destination(topic);
                var tags = new List<KeyValuePair<string, object?>>
                {
                    new(KafkaTelemetry.SystemName, KafkaTelemetry.SystemKafka),
                    new(KafkaTelemetry.OperationName, KafkaTelemetry.Send),
                    new(KafkaTelemetry.OperationType, KafkaTelemetry.Send),
                };
                if (topic is not null)
                {
                    tags.Add(new(KafkaTelemetry.DestinationName, topic));
                }

                if (isTemplate)
                {
                    tags.Add(new(KafkaTelemetry.DestinationTemplate, destination));
                }

                AddRecordTags(tags, client, options, message.Key, message.Value is null);
                var activity = KafkaTelemetry.Source.StartActivity(KafkaTelemetry.SpanName(KafkaTelemetry.Send, destination),
                    ActivityKind.Producer, parent, tags, links.Count > 0 ? links : null);
                var context = activity?.Context ?? (KafkaMessaging.IsValid(parent) ? parent : Activity.Current?.Context ?? default);
                var headers = KafkaHeaders.Inject(new PropagationContext(context, baggage), message.Headers);
                if (!ReferenceEquals(headers, message.Headers))
                {
                    toSend = new Message<TKey, TValue> { Key = message.Key, Value = message.Value, Timestamp = message.Timestamp, Headers = headers };
                }

                return new KafkaSend(activity, destination, isTemplate, client);
            }
            catch (Exception e)
            {
                KafkaTelemetry.Contained("send-start", e);
                toSend = message;
                return new KafkaSend(null, null, false, client) { _ended = 1 };
            }
        }

        /// <summary>
        /// The attributes a send and a process span share (MQ4): the configured address, the configured client
        /// id, the tombstone flag and, with the key option, the key.
        /// </summary>
        internal static void AddRecordTags(List<KeyValuePair<string, object?>> tags, KafkaClientInfo client, KafkaOptions options, object? key, bool valueIsNull)
        {
            if (client.Host is not null)
            {
                tags.Add(new(KafkaTelemetry.ServerAddress, client.Host));
                tags.Add(new(KafkaTelemetry.ServerPort, client.Port));
            }

            if (client.ClientId is not null)
            {
                tags.Add(new(KafkaTelemetry.ClientId, client.ClientId));
            }

            if (valueIsNull)
            {
                tags.Add(new(KafkaTelemetry.Tombstone, true));
            }

            if (options.RecordMessageKey && KafkaTelemetry.MessageKey(key) is { } text)
            {
                tags.Add(new(KafkaTelemetry.MessageKeyAttribute, text));
            }
        }

        /// <summary>
        /// The broker acknowledged the record: partition and offset on the span, status Unset. A known partition
        /// with an unknown offset (acks=0: librdkafka reports <c>Offset.Unset</c>) keeps the partition only.
        /// </summary>
        internal void Acknowledged(Partition partition, Offset offset)
            => End(null, partition.Value, offset.Value);

        /// <summary>The send returned without an outcome (delivery reports off): no partition or offset.</summary>
        internal void Enqueued() => End(null, null, null);

        /// <summary>
        /// The send failed with <paramref name="exception"/>; the caller's cancellation (its token cancelled)
        /// leaves the span Unset without <c>error.type</c> (MQ11). The exception's text is never recorded.
        /// </summary>
        internal void Failed(Exception exception, CancellationToken cancellationToken)
        {
            if (cancellationToken.IsCancellationRequested && Failures.IsCancellation(exception))
            {
                End(null, null, null);
                return;
            }

            End(KafkaErrorNames.Of(exception), null, null);
        }

        /// <summary>A delivery report: its error, else its partition and offset.</summary>
        internal void Reported(Error? error, Partition partition, Offset offset)
        {
            if (error is not null && error.IsError)
            {
                End(KafkaErrorNames.Of(error), null, null);
            }
            else
            {
                Acknowledged(partition, offset);
            }
        }

        private void End(string? errorType, int? partition, long? offset)
        {
            if (Interlocked.Exchange(ref _ended, 1) == 1)
            {
                return;
            }

            try
            {
                if (_activity is not null)
                {
                    if (errorType is not null)
                    {
                        _activity.SetTag(KafkaTelemetry.ErrorType, errorType);
                        _activity.SetStatus(ActivityStatusCode.Error);
                    }
                    else if (partition is { } p && p >= 0)
                    {
                        // The partition stays when the offset is unknown (acks=0 reports Offset.Unset; MX14 review M1).
                        _activity.SetTag(KafkaTelemetry.PartitionId, p.ToString(System.Globalization.CultureInfo.InvariantCulture));
                        if (offset is { } o && o >= 0)
                        {
                            _activity.SetTag(KafkaTelemetry.Offset, o);
                        }
                    }
                }

                var duration = Points(errorType);
                duration.Add(KafkaTelemetry.OperationType, KafkaTelemetry.Send);
                KafkaTelemetry.OperationDuration.Record(Stopwatch.GetElapsedTime(_start).TotalSeconds, duration);
                KafkaTelemetry.SentMessages.Add(1, Points(errorType));
            }
            catch (Exception e)
            {
                KafkaTelemetry.Contained("send-end", e);
            }
            finally
            {
                _activity?.Stop();
            }
        }

        /// <summary>The attributes of a send point (MQ-D14), a new list per call: never changed once recorded.</summary>
        private TagList Points(string? errorType)
        {
            var tags = new TagList
            {
                { KafkaTelemetry.SystemName, KafkaTelemetry.SystemKafka },
                { KafkaTelemetry.OperationName, KafkaTelemetry.Send },
            };
            if (_destination is not null)
            {
                tags.Add(_isTemplate ? KafkaTelemetry.DestinationTemplate : KafkaTelemetry.DestinationName, _destination);
            }

            if (_client.Host is not null)
            {
                tags.Add(KafkaTelemetry.ServerAddress, _client.Host);
                tags.Add(KafkaTelemetry.ServerPort, _client.Port);
            }

            if (errorType is not null)
            {
                tags.Add(KafkaTelemetry.ErrorType, errorType);
            }

            return tags;
        }
    }
}
