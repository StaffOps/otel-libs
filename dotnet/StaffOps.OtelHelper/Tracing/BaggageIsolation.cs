using OpenTelemetry;
using OpenTelemetry.Context;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// Gives the current flow a <see cref="Baggage.Current"/> of its own for a message handler (specs/messaging-
    /// instrumentation MQ6, design MQ-D7; shared by the Kafka and RabbitMQ packages). OpenTelemetry .NET keeps
    /// <c>Baggage.Current</c> in a holder object shared by every flow that inherited it (<c>Baggage.cs</c>,
    /// <c>EnsureBaggageHolder</c>, core-1.21.0), so setting it in a handler would also change it for the caller and
    /// for concurrent flows. <see cref="TryEnter"/> first clears the runtime-context slot in this flow, so the setter
    /// creates a new holder, then sets the baggage; <see cref="Exit"/> puts the previous holder object back. Fail safe:
    /// when the slot cannot be read or cleared (an OpenTelemetry version that renamed it), nothing is set and the
    /// caller reports it once; the handler then runs without the message's baggage, never with it written into the
    /// shared holder.
    /// </summary>
    internal static class BaggageIsolation
    {
        /// <summary>
        /// The runtime-context slot of <c>Baggage.Current</c> (OpenTelemetry.Api <c>Baggage.cs</c>, core-1.21.0). An
        /// internal name of OpenTelemetry .NET: re-check it at every OpenTelemetry bump.
        /// </summary>
        internal const string Slot = "otel.baggage";

        /// <summary>Whether <see cref="Slot"/> exists, probed once (after <c>Baggage</c> registered it).</summary>
        private static readonly Lazy<bool> SlotProbe = new(ProbeSlot);

        /// <summary>Test seam: replaces the probe's answer.</summary>
        internal static bool? AvailableOverride { get; set; }

        internal static bool Available => AvailableOverride ?? SlotProbe.Value;

        internal static bool ProbeSlot()
        {
            try
            {
                _ = Baggage.Current; // runs Baggage's static constructor, which registers the slot
                _ = RuntimeContext.GetValue(Slot);
                return true;
            }
            catch (Exception)
            {
                return false;
            }
        }

        /// <summary>
        /// Makes <paramref name="baggage"/> this flow's own <see cref="Baggage.Current"/>. Returns false, having set
        /// nothing, when the slot is unavailable or cannot be cleared; <paramref name="previousHolder"/> is then null.
        /// </summary>
        internal static bool TryEnter(Baggage baggage, out object? previousHolder)
        {
            previousHolder = null;
            if (!Available)
            {
                return false;
            }

            try
            {
                previousHolder = RuntimeContext.GetValue(Slot);
                RuntimeContext.SetValue(Slot, (object?)null);
            }
            catch (Exception)
            {
                previousHolder = null;
                return false;
            }

            Baggage.Current = baggage;
            return true;
        }

        /// <summary>Puts back the holder object <see cref="TryEnter"/> found (the caller's baggage, unchanged). Never throws.</summary>
        internal static void Exit(object? previousHolder)
        {
            try
            {
                RuntimeContext.SetValue(Slot, previousHolder);
            }
            catch (Exception)
            {
                // TryEnter read and cleared the slot, so it exists; nothing else can fail here.
            }
        }
    }
}
