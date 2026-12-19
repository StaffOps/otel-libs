using System.Diagnostics;
using System.Net.Http.Json;
using StaffOps.OtelHelper;

namespace StaffOps.OtelLibs.Demo.Worker;

/// <summary>
/// The load driver (DE-D7): one <c>POST /orders</c> every <c>DEMO_INTERVAL_SECONDS</c> (5 s),
/// cycling the fixed sequence of ten scenarios, each in a new root span <c>demo.drive</c>.
/// </summary>
public sealed class Driver(HttpClient api, ILogger<Driver> logger, TimeSpan interval, TimeSpan? readinessPoll = null,
    int maxInFlight = Driver.MaxInFlight, TimeSpan? driveGrace = null) : BackgroundService
{
    private readonly TimeSpan _readinessPoll = readinessPoll ?? TimeSpan.FromSeconds(1);
    private readonly TimeSpan _driveGrace = driveGrace ?? Driver.DriveGrace;

    /// <summary>
    /// Waits, untraced, until the api's <c>GET /health</c> answers 200 (DE-D11 r3.6: the start-up
    /// race of the first live run). One INFO record when waiting starts and one when the api is ready.
    /// </summary>
    public async Task WaitForApiAsync(CancellationToken cancellationToken)
    {
        var waiting = false;
        while (true)
        {
            var ready = await QuietTracing.RunAsync(async () =>
            {
                try
                {
                    using var response = await api.GetAsync("health", cancellationToken);
                    return response.IsSuccessStatusCode;
                }
                catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException && !cancellationToken.IsCancellationRequested)
                {
                    return false;
                }
            });
            if (ready)
            {
                if (waiting)
                {
                    DemoLog.Write(logger, LogLevel.Information, "api ready", null);
                }

                return;
            }

            if (!waiting)
            {
                waiting = true;
                DemoLog.Write(logger, LogLevel.Information, "waiting for api", null);
            }

            await Task.Delay(_readinessPoll, cancellationToken);
        }
    }

    /// <summary>Sends the request numbered <paramref name="seq"/> in its own trace.</summary>
    public async Task DriveAsync(long seq, CancellationToken cancellationToken)
    {
        var order = ScenarioCycle.Plan(seq);
        using var drive = DemoTelemetry.Source.StartRootActivity("demo.drive");
        drive?.SetTag("demo.scenario", order.Scenario);
        try
        {
            using var response = await api.PostAsJsonAsync("orders", OrderRequest.From(order), cancellationToken);
            if (response.IsSuccessStatusCode)
            {
                drive?.SetTag("demo.outcome", "ok");
                return;
            }

            // DE-D8: a non-2xx answer is a propagated failure, not an exception in the worker:
            // status ERROR, error.type = the status code, no exception event, one WARN record.
            var status = (int)response.StatusCode;
            drive?.SetStatus(ActivityStatusCode.Error);
            drive?.SetTag("error.type", status.ToString(System.Globalization.CultureInfo.InvariantCulture));
            drive?.SetTag("demo.outcome", "error");
            DemoLog.Write(logger, LogLevel.Warning, "order request failed", null,
                ("http.response.status_code", status), ("demo.scenario", order.Scenario));
        }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException && !cancellationToken.IsCancellationRequested)
        {
            // Transport failure (api not reachable): the type on the span, the detail in the log.
            drive?.SetStatus(ActivityStatusCode.Error);
            drive?.SetTag("error.type", Failure.ErrorType(ex));
            drive?.SetTag("demo.outcome", "error");
            DemoLog.Write(logger, LogLevel.Warning, "order request failed", ex, ("demo.scenario", order.Scenario));
        }
    }

    /// <summary>
    /// Shutdown budget (DE-D7 amendment 2026-12-01): drives in flight get at most this long, then
    /// the telemetry flush, inside the host's <see cref="HostShutdownTimeout"/> and below the pod's
    /// terminationGracePeriodSeconds (15 s, demo.sh).
    /// </summary>
    public static readonly TimeSpan DriveGrace = TimeSpan.FromSeconds(8);

    /// <summary>
    /// The host's shutdown timeout, set by Program.cs: above the drive grace (8 s), which the messaging
    /// consumers' stop overlaps, and with the telemetry flush (5 s) below the pod's 15 s grace (9 + 5 = 14 s;
    /// 10 s would reach the grace exactly).
    /// </summary>
    public static readonly TimeSpan HostShutdownTimeout = TimeSpan.FromSeconds(9);

    /// <summary>
    /// The worker host's stop (DE-D7 amendment 2026-12-01, messaging MQ-D25 item 5): at most
    /// <see cref="HostShutdownTimeout"/>, and the hosted services stop concurrently, so the Kafka and
    /// RabbitMQ consumers' commit and closes (at most 1.5 s) run during the drive grace, not after it.
    /// </summary>
    public static void ConfigureHost(HostOptions options)
    {
        ArgumentNullException.ThrowIfNull(options);
        options.ShutdownTimeout = HostShutdownTimeout;
        options.ServicesStopConcurrently = true;
    }

    /// <summary>Drives running at once; a tick at the cap is skipped (the same cap in the four languages).</summary>
    public const int MaxInFlight = 32;

    private static readonly TimeSpan SkipWarnEvery = TimeSpan.FromMinutes(1);

    /// <summary>
    /// The first drive when the api is ready (t0), then one per tick at t0 + n x interval, each on its
    /// own: a slow request never delays or coalesces the next tick (DE-D7 amendment 2026-12-01, DE19).
    /// A tick with <see cref="MaxInFlight"/> drives running is skipped (the sequence does not advance),
    /// with one warning per minute at most. On stop no new drive starts; drives in flight are not
    /// cancelled and are awaited at most <see cref="DriveGrace"/>.
    /// </summary>
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        await Task.Yield();
        await WaitForApiAsync(stoppingToken);
        var inFlight = new List<Task>();
        using var timer = new PeriodicTimer(interval);
        long seq = 0;
        DateTime? lastWarn = null;
        var skipped = 0;
        try
        {
            do
            {
                inFlight.RemoveAll(t => t.IsCompleted);
                if (inFlight.Count >= maxInFlight)
                {
                    skipped++;
                    if (lastWarn is null || DateTime.UtcNow - lastWarn >= SkipWarnEvery)
                    {
                        DemoLog.Write(logger, LogLevel.Warning, "drive skipped: too many drives in flight", null,
                            ("demo.drives_in_flight", maxInFlight), ("demo.ticks_skipped", skipped));
                        lastWarn = DateTime.UtcNow;
                        skipped = 0;
                    }

                    continue;
                }

                inFlight.Add(RunDriveAsync(++seq));
            }
            while (await timer.WaitForNextTickAsync(stoppingToken));
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
        {
            // Stopping: fall through to the drain.
        }

        if (skipped > 0)
        {
            // The ticks skipped since the last warning, once at stop.
            DemoLog.Write(logger, LogLevel.Warning, "drive skipped: too many drives in flight", null,
                ("demo.drives_in_flight", maxInFlight), ("demo.ticks_skipped", skipped));
        }

        await Task.WhenAny(Task.WhenAll(inFlight), Task.Delay(_driveGrace));
    }

    // One drive, never cancelled by the stop; an unexpected failure is one WARN, the driver goes on.
    private async Task RunDriveAsync(long seq)
    {
        await Task.Yield();
        try
        {
            await DriveAsync(seq, CancellationToken.None);
        }
        catch (Exception ex)
        {
            DemoLog.Write(logger, LogLevel.Warning, "drive cycle failed", ex);
        }
    }
}
