using Microsoft.Extensions.DependencyInjection;
using OpenTelemetry.Instrumentation.AspNetCore;
using OpenTelemetry.Instrumentation.Http;
using StaffOps.OtelHelper;

namespace StaffOps.OtelLibs.Demo;

/// <summary>The telemetry set-up every demo app shares.</summary>
public static class DemoHosting
{
    /// <summary>
    /// The telemetry flush deadline at exit (DE-D7 amendment 2026-12-01): with the worker's drive
    /// grace it stays below the pod's terminationGracePeriodSeconds (15 s, demo.sh), as Go's
    /// <c>FlushTimeout</c> and Python's <c>FLUSH_TIMEOUT_MS</c>.
    /// </summary>
    public static readonly TimeSpan FlushTimeout = TimeSpan.FromSeconds(5);

    /// <summary>
    /// The host's stop timeout of the api and the backend (MQ-D25 item 5): the server's drain and the
    /// clients' closes within it, then the flush (<see cref="FlushTimeout"/>), below the pod's 15 s grace.
    /// The host default (30 s) would exceed the grace.
    /// </summary>
    public static readonly TimeSpan ServerShutdownTimeout = TimeSpan.FromSeconds(8);

    /// <summary>
    /// Flushes every helper provider within <see cref="FlushTimeout"/> overall, after the host stopped
    /// and before it is disposed (the provider shutdown at disposal then has nothing left to export).
    /// </summary>
    public static bool FlushAtExit(IServiceProvider services) =>
        services.ForceFlushOtelHelper((int)FlushTimeout.TotalMilliseconds);

    /// <summary>
    /// <c>AddOtelHelper()</c> with the demo scope added to the exported sources and meters; no
    /// resource attribute in code (DR0). With <c>DEMO_SUPPRESS_FRAMEWORK_EXCEPTIONS=true</c> the
    /// ASP.NET Core and HttpClient instrumentations record no exception events (DE-D8 reversal;
    /// unset by default, so the A37 gaps stay visible).
    /// </summary>
    public static IServiceCollection AddDemoTelemetry(this IServiceCollection services, Func<string, string?>? env = null)
    {
        services.AddOtelHelper(options =>
        {
            options.AdditionalActivitySources.Add(DemoTelemetry.ScopeName);
            options.AdditionalMeters.Add(DemoTelemetry.ScopeName);
        });

        if (DemoSettings.SuppressFrameworkExceptions(env))
        {
            services.Configure<AspNetCoreTraceInstrumentationOptions>(o => o.RecordException = false);
            services.Configure<HttpClientTraceInstrumentationOptions>(o => o.RecordException = false);
        }

        return services;
    }
}
