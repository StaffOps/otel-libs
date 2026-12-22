namespace OpenTelemetry.Instrumentation.ConfluentKafka
{
    /// <summary>
    /// A type in the ConfluentKafka contrib's namespace (task MX11, MQ17): the helper recognizes a contrib consumer by
    /// its type's namespace. The contrib package is not a dependency, so the tests use this stand-in.
    /// </summary>
    internal sealed class InstrumentedConsumerStandIn
    {
    }
}
