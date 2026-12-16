using System.Diagnostics;
using Microsoft.Extensions.Logging;
using StaffOps.OtelLibs.Demo.Backend;
using StaffOps.OtelLibs.Demo.V1;

namespace StaffOps.OtelLibs.Demo.Tests;

/// <summary>The MongoDB copy of an ok order (MG-D10, MT11): best effort, one bound, the order still succeeds.</summary>
public sealed class OrderDocumentsTests : IDisposable
{
    private readonly SpanCollector _spans = new();
    private readonly RecordingLogger<OrderProcessor> _logger = new();

    public void Dispose() => _spans.Dispose();

    private sealed class Store : IOrderStore
    {
        private readonly Dictionary<string, StoredOrder> _rows = [];

        public Task UpsertAsync(StoredOrder order, CancellationToken cancellationToken)
        {
            _rows[order.Id] = order;
            return Task.CompletedTask;
        }

        public Task InsertAsync(StoredOrder order, CancellationToken cancellationToken) => Task.CompletedTask;

        public Task<StoredOrder?> GetAsync(string id, CancellationToken cancellationToken) => Task.FromResult(_rows.GetValueOrDefault(id));
    }

    private sealed class Documents(Func<Task>? upsert = null, bool found = true) : IOrderDocuments
    {
        public List<string> Calls { get; } = [];

        public List<string?> Spans { get; } = [];

        public Task UpsertAsync(StoredOrder order, CancellationToken cancellationToken)
        {
            Calls.Add($"upsert {order.Id} {order.Customer}");
            Spans.Add(Activity.Current?.OperationName);
            return upsert?.Invoke() ?? Task.CompletedTask;
        }

        public Task<bool> FindAsync(string id, CancellationToken cancellationToken)
        {
            Calls.Add($"find {id}");
            Spans.Add(Activity.Current?.OperationName);
            return Task.FromResult(found);
        }
    }

    private async Task<PlaceOrderResponse> PlaceAsync(IOrderDocuments documents, TimeSpan? bound = null) =>
        await new OrderProcessor(new Store(), _logger, "r1", documents: documents, documentBound: bound)
            .PlaceAsync(new PlaceOrderRequest { OrderId = "ok-1", Customer = "alice", Amount = 42, Scenario = Scenario.Ok }, CancellationToken.None);

    private LogEntry Warning() => Assert.Single(_logger.Entries, e => e.Level == LogLevel.Warning);

    [Fact]
    public void Names_DifferFromThePostgresDatabase()
    {
        Assert.Equal("demo_mongo_dotnet", OrderDocumentNames.Database);
        Assert.Equal("orders", OrderDocumentNames.Collection);
        Assert.Equal(TimeSpan.FromSeconds(1), OrderProcessor.DocumentBound);
    }

    [Fact]
    public async Task Success_UpsertsThenFindsTheSameIdInsideTheProcessSpan()
    {
        var documents = new Documents();
        var reply = await PlaceAsync(documents);

        Assert.Equal("ok-1", reply.OrderId);
        Assert.Equal(["upsert ok-1 alice", "find ok-1"], documents.Calls);
        Assert.All(documents.Spans, s => Assert.Equal("demo.order.process", s));
        Assert.DoesNotContain(_logger.Entries, e => e.Level == LogLevel.Warning);
        Assert.Equal(ActivityStatusCode.Unset, _spans.Single("demo.order.process").Status);
    }

    [Fact]
    public async Task Timeout_IsAWarnTheOrderSucceedsAndNoFindFollows()
    {
        var hang = new TaskCompletionSource();
        var documents = new Documents(() => hang.Task);
        var reply = await PlaceAsync(documents, TimeSpan.FromMilliseconds(50));

        Assert.Equal(("ok-1", "processed"), (reply.OrderId, reply.Status));
        var warning = Warning();
        Assert.Equal("order document not stored", warning.Message);
        Assert.Equal(("mongodb", "TimeoutException"), ((string?)warning.Attributes["db.system.name"], (string?)warning.Attributes["error.type"]));
        Assert.Null(warning.Exception);
        var span = _spans.Single("demo.order.process");
        Assert.Equal(ActivityStatusCode.Unset, span.Status);
        Assert.Equal(span.SpanId.ToHexString(), warning.SpanId);

        // The upsert ends after the order was answered: the find is skipped.
        hang.SetResult();
        await Task.Delay(50);
        Assert.Equal(["upsert ok-1 alice"], documents.Calls);
    }

    [Fact]
    public async Task ServerDown_IsAWarnWithTheDriverErrorAndTheOrderSucceeds()
    {
        // The driver's server-selection timeout (= the bound) ends the call with a TimeoutException.
        var documents = new Documents(() => Task.FromException(new TimeoutException("server selection")));
        var reply = await PlaceAsync(documents);

        Assert.Equal("processed", reply.Status);
        var warning = Warning();
        Assert.Equal("TimeoutException", warning.Attributes["error.type"]);
        Assert.IsType<TimeoutException>(warning.Exception);
        Assert.Equal(["upsert ok-1 alice"], documents.Calls);
        Assert.Equal(ActivityStatusCode.Unset, _spans.Single("demo.order.process").Status);
        Assert.Contains(_logger.Entries, e => e.Message == "order processed");
    }

    [Fact]
    public async Task AMissingDocument_IsAWarn()
    {
        var reply = await PlaceAsync(new Documents(found: false));
        Assert.Equal("processed", reply.Status);
        Assert.Equal("InvalidOperationException", Warning().Attributes["error.type"]);
    }

    [Fact]
    public async Task OnlyOk_IsCopied()
    {
        var documents = new Documents();
        await Assert.ThrowsAsync<Grpc.Core.RpcException>(() => new OrderProcessor(new Store(), _logger, "r1", documents: documents)
            .PlaceAsync(new PlaceOrderRequest { OrderId = "ord-2", Customer = "bob", Amount = 5000, Scenario = Scenario.BusinessError }, CancellationToken.None));
        Assert.Empty(documents.Calls);
    }

    [Fact]
    public async Task Closer_ClosesTheClientWithinItsTimeout()
    {
        var closed = false;
        var closer = new MongoClientCloser(() => closed = true, new RecordingLogger<MongoClientCloser>());
        await closer.StartAsync(CancellationToken.None);
        await closer.StopAsync(CancellationToken.None);
        Assert.True(closed);
        Assert.Equal(TimeSpan.FromMilliseconds(500), MongoClientCloser.CloseTimeout);
    }
}
