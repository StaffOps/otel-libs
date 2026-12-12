using System.Diagnostics;
using Confluent.Kafka;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// A <see cref="ProducerBuilder{TKey, TValue}"/> whose <c>Build()</c> returns a producer with the
    /// helper's send spans (specs/messaging-instrumentation MQ2–MQ4, MQ6, MQ8–MQ11; design MQ-D2, MQ-D3, MQ-D24).
    /// A subclass, not an extension, because the builder's configuration is <c>internal protected</c>: the
    /// helper reads <c>bootstrap.servers</c> (the configured <c>server.address</c>), <c>client.id</c> and
    /// <c>dotnet.producer.enable.delivery.reports</c> from it. Every other builder setting works as on the base
    /// class; its handlers receive the client the base class builds.
    /// </summary>
    /// <remarks>
    /// <c>ProduceAsync</c>: the span ends when the task completes (partition and offset after the
    /// acknowledgement, ERROR with the Kafka error name on a failure). <c>Produce(…, handler)</c>: the helper
    /// always passes its own delivery handler, which ends the span and then calls the application's handler, if
    /// any, with the same report; with <c>dotnet.producer.enable.background.poll=false</c> reports arrive only in
    /// <c>Poll()</c>, so the span stays open until the application polls. With delivery reports off the span ends
    /// when the call returns, without partition or offset, and a null handler is passed through. The message
    /// given to the client (and the one in the delivery result) is a copy carrying the injected headers; the
    /// application's message and headers are not changed.
    /// </remarks>
    /// <typeparam name="TKey">The message key type.</typeparam>
    /// <typeparam name="TValue">The message value type.</typeparam>
    public class OtelHelperProducerBuilder<TKey, TValue> : ProducerBuilder<TKey, TValue>
    {
        private readonly KafkaOptions _options;

        /// <summary>A builder over <paramref name="config"/>, with the helper's <paramref name="options"/> (null: the defaults).</summary>
        /// <param name="config">The producer configuration (a <see cref="ProducerConfig"/> or any key/value list).</param>
        /// <param name="options">The helper's options, copied here.</param>
        public OtelHelperProducerBuilder(IEnumerable<KeyValuePair<string, string>> config, KafkaOptions? options = null)
            : base(config)
        {
            _options = (options ?? new KafkaOptions()).Copy();
        }

        /// <summary>Builds the client and returns it inside the helper's decorator.</summary>
        /// <returns>The instrumented producer.</returns>
        public override IProducer<TKey, TValue> Build()
        {
            var inner = base.Build();
            return new OtelHelperProducer<TKey, TValue>(inner, KafkaClientInfo.From(Config), _options);
        }
    }

    /// <summary>The producer decorator of <see cref="OtelHelperProducerBuilder{TKey, TValue}"/>.</summary>
    internal sealed class OtelHelperProducer<TKey, TValue> : IProducer<TKey, TValue>
    {
        private readonly IProducer<TKey, TValue> _inner;
        private readonly KafkaClientInfo _client;
        private readonly KafkaOptions _options;

        internal OtelHelperProducer(IProducer<TKey, TValue> inner, KafkaClientInfo client, KafkaOptions options)
        {
            _inner = inner;
            _client = client;
            _options = options;
        }

        internal IProducer<TKey, TValue> Inner => _inner;

        public Handle Handle => _inner.Handle;

        public string Name => _inner.Name;

        public Task<DeliveryResult<TKey, TValue>> ProduceAsync(string topic, Message<TKey, TValue> message, CancellationToken cancellationToken = default)
            => ProduceAsync(new TopicPartition(topic, Partition.Any), message, cancellationToken);

        public Task<DeliveryResult<TKey, TValue>> ProduceAsync(TopicPartition topicPartition, Message<TKey, TValue> message, CancellationToken cancellationToken = default)
        {
            if (topicPartition is null || message is null)
            {
                return _inner.ProduceAsync(topicPartition, message, cancellationToken);
            }

            return ProduceCoreAsync(topicPartition, message, cancellationToken);
        }

        public void Produce(string topic, Message<TKey, TValue> message, Action<DeliveryReport<TKey, TValue>>? deliveryHandler = null)
            => Produce(new TopicPartition(topic, Partition.Any), message, deliveryHandler);

        /// <summary>
        /// The send span over a fire-and-forget send (design MQ-D24, ".NET Produce(…, handler) activity
        /// lifecycle"): on the caller, <see cref="Activity.Current"/> is restored after the call; on the delivery
        /// thread, the send activity is made current for the end and the metrics, then the thread's previous
        /// activity is restored by the restore rule before the application's handler runs.
        /// </summary>
        public void Produce(TopicPartition topicPartition, Message<TKey, TValue> message, Action<DeliveryReport<TKey, TValue>>? deliveryHandler = null)
        {
            if (topicPartition is null || message is null)
            {
                _inner.Produce(topicPartition, message, deliveryHandler);
                return;
            }

            var saved = Activity.Current;
            KafkaSend? send = null;
            try
            {
                var started = KafkaSend.Start(_client, _options, topicPartition.Topic, message, out var toSend);
                send = started;
                if (_client.DeliveryReports)
                {
                    _inner.Produce(topicPartition, toSend, report => OnReport(started, report, deliveryHandler));
                }
                else
                {
                    // Reports off: the client refuses a non-null handler, so it is passed through (MQ-D24).
                    _inner.Produce(topicPartition, toSend, deliveryHandler);
                    started.Enqueued();
                }
            }
            catch (Exception e)
            {
                send?.Failed(e, CancellationToken.None);
                throw;
            }
            finally
            {
                KafkaTelemetry.RestoreCurrent(saved);
            }
        }

        public int Poll(TimeSpan timeout) => _inner.Poll(timeout);

        public int Flush(TimeSpan timeout) => _inner.Flush(timeout);

        public void Flush(CancellationToken cancellationToken = default) => _inner.Flush(cancellationToken);

        public void InitTransactions(TimeSpan timeout) => _inner.InitTransactions(timeout);

        public void BeginTransaction() => _inner.BeginTransaction();

        public void CommitTransaction(TimeSpan timeout) => _inner.CommitTransaction(timeout);

        public void CommitTransaction() => _inner.CommitTransaction();

        public void AbortTransaction(TimeSpan timeout) => _inner.AbortTransaction(timeout);

        public void AbortTransaction() => _inner.AbortTransaction();

        public void SendOffsetsToTransaction(IEnumerable<TopicPartitionOffset> offsets, IConsumerGroupMetadata groupMetadata, TimeSpan timeout)
            => _inner.SendOffsetsToTransaction(offsets, groupMetadata, timeout);

        public int AddBrokers(string brokers) => _inner.AddBrokers(brokers);

        public void SetSaslCredentials(string username, string password) => _inner.SetSaslCredentials(username, password);

        public void Dispose() => _inner.Dispose();

        /// <summary>The wrapped delivery handler, on the client's delivery thread (or in <c>Poll()</c>).</summary>
        internal static void OnReport(KafkaSend send, DeliveryReport<TKey, TValue> report, Action<DeliveryReport<TKey, TValue>>? application)
        {
            var saved = Activity.Current;
            try
            {
                Activity.Current = send.Activity is { IsStopped: false } activity ? activity : null;
                send.Reported(report?.Error, report?.Partition ?? Partition.Any, report?.Offset ?? Offset.Unset);
            }
            catch (Exception e)
            {
                KafkaTelemetry.Contained("delivery-report", e);
            }
            finally
            {
                KafkaTelemetry.RestoreCurrent(saved);
            }

            application?.Invoke(report!);
        }

        private async Task<DeliveryResult<TKey, TValue>> ProduceCoreAsync(TopicPartition topicPartition, Message<TKey, TValue> message, CancellationToken cancellationToken)
        {
            var send = KafkaSend.Start(_client, _options, topicPartition.Topic, message, out var toSend);
            DeliveryResult<TKey, TValue> result;
            try
            {
                result = await _inner.ProduceAsync(topicPartition, toSend, cancellationToken).ConfigureAwait(false);
            }
            catch (Exception e)
            {
                send.Failed(e, cancellationToken);
                throw;
            }

            if (_client.DeliveryReports && result is not null)
            {
                send.Acknowledged(result.Partition, result.Offset);
            }
            else
            {
                send.Enqueued();
            }

            return result!;
        }
    }
}
