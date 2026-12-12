using System.Diagnostics;
using System.Reflection;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper
{
    /// <summary>
    /// Extensions for ActivitySource to simplify common tracing patterns.
    /// </summary>
    public static class ActivitySourceExtensions
    {
        // Activity.Stop sets Activity.Current back to the activity that was current when Start ran.
        // StartRootActivity has to clear Activity.Current before Start (a parent is otherwise taken
        // from it), so it records the real previous activity there afterwards (design N3).
        private static readonly FieldInfo? PreviousActiveActivity =
            typeof(Activity).GetField("_previousActiveActivity", BindingFlags.Instance | BindingFlags.NonPublic);

        /// <summary>
        /// Starts a new root Activity (new trace), ignoring the current one. Use in workers and
        /// background services where each iteration is an independent trace. While the root runs it
        /// is <see cref="Activity.Current"/>; when it is stopped or disposed the previous
        /// <see cref="Activity.Current"/> is current again. When no activity is created (no listener,
        /// or the sampler drops it) <see cref="Activity.Current"/> is left as it was and null is returned.
        /// On a runtime without the field <c>Activity.Stop</c> restores, one warning goes to the
        /// helper's fallback diagnostics sink (standard error) and the previous activity is not restored.
        /// </summary>
        public static Activity? StartRootActivity(this ActivitySource source, string name)
            => StartRoot(source, name, ActivityKind.Internal, null, null);

        /// <summary><see cref="StartRootActivity"/> with a kind, tags and links (the span function's <c>root</c>).</summary>
        internal static Activity? StartRoot(ActivitySource source, string name, ActivityKind kind,
            IEnumerable<KeyValuePair<string, object?>>? tags, IEnumerable<ActivityLink>? links)
        {
            var previous = Activity.Current;
            Activity.Current = null;
            var activity = source.StartActivity(name, kind, default(ActivityContext), tags, links);
            if (activity is null)
            {
                Activity.Current = previous;
                return null;
            }

            if (previous is not null && !TrySetPrevious(activity, previous, PreviousActiveActivity))
            {
                OtelHelperDiagnostics.Fallback.ReportOnce("start-root-restore", DiagnosticLevel.Warn,
                    "StartRootActivity cannot restore the previous Activity.Current on this runtime; it is null after the root stops");
            }

            return activity;
        }

        // ── the span function (task C23, contract design D15, ADR-016; design D-NET17) ──

        /// <summary>
        /// Runs <paramref name="work"/> in a new activity and applies the failure rule: when the work
        /// throws, the activity gets status ERROR without a description and <c>error.type</c>, no
        /// <c>exception</c> event, and one ERROR log record carries the message and stack trace in its
        /// context (<see cref="Failures"/>); the exception propagates unchanged (it is observed with an
        /// exception filter, never caught). A cancellation (<see cref="OperationCanceledException"/>
        /// without a timeout cause, see <see cref="Failures.RecordFailure"/>) leaves the activity Unset
        /// with no record. On success the status stays Unset: the helper never sets Ok. The activity is
        /// stopped when the work returns; it is null when none was created (no listener, or not sampled
        /// in a way that creates none).
        /// </summary>
        /// <param name="source">The activity source.</param>
        /// <param name="name">The activity name.</param>
        /// <param name="work">The work; receives the activity (null when none was created).</param>
        /// <param name="kind">The activity kind (default Internal).</param>
        /// <param name="root">True starts a new trace, as <see cref="StartRootActivity"/>.</param>
        /// <param name="tags">Start tags (visible to the sampler).</param>
        /// <param name="links">Links.</param>
        public static void WithSpan(this ActivitySource source, string name, Action<Activity?> work,
            ActivityKind kind = ActivityKind.Internal, bool root = false,
            IEnumerable<KeyValuePair<string, object?>>? tags = null, IEnumerable<ActivityLink>? links = null)
        {
            Validate(source, name, work);
            using var activity = Start(source, name, kind, root, tags, links);
            try
            {
                work(activity);
            }
            catch (Exception e) when (Fail(e, activity))
            {
                throw; // never reached: Fail returns false, so the exception is not caught
            }
        }

        /// <summary>
        /// <see cref="WithSpan(ActivitySource, string, Action{Activity?}, ActivityKind, bool, IEnumerable{KeyValuePair{string, object?}}?, IEnumerable{ActivityLink}?)"/>
        /// returning the work's value. For asynchronous work use <c>WithSpanAsync</c>: a
        /// <see cref="Task"/> or <see cref="ValueTask"/> returned here ends the activity when the call
        /// returns, before the work completes (one diagnostics warning per activity name says so).
        /// </summary>
        /// <inheritdoc cref="WithSpan(ActivitySource, string, Action{Activity?}, ActivityKind, bool, IEnumerable{KeyValuePair{string, object?}}?, IEnumerable{ActivityLink}?)" path="/param"/>
        public static T WithSpan<T>(this ActivitySource source, string name, Func<Activity?, T> work,
            ActivityKind kind = ActivityKind.Internal, bool root = false,
            IEnumerable<KeyValuePair<string, object?>>? tags = null, IEnumerable<ActivityLink>? links = null)
        {
            Validate(source, name, work);
            if (IsAwaitable(typeof(T)))
            {
                (Logging.FailureChannel.Current?.Diagnostics ?? OtelHelperDiagnostics.Fallback).ReportOnce(AwaitableKey(name), DiagnosticLevel.Warn,
                    "WithSpan returned a task: the activity ends before the work completes; use WithSpanAsync", ("name", name));
            }

            using var activity = Start(source, name, kind, root, tags, links);
            try
            {
                return work(activity);
            }
            catch (Exception e) when (Fail(e, activity))
            {
                throw; // never reached
            }
        }

        /// <summary>
        /// The asynchronous form of <see cref="WithSpan(ActivitySource, string, Action{Activity?}, ActivityKind, bool, IEnumerable{KeyValuePair{string, object?}}?, IEnumerable{ActivityLink}?)"/>:
        /// the activity ends when the task completes; a faulted task is a failure, a cancelled one is not.
        /// </summary>
        /// <inheritdoc cref="WithSpan(ActivitySource, string, Action{Activity?}, ActivityKind, bool, IEnumerable{KeyValuePair{string, object?}}?, IEnumerable{ActivityLink}?)" path="/param"/>
        public static async Task WithSpanAsync(this ActivitySource source, string name, Func<Activity?, Task> work,
            ActivityKind kind = ActivityKind.Internal, bool root = false,
            IEnumerable<KeyValuePair<string, object?>>? tags = null, IEnumerable<ActivityLink>? links = null)
        {
            Validate(source, name, work);
            using var activity = Start(source, name, kind, root, tags, links);
            Task task;
            try
            {
                task = work(activity);
            }
            catch (Exception e) when (Fail(e, activity))
            {
                throw; // never reached
            }

            // A null task is invalid code input (R8): fail fast, not an application failure.
            ThrowIfNullTask(task, name);
            try
            {
                await task.ConfigureAwait(false);
            }
            catch (Exception e) when (Fail(e, activity))
            {
                throw; // never reached
            }
        }

        /// <summary>
        /// <see cref="WithSpanAsync(ActivitySource, string, Func{Activity?, Task}, ActivityKind, bool, IEnumerable{KeyValuePair{string, object?}}?, IEnumerable{ActivityLink}?)"/>
        /// returning the work's value.
        /// </summary>
        /// <inheritdoc cref="WithSpan(ActivitySource, string, Action{Activity?}, ActivityKind, bool, IEnumerable{KeyValuePair{string, object?}}?, IEnumerable{ActivityLink}?)" path="/param"/>
        public static async Task<T> WithSpanAsync<T>(this ActivitySource source, string name, Func<Activity?, Task<T>> work,
            ActivityKind kind = ActivityKind.Internal, bool root = false,
            IEnumerable<KeyValuePair<string, object?>>? tags = null, IEnumerable<ActivityLink>? links = null)
        {
            Validate(source, name, work);
            using var activity = Start(source, name, kind, root, tags, links);
            Task<T> task;
            try
            {
                task = work(activity);
            }
            catch (Exception e) when (Fail(e, activity))
            {
                throw; // never reached
            }

            ThrowIfNullTask(task, name);
            try
            {
                return await task.ConfigureAwait(false);
            }
            catch (Exception e) when (Fail(e, activity))
            {
                throw; // never reached
            }
        }

        private static void Validate(ActivitySource source, string name, Delegate work)
        {
            ArgumentNullException.ThrowIfNull(source);
            ArgumentNullException.ThrowIfNull(name);
            ArgumentNullException.ThrowIfNull(work);
        }

        private static Activity? Start(ActivitySource source, string name, ActivityKind kind, bool root,
            IEnumerable<KeyValuePair<string, object?>>? tags, IEnumerable<ActivityLink>? links)
            => root
                ? StartRoot(source, name, kind, tags, links)
                : source.StartActivity(name, kind, default(ActivityContext), tags, links);

        /// <summary>Work that returned a null task is invalid code input (R8): it fails fast and is not marked as an application failure.</summary>
        private static void ThrowIfNullTask(Task? task, string name)
        {
            if (task is null)
            {
                throw new InvalidOperationException($"WithSpanAsync work for \"{name}\" returned a null task");
            }
        }

        private static readonly object AwaitableGate = new();
        private static readonly HashSet<string> AwaitableNames = new(StringComparer.Ordinal);

        /// <summary>Maximum span names with their own "returned a task" warning; later names share one warning.</summary>
        internal const int MaxAwaitableWarningNames = 16;

        /// <summary>The once-key of the "returned a task" warning: per name for the first <see cref="MaxAwaitableWarningNames"/> names, then one shared key (bounded).</summary>
        internal static string AwaitableKey(string name) => AwaitableKey(name, AwaitableNames, MaxAwaitableWarningNames);

        /// <summary><see cref="AwaitableKey(string)"/> over <paramref name="names"/> (test seam).</summary>
        internal static string AwaitableKey(string name, HashSet<string> names, int max)
        {
            lock (AwaitableGate)
            {
                if (names.Contains(name) || (names.Count < max && names.Add(name)))
                {
                    return "withspan-awaitable:" + name;
                }
            }

            return "withspan-awaitable:*";
        }

        /// <summary>The exception filter: applies the rule (not to a cancellation) and returns false, so the exception is never caught.</summary>
        private static bool Fail(Exception e, Activity? activity)
        {
            try
            {
                if (!Failures.IsCancellation(e))
                {
                    Failures.Mark(e, activity, markingStack: false);
                }
            }
            catch (Exception)
            {
                // Mark never throws; an exception filter must not throw either.
            }

            return false;
        }

        /// <summary>A task type a synchronous span would end before: <see cref="Task"/>, <see cref="ValueTask"/> and their generic forms.</summary>
        internal static bool IsAwaitable(Type t)
            => typeof(Task).IsAssignableFrom(t) || t == typeof(ValueTask) || (t.IsGenericType && t.GetGenericTypeDefinition() == typeof(ValueTask<>));

        /// <summary>Records <paramref name="previous"/> as the activity <paramref name="root"/> restores on stop; false when the runtime has no such field.</summary>
        internal static bool TrySetPrevious(Activity root, Activity previous, FieldInfo? field)
        {
            if (field?.FieldType != typeof(Activity))
            {
                return false;
            }

            field.SetValue(root, previous);
            return true;
        }
    }
}
