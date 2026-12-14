using System.Diagnostics;
using OpenTelemetry;
using OpenTelemetry.Context;
using OpenTelemetry.Context.Propagation;
using RabbitMQ.Client;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// The process span around one handler call (specs/messaging-instrumentation MQ2, MQ5–MQ7, MQ9–MQ13; design
    /// MQ-D6, MQ-D8, MQ-D11, MQ-D12, MQ-D14). The span covers the handler from its start until its task completes,
    /// never a later acknowledgement; the helper never settles the delivery.
    /// </summary>
    internal static class ProcessOperation
    {
        internal static async Task RunAsync(IChannel? channel, RabbitMQDelivery delivery, Func<CancellationToken, Task> handler,
            RabbitMQProcessOptions? options, CancellationToken cancellationToken)
        {
            ArgumentNullException.ThrowIfNull(handler);
            if (options?.Template is { } given && string.IsNullOrWhiteSpace(given))
            {
                throw new ArgumentException("RabbitMQProcessOptions.Template must be null or a non-blank string", nameof(options));
            }

            // A wrapper inside the helper's span for the same delivery runs in that span (MQ17: no second span).
            if (ProcessState.Current is { } outer && outer.Matches(channel, delivery.DeliveryTag))
            {
                await handler(cancellationToken).ConfigureAwait(false);
                return;
            }

            // Start changes Activity.Current, Baggage.Current (a holder of this flow's own) and the process state in
            // this async method's flow only: none of it reaches the caller.
            var span = Start(channel, delivery, options);
            try
            {
                await handler(cancellationToken).ConfigureAwait(false);
            }
            catch (Exception ex)
            {
                span.Finish(ex, cancellationToken);
                throw;
            }

            span.Finish(null, cancellationToken);
        }

        /// <summary>Starts the CONSUMER span and makes it, its baggage and its settlement state current.</summary>
        private static Span Start(IChannel? channel, RabbitMQDelivery delivery, RabbitMQProcessOptions? options)
        {
            var queue = options?.Queue ?? string.Empty;
            var anonymous = (options?.Anonymous ?? false) || RabbitMQTelemetry.IsServerNamed(queue);
            var temporary = options?.Temporary ?? false;
            var queuePart = anonymous || temporary ? string.Empty : queue;
            var template = options?.Template ?? (queuePart.Length > 0 ? queuePart : null);
            var destination = RabbitMQTelemetry.ProcessDestination(delivery.Exchange, delivery.RoutingKey, queuePart);
            var linkOnly = options?.LinkOnly ?? RabbitMQTelemetry.LinkOnly;
            var state = channel is null ? null : ChannelRegistry.For(channel);
            var server = state?.Address;

            // The creation context and baggage of the message (MQ6), from a copy of its headers.
            var extracted = default(PropagationContext);
            if (delivery.Properties?.Headers is { } headers)
            {
                try
                {
                    var copy = new Dictionary<string, object?>(headers, StringComparer.Ordinal);
                    extracted = Propagators.DefaultTextMapPropagator.Extract<IDictionary<string, object?>>(default, copy, RabbitMQTelemetry.GetHeader);
                }
                catch (Exception ex)
                {
                    RabbitMQTelemetry.Contained("process-extract", ex);
                }
            }

            var creation = extracted.ActivityContext;
            var ambient = Activity.Current?.Context ?? default;
            var parent = default(ActivityContext);
            var links = new List<ActivityLink>();
            if (RabbitMQTelemetry.IsValid(creation))
            {
                links.Add(new ActivityLink(creation));
                if (!linkOnly)
                {
                    parent = creation;
                    // Another span than the creation context: trace id and span id both compared (MX14 review L6).
                    if (RabbitMQTelemetry.IsValid(ambient) && (ambient.TraceId != creation.TraceId || ambient.SpanId != creation.SpanId))
                    {
                        links.Add(new ActivityLink(ambient));
                    }
                }
            }

            links.AddRange(RabbitMQTelemetry.ValidLinks(options?.Links));

            var tags = new List<KeyValuePair<string, object?>>(16)
            {
                new(RabbitMQTelemetry.SystemName, RabbitMQTelemetry.SystemRabbitMQ),
                new(RabbitMQTelemetry.OperationName, RabbitMQTelemetry.Process),
                new(RabbitMQTelemetry.OperationType, RabbitMQTelemetry.Process),
            };
            if (destination.Length > 0)
            {
                tags.Add(new(RabbitMQTelemetry.DestinationName, destination));
            }

            if (template is not null)
            {
                tags.Add(new(RabbitMQTelemetry.DestinationTemplate, template));
            }

            if (anonymous)
            {
                tags.Add(new(RabbitMQTelemetry.DestinationAnonymous, true));
            }

            if (temporary)
            {
                tags.Add(new(RabbitMQTelemetry.DestinationTemporary, true));
            }

            if (delivery.RoutingKey.Length > 0)
            {
                tags.Add(new(RabbitMQTelemetry.RoutingKey, delivery.RoutingKey));
            }

            tags.Add(new(RabbitMQTelemetry.DeliveryTag, unchecked((long)delivery.DeliveryTag)));
            var messageId = delivery.Properties?.MessageId;
            if (!string.IsNullOrEmpty(messageId))
            {
                tags.Add(new(RabbitMQTelemetry.MessageId, messageId));
            }

            var correlationId = delivery.Properties?.CorrelationId;
            if (!string.IsNullOrEmpty(correlationId))
            {
                tags.Add(new(RabbitMQTelemetry.ConversationId, correlationId));
            }

            server?.AddTo(tags);

            var start = Stopwatch.GetTimestamp();
            Activity? activity = null;
            try
            {
                // A default parent context means Activity.Current: the ambient span with link-only, else a root.
                activity = RabbitMQTelemetry.Source.StartActivity(RabbitMQTelemetry.SpanName(RabbitMQTelemetry.Process, template),
                    ActivityKind.Consumer, parent, tags, links);
            }
            catch (Exception ex)
            {
                RabbitMQTelemetry.Contained("process-start", ex);
            }

            // The handler's flow: the extracted baggage (MQ6), the settlement state (MQ13). OpenTelemetry .NET keeps
            // Baggage.Current in a holder object shared by every flow that inherited it (Baggage.cs at core-1.21.0,
            // EnsureBaggageHolder): clearing the slot first gives this flow a holder of its own, so the extracted
            // baggage never reaches the caller or a concurrent handler. Fail safe: when the slot cannot be reset (an
            // OpenTelemetry version that renamed it), the handler runs without the message's baggage, never with it
            // written into the shared holder.
            if (extracted.Baggage.Count > 0 && !Tracing.BaggageIsolation.TryEnter(extracted.Baggage, out _))
            {
                ReportNoBaggage();
            }

            var process = new ProcessState(activity, channel, delivery.DeliveryTag);
            state?.Add(process);
            ProcessState.Current = process;
            return new Span(activity, process, state, start, template, delivery.Exchange, destination, server);
        }

        private static void ReportNoBaggage()
        {
            try
            {
                RabbitMQTelemetry.Sink.ReportOnce("rabbitmq-baggage-slot", DiagnosticLevel.Warn,
                    "RabbitMQ: the OpenTelemetry baggage slot \"" + Tracing.BaggageIsolation.Slot + "\" was not found, so a process handler cannot get a Baggage.Current of its own: the handler runs without the message's baggage (the span and its links are unchanged)");
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }

        /// <summary>One started process span.</summary>
        private sealed class Span
        {
            private readonly Activity? _activity;
            private readonly ProcessState _process;
            private readonly ChannelState? _state;
            private readonly long _start;
            private readonly string? _template;
            private readonly string _exchange;
            private readonly string _destination;
            private readonly ServerAddress? _server;

            internal Span(Activity? activity, ProcessState process, ChannelState? state, long start, string? template, string exchange,
                string destination, ServerAddress? server)
            {
                _activity = activity;
                _process = process;
                _state = state;
                _start = start;
                _template = template;
                _exchange = exchange;
                _destination = destination;
                _server = server;
            }

            /// <summary>The attributes of a process point (design MQ-D14): the template, else the exchange; never the composite name.</summary>
            private TagList MetricTags(string? errorType)
            {
                var tags = new TagList
                {
                    { RabbitMQTelemetry.SystemName, RabbitMQTelemetry.SystemRabbitMQ },
                    { RabbitMQTelemetry.OperationName, RabbitMQTelemetry.Process },
                    { RabbitMQTelemetry.DestinationTemplate, RabbitMQTelemetry.MetricDestination(_template, _exchange) },
                };
                _server?.AddTo(ref tags);
                if (errorType is not null)
                {
                    tags.Add(RabbitMQTelemetry.ErrorType, errorType);
                }

                return tags;
            }

            /// <summary>
            /// Ends the span: ERROR with the D15 <c>error.type</c> and one failure record in the span's context for a
            /// handler failure (MQ11, MQ12), Unset on success and on the caller's cancellation; then the consumed count
            /// and the process duration, recorded while the span is current (MQ10). Never throws.
            /// </summary>
            internal void Finish(Exception? exception, CancellationToken callerToken)
            {
                _state?.Remove(_process);
                _process.End();
                try
                {
                    string? errorType = null;
                    if (exception is not null && !RabbitMQTelemetry.IsCallerCancellation(exception, callerToken))
                    {
                        errorType = RabbitMQTelemetry.D15Type(exception);
                        if (_activity is not null)
                        {
                            _activity.SetTag(RabbitMQTelemetry.ErrorType, errorType);
                            _activity.SetStatus(ActivityStatusCode.Error);
                        }

                        var record = new List<KeyValuePair<string, object?>>(4) { new(RabbitMQTelemetry.SystemName, RabbitMQTelemetry.SystemRabbitMQ) };
                        if (_destination.Length > 0)
                        {
                            record.Add(new(RabbitMQTelemetry.DestinationName, _destination));
                        }

                        record.Add(new(RabbitMQTelemetry.OperationName, RabbitMQTelemetry.Process));
                        record.Add(new(RabbitMQTelemetry.ErrorType, errorType));
                        Failures.WriteRecord(exception, errorType, _activity, markingStack: false, record, RabbitMQTelemetry.ChannelOverride);
                    }

                    var elapsed = Stopwatch.GetElapsedTime(_start);
                    if (_activity is not null && !_activity.IsStopped)
                    {
                        _activity.SetEndTime(_activity.StartTimeUtc + elapsed);
                        Activity.Current = _activity;
                    }

                    // Two tag lists, each built for its point and never changed after it is recorded.
                    var consumed = MetricTags(null);
                    var duration = MetricTags(errorType);

                    RabbitMQTelemetry.ConsumedMessages.Add(1, consumed);
                    RabbitMQTelemetry.ProcessDuration.Record(elapsed.TotalSeconds, duration);
                }
                catch (Exception ex)
                {
                    RabbitMQTelemetry.Contained("process-end", ex);
                }
                finally
                {
                    try
                    {
                        _activity?.Stop();
                    }
                    catch (Exception ex)
                    {
                        RabbitMQTelemetry.Contained("process-stop", ex);
                    }
                }
            }
        }
    }
}
