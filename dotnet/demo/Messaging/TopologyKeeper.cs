using Microsoft.Extensions.Logging;

namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>
/// The declaration loop of one broker in one process (messaging design MQ-D25 item 2): it declares at
/// start and again whenever <see cref="RequestRedeclare"/> is called (after a reconnect, an unknown
/// topic or an AMQP 404), with a doubling backoff between failed attempts. <see cref="Declared"/> is
/// latched: true after the first successful declaration, also during a later broker outage.
/// </summary>
public sealed class TopologyKeeper
{
    /// <summary>The first wait after a failed attempt.</summary>
    public static readonly TimeSpan DefaultInitialBackoff = TimeSpan.FromSeconds(1);

    /// <summary>The longest wait between two attempts.</summary>
    public static readonly TimeSpan DefaultMaxBackoff = TimeSpan.FromSeconds(30);

    private readonly Func<CancellationToken, Task> _declare;
    private readonly ILogger _logger;
    private readonly TimeSpan _initialBackoff;
    private readonly TimeSpan _maxBackoff;
    private readonly SemaphoreSlim _signal = new(0, 1);
    private int _pending = 1;
    private int _declared;
    private long _declarations;

    /// <summary>A loop for <paramref name="system"/> (<c>kafka</c> or <c>rabbitmq</c>) running <paramref name="declare"/>.</summary>
    public TopologyKeeper(string system, Func<CancellationToken, Task> declare, ILogger logger,
        TimeSpan? initialBackoff = null, TimeSpan? maxBackoff = null)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(system);
        ArgumentNullException.ThrowIfNull(declare);
        ArgumentNullException.ThrowIfNull(logger);
        SystemName = system;
        _declare = declare;
        _logger = logger;
        _initialBackoff = initialBackoff ?? DefaultInitialBackoff;
        _maxBackoff = maxBackoff ?? DefaultMaxBackoff;
    }

    /// <summary>The broker's <c>messaging.system.name</c>.</summary>
    public string SystemName { get; }

    /// <summary>True once a declaration succeeded (latched).</summary>
    public bool Declared => Volatile.Read(ref _declared) == 1;

    /// <summary>Successful declarations so far.</summary>
    public long Declarations => Interlocked.Read(ref _declarations);

    /// <summary>Asks the loop to declare again (idempotent while a request is pending).</summary>
    public void RequestRedeclare()
    {
        Interlocked.Exchange(ref _pending, 1);
        try
        {
            _signal.Release();
        }
        catch (SemaphoreFullException)
        {
            // A wake-up is already pending.
        }
    }

    /// <summary>
    /// Runs until <paramref name="cancellationToken"/> is cancelled. A failed attempt is one WARN record
    /// for the first failure of a series (the next ones only wait), a success one INFO record.
    /// </summary>
    public async Task RunAsync(CancellationToken cancellationToken)
    {
        var backoff = _initialBackoff;
        var failures = 0;
        try
        {
            while (!cancellationToken.IsCancellationRequested)
            {
                if (Interlocked.Exchange(ref _pending, 0) == 1)
                {
                    try
                    {
                        await _declare(cancellationToken);
                        Volatile.Write(ref _declared, 1);
                        Interlocked.Increment(ref _declarations);
                        DemoLog.Write(_logger, LogLevel.Information, "messaging topology declared", null,
                            ("messaging.system.name", SystemName), ("demo.attempt", failures + 1));
                        failures = 0;
                        backoff = _initialBackoff;
                    }
                    catch (Exception ex) when (!cancellationToken.IsCancellationRequested)
                    {
                        Interlocked.Exchange(ref _pending, 1);
                        if (failures++ == 0)
                        {
                            DemoLog.Write(_logger, LogLevel.Warning, "messaging topology not declared, retrying", ex,
                                ("messaging.system.name", SystemName));
                        }

                        await Task.Delay(backoff, cancellationToken);
                        backoff = TimeSpan.FromTicks(Math.Min(backoff.Ticks * 2, _maxBackoff.Ticks));
                        continue;
                    }
                }

                await _signal.WaitAsync(cancellationToken);
            }
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            // Stopping.
        }
    }
}
