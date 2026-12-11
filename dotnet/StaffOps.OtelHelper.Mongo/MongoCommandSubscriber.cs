using System.Net;
using System.Net.Sockets;
using MongoDB.Bson;
using MongoDB.Driver;
using MongoDB.Driver.Core.Events;
using StaffOps.OtelHelper.Tracing;

namespace StaffOps.OtelHelper.Mongo
{
    /// <summary>
    /// The command-event subscriber of one client (specs/mongodb-instrumentation MG-D7 items 0, 5;
    /// owner Q20). The driver publishes the events synchronously (<c>EventLogger.LogAndPublish</c>), a
    /// <c>CommandStartedEvent</c> on the thread that starts the command activity right after it, so the
    /// started values reach the core's start step through a per-thread slot
    /// (<see cref="MongoCommandEvents"/>); the succeeded and failed events are matched by request id.
    /// Telemetry never breaks the driver's call: every handler swallows its own exceptions.
    /// </summary>
    internal sealed class MongoCommandSubscriber
    {
        /// <summary>The label that keeps an earlier attempt's error (MongoDB.Driver <c>RetryabilityHelper.NoWritesPerformedErrorLabel</c>).</summary>
        internal const string NoWritesPerformed = "NoWritesPerformed";

        private readonly MongoClientInfo _client;

        internal MongoCommandSubscriber(MongoClientInfo client)
        {
            _client = client;
        }

        internal void Started(CommandStartedEvent e)
        {
            try
            {
                MongoCommandEvents.Started(Read(e.CommandName, e.DatabaseNamespace?.DatabaseName, e.RequestId, e.Command, _client, e.ConnectionId?.ServerId?.EndPoint));
            }
            catch (Exception ex)
            {
                MongoCommandEvents.ClearSlot();
                MongoCommandEvents.MarkSubscriberFailed(ex);
            }
        }

        internal void Succeeded(CommandSucceededEvent e)
        {
            try
            {
                MongoCommandEvents.Succeeded(e.RequestId, ReplyErrors(e.CommandName, e.Reply));
            }
            catch (Exception ex)
            {
                MongoCommandEvents.Forget(e.RequestId);
                MongoCommandEvents.MarkSubscriberFailed(ex);
            }
        }

        internal void Failed(CommandFailedEvent e)
        {
            try
            {
                var labelled = e.Failure is MongoException mongo && mongo.HasErrorLabel(NoWritesPerformed);
                MongoCommandEvents.Failed(e.RequestId, e.Failure?.GetType().FullName, labelled);
            }
            catch (Exception ex)
            {
                MongoCommandEvents.Forget(e.RequestId);
                MongoCommandEvents.MarkSubscriberFailed(ex);
            }
        }

        /// <summary>
        /// The started values of a command (its document may be empty when the driver redacted it). A
        /// sensitive command also takes its peer from <paramref name="endPoint"/>, the connection's server
        /// endpoint: it has no command span to give one (review L2, run mt7a).
        /// </summary>
        internal static MongoStartedCommand Read(string commandName, string? database, int requestId, BsonDocument? command, MongoClientInfo? client, EndPoint? endPoint = null)
        {
            command ??= new BsonDocument();
            var name = commandName ?? string.Empty;
            long? cursorId = null;
            string? collection = null;
            if (name == "getMore")
            {
                cursorId = Int64(command, "getMore");
                collection = command.TryGetValue("collection", out var c) && c.IsString ? c.AsString : null;
            }

            var sensitive = IsSensitive(name);
            var peer = sensitive ? Peer(endPoint) : default;

            return new MongoStartedCommand
            {
                CommandName = name,
                Database = database ?? string.Empty,
                RequestId = requestId,
                Client = client,
                TxnNumber = Int64(command, "txnNumber"),
                InTransaction = command.Contains("autocommit"),
                CursorId = cursorId,
                Collection = collection,
                RequestCount = RequestCount(name, command),
                AggregateWrites = name == "aggregate" && WritesOut(command),
                Sensitive = sensitive,
                PeerAddress = peer.Address,
                PeerPort = peer.Port,
            };
        }

        /// <summary>
        /// The peer of an endpoint as the driver writes a command span's <c>server.address</c> /
        /// <c>server.port</c> (<c>MongoTelemetry.AddConnectionTagsForSampling</c>, MongoDB.Driver 3.9–3.14):
        /// an IP endpoint's address, a DNS endpoint's host, a Unix socket's path without a port.
        /// </summary>
        internal static (string? Address, int? Port) Peer(EndPoint? endPoint) => endPoint switch
        {
            IPEndPoint ip => (ip.Address.ToString(), (int?)ip.Port),
            DnsEndPoint dns => (dns.Host, (int?)dns.Port),
            UnixDomainSocketEndPoint unix => (unix.ToString(), (int?)null),
            _ => ((string?)null, (int?)null),
        };

        /// <summary>
        /// A sensitive command an application sends (the driver redacts it and starts no command
        /// activity). The authentication commands of a connection handshake are left out: the driver
        /// publishes them while the connection initializes, on the flow of whatever operation checked it
        /// out, and they are not that operation's commands.
        /// </summary>
        internal static bool IsSensitive(string name)
            => name.Equals("createUser", StringComparison.OrdinalIgnoreCase) || name.Equals("updateUser", StringComparison.OrdinalIgnoreCase);

        /// <summary>The requests a write command sends: <c>documents</c>, <c>updates</c>, <c>deletes</c>, a client bulk's <c>ops</c>.</summary>
        internal static int RequestCount(string name, BsonDocument command)
        {
            var field = name switch
            {
                "insert" => "documents",
                "update" => "updates",
                "delete" => "deletes",
                "bulkWrite" => "ops",
                _ => null,
            };
            return field is not null && command.TryGetValue(field, out var value) && value.IsBsonArray ? value.AsBsonArray.Count : 0;
        }

        private static bool WritesOut(BsonDocument command)
        {
            if (!command.TryGetValue("pipeline", out var pipeline) || !pipeline.IsBsonArray)
            {
                return false;
            }

            foreach (var stage in pipeline.AsBsonArray)
            {
                if (stage.IsBsonDocument && (stage.AsBsonDocument.Contains("$out") || stage.AsBsonDocument.Contains("$merge")))
                {
                    return true;
                }
            }

            return false;
        }

        /// <summary>
        /// The reply's errors: <c>writeErrors</c> (the code of the lowest <c>index</c>), the client bulk's
        /// <c>ok: 0</c> result entries (<c>cursor.firstBatch</c> / <c>nextBatch</c>, lowest <c>idx</c>) and
        /// <c>writeConcernError</c>. Null when the reply has none.
        /// </summary>
        internal static MongoReplyErrors? ReplyErrors(string commandName, BsonDocument? reply)
        {
            if (reply is null)
            {
                return null;
            }

            var write = LowestCode(reply, "writeErrors", "index", requireNotOk: false);
            int? cursorWrite = null;
            if (commandName is "bulkWrite" or "getMore" && reply.TryGetValue("cursor", out var cursor) && cursor.IsBsonDocument)
            {
                var batch = cursor.AsBsonDocument.Contains("firstBatch") ? "firstBatch" : "nextBatch";
                cursorWrite = LowestCode(cursor.AsBsonDocument, batch, "idx", requireNotOk: true);
            }

            int? concernCode = null;
            string? concernMessage = null;
            if (reply.TryGetValue("writeConcernError", out var concern) && concern.IsBsonDocument)
            {
                concernCode = Int32(concern.AsBsonDocument, "code");
                concernMessage = concern.AsBsonDocument.TryGetValue("errmsg", out var m) && m.IsString ? m.AsString : null;
            }

            return write is null && cursorWrite is null && concernCode is null
                ? null
                : new MongoReplyErrors { WriteErrorCode = write, CursorWriteErrorCode = cursorWrite, WriteConcernCode = concernCode, WriteConcernMessage = concernMessage };
        }

        private static int? LowestCode(BsonDocument document, string arrayField, string indexField, bool requireNotOk)
        {
            if (!document.TryGetValue(arrayField, out var array) || !array.IsBsonArray)
            {
                return null;
            }

            long? lowest = null;
            int? code = null;
            foreach (var item in array.AsBsonArray)
            {
                if (!item.IsBsonDocument)
                {
                    continue;
                }

                var entry = item.AsBsonDocument;
                if (requireNotOk && (!entry.TryGetValue("ok", out var ok) || !ok.IsNumeric || ok.ToDouble() != 0))
                {
                    continue;
                }

                var index = Int64(entry, indexField) ?? long.MaxValue;
                if (Int32(entry, "code") is { } value && value > 0 && (lowest is null || index < lowest))
                {
                    lowest = index;
                    code = value;
                }
            }

            return code;
        }

        private static long? Int64(BsonDocument document, string field)
            => document.TryGetValue(field, out var value) && value.IsNumeric ? value.ToInt64() : null;

        private static int? Int32(BsonDocument document, string field)
            => document.TryGetValue(field, out var value) && value.IsNumeric ? value.ToInt32() : null;
    }
}
