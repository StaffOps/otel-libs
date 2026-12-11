using System.Diagnostics;
using System.Globalization;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>What a <c>MongoDB.Driver</c> activity is (MG-D7 item 0: by its creation tags, not its parentage).</summary>
    internal enum MongoSpanKind
    {
        /// <summary>Neither of the shapes below.</summary>
        Other,

        /// <summary>A command span (<c>db.command.name</c>).</summary>
        Command,

        /// <summary>An operation span (<c>db.operation.name</c>), or an orphan command promoted to one.</summary>
        Operation,

        /// <summary>The <c>transaction</c> pseudo span (only <c>db.system.name</c>): exported as INTERNAL (owner ruling 2026-12-11).</summary>
        Transaction,
    }

    /// <summary>One error of one command attempt: the server code, the exception's type, message and stack.</summary>
    internal sealed class MongoError
    {
        internal int? Code { get; init; }

        internal string? Type { get; init; }

        internal string? Message { get; init; }

        internal string? Stack { get; init; }
    }

    /// <summary>
    /// The state of one command of an operation (MG-D7 item 1, r4.4: one entry per command). A retry
    /// replaces the entry of the command it retries; <see cref="Previous"/> keeps the replaced
    /// attempts' error that the driver may throw instead of the last one.
    /// </summary>
    internal sealed class MongoCommandEntry
    {
        internal MongoCommandEntry(MongoActivityState owner, string name)
        {
            Owner = owner;
            Name = name;
        }

        /// <summary>The operation state the entry belongs to (its lock guards the entry).</summary>
        internal MongoActivityState Owner { get; }

        internal string Name { get; }

        internal long? TxnNumber { get; init; }

        internal bool InTransaction { get; init; }

        /// <summary>Whether a failed retry throws the first attempt's error (reads), else the last one (writes).</summary>
        internal bool IsRead { get; init; }

        internal bool Sensitive { get; init; }

        internal int RequestCount { get; init; }

        /// <summary>This attempt's command error (failed command span, or a sensitive command's failed event).</summary>
        internal MongoError? Error { get; set; }

        /// <summary>The error of the attempts this one replaced, as the driver would throw it.</summary>
        internal MongoError? Previous { get; init; }

        /// <summary>Whether this attempt's error carries the label <c>NoWritesPerformed</c>.</summary>
        internal bool NoWritesPerformed { get; set; }

        internal int? WriteErrorCode { get; set; }

        internal int? WriteConcernCode { get; set; }

        internal string? WriteConcernMessage { get; set; }

        internal string? PeerAddress { get; set; }

        internal int? PeerPort { get; set; }

        /// <summary>Whether the attempt ended with an error a retry may follow: a command error (<c>ok: 0</c>, no reply) or a write-concern error.</summary>
        internal bool Failed => Error is not null || WriteConcernCode is not null;

        /// <summary>
        /// The command error of this entry as the driver throws it (MG-D7 item 1, r4.4): none when the
        /// last attempt succeeded; for a read the first failed attempt's; for a write the last one's,
        /// unless it is labelled <c>NoWritesPerformed</c> and an earlier attempt failed (MongoDB.Driver
        /// 3.8.0 and later; the package requires 3.9.0).
        /// </summary>
        internal MongoError? Effective()
        {
            if (Error is null)
            {
                return null;
            }

            if (IsRead)
            {
                return Previous ?? Error;
            }

            return NoWritesPerformed && Previous is not null ? Previous : Error;
        }

        internal void ApplyReply(MongoReplyErrors errors)
        {
            lock (Owner.Gate)
            {
                if (errors.WriteErrorCode is { } code)
                {
                    WriteErrorCode = code;
                }
                else if (errors.CursorWriteErrorCode is { } cursorCode && Owner.IsClientBulk)
                {
                    // A client bulk reports its write errors as ok: 0 entries of its reply cursor (MG-D7 item 5).
                    WriteErrorCode = cursorCode;
                }

                if (errors.WriteConcernCode is { } wce)
                {
                    WriteConcernCode = wce;
                    WriteConcernMessage = errors.WriteConcernMessage;
                }
            }
        }

        internal void ApplyFailure(string? exceptionType, bool noWritesPerformed)
        {
            lock (Owner.Gate)
            {
                NoWritesPerformed = noWritesPerformed;
                if (Sensitive)
                {
                    // No command span, a redacted reply: the type only (MG-D7 item 2, recorded gap).
                    Error = new MongoError { Type = exceptionType };
                }
            }
        }
    }

    /// <summary>The values computed once when an operation (or promoted) span stops (MG-D7 item 0, "Stop step").</summary>
    internal sealed class MongoFinal
    {
        internal required string OperationName { get; init; }

        internal required string DisplayName { get; init; }

        internal string? Database { get; init; }

        internal string? Collection { get; init; }

        internal bool Failed { get; init; }

        internal bool Cancelled { get; init; }

        internal string? ErrorType { get; init; }

        internal string? StatusCode { get; init; }

        internal string? RecordType { get; init; }

        internal string? RecordMessage { get; init; }

        internal string? RecordStack { get; init; }

        internal string? ServerAddress { get; init; }

        internal int? ServerPort { get; init; }

        internal string? PeerAddress { get; init; }

        internal int? PeerPort { get; init; }

        internal long? CursorId { get; init; }

        internal int? BatchSize { get; init; }

        internal bool MetricTarget { get; init; } = true;

        /// <summary>A command ran without the extension's subscriber: no configured address (warned once).</summary>
        internal bool ClientWithoutExtension { get; init; }

        /// <summary>No command and not exactly one registered client: no configured address (one diagnostics line).</summary>
        internal bool AddressUnknown { get; init; }

        /// <summary>The only registered address has clients with different options: the defaults were used (one diagnostics line).</summary>
        internal bool AmbiguousClientOptions { get; init; }

        internal DateTimeOffset End { get; init; }
    }

    /// <summary>The state the rules keep on one <c>MongoDB.Driver</c> activity (a custom property).</summary>
    internal sealed class MongoActivityState
    {
        internal MongoActivityState(Activity activity, MongoSpanKind kind)
        {
            Activity = activity;
            Kind = kind;
        }

        internal object Gate { get; } = new();

        internal Activity Activity { get; }

        internal MongoSpanKind Kind { get; }

        /// <summary>An orphan <c>getMore</c> or resume <c>aggregate</c> rewritten as an operation span.</summary>
        internal bool Promoted { get; init; }

        /// <summary>A command span that is neither harvested nor promoted (cleanup command, other orphan).</summary>
        internal bool Dropped { get; init; }

        /// <summary>A command span's operation (null for an orphan).</summary>
        internal MongoActivityState? Parent { get; init; }

        /// <summary>A command span's entry in its operation.</summary>
        internal MongoCommandEntry? Entry { get; init; }

        internal string? NativeName { get; init; }

        internal string? Database { get; init; }

        internal string? Collection { get; init; }

        internal long? RequestCursorId { get; init; }

        /// <summary>A client <c>bulkWrite</c>: native name <c>bulkWrite</c> on <c>admin</c> without a collection.</summary>
        internal bool IsClientBulk => NativeName == "bulkWrite" && Collection is null;

        internal MongoClientInfo? Client { get; set; }

        internal bool CommandWithoutClient { get; set; }

        /// <summary>A call without command whose only registered address has clients with different options (review L5).</summary>
        internal bool AmbiguousClientOptions { get; set; }

        internal string? FirstCommandName { get; set; }

        internal List<MongoCommandEntry> Entries { get; } = new();

        internal List<int> RequestIds { get; } = new();

        internal long? CursorId { get; set; }

        internal string? PeerAddress { get; set; }

        internal int? PeerPort { get; set; }

        internal bool Stopped { get; set; }

        internal MongoFinal? Final { get; set; }

        /// <summary>Whether the type-only <c>exception</c> event was added (the rewrite runs again on the exporter's pass).</summary>
        internal bool ExceptionEventAdded { get; set; }

        internal int RecordTaken;
    }

    /// <summary>The ADR-014 record of a failed MongoDB operation, from the harvested state (MG-D7 item 6).</summary>
    internal sealed record MongoRecord(string? Type, string? Message, string? Stack, string? ErrorType, string? StatusCode, DateTimeOffset Time);

    /// <summary>
    /// The rules for the spans of the MongoDB .NET driver's <c>ActivitySource</c> <c>MongoDB.Driver</c>
    /// (MongoDB.Driver ≥ 3.9, the package's floor; specs/mongodb-instrumentation design MG-D7, task MT9a). The driver
    /// starts one operation span per API call (<c>MongoTelemetry.StartOperationActivity</c>) and one
    /// command span per attempt under it (<c>StartCommandActivity</c>); MongoDB.Driver 3.7.0, 3.9.0 and
    /// 3.14.1 have the same <c>MongoTelemetry.cs</c>. The rules keep the operation span as the one
    /// CLIENT span per call and fix it (name, keys, configured address, status, <c>error.type</c>),
    /// drop the command spans from export after harvesting them into the operation's state, promote
    /// a caller-driven <c>getMore</c> and a change-stream resume <c>aggregate</c> (no operation parent)
    /// to operation spans, and make the <c>transaction</c> pseudo span an INTERNAL span without
    /// <c>db.system.name</c> and with status Unset (owner ruling 2026-12-11, k8s01 run mt7a).
    /// <para>
    /// The <b>start step</b> (<see cref="Start(Activity)"/>) and the <b>stop step</b> (<see cref="Stop"/>) are
    /// idempotent: the sanitizing processor's <c>OnStart</c> / <c>OnEnd</c> and the duration
    /// listener's <c>ActivityStarted</c> / <c>ActivityStopped</c> call them, whichever comes first
    /// does the work, so the span, the metric (<see cref="Metrics.DbOperationDuration"/>) and the
    /// record read the same state in either listener order.
    /// </para>
    /// </summary>
    internal static class MongoSpanRules
    {
        /// <summary>The driver's <c>ActivitySource</c> name (<c>MongoTelemetry.ActivitySourceName</c>).</summary>
        internal const string Source = "MongoDB.Driver";

        /// <summary>The package scope: the duration meter and the record category (MG-D9, owner Q11, Q14).</summary>
        internal const string MeterName = "StaffOps.OtelHelper.Mongo";

        /// <summary>The span event of a failed attempt that was retried (owner Q16, Q19).</summary>
        internal const string AttemptEventName = "otelhelper.db.attempt_failed";

        /// <summary>The custom property that holds the state.</summary>
        internal const string StateProperty = "staffops.otelhelper.mongo_state";

        internal const string SystemName = "mongodb";

        private const string Other = "_OTHER";

        /// <summary>
        /// The driver's native operation names that are not the command the call sends (MG-D7 item 2,
        /// read from the <c>OperationName</c> values in <c>Core/Operations</c> of MongoDB.Driver 3.14.1).
        /// <c>runCommand</c> is named by its first command.
        /// </summary>
        internal static readonly IReadOnlyDictionary<string, string> NameMap = new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["countDocuments"] = "aggregate",
            ["changeStream"] = "aggregate",
            ["createCollection"] = "create",
            ["createView"] = "create",
            ["dropCollection"] = "drop",
        };

        /// <summary>
        /// The native names that already are command names (MongoDB.Driver 3.14.1): a native name in
        /// neither this set, <see cref="NameMap"/> nor <c>runCommand</c> fails the completeness test.
        /// </summary>
        internal static readonly IReadOnlyCollection<string> CommandNames = new HashSet<string>(StringComparer.Ordinal)
        {
            "aggregate", "abortTransaction", "bulkWrite", "commitTransaction", "count", "createIndexes", "createSearchIndexes",
            "delete", "distinct", "dropDatabase", "dropIndexes", "dropSearchIndex", "find", "findAndModify", "insert",
            "listCollections", "listDatabases", "listIndexes", "mapReduce", "renameCollection", "update", "updateSearchIndex",
        };

        internal const string RunCommand = "runCommand";

        private static readonly HashSet<string> WriteCommands = new(StringComparer.Ordinal) { "insert", "update", "delete", "bulkWrite" };

        private static readonly HashSet<string> ReadCommands = new(StringComparer.Ordinal)
        {
            "find", "aggregate", "count", "distinct", "listCollections", "listIndexes", "listDatabases", "getMore",
        };

        private static readonly HashSet<string> BulkExceptions = new(StringComparer.Ordinal)
        {
            "MongoDB.Driver.Core.Operations.MongoBulkWriteOperationException",
            "MongoDB.Driver.MongoWriteConcernException",
            "MongoDB.Driver.MongoDuplicateKeyException",
        };

        private const string ClientBulkException = "MongoDB.Driver.ClientBulkWriteException";

        /// <summary>The exception the driver throws for a write-concern reply (<c>CommandUsingCommandMessageWireProtocol.cs</c> 538-541).</summary>
        internal const string WriteConcernException = "MongoDB.Driver.MongoWriteConcernException";

        /// <summary>The caller's cancellation; the driver's own timeouts are <c>System.TimeoutException</c> (MT9b spike).</summary>
        private static readonly HashSet<string> CancellationTypes = new(StringComparer.Ordinal)
        {
            "System.OperationCanceledException", "System.Threading.Tasks.TaskCanceledException",
        };

        /// <summary>The driver tags the rewrite removes from an operation or promoted span.</summary>
        private static readonly string[] RemovedKeys =
        {
            "db.operation.summary", "db.query.summary", "db.query.text", "db.command.name", "exception.type", "exception.message", "exception.stacktrace",
            "db.mongodb.lsid", "db.mongodb.txn_number", "db.mongodb.server_connection_id", "db.mongodb.driver_connection_id",
            "network.transport", "otel.status_description",
        };

        /// <summary>
        /// The non-public setter of <see cref="Activity.Kind"/>, null when this runtime has none. The public
        /// API is get-only at every step: <c>Activity.Kind</c> is <c>{ get; private set; }</c>, set once by
        /// <c>Activity.Create</c> from the kind the source asked for (dotnet/runtime release/10.0
        /// <c>Activity.cs</c> 170, 1182), and a sampler only reads <c>ActivityCreationOptions&lt;T&gt;.Kind</c>
        /// and returns an <see cref="ActivitySamplingResult"/>. The OpenTelemetry .NET instrumentations
        /// set the kind through this setter the same way (<c>ActivityInstrumentationHelper.SetKindProperty</c>).
        /// </summary>
        internal static readonly Action<Activity, ActivityKind>? KindSetter = CreateKindSetter();

        /// <summary>The state of <paramref name="activity"/>, when the start step ran.</summary>
        internal static MongoActivityState? StateOf(Activity activity) => activity.GetCustomProperty(StateProperty) as MongoActivityState;

        /// <summary>The kind of an activity of the driver's source, from its creation tags.</summary>
        internal static MongoSpanKind Classify(Activity activity)
        {
            if (activity.GetTagItem("db.command.name") is string)
            {
                return MongoSpanKind.Command;
            }

            if (activity.GetTagItem("db.operation.name") is string)
            {
                return MongoSpanKind.Operation;
            }

            return activity.OperationName == "transaction" ? MongoSpanKind.Transaction : MongoSpanKind.Other;
        }

        /// <summary>
        /// The start step (MG-D7 item 0): classifies the activity, creates its state, takes the
        /// subscriber's values; for a command under an operation decides (1) whether it retries the
        /// previous command, (2) adds the attempt event from the old command's error, (3) opens its
        /// entry. Command spans have <see cref="ActivityTraceFlags.Recorded"/> cleared, except promoted
        /// orphans. Idempotent; null for another source.
        /// </summary>
        internal static MongoActivityState? Start(Activity activity) => Start(activity, takeSlot: true);

        private static MongoActivityState? Start(Activity activity, bool takeSlot)
        {
            if (activity.Source.Name != Source)
            {
                return null;
            }

            if (StateOf(activity) is { } existing)
            {
                return existing;
            }

            var state = Create(activity, takeSlot);
            activity.SetCustomProperty(StateProperty, state);
            return state;
        }

        private static MongoActivityState Create(Activity activity, bool takeSlot)
        {
            var kind = Classify(activity);
            switch (kind)
            {
                case MongoSpanKind.Operation:
                    return new MongoActivityState(activity, kind)
                    {
                        NativeName = activity.GetTagItem("db.operation.name") as string,
                        Database = Text(activity, "db.namespace"),
                        Collection = Text(activity, "db.collection.name"),
                    };
                case MongoSpanKind.Command:
                    return CreateCommand(activity, takeSlot);
                case MongoSpanKind.Transaction:
                    // INTERNAL from the start, so a processor's OnStart already sees it.
                    MakeInternal(activity, KindSetter);
                    return new MongoActivityState(activity, kind);
                default:
                    return new MongoActivityState(activity, kind);
            }
        }

        private static MongoActivityState CreateCommand(Activity activity, bool takeSlot)
        {
            var name = (string)activity.GetTagItem("db.command.name")!;
            var database = Text(activity, "db.namespace");
            var started = takeSlot ? MongoCommandEvents.Take(name, database) : null;
            var parent = activity.Parent is { } p && p.Source.Name == Source ? Start(p, takeSlot: false) : null;
            if (parent is { Kind: MongoSpanKind.Operation, Promoted: false })
            {
                Unrecord(activity);
                if (name is "killCursors" or "endSessions")
                {
                    return new MongoActivityState(activity, MongoSpanKind.Command) { Dropped = true, Parent = parent };
                }

                var entry = OpenEntry(parent, name, started);
                return new MongoActivityState(activity, MongoSpanKind.Command) { Parent = parent, Entry = entry };
            }

            if (name is "getMore" or "aggregate")
            {
                // Promoted: the sampler's decision stands (MG-D7 item 1, r4.2).
                return new MongoActivityState(activity, MongoSpanKind.Operation)
                {
                    Promoted = true,
                    NativeName = name,
                    Database = database,
                    Collection = name == "getMore" ? started?.Collection : Text(activity, "db.collection.name"),
                    RequestCursorId = name == "getMore" ? started?.CursorId : null,
                    Client = started?.Client,
                    CommandWithoutClient = started is null,
                };
            }

            Unrecord(activity);
            return new MongoActivityState(activity, MongoSpanKind.Command) { Dropped = true };
        }

        /// <summary>Steps (1)–(3) of the start step for a command under an operation.</summary>
        private static MongoCommandEntry OpenEntry(MongoActivityState operation, string name, MongoStartedCommand? started)
        {
            lock (operation.Gate)
            {
                operation.FirstCommandName ??= name;
                if (started?.Client is { } client)
                {
                    operation.Client ??= client;
                }
                else if (started is null)
                {
                    operation.CommandWithoutClient = true;
                }

                var previous = operation.Entries.Count > 0 ? operation.Entries[^1] : null;
                var retry = false;
                MongoError? kept = null;
                if (previous is not null && IsRetry(previous, name, started))
                {
                    retry = true;
                    kept = previous.Effective() ?? previous.Previous;
                    if (previous.Error is { } failure && !operation.Stopped)
                    {
                        operation.Activity.AddEvent(AttemptEvent(failure, previous));
                    }
                }

                var entry = new MongoCommandEntry(operation, name)
                {
                    TxnNumber = started?.TxnNumber,
                    InTransaction = started?.InTransaction ?? false,
                    IsRead = ReadCommands.Contains(name) && !(name == "aggregate" && started?.AggregateWrites == true),
                    RequestCount = started?.RequestCount ?? 0,
                    Previous = kept,
                };
                if (retry)
                {
                    operation.Entries[^1] = entry;
                }
                else
                {
                    operation.Entries.Add(entry);
                }

                if (started is not null)
                {
                    operation.RequestIds.Add(started.RequestId);
                    MongoCommandEvents.Track(started.RequestId, entry);
                }

                return entry;
            }
        }

        /// <summary>
        /// Whether a command retries the previous one (MG-D7 item 1, r4.4): the previous ended with an
        /// error and has the same name; for <c>insert</c>, <c>update</c>, <c>delete</c> and
        /// <c>bulkWrite</c> also both <c>txnNumber</c>s present and equal, outside a transaction (two
        /// absent numbers are never equal); commit and abort also inside a transaction.
        /// </summary>
        internal static bool IsRetry(MongoCommandEntry previous, string name, MongoStartedCommand? started)
        {
            if (!previous.Failed || previous.Name != name)
            {
                return false;
            }

            if (WriteCommands.Contains(name))
            {
                return started is not null && previous.TxnNumber is { } before && started.TxnNumber is { } now && before == now
                    && !previous.InTransaction && !started.InTransaction;
            }

            return true;
        }

        /// <summary>The attempt event: <c>error.type</c>, <c>db.response.status_code</c> when the server sent a code, the attempt's peer; never a message or a stack.</summary>
        private static ActivityEvent AttemptEvent(MongoError failure, MongoCommandEntry attempt)
        {
            var tags = new ActivityTagsCollection();
            if (failure.Code is int code && code > 0)
            {
                var text = code.ToString(CultureInfo.InvariantCulture);
                tags["error.type"] = text;
                tags["db.response.status_code"] = text;
            }
            else
            {
                tags["error.type"] = string.IsNullOrEmpty(failure.Type) ? Other : failure.Type;
            }

            if (attempt.PeerAddress is { } address)
            {
                tags["network.peer.address"] = address;
                if (attempt.PeerPort is { } port)
                {
                    tags["network.peer.port"] = port;
                }
            }

            return new ActivityEvent(AttemptEventName, DateTimeOffset.UtcNow, tags);
        }

        /// <summary>
        /// A sensitive command (no command activity: the driver redacts it): an entry with only the
        /// failure type to come, on the operation span current when its started event was published.
        /// </summary>
        internal static void AddSensitive(Activity? current, MongoStartedCommand command)
        {
            if (current is null || current.Source.Name != Source || StateOf(current) is not { Kind: MongoSpanKind.Operation, Promoted: false } operation)
            {
                return;
            }

            lock (operation.Gate)
            {
                if (operation.Stopped)
                {
                    return;
                }

                operation.FirstCommandName ??= command.CommandName;
                if (command.Client is { } client)
                {
                    operation.Client ??= client;
                }

                // No command span to harvest: the peer comes from the started event's connection (review L2, run mt7a).
                var entry = new MongoCommandEntry(operation, command.CommandName)
                {
                    Sensitive = true,
                    PeerAddress = command.PeerAddress,
                    PeerPort = command.PeerAddress is null ? null : command.PeerPort,
                };
                if (entry.PeerAddress is not null)
                {
                    operation.PeerAddress = entry.PeerAddress;
                    operation.PeerPort = entry.PeerPort;
                }

                operation.Entries.Add(entry);
                operation.RequestIds.Add(command.RequestId);
                MongoCommandEvents.Track(command.RequestId, entry);
            }
        }

        private static void Unrecord(Activity activity) => activity.ActivityTraceFlags &= ~ActivityTraceFlags.Recorded;

        private static Action<Activity, ActivityKind>? CreateKindSetter()
        {
            try
            {
                return typeof(Activity).GetProperty(nameof(Activity.Kind))?.SetMethod?.CreateDelegate<Action<Activity, ActivityKind>>();
            }
            catch (ArgumentException)
            {
                // A setter of another signature: none.
                return null;
            }
        }

        /// <summary>Makes <paramref name="activity"/> INTERNAL through <paramref name="setter"/>; whether it is INTERNAL now.</summary>
        internal static bool MakeInternal(Activity activity, Action<Activity, ActivityKind>? setter)
        {
            if (activity.Kind != ActivityKind.Internal && setter is not null)
            {
                setter(activity, ActivityKind.Internal);
            }

            return activity.Kind == ActivityKind.Internal;
        }

        /// <summary>
        /// The rewrite of the <c>transaction</c> pseudo span (owner ruling 2026-12-11, k8s01 run mt7a): no
        /// <c>db.system.name</c> (no database edge), INTERNAL (the driver starts it CLIENT, and a CLIENT span
        /// without a peer gives a service-graph edge to an <c>unknown</c> virtual node), status Ok mapped to
        /// Unset as on operation spans. Without a kind setter (<paramref name="setter"/> null) the span is
        /// not exported: its <see cref="ActivityTraceFlags.Recorded"/> flag is cleared when it ends, after
        /// its children were sampled. Returns whether the span stays exported.
        /// </summary>
        internal static bool ApplyTransaction(Activity activity, Action<Activity, ActivityKind>? setter)
        {
            SetTag(activity, "db.system.name", null);
            SetTag(activity, "db.system", null);
            if (activity.Status == ActivityStatusCode.Ok)
            {
                activity.SetStatus(ActivityStatusCode.Unset);
            }

            if (MakeInternal(activity, setter))
            {
                return true;
            }

            Unrecord(activity);
            return false;
        }

        /// <summary>
        /// The stop step: a command under an operation is harvested into its entry (node, code,
        /// exception detail, cursor id); an operation or promoted span gets its final values. Once.
        /// </summary>
        internal static MongoActivityState? Stop(Activity activity)
        {
            if (activity.Source.Name != Source)
            {
                return null;
            }

            var state = Start(activity, takeSlot: false)!;
            lock (state.Gate)
            {
                if (state.Stopped)
                {
                    return state;
                }

                state.Stopped = true;
            }

            if (state.Kind == MongoSpanKind.Command && state is { Dropped: false, Parent: { } parent, Entry: { } entry })
            {
                Harvest(activity, parent, entry);
            }
            else if (state.Kind == MongoSpanKind.Operation)
            {
                lock (state.Gate)
                {
                    state.Final = state.Promoted ? FinalOfPromoted(activity, state) : FinalOfOperation(activity, state);
                    foreach (var id in state.RequestIds)
                    {
                        MongoCommandEvents.Forget(id);
                    }
                }
            }

            return state;
        }

        private static void Harvest(Activity command, MongoActivityState operation, MongoCommandEntry entry)
        {
            lock (operation.Gate)
            {
                entry.PeerAddress = Text(command, "server.address");
                entry.PeerPort = Metrics.DbOperationDuration.Port(command.GetTagItem("server.port"));
                operation.PeerAddress = entry.PeerAddress;
                operation.PeerPort = entry.PeerPort;
                if (command.Status == ActivityStatusCode.Error)
                {
                    entry.Error = new MongoError
                    {
                        Code = PositiveCode(command.GetTagItem("db.response.status_code")),
                        Type = Text(command, "exception.type"),
                        Message = Text(command, "exception.message"),
                        Stack = Text(command, "exception.stacktrace"),
                    };
                }

                if (operation.CursorId is null && CursorIdOf(command) is { } cursor)
                {
                    operation.CursorId = cursor;
                }
            }
        }

        private static MongoFinal FinalOfOperation(Activity activity, MongoActivityState state)
        {
            var native = state.NativeName ?? string.Empty;
            var name = native == RunCommand ? state.FirstCommandName ?? RunCommand : NameMap.TryGetValue(native, out var mapped) ? mapped : native;
            var (client, withoutExtension, unknown) = Address(state);

            Outcome outcome;
            if (name == "abortTransaction")
            {
                // Every driver swallows the abort's error (MG-D2): Unset, no record.
                outcome = default;
            }
            else if (name == "commitTransaction")
            {
                outcome = CommitOutcome(state);
            }
            else if (activity.Status != ActivityStatusCode.Error)
            {
                outcome = default;
            }
            else
            {
                outcome = FailureOutcome(activity, state);
            }

            // Requests sent, also for a failed or cancelled bulk (review M5, as Go); never for insert.
            int? batch = null;
            if (name != "insert")
            {
                var sent = 0;
                foreach (var entry in state.Entries)
                {
                    if (WriteCommands.Contains(entry.Name))
                    {
                        sent += entry.RequestCount;
                    }
                }

                batch = sent >= 2 ? sent : null;
            }

            return new MongoFinal
            {
                OperationName = name,
                DisplayName = SpanName(name, state.Collection, state.Database, client?.Address, client?.Port),
                Database = state.Database,
                Collection = state.Collection,
                Failed = outcome.Failed,
                Cancelled = outcome.Cancelled,
                ErrorType = outcome.ErrorType,
                StatusCode = outcome.StatusCode,
                RecordType = outcome.Type,
                RecordMessage = outcome.Message,
                RecordStack = outcome.Stack,
                ServerAddress = client?.Address,
                ServerPort = client?.Port,
                PeerAddress = state.PeerAddress,
                PeerPort = state.PeerPort,
                CursorId = state.CursorId,
                BatchSize = batch,
                MetricTarget = client?.MetricTarget ?? true,
                ClientWithoutExtension = withoutExtension,
                AddressUnknown = unknown,
                AmbiguousClientOptions = state.AmbiguousClientOptions,
                End = activity.StartTimeUtc + activity.Duration,
            };
        }

        private static MongoFinal FinalOfPromoted(Activity activity, MongoActivityState state)
        {
            var name = state.NativeName ?? "getMore";
            var (client, withoutExtension, _) = Address(state);
            var outcome = default(Outcome);
            if (activity.Status == ActivityStatusCode.Error)
            {
                var type = Text(activity, "exception.type");
                outcome = type is not null && CancellationTypes.Contains(type)
                    ? new Outcome { Cancelled = true }
                    : Failure(PositiveCode(activity.GetTagItem("db.response.status_code")), type,
                        Text(activity, "exception.message"), Text(activity, "exception.stacktrace"));
            }

            return new MongoFinal
            {
                OperationName = name,
                DisplayName = SpanName(name, state.Collection, state.Database, client?.Address, client?.Port),
                Database = state.Database,
                Collection = state.Collection,
                Failed = outcome.Failed,
                Cancelled = outcome.Cancelled,
                ErrorType = outcome.ErrorType,
                StatusCode = outcome.StatusCode,
                RecordType = outcome.Type,
                RecordMessage = outcome.Message,
                RecordStack = outcome.Stack,
                ServerAddress = client?.Address,
                ServerPort = client?.Port,
                PeerAddress = Text(activity, "server.address"),
                PeerPort = Metrics.DbOperationDuration.Port(activity.GetTagItem("server.port")),
                CursorId = state.RequestCursorId ?? CursorIdOf(activity),
                MetricTarget = client?.MetricTarget ?? true,
                ClientWithoutExtension = withoutExtension,
                End = activity.StartTimeUtc + activity.Duration,
            };
        }

        /// <summary>The configured address of the call (MG-D7 item 4), and why it is missing when it is.</summary>
        private static (MongoClientInfo? Client, bool WithoutExtension, bool Unknown) Address(MongoActivityState state)
        {
            if (state.Client is { } client)
            {
                return (client, false, false);
            }

            if (state.CommandWithoutClient)
            {
                return (null, true, false);
            }

            // No command was sent: the only registered address, else none (one diagnostics line).
            var single = MongoCommandEvents.SingleClient(out var ambiguous);
            state.AmbiguousClientOptions = ambiguous;
            return (single, false, single is null);
        }

        /// <summary>The outcome of a span whose driver status is Error (MG-D7 item 1, the table of r4.4 / r4.5).</summary>
        private static Outcome FailureOutcome(Activity activity, MongoActivityState state)
        {
            var type = Text(activity, "exception.type");
            var message = Text(activity, "exception.message");
            var stack = Text(activity, "exception.stacktrace");
            if (type is not null && CancellationTypes.Contains(type))
            {
                return new Outcome { Cancelled = true };
            }

            if (type is not null && BulkExceptions.Contains(type))
            {
                return Failure(FirstWriteError(state) ?? LastWriteConcern(state), type, message, stack);
            }

            if (type == ClientBulkException)
            {
                if ((FirstWriteError(state) ?? FirstWriteConcern(state)) is { } code)
                {
                    return Failure(code, type, message, stack);
                }

                // The top-level cause: the last command's own error, its type and message (the
                // exception's own message only says "See InnerException").
                if (LastEntry(state)?.Effective() is { Code: > 0 } cause)
                {
                    return Failure(cause.Code, cause.Type ?? type, cause.Message, cause.Stack);
                }

                return Failure(null, type, message, stack);
            }

            if (type is null)
            {
                // A server command error or timeout, which the driver leaves to the command span.
                if (LastEntry(state) is { } last && last.Effective() is { } error)
                {
                    if (error.Type is not null && CancellationTypes.Contains(error.Type))
                    {
                        return new Outcome { Cancelled = true };
                    }

                    // A sensitive command's record carries no message: body and exception.message empty, not
                    // absent (MG3, MG5; parity mongo.sensitive_command_blank, MT9c 2026-12-11), so the body does not
                    // fall back to the exception type.
                    return Failure(error.Code, error.Type, last.Sensitive ? string.Empty : error.Message, last.Sensitive ? null : error.Stack);
                }

                return Failure(null, null, null, null);
            }

            // Network, pool, client timeout: that exception, no code of an earlier batch or attempt.
            return Failure(null, type, message, stack);
        }

        /// <summary>A commit is failed when its last entry ends with a command error or a write-concern error (the driver sets no status: <c>CoreSession.cs</c> 520-545).</summary>
        private static Outcome CommitOutcome(MongoActivityState state)
        {
            var last = LastEntry(state);
            if (last?.Effective() is { } error)
            {
                if (error.Type is not null && CancellationTypes.Contains(error.Type))
                {
                    return new Outcome { Cancelled = true };
                }

                return Failure(error.Code, error.Type, error.Message, error.Stack);
            }

            if (last?.WriteConcernCode is { } code)
            {
                // No exception reaches the helper: the record comes from the reply, without a stack.
                return Failure(code, WriteConcernException, last.WriteConcernMessage, null);
            }

            return default;
        }

        private static Outcome Failure(int? code, string? type, string? message, string? stack)
        {
            var status = code is > 0 ? code.Value.ToString(CultureInfo.InvariantCulture) : null;
            return new Outcome
            {
                Failed = true,
                StatusCode = status,
                ErrorType = status ?? (string.IsNullOrEmpty(type) ? Other : type),
                Type = type,
                Message = message,
                Stack = stack,
            };
        }

        private static MongoCommandEntry? LastEntry(MongoActivityState state)
        {
            for (var i = state.Entries.Count - 1; i >= 0; i--)
            {
                if (state.Entries[i].Name != "killCursors")
                {
                    return state.Entries[i];
                }
            }

            return null;
        }

        private static int? FirstWriteError(MongoActivityState state)
        {
            foreach (var entry in state.Entries)
            {
                if (entry.WriteErrorCode is { } code)
                {
                    return code;
                }
            }

            return null;
        }

        private static int? FirstWriteConcern(MongoActivityState state)
        {
            foreach (var entry in state.Entries)
            {
                if (entry.WriteConcernCode is { } code)
                {
                    return code;
                }
            }

            return null;
        }

        /// <summary>A collection bulk keeps only the last write-concern error (<c>BulkWriteBatchResultCombiner.cs</c> 108).</summary>
        private static int? LastWriteConcern(MongoActivityState state)
        {
            for (var i = state.Entries.Count - 1; i >= 0; i--)
            {
                if (state.Entries[i].WriteConcernCode is { } code)
                {
                    return code;
                }
            }

            return null;
        }

        /// <summary>The semconv span name (v1.45 database spans): <c>{op} {collection}</c>, else <c>{op} {namespace}</c>, else <c>{op} {server.address[:port]}</c>, else <c>{op}</c>.</summary>
        internal static string SpanName(string operation, string? collection, string? database, string? address, int? port)
        {
            if (operation.Length == 0)
            {
                return SystemName;
            }

            if (!string.IsNullOrEmpty(collection))
            {
                return operation + " " + collection;
            }

            if (!string.IsNullOrEmpty(database))
            {
                return operation + " " + database;
            }

            if (!string.IsNullOrEmpty(address))
            {
                if (port is not { } p)
                {
                    return operation + " " + address;
                }

                // An IPv6 address is bracketed before its port (review L4): [::1]:27018.
                var host = address.Contains(':', StringComparison.Ordinal) && !address.StartsWith('[') ? "[" + address + "]" : address;
                return $"{operation} {host}:{p.ToString(CultureInfo.InvariantCulture)}";
            }

            return operation;
        }

        /// <summary>
        /// The rewrite of the sanitizing processor (and its exporters' second pass; idempotent): an
        /// operation or promoted span gets the values of the stop step, the transaction pseudo span
        /// loses <c>db.system.name</c>, a command span is left alone (it is not exported).
        /// </summary>
        internal static void Apply(Activity activity, bool legacyKeys)
        {
            var state = Stop(activity);
            if (state is null)
            {
                return;
            }

            if (state.Kind == MongoSpanKind.Transaction)
            {
                ApplyTransaction(activity, KindSetter);
                return;
            }

            if (state.Kind != MongoSpanKind.Operation || state.Final is not { } final)
            {
                return;
            }

            if (activity.DisplayName != final.DisplayName)
            {
                activity.DisplayName = final.DisplayName;
            }

            foreach (var key in RemovedKeys)
            {
                SetTag(activity, key, null);
            }

            SetTag(activity, "db.system.name", SystemName);
            SetTag(activity, "db.system", legacyKeys ? SystemName : null);
            SetTag(activity, "db.operation.name", final.OperationName);
            SetTag(activity, "db.namespace", final.Database);
            SetTag(activity, "db.collection.name", final.Collection);
            SetTag(activity, "server.address", final.ServerAddress);
            SetTag(activity, "server.port", final.ServerPort);
            SetTag(activity, "network.peer.address", final.PeerAddress);
            SetTag(activity, "network.peer.port", final.PeerAddress is null ? null : final.PeerPort);
            SetTag(activity, "db.mongodb.cursor_id", final.CursorId is long cursor && cursor != 0 ? (object)cursor : null);
            SetTag(activity, "db.operation.batch.size", final.BatchSize);

            if (final.Failed)
            {
                if (activity.Status != ActivityStatusCode.Error || activity.StatusDescription is not null)
                {
                    activity.SetStatus(ActivityStatusCode.Error);
                }

                SetTag(activity, "error.type", final.ErrorType);
                SetTag(activity, "db.response.status_code", final.StatusCode);
                AddExceptionEvent(activity, state, final);
            }
            else
            {
                if (activity.Status != ActivityStatusCode.Unset)
                {
                    activity.SetStatus(ActivityStatusCode.Unset);
                }

                SetTag(activity, "error.type", null);
                SetTag(activity, "db.response.status_code", null);
            }
        }

        /// <summary>
        /// The type of a failure as a type-only <c>exception</c> event, as Go, Python and Node.js write it
        /// (MG5, ADR-014 item 1; review L3, run mt7a), never a span attribute; none without a type. Once.
        /// </summary>
        private static void AddExceptionEvent(Activity activity, MongoActivityState state, MongoFinal final)
        {
            if (string.IsNullOrEmpty(final.RecordType))
            {
                return;
            }

            lock (state.Gate)
            {
                if (state.ExceptionEventAdded)
                {
                    return;
                }

                state.ExceptionEventAdded = true;
            }

            var tags = new ActivityTagsCollection { [DbExceptionEvents.TypeKey] = final.RecordType };
            activity.AddEvent(new ActivityEvent(DbExceptionEvents.EventName, final.End, tags));
        }

        /// <summary>The ADR-014 record of a failed operation or promoted span, once (null: none, or already taken).</summary>
        internal static MongoRecord? TakeRecord(Activity activity)
        {
            var state = activity.Source.Name == Source ? Stop(activity) : null;
            var final = state?.Final;
            if (state is null || final is null || !final.Failed || Interlocked.Exchange(ref state.RecordTaken, 1) != 0)
            {
                return null;
            }

            return new MongoRecord(final.RecordType, final.RecordMessage, final.RecordStack, final.ErrorType, final.StatusCode, final.End);
        }

        /// <summary>Whether <paramref name="activity"/> becomes a duration point (an operation or a promoted span).</summary>
        internal static bool IsRecordedKind(Activity activity) => StateOf(activity) is { Kind: MongoSpanKind.Operation };

        /// <summary>
        /// The attributes of the duration point (MG6): <c>db.system.name</c>, <c>db.namespace</c> and
        /// <c>db.collection.name</c> with the metric target on, <c>db.operation.name</c>, the
        /// configured <c>server.address</c> / <c>server.port</c>, and on a failure <c>error.type</c> and
        /// <c>db.response.status_code</c>; never the peer or the cursor id. Null for another kind.
        /// </summary>
        internal static TagList? MetricTags(Activity activity)
        {
            var state = Stop(activity);
            if (state is null || state.Kind != MongoSpanKind.Operation || state.Final is null)
            {
                return null;
            }

            var final = state.Final;

            var tags = default(TagList);
            tags.Add("db.system.name", SystemName);
            if (final.MetricTarget && final.Database is { Length: > 0 } database)
            {
                tags.Add("db.namespace", database);
            }

            if (final.MetricTarget && final.Collection is { Length: > 0 } collection)
            {
                tags.Add("db.collection.name", collection);
            }

            tags.Add("db.operation.name", final.OperationName);
            if (final.ServerAddress is { } address)
            {
                tags.Add("server.address", address);
                if (final.ServerPort is { } port)
                {
                    tags.Add("server.port", port);
                }
            }

            if (final.Failed)
            {
                tags.Add("error.type", final.ErrorType ?? Other);
                if (final.StatusCode is { } code)
                {
                    tags.Add("db.response.status_code", code);
                }
            }

            return tags;
        }

        private static void SetTag(Activity activity, string key, object? value)
        {
            var current = activity.GetTagItem(key);
            if (!Equals(current, value))
            {
                activity.SetTag(key, value);
            }
        }

        private static string? Text(Activity activity, string key) => activity.GetTagItem(key) switch
        {
            null => null,
            string s => s.Length == 0 ? null : s,
            IFormattable f => f.ToString(null, CultureInfo.InvariantCulture),
            var other => other.ToString(),
        };

        /// <summary>A positive server code from a tag value (the driver writes it as text, <c>MongoTelemetry.cs</c> 218); null otherwise.</summary>
        internal static int? PositiveCode(object? value) => value switch
        {
            int i when i > 0 => i,
            long l when l is > 0 and <= int.MaxValue => (int)l,
            string s when int.TryParse(s, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var parsed) && parsed > 0 => parsed,
            _ => null,
        };

        private static long? CursorIdOf(Activity activity) => activity.GetTagItem("db.mongodb.cursor_id") switch
        {
            long l when l != 0 => l,
            int i when i != 0 => i,
            _ => null,
        };

        private struct Outcome
        {
            internal bool Failed;
            internal bool Cancelled;
            internal string? ErrorType;
            internal string? StatusCode;
            internal string? Type;
            internal string? Message;
            internal string? Stack;
        }
    }

    /// <summary>
    /// Registered by <c>AddOtelHelperMongo()</c> (review M3, 2026-12-11): the MongoDB span rules, records
    /// and the duration lease apply only when the package is installed in the container. An application
    /// that subscribes <c>MongoDB.Driver</c> itself without the package keeps the driver's spans as they are.
    /// </summary>
    internal sealed class MongoRulesMarker
    {
    }
}
