namespace StaffOps.OtelHelper.Diagnostics
{
    /// <summary>
    /// What a forwarded SDK line that repeats on every scrape is about: <paramref name="Key"/> (the
    /// condition) and <paramref name="Count"/> (how much is lost now; 0 when the line has no count).
    /// </summary>
    internal readonly record struct RepeatedLine(string Key, long Count);

    /// <summary>
    /// Decides which repetitions of an SDK line are written (principle 8: a loss stays visible, without one
    /// line per scrape). Per key: the first line and every line whose count is above the highest one
    /// written go out at once; otherwise the line repeats every <see cref="Interval"/> while the condition
    /// lasts, with the count of that moment. A key holds at most <see cref="Burst"/> lines that can go out at
    /// once and gets one back per interval, so a count that grows on every scrape writes at most
    /// <see cref="Burst"/> lines plus one per interval (12 in the first hour, then 6), and is never silent
    /// for longer than an interval. Not thread-safe: the sink calls it under its lock.
    /// </summary>
    internal sealed class RepeatLimiter
    {
        internal static readonly TimeSpan Interval = TimeSpan.FromMinutes(10);

        internal const int Burst = 6;

        /// <summary>Above this many keys the rest share one (memory bound).</summary>
        internal const int MaxKeys = 1000;

        private const string OverflowKey = "";

        private readonly TimeProvider _time;
        private readonly Dictionary<string, State> _states = new(StringComparer.Ordinal);

        internal RepeatLimiter(TimeProvider time) => _time = time;

        /// <summary>Whether this occurrence of <paramref name="line"/> is written.</summary>
        internal bool ShouldWrite(RepeatedLine line)
        {
            var now = _time.GetTimestamp();
            var key = _states.ContainsKey(line.Key) || _states.Count < MaxKeys ? line.Key : OverflowKey;
            if (!_states.TryGetValue(key, out var state))
            {
                _states[key] = new State { Highest = line.Count, Written = now, Refilled = now, Lines = Burst - 1 };
                return true;
            }

            var refill = (int)Math.Min(Burst, _time.GetElapsedTime(state.Refilled, now) / Interval);
            if (refill > 0)
            {
                state.Lines = Math.Min(Burst, state.Lines + refill);
                state.Refilled = now;
            }

            if (state.Lines == 0 || (line.Count <= state.Highest && _time.GetElapsedTime(state.Written, now) < Interval))
            {
                return false;
            }

            state.Lines--;
            state.Written = now;
            state.Highest = Math.Max(state.Highest, line.Count);
            return true;
        }

        private sealed class State
        {
            public long Highest;
            public long Written;
            public long Refilled;
            public int Lines;
        }
    }
}
