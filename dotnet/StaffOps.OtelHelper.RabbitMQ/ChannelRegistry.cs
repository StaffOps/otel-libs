using System.Diagnostics;
using System.Runtime.CompilerServices;
using RabbitMQ.Client;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// What the package keeps per <see cref="IChannel"/> (design MQ-D6, MQ-D12): the configured broker address
    /// (an <see cref="IChannel"/> exposes no connection, so <c>CreateOtelHelperChannelAsync</c> or
    /// <c>WithServerAddress</c> records it) and the active process spans by delivery tag, which are per channel.
    /// Weak keys: an entry goes with its channel. RabbitMQ.Client keeps the same <see cref="IChannel"/> object
    /// across an automatic recovery, so the entry survives it.
    /// </summary>
    internal static class ChannelRegistry
    {
        private static readonly ConditionalWeakTable<IChannel, ChannelState> Table = new();

        /// <summary>The state of <paramref name="channel"/>, created when missing.</summary>
        internal static ChannelState For(IChannel channel) => Table.GetValue(channel, _ => new ChannelState());

        /// <summary>The state of <paramref name="channel"/>, or null.</summary>
        internal static ChannelState? Find(IChannel channel) => Table.TryGetValue(channel, out var state) ? state : null;
    }

    /// <summary>The state of one channel.</summary>
    internal sealed class ChannelState
    {
        private readonly object _gate = new();
        private readonly Dictionary<ulong, ProcessState> _active = new();
        private ServerAddress? _address;

        /// <summary>The configured broker address, or null (no <c>server.*</c>).</summary>
        internal ServerAddress? Address
        {
            get
            {
                lock (_gate)
                {
                    return _address;
                }
            }

            set
            {
                lock (_gate)
                {
                    _address = value;
                }
            }
        }

        internal void Add(ProcessState state)
        {
            lock (_gate)
            {
                _active[state.Tag] = state;
            }
        }

        internal void Remove(ProcessState state)
        {
            lock (_gate)
            {
                if (_active.TryGetValue(state.Tag, out var current) && ReferenceEquals(current, state))
                {
                    _active.Remove(state.Tag);
                }
            }
        }

        /// <summary>
        /// Records a settlement on the active span of <paramref name="tag"/>, or with <paramref name="multiple"/> on
        /// every active span whose tag is at most <paramref name="tag"/>; tag 0 with <paramref name="multiple"/> is
        /// "all outstanding" (AMQP 0-9-1, RabbitMQ <c>collect_acks</c>; design MQ-D12, coordinator ruling 2026-12-12).
        /// </summary>
        internal void Mark(ulong tag, bool multiple, string settlement, bool requeue)
        {
            List<ProcessState> spans;
            lock (_gate)
            {
                spans = _active.Where(kv => kv.Key == tag || (multiple && (tag == 0 || kv.Key <= tag))).Select(kv => kv.Value).ToList();
            }

            foreach (var span in spans)
            {
                span.Settle(settlement, requeue);
            }
        }

        /// <summary>The number of active process spans (tests).</summary>
        internal int ActiveCount
        {
            get
            {
                lock (_gate)
                {
                    return _active.Count;
                }
            }
        }
    }

    /// <summary>One active process span: the settlement attributes go on it until it ends (MQ13).</summary>
    internal sealed class ProcessState
    {
        private static readonly AsyncLocal<ProcessState?> CurrentLocal = new();

        private readonly object _gate = new();
        private bool _active = true;

        internal ProcessState(Activity? activity, IChannel? channel, ulong tag)
        {
            Activity = activity;
            Channel = channel;
            Tag = tag;
        }

        /// <summary>The process state of the current flow, or null.</summary>
        internal static ProcessState? Current
        {
            get => CurrentLocal.Value;
            set => CurrentLocal.Value = value;
        }

        internal Activity? Activity { get; }

        internal IChannel? Channel { get; }

        internal ulong Tag { get; }

        /// <summary>Whether this is the span of the delivery <paramref name="tag"/> on <paramref name="channel"/>.</summary>
        internal bool Matches(IChannel? channel, ulong tag) => Tag == tag && ReferenceEquals(Channel, channel);

        /// <summary>Sets the settlement attributes while the span is active; the status is not changed.</summary>
        internal void Settle(string settlement, bool requeue)
        {
            lock (_gate)
            {
                if (!_active || Activity is null)
                {
                    return;
                }

                Activity.SetTag(RabbitMQTelemetry.Settlement, settlement);
                Activity.SetTag(RabbitMQTelemetry.Requeue, requeue);
            }
        }

        /// <summary>Ends the settlement window: a nack after the span ended changes nothing.</summary>
        internal void End()
        {
            lock (_gate)
            {
                _active = false;
            }
        }
    }
}
