using System.Diagnostics.Metrics;
using OpenTelemetry.Metrics;

namespace StaffOps.OtelHelper.Metrics
{
    /// <summary>
    /// The view on the database driver meters (task C14a fix round 1, design D-NET15): Npgsql names
    /// an unnamed pool after its connection string without <c>Password</c> (other secret keys such as
    /// <c>SSL Password</c> stay) and MySqlConnector after its connection string without the password
    /// keys (<c>Certificate Password</c> stays), in the attribute <c>db.client.connection.pool.name</c>
    /// / <c>pool.name</c> of every metric point. That is a secret and a high-cardinality value; Go
    /// never puts the DSN on pool metrics. The view keeps an allowlist of attribute keys (the
    /// semantic-convention keys the drivers write or may write, without the pool name), so the
    /// pools of one meter are merged. Scoped by meter name: every other meter is untouched. Added
    /// by core whoever subscribed the meter (the Sql package or the application). Task A55 adds the
    /// SqlClient duration's allowlist and drops a driver's duration the helper records itself.
    /// </summary>
    internal static class DbMetricViews
    {
        internal const string NpgsqlMeter = "Npgsql";
        internal const string MySqlConnectorMeter = "MySqlConnector";

        /// <summary>The meter of <c>OpenTelemetry.Instrumentation.SqlClient</c> (its assembly name; verified at 1.21.0).</summary>
        internal const string SqlClientMeter = "OpenTelemetry.Instrumentation.SqlClient";

        /// <summary>The drivers whose duration the helper records itself (<see cref="DbOperationDuration"/>, task A55).</summary>
        internal static readonly string[] Drivers = { NpgsqlMeter, MySqlConnectorMeter };

        /// <summary>
        /// SqlClient 1.21.0 records <c>db.client.operation.duration</c> sampled or not, with
        /// <c>db.system.name</c>, <c>db.namespace</c>, <c>server.address</c>, <c>server.port</c>,
        /// <c>error.type</c>, <c>db.response.status_code</c>, and also <c>db.query.summary</c> (text
        /// commands) or the stored-procedure keys; the last two groups are not kept (task A55, owner
        /// rulings 2026-12-01: no <c>db.operation.name</c>, no <c>db.query.summary</c> on this metric).
        /// </summary>
        internal static readonly string[] SqlClientKeys =
        {
            "db.system.name", "db.namespace", "server.address", "server.port", "error.type", "db.response.status_code",
        };

        /// <summary>Npgsql 10.0.3 writes <c>db.system.name</c>, <c>server.address</c>, <c>server.port</c>, <c>db.client.connection.state</c> (and the pool name).</summary>
        internal static readonly string[] NpgsqlKeys =
        {
            "db.system.name", "db.namespace", "server.address", "server.port", "db.client.connection.state",
            "db.operation.name", "db.collection.name", "db.query.summary", "db.response.status_code", "error.type",
        };

        /// <summary>Npgsql 10's name of the pool limit, and the semantic-conventions v1.45 name it is exported as (specs/semconv-v1.45 SV-D5).</summary>
        internal const string ConnectionMax = "db.client.connection.max";

        /// <inheritdoc cref="ConnectionMax"/>
        internal const string ConnectionLimit = "db.client.connection.limit";

        /// <summary>MySqlConnector 2.6.2 and 3.0.0 write <c>state</c> (and <c>pool.name</c>). Its pre-stable <c>db.client.connections.*</c> family is kept whole, <c>connections.max</c> included (SV-D5).</summary>
        internal static readonly string[] MySqlConnectorKeys =
        {
            "state", "db.system.name", "db.namespace", "server.address", "server.port", "db.client.connection.state", "error.type",
        };

        /// <summary>
        /// The stream for <paramref name="instrument"/>: null for another meter; Drop when
        /// <paramref name="dropped"/> (the helper's own drop rules) or when the helper records the
        /// driver's duration itself (<paramref name="replaced"/>: the driver meters it records for,
        /// task A55); else the allowlisted keys.
        /// </summary>
        internal static MetricStreamConfiguration? View(Instrument instrument, Func<Instrument, bool> dropped, IReadOnlyCollection<string>? replaced = null)
        {
            var keys = instrument.Meter.Name switch
            {
                NpgsqlMeter => NpgsqlKeys,
                MySqlConnectorMeter => MySqlConnectorKeys,
                SqlClientMeter when instrument.Name == DbOperationDuration.InstrumentName => SqlClientKeys,
                _ => null,
            };
            if (keys is null)
            {
                return null;
            }

            var helperRecords = instrument.Name == DbOperationDuration.InstrumentName && replaced?.Contains(instrument.Meter.Name) == true;
            return dropped(instrument) || helperRecords
                ? MetricStreamConfiguration.Drop
                : new MetricStreamConfiguration { TagKeys = keys, Name = IsPoolLimit(instrument) ? ConnectionLimit : null };
        }

        /// <summary>
        /// Whether a disabled-metric pattern names <paramref name="instrument"/>: by its own name, or, for
        /// Npgsql's pool limit, by either the old or the v1.45 name (SV4), so a pattern written for one
        /// name still holds after the rename.
        /// </summary>
        internal static bool Matches(Instrument instrument, Func<string, bool> pattern)
            => pattern(instrument.Name) || (IsPoolLimit(instrument) && (pattern(ConnectionMax) || pattern(ConnectionLimit)));

        private static bool IsPoolLimit(Instrument instrument)
            => instrument.Meter.Name == NpgsqlMeter && instrument.Name is ConnectionMax or ConnectionLimit;
    }
}
