using RabbitMQ.Client;
using RabbitMQ.Client.Events;
using StaffOps.OtelHelper.RabbitMQ;

namespace StaffOps.OtelLibs.Demo.Messaging;

/// <summary>
/// One process's RabbitMQ connection (messaging design MQ-D25 items 2 and 5): opened by the
/// declaration loop (the first connect is retried by the loop; later losses are recovered by
/// RabbitMQ.Client's automatic recovery), the topology declared on a short-lived channel of its own
/// (a 404 or 406 closes only that channel), a confirm channel for publishing that is opened again
/// when the broker closed it, and <see cref="Reconnected"/> after each recovery.
/// </summary>
[System.Diagnostics.CodeAnalysis.ExcludeFromCodeCoverage(Justification = "Needs RabbitMQ: exercised by the cluster run (MX19).")]
public sealed class RabbitLink
{
    private readonly ConnectionFactory _factory;
    private readonly SemaphoreSlim _gate = new(1, 1);
    private IConnection? _connection;
    private IChannel? _publish;

    /// <summary>A link with <paramref name="factory"/> (from <see cref="MessagingSettings.RabbitFactory"/>).</summary>
    public RabbitLink(ConnectionFactory factory)
    {
        ArgumentNullException.ThrowIfNull(factory);
        _factory = factory;
    }

    /// <summary>Raised after RabbitMQ.Client recovered the connection: declare again.</summary>
    public event Action? Reconnected;

    /// <summary>The connection, once opened.</summary>
    public IConnection? Connection => Volatile.Read(ref _connection);

    /// <summary>The factory's virtual host (for the queue-depth gauge).</summary>
    public string VirtualHost => _factory.VirtualHost;

    /// <summary>Opens the connection when it is not open yet (one attempt).</summary>
    public async Task<IConnection> ConnectAsync(CancellationToken cancellationToken)
    {
        await _gate.WaitAsync(cancellationToken);
        try
        {
            if (_connection is { } existing)
            {
                return existing;
            }

            var connection = await _factory.CreateConnectionAsync(cancellationToken);
            connection.RecoverySucceededAsync += OnRecoveredAsync;
            Volatile.Write(ref _connection, connection);
            return connection;
        }
        finally
        {
            _gate.Release();
        }
    }

    /// <summary>Connects if needed and declares the whole topology on a channel of its own.</summary>
    public async Task DeclareAsync(CancellationToken cancellationToken)
    {
        var connection = await ConnectAsync(cancellationToken);
        var channel = await connection.CreateChannelAsync(cancellationToken: cancellationToken);
        try
        {
            await RabbitTopology.DeclareAsync(new ChannelDeclarer(channel), cancellationToken);
        }
        finally
        {
            await CloseQuietlyAsync(channel);
        }
    }

    /// <summary>
    /// The publish channel: publisher confirmations and their tracking on, so a publish completes with the
    /// broker's confirmation and a returned mandatory message throws <c>PublishReturnException</c>. A
    /// channel the broker closed (a 404) is replaced; without a connection this throws.
    /// </summary>
    public async Task<IChannel> PublishChannelAsync(CancellationToken cancellationToken)
    {
        await _gate.WaitAsync(cancellationToken);
        try
        {
            if (_publish is { IsOpen: true } open)
            {
                return open;
            }

            var connection = _connection ?? throw new InvalidOperationException("RabbitMQ is not connected yet");
            var replacement = await connection.CreateOtelHelperChannelAsync(new CreateChannelOptions(true, true), cancellationToken);
            var previous = _publish;
            _publish = replacement;
            if (previous is not null)
            {
                _ = CloseQuietlyAsync(previous);
            }

            return replacement;
        }
        finally
        {
            _gate.Release();
        }
    }

    /// <summary>Closes the publish channel (before the connection).</summary>
    public Task ClosePublishChannelAsync() => Interlocked.Exchange(ref _publish, null) is { } channel ? channel.CloseAsync() : Task.CompletedTask;

    /// <summary>Closes the connection (after its channels).</summary>
    public Task CloseConnectionAsync() =>
        Interlocked.Exchange(ref _connection, null) is { } connection ? connection.DisposeAsync().AsTask() : Task.CompletedTask;

    /// <summary>Closes and disposes <paramref name="channel"/>, ignoring a channel that is already closed.</summary>
    public static async Task CloseQuietlyAsync(IChannel channel)
    {
        ArgumentNullException.ThrowIfNull(channel);
        try
        {
            await channel.DisposeAsync();
        }
        catch (Exception)
        {
            // Already closed by the broker or by the connection.
        }
    }

    private Task OnRecoveredAsync(object sender, AsyncEventArgs args)
    {
        Reconnected?.Invoke();
        return Task.CompletedTask;
    }
}
