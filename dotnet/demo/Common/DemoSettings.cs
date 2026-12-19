using System.Globalization;
using System.Text.RegularExpressions;

namespace StaffOps.OtelLibs.Demo;

/// <summary>
/// Settings read from the environment (DR0: every setting from env vars; DE-D13 r3.3 names).
/// Passwords come from files (<c>DEMO_PG_PASSWORD_FILE</c>, <c>DEMO_REDIS_PASSWORD_FILE</c>), read
/// once at start-up and never logged.
/// </summary>
public static class DemoSettings
{
    /// <summary>The language of this demo set: stream and key prefix <c>demo:dotnet:</c>.</summary>
    public const string Lang = "dotnet";

    /// <summary>The Redis stream of this language (DE-D5).</summary>
    public const string StreamKey = "demo:" + Lang + ":orders";

    /// <summary>The consumer group of every language's worker (DE-D5).</summary>
    public const string ConsumerGroup = "demo-workers";

    /// <summary>The cache key of a customer's quote (DE-D4).</summary>
    public static string QuoteKey(string customer) => $"demo:{Lang}:quote:{customer}";

    /// <summary>The value of <paramref name="name"/>, or <paramref name="fallback"/> when unset or blank.</summary>
    public static string Get(string name, string fallback, Func<string, string?>? env = null)
    {
        var value = (env ?? Environment.GetEnvironmentVariable)(name);
        return string.IsNullOrWhiteSpace(value) ? fallback : value.Trim();
    }

    /// <summary>
    /// Cap of every seconds variable (DE-D7 amendment 2026-12-01): the largest whole-second delay
    /// Node.js <c>setInterval</c> takes (2^31 - 1 ms); the four languages share it.
    /// </summary>
    public const int MaxSeconds = 2147483;

    private const double MinSeconds = 0.001;

    // Plain decimal only: no sign, Infinity, NaN, hex or digit separators (double.TryParse takes several).
    private static readonly Regex DecimalPattern = new(@"^([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$", RegexOptions.CultureInvariant);
    private static readonly Regex DigitsPattern = new("^[0-9]+$", RegexOptions.CultureInvariant);
    private static readonly HashSet<string> Warned = [];

    /// <summary>
    /// What the number rules and the semconv opt-in trim: ASCII whitespace only, the same set in
    /// the four languages (string.Trim() would also drop U+0085, U+00A0 and other Unicode spaces).
    /// </summary>
    internal static readonly char[] AsciiSpace = [' ', '\t', '\n', '\v', '\f', '\r'];

    private static string RawNumber(string name, Func<string, string?>? env) =>
        ((env ?? Environment.GetEnvironmentVariable)(name) ?? "").Trim(AsciiSpace);

    /// <summary>
    /// Seconds from <paramref name="name"/> (DE-D7 amendment 2026-12-01): unset or blank gives
    /// <paramref name="fallback"/>; a plain decimal of at least 0.001 is used, capped at
    /// <see cref="MaxSeconds"/> with one warning; anything else gives <paramref name="fallback"/> with one warning.
    /// </summary>
    public static TimeSpan Seconds(string name, double fallback, Func<string, string?>? env = null, Action<string>? warn = null)
    {
        var raw = RawNumber(name, env);
        if (raw.Length == 0)
        {
            return TimeSpan.FromSeconds(fallback);
        }

        if (DecimalPattern.IsMatch(raw)
            && double.TryParse(raw, NumberStyles.Float, CultureInfo.InvariantCulture, out var seconds))
        {
            // A well-formed overflow parses to infinity: the cap takes it.
            if (seconds > MaxSeconds)
            {
                WarnOnce(name, $"{name} is above the maximum of {MaxSeconds} s, using {MaxSeconds}", warn);
                return TimeSpan.FromSeconds(MaxSeconds);
            }

            if (seconds >= MinSeconds)
            {
                return TimeSpan.FromSeconds(seconds);
            }
        }

        WarnOnce(name, $"invalid value for {name}, using the default {fallback.ToString(CultureInfo.InvariantCulture)}", warn);
        return TimeSpan.FromSeconds(fallback);
    }

    /// <summary>
    /// A TCP port (1-65535, digits only) from <paramref name="name"/>: unset or blank gives
    /// <paramref name="fallback"/>, anything else <paramref name="fallback"/> with one warning.
    /// </summary>
    public static int Port(string name, int fallback, Func<string, string?>? env = null, Action<string>? warn = null)
    {
        var raw = RawNumber(name, env);
        if (raw.Length == 0)
        {
            return fallback;
        }

        if (DigitsPattern.IsMatch(raw)
            && int.TryParse(raw, NumberStyles.None, CultureInfo.InvariantCulture, out var port) && port is > 0 and <= 65535)
        {
            return port;
        }

        WarnOnce(name, $"invalid value for {name}, using the default {fallback.ToString(CultureInfo.InvariantCulture)}", warn);
        return fallback;
    }

    // The port part of an address: 1-65535 digits, else the default port (DE18, the four languages).
    private static int PortOr(string text, int defaultPort) =>
        DigitsPattern.IsMatch(text) && int.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out var port)
            && port is > 0 and <= 65535 ? port : defaultPort;

    /// <summary>Forgets the variables already warned about (tests only).</summary>
    public static void ResetWarnings()
    {
        lock (Warned)
        {
            Warned.Clear();
        }
    }

    // One line on standard error per variable: the name and the value used, never the value typed.
    private static void WarnOnce(string name, string line, Action<string>? warn)
    {
        lock (Warned)
        {
            if (!Warned.Add(name))
            {
                return;
            }
        }

        (warn ?? (l => Console.Error.WriteLine("demo-config: " + l)))(line);
    }

    /// <summary>
    /// Reads a password from the file named by the variable <paramref name="variable"/> (trailing
    /// newline removed). Throws when the variable is unset or the file is missing or empty; the
    /// message names the variable only, never the content.
    /// </summary>
    public static string ReadSecretFile(string variable, Func<string, string?>? env = null)
    {
        var path = Get(variable, "", env);
        if (path.Length == 0)
        {
            throw new InvalidOperationException($"{variable} is not set");
        }

        if (!File.Exists(path))
        {
            throw new InvalidOperationException($"{variable}: the file does not exist");
        }

        var secret = File.ReadAllText(path).TrimEnd('\r', '\n');
        if (secret.Length == 0)
        {
            throw new InvalidOperationException($"{variable}: the file is empty");
        }

        return secret;
    }

    /// <summary>
    /// Splits <c>host[:port]</c> (an IPv6 literal in brackets, <c>[::1]:6379</c>, is accepted).
    /// A missing or invalid port gives <paramref name="defaultPort"/>.
    /// </summary>
    public static (string Host, int Port) HostPort(string address, int defaultPort)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(address);
        var value = address.Trim();
        if (value.StartsWith('['))
        {
            var close = value.IndexOf(']');
            if (close > 0)
            {
                var host = value[1..close];
                var rest = value[(close + 1)..];
                return (host, rest.StartsWith(':') ? PortOr(rest[1..], defaultPort) : defaultPort);
            }
        }

        var colon = value.LastIndexOf(':');
        if (colon > 0 && value.IndexOf(':') == colon)
        {
            return (value[..colon], PortOr(value[(colon + 1)..], defaultPort));
        }

        return (value, defaultPort);
    }

    /// <summary>
    /// The run id: <c>otel_libs.run</c> from <c>OTEL_RESOURCE_ATTRIBUTES</c> (the demo's only
    /// source, DE-D2), percent-decoded; <c>local</c> when absent. The run tokens of the exception
    /// messages (<c>rej-</c>, <c>dup-</c>, <c>unh-&lt;run&gt;</c>, DE-D8) are built from it.
    /// </summary>
    public static string RunId(string? resourceAttributes)
    {
        if (!string.IsNullOrEmpty(resourceAttributes))
        {
            foreach (var pair in resourceAttributes.Split(','))
            {
                var eq = pair.IndexOf('=');
                if (eq <= 0 || pair[..eq].Trim() != "otel_libs.run")
                {
                    continue;
                }

                string value;
                try
                {
                    value = Uri.UnescapeDataString(pair[(eq + 1)..].Trim());
                }
                catch (UriFormatException)
                {
                    continue;
                }

                if (value.Length > 0)
                {
                    return value;
                }
            }
        }

        return "local";
    }

    /// <summary>
    /// The api base URL of <c>DEMO_API_URL</c> with one trailing slash, so <c>orders</c> resolves to
    /// <c>&lt;base&gt;/orders</c>. Only absolute <c>http</c> / <c>https</c> URLs are accepted.
    /// </summary>
    public static Uri ApiBase(string url)
    {
        if (!Uri.TryCreate(url.Trim().TrimEnd('/') + "/", UriKind.Absolute, out var uri)
            || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps))
        {
            throw new InvalidOperationException("DEMO_API_URL must be an absolute http(s) URL");
        }

        return uri;
    }

    /// <summary>
    /// The backend address of <c>DEMO_BACKEND_ADDR</c> (<c>host:port</c>, or a full
    /// <c>http://</c> URL) as the gRPC channel URI; plaintext HTTP/2 when no scheme is given.
    /// </summary>
    public static Uri BackendUri(string address)
    {
        var value = address.Trim();
        if (!value.Contains("://", StringComparison.Ordinal))
        {
            value = "http://" + value;
        }

        if (!Uri.TryCreate(value, UriKind.Absolute, out var uri)
            || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps))
        {
            throw new InvalidOperationException("DEMO_BACKEND_ADDR must be host:port or an http(s) URL");
        }

        return uri;
    }

    /// <summary>The run id of this process (<see cref="RunId(string?)"/> on the process environment).</summary>
    public static string CurrentRunId() => RunId(Environment.GetEnvironmentVariable("OTEL_RESOURCE_ATTRIBUTES"));

    /// <summary>
    /// True when <c>DEMO_SUPPRESS_FRAMEWORK_EXCEPTIONS</c> is <c>true</c> (DE-D8 reversal action):
    /// the ASP.NET Core and HttpClient instrumentations stop recording exception events.
    /// </summary>
    public static bool SuppressFrameworkExceptions(Func<string, string?>? env = null) =>
        string.Equals(Get("DEMO_SUPPRESS_FRAMEWORK_EXCEPTIONS", "false", env), "true", StringComparison.OrdinalIgnoreCase);
}
