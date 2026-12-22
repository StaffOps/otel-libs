using Npgsql;

namespace StaffOps.OtelLibs.Demo.Backend;

/// <summary>
/// Applies the schema again when a replaced PostgreSQL pod (emptyDir) comes back without it (messaging
/// design MQ-D25 item 6: ok orders answered again within 10 min). An order whose database work fails with
/// <c>42P01</c> (undefined table) or <c>42883</c> (undefined function: the trigger's) calls
/// <see cref="RepairAsync"/>: the schema is applied as at startup (idempotent, one implicit transaction),
/// one caller at a time and at most once per <see cref="DefaultMinInterval"/>; the order is then retried once.
/// One WARN per series, which ends with the next order that succeeds (<see cref="Healthy"/>).
/// </summary>
public sealed class SchemaRepair(Func<CancellationToken, Task> apply, ILogger<SchemaRepair> logger, TimeProvider? clock = null,
    TimeSpan? minInterval = null)
{
    /// <summary>The shortest time between two applications.</summary>
    public static readonly TimeSpan DefaultMinInterval = TimeSpan.FromSeconds(5);

    private readonly TimeProvider _clock = clock ?? TimeProvider.System;
    private readonly TimeSpan _minInterval = minInterval ?? DefaultMinInterval;
    private readonly SemaphoreSlim _gate = new(1, 1);
    private DateTimeOffset? _lastAttempt;
    private bool _lastSucceeded;
    private int _series;

    /// <summary>Applications so far (tests).</summary>
    public int Applications { get; private set; }

    /// <summary>True for the errors of a missing schema: undefined table (42P01) or undefined function (42883).</summary>
    public static bool IsSchemaMissing(PostgresException exception)
    {
        ArgumentNullException.ThrowIfNull(exception);
        return exception.SqlState is PostgresErrorCodes.UndefinedTable or PostgresErrorCodes.UndefinedFunction;
    }

    /// <summary>
    /// Applies the schema unless it was applied less than the minimum interval ago (then the result of that
    /// attempt counts). True when the schema is in place and the order may be retried.
    /// </summary>
    public async Task<bool> RepairAsync(PostgresException cause, CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(cause);
        await _gate.WaitAsync(cancellationToken);
        try
        {
            var now = _clock.GetUtcNow();
            if (_lastAttempt is { } last && now - last < _minInterval)
            {
                return _lastSucceeded;
            }

            _lastAttempt = now;
            if (Interlocked.Exchange(ref _series, 1) == 0)
            {
                DemoLog.Write(logger, LogLevel.Warning, "postgres schema missing: applied again", cause,
                    ("db.system.name", "postgresql"), ("db.response.status_code", cause.SqlState));
            }

            try
            {
                await apply(cancellationToken);
                Applications++;
                _lastSucceeded = true;
            }
            catch (Exception ex) when (ex is NpgsqlException or TimeoutException or System.Net.Sockets.SocketException)
            {
                _lastSucceeded = false;
                DemoLog.Write(logger, LogLevel.Warning, "postgres schema not applied", ex, ("db.system.name", "postgresql"));
            }

            return _lastSucceeded;
        }
        finally
        {
            _gate.Release();
        }
    }

    /// <summary>An order succeeded: a later missing schema starts a new series.</summary>
    public void Healthy() => Interlocked.Exchange(ref _series, 0);
}
