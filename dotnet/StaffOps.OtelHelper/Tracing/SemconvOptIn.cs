namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>What <c>OTEL_SEMCONV_STABILITY_OPT_IN</c> asks for one category (<see cref="SemconvOptIn.Mode"/>).</summary>
    internal enum SemconvMode
    {
        /// <summary>The category is not named: the contract's default for it.</summary>
        Default,

        /// <summary>The category alone (<c>rpc</c>): the current keys, without the older ones.</summary>
        Current,

        /// <summary>The category with <c>/dup</c> (it wins over the category alone): both generations.</summary>
        Both,
    }

    /// <summary>
    /// The reader of <c>OTEL_SEMCONV_STABILITY_OPT_IN</c> (contract R10, A25, A30;
    /// specs/semconv-v1.45 SV-D3): comma-separated tokens, trimmed with the contract set and
    /// ASCII-folded, as Go, Python and Node.js read them.
    /// </summary>
    internal static class SemconvOptIn
    {
        internal const string Variable = "OTEL_SEMCONV_STABILITY_OPT_IN";

        /// <summary>The mode of <paramref name="category"/> (lower case) in the variable's value <paramref name="optIn"/>.</summary>
        internal static SemconvMode Mode(string? optIn, string category)
        {
            var mode = SemconvMode.Default;
            foreach (var item in (optIn ?? string.Empty).Split(','))
            {
                var token = ContractText.AsciiLower(ContractText.Trim(item));
                if (token == category + "/dup")
                {
                    return SemconvMode.Both;
                }

                if (token == category)
                {
                    mode = SemconvMode.Current;
                }
            }

            return mode;
        }
    }
}
