using System.Diagnostics;
using System.Diagnostics.Metrics;

namespace StaffOps.OtelLibs.Demo;

/// <summary>
/// The demo's own instrumentation scope (design DE-D8): every span the demo code creates comes
/// from <see cref="Source"/>, every custom instrument from <see cref="Meter"/>, both named
/// <c>otel-libs-demo</c> (check d selects demo spans by this scope). Register the name with
/// <c>AdditionalActivitySources</c> / <c>AdditionalMeters</c> so the helper exports them.
/// </summary>
public static class DemoTelemetry
{
    /// <summary>The instrumentation scope name of demo spans and instruments.</summary>
    public const string ScopeName = "otel-libs-demo";

    /// <summary>The source of every demo span.</summary>
    public static readonly ActivitySource Source = new(ScopeName);

    /// <summary>The meter of the demo's custom instruments (DE-D9).</summary>
    public static readonly Meter Meter = new(ScopeName);

    private const string SemconvOptIn = "OTEL_SEMCONV_STABILITY_OPT_IN";

    private static readonly char[] AsciiSpace = [' ', '\t', '\n', '\v', '\f', '\r'];

    /// <summary>
    /// The messaging system tags of a demo PRODUCER or CONSUMER span (semconv-v1.45 SV10, SV-D4):
    /// <c>messaging.system.name</c> always, and the deprecated <c>messaging.system</c> next to it
    /// unless <c>OTEL_SEMCONV_STABILITY_OPT_IN</c> holds <c>messaging</c> without
    /// <c>messaging/dup</c>. Tokens are trimmed of ASCII white space and compared without ASCII
    /// case, as the helper does.
    /// </summary>
    public static KeyValuePair<string, object?>[] MessagingSystemTags(string system, Func<string, string?>? env = null)
    {
        var stable = false;
        var dup = false;
        foreach (var token in ((env ?? Environment.GetEnvironmentVariable)(SemconvOptIn) ?? "").Split(','))
        {
            var t = AsciiLower(token.Trim(AsciiSpace));
            stable |= t == "messaging";
            dup |= t == "messaging/dup";
        }

        if (dup || !stable)
        {
            return [new("messaging.system.name", system), new("messaging.system", system)];
        }

        return [new("messaging.system.name", system)];
    }

    // A-Z only: ToLowerInvariant would also fold non-ASCII letters into a token.
    private static string AsciiLower(string value) =>
        string.Create(value.Length, value, static (span, source) =>
        {
            for (var i = 0; i < source.Length; i++)
            {
                var c = source[i];
                span[i] = c is >= 'A' and <= 'Z' ? (char)(c + 32) : c;
            }
        });
}
