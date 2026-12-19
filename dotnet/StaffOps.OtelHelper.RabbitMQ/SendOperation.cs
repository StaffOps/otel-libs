using System.Diagnostics;
using OpenTelemetry;
using OpenTelemetry.Context.Propagation;
using RabbitMQ.Client;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// One publish span between its start and its end (specs/messaging-instrumentation MQ2, MQ3, MQ5, MQ6, MQ8–MQ11;
    /// design MQ-D6, MQ-D7, MQ-D9–MQ-D11, MQ-D14, MQ-D24). Started and finished inside the async
    /// <c>PublishAsync</c> method, so the changes it makes to <see cref="Activity.Current"/> never reach the caller.
    /// </summary>
    internal sealed class SendOperation
    {
        private readonly Activity? _activity;
        private readonly long _startTimestamp;
        private readonly string _template;
        private readonly ServerAddress? _server;

        private SendOperation(Activity? activity, long startTimestamp, string template, ServerAddress? server, BasicProperties properties)
        {
            _activity = activity;
            _startTimestamp = startTimestamp;
            _template = template;
            _server = server;
            Properties = properties;
        }

        /// <summary>The properties to publish: a copy of the caller's, with a copied header dictionary carrying the injected context.</summary>
        internal BasicProperties Properties { get; }

        /// <summary>
        /// Starts the PRODUCER span <c>publish {template}</c> (the template is the scope's, else the exchange; for the
        /// default exchange the routing key, or <c>amq.default</c> for an empty key, an <c>amq.gen-</c> queue or
        /// <c>amq.rabbitmq.reply-to</c>) and builds the properties to publish.
        /// </summary>
        internal static SendOperation Start(IChannel channel, string exchange, string routingKey, IReadOnlyBasicProperties? properties)
        {
            var template = RabbitMQMessaging.CurrentTemplate ?? RabbitMQTelemetry.SendTemplate(exchange, routingKey);
            var server = ChannelRegistry.Find(channel)?.Address;

            var parent = default(ActivityContext);
            var injectBaggage = Baggage.Current;
            var links = new List<ActivityLink>();
            if (RabbitMQMessaging.CurrentOutbox is { } outbox)
            {
                if (RabbitMQTelemetry.IsValid(outbox.Relay))
                {
                    links.Add(new ActivityLink(outbox.Relay));
                }

                if (RabbitMQTelemetry.IsValid(outbox.Stored))
                {
                    parent = outbox.Stored;
                }

                injectBaggage = outbox.Baggage;
            }

            links.AddRange(RabbitMQMessaging.CurrentLinks);

            var tags = new List<KeyValuePair<string, object?>>(12)
            {
                new(RabbitMQTelemetry.SystemName, RabbitMQTelemetry.SystemRabbitMQ),
                new(RabbitMQTelemetry.OperationName, RabbitMQTelemetry.Publish),
                new(RabbitMQTelemetry.OperationType, RabbitMQTelemetry.Send),
                new(RabbitMQTelemetry.DestinationName, RabbitMQTelemetry.SendDestination(exchange, routingKey)),
                new(RabbitMQTelemetry.DestinationTemplate, template),
            };
            if (routingKey.Length > 0)
            {
                tags.Add(new(RabbitMQTelemetry.RoutingKey, routingKey));
            }

            var messageId = properties?.MessageId;
            if (!string.IsNullOrEmpty(messageId))
            {
                tags.Add(new(RabbitMQTelemetry.MessageId, messageId));
            }

            var correlationId = properties?.CorrelationId;
            if (!string.IsNullOrEmpty(correlationId))
            {
                tags.Add(new(RabbitMQTelemetry.ConversationId, correlationId));
            }

            server?.AddTo(tags);

            var start = Stopwatch.GetTimestamp();
            Activity? activity = null;
            try
            {
                // A default parent context means Activity.Current (the application's span, or a root).
                activity = RabbitMQTelemetry.Source.StartActivity(RabbitMQTelemetry.SpanName(RabbitMQTelemetry.Publish, template),
                    ActivityKind.Producer, parent, tags, links);
            }
            catch (Exception ex)
            {
                RabbitMQTelemetry.Contained("publish-start", ex);
            }

            // MQ6: the send span's context (the stored context, else the current one, when no listener created a span).
            var injected = activity?.Context ?? (RabbitMQTelemetry.IsValid(parent) ? parent : Activity.Current?.Context ?? default);
            return new SendOperation(activity, start, template, server, CopyWithContext(properties, injected, injectBaggage));
        }

        /// <summary>
        /// A copy of <paramref name="properties"/> whose headers are a copy of the caller's, without the propagator's
        /// fields, plus what the global propagator injects (MQ6: no stale <c>traceparent</c> left, other headers kept,
        /// the caller's dictionary untouched). Headers stay null when there were none and nothing is injected.
        /// </summary>
        internal static BasicProperties CopyWithContext(IReadOnlyBasicProperties? properties, ActivityContext context, Baggage baggage)
        {
            var copy = properties is null ? new BasicProperties() : new BasicProperties(properties);
            var headers = properties?.Headers is { } original
                ? new Dictionary<string, object?>(original, StringComparer.Ordinal)
                : new Dictionary<string, object?>(StringComparer.Ordinal);
            try
            {
                var propagator = Propagators.DefaultTextMapPropagator;
                if (propagator.Fields is { } fields)
                {
                    foreach (var field in fields)
                    {
                        headers.Remove(field);
                    }
                }

                propagator.Inject<IDictionary<string, object?>>(new PropagationContext(context, baggage), headers, RabbitMQTelemetry.SetHeader);
            }
            catch (Exception ex)
            {
                RabbitMQTelemetry.Contained("publish-inject", ex);
            }

            copy.Headers = properties?.Headers is null && headers.Count == 0 ? null : headers;
            return copy;
        }

        /// <summary>
        /// Ends the span once: Unset on success or on the caller's cancellation, ERROR with <c>error.type</c>
        /// otherwise (MQ11; no description, no event). The duration and the sent count are recorded while the span is
        /// current, so an exemplar names it (MQ10). Never throws.
        /// </summary>
        internal void Finish(Exception? exception, CancellationToken callerToken)
        {
            try
            {
                string? errorType = null;
                if (exception is not null && !RabbitMQTelemetry.IsCallerCancellation(exception, callerToken))
                {
                    errorType = RabbitMQTelemetry.SendErrorType(exception);
                }

                var elapsed = Stopwatch.GetElapsedTime(_startTimestamp);
                if (_activity is not null && errorType is not null)
                {
                    _activity.SetTag(RabbitMQTelemetry.ErrorType, errorType);
                    _activity.SetStatus(ActivityStatusCode.Error);
                }

                if (_activity is not null && !_activity.IsStopped)
                {
                    _activity.SetEndTime(_activity.StartTimeUtc + elapsed);
                    Activity.Current = _activity;
                }

                var duration = new TagList
                {
                    { RabbitMQTelemetry.SystemName, RabbitMQTelemetry.SystemRabbitMQ },
                    { RabbitMQTelemetry.OperationName, RabbitMQTelemetry.Publish },
                    { RabbitMQTelemetry.OperationType, RabbitMQTelemetry.Send },
                    { RabbitMQTelemetry.DestinationTemplate, _template },
                };
                _server?.AddTo(ref duration);
                var sent = new TagList
                {
                    { RabbitMQTelemetry.SystemName, RabbitMQTelemetry.SystemRabbitMQ },
                    { RabbitMQTelemetry.OperationName, RabbitMQTelemetry.Publish },
                    { RabbitMQTelemetry.DestinationTemplate, _template },
                };
                _server?.AddTo(ref sent);
                if (errorType is not null)
                {
                    duration.Add(RabbitMQTelemetry.ErrorType, errorType);
                    sent.Add(RabbitMQTelemetry.ErrorType, errorType);
                }

                RabbitMQTelemetry.OperationDuration.Record(elapsed.TotalSeconds, duration);
                RabbitMQTelemetry.SentMessages.Add(1, sent);
            }
            catch (Exception ex)
            {
                RabbitMQTelemetry.Contained("publish-end", ex);
            }
            finally
            {
                try
                {
                    _activity?.Stop();
                }
                catch (Exception ex)
                {
                    RabbitMQTelemetry.Contained("publish-stop", ex);
                }
            }
        }
    }
}
