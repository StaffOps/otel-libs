using System.Diagnostics;
using StaffOps.OtelHelper.Diagnostics;

namespace StaffOps.OtelHelper.RabbitMQ
{
    /// <summary>
    /// The MQ17 guard of design MQ-D17 (the .NET RabbitMQ row): an <see cref="ActivityListener"/> on
    /// RabbitMQ.Client's native sources whose <c>Sample</c> answers <see cref="ActivitySamplingResult.None"/>, so it
    /// creates no activity by itself, and whose <c>ActivityStarted</c>, called for an activity another listener
    /// sampled, writes one line: the helper's spans stay, and each publish or delivery also gets a native span. It
    /// makes the native <c>PublisherHasListeners</c> (and the subscriber's) true. With <c>None</c> from every listener
    /// that means no span and no header write (design MQ-D20), but not no cost: RabbitMQ.Client then resolves its
    /// tracing options per publish and parses the trace headers of each delivery it receives. Process-wide, started
    /// once.
    /// </summary>
    internal static class NativeSourceGuard
    {
        internal const string PublisherSource = "RabbitMQ.Client.Publisher";
        internal const string SubscriberSource = "RabbitMQ.Client.Subscriber";

        private static readonly object Gate = new();
        private static ActivityListener? _listener;

        /// <summary>Whether the guard listens (tests).</summary>
        internal static bool Started
        {
            get
            {
                lock (Gate)
                {
                    return _listener is not null;
                }
            }
        }

        /// <summary>Starts the guard once per process.</summary>
        internal static void Start()
        {
            lock (Gate)
            {
                if (_listener is not null)
                {
                    return;
                }

                _listener = new ActivityListener
                {
                    ShouldListenTo = source => source.Name is PublisherSource or SubscriberSource,
                    Sample = NoActivity,
                    SampleUsingParentId = NoActivityById,
                    ActivityStarted = OnNativeActivity,
                };
                ActivitySource.AddActivityListener(_listener);
            }
        }

        /// <summary>The guard's sampling answer: it never creates an activity by itself.</summary>
        internal static ActivitySamplingResult NoActivity(ref ActivityCreationOptions<ActivityContext> options) => ActivitySamplingResult.None;

        /// <summary>The same answer for a parent given as an id.</summary>
        internal static ActivitySamplingResult NoActivityById(ref ActivityCreationOptions<string> options) => ActivitySamplingResult.None;

        /// <summary>Stops the guard (tests).</summary>
        internal static void Stop()
        {
            lock (Gate)
            {
                _listener?.Dispose();
                _listener = null;
            }
        }

        internal static void OnNativeActivity(Activity activity)
        {
            try
            {
                RabbitMQTelemetry.Sink.ReportOnce("rabbitmq-native-spans", DiagnosticLevel.Warn,
                    "RabbitMQ: another component subscribed RabbitMQ.Client's native spans (for example AddRabbitMQInstrumentation): each publish and delivery now also has a native span next to the helper's; on a ConnectionFactory without UseOtelHelper() the native injector can overwrite traceparent; remove the other subscription",
                    ("source", activity.Source.Name));
            }
            catch (Exception)
            {
                // Diagnostics never break the application.
            }
        }
    }
}
