using Microsoft.Extensions.Logging;

namespace StaffOps.OtelLibs.Demo;

/// <summary>
/// One flush or close of the shutdown order (messaging design MQ-D25 item 5): each step has its own
/// timeout; a step that overruns it is abandoned (it keeps running in the background, its result is
/// ignored) and the shutdown goes on with the next one. A failed or abandoned step is one WARN record
/// naming the step; nothing is thrown.
/// </summary>
public static class ShutdownSteps
{
    /// <summary>
    /// Runs <paramref name="action"/> and waits at most <paramref name="timeout"/> for it. True when it
    /// completed in time without an exception.
    /// </summary>
    public static async Task<bool> RunAsync(string step, Func<Task> action, TimeSpan timeout, ILogger logger)
    {
        ArgumentNullException.ThrowIfNull(action);
        ArgumentNullException.ThrowIfNull(logger);
        Task task;
        try
        {
            task = action();
        }
        catch (Exception ex)
        {
            DemoLog.Write(logger, LogLevel.Warning, "shutdown step failed", ex, ("demo.shutdown.step", step));
            return false;
        }

        try
        {
            await task.WaitAsync(timeout);
            return true;
        }
        catch (TimeoutException) when (!task.IsCompleted)
        {
            // Abandoned: observe its outcome so an exception it throws later is not unobserved.
            _ = task.ContinueWith(static t => _ = t.Exception, CancellationToken.None,
                TaskContinuationOptions.OnlyOnFaulted | TaskContinuationOptions.ExecuteSynchronously, TaskScheduler.Default);
            DemoLog.Write(logger, LogLevel.Warning, "shutdown step abandoned", null,
                ("demo.shutdown.step", step), ("demo.timeout_ms", (long)timeout.TotalMilliseconds));
            return false;
        }
        catch (Exception ex)
        {
            DemoLog.Write(logger, LogLevel.Warning, "shutdown step failed", ex, ("demo.shutdown.step", step));
            return false;
        }
    }

    /// <summary>
    /// <see cref="RunAsync"/> for a blocking call (a Kafka client's <c>Flush</c>, <c>Commit</c> or
    /// <c>Close</c>), run on the thread pool so the timeout can abandon it.
    /// </summary>
    public static Task<bool> RunBlockingAsync(string step, Action action, TimeSpan timeout, ILogger logger)
    {
        ArgumentNullException.ThrowIfNull(action);
        return RunAsync(step, () => Task.Run(action), timeout, logger);
    }
}
