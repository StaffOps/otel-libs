using System.Collections.Concurrent;
using System.Diagnostics.Metrics;
using RabbitMQ.Client;
using RabbitMQ.Client.Exceptions;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// The queue-depth gauge (specs/messaging-instrumentation MQ14; design MQ-D13, task MX13):
    /// <c>otelhelper.rabbitmq.queue.messages</c> (<c>{message}</c>), one point per named queue with
    /// <c>otelhelper.rabbitmq.queue.name</c> and <c>otelhelper.rabbitmq.vhost.name</c>, the ready count a passive
    /// queue declare (<c>QueueDeclarePassiveAsync</c>) reports. The receiver's equivalent is
    /// <c>rabbitmq.message.current{state="ready"}</c> with the resource attributes <c>rabbitmq.queue.name</c> /
    /// <c>rabbitmq.vhost.name</c>. It never consumes, acknowledges, purges or declares a queue.
    /// </summary>
    /// <remarks>
    /// Each collection reads the queues one after the other on a channel of its own on the application's
    /// connection, bounded by the timeout (default 2 s, a chosen value). A queue that is missing (AMQP 404),
    /// refused (403), not read in time, or not read because the connection is down has no point in that
    /// collection, and one diagnostics line per queue and change of failure kind names it (plus one when it is
    /// read again); the line never carries the virtual host. A 404 or 403 closes the channel: the next queue of
    /// the same collection is read on a new one, and failing queues are read last. A read still running at the
    /// deadline is abandoned: its channel is closed and never reused, and while it has not returned later
    /// collections send nothing for this registration. The SDK exports only the points observed in a collection,
    /// so a queue that stops being read has no point (no stale last value).
    /// <para>
    /// A registration holds the application's connection and a channel on it until <see cref="Unregister"/> (or
    /// <see cref="Dispose"/>): unregister it before closing the connection. Registrations are collected one after the
    /// other, so N registrations whose reads all hang can hold one collection for N times their timeout.
    /// </para>
    /// </remarks>
    public sealed class RabbitMQQueueDepth : IDisposable
    {
        /// <summary>The default bound of one collection.</summary>
        public static readonly TimeSpan DefaultTimeout = TimeSpan.FromSeconds(2);

        internal const string MissingQueue = "missing queue";
        internal const string AccessRefused = "access refused";
        internal const string Timeout = "timeout";
        internal const string ConnectionLost = "connection lost";
        internal const string ReadFailed = "read failed";

        private static readonly object RegistryGate = new();
        private static readonly List<RabbitMQQueueDepth> Registered = new();
        private static ObservableGauge<long>? _instrument;

        private readonly IConnection _connection;
        private readonly string _vhost;
        private readonly string[] _queues;
        private readonly TimeSpan _timeout;
        private readonly object _collectGate = new();
        private readonly object _stateGate = new();
        private readonly Dictionary<string, string> _kinds = new(StringComparer.Ordinal);
        private readonly HashSet<string> _closers = new(StringComparer.Ordinal);
        private IChannel? _channel;
        private Task? _pending;
        private bool _stopped;

        private RabbitMQQueueDepth(IConnection connection, string vhost, string[] queues, TimeSpan timeout)
        {
            _connection = connection;
            _vhost = vhost;
            _queues = queues;
            _timeout = timeout;
        }

        /// <summary>
        /// Registers the gauge for <paramref name="queues"/> on <paramref name="connection"/>. An
        /// <c>IConnection</c> does not expose its virtual host, so the application passes the one of its factory
        /// (<c>ConnectionFactory.VirtualHost</c>); it is the only place the virtual host appears (MQ18).
        /// </summary>
        /// <exception cref="ArgumentNullException">An argument is null.</exception>
        /// <exception cref="ArgumentException">No queue, an empty queue name, or a timeout that is not positive.</exception>
        public static RabbitMQQueueDepth Register(IConnection connection, string virtualHost, IEnumerable<string> queues, TimeSpan? timeout = null)
        {
            ArgumentNullException.ThrowIfNull(connection);
            ArgumentNullException.ThrowIfNull(virtualHost);
            ArgumentNullException.ThrowIfNull(queues);
            var names = queues.ToArray();
            if (names.Length == 0)
            {
                throw new ArgumentException("RabbitMQQueueDepth.Register(): no queue", nameof(queues));
            }

            if (names.Any(string.IsNullOrEmpty))
            {
                throw new ArgumentException("RabbitMQQueueDepth.Register(): an empty queue name", nameof(queues));
            }

            var bound = timeout ?? DefaultTimeout;
            if (bound <= TimeSpan.Zero)
            {
                throw new ArgumentException("RabbitMQQueueDepth.Register(): the timeout must be positive", nameof(timeout));
            }

            var gauge = new RabbitMQQueueDepth(connection, virtualHost, names, bound);
            lock (RegistryGate)
            {
                // One instrument for every registration: the SDK exports the points of all of them.
                _instrument ??= RabbitMQTelemetry.Meter.CreateObservableGauge<long>(RabbitMQTelemetry.QueueMessagesName, ObserveAll, "{message}",
                    "Messages ready in the queue, from a passive queue declare.");
                Registered.Add(gauge);
            }

            return gauge;
        }

        /// <summary>Stops the gauge: no more points, and its channel is closed.</summary>
        public void Unregister()
        {
            lock (RegistryGate)
            {
                Registered.Remove(this);
            }

            IChannel? channel;
            lock (_stateGate)
            {
                _stopped = true;
                channel = _channel;
                _channel = null;
            }

            CloseInBackground(channel);
        }

        /// <summary>Same as <see cref="Unregister"/>.</summary>
        public void Dispose() => Unregister();

        private static IEnumerable<Measurement<long>> ObserveAll()
        {
            RabbitMQQueueDepth[] gauges;
            lock (RegistryGate)
            {
                gauges = Registered.ToArray();
            }

            var points = new List<Measurement<long>>();
            foreach (var gauge in gauges)
            {
                // Collect never throws: a read failure is a diagnostics line and no point.
                points.AddRange(gauge.Collect());
            }

            return points;
        }

        /// <summary>One collection of this registration (serialized; bounded by the timeout).</summary>
        internal IReadOnlyList<Measurement<long>> Collect()
        {
            lock (_collectGate)
            {
                lock (_stateGate)
                {
                    if (_stopped || _pending is { IsCompleted: false })
                    {
                        return Array.Empty<Measurement<long>>();
                    }

                    _pending = null;
                }

                var results = new ConcurrentQueue<Measurement<long>>();
                var settled = new ConcurrentDictionary<string, bool>(StringComparer.Ordinal);
                var deadline = new CancellationTokenSource();
                var token = deadline.Token;
                var read = Task.Run(() => ReadAllAsync(results, settled, token));
                bool finished;
                try
                {
                    finished = read.Wait(_timeout);
                }
                catch (AggregateException)
                {
                    finished = true;
                }

                if (finished)
                {
                    deadline.Dispose();
                }
                else
                {
                    deadline.Cancel();
                    _ = read.ContinueWith(_ => deadline.Dispose(), CancellationToken.None, TaskContinuationOptions.ExecuteSynchronously, TaskScheduler.Default);
                    IChannel? abandoned;
                    lock (_stateGate)
                    {
                        _pending = read;
                        abandoned = _channel;
                        _channel = null;
                    }

                    CloseInBackground(abandoned);
                    foreach (var queue in _queues.Where(q => !settled.ContainsKey(q)))
                    {
                        Fail(queue, Timeout);
                    }
                }

                return results.ToArray();
            }
        }

        private async Task ReadAllAsync(ConcurrentQueue<Measurement<long>> results, ConcurrentDictionary<string, bool> settled, CancellationToken token)
        {
            string[] order;
            lock (_stateGate)
            {
                // Queues whose own read closed the channel (404, 403) are read last, so they do not hide the others.
                order = _queues.OrderBy(q => _closers.Contains(q) ? 1 : 0).ToArray();
            }

            for (var i = 0; i < order.Length; i++)
            {
                var queue = order[i];
                if (token.IsCancellationRequested)
                {
                    return;
                }

                if (!_connection.IsOpen)
                {
                    FailRemaining(order, i, settled, ConnectionLost, token);
                    return;
                }

                IChannel channel;
                try
                {
                    channel = await ChannelAsync(token).ConfigureAwait(false);
                }
                catch (Exception) when (token.IsCancellationRequested)
                {
                    return;
                }
                catch (Exception)
                {
                    FailRemaining(order, i, settled, _connection.IsOpen ? ReadFailed : ConnectionLost, token);
                    return;
                }

                try
                {
                    var ok = await channel.QueueDeclarePassiveAsync(queue, token).ConfigureAwait(false);
                    if (token.IsCancellationRequested)
                    {
                        return;
                    }

                    results.Enqueue(new Measurement<long>(ok.MessageCount,
                        new KeyValuePair<string, object?>(RabbitMQTelemetry.GaugeQueueName, queue),
                        new KeyValuePair<string, object?>(RabbitMQTelemetry.GaugeVhostName, _vhost)));
                    settled[queue] = true;
                    lock (_stateGate)
                    {
                        _closers.Remove(queue);
                    }

                    Recovered(queue);
                }
                catch (Exception) when (token.IsCancellationRequested)
                {
                    return;
                }
                catch (Exception ex)
                {
                    var kind = KindOf(ex, _connection.IsOpen);
                    settled[queue] = true;
                    Fail(queue, kind);
                    if (channel.IsClosed)
                    {
                        lock (_stateGate)
                        {
                            if (kind is MissingQueue or AccessRefused)
                            {
                                _closers.Add(queue);
                            }

                            if (ReferenceEquals(_channel, channel))
                            {
                                _channel = null;
                            }
                        }

                        channel.Dispose();
                    }

                    if (kind == ConnectionLost)
                    {
                        FailRemaining(order, i + 1, settled, ConnectionLost, token);
                        return;
                    }
                }
            }
        }

        /// <summary>The gauge's channel: the current one while it is open, else a new one.</summary>
        private async Task<IChannel> ChannelAsync(CancellationToken token)
        {
            lock (_stateGate)
            {
                if (_channel is { IsOpen: true } open)
                {
                    return open;
                }
            }

            var channel = await _connection.CreateChannelAsync(null, token).ConfigureAwait(false);
            lock (_stateGate)
            {
                if (_stopped || token.IsCancellationRequested)
                {
                    CloseInBackground(channel);
                    throw new OperationCanceledException(token);
                }

                _channel = channel;
            }

            return channel;
        }

        /// <summary>The failure kind of a read error (design MQ-D13 diagnostics).</summary>
        internal static string KindOf(Exception exception, bool connectionOpen)
        {
            if (exception is OperationInterruptedException { ShutdownReason: { } reason })
            {
                switch (reason.ReplyCode)
                {
                    case 404:
                        return MissingQueue;
                    case 403:
                        return AccessRefused;
                    case 320 or 501 or 504 or 541:
                        return ConnectionLost;
                }
            }

            return connectionOpen ? ReadFailed : ConnectionLost;
        }

        private void FailRemaining(string[] order, int from, ConcurrentDictionary<string, bool> settled, string kind, CancellationToken token)
        {
            if (token.IsCancellationRequested)
            {
                return;
            }

            for (var j = from; j < order.Length; j++)
            {
                settled[order[j]] = true;
                Fail(order[j], kind);
            }
        }

        /// <summary>One line when the failure kind of <paramref name="queue"/> changes.</summary>
        private void Fail(string queue, string kind)
        {
            lock (_stateGate)
            {
                if (_kinds.TryGetValue(queue, out var previous) && previous == kind)
                {
                    return;
                }

                _kinds[queue] = kind;
            }

            try
            {
                RabbitMQTelemetry.Sink.Report(DiagnosticLevel.Warn,
                    "RabbitMQ: queue depth not read for queue " + queue + " (" + kind + "); no point until it is read again",
                    ("queue", queue), ("reason", kind));
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }

        /// <summary>One line when a queue that failed is read again.</summary>
        private void Recovered(string queue)
        {
            lock (_stateGate)
            {
                if (!_kinds.Remove(queue))
                {
                    return;
                }
            }

            try
            {
                RabbitMQTelemetry.Sink.Report(DiagnosticLevel.Info, "RabbitMQ: queue depth read again for queue " + queue, ("queue", queue));
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }

        /// <summary>Closes a channel off the caller's thread; errors are ignored (the channel is never reused).</summary>
        private static void CloseInBackground(IChannel? channel)
        {
            if (channel is null)
            {
                return;
            }

            _ = Task.Run(async () =>
            {
                try
                {
                    await channel.CloseAsync(200, "Goodbye", true, CancellationToken.None).ConfigureAwait(false);
                }
                catch (Exception)
                {
                    // Abandoned: the channel may already be closed or the connection gone.
                }
                finally
                {
                    try
                    {
                        channel.Dispose();
                    }
                    catch (Exception)
                    {
                        // Same.
                    }
                }
            });
        }
    }
}
