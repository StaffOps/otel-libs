namespace StaffOps.OtelLibs.Demo.Worker;

/// <summary>
/// The partitions of the topic the current Kafka consumer holds, fed by its assigned, revoked and lost
/// handlers (messaging design MQ-D25 item 2). A consumer that holds none for a whole window is rebuilt:
/// after a broker replacement the topic disappears (librdkafka: "partition count changed from 1 to 0"),
/// the group's assignment becomes empty, and when the topic is created again with a new topic id the
/// client may never rejoin: it then stays without partitions, without an error and without a span.
/// </summary>
public sealed class AssignmentTracker(TimeProvider? clock = null)
{
    private readonly TimeProvider _clock = clock ?? TimeProvider.System;
    private readonly object _gate = new();
    private int _partitions;
    private DateTimeOffset _emptySince;
    private int _rebuild;

    /// <summary>Asks for a new consumer (the error handler saw an unknown topic or partition).</summary>
    public void RequestRebuild() => Interlocked.Exchange(ref _rebuild, 1);

    /// <summary>True once per <see cref="RequestRebuild"/>.</summary>
    public bool TakeRebuildRequest() => Interlocked.Exchange(ref _rebuild, 0) == 1;

    /// <summary>The partitions held now.</summary>
    public int Partitions
    {
        get
        {
            lock (_gate)
            {
                return _partitions;
            }
        }
    }

    /// <summary>A new consumer: no partition yet, the window starts now, no rebuild pending.</summary>
    public void Reset()
    {
        Interlocked.Exchange(ref _rebuild, 0);
        lock (_gate)
        {
            _partitions = 0;
            _emptySince = _clock.GetUtcNow();
        }
    }

    /// <summary>The consumer was assigned <paramref name="partitions"/> partitions of the topic.</summary>
    public void Assigned(int partitions)
    {
        lock (_gate)
        {
            _partitions += Math.Max(0, partitions);
        }
    }

    /// <summary>The consumer gave back <paramref name="partitions"/> partitions of the topic.</summary>
    public void Revoked(int partitions)
    {
        lock (_gate)
        {
            if (_partitions == 0)
            {
                return;
            }

            _partitions = Math.Max(0, _partitions - Math.Max(0, partitions));
            if (_partitions == 0)
            {
                _emptySince = _clock.GetUtcNow();
            }
        }
    }

    /// <summary>The consumer lost its partitions (session timeout, a fatal group error).</summary>
    public void Lost() => Revoked(int.MaxValue);

    /// <summary>True when the consumer has held no partition for at least <paramref name="window"/>.</summary>
    public bool UnassignedFor(TimeSpan window)
    {
        lock (_gate)
        {
            return _partitions == 0 && _clock.GetUtcNow() - _emptySince >= window;
        }
    }
}
