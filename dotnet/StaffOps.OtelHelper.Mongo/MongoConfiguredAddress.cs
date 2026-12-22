using System.Globalization;
using MongoDB.Driver;
using MongoDB.Driver.Core.Configuration;

namespace StaffOps.OtelHelper.Mongo
{
    /// <summary>
    /// The configured <c>server.address</c> / <c>server.port</c> of a client (specs/mongodb-instrumentation
    /// MG-D2 "Server", MG-D7 item 4), read from <see cref="MongoClientSettings"/> as Go reads them from
    /// the connection string: the seed endpoints sorted (ordinal) and comma-joined, at most five, with
    /// their ports when there are several and one is not 27017; <c>mongodb+srv://host</c> for an SRV
    /// string; <c>server.port</c> only for a single endpoint on another port. Never credentials or
    /// options. <see cref="MongoClientSettings.FromConnectionString(string)"/> keeps the SRV name in
    /// <see cref="MongoClientSettings.Servers"/> with <see cref="ConnectionStringScheme.MongoDBPlusSrv"/>
    /// (it resolves the URL without resolving hosts: MongoDB.Driver 3.14.1
    /// <c>MongoClientSettings.cs</c> 929-931, 982-983; <c>Core/Configuration/ConnectionString.cs</c> 661-671).
    /// </summary>
    internal static class MongoConfiguredAddress
    {
        internal const int DefaultPort = 27017;

        internal const int MaxEndpoints = 5;

        internal static (string? Address, int? Port) Of(MongoClientSettings settings)
        {
            var servers = settings.Servers?.Where(s => s is not null && !string.IsNullOrEmpty(s.Host)).ToList() ?? new List<MongoServerAddress>();
            if (servers.Count == 0)
            {
                return (null, null);
            }

            if (settings.Scheme == ConnectionStringScheme.MongoDBPlusSrv)
            {
                return ("mongodb+srv://" + Host(servers[0].Host), null);
            }

            if (servers.Count == 1)
            {
                var only = servers[0];
                var host = Host(only.Host);
                return IsSocket(host) || only.Port == DefaultPort ? (host, null) : (host, only.Port);
            }

            var withPorts = servers.Any(s => !IsSocket(Host(s.Host)) && s.Port != DefaultPort);
            var names = servers.Select(s => Text(Host(s.Host), s.Port, withPorts)).ToList();
            names.Sort(StringComparer.Ordinal);
            return (string.Join(",", names.Take(MaxEndpoints)), null);
        }

        /// <summary>The host without IPv6 brackets.</summary>
        private static string Host(string host)
            => host.Length > 2 && host[0] == '[' && host[^1] == ']' ? host[1..^1] : host;

        private static bool IsSocket(string host) => host.EndsWith(".sock", StringComparison.Ordinal);

        private static string Text(string host, int port, bool withPort)
        {
            if (!withPort || IsSocket(host))
            {
                return host;
            }

            var portText = port.ToString(CultureInfo.InvariantCulture);
            return host.Contains(':', StringComparison.Ordinal) ? $"[{host}]:{portText}" : $"{host}:{portText}";
        }
    }
}
