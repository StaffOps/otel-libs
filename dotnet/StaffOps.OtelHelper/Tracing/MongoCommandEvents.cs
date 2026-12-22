using System.Collections.Concurrent;
using System.Diagnostics;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// What the <c>StaffOps.OtelHelper.Mongo</c> settings extension knows of one client
    /// (specs/mongodb-instrumentation MG-D7 item 4, MG-D2 "Server"): the configured address and the
    /// metric-target option (MG-D6). Plain values, so the core needs no MongoDB.Driver reference.
    /// </summary>
    internal sealed class MongoClientInfo
    {
        internal MongoClientInfo(string? address, int? port, bool metricTarget)
        {
            Address = address;
            Port = port;
            MetricTarget = metricTarget;
        }

        /// <summary>The configured <c>server.address</c>: the seed list, or <c>mongodb+srv://host</c>; null when unknown.</summary>
        internal string? Address { get; }

        /// <summary>The configured <c>server.port</c>: only for a single endpoint on a port other than 27017.</summary>
        internal int? Port { get; }

        /// <summary>Whether the duration metric carries <c>db.namespace</c> and <c>db.collection.name</c>.</summary>
        internal bool MetricTarget { get; }
    }

    /// <summary>
    /// The values the package's subscriber reads from a <c>CommandStartedEvent</c> (MG-D7 item 0,
    /// "Subscriber's values"; Q20): read from <c>CommandStartedEvent.Command</c>, which the driver
    /// publishes on the same thread just before it starts the command activity
    /// (MongoDB.Driver 3.14.1 <c>Core/Connections/CommandEventHelper.cs</c>: the event at 308-317,
    /// then <c>TrackCommandState</c> starts the activity at 756).
    /// </summary>
    internal sealed class MongoStartedCommand
    {
        /// <summary>The command name (the first key of the command document).</summary>
        internal required string CommandName { get; init; }

        /// <summary>The command's database.</summary>
        internal required string Database { get; init; }

        /// <summary>The driver's request id (process-wide counter, <c>RequestMessage.GetNextRequestId</c>): the key of the later succeeded or failed event.</summary>
        internal int RequestId { get; init; }

        /// <summary>The client the subscriber belongs to.</summary>
        internal MongoClientInfo? Client { get; init; }

        /// <summary>The command document's <c>txnNumber</c>, when present.</summary>
        internal long? TxnNumber { get; init; }

        /// <summary>Whether the command runs in a transaction (the document has <c>autocommit</c>).</summary>
        internal bool InTransaction { get; init; }

        /// <summary>A <c>getMore</c>'s cursor id, from the request.</summary>
        internal long? CursorId { get; init; }

        /// <summary>A <c>getMore</c>'s collection, from the request's <c>collection</c> field.</summary>
        internal string? Collection { get; init; }

        /// <summary>The requests the command sends (<c>documents</c>, <c>updates</c>, <c>deletes</c>, client bulk <c>ops</c>); 0 for others.</summary>
        internal int RequestCount { get; init; }

        /// <summary>An <c>aggregate</c> whose pipeline has <c>$out</c> or <c>$merge</c> (a write, for the retry error rule).</summary>
        internal bool AggregateWrites { get; init; }

        /// <summary>A sensitive command (redacted by the driver, no command activity): its failure has no server code and no message.</summary>
        internal bool Sensitive { get; init; }

        /// <summary>
        /// A sensitive command's peer: the host (or IP, or socket path) of the started event's connection
        /// endpoint, as the driver writes <c>server.address</c> on a command span (<c>MongoTelemetry.cs</c>
        /// <c>AddConnectionTagsForSampling</c>); null for other commands, whose command span gives it.
        /// </summary>
        internal string? PeerAddress { get; init; }

        /// <summary>The port of <see cref="PeerAddress"/> (none for a Unix socket).</summary>
        internal int? PeerPort { get; init; }
    }

    /// <summary>
    /// The errors the package's subscriber reads from a <c>CommandSucceededEvent</c> reply (MG-D7
    /// item 5): the write error with the lowest index (<c>writeErrors</c>, or the <c>ok: 0</c> entries
    /// of a client bulk's reply cursor) and the <c>writeConcernError</c>.
    /// </summary>
    internal sealed class MongoReplyErrors
    {
        /// <summary>The code of the write error with the lowest index, when the reply has one.</summary>
        internal int? WriteErrorCode { get; init; }

        /// <summary>
        /// The code of the <c>ok: 0</c> result entry with the lowest <c>idx</c> of a reply cursor
        /// (<c>bulkWrite</c>, <c>getMore</c>): a write error only in a client bulk, where the core uses it.
        /// </summary>
        internal int? CursorWriteErrorCode { get; init; }

        /// <summary>The <c>writeConcernError.code</c>, when present.</summary>
        internal int? WriteConcernCode { get; init; }

        /// <summary>The <c>writeConcernError.errmsg</c> (the message the driver gives its exception), when present.</summary>
        internal string? WriteConcernMessage { get; init; }
    }

    /// <summary>
    /// The bridge between the package's command-event subscriber and the core's span rules
    /// (<see cref="MongoSpanRules"/>): one per-thread slot for the started values, consumed by the
    /// start step of the command activity that follows on the same thread, and a request-id map for
    /// the succeeded and failed events, which arrive after the start (and, for a success, after the
    /// command activity stopped: <c>CommandEventHelper.cs</c> 387-397).
    /// </summary>
    internal static class MongoCommandEvents
    {
        /// <summary>Above this many open requests a new one is not tracked (memory bound; its reply errors are lost).</summary>
        internal const int MaxRequests = 10_000;

        [ThreadStatic]
        private static MongoStartedCommand? t_slot;

        private static readonly ConcurrentDictionary<int, MongoCommandEntry> s_requests = new();
        private static readonly ConcurrentDictionary<(string? Address, int? Port, bool MetricTarget), MongoClientInfo> s_clients = new();

        // The size of s_requests, kept by hand (ConcurrentDictionary.Count takes every lock: review M4).
        private static int s_open;

        // Failures reported once through the diagnostics sink by the sanitizing processor (review L1).
        private static int s_overflow;
        private static int s_subscriberFailed;
        private static string s_subscriberFailedType = string.Empty;

        /// <summary>Open requests (tests).</summary>
        internal static int OpenRequests => Volatile.Read(ref s_open);

        /// <summary>An exception the package's subscriber swallowed: one warning later (principle 8), never its text.</summary>
        internal static void MarkSubscriberFailed(Exception e)
        {
            if (Interlocked.Exchange(ref s_subscriberFailed, 1) == 0)
            {
                Volatile.Write(ref s_subscriberFailedType, e.GetType().Name);
            }
        }

        /// <summary>Writes the pending failure warnings once each (the sink also dedups by key).</summary>
        internal static void ReportFailures(Diagnostics.IOtelHelperDiagnostics diagnostics)
        {
            if (Volatile.Read(ref s_overflow) == 1 && Interlocked.Exchange(ref s_overflow, 2) == 1)
            {
                diagnostics.ReportOnce("mongo-requests-overflow", Diagnostics.DiagnosticLevel.Warn,
                    "MongoDB: more commands were open than the helper tracks; their write-error codes and error labels are missing",
                    ("limit", MaxRequests.ToString(System.Globalization.CultureInfo.InvariantCulture)));
            }

            if (Volatile.Read(ref s_subscriberFailed) == 1 && Interlocked.Exchange(ref s_subscriberFailed, 2) == 1)
            {
                diagnostics.ReportOnce("mongo-subscriber-failed", Diagnostics.DiagnosticLevel.Warn,
                    "MongoDB: a command event could not be read; that call may lack its write-error code, attempt events or address",
                    ("error", Volatile.Read(ref s_subscriberFailedType)));
            }
        }

        /// <summary>
        /// A started command: the slot is cleared first, then filled. A sensitive command gets no
        /// command activity, so it is not left in the slot; its entry goes straight to the operation
        /// span current on this thread, if any.
        /// </summary>
        internal static void Started(MongoStartedCommand command)
        {
            t_slot = null;
            if (command.Sensitive)
            {
                MongoSpanRules.AddSensitive(Activity.Current, command);
                return;
            }

            t_slot = command;
        }

        /// <summary>
        /// The slot's values for a starting command activity, only when the command name and database
        /// match (a stale value of a command that started no activity is never used); the slot is
        /// cleared either way.
        /// </summary>
        internal static MongoStartedCommand? Take(string? commandName, string? database)
        {
            var value = t_slot;
            t_slot = null;
            return value is not null && value.CommandName == commandName && value.Database == database ? value : null;
        }

        /// <summary>Clears this thread's slot (tests).</summary>
        internal static void ClearSlot() => t_slot = null;

        /// <summary>Tracks <paramref name="entry"/> under its request id until the succeeded or failed event.</summary>
        internal static void Track(int requestId, MongoCommandEntry entry)
        {
            if (Interlocked.Increment(ref s_open) > MaxRequests)
            {
                Interlocked.Decrement(ref s_open);
                Interlocked.CompareExchange(ref s_overflow, 1, 0);
                return;
            }

            if (!s_requests.TryAdd(requestId, entry))
            {
                // The id is already tracked (not expected: the driver's counter is process-wide).
                s_requests[requestId] = entry;
                Interlocked.Decrement(ref s_open);
            }
        }

        private static bool Remove(int requestId, out MongoCommandEntry? entry)
        {
            if (s_requests.TryRemove(requestId, out entry))
            {
                Interlocked.Decrement(ref s_open);
                return true;
            }

            return false;
        }

        /// <summary>Stops tracking <paramref name="requestId"/> (the operation ended).</summary>
        internal static void Forget(int requestId) => Remove(requestId, out _);

        /// <summary>A succeeded command: its reply's write and write-concern errors go to its entry.</summary>
        internal static void Succeeded(int requestId, MongoReplyErrors? errors)
        {
            if (Remove(requestId, out var entry) && entry is not null && errors is not null)
            {
                entry.ApplyReply(errors);
            }
        }

        /// <summary>A failed command: its error labels (and, for a sensitive command, its exception type) go to its entry.</summary>
        internal static void Failed(int requestId, string? exceptionType, bool noWritesPerformed)
        {
            if (Remove(requestId, out var entry) && entry is not null)
            {
                entry.ApplyFailure(exceptionType, noWritesPerformed);
            }
        }

        /// <summary>Records a client configured through the extension (the registry of item 4).</summary>
        internal static void RegisterClient(MongoClientInfo client) => s_clients.TryAdd((client.Address, client.Port, client.MetricTarget), client);

        /// <summary>The only registered configured address, or null when none or several are registered.</summary>
        internal static MongoClientInfo? SingleClient() => SingleClient(out _);

        /// <summary>
        /// The only registered configured address, or null when none or several addresses are registered.
        /// Clients with that one address but different options (review L5) make <paramref name="ambiguous"/>
        /// true and give the address with the default options.
        /// </summary>
        internal static MongoClientInfo? SingleClient(out bool ambiguous)
        {
            ambiguous = false;
            MongoClientInfo? first = null;
            foreach (var client in s_clients.Values)
            {
                if (first is null)
                {
                    first = client;
                }
                else if (client.Address != first.Address || client.Port != first.Port)
                {
                    return null;
                }
                else
                {
                    ambiguous = true;
                }
            }

            return first is not null && ambiguous ? new MongoClientInfo(first.Address, first.Port, metricTarget: true) : first;
        }

        /// <summary>Forgets every registered client and open request (tests).</summary>
        internal static void ResetForTests()
        {
            s_clients.Clear();
            s_requests.Clear();
            Volatile.Write(ref s_open, 0);
            Volatile.Write(ref s_overflow, 0);
            Volatile.Write(ref s_subscriberFailed, 0);
            t_slot = null;
        }
    }
}
