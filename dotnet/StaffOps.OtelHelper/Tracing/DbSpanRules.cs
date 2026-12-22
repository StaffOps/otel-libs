using System.Data.Common;
using System.Diagnostics;
using System.Globalization;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// The database rules of the sanitizing processor (task C14a; contract A25 and R10, design
    /// D-NET14). They apply to the spans of the database client sources by name, whoever
    /// subscribed the source (the Sql package or the application):
    /// <list type="number">
    /// <item><b>Status</b>: a failed span keeps <c>ERROR</c> and loses its description, the
    /// database's error text (A25). SqlClient 1.21.0 already exports none; Npgsql 10 writes the
    /// SQLSTATE or, for other errors, the exception message; MySqlConnector 2.6 the error code or
    /// the exception message.</item>
    /// <item><b>Query text</b>: the literals of <c>db.query.text</c> and the legacy
    /// <c>db.statement</c> become <c>?</c> on Npgsql and MySqlConnector spans, which record the
    /// command text as written (<see cref="DbQuerySanitizer"/>). SqlClient sanitizes its own
    /// (upstream, kept).</item>
    /// <item><b>Connection string</b>: <c>db.connection_string</c> (MySqlConnector's legacy
    /// conventions, Npgsql 8 and 9) is removed — it is the connection string without
    /// <c>Password</c>, but with every other key, <c>Certificate Password</c> included.</item>
    /// <item><b>Data source</b>: <c>db.npgsql.data_source</c> (the connection string without
    /// <c>Password</c> unless the data source has a name) keeps its keys with the value of every
    /// password key (<c>SSL Password</c>, …) written as <c>REDACTED</c>; a value that does not parse
    /// is removed.</item>
    /// <item><b>Bound values</b>: every <c>db.query.parameter.*</c> attribute is removed (SqlClient
    /// writes them with <c>OTEL_DOTNET_EXPERIMENTAL_SQLCLIENT_ENABLE_TRACE_DB_QUERY_PARAMETERS</c>).</item>
    /// <item><b>Semantic-convention keys</b> (R10, as Go): <c>db.system.name</c> and the legacy
    /// <c>db.system</c> both by default, the new keys only when <c>OTEL_SEMCONV_STABILITY_OPT_IN</c>
    /// holds <c>database</c> without <c>database/dup</c>; a MySqlConnector or Redis <c>db.statement</c> also
    /// gives <c>db.query.text</c>. Spans only: the drivers' metrics keep the keys each driver writes.</item>
    /// <item><b>MySQL error</b> (SM6): <see cref="MySqlError"/>.</item>
    /// <item><b>Span name</b> (task A57): a SQL query span gets <c>db.query.summary</c> and is named
    /// by it (<see cref="NameQuerySpan"/>).</item>
    /// </list>
    /// The <c>exception</c> event keeps only <c>exception.type</c>; the detail goes to a correlated log
    /// record (ADR-014, <see cref="DbExceptionEvents"/>).
    /// <para>
    /// Redis (task C14b, contract A26): the StackExchange.Redis spans
    /// (<see cref="StackExchangeRedisSource"/>) are database client spans too. Their
    /// <c>db.statement</c> / <c>db.query.text</c> is the command only by default; with
    /// <c>SetVerboseDatabaseStatements</c> upstream appends the key or the Lua script (measured on
    /// <c>redis:7.4.12-alpine</c>; e.g. <c>SET orders:42</c>, <c>EVAL local x = '...' return x</c>), so a
    /// statement with more than the command becomes the command and one <c>?</c>
    /// (<see cref="RedisStatement"/>; Python writes one <c>?</c> per argument, Go no statement). The
    /// status, exception-event, connection-string and parameter rules apply as for the SQL drivers
    /// (upstream sets no status and adds no exception event; an application <c>Enrich</c> may). The
    /// semantic-convention keys follow the same R10 rule (owner decision O8 (b), reversed from (c)
    /// on 2026-11-11): <c>db.system.name=redis</c>, <c>db.operation.name</c> (the command) and
    /// <c>db.query.text</c> (from the sanitized <c>db.statement</c>) are added by default; the stable
    /// mode removes <c>db.system</c>, <c>db.statement</c> and <c>db.redis.database_index</c>. A key the instrumentation wrote is kept;
    /// <c>db.namespace</c> is not derived (Go and Python write none).
    /// </para>
    /// </summary>
    internal static class DbSpanRules
    {
        internal const string SqlClientSource = "OpenTelemetry.Instrumentation.SqlClient";
        internal const string NpgsqlSource = "Npgsql";
        internal const string MySqlConnectorSource = "MySqlConnector";

        /// <summary>The source of <c>OpenTelemetry.Instrumentation.StackExchangeRedis</c> (its assembly name; verified at 1.21.0-beta.1).</summary>
        internal const string StackExchangeRedisSource = "OpenTelemetry.Instrumentation.StackExchangeRedis";
        internal const string Redacted = "REDACTED";

        /// <summary>The MongoDB .NET driver's source (MongoDB.Driver ≥ 3.9; its rules are <see cref="MongoSpanRules"/>, task MT9a).</summary>
        internal const string MongoDbSource = MongoSpanRules.Source;

        /// <summary>Whether <paramref name="sourceName"/> is a database client source these rules cover.</summary>
        internal static bool IsDbSource(string sourceName)
            => sourceName is SqlClientSource or NpgsqlSource or MySqlConnectorSource or StackExchangeRedisSource or MongoDbSource;

        /// <summary>
        /// Whether the legacy keys (<c>db.system</c>, <c>db.statement</c>) are emitted: yes unless
        /// <c>OTEL_SEMCONV_STABILITY_OPT_IN</c> holds <c>database</c> without <c>database/dup</c>
        /// (contract R10, A25; tokens trimmed with the contract set and ASCII-folded, as Go
        /// <c>ext/otelsql</c> <c>legacyKeysEnabled</c>).
        /// </summary>
        internal static bool LegacyKeysEnabled(string? optIn) => SemconvOptIn.Mode(optIn, "database") != SemconvMode.Current;

        /// <summary>
        /// Applies the rules to a span of a database client source; other spans are left alone.
        /// A tag is written only when its value changes, so a second pass over an unchanged span
        /// (the helper's exporters) only reads it.
        /// </summary>
        internal static void Apply(Activity activity, bool legacyKeys) => Apply(activity, legacyKeys, mongoRules: false);

        /// <summary>
        /// <see cref="Apply(Activity, bool)"/>; <paramref name="mongoRules"/> = the <c>StaffOps.OtelHelper.Mongo</c>
        /// package is installed (<see cref="MongoRulesMarker"/>). Without it a <c>MongoDB.Driver</c> span an
        /// application subscribed itself is left as the driver wrote it (review M3, 2026-12-11).
        /// </summary>
        internal static void Apply(Activity activity, bool legacyKeys, bool mongoRules)
        {
            var source = activity.Source.Name;
            if (!IsDbSource(source))
            {
                return;
            }

            // MongoDB (MG-D7): its own rules on the driver's operation, command and transaction spans.
            if (source == MongoDbSource)
            {
                if (mongoRules)
                {
                    MongoSpanRules.Apply(activity, legacyKeys);
                }

                return;
            }

            if (activity.Status == ActivityStatusCode.Error && !string.IsNullOrEmpty(activity.StatusDescription))
            {
                activity.SetStatus(ActivityStatusCode.Error);
            }

            Remove(activity, "otel.status_description");
            Remove(activity, "db.connection_string");
            // The database user (semconv removed db.user; Go never writes it).
            Remove(activity, "db.user");

            // Bound values (R10): SqlClient records them as db.query.parameter.<name> when the deployment
            // sets OTEL_DOTNET_EXPERIMENTAL_SQLCLIENT_ENABLE_TRACE_DB_QUERY_PARAMETERS.
            List<string>? parameters = null;
            foreach (var tag in activity.TagObjects)
            {
                if (tag.Key.StartsWith("db.query.parameter.", StringComparison.Ordinal))
                {
                    (parameters ??= new()).Add(tag.Key);
                }
            }

            foreach (var key in parameters ?? Enumerable.Empty<string>())
            {
                activity.SetTag(key, null);
            }

            // Task A57: the summary comes from the RAW text, before the sanitizer rewrites it, so .NET
            // reads what the other languages read (a summary holds no literal). Once per span: a later
            // pass (the exporters') sees the sanitized text and keeps the summary written here.
            // A span only the database duration listener asked all data for (task A55) is never
            // exported: no summary and no rename (the per-command parse), the sanitizing still runs.
            var forced = Metrics.DbOperationDuration.IsForced(activity);
            if (source != StackExchangeRedisSource && !forced && activity.GetCustomProperty(SummaryDone) is null)
            {
                activity.SetCustomProperty(SummaryDone, true);
                SummarizeRawText(activity);
            }

            var dialect = source switch
            {
                NpgsqlSource => SqlDialect.PostgreSql,
                MySqlConnectorSource => SqlDialect.MySql,
                _ => (SqlDialect?)null,
            };
            if (dialect is { } d)
            {
                SanitizeQuery(activity, "db.query.text", d);
                SanitizeQuery(activity, "db.statement", d);
            }

            if (source == MySqlConnectorSource && activity.GetTagItem("db.response.status_code") is { } code && MySqlError(code) is var (errorType, status))
            {
                Set(activity, "error.type", errorType);
                Set(activity, "db.response.status_code", status);
            }

            if (source == NpgsqlSource && activity.GetTagItem("db.npgsql.data_source") is string dataSource)
            {
                Set(activity, "db.npgsql.data_source", RedactConnectionString(dataSource));
            }

            if (source == StackExchangeRedisSource)
            {
                foreach (var key in RedisStatementKeys)
                {
                    if (activity.GetTagItem(key) is string statement)
                    {
                        Set(activity, key, RedisStatement(statement));
                    }
                }
            }

            ApplySemconvKeys(activity, source, legacyKeys);
            if (source != StackExchangeRedisSource && !forced)
            {
                NameQuerySpan(activity, summarize: false);
            }
        }

        /// <summary>The custom property that marks a span whose raw text was summarized (task A57).</summary>
        private const string SummaryDone = "StaffOps.OtelHelper.QuerySummaryDone";

        /// <summary>
        /// Writes <c>db.query.summary</c> from the raw query text (<c>db.query.text</c>, else
        /// <c>db.statement</c>) unless the driver set one; called before the sanitizer (task A57).
        /// </summary>
        internal static void SummarizeRawText(Activity activity)
        {
            if (activity.GetTagItem("db.query.summary") is string { Length: > 0 })
            {
                return;
            }

            var text = activity.GetTagItem("db.query.text") as string ?? activity.GetTagItem("db.statement") as string;
            if (text is null)
            {
                return;
            }

            var system = activity.GetTagItem("db.system.name") as string ?? activity.Source.Name switch
            {
                NpgsqlSource => "postgresql",
                MySqlConnectorSource => "mysql",
                SqlClientSource => "microsoft.sql_server",
                _ => null,
            };
            var summary = DbQuerySummary.Summarize(text, system);
            if (summary.Length > 0)
            {
                activity.SetTag("db.query.summary", summary);
            }
        }

        /// <summary>
        /// Names a SQL query span per semconv v1.45, unchanged since v1.43 (contract design D16, amendment of 2026-12-01,
        /// task A57): a span with a query text (<c>db.query.text</c>, else <c>db.statement</c>) is named by
        /// its <c>db.query.summary</c> (written by <see cref="SummarizeRawText"/> from the raw text in
        /// <see cref="Apply(Activity, bool, bool)"/>; with <paramref name="summarize"/>, computed here when absent); without one, the
        /// <see cref="DbQuerySummary.SpanName"/> fallback (<c>db.namespace</c>, else
        /// <c>server.address:port</c>, else <c>db.system.name</c>). Npgsql 10 names a query span
        /// <c>db.system.name</c> (<c>postgresql</c>). Spans without a text (<c>Open</c>, …) keep their
        /// names. A second pass reads the summary it wrote and changes nothing.
        /// </summary>
        internal static void NameQuerySpan(Activity activity, bool summarize = true)
        {
            var text = activity.GetTagItem("db.query.text") as string ?? activity.GetTagItem("db.statement") as string;
            if (text is null)
            {
                return;
            }

            if (activity.GetTagItem("db.query.summary") is not string { Length: > 0 } summary)
            {
                summary = summarize ? DbQuerySummary.Summarize(text, activity.GetTagItem("db.system.name") as string) : string.Empty;
                if (summary.Length > 0)
                {
                    activity.SetTag("db.query.summary", summary);
                }
            }

            var name = summary.Length > 0 ? summary : DbQuerySummary.SpanName(activity.GetTagItem);
            if (name.Length > 0 && name != activity.DisplayName)
            {
                activity.DisplayName = name;
            }
        }

        /// <summary>
        /// Both generations by default, only the new keys in the stable mode (R10, as Go's
        /// <c>systemAttributes</c>): <c>db.system.name</c> and the legacy <c>db.system</c> (v1.26
        /// values: SqlClient <c>microsoft.sql_server</c> / <c>mssql</c>, Npgsql and MySqlConnector
        /// <c>postgresql</c>, <c>mysql</c>), on every span of the source that carries one of the two;
        /// a MySqlConnector or Redis <c>db.statement</c> also gives <c>db.query.text</c> (both sanitized). In the
        /// stable mode the legacy <c>db.system</c> and <c>db.statement</c> are removed.
        /// </summary>
        internal static void ApplySemconvKeys(Activity activity, string source, bool legacyKeys)
        {
            var (name, legacy) = source switch
            {
                SqlClientSource => ("microsoft.sql_server", "mssql"),
                NpgsqlSource => ("postgresql", "postgresql"),
                MySqlConnectorSource => ("mysql", "mysql"),
                StackExchangeRedisSource => ("redis", "redis"),
                _ => ((string?)null, (string?)null),
            };
            if (name is null || legacy is null)
            {
                return;
            }

            var hasName = activity.GetTagItem("db.system.name") is not null;
            var hasLegacy = activity.GetTagItem("db.system") is not null;
            if (hasName || hasLegacy)
            {
                if (!hasName)
                {
                    activity.SetTag("db.system.name", name);
                }

                if (legacyKeys && !hasLegacy)
                {
                    activity.SetTag("db.system", legacy);
                }
                else if (!legacyKeys && hasLegacy)
                {
                    activity.SetTag("db.system", null);
                }
            }

            if (source == MySqlConnectorSource)
            {
                // MySqlConnector's other legacy keys (round 3), with the same rule.
                foreach (var (legacyKey, newKey) in MySqlLegacyKeys)
                {
                    if (activity.GetTagItem(legacyKey) is { } value)
                    {
                        if (activity.GetTagItem(newKey) is null)
                        {
                            // server.port is an int in the semantic conventions; MySqlConnector 2.x writes
                            // net.peer.port as text ("3307", SM11 run sm11a, 2026-12-10). A value that is
                            // not a port in 1-65535 is not copied.
                            activity.SetTag(newKey, newKey == "server.port" ? Metrics.DbOperationDuration.Port(value) : value);
                        }

                        if (!legacyKeys)
                        {
                            activity.SetTag(legacyKey, null);
                        }
                    }
                }
            }

            // The legacy Redis index has no current key (db.namespace is not derived): stable mode drops it.
            if (source == StackExchangeRedisSource && !legacyKeys && activity.GetTagItem("db.redis.database_index") is not null)
            {
                activity.SetTag("db.redis.database_index", null);
            }

            if (source == StackExchangeRedisSource && activity.GetTagItem("db.operation.name") is null
                && RedisOperation(activity) is { } operation)
            {
                activity.SetTag("db.operation.name", operation);
            }

            if (source is MySqlConnectorSource or StackExchangeRedisSource && activity.GetTagItem("db.statement") is string statement)
            {
                if (activity.GetTagItem("db.query.text") is null)
                {
                    activity.SetTag("db.query.text", statement);
                }

                if (!legacyKeys)
                {
                    activity.SetTag("db.statement", null);
                }
            }
        }

        /// <summary>The span name the Redis instrumentation gives a command without a name (never an operation).</summary>
        internal const string RedisUnnamedSpan = StackExchangeRedisSource + ".Execute";

        /// <summary>
        /// The command of a Redis span as the client provides it: the first token of
        /// <c>db.statement</c> (or <c>db.query.text</c>), else the span name unless it is the
        /// instrumentation's unnamed fallback; null when none is known.
        /// </summary>
        internal static string? RedisOperation(Activity activity)
        {
            foreach (var key in RedisStatementKeys)
            {
                if (activity.GetTagItem(key) is string text)
                {
                    var command = RedisStatement(text);
                    var space = command.IndexOf(' ');
                    var token = space < 0 ? command : command[..space];
                    if (token.Length > 0 && token != "?")
                    {
                        return token;
                    }
                }
            }

            var name = activity.DisplayName;
            return string.IsNullOrWhiteSpace(name) || name == RedisUnnamedSpan ? null : name;
        }

        /// <summary>The Redis statement keys, legacy and current.</summary>
        private static readonly string[] RedisStatementKeys = { "db.statement", "db.query.text" };

        /// <summary>
        /// The <c>error.type</c> and <c>db.response.status_code</c> of a failed MySqlConnector command from the
        /// code the driver wrote (owner, Q6, 2026-12-07), one form for 2.6 and 3.0 and the form of the other
        /// languages: the MySQL error number as text for both keys. 2.6 writes the number as an integer and
        /// the exception class as <c>error.type</c> in its default conventions. Accepted numbers are those of
        /// the contract's value table (config-contract-v0.3 design D16): 1–65535 outside the client range
        /// 2000–2999. A number that no server sent gives <c>_OTHER</c> and no
        /// <c>db.response.status_code</c>: that range, and <see cref="UnableToConnect"/>. The driver's own
        /// codes are no server status either: -1 (command timeout) is <c>timeout</c>, as 3.0 writes it, any
        /// other the exception class, which the table's "only if absent" rule keeps. Null when the code is no
        /// number.
        /// </summary>
        internal static (string ErrorType, string? StatusCode)? MySqlError(object code)
        {
            if (!int.TryParse(Convert.ToString(code, CultureInfo.InvariantCulture), NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var number))
            {
                return null;
            }

            var text = number.ToString(CultureInfo.InvariantCulture);
            return number switch
            {
                UnableToConnect or (>= 2000 and <= 2999) or > 65535 => (AwsSpanRules.Other, null),
                > 0 => (text, text),
                -1 => ("timeout", null),
                _ => ("MySqlConnector.MySqlException", null),
            };
        }

        /// <summary>
        /// <c>MySqlErrorCode.UnableToConnectToHost</c>: the number MySqlConnector 2.6 and 3.0 give every failure
        /// to connect (refused, timeout, TLS), although no server answered. A server's own 1042
        /// (<c>ER_BAD_HOST_ERROR</c>, a failed reverse lookup while connecting) has the same number and name
        /// and is treated the same.
        /// </summary>
        internal const int UnableToConnect = 1042;

        /// <summary>The custom property that marks a span whose status description became a log record.</summary>
        private const string DescriptionLogged = "StaffOps.OtelHelper.DbDescriptionLogged";

        /// <summary>Whether <see cref="TakeDescription"/> took the description of <paramref name="activity"/>.</summary>
        internal static bool IsDescriptionLogged(Activity activity) => activity.GetCustomProperty(DescriptionLogged) is not null;

        /// <summary>
        /// The failure detail of a MySqlConnector span that has no <c>exception</c> event, as the event the
        /// ADR-014 record is written from (null: none, or already taken). MySqlConnector 3.0 removed the event,
        /// and 2.6 writes none with <c>OTEL_SEMCONV_STABILITY_OPT_IN=database</c>: the status description, which
        /// <see cref="Apply(Activity, bool, bool)"/> clears, is then all there is — the exception message, which can hold a
        /// parameter value, or for a server error the name of its code (<c>NoSuchTable</c>). Called before
        /// <see cref="Apply(Activity, bool, bool)"/>. Once per span, under the lock of the event rewrite. A span whose event is
        /// still to come is left to <see cref="DbExceptionEvents"/> (<see cref="EventFollows"/>).
        /// </summary>
        internal static ActivityEvent? TakeDescription(Activity activity)
        {
            if (activity.Source.Name != MySqlConnectorSource || activity.Status != ActivityStatusCode.Error || string.IsNullOrEmpty(activity.StatusDescription))
            {
                return null;
            }

            lock (DbExceptionEvents.Gate)
            {
                if (activity.StatusDescription is not { Length: > 0 } description || IsDescriptionLogged(activity) || EventFollows(activity))
                {
                    return null;
                }

                foreach (ref readonly var e in activity.EnumerateEvents())
                {
                    if (e.Name == DbExceptionEvents.EventName)
                    {
                        return null;
                    }
                }

                activity.SetCustomProperty(DescriptionLogged, true);
                // error.type is a class name except for an error number (2.6 also writes its own negative
                // codes, "-1") and 3.0's "timeout".
                var type = activity.GetTagItem("error.type") is string { Length: > 0 } text && text is not ("timeout" or AwsSpanRules.Other)
                    && !int.TryParse(text, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out _)
                    ? text
                    : "MySqlConnector.MySqlException";
                return new ActivityEvent(DbExceptionEvents.EventName, activity.StartTimeUtc + activity.Duration,
                    new ActivityTagsCollection { { DbExceptionEvents.TypeKey, type }, { DbExceptionEvents.MessageKey, description } });
            }
        }

        /// <summary>
        /// Whether the driver adds an <c>exception</c> event, possibly a moment after the description: a version
        /// before 3 in its legacy conventions, which write <c>thread.id</c> as text. Both are checked because
        /// an application may add <c>thread.id</c> too (an integer in the semantic conventions). With a source
        /// version that is missing or does not parse the answer is no: the description is logged, and a later
        /// event then adds no second record.
        /// </summary>
        private static bool EventFollows(Activity activity)
            => activity.GetTagItem("thread.id") is string
                && Version.TryParse(activity.Source.Version, out var version) && version.Major < 3;

        /// <summary>MySqlConnector 2.6 legacy keys and their current names.</summary>
        private static readonly (string Legacy, string New)[] MySqlLegacyKeys =
        {
            ("db.name", "db.namespace"), ("net.peer.name", "server.address"), ("net.peer.port", "server.port"),
        };

        private static void Remove(Activity activity, string key)
        {
            if (activity.GetTagItem(key) is not null)
            {
                activity.SetTag(key, null);
            }
        }

        private static void Set(Activity activity, string key, string? value)
        {
            if (!Equals(activity.GetTagItem(key), value))
            {
                activity.SetTag(key, value);
            }
        }

        /// <summary>
        /// Fail-closed path when a rule threw: status description, query text, connection string,
        /// data source, the AWS payload and exception-text attributes and the URL attributes removed.
        /// </summary>
        internal static void Strip(Activity activity)
        {
            if (activity.Status == ActivityStatusCode.Error && activity.StatusDescription is not null)
            {
                activity.SetStatus(ActivityStatusCode.Error);
            }

            foreach (var key in StrippedKeys)
            {
                Remove(activity, key);
            }

            // The MongoDB driver also writes the session id as an attribute (review M1); the exception detail it
            // writes as attributes is already in StrippedKeys (exception.message / exception.stacktrace, every source).
            if (activity.Source.Name == MongoDbSource)
            {
                foreach (var key in MongoStrippedKeys)
                {
                    Remove(activity, key);
                }
            }
        }

        private static readonly string[] MongoStrippedKeys = { "db.mongodb.lsid" };

        private static readonly string[] StrippedKeys = new[]
        {
            "otel.status_description", "db.connection_string", "db.query.text", "db.statement", "db.npgsql.data_source",
            "url.full", "http.url", "url.query", "http.target",
        }.Concat(AwsSpanRules.DroppedKeys).ToArray();

        private static void SanitizeQuery(Activity activity, string key, SqlDialect dialect)
        {
            if (activity.GetTagItem(key) is string text)
            {
                Set(activity, key, DbQuerySanitizer.Sanitize(text, dialect));
            }
        }

        /// <summary>
        /// A StackExchange.Redis statement without its arguments: the command (the text up to the first
        /// whitespace) and one <c>?</c> when anything follows it (<c>SET orders:42</c> → <c>SET ?</c>,
        /// <c>EVAL return redis.call('GET', KEYS[1])</c> → <c>EVAL ?</c>); a bare command unchanged,
        /// trailing whitespace dropped, a text starting with whitespace <c>?</c>.
        /// </summary>
        internal static string RedisStatement(string text)
        {
            var end = 0;
            while (end < text.Length && !char.IsWhiteSpace(text[end]))
            {
                end++;
            }

            if (end == text.Length)
            {
                return text;
            }

            if (end == 0)
            {
                return "?";
            }

            for (var i = end; i < text.Length; i++)
            {
                if (!char.IsWhiteSpace(text[i]))
                {
                    return string.Concat(text.AsSpan(0, end), " ?");
                }
            }

            return text[..end];
        }

        /// <summary>
        /// <paramref name="value"/> with the value of every password key (a key containing
        /// <c>password</c> in any case, or <c>pwd</c>) written as <c>REDACTED</c>; a value
        /// without <c>=</c> (a data source name) unchanged; null when it does not parse.
        /// </summary>
        internal static string? RedactConnectionString(string value)
        {
            if (!value.Contains('='))
            {
                return value;
            }

            DbConnectionStringBuilder builder;
            try
            {
                builder = new DbConnectionStringBuilder { ConnectionString = value };
            }
            catch (ArgumentException)
            {
                return null;
            }

            var secretKeys = builder.Keys.Cast<string>().Where(IsPasswordKey).ToList();
            foreach (var key in secretKeys)
            {
                builder[key] = Redacted;
            }

            return secretKeys.Count == 0 ? value : builder.ConnectionString;
        }

        private static bool IsPasswordKey(string key)
            => key.Contains("password", StringComparison.OrdinalIgnoreCase) || key.Equals("pwd", StringComparison.OrdinalIgnoreCase);
    }
}
