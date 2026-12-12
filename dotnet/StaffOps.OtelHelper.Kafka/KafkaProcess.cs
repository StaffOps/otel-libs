using System.Diagnostics;
using Confluent.Kafka;
using OpenTelemetry;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// The CONSUMER span <c>process {topic}</c> around an application handler (specs/messaging-instrumentation
    /// MQ2, MQ3, MQ4, MQ6, MQ7, MQ9–MQ12, MQ15; design MQ-D8, MQ-D11, MQ-D14). The creation context and baggage
    /// come from the message headers (global propagator, last header of a key wins). By default the span is a
    /// child of the creation context and links to it, then to the ambient span when that one is valid and
    /// different; with link-only it keeps the ambient span (or a root) as the parent and links to the creation
    /// context; without a valid creation context it is a child of the ambient span. The handler runs with the
    /// span current and the extracted baggage as <see cref="Baggage.Current"/>.
    /// <c>messaging.client.consumed.messages</c> is counted at start and <c>messaging.process.duration</c>
    /// recorded at the end, both with the span current. A handler exception sets ERROR without description and
    /// the D15 <c>error.type</c>, and writes one failure record (category <c>StaffOps.OtelHelper.Failure</c>)
    /// in the span's context, sampled or not; the caller's cancellation leaves the span Unset. A call for the
    /// same message inside a running one runs the handler in the running span.
    /// </summary>
    internal static class KafkaProcess
    {
        internal const string ContribNamespace = "OpenTelemetry.Instrumentation.ConfluentKafka.";

        private static readonly KafkaOptions Defaults = new();

        /// <summary>The message a running process span belongs to (a nested call reuses the span).</summary>
        private static readonly AsyncLocal<object?> Processing = new();

        internal static Task RunAsync<TKey, TValue>(KafkaClientInfo client, KafkaOptions? options, ConsumeResult<TKey, TValue> result,
            Func<ConsumeResult<TKey, TValue>, CancellationToken, Task> handler, KafkaProcessOptions? perCall, CancellationToken cancellationToken)
        {
            ArgumentNullException.ThrowIfNull(result);
            ArgumentNullException.ThrowIfNull(handler);
            if (!ReferenceEquals(Processing.Value, result))
            {
                return RunCoreAsync(client, options ?? Defaults, result, handler, perCall, cancellationToken);
            }

            // A nested call runs the handler in the running span; a synchronous throw becomes a faulted task, as
            // from the async path.
            try
            {
                return handler(result, cancellationToken);
            }
            catch (Exception e)
            {
                return Task.FromException(e);
            }
        }

        internal static void Run<TKey, TValue>(KafkaClientInfo client, KafkaOptions? options, ConsumeResult<TKey, TValue> result,
            Action<ConsumeResult<TKey, TValue>> handler, KafkaProcessOptions? perCall)
        {
            ArgumentNullException.ThrowIfNull(result);
            ArgumentNullException.ThrowIfNull(handler);
            if (ReferenceEquals(Processing.Value, result))
            {
                handler(result);
                return;
            }

            var scope = Scope.Begin(client, options ?? Defaults, result, perCall);
            try
            {
                handler(result);
            }
            catch (Exception e)
            {
                scope.End(e, CancellationToken.None);
                throw;
            }

            scope.End(null, CancellationToken.None);
        }

        /// <summary>One line, once per sink: a consumer of the ConfluentKafka contrib was given to the helper (MQ17).</summary>
        internal static void WarnIfContrib(object consumer)
        {
            if (consumer.GetType().FullName?.StartsWith(ContribNamespace, StringComparison.Ordinal) == true)
            {
                KafkaTelemetry.Sink.ReportOnce("kafka-contrib-consumer", DiagnosticLevel.Warn,
                    "Kafka: a consumer built with the OpenTelemetry.Instrumentation.ConfluentKafka contrib was given to the helper; its own spans are not removed (build it with OtelHelperConsumerBuilder instead)",
                    ("package", "OpenTelemetry.Instrumentation.ConfluentKafka"));
            }
        }

        /// <summary>One line per sink: the baggage slot is not available, so handlers run without the message's baggage.</summary>
        internal static void ReportNoBaggage()
        {
            try
            {
                KafkaTelemetry.Sink.ReportOnce("kafka-baggage-slot", DiagnosticLevel.Warn,
                    "Kafka: the OpenTelemetry baggage slot \"" + Tracing.BaggageIsolation.Slot + "\" was not found, so a process handler cannot get a Baggage.Current of its own: the handler runs without the message's baggage (the span and its links are unchanged)");
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }

        private static async Task RunCoreAsync<TKey, TValue>(KafkaClientInfo client, KafkaOptions options, ConsumeResult<TKey, TValue> result,
            Func<ConsumeResult<TKey, TValue>, CancellationToken, Task> handler, KafkaProcessOptions? perCall, CancellationToken cancellationToken)
        {
            var scope = Scope.Begin(client, options, result, perCall);
            try
            {
                await handler(result, cancellationToken).ConfigureAwait(false);
            }
            catch (Exception e)
            {
                scope.End(e, cancellationToken);
                throw;
            }

            scope.End(null, cancellationToken);
        }

        /// <summary>The state of one process span, from its start to its end.</summary>
        private sealed class Scope
        {
            private readonly Activity? _activity;
            private readonly long _start;
            private readonly string? _topic;
            private readonly string? _destination;
            private readonly bool _isTemplate;
            private readonly KafkaClientInfo _client;
            private readonly object? _baggageHolder;
            private readonly bool _baggageChanged;
            private readonly object? _previousProcessing;

            private Scope(Activity? activity, string? topic, string? destination, bool isTemplate, KafkaClientInfo client,
                object? baggageHolder, bool baggageChanged, object? previousProcessing)
            {
                _activity = activity;
                _start = Stopwatch.GetTimestamp();
                _topic = topic;
                _destination = destination;
                _isTemplate = isTemplate;
                _client = client;
                _baggageHolder = baggageHolder;
                _baggageChanged = baggageChanged;
                _previousProcessing = previousProcessing;
            }

            internal static Scope Begin<TKey, TValue>(KafkaClientInfo client, KafkaOptions options, ConsumeResult<TKey, TValue> result, KafkaProcessOptions? perCall)
            {
                object? baggageHolder = null;
                var previousProcessing = Processing.Value;
                Activity? activity = null;
                string? topic = null;
                string? destination = null;
                var isTemplate = false;
                var baggageChanged = false;
                try
                {
                    topic = result.Topic;
                    var message = result.Message;
                    var extracted = KafkaHeaders.Extract(message?.Headers);
                    var creation = extracted.ActivityContext;
                    var ambient = Activity.Current?.Context ?? default;
                    var linkOnly = perCall?.LinkOnly ?? options.LinkOnly;
                    ActivityContext parent = default;
                    var links = new List<ActivityLink>();
                    if (KafkaMessaging.IsValid(creation))
                    {
                        links.Add(new ActivityLink(creation));
                        if (!linkOnly)
                        {
                            parent = creation;
                            if (KafkaMessaging.IsValid(ambient) && (ambient.TraceId != creation.TraceId || ambient.SpanId != creation.SpanId))
                            {
                                links.Add(new ActivityLink(ambient));
                            }
                        }
                    }

                    links.AddRange(KafkaMessaging.ValidLinks(perCall?.Links));
                    (destination, isTemplate) = options.Destination(topic);
                    var tags = new List<KeyValuePair<string, object?>>
                    {
                        new(KafkaTelemetry.SystemName, KafkaTelemetry.SystemKafka),
                        new(KafkaTelemetry.OperationName, KafkaTelemetry.Process),
                        new(KafkaTelemetry.OperationType, KafkaTelemetry.Process),
                    };
                    if (topic is not null)
                    {
                        tags.Add(new(KafkaTelemetry.DestinationName, topic));
                    }

                    if (isTemplate)
                    {
                        tags.Add(new(KafkaTelemetry.DestinationTemplate, destination));
                    }

                    if (client.Group is not null)
                    {
                        tags.Add(new(KafkaTelemetry.ConsumerGroup, client.Group));
                    }

                    if (result.Partition.Value >= 0)
                    {
                        tags.Add(new(KafkaTelemetry.PartitionId, result.Partition.Value.ToString(System.Globalization.CultureInfo.InvariantCulture)));
                    }

                    if (result.Offset.Value >= 0)
                    {
                        tags.Add(new(KafkaTelemetry.Offset, result.Offset.Value));
                    }

                    KafkaSend.AddRecordTags(tags, client, options, message is null ? null : (object?)message.Key, message is not null && message.Value is null);
                    // The handler's own Baggage.Current (MQ6, design MQ-D7): never written into the holder the caller
                    // and concurrent flows share; fail safe, without the message's baggage, when it cannot be isolated.
                    if (extracted.Baggage.Count > 0)
                    {
                        if (Tracing.BaggageIsolation.TryEnter(extracted.Baggage, out baggageHolder))
                        {
                            baggageChanged = true;
                        }
                        else
                        {
                            ReportNoBaggage();
                        }
                    }

                    activity = KafkaTelemetry.Source.StartActivity(KafkaTelemetry.SpanName(KafkaTelemetry.Process, destination),
                        ActivityKind.Consumer, parent, tags, links.Count > 0 ? links : null);
                    Processing.Value = result;
                }
                catch (Exception e)
                {
                    KafkaTelemetry.Contained("process-start", e);
                }

                var scope = new Scope(activity, topic, destination, isTemplate, client, baggageHolder, baggageChanged, previousProcessing);
                try
                {
                    KafkaTelemetry.ConsumedMessages.Add(1, scope.Points(null));
                }
                catch (Exception e)
                {
                    KafkaTelemetry.Contained("process-start", e);
                }

                return scope;
            }

            /// <summary>
            /// Applies the handler's outcome, writes the failure record and the duration point with the span
            /// current, ends the span and puts the baggage and the nested-call marker back.
            /// </summary>
            internal void End(Exception? exception, CancellationToken cancellationToken)
            {
                var saved = Activity.Current;
                var swapped = false;
                try
                {
                    // A handler that left another activity current must not move the record or the exemplar.
                    if (_activity is { IsStopped: false } && !ReferenceEquals(saved, _activity))
                    {
                        Activity.Current = _activity;
                        swapped = true;
                    }

                    string? errorType = null;
                    if (exception is not null && !IsCancellation(exception, cancellationToken))
                    {
                        errorType = ErrorTypeOf(exception);
                        if (_activity is not null)
                        {
                            _activity.SetTag(KafkaTelemetry.ErrorType, errorType);
                            _activity.SetStatus(ActivityStatusCode.Error);
                        }

                        Failures.WriteRecord(exception, errorType, _activity, markingStack: false, new KeyValuePair<string, object?>[]
                        {
                            new(KafkaTelemetry.SystemName, KafkaTelemetry.SystemKafka),
                            new(KafkaTelemetry.DestinationName, _topic),
                            new(KafkaTelemetry.OperationName, KafkaTelemetry.Process),
                            new(KafkaTelemetry.ErrorType, errorType),
                        });
                    }

                    KafkaTelemetry.ProcessDuration.Record(Stopwatch.GetElapsedTime(_start).TotalSeconds, Points(errorType));
                }
                catch (Exception e)
                {
                    KafkaTelemetry.Contained("process-end", e);
                }
                finally
                {
                    _activity?.Stop();
                    if (swapped)
                    {
                        KafkaTelemetry.RestoreCurrent(saved);
                    }

                    if (_baggageChanged)
                    {
                        Tracing.BaggageIsolation.Exit(_baggageHolder);
                    }

                    Processing.Value = _previousProcessing;
                }
            }

            /// <summary>
            /// The caller's cancellation (MQ11, design MQ-D11 item 1): a cancellation by the D15 rule, and, when
            /// the caller passed a token that can be cancelled, that token cancelled. Anything else, a timeout
            /// included, is a failure.
            /// </summary>
            private static bool IsCancellation(Exception exception, CancellationToken cancellationToken)
                => Failures.IsCancellation(exception) && (!cancellationToken.CanBeCanceled || cancellationToken.IsCancellationRequested);

            private static string ErrorTypeOf(Exception exception)
            {
                try
                {
                    return Failures.ErrorTypeOf(exception);
                }
                catch (Exception)
                {
                    return KafkaErrorNames.Other;
                }
            }

            /// <summary>The attributes of a process point (MQ-D14), a new list per call.</summary>
            private TagList Points(string? errorType)
            {
                var tags = new TagList
                {
                    { KafkaTelemetry.SystemName, KafkaTelemetry.SystemKafka },
                    { KafkaTelemetry.OperationName, KafkaTelemetry.Process },
                };
                if (_destination is not null)
                {
                    tags.Add(_isTemplate ? KafkaTelemetry.DestinationTemplate : KafkaTelemetry.DestinationName, _destination);
                }

                if (_client.Group is not null)
                {
                    tags.Add(KafkaTelemetry.ConsumerGroup, _client.Group);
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
}
