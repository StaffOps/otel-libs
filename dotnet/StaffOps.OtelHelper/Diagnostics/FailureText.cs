using System.Text;

namespace StaffOps.OtelHelper.Diagnostics
{
    /// <summary>
    /// The length rule of every helper failure text (contract design D15, amendment of 2026-12-09, task
    /// A71). One rule in Go, Python, Node.js and .NET: the text keeps the masking that already applies to
    /// it (none for the application's own text, ADR-014), then has at most <see cref="MaxText"/> UTF-16
    /// code units and ends with <see cref="Marker"/> when it was longer; the cut is never inside a
    /// surrogate pair or a percent escape. A stack has at most <see cref="MaxStack"/> characters (UTF-16
    /// code units, not bytes: up to three times that in UTF-8), cut in the middle by whole lines, as Go
    /// and Python cut theirs (in bytes). Both cuts give their own output back.
    /// </summary>
    internal static class FailureText
    {
        /// <summary>Code units of a record's body and <c>exception.message</c>.</summary>
        internal const int MaxText = 4096;

        /// <summary>Code units of a record's <c>exception.stacktrace</c> (the 12 KiB of Go and Python).</summary>
        internal const int MaxStack = 12 << 10;

        /// <summary>Ends a cut text (the A52 marker of the other languages).</summary>
        internal const string Marker = "... (cut by otel-helper)";

        private const string Elided = "   ...{0} lines elided by otel-helper...";

        /// <summary>
        /// <paramref name="text"/> with at most <see cref="MaxText"/> code units, then <see cref="Marker"/>
        /// when it was longer. A text that already is the output of this rule (the marker after at most
        /// <see cref="MaxText"/> code units) is kept. Reads at most <see cref="MaxText"/> + a few code units.
        /// </summary>
        internal static string? Cut(string? text)
        {
            if (text is null || text.Length <= MaxText
                || (text.Length <= MaxText + Marker.Length && text.EndsWith(Marker, StringComparison.Ordinal)))
            {
                return text;
            }

            return string.Concat(text.AsSpan(0, CutEnd(text, MaxText)), Marker);
        }

        /// <summary>Where a cut of <paramref name="text"/> to <paramref name="limit"/> code units ends: never inside a surrogate pair or a percent escape.</summary>
        internal static int CutEnd(string text, int limit)
        {
            var end = Math.Min(limit, text.Length);
            if (end >= text.Length)
            {
                return end;
            }

            if (end >= 1 && char.IsHighSurrogate(text[end - 1]))
            {
                end--;
            }

            // Until no '%' is among the last two code units kept ("%%" leaves none; review L5).
            while (end >= 1 && (text[end - 1] == '%' || (end >= 2 && text[end - 2] == '%')))
            {
                end -= text[end - 1] == '%' ? 1 : 2;
            }

            return end;
        }

        /// <summary>Code units of the message's start looked for, and of the stack's start they are looked for in.</summary>
        private const int Probe = 256;

        /// <summary>
        /// A record's stack: as it is up to <see cref="MaxStack"/> characters (UTF-16 code units); else the
        /// message it quotes (the <see cref="Exception.ToString"/> header) cut by <see cref="Cut"/>, then the
        /// whole cut in the middle by whole lines, so the type line and the innermost and outermost frames
        /// stay. The message is looked for only near the start (its first <see cref="Probe"/> code units in the
        /// first <c>4 × Probe</c>), then compared once, so the work is linear. A stack that does not quote it
        /// (a custom <see cref="Exception.ToString"/>) has its first line cut by <see cref="Cut"/> instead.
        /// </summary>
        internal static string? Stack(string? stack, string? message)
        {
            if (stack is null || stack.Length <= MaxStack)
            {
                return stack;
            }

            if (message is { Length: > MaxText } && Find(stack, message) is var at and >= 0)
            {
                stack = string.Concat(stack.AsSpan(0, at), Cut(message), stack.AsSpan(at + message.Length));
            }
            else
            {
                var newline = stack.IndexOf('\n');
                var first = newline < 0 ? stack.Length : newline;
                if (first > MaxText)
                {
                    stack = string.Concat(Cut(stack[..first]), stack.AsSpan(first));
                }
            }

            return CutMiddle(stack, MaxStack);
        }

        /// <summary>Where <paramref name="message"/> starts in <paramref name="stack"/> near its start, or -1.</summary>
        private static int Find(string stack, string message)
        {
            var probe = message.AsSpan(0, Math.Min(Probe, message.Length));
            var region = stack.AsSpan(0, Math.Min(stack.Length, 4 * Probe));
            var at = region.IndexOf(probe, StringComparison.Ordinal);
            return at >= 0 && at + message.Length <= stack.Length
                && stack.AsSpan(at, message.Length).SequenceEqual(message.AsSpan()) ? at : -1;
        }

        /// <summary><paramref name="text"/> cut in the middle above <paramref name="limit"/> code units: whole lines, one marker line.</summary>
        internal static string CutMiddle(string text, int limit)
        {
            if (text.Length <= limit)
            {
                return text;
            }

            var lines = text.Split('\n');
            var budget = limit - 64;
            var used = 0;
            int lo = 0, hi = lines.Length - 1;
            var tail = new List<string>();
            while (lo <= hi && used + lines[hi].Length + 1 <= budget / 2)
            {
                used += lines[hi].Length + 1;
                tail.Add(lines[hi--]);
            }

            var head = new StringBuilder();
            while (lo <= hi && used + lines[lo].Length + 1 <= budget)
            {
                used += lines[lo].Length + 1;
                head.Append(lines[lo++]).Append('\n');
            }

            head.AppendFormat(System.Globalization.CultureInfo.InvariantCulture, Elided, hi - lo + 1);
            for (var i = tail.Count - 1; i >= 0; i--)
            {
                head.Append('\n').Append(tail[i]);
            }

            return head.ToString();
        }
    }
}
