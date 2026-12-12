using System.Text;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// Query summary and span name of SQL query spans (contract design D16, amendment of
    /// 2026-12-01, task A57; semantic conventions v1.45 database spans, unchanged since v1.43). A query span is named
    /// <c>{db.query.summary}</c> — its operations and targets in order, as written, at most 255
    /// characters, never cut inside a part; without a summary, the target, else
    /// <c>db.system.name</c>. The text is never used for <c>db.operation.name</c> or
    /// <c>db.collection.name</c> (semconv: SHOULD NOT for systems with multi-operation queries).
    /// The same rules run in Go (<c>ext/otelsql/summary.go</c>), Python (<c>_sql_summary.py</c>)
    /// and Node.js (<c>-sql</c>); <c>parity/sql-query-summary.json</c> holds the shared vectors
    /// every language's tests read.
    /// </summary>
    internal static class DbQuerySummary
    {
        internal const int MaxSummary = 255;

        /// <summary>The parse reads the first 65 536 characters (code points) of a text (rule QS).</summary>
        internal const int MaxQueryChars = 65536;

        private enum Dialect
        {
            Other,
            PostgreSql,
            MySql,
        }

        private enum Kind
        {
            Word,
            Quoted,
            Punct,
            Number,
        }

        /// <summary>A token; <see cref="Upper"/> is the ASCII upper case of a word, computed once.</summary>
        private readonly record struct Token(Kind Kind, string Text, string Upper = "");

        private static Dialect DialectOf(string? system) => system switch
        {
            "postgresql" => Dialect.PostgreSql,
            "mysql" or "mariadb" => Dialect.MySql,
            _ => Dialect.Other,
        };

        private static bool IsAsciiSpace(char c) => c is ' ' or '\t' or '\n' or '\r' or '\v' or '\f';

        private const char Nbsp = '\u00a0';

        private static bool IsLetter(char c) => c is (>= 'a' and <= 'z') or (>= 'A' and <= 'Z');

        private static bool IsDigit(char c) => c is >= '0' and <= '9';

        /// <summary>An ASCII letter, <c>_</c> or any non-ASCII character but U+00A0.</summary>
        private static bool IsWordStart(char c) => (c >= 0x80 && c != Nbsp) || c == '_' || IsLetter(c);

        private static bool IsWordPart(char c) => IsWordStart(c) || c == '$' || IsDigit(c);

        /// <summary>Index after the comment at <paramref name="i"/> (<c>/*</c>); PostgreSQL comments nest. -1: unterminated.</summary>
        private static int SkipBlockComment(string text, int i, bool nested)
        {
            var depth = 0;
            var j = i;
            while (j + 1 < text.Length)
            {
                if (text[j] == '/' && text[j + 1] == '*' && (depth == 0 || nested))
                {
                    depth++;
                    j += 2;
                }
                else if (text[j] == '*' && text[j + 1] == '/')
                {
                    depth--;
                    j += 2;
                    if (depth == 0)
                    {
                        return j;
                    }
                }
                else
                {
                    j++;
                }
            }

            return -1;
        }

        /// <summary>Index after the quoted text at <paramref name="i"/> (a doubled closer is text). -1: unterminated.</summary>
        private static int SkipQuoted(string text, int i, char closer, bool backslash)
        {
            for (var j = i + 1; j < text.Length; j++)
            {
                var c = text[j];
                if (backslash && c == '\\')
                {
                    j++;
                }
                else if (c == closer)
                {
                    if (j + 1 < text.Length && text[j + 1] == closer)
                    {
                        j++;
                    }
                    else
                    {
                        return j + 1;
                    }
                }
            }

            return -1;
        }

        /// <summary>Length of the dollar-quote delimiter (<c>$$</c>, <c>$tag$</c>) at <paramref name="i"/>, or 0.</summary>
        private static int DollarTag(string text, int i)
        {
            var j = i + 1;
            if (j < text.Length && text[j] == '$')
            {
                return 2;
            }

            if (j >= text.Length || !IsWordStart(text[j]))
            {
                return 0;
            }

            while (j < text.Length && (IsWordStart(text[j]) || IsDigit(text[j])))
            {
                j++;
            }

            return j < text.Length && text[j] == '$' ? j + 1 - i : 0;
        }

        /// <summary>
        /// Tokens of <paramref name="text"/>; comments and literals are dropped, an unterminated one ends the
        /// stream, and so does a <c>'...'</c> string (or a MySQL <c>"..."</c> string) holding a backslash, in every
        /// dialect: whether it escapes the quote depends on server settings (<c>standard_conforming_strings</c>,
        /// <c>NO_BACKSLASH_ESCAPES</c>), so nothing after it is read (fail closed).
        /// </summary>
        private static List<Token> Lex(string text, Dialect d)
        {
            var toks = new List<Token>();
            var i = 0;
            var n = text.Length;
            while (i < n)
            {
                var c = text[i];
                var next = i + 1 < n ? text[i + 1] : '\0';
                if (IsAsciiSpace(c) || c == Nbsp)
                {
                    i++;
                }
                else if ((c == '-' && next == '-' && (d != Dialect.MySql || i + 2 >= n || IsAsciiSpace(text[i + 2]))) || (c == '#' && d == Dialect.MySql))
                {
                    var nl = text.IndexOf('\n', i);
                    if (nl < 0)
                    {
                        return toks;
                    }

                    i = nl + 1;
                }
                else if (c == '/' && next == '*')
                {
                    i = SkipBlockComment(text, i, d == Dialect.PostgreSql);
                    if (i < 0)
                    {
                        return toks;
                    }
                }
                else if (c == '\'' || (c == '"' && d == Dialect.MySql))
                {
                    var end = SkipQuoted(text, i, c, false);
                    if (end < 0 || text.AsSpan(i, end - i).Contains('\\'))
                    {
                        return toks;
                    }

                    i = end;
                }
                else if (c is '"' or '`' || (c == '[' && d == Dialect.Other))
                {
                    var end = SkipQuoted(text, i, c == '[' ? ']' : c, false);
                    if (end < 0)
                    {
                        return toks;
                    }

                    toks.Add(new Token(Kind.Quoted, text[i..end]));
                    i = end;
                }
                else if (c == '$' && d == Dialect.PostgreSql && IsDigit(next))
                {
                    var j = i + 1;
                    while (j < n && IsDigit(text[j]))
                    {
                        j++;
                    }

                    toks.Add(new Token(Kind.Number, text[i..j]));
                    i = j;
                }
                else if (c == '$' && d == Dialect.PostgreSql && DollarTag(text, i) > 0)
                {
                    var tag = text.Substring(i, DollarTag(text, i));
                    var end = text.IndexOf(tag, i + tag.Length, StringComparison.Ordinal);
                    if (end < 0)
                    {
                        return toks;
                    }

                    i = end + tag.Length;
                }
                else if (c is 'E' or 'e' && next == '\'' && d == Dialect.PostgreSql && (i == 0 || !IsWordPart(text[i - 1])))
                {
                    i = SkipQuoted(text, i + 1, '\'', true);
                    if (i < 0)
                    {
                        return toks;
                    }
                }
                else if (IsWordStart(c))
                {
                    var j = i + 1;
                    while (j < n && IsWordPart(text[j]))
                    {
                        j++;
                    }

                    var word = text[i..j];
                    toks.Add(new Token(Kind.Word, word, Upper(word)));
                    i = j;
                }
                else if (IsDigit(c))
                {
                    var j = i + 1;
                    while (j < n && (IsWordPart(text[j]) || text[j] == '.'))
                    {
                        j++;
                    }

                    toks.Add(new Token(Kind.Number, text[i..j]));
                    i = j;
                }
                else
                {
                    toks.Add(new Token(Kind.Punct, c.ToString()));
                    i++;
                }
            }

            return toks;
        }

        private static HashSet<string> Words(params string[] words) => new(words, StringComparer.Ordinal);

        private static readonly HashSet<string> Ddl = Words("CREATE", "ALTER", "DROP", "TRUNCATE");
        private static readonly HashSet<string> Routines = Words("CALL", "EXEC", "EXECUTE");
        private static readonly HashSet<string> Commands = Words(
            "BEGIN", "START", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE", "SET", "SHOW", "RESET", "USE",
            "EXPLAIN", "ANALYZE", "VACUUM", "GRANT", "REVOKE", "LOCK", "COPY", "PREPARE", "DEALLOCATE", "DECLARE",
            "FETCH", "CLOSE", "LISTEN", "NOTIFY", "UNLISTEN", "DISCARD", "COMMENT", "REFRESH", "CLUSTER", "REINDEX",
            "CHECKPOINT", "DO", "PRAGMA", "ATTACH", "DETACH");
        private static readonly HashSet<string> Dml = Words("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "REPLACE");
        private static readonly HashSet<string> SetOps = Words("UNION", "INTERSECT", "EXCEPT", "MINUS");
        private static readonly HashSet<string> SetQuants = Words("ALL", "DISTINCT");
        private static readonly HashSet<string> NotOpAfter = Words("DO", "KEY", "FOR", "ON", "THEN", "AS", "SELECT", "WHERE", "AND", "OR", "BY");
        private static readonly HashSet<string> NotOpBefore = Words("FROM", "AS");
        private static readonly HashSet<string> DdlMods = Words("OR", "REPLACE", "TEMP", "TEMPORARY", "UNIQUE", "UNLOGGED", "GLOBAL", "LOCAL");
        private static readonly HashSet<string> DdlSkip = Words("IF", "NOT", "EXISTS", "CONCURRENTLY", "ONLY", "ON");
        private static readonly HashSet<string> Principals = Words("USER", "ROLE", "LOGIN", "GROUP");
        private static readonly HashSet<string> InsertSkip = Words("INTO", "IGNORE", "LOW_PRIORITY", "DELAYED", "HIGH_PRIORITY", "OR", "REPLACE", "ROLLBACK", "ABORT", "FAIL");
        private static readonly HashSet<string> UpdateSkip = Words("ONLY", "LOW_PRIORITY", "IGNORE", "OR", "REPLACE", "ROLLBACK", "ABORT", "FAIL");
        private static readonly HashSet<string> DeleteSkip = Words("LOW_PRIORITY", "QUICK", "IGNORE", "FROM", "ONLY");
        private static readonly HashSet<string> FromSkip = Words("ONLY", "LATERAL");
        private static readonly HashSet<string> QueryStarts = Words("SELECT", "WITH");
        private static readonly HashSet<string> CteBodies = Words("INSERT", "UPDATE", "DELETE", "MERGE");
        private static readonly HashSet<string> KwAs = Words("AS");
        private static readonly HashSet<string> KwTable = Words("TABLE");
        private static readonly HashSet<string> KwInto = Words("INTO");
        private static readonly HashSet<string> NotAnAlias = Words(
            "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "OUTER", "NATURAL", "ON", "USING", "GROUP",
            "ORDER", "HAVING", "LIMIT", "OFFSET", "UNION", "INTERSECT", "EXCEPT", "MINUS", "SET", "VALUES", "RETURNING",
            "FOR", "WINDOW", "FETCH", "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "WITH", "LATERAL", "TABLESAMPLE",
            "STRAIGHT_JOIN", "PARTITION", "USE", "FORCE", "IGNORE", "INTO", "WHEN", "THEN", "ELSE", "END", "AND", "OR",
            "NOT", "DO", "CONNECT", "START", "QUALIFY", "PIVOT", "UNPIVOT", "OUTPUT", "OPTION", "LOCK", "AS", "FROM", "TABLE");

        /// <summary>ASCII upper case (<c>ToUpperInvariant</c> maps non-ASCII letters too).</summary>
        private static string Upper(string s)
        {
            var chars = s.ToCharArray();
            for (var i = 0; i < chars.Length; i++)
            {
                if (chars[i] is >= 'a' and <= 'z')
                {
                    chars[i] = (char)(chars[i] - ('a' - 'A'));
                }
            }

            return new string(chars);
        }

        private sealed class Summarizer
        {
            private readonly List<Token> _toks;

            internal Summarizer(List<Token> toks) => _toks = toks;

            internal int Pos { get; set; }

            internal List<string> Parts { get; } = new();

            private int _size;

            /// <summary>A part did not fit: the summary is complete.</summary>
            internal bool Full { get; private set; }

            internal int Count => _toks.Count;

            internal Token At(int index) => _toks[index];

            internal Token? Peek(int off = 0) => Pos + off >= 0 && Pos + off < _toks.Count ? _toks[Pos + off] : null;

            internal bool Word(int off, HashSet<string> set) => Peek(off) is { Kind: Kind.Word } t && set.Contains(t.Upper);

            internal bool Punct(int off, string p) => Peek(off) is { Kind: Kind.Punct } t && t.Text == p;

            internal void SkipWords(HashSet<string> set)
            {
                while (Word(0, set))
                {
                    Pos++;
                }
            }

            /// <summary>A possibly qualified name joined by <c>.</c>; empty when none (or an unquoted clause keyword) is at the cursor.</summary>
            internal string Name()
            {
                if (Peek() is not { } t || t.Kind is not (Kind.Word or Kind.Quoted) || (t.Kind == Kind.Word && NotAnAlias.Contains(t.Upper)))
                {
                    return string.Empty;
                }

                var parts = new List<string> { t.Text };
                Pos++;
                while (Punct(0, "."))
                {
                    if (Peek(1) is not { Kind: Kind.Word or Kind.Quoted } n)
                    {
                        break;
                    }

                    parts.Add(n.Text);
                    Pos += 2;
                }

                return string.Join('.', parts);
            }

            /// <summary>A FROM / JOIN / USING target; a name followed by <c>(</c> (a table function) is none.</summary>
            internal string TableName()
            {
                var name = Name();
                return name.Length > 0 && Punct(0, "(") ? string.Empty : name;
            }

            internal bool AtQueryStart(bool stmtStart)
                => stmtStart || Punct(-2, "(") || Word(-2, SetOps) || (Word(-2, SetQuants) && Word(-3, SetOps));

            /// <summary>Whether the DML word just read is an operation, not a function or identifier spelled like one.</summary>
            internal bool IsOperation(string kw, Dialect d, bool stmtStart)
            {
                if (AtQueryStart(stmtStart))
                {
                    return true;
                }

                if ((kw == "REPLACE" || (kw == "INSERT" && d == Dialect.MySql)) && Punct(0, "("))
                {
                    return false; // the REPLACE(...) / MySQL INSERT(...) string functions
                }

                if (Peek(-2) is { } prev
                    && ((prev.Kind == Kind.Word && NotOpAfter.Contains(prev.Upper)) || (prev.Kind == Kind.Punct && prev.Text != ")")))
                {
                    return false;
                }

                if (Peek() is { } next
                    && ((next.Kind == Kind.Punct && next.Text is "," or ")" or "=" or ";") || (next.Kind == Kind.Word && NotOpBefore.Contains(next.Upper))))
                {
                    return false;
                }

                return true;
            }

            /// <summary>A name, or <c>(name)</c> (<c>UPDATE (orders) SET ...</c>).</summary>
            internal string ParenthesizedName()
            {
                if (!Punct(0, "("))
                {
                    return Name();
                }

                var start = Pos;
                Pos++;
                var name = Name();
                if (name.Length > 0 && Punct(0, ")"))
                {
                    Pos++;
                    return name;
                }

                Pos = start;
                return string.Empty;
            }

            internal void SkipAlias()
            {
                if (Word(0, KwAs))
                {
                    Pos++;
                    if (Peek() is { Kind: Kind.Word or Kind.Quoted })
                    {
                        Pos++;
                    }

                    return;
                }

                if (Peek() is { } t && (t.Kind == Kind.Quoted || (t.Kind == Kind.Word && !NotAnAlias.Contains(t.Upper))))
                {
                    Pos++;
                }
            }

            internal void SkipStatement()
            {
                while (Pos < _toks.Count && !Punct(0, ";"))
                {
                    Pos++;
                }
            }

            /// <summary>Adds a part while the summary stays within <see cref="MaxSummary"/> code points; the first that does not fit completes it.</summary>
            internal void Emit(string part)
            {
                if (part.Length == 0 || Full)
                {
                    return;
                }

                var n = CodePoints(part) + (Parts.Count > 0 ? 1 : 0);
                if (_size + n > MaxSummary)
                {
                    Full = true;
                    return;
                }

                Parts.Add(part);
                _size += n;
            }

            internal void Ddl()
            {
                var op = _toks[Pos].Text;
                var kw = _toks[Pos].Upper;
                var type = string.Empty;
                Pos++;
                if (kw == "TRUNCATE")
                {
                    if (Word(0, KwTable))
                    {
                        op += " " + _toks[Pos].Text;
                        Pos++;
                    }
                }
                else
                {
                    SkipWords(DdlMods);
                    if (Peek() is { Kind: Kind.Word } t)
                    {
                        op += " " + t.Text;
                        type = t.Upper;
                        Pos++;
                        if (type == "MATERIALIZED" && Peek() is { Kind: Kind.Word } n)
                        {
                            op += " " + n.Text;
                            Pos++;
                        }
                    }
                }

                Emit(op);
                SkipWords(DdlSkip);
                if (Principals.Contains(type))
                {
                    return; // CREATE USER alice: a principal's name can be personal data, never a target
                }

                Emit(Name());
            }
        }

        /// <summary>Code points of <paramref name="s"/> (a surrogate pair is one).</summary>
        private static int CodePoints(string s)
        {
            var n = 0;
            for (var i = 0; i < s.Length; i++)
            {
                if (!(char.IsLowSurrogate(s[i]) && i > 0 && char.IsHighSurrogate(s[i - 1])))
                {
                    n++;
                }
            }

            return n;
        }

        /// <summary>The text without a leading byte order mark, cut after <see cref="MaxQueryChars"/> code points.</summary>
        private static string CapText(string text)
        {
            var start = text.Length > 0 && text[0] == '\ufeff' ? 1 : 0;
            var i = start;
            for (var n = 0; i < text.Length && n < MaxQueryChars; n++)
            {
                i += char.IsHighSurrogate(text[i]) && i + 1 < text.Length && char.IsLowSurrogate(text[i + 1]) ? 2 : 1;
            }

            return text[start..i];
        }

        /// <summary>The helper's <c>db.query.summary</c> of a SQL text (empty when it finds none); <paramref name="system"/> is <c>db.system.name</c>.</summary>
        internal static string Summarize(string? text, string? system)
        {
            if (text is null)
            {
                return string.Empty;
            }

            var d = DialectOf(system);
            var s = new Summarizer(Lex(CapText(text), d));
            var parens = new List<bool>(); // one per open parenthesis: true when it opens a query
            var start = true;
            while (s.Pos < s.Count && !s.Full)
            {
                var t = s.At(s.Pos);
                if (t.Kind == Kind.Punct)
                {
                    if (t.Text == ";")
                    {
                        start = true;
                        parens.Clear();
                    }
                    else
                    {
                        if (t.Text == "(")
                        {
                            parens.Add(s.Word(1, QueryStarts) || (s.Word(1, CteBodies) && s.Word(-1, KwAs)));
                        }
                        else if (t.Text == ")" && parens.Count > 0)
                        {
                            parens.RemoveAt(parens.Count - 1);
                        }

                        start = false;
                    }

                    s.Pos++;
                    continue;
                }

                if (t.Kind != Kind.Word)
                {
                    start = false;
                    s.Pos++;
                    continue;
                }

                var kw = t.Upper;
                var stmtStart = start;
                if (start)
                {
                    start = false;
                    if (Ddl.Contains(kw))
                    {
                        s.Ddl();
                        s.SkipStatement();
                        continue;
                    }

                    if (Routines.Contains(kw) || kw == "TABLE")
                    {
                        s.Pos++;
                        s.Emit(t.Text);
                        s.Emit(s.Name());
                        s.SkipStatement();
                        continue;
                    }

                    if (Commands.Contains(kw))
                    {
                        s.Emit(t.Text);
                        s.SkipStatement();
                        continue;
                    }

                    if (kw != "WITH" && !Dml.Contains(kw))
                    {
                        s.SkipStatement();
                        continue;
                    }
                }

                s.Pos++;
                if (parens.Count > 0 && !parens[^1])
                {
                    continue;
                }

                if (Dml.Contains(kw))
                {
                    if (!s.IsOperation(kw, d, stmtStart))
                    {
                        continue;
                    }

                    s.Emit(t.Text);
                    switch (kw)
                    {
                        case "INSERT" or "REPLACE":
                            s.SkipWords(InsertSkip);
                            s.Emit(s.Name());
                            break;
                        case "UPDATE":
                            s.SkipWords(UpdateSkip);
                            s.Emit(s.ParenthesizedName());
                            break;
                        case "DELETE":
                            s.SkipWords(DeleteSkip);
                            s.Emit(s.Name());
                            break;
                        case "MERGE":
                            s.SkipWords(KwInto);
                            s.Emit(s.Name());
                            break;
                    }
                }
                else if (kw == "FROM")
                {
                    while (true)
                    {
                        s.SkipWords(FromSkip);
                        var target = s.TableName();
                        if (target.Length == 0)
                        {
                            break;
                        }

                        s.Emit(target);
                        s.SkipAlias();
                        if (!s.Punct(0, ","))
                        {
                            break;
                        }

                        s.Pos++;
                    }
                }
                else if (kw is "JOIN" or "USING")
                {
                    s.SkipWords(FromSkip);
                    var target = s.TableName();
                    if (target.Length > 0)
                    {
                        s.Emit(target);
                        s.SkipAlias();
                    }
                }
            }

            return string.Join(' ', s.Parts);
        }

        private static string Text(object? value) => value switch
        {
            string s => s,
            int or long or short => Convert.ToString(value, System.Globalization.CultureInfo.InvariantCulture)!,
            _ => string.Empty,
        };

        /// <summary>
        /// The span name of a SQL query span without a summary: the target (<c>db.collection.name</c>,
        /// <c>db.stored_procedure.name</c>, <c>db.namespace</c> unless the system is <c>sqlite</c>, then
        /// <c>server.address</c> with <c>:server.port</c> when known), else <c>db.system.name</c>;
        /// <c>db.operation.name</c> is never read. <paramref name="get"/> reads one attribute.
        /// </summary>
        internal static string SpanName(Func<string, object?> get)
        {
            foreach (var key in new[] { "db.collection.name", "db.stored_procedure.name" })
            {
                var value = Text(get(key));
                if (value.Length > 0)
                {
                    return value;
                }
            }

            var ns = Text(get("db.namespace"));
            if (ns.Length > 0 && Text(get("db.system.name")) != "sqlite")
            {
                return ns;
            }

            var address = Text(get("server.address"));
            if (address.Length > 0)
            {
                var port = Text(get("server.port"));
                return port.Length > 0 ? address + ":" + port : address;
            }

            return Text(get("db.system.name"));
        }
    }
}
