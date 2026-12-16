using MongoDB.Bson;
using MongoDB.Driver;

namespace StaffOps.OtelLibs.Demo.Backend;

/// <summary>The MongoDB copy of an order (MongoDB design MG-D10): one upsert and one find on the same id.</summary>
public interface IOrderDocuments
{
    /// <summary>Upserts the document of <paramref name="order"/> (<c>_id</c> = the PostgreSQL order id).</summary>
    Task UpsertAsync(StoredOrder order, CancellationToken cancellationToken);

    /// <summary>True when the document with <paramref name="id"/> exists.</summary>
    Task<bool> FindAsync(string id, CancellationToken cancellationToken);
}

/// <summary>The MongoDB names of this language (MG-D10): never the PostgreSQL database's name.</summary>
public static class OrderDocumentNames
{
    /// <summary>The database (<c>db.namespace</c> of the spans; differs from <c>demo_dotnet</c>).</summary>
    public const string Database = "demo_mongo_" + DemoSettings.Lang;

    /// <summary>The collection.</summary>
    public const string Collection = "orders";
}

/// <summary>
/// <see cref="IOrderDocuments"/> through the MongoDB driver configured by the helper
/// (<c>WithOtelHelper</c>): the spans <c>update orders</c> and <c>find orders</c>. The client is closed by
/// <see cref="Close"/> in the shutdown order, not by the container.
/// </summary>
[System.Diagnostics.CodeAnalysis.ExcludeFromCodeCoverage(Justification = "Needs MongoDB: exercised by the cluster run (MT11).")]
public sealed class MongoOrderDocuments(MongoClient client) : IOrderDocuments
{
    private readonly IMongoCollection<BsonDocument> _orders =
        client.GetDatabase(OrderDocumentNames.Database).GetCollection<BsonDocument>(OrderDocumentNames.Collection);

    /// <inheritdoc />
    public Task UpsertAsync(StoredOrder order, CancellationToken cancellationToken)
    {
        UpdateDefinition<BsonDocument> set = new BsonDocument("$set", new BsonDocument
        {
            { "customer", order.Customer },
            { "amount", (double)order.Amount },
            { "scenario", order.Scenario },
            { "updated_at", order.UpdatedAt.UtcDateTime },
        });
        return _orders.UpdateOneAsync(Id(order.Id), set, new UpdateOptions { IsUpsert = true }, cancellationToken);
    }

    /// <inheritdoc />
    public async Task<bool> FindAsync(string id, CancellationToken cancellationToken) =>
        await _orders.Find(Id(id)).FirstOrDefaultAsync(cancellationToken) is not null;

    /// <summary>Closes the client's connections.</summary>
    public void Close() => client.Dispose();

    private static FilterDefinition<BsonDocument> Id(string id) => new BsonDocument("_id", id);
}

/// <summary>Closes the MongoDB client at stop, after the server stopped, within <see cref="CloseTimeout"/> (MT11).</summary>
public sealed class MongoClientCloser(Action close, ILogger<MongoClientCloser> logger) : IHostedService
{
    /// <summary>The close's own timeout.</summary>
    public static readonly TimeSpan CloseTimeout = TimeSpan.FromMilliseconds(500);

    /// <inheritdoc />
    public Task StartAsync(CancellationToken cancellationToken) => Task.CompletedTask;

    /// <inheritdoc />
    public Task StopAsync(CancellationToken cancellationToken) =>
        ShutdownSteps.RunBlockingAsync("mongodb client close", close, CloseTimeout, logger);
}
