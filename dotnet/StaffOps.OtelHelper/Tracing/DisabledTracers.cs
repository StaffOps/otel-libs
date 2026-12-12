using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Metrics;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// <see cref="TelemetryOptions.DisabledTracers"/> (specs/scope-filter, design SF-D6.d, SF-D9, SF-D11;
    /// task SFT7). .NET disables a tracer by never subscribing its <c>ActivitySource</c>: the helper leaves
    /// the matching names out of what it passes to <c>AddSource</c>, so <c>StartActivity</c> returns null
    /// and <c>Activity.Current</c> stays the caller's (SF3). No sampler and no processor: a sampler's
    /// <c>Drop</c> under a root or remote parent still creates a propagation-only activity with its own span
    /// id. Matching folds letter case with <see cref="StringComparison.OrdinalIgnoreCase"/>, as the SDK compares
    /// exact source names (non-ASCII letters included: a recorded exception to the contract's ASCII folding).
    /// The SDK 1.21.0 matches a single <c>prefix*</c> item the same way, but two or more <c>prefix*</c> items (the
    /// restored <c>StaffOps.OtelHelper.*</c> with the AWS package's <c>AWSSDK.*</c>) or an item with <c>?</c> or an
    /// inner <c>*</c> with one case-insensitive, culture-invariant regex, which can differ for some non-ASCII
    /// letters; that changes only what a kept wildcard item subscribes, never which exact names are left out.
    /// The decision is made once, when the provider is built; nothing is kept per source name.
    /// </summary>
    internal static class DisabledTracers
    {
        /// <summary>The scope prefix of the helper's own packages (ADR-018 R9): such a source is never disabled (SF10).</summary>
        internal const string ProtectedPrefix = "StaffOps.OtelHelper.";

        /// <summary>The glob of the protected names, for the setup-time intersection warning.</summary>
        internal const string ProtectedPattern = ProtectedPrefix + "*";

        /// <summary>
        /// Sources the core's instrumentation packages subscribe on the provider builder (checked in their
        /// code at the pinned versions, net10.0): <c>OpenTelemetry.Instrumentation.AspNetCore</c> 1.21.0
        /// (<c>Microsoft.AspNetCore</c>; SignalR and Razor components on .NET 9 and 10),
        /// <c>OpenTelemetry.Instrumentation.Http</c> 1.21.0 (<c>System.Net.Http</c>) and
        /// <c>OpenTelemetry.Instrumentation.GrpcNetClient</c> 1.21.0-beta.1 (its assembly name). The helper
        /// never adds them itself, so a pattern cannot remove them: warn-only.
        /// </summary>
        internal static readonly string[] CoreInstrumentationSources =
        {
            "Microsoft.AspNetCore",
            "Microsoft.AspNetCore.SignalR.Server",
            "Microsoft.AspNetCore.Components",
            "Microsoft.AspNetCore.Components.Server.Circuits",
            "System.Net.Http",
            "OpenTelemetry.Instrumentation.GrpcNetClient",
        };

        /// <summary>
        /// Sources the opt-in packages subscribe on the builder (SqlClient, StackExchange.Redis, the AWS SDK,
        /// the MongoDB driver), from the constants the core already holds. The core cannot tell whether a
        /// package is installed, so the warning is conditional. Warn-only: the MongoDB package adds
        /// <c>MongoDB.Driver</c> with <c>AddSource</c> on the builder, so a pattern cannot remove it
        /// (specs/mongodb-instrumentation MG-D7 item 7; scope-filter SF-D6.d).
        /// </summary>
        internal static readonly string[] OptInInstrumentationSources =
        {
            DbSpanRules.SqlClientSource,
            DbSpanRules.StackExchangeRedisSource,
            AwsSpanRules.SourcePrefix + "*",
            DbSpanRules.MongoDbSource,
        };

        /// <summary>The fixed substrings the parity fixture asserts (design SF-D8).</summary>
        internal const string InfoText = "disabled tracers:";
        internal const string StarOnlyText = "disables every tracer";
        internal const string ProtectedText = "helper scope stays enabled";
        internal const string WildcardText = "not subtracted from wildcard source";
        internal const string DriverText = "database driver source is kept";
        internal const string InstrumentationText = "subscribed by an instrumentation package is not removed";
        internal const string CaseText = "matches only when letter case is ignored";

        /// <summary>One setup-time warning: its once-per-sink key, its text and its attributes.</summary>
        internal sealed record Warning(string Key, string Message, (string Key, string Value)[] Attributes);

        /// <summary>What the helper subscribes and what it reports.</summary>
        internal sealed record Plan(IReadOnlyList<string> Patterns, IReadOnlyList<string> Sources, IReadOnlyList<Warning> Warnings);

        /// <summary>
        /// The usable patterns of <paramref name="items"/>: trimmed with the contract set, null and blank
        /// items dropped (the validator fails a null item), exact duplicates collapsed, in order (SF5).
        /// </summary>
        internal static string[] Usable(IEnumerable<string?>? items)
        {
            if (items is null)
            {
                return Array.Empty<string>();
            }

            var seen = new HashSet<string>(StringComparer.Ordinal);
            var usable = new List<string>();
            foreach (var item in items)
            {
                if (ContractText.NonBlank(item) is { } pattern && seen.Add(pattern))
                {
                    usable.Add(pattern);
                }
            }

            return usable.ToArray();
        }

        /// <summary>
        /// The names the helper passes to <c>AddSource</c>: the service name, then each
        /// <see cref="TelemetryOptions.AdditionalActivitySources"/> item; with no usable pattern, exactly that
        /// list (SF1).
        /// </summary>
        internal static Plan For(ResolvedTelemetry resolved)
            => For(resolved.ServiceName, resolved.AdditionalActivitySources, resolved.AdditionalMeters, resolved.DisabledTracers);

        /// <summary>
        /// The plan for <paramref name="patterns"/> (SF8): a matching exact name is left out unless protected;
        /// an application wildcard item is left out only when a pattern is the same text (letter case ignored),
        /// and the protected names it covered are subscribed instead; a different wildcard item is kept and
        /// warned when it and a pattern can match a common name.
        /// </summary>
        internal static Plan For(string serviceName, IReadOnlyList<string> appSources, IReadOnlyList<string> appMeters, IReadOnlyList<string> patterns)
        {
            var candidates = new List<string>(appSources.Count + 1) { serviceName };
            candidates.AddRange(appSources);
            if (patterns.Count == 0)
            {
                return new Plan(patterns, candidates, Array.Empty<Warning>());
            }

            // The drivers the DB duration recorder may create activities for (MetricsSetup leases it for the
            // DbMetricViews.Drivers in AdditionalMeters, with the same ordinal test): unsubscribing them would
            // leave propagation-only activities with their own span ids, which breaks SF3.
            var drivers = DbMetricViews.Drivers.Where(appMeters.Contains).ToArray();
            var sources = new List<string>(candidates.Count);
            var warnings = new List<Warning>();
            var restored = new List<string>();
            foreach (var name in candidates)
            {
                if (name is null)
                {
                    sources.Add(name!); // as without the option: AddSource rejects it
                    continue;
                }

                if (IsWildcard(name))
                {
                    PlanWildcard(name, patterns, drivers, sources, restored, warnings);
                    continue;
                }

                var matching = patterns.FirstOrDefault(p => Matches(p, name, ignoreCase: true));
                if (matching is null || IsProtected(name, drivers))
                {
                    sources.Add(name);
                    continue;
                }

                if (!patterns.Any(p => Matches(p, name, ignoreCase: false)))
                {
                    warnings.Add(CaseWarning(matching, name));
                }
            }

            foreach (var name in restored)
            {
                if (!sources.Contains(name, StringComparer.OrdinalIgnoreCase))
                {
                    sources.Add(name);
                }
            }

            foreach (var pattern in patterns)
            {
                warnings.AddRange(PatternWarnings(pattern, drivers));
            }

            return new Plan(patterns, sources, warnings);
        }

        /// <summary>Writes the INFO line and the warnings of <paramref name="plan"/>, each once per sink (SF7, design SF-D9).</summary>
        internal static void Report(Plan plan, IOtelHelperDiagnostics diagnostics)
        {
            if (plan.Patterns.Count == 0)
            {
                return;
            }

            // Patterns come from code and are not secrets; each is still echoed (escaped, cut).
            diagnostics.ReportOnce("disabled-tracers:info", DiagnosticLevel.Info,
                InfoText + " the helper does not subscribe the ActivitySource names these patterns match (letter case ignored)",
                plan.Patterns.Select(p => ("pattern", p)).ToArray());
            foreach (var warning in plan.Warnings)
            {
                diagnostics.ReportOnce(warning.Key, DiagnosticLevel.Warn, warning.Message, warning.Attributes);
            }
        }

        private static void PlanWildcard(string item, IReadOnlyList<string> patterns, string[] drivers,
            List<string> sources, List<string> restored, List<Warning> warnings)
        {
            var identical = patterns.FirstOrDefault(p => string.Equals(p, item, StringComparison.OrdinalIgnoreCase));

            // Every name such an item matches is protected: nothing to remove (the protected warning names the pattern).
            if (identical is null || LiteralPrefix(item).StartsWith(ProtectedPrefix, StringComparison.OrdinalIgnoreCase))
            {
                sources.Add(item);
                foreach (var pattern in identical is null ? patterns : Array.Empty<string>())
                {
                    if (Intersect(pattern, item, ignoreCase: true))
                    {
                        warnings.Add(new Warning($"disabled-tracers:wildcard:{item}\u0000{pattern}",
                            "tracer pattern " + WildcardText + " in AdditionalActivitySources: the names both match stay subscribed",
                            new[] { ("pattern", pattern), ("source", item) }));
                    }
                }

                return;
            }

            if (!patterns.Any(p => string.Equals(p, item, StringComparison.Ordinal)))
            {
                warnings.Add(CaseWarning(identical, item));
            }

            // The protected names the dropped item covered stay subscribed (SF8).
            restored.AddRange(drivers.Where(d => Matches(item, d, ignoreCase: true)));
            if (Intersect(item, ProtectedPattern, ignoreCase: true))
            {
                restored.Add(ProtectedPattern);
            }
        }

        private static IEnumerable<Warning> PatternWarnings(string pattern, string[] drivers)
        {
            if (pattern.Trim('*').Length == 0)
            {
                yield return new Warning("disabled-tracers:star:" + pattern,
                    "tracer pattern " + StarOnlyText + " the helper subscribes, except the protected " + ProtectedPattern
                    + " sources and the database drivers whose meter is in AdditionalMeters",
                    new[] { ("pattern", pattern) });
            }

            if (Intersect(pattern, ProtectedPattern, ignoreCase: true))
            {
                yield return new Warning("disabled-tracers:protected:" + pattern,
                    "tracer pattern can match a " + ProtectedPattern + " name; that " + ProtectedText,
                    new[] { ("pattern", pattern) });
            }

            foreach (var driver in drivers.Where(d => Matches(pattern, d, ignoreCase: true)))
            {
                yield return new Warning($"disabled-tracers:driver:{pattern}\u0000{driver}",
                    "tracer pattern matches a database driver whose meter is in AdditionalMeters; that " + DriverText,
                    new[] { ("pattern", pattern), ("source", driver) });
            }

            var instrumentation = CoreInstrumentationSources.Concat(OptInInstrumentationSources)
                .Where(s => Intersect(pattern, s, ignoreCase: true))
                .ToArray();
            if (instrumentation.Length > 0)
            {
                yield return new Warning("disabled-tracers:instrumentation:" + pattern,
                    "tracer pattern can match a source the helper does not add itself; a source " + InstrumentationText,
                    new[] { ("pattern", pattern) }.Concat(instrumentation.Select(s => ("source", s))).ToArray());
            }
        }

        private static Warning CaseWarning(string pattern, string source)
            => new("disabled-tracers:case:" + source,
                "tracer pattern " + CaseText + " (the SDK subscribes sources that way); the source is not subscribed",
                new[] { ("pattern", pattern), ("source", source) });

        private static bool IsProtected(string name, string[] drivers)
            => name.StartsWith(ProtectedPrefix, StringComparison.OrdinalIgnoreCase)
                || drivers.Any(d => string.Equals(d, name, StringComparison.OrdinalIgnoreCase));

        /// <summary>A wildcard source name as the SDK reads it (<c>WildcardHelper.ContainsWildcard</c>: <c>*</c> or <c>?</c>).</summary>
        internal static bool IsWildcard(string name) => name.IndexOfAny(Wildcards) >= 0;

        private static readonly char[] Wildcards = { '*', '?' };

        private static string LiteralPrefix(string item) => item[..item.IndexOfAny(Wildcards)];

        // ── the contract glob (design SF-D4) ────────────────────────────────

        /// <summary>
        /// Whether <paramref name="name"/> matches <paramref name="pattern"/>: <c>*</c> any run of characters,
        /// <c>?</c> one character (a surrogate pair is one character), every other character literal, anchored at
        /// both ends; with <paramref name="ignoreCase"/>, two characters are equal as
        /// <see cref="StringComparison.OrdinalIgnoreCase"/> compares them. At most |pattern| × |name| steps.
        /// </summary>
        internal static bool Matches(string pattern, string name, bool ignoreCase)
        {
            var p = Characters(pattern);
            var n = Characters(name);
            int pi = 0, ni = 0, star = -1, mark = 0;
            while (ni < n.Length)
            {
                if (pi < p.Length && p[pi] == '*')
                {
                    star = pi++;
                    mark = ni;
                }
                else if (pi < p.Length && (p[pi] == '?' || Same(p[pi], n[ni], ignoreCase)))
                {
                    pi++;
                    ni++;
                }
                else if (star >= 0)
                {
                    pi = star + 1;
                    ni = ++mark;
                }
                else
                {
                    return false;
                }
            }

            while (pi < p.Length && p[pi] == '*')
            {
                pi++;
            }

            return pi == p.Length;
        }

        /// <summary>
        /// Whether some name matches both patterns (design SF-D4): a walk of the product of the two patterns'
        /// automata, at most (|a| + 1) × (|b| + 1) states.
        /// </summary>
        internal static bool Intersect(string a, string b, bool ignoreCase)
        {
            var p = Characters(a);
            var q = Characters(b);
            var width = q.Length + 1;
            var seen = new bool[(p.Length + 1) * width];
            var stack = new Stack<int>();
            stack.Push(0);
            seen[0] = true;
            void Push(int i, int j)
            {
                var k = (i * width) + j;
                if (!seen[k])
                {
                    seen[k] = true;
                    stack.Push(k);
                }
            }

            while (stack.Count > 0)
            {
                var k = stack.Pop();
                int i = k / width, j = k % width;
                if (i == p.Length && j == q.Length)
                {
                    return true;
                }

                if (i < p.Length && p[i] == '*')
                {
                    Push(i + 1, j);
                }

                if (j < q.Length && q[j] == '*')
                {
                    Push(i, j + 1);
                }

                if (i == p.Length || j == q.Length)
                {
                    continue;
                }

                var literalP = p[i] is not '*' and not '?';
                var literalQ = q[j] is not '*' and not '?';
                if (literalP && literalQ && !Same(p[i], q[j], ignoreCase))
                {
                    continue;
                }

                Push(p[i] == '*' ? i : i + 1, q[j] == '*' ? j : j + 1);
            }

            return false;
        }

        /// <summary>The characters of <paramref name="text"/>: a surrogate pair is one code point, a lone surrogate keeps its own value.</summary>
        private static int[] Characters(string text)
        {
            var result = new List<int>(text.Length);
            for (var i = 0; i < text.Length; i++)
            {
                if (char.IsHighSurrogate(text[i]) && i + 1 < text.Length && char.IsLowSurrogate(text[i + 1]))
                {
                    result.Add(char.ConvertToUtf32(text[i], text[i + 1]));
                    i++;
                }
                else
                {
                    result.Add(text[i]);
                }
            }

            return result.ToArray();
        }

        private static bool Same(int a, int b, bool ignoreCase)
        {
            if (a == b)
            {
                return true;
            }

            if (!ignoreCase)
            {
                return false;
            }

            if (a < 128 && b < 128)
            {
                return (a | 0x20) == (b | 0x20) && (a | 0x20) is >= 'a' and <= 'z';
            }

            Span<char> x = stackalloc char[2];
            Span<char> y = stackalloc char[2];
            return MemoryExtensions.Equals(Encode(a, x), Encode(b, y), StringComparison.OrdinalIgnoreCase);
        }

        private static ReadOnlySpan<char> Encode(int value, Span<char> buffer)
        {
            if (value > 0xFFFF)
            {
                var text = char.ConvertFromUtf32(value);
                buffer[0] = text[0];
                buffer[1] = text[1];
                return buffer;
            }

            buffer[0] = (char)value;
            return buffer[..1];
        }
    }
}
