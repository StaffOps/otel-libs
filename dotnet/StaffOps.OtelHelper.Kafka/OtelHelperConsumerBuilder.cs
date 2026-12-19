using Confluent.Kafka;

namespace StaffOps.OtelHelper.Kafka
{
    /// <summary>
    /// A <see cref="ConsumerBuilder{TKey, TValue}"/> whose <c>Build()</c> returns a consumer that knows its
    /// group, client id and configured broker address, for the process spans of
    /// <see cref="OtelKafkaExtensions.ProcessAsync{TKey, TValue}"/> (specs/messaging-instrumentation MQ4, MQ7;
    /// design MQ-D2, MQ-D3, MQ-D6). A subclass, because the builder's configuration is
    /// <c>internal protected</c> and <see cref="IConsumer{TKey, TValue}"/> exposes no group id. Consuming creates
    /// no span (design MQ-D5): the process span covers the handler given to <c>ProcessAsync</c>.
    /// </summary>
    /// <typeparam name="TKey">The message key type.</typeparam>
    /// <typeparam name="TValue">The message value type.</typeparam>
    public class OtelHelperConsumerBuilder<TKey, TValue> : ConsumerBuilder<TKey, TValue>
    {
        private readonly KafkaOptions _options;

        /// <summary>A builder over <paramref name="config"/>, with the helper's <paramref name="options"/> (null: the defaults).</summary>
        /// <param name="config">The consumer configuration (a <see cref="ConsumerConfig"/> or any key/value list).</param>
        /// <param name="options">The helper's options (key option, link mode, destination template), copied here.</param>
        public OtelHelperConsumerBuilder(IEnumerable<KeyValuePair<string, string>> config, KafkaOptions? options = null)
            : base(config)
        {
            _options = (options ?? new KafkaOptions()).Copy();
        }

        /// <summary>Builds the client and returns it inside the helper's decorator.</summary>
        /// <returns>The consumer.</returns>
        public override IConsumer<TKey, TValue> Build()
        {
            var inner = base.Build();
            return new OtelHelperConsumer<TKey, TValue>(inner, KafkaClientInfo.From(Config), _options);
        }
    }

    /// <summary>What the process span takes from a helper consumer.</summary>
    internal interface IOtelHelperKafkaConsumer
    {
        KafkaClientInfo Client { get; }

        KafkaOptions Options { get; }
    }

    /// <summary>The consumer decorator of <see cref="OtelHelperConsumerBuilder{TKey, TValue}"/>: every call goes to the client.</summary>
    internal sealed class OtelHelperConsumer<TKey, TValue> : IConsumer<TKey, TValue>, IOtelHelperKafkaConsumer
    {
        private readonly IConsumer<TKey, TValue> _inner;

        internal OtelHelperConsumer(IConsumer<TKey, TValue> inner, KafkaClientInfo client, KafkaOptions options)
        {
            _inner = inner;
            Client = client;
            Options = options;
        }

        public KafkaClientInfo Client { get; }

        public KafkaOptions Options { get; }

        public Handle Handle => _inner.Handle;

        public string Name => _inner.Name;

        public string MemberId => _inner.MemberId;

        public List<TopicPartition> Assignment => _inner.Assignment;

        public List<string> Subscription => _inner.Subscription;

        public IConsumerGroupMetadata ConsumerGroupMetadata => _inner.ConsumerGroupMetadata;

        public ConsumeResult<TKey, TValue> Consume(int millisecondsTimeout) => _inner.Consume(millisecondsTimeout);

        public ConsumeResult<TKey, TValue> Consume(CancellationToken cancellationToken = default) => _inner.Consume(cancellationToken);

        public ConsumeResult<TKey, TValue> Consume(TimeSpan timeout) => _inner.Consume(timeout);

        public void Subscribe(IEnumerable<string> topics) => _inner.Subscribe(topics);

        public void Subscribe(string topic) => _inner.Subscribe(topic);

        public void Unsubscribe() => _inner.Unsubscribe();

        public void Assign(TopicPartition partition) => _inner.Assign(partition);

        public void Assign(TopicPartitionOffset partition) => _inner.Assign(partition);

        public void Assign(IEnumerable<TopicPartitionOffset> partitions) => _inner.Assign(partitions);

        public void Assign(IEnumerable<TopicPartition> partitions) => _inner.Assign(partitions);

        public void IncrementalAssign(IEnumerable<TopicPartitionOffset> partitions) => _inner.IncrementalAssign(partitions);

        public void IncrementalAssign(IEnumerable<TopicPartition> partitions) => _inner.IncrementalAssign(partitions);

        public void IncrementalUnassign(IEnumerable<TopicPartition> partitions) => _inner.IncrementalUnassign(partitions);

        public void Unassign() => _inner.Unassign();

        public void StoreOffset(ConsumeResult<TKey, TValue> result) => _inner.StoreOffset(result);

        public void StoreOffset(TopicPartitionOffset offset) => _inner.StoreOffset(offset);

        public List<TopicPartitionOffset> Commit() => _inner.Commit();

        public void Commit(IEnumerable<TopicPartitionOffset> offsets) => _inner.Commit(offsets);

        public void Commit(ConsumeResult<TKey, TValue> result) => _inner.Commit(result);

        public void Seek(TopicPartitionOffset tpo) => _inner.Seek(tpo);

        public void Pause(IEnumerable<TopicPartition> partitions) => _inner.Pause(partitions);

        public void Resume(IEnumerable<TopicPartition> partitions) => _inner.Resume(partitions);

        public List<TopicPartitionOffset> Committed(TimeSpan timeout) => _inner.Committed(timeout);

        public List<TopicPartitionOffset> Committed(IEnumerable<TopicPartition> partitions, TimeSpan timeout) => _inner.Committed(partitions, timeout);

        public Offset Position(TopicPartition partition) => _inner.Position(partition);

        public List<TopicPartitionOffset> OffsetsForTimes(IEnumerable<TopicPartitionTimestamp> timestampsToSearch, TimeSpan timeout)
            => _inner.OffsetsForTimes(timestampsToSearch, timeout);

        public WatermarkOffsets GetWatermarkOffsets(TopicPartition topicPartition) => _inner.GetWatermarkOffsets(topicPartition);

        public WatermarkOffsets QueryWatermarkOffsets(TopicPartition topicPartition, TimeSpan timeout) => _inner.QueryWatermarkOffsets(topicPartition, timeout);

        public int AddBrokers(string brokers) => _inner.AddBrokers(brokers);

        public void SetSaslCredentials(string username, string password) => _inner.SetSaslCredentials(username, password);

        public void Close() => _inner.Close();

        public void Dispose() => _inner.Dispose();
    }
}
