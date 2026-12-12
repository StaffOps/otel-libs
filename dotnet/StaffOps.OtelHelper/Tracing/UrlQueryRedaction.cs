using System.Diagnostics;
using System.Text;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// The URL rule of the sanitizing processor (task C14c; contract A28 and its A30 amendment,
    /// design D-NET14 and owner decision O3). Upstream redacts the query first and the helper keeps
    /// that text: the ASP.NET Core and HttpClient contrib instrumentations write every value as
    /// <c>Redacted</c> (server <c>url.query</c>; client <c>url.full</c> only on the .NET 8 runtime, before
    /// task C0), and the .NET 9+ runtime — the only one since C0 (net10.0) — writes the client query as
    /// <c>*</c> (measured 2026-11-11 and 2026-12-01). This rule covers what
    /// is left when the application turns upstream redaction off
    /// (<c>OTEL_DOTNET_EXPERIMENTAL_HTTPCLIENT_DISABLE_URL_QUERY_REDACTION</c>,
    /// <c>OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_DISABLE_URL_QUERY_REDACTION</c>,
    /// <c>DOTNET_SYSTEM_NET_HTTP_DISABLEURIREDACTION</c> or the <c>System.Net.Http.DisableUriRedaction</c>
    /// switch), and any other source writing these keys: the values of the <see cref="Names"/> become
    /// <c>REDACTED</c> in <c>url.full</c>, <c>http.url</c>, <c>url.query</c> and <c>http.target</c>.
    /// Names match exactly (case-sensitive) after percent-decoding the name, as Go, Python and
    /// Node.js; a name without <c>=</c> has no value and is kept; every other byte of the value is
    /// kept as written. A value that already is upstream's <c>Redacted</c> is left alone, so the text
    /// of an enabled upstream redaction is unchanged. The query has at most <see cref="MaxQuery"/> bytes
    /// (contract design D1, amendment 2026-12-09, task A69): upstream turns <c>a=&amp;</c> into
    /// <c>a=Redacted&amp;</c>, and the client chooses the query. Idempotent.
    /// </summary>
    internal static class UrlQueryRedaction
    {
        /// <summary>The contract list (A28 seven, A30 three more), the same in every language.</summary>
        internal static readonly string[] Names =
        {
            "sig", "Signature", "AWSAccessKeyId", "X-Goog-Signature", "X-Amz-Signature", "X-Amz-Credential",
            "X-Amz-Security-Token", "access_token", "X-Goog-Credential", "GoogleAccessId",
        };

        internal const string Redacted = "REDACTED";

        /// <summary>The placeholder the contrib instrumentations write (kept as upstream wrote it, O3).</summary>
        internal const string UpstreamRedacted = "Redacted";

        /// <summary>The bytes (UTF-8) of a query without its <c>?</c>, and of a fragment; the same in every language.</summary>
        internal const int MaxQuery = 2048;

        private const string Closing = "&" + Redacted;

        private static readonly HashSet<string> NameSet = new(Names, StringComparer.Ordinal);

        /// <summary>The URL attributes: the full URL keys keep a fragment, the target and query keys are query up to their end.</summary>
        private static readonly (string Key, bool Fragment)[] Keys =
        {
            ("url.full", true), ("http.url", true), ("http.target", false), ("url.query", false), ("url.path", false),
        };

        /// <summary>
        /// The bytes (UTF-8) of a recorded path (contract design D1, amendment 2026-12-09, task A71); the same
        /// in every language and the same number as <see cref="MaxQuery"/>. A client chooses the path.
        /// </summary>
        internal const int MaxPath = 2048;

        private const string ClosingPath = "/" + Redacted;

        private static readonly char[] PathEnd = { '?', '#' };

        /// <summary>
        /// Rewrites the URL attributes of <paramref name="activity"/>; a tag is written only when its
        /// value changes. A non-string value (a <see cref="Uri"/>, any object exported through its
        /// <c>ToString()</c>) is redacted as its text and written back as a string only when the text
        /// changed (C14c fix round 1); numbers and booleans are left alone.
        /// </summary>
        internal static void Apply(Activity activity)
        {
            foreach (var (key, fragment) in Keys)
            {
                if (TextOf(activity.GetTagItem(key)) is { } value)
                {
                    var redacted = key switch
                    {
                        "url.query" => RedactQueryValue(value),
                        "url.path" => BoundPath(value),
                        _ => RedactUrl(value, fragment),
                    };
                    if (!ReferenceEquals(redacted, value))
                    {
                        activity.SetTag(key, redacted);
                    }
                }
            }
        }

        /// <summary>The text a URL attribute is exported as: a string itself, else the <c>ToString()</c> of a non-primitive object; null for none, numbers and booleans.</summary>
        internal static string? TextOf(object? value) => value switch
        {
            null => null,
            string text => text,
            bool or char or byte or sbyte or short or ushort or int or uint or long or ulong or float or double or decimal => null,
            _ => value.ToString(),
        };

        /// <summary>
        /// <paramref name="path"/> with at most <see cref="MaxPath"/> bytes (task A71): as it is when it fits,
        /// else its longest prefix that ends just before a <c>/</c> and leaves room for a closing
        /// <c>/REDACTED</c>, then that part; with no such <c>/</c>, <c>/REDACTED</c> (<c>REDACTED</c> when it
        /// did not start with <c>/</c>). The cut is between two segments, never inside one, an escape or a
        /// character, and a second pass changes nothing. The same instance when nothing changes.
        /// </summary>
        internal static string BoundPath(string path)
        {
            if (path.Length <= MaxPath / 3 || Encoding.UTF8.GetByteCount(path) <= MaxPath)
            {
                return path;
            }

            var room = MaxPath - ClosingPath.Length;
            // kept: how many code units fit in room bytes; a "/" at an index up to kept can end the prefix.
            int size = 0, kept = 0;
            while (kept < path.Length)
            {
                var c = path[kept];
                var pair = char.IsHighSurrogate(c) && kept + 1 < path.Length && char.IsLowSurrogate(path[kept + 1]);
                var bytes = pair ? 4 : c < 0x80 ? 1 : c < 0x800 ? 2 : 3;
                if (size + bytes > room)
                {
                    break;
                }

                size += bytes;
                kept += pair ? 2 : 1;
            }

            var at = path.LastIndexOf('/', Math.Min(kept, path.Length - 1));
            return at >= 0 ? string.Concat(path.AsSpan(0, at), ClosingPath) : Redacted;
        }

        /// <summary>
        /// <paramref name="url"/> with the path of its <c>scheme://authority/path</c> part bounded
        /// (<see cref="BoundPath"/>); the authority and what follows the first <c>?</c> or <c>#</c> are kept.
        /// A value that does not start with <c>scheme://</c>, and every value with <paramref name="pathOnly"/>
        /// (<c>http.target</c>), is a path as a whole: a <c>://</c> further in is part of the path (review M1).
        /// The same instance when nothing changes.
        /// </summary>
        internal static string BoundUrlPath(string url, bool pathOnly = false)
        {
            if (url.Length <= MaxPath / 3)
            {
                return url;
            }

            var end = url.IndexOfAny(PathEnd);
            if (end < 0)
            {
                end = url.Length;
            }

            var start = 0;
            var scheme = pathOnly ? 0 : SchemeLength(url);
            if (scheme > 0 && scheme <= end)
            {
                var slash = url.IndexOf('/', scheme);
                if (slash < 0 || slash > end)
                {
                    return url; // no path: the authority is not cut
                }

                start = slash;
            }

            var path = url[start..end];
            var bounded = BoundPath(path);
            return ReferenceEquals(bounded, path) ? url : string.Concat(url.AsSpan(0, start), bounded, url.AsSpan(end));
        }

        /// <summary>The length of a leading <c>scheme://</c> (<c>[A-Za-z][A-Za-z0-9+.-]*://</c>), 0 without one.</summary>
        private static int SchemeLength(string url)
        {
            for (var i = 0; i < url.Length; i++)
            {
                var c = url[i];
                if (char.IsAsciiLetter(c) || (i > 0 && (char.IsAsciiDigit(c) || c is '+' or '-' or '.')))
                {
                    continue;
                }

                return i > 0 && c == ':' && url.AsSpan(i).StartsWith("://", StringComparison.Ordinal) ? i + 3 : 0;
            }

            return 0;
        }

        /// <summary>A URL or target with its path bounded (<see cref="BoundUrlPath"/>), its query rewritten (after the first <c>?</c>, up to <c>#</c> when <paramref name="keepFragment"/>) and a fragment bounded; the same instance when nothing changes.</summary>
        internal static string RedactUrl(string url, bool keepFragment = true)
        {
            // keepFragment false is http.target: a path, never parsed as a URL (review M1).
            url = BoundUrlPath(url, pathOnly: !keepFragment);
            var question = url.IndexOf('?');
            if (question < 0)
            {
                return keepFragment ? BoundFragment(url) : url;
            }

            var end = keepFragment ? url.IndexOf('#', question + 1) : -1;
            if (end < 0)
            {
                end = url.Length;
            }

            var query = url.Substring(question + 1, end - question - 1);
            var redacted = RedactQuery(query);
            var before = url[..question];
            var fragment = url[end..];
            var boundBefore = keepFragment ? BoundFragment(before) : before;
            var boundFragment = BoundFragment(fragment);
            return ReferenceEquals(redacted, query) && ReferenceEquals(boundBefore, before) && ReferenceEquals(boundFragment, fragment)
                ? url
                : string.Concat(boundBefore, "?", redacted, boundFragment);
        }

        /// <summary>
        /// <paramref name="text"/> with a <c>#</c> fragment above <see cref="MaxQuery"/> bytes written as
        /// <c>#REDACTED</c>: a raw <c>#</c> in a received query turns the rest into a fragment when a proxy
        /// builds a URL from it. The same instance when nothing changes.
        /// </summary>
        private static string BoundFragment(string text)
        {
            var hash = text.IndexOf('#');
            return hash < 0 || Encoding.UTF8.GetByteCount(text.AsSpan(hash + 1)) <= MaxQuery ? text : string.Concat(text.AsSpan(0, hash + 1), Redacted);
        }

        /// <summary>A <c>url.query</c> value: the query, with or without a leading <c>?</c> (ASP.NET Core writes one).</summary>
        internal static string RedactQueryValue(string value)
        {
            if (value.StartsWith('?'))
            {
                var redacted = RedactQuery(value[1..]);
                return redacted == value[1..] ? value : "?" + redacted;
            }

            return RedactQuery(value);
        }

        /// <summary>
        /// <paramref name="query"/> (no <c>?</c>) with the listed values replaced, at most
        /// <see cref="MaxQuery"/> bytes long: one last <c>REDACTED</c> stands for the parameters that do not
        /// fit, which are not read, so the cut is never inside a parameter. The same instance when nothing changes.
        /// </summary>
        internal static string RedactQuery(string query)
        {
            if (Encoding.UTF8.GetByteCount(query) <= MaxQuery && !MayHoldName(query))
            {
                return query;
            }

            var text = new StringBuilder();
            var size = -1; // the bytes of text
            var kept = -1; // its length up to the last parameter that leaves room for Closing
            var changed = false;
            for (var start = 0; start >= 0;)
            {
                var end = query.IndexOf('&', start);
                var part = query.AsSpan(start..(end < 0 ? query.Length : end));
                if (start > 0)
                {
                    text.Append('&');
                }

                start = end < 0 ? -1 : end + 1;
                var listed = ListedLength(part);
                size += 1 + Encoding.UTF8.GetByteCount(part[..(listed ?? part.Length)]) + (listed is null ? 0 : Redacted.Length);
                if (size > MaxQuery)
                {
                    return kept < 0 ? Redacted : text.ToString(0, kept) + Closing;
                }

                text.Append(part[..(listed ?? part.Length)]);
                if (listed is not null)
                {
                    text.Append(Redacted);
                    changed = true;
                }

                if (size + Closing.Length <= MaxQuery)
                {
                    kept = text.Length;
                }
            }

            return changed ? text.ToString() : query;
        }

        /// <summary>The length of <c>name=</c> when the value of <paramref name="part"/> must be replaced, else null.</summary>
        private static int? ListedLength(ReadOnlySpan<char> part)
        {
            var eq = part.IndexOf('=');
            return eq >= 0 && eq < MaxQuery && part[(eq + 1)..] is not (UpstreamRedacted or Redacted) && NameSet.Contains(Decode(part[..eq].ToString()))
                ? eq + 1
                : null;
        }

        /// <summary>
        /// Cheap pre-check: whether <paramref name="query"/> can hold a listed name — one of them as
        /// written (case-sensitive), or a <c>%</c> escape that could spell one.
        /// </summary>
        private static bool MayHoldName(string query)
        {
            if (query.Contains('%'))
            {
                return true;
            }

            foreach (var name in Names)
            {
                if (query.Contains(name, StringComparison.Ordinal))
                {
                    return true;
                }
            }

            return false;
        }

        /// <summary>The percent-decoded name (a malformed escape stays as written; <c>+</c> is not a space).</summary>
        private static string Decode(string name) => name.Contains('%') ? Uri.UnescapeDataString(name) : name;
    }
}
