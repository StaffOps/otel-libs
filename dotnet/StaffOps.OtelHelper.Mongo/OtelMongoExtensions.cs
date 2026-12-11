using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;
using MongoDB.Driver;
using MongoDB.Driver.Core.Events;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Tracing;

namespace StaffOps.OtelHelper.Mongo
{
    /// <summary>
    /// Options of <see cref="OtelMongoExtensions.WithOtelHelper"/>.
    /// </summary>
    public sealed class OtelMongoOptions
    {
        /// <summary>
        /// Whether the <c>db.client.operation.duration</c> points of this client carry
        /// <c>db.namespace</c> and <c>db.collection.name</c> (default <c>true</c>). <c>false</c> drops
        /// them from the metric only; spans keep them.
        /// </summary>
        public bool MetricTarget { get; set; } = true;
    }

    /// <summary>
    /// MongoDB instrumentation as an opt-in subpackage (specs/mongodb-instrumentation, design MG-D7).
    /// </summary>
    /// <remarks>
    /// The spans are the MongoDB .NET driver's own (<c>MongoDB.Driver</c> 3.9 or later, its
    /// <c>ActivitySource</c> <c>MongoDB.Driver</c>, which is also the spans' instrumentation scope):
    /// one CLIENT span per API call, which the helper's sanitizing processor fixes — name
    /// <c>{operation} {collection}</c>, <c>db.operation.name</c> = the command the call sends, the
    /// configured <c>server.address</c>, the last attempt's node in <c>network.peer.*</c>, status
    /// <c>ERROR</c> without description and <c>error.type</c> = the server code or the exception type
    /// on a failure, Unset on success and on the caller's cancellation, one
    /// <c>otelhelper.db.attempt_failed</c> event per failed attempt the driver retried. The driver's
    /// per-attempt command spans are not exported. The duration metric and the failure records use
    /// the scope <c>StaffOps.OtelHelper.Mongo</c>. Do not add the <c>MongoDB.Driver</c> source
    /// yourself: <see cref="OtelMongoExtensions.AddOtelHelperMongo"/> does.
    /// </remarks>
    public static class OtelMongoExtensions
    {
        /// <summary>The driver's <c>ActivitySource</c> name (<c>MongoTelemetry.ActivitySourceName</c>).</summary>
        public const string ActivitySourceName = MongoSpanRules.Source;

        /// <summary>The scope of the duration metric and of the failure records.</summary>
        public const string ScopeName = MongoSpanRules.MeterName;

        /// <summary>
        /// Subscribes the driver's spans (<c>AddSource("MongoDB.Driver")</c> on the tracer provider,
        /// so a <c>DisabledTracers</c> pattern does not remove it) and adds the meter
        /// <c>StaffOps.OtelHelper.Mongo</c> to <c>AddOtelHelper</c>'s additional meters, so the
        /// helper records <c>db.client.operation.duration</c> once per operation, sampled or not,
        /// while it exports metrics. Call <c>AddOtelHelper</c> too, and configure each client with
        /// <see cref="WithOtelHelper"/>.
        /// </summary>
        public static IServiceCollection AddOtelHelperMongo(this IServiceCollection services)
        {
            ArgumentNullException.ThrowIfNull(services);

            services.ConfigureOpenTelemetryTracerProvider(builder => builder.AddSource(ActivitySourceName));

            // The marker that turns the core's MongoDB rules on for this container (review M3).
            services.TryAddSingleton<MongoRulesMarker>();

            // PostConfigure: after every Configure, so an application that replaces the list in a later
            // Configure<TelemetryOptions> does not drop the meter.
            services.PostConfigure<TelemetryOptions>(options =>
            {
                options.AdditionalMeters ??= new();
                if (!options.AdditionalMeters.Contains(ScopeName))
                {
                    options.AdditionalMeters.Add(ScopeName);
                }
            });

            return services;
        }

        /// <summary>
        /// Configures <paramref name="settings"/> for the helper and returns them: records the client's
        /// configured address (the seed list, sorted and comma-joined, at most five, with ports when
        /// one of several is not 27017; <c>mongodb+srv://host</c> for an SRV string; never the
        /// credentials) and subscribes the command events the span rules need (the <c>txnNumber</c>
        /// that tells a retry from the next batch, the replies' write and write-concern error codes,
        /// error labels, a <c>getMore</c>'s collection and cursor id, the number of requests of a
        /// bulk). The existing <see cref="MongoClientSettings.ClusterConfigurator"/> still runs first.
        /// Call it before the settings are frozen (before <c>new MongoClient(settings)</c>); a client
        /// built without it has no <c>server.address</c>, no write-error codes and no attempt events
        /// between write batches (one warning).
        /// </summary>
        /// <exception cref="ArgumentNullException"><paramref name="settings"/> is null.</exception>
        /// <exception cref="InvalidOperationException">The settings are frozen (a client already uses them).</exception>
        public static MongoClientSettings WithOtelHelper(this MongoClientSettings settings, Action<OtelMongoOptions>? configure = null)
        {
            ArgumentNullException.ThrowIfNull(settings);
            if (settings.IsFrozen)
            {
                throw new InvalidOperationException(
                    "WithOtelHelper(): the MongoClientSettings are frozen (a MongoClient already uses them); call it before new MongoClient(settings), or on settings.Clone()");
            }

            var options = new OtelMongoOptions();
            configure?.Invoke(options);

            var (address, port) = MongoConfiguredAddress.Of(settings);
            var client = new MongoClientInfo(address, port, options.MetricTarget);
            MongoCommandEvents.RegisterClient(client);
            var subscriber = new MongoCommandSubscriber(client);

            var previous = settings.ClusterConfigurator;
            settings.ClusterConfigurator = builder =>
            {
                previous?.Invoke(builder);
                builder.Subscribe<CommandStartedEvent>(subscriber.Started);
                builder.Subscribe<CommandSucceededEvent>(subscriber.Succeeded);
                builder.Subscribe<CommandFailedEvent>(subscriber.Failed);
            };
            return settings;
        }
    }
}
