using System.Diagnostics;
using Grpc.Core;
using Microsoft.Extensions.Logging;
using Npgsql;
using StaffOps.OtelLibs.Demo.Backend;
using StaffOps.OtelLibs.Demo.V1;

namespace StaffOps.OtelLibs.Demo.Tests;

/// <summary>A replaced PostgreSQL without the schema (MQ-D25 item 6): applied again, the order retried once.</summary>
public sealed class SchemaRepairTests : IDisposable
{
    private readonly SpanCollector _spans = new();
    private readonly RecordingLogger<OrderProcessor> _orders = new();
    private readonly RecordingLogger<SchemaRepair> _repairs = new();
    private readonly ManualClock _clock = new();

    public void Dispose() => _spans.Dispose();

    private static PostgresException Missing(string sqlState = PostgresErrorCodes.UndefinedTable) =>
        new("relation \"orders\" does not exist", "ERROR", "ERROR", sqlState);

    private sealed class ManualClock : TimeProvider
    {
        public DateTimeOffset Now { get; set; } = new(2026, 12, 16, 23, 0, 0, TimeSpan.Zero);

        public override DateTimeOffset GetUtcNow() => Now;
    }

    /// <summary>A store whose upserts fail with the queued errors first.</summary>
    private sealed class Store : IOrderStore
    {
        private readonly Dictionary<string, StoredOrder> _rows = [];

        public Queue<Exception> UpsertErrors { get; } = new();

        public int Upserts { get; private set; }

        public Task UpsertAsync(StoredOrder order, CancellationToken cancellationToken)
        {
            Upserts++;
            if (UpsertErrors.TryDequeue(out var error))
            {
                return Task.FromException(error);
            }

            _rows[order.Id] = order;
            return Task.CompletedTask;
        }

        public Task InsertAsync(StoredOrder order, CancellationToken cancellationToken) => Task.CompletedTask;

        public Task<StoredOrder?> GetAsync(string id, CancellationToken cancellationToken) => Task.FromResult(_rows.GetValueOrDefault(id));
    }

    private static PlaceOrderRequest Ok(string id = "ok-1") => new() { OrderId = id, Customer = "alice", Amount = 42, Scenario = Scenario.Ok };

    private (OrderProcessor Processor, SchemaRepair Repair, Store Store) Build(Func<CancellationToken, Task>? apply = null)
    {
        var store = new Store();
        var repair = new SchemaRepair(apply ?? (_ => Task.CompletedTask), _repairs, _clock);
        return (new OrderProcessor(store, _orders, "r1", schemaRepair: repair), repair, store);
    }

    [Theory]
    [InlineData(PostgresErrorCodes.UndefinedTable, true)]
    [InlineData(PostgresErrorCodes.UndefinedFunction, true)]
    [InlineData(PostgresErrorCodes.UniqueViolation, false)]
    [InlineData("08006", false)]
    public void SchemaMissing_IsUndefinedTableOrFunction(string sqlState, bool missing) =>
        Assert.Equal(missing, SchemaRepair.IsSchemaMissing(Missing(sqlState)));

    [Fact]
    public async Task AMissingSchema_IsAppliedAgainAndTheOrderSucceeds()
    {
        var (processor, repair, store) = Build();
        store.UpsertErrors.Enqueue(Missing());

        var reply = await processor.PlaceAsync(Ok(), CancellationToken.None);

        Assert.Equal(("ok-1", "processed"), (reply.OrderId, reply.Status));
        Assert.Equal(2, store.Upserts);
        Assert.Equal(1, repair.Applications);
        var warning = Assert.Single(_repairs.Entries);
        Assert.Equal((LogLevel.Warning, "postgres schema missing: applied again"), (warning.Level, warning.Message));
        Assert.Equal(PostgresErrorCodes.UndefinedTable, warning.Attributes["db.response.status_code"]);
        var span = _spans.Single("demo.order.process");
        Assert.Equal(ActivityStatusCode.Unset, span.Status);
        Assert.Equal(span.SpanId.ToHexString(), warning.SpanId);
        Assert.DoesNotContain(_orders.Entries, e => e.Level == LogLevel.Error);
    }

    [Fact]
    public async Task Repairs_AreAtMostOnceEveryFiveSecondsAndOneWarnPerSeries()
    {
        var (processor, repair, store) = Build();

        // Two orders hit the missing schema within 5 s: one application; the second order retries on it.
        store.UpsertErrors.Enqueue(Missing());
        await processor.PlaceAsync(Ok("ok-1"), CancellationToken.None);
        store.UpsertErrors.Enqueue(Missing(PostgresErrorCodes.UndefinedFunction));
        _clock.Now += TimeSpan.FromSeconds(1);
        await processor.PlaceAsync(Ok("ok-2"), CancellationToken.None);
        Assert.Equal(1, repair.Applications);

        // Later, the schema is lost again: a new application and a new series (the orders in between succeeded).
        _clock.Now += SchemaRepair.DefaultMinInterval;
        store.UpsertErrors.Enqueue(Missing());
        await processor.PlaceAsync(Ok("ok-3"), CancellationToken.None);
        Assert.Equal(2, repair.Applications);
        Assert.Equal(2, _repairs.Entries.Count(e => e.Message == "postgres schema missing: applied again"));
    }

    [Fact]
    public async Task AFailedApplication_FailsTheOrderAsBefore()
    {
        var (processor, repair, store) = Build(_ => Task.FromException(new NpgsqlException("down")));
        store.UpsertErrors.Enqueue(Missing());

        var error = await Assert.ThrowsAsync<RpcException>(() => processor.PlaceAsync(Ok(), CancellationToken.None));

        Assert.Equal(StatusCode.Internal, error.StatusCode);
        Assert.Equal(1, store.Upserts);
        Assert.Equal(0, repair.Applications);
        Assert.Equal(["postgres schema missing: applied again", "postgres schema not applied"], _repairs.Entries.Select(e => e.Message));
        Assert.Equal(ActivityStatusCode.Error, _spans.Single("demo.order.process").Status);
    }

    [Fact]
    public async Task OtherDatabaseErrors_AreNotRepaired()
    {
        var (processor, repair, store) = Build();
        store.UpsertErrors.Enqueue(new PostgresException("boom", "ERROR", "ERROR", "08006"));

        await Assert.ThrowsAsync<RpcException>(() => processor.PlaceAsync(Ok(), CancellationToken.None));

        Assert.Equal(0, repair.Applications);
        Assert.Empty(_repairs.Entries);
    }

    [Fact]
    public async Task TheRetryFailsToo_TheOrderFails()
    {
        var (processor, repair, store) = Build();
        store.UpsertErrors.Enqueue(Missing());
        store.UpsertErrors.Enqueue(Missing());

        await Assert.ThrowsAsync<RpcException>(() => processor.PlaceAsync(Ok(), CancellationToken.None));

        Assert.Equal(2, store.Upserts); // one retry only
        Assert.Equal(1, repair.Applications);
    }
}
