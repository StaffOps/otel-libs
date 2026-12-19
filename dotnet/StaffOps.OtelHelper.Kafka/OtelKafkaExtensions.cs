using System.Diagnostics;
using Confluent.Kafka;
using Microsoft.Extensions.DependencyInjection;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// Kafka (Confluent.Kafka 2.11 or later) instrumentation as an opt-in subpackage
    /// (specs/messaging-instrumentation, design MQ-D2, MQ-D3, MQ-D16, MQ-D17). The spans are the helper's own,
    /// under the scope <c>StaffOps.OtelHelper.Kafka</c> with the schema URL of semantic conventions 1.45.0: a
    /// PRODUCER span <c>send {topic}</c> per send of a producer built with
    /// <see cref="OtelHelperProducerBuilder{TKey, TValue}"/>, and a CONSUMER span <c>process {topic}</c> per
    /// handler run by <see cref="ProcessAsync{TKey, TValue}"/> / <see cref="Process{TKey, TValue}"/>. A producer
    /// built with a plain <see cref="ProducerBuilder{TKey, TValue}"/> gives no span and propagates nothing. The
    /// ConfluentKafka contrib package is not used.
    /// </summary>
    public static class OtelKafkaExtensions
    {
        /// <summary>The scope (<c>ActivitySource</c> and <c>Meter</c> name) of the spans and metrics.</summary>
        public const string ScopeName = KafkaTelemetry.ScopeName;

        /// <summary>The <c>ActivitySource</c> of the ConfluentKafka contrib package, which the helper never subscribes.</summary>
        internal const string ContribSource = "OpenTelemetry.Instrumentation.ConfluentKafka";

        private static readonly object GuardGate = new();
        private static ActivityListener? s_guard;

        /// <summary>
        /// Adds the scope <c>StaffOps.OtelHelper.Kafka</c> to <c>AddOtelHelper</c>'s additional sources and meters,
        /// so its spans and the four messaging metrics (<c>messaging.client.operation.duration</c>,
        /// <c>messaging.client.sent.messages</c>, <c>messaging.client.consumed.messages</c>,
        /// <c>messaging.process.duration</c>; recorded sampled or not) follow the helper's signal switches, and
        /// starts the guard that writes one diagnostics line when the ConfluentKafka contrib's source emits spans
        /// in the process (the helper never subscribes it). It configures no client: build producers with
        /// <see cref="OtelHelperProducerBuilder{TKey, TValue}"/> and consumers with
        /// <see cref="OtelHelperConsumerBuilder{TKey, TValue}"/>. Call <c>AddOtelHelper</c> too.
        /// </summary>
        /// <param name="services">The service collection.</param>
        /// <returns><paramref name="services"/>.</returns>
        public static IServiceCollection AddOtelHelperKafka(this IServiceCollection services)
        {
            ArgumentNullException.ThrowIfNull(services);

            // PostConfigure: after every Configure, so an application that replaces the lists in a later
            // Configure<TelemetryOptions> does not drop the scope.
            services.PostConfigure<TelemetryOptions>(options =>
            {
                options.AdditionalActivitySources ??= new();
                options.AdditionalMeters ??= new();
                if (!options.AdditionalActivitySources.Contains(ScopeName))
                {
                    options.AdditionalActivitySources.Add(ScopeName);
                }

                if (!options.AdditionalMeters.Contains(ScopeName))
                {
                    options.AdditionalMeters.Add(ScopeName);
                }
            });

            StartGuard();
            return services;
        }

        /// <summary>
        /// Runs <paramref name="handler"/> for <paramref name="result"/> inside a CONSUMER span
        /// <c>process {topic}</c> and returns its task; the handler's exception is rethrown unchanged
        /// (specs/messaging-instrumentation MQ2, MQ6, MQ7, MQ9–MQ12):
        /// <list type="bullet">
        /// <item>the creation context and baggage come from the message headers through the global propagator
        /// (the last header of a key wins); the handler runs with the span current and that baggage as
        /// <c>Baggage.Current</c>;</item>
        /// <item>by default the span is a child of the creation context and links to it, then to the span current
        /// at the call when that one is valid and different; with link-only (<see cref="KafkaOptions.LinkOnly"/>,
        /// or <see cref="KafkaProcessOptions.LinkOnly"/> per call) it is a child of the current span (a root
        /// without one) and links to the creation context; without a valid creation context it is a child of
        /// the current span, without a creation link; extra links follow;</item>
        /// <item>with a consumer built by <see cref="OtelHelperConsumerBuilder{TKey, TValue}"/> the span and
        /// metrics carry its group, configured client id and configured broker address, and the span the key
        /// when its options record keys; any other consumer gives none of them;</item>
        /// <item>a handler exception sets status ERROR without description and <c>error.type</c> (the
        /// <c>otel.error_type</c> override of <c>Exception.Data</c>, else the full type name) and writes one
        /// failure record (category <c>StaffOps.OtelHelper.Failure</c>) in the span's context, sampled or not;
        /// an <c>OperationCanceledException</c> with <paramref name="cancellationToken"/> cancelled leaves the
        /// span Unset with no record.</item>
        /// </list>
        /// A call for the same result inside a running one runs the handler in the running span.
        /// </summary>
        /// <typeparam name="TKey">The message key type.</typeparam>
        /// <typeparam name="TValue">The message value type.</typeparam>
        /// <param name="consumer">The consumer the result came from.</param>
        /// <param name="result">The consumed message.</param>
        /// <param name="handler">The application's handler; it gets <paramref name="cancellationToken"/>.</param>
        /// <param name="options">Per-call link mode and extra links.</param>
        /// <param name="cancellationToken">The caller's token.</param>
        /// <returns>The handler's task.</returns>
        /// <exception cref="ArgumentNullException"><paramref name="consumer"/>, <paramref name="result"/> or <paramref name="handler"/> is null.</exception>
        public static Task ProcessAsync<TKey, TValue>(this IConsumer<TKey, TValue> consumer, ConsumeResult<TKey, TValue> result,
            Func<ConsumeResult<TKey, TValue>, CancellationToken, Task> handler, KafkaProcessOptions? options = null,
            CancellationToken cancellationToken = default)
        {
            ArgumentNullException.ThrowIfNull(consumer);
            var (client, kafkaOptions) = Of(consumer);
            return KafkaProcess.RunAsync(client, kafkaOptions, result, handler, options, cancellationToken);
        }

        /// <summary>The synchronous form of <see cref="ProcessAsync{TKey, TValue}"/>; any cancellation of the D15 rule leaves the span Unset.</summary>
        /// <typeparam name="TKey">The message key type.</typeparam>
        /// <typeparam name="TValue">The message value type.</typeparam>
        /// <param name="consumer">The consumer the result came from.</param>
        /// <param name="result">The consumed message.</param>
        /// <param name="handler">The application's handler.</param>
        /// <param name="options">Per-call link mode and extra links.</param>
        /// <exception cref="ArgumentNullException"><paramref name="consumer"/>, <paramref name="result"/> or <paramref name="handler"/> is null.</exception>
        public static void Process<TKey, TValue>(this IConsumer<TKey, TValue> consumer, ConsumeResult<TKey, TValue> result,
            Action<ConsumeResult<TKey, TValue>> handler, KafkaProcessOptions? options = null)
        {
            ArgumentNullException.ThrowIfNull(consumer);
            var (client, kafkaOptions) = Of(consumer);
            KafkaProcess.Run(client, kafkaOptions, result, handler, options);
        }

        private static (KafkaClientInfo Client, KafkaOptions? Options) Of(object consumer)
        {
            if (consumer is IOtelHelperKafkaConsumer helper)
            {
                return (helper.Client, helper.Options);
            }

            KafkaProcess.WarnIfContrib(consumer);
            return (KafkaClientInfo.None, null);
        }

        /// <summary>
        /// The guard of design MQ-D17: an <see cref="ActivityListener"/> on the contrib's source whose
        /// <c>Sample</c> returns <see cref="ActivitySamplingResult.None"/>, so it creates no activity by itself; it
        /// sees one only when another listener (the contrib's <c>AddConfluentKafkaInstrumentation</c>) samples it,
        /// because the runtime notifies every listener of the source (<c>ActivitySource.NotifyActivityStart</c>,
        /// runtime v11.0.0). One process-wide listener.
        /// </summary>
        internal static void StartGuard()
        {
            lock (GuardGate)
            {
                if (s_guard is not null)
                {
                    return;
                }

                s_guard = new ActivityListener
                {
                    ShouldListenTo = source => source.Name == ContribSource,
                    Sample = static (ref ActivityCreationOptions<ActivityContext> _) => ActivitySamplingResult.None,
                    SampleUsingParentId = static (ref ActivityCreationOptions<string> _) => ActivitySamplingResult.None,
                    ActivityStarted = static _ => WarnContribSpans(),
                };
                ActivitySource.AddActivityListener(s_guard);
            }
        }

        /// <summary>One line per sink: the contrib's spans are emitted next to the helper's (MQ17).</summary>
        internal static void WarnContribSpans()
        {
            try
            {
                KafkaTelemetry.Sink.ReportOnce("kafka-contrib-spans", DiagnosticLevel.Warn,
                    "Kafka: the OpenTelemetry.Instrumentation.ConfluentKafka contrib emits spans in this process; with the helper's producers and consumers a message can get two send or process spans and a second traceparent (remove the contrib instrumentation)",
                    ("package", ContribSource));
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }
    }
}
