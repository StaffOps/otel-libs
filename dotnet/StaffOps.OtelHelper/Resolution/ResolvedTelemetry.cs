using Microsoft.Extensions.Logging;
using OpenTelemetry.Trace;

namespace StaffOps.OtelHelper
{
    /// <summary>
    /// The values the helper acts on, resolved once per service provider from the code
    /// options (<c>IOptions&lt;TelemetryOptions&gt;</c>) and the process environment
    /// (design D-NET3, D-NET4). Every deferred configuration step reads this singleton,
    /// so a <c>Configure&lt;TelemetryOptions&gt;</c> registered after <c>AddOtelHelper</c>
    /// still applies. Internal: the parity driver and the tests read it through
    /// <c>InternalsVisibleTo</c>.
    /// </summary>
    internal sealed class ResolvedTelemetry
    {
        internal static readonly string[] Signals = { "traces", "metrics", "logs" };

        /// <summary>The resolved <c>service.name</c>, or <c>unknown_service:&lt;process&gt;</c> when none is configured.</summary>
        public required string ServiceName { get; init; }

        /// <summary>False when no level provided a service name (the SDK default is used, warned).</summary>
        public bool ServiceNameConfigured { get; init; } = true;

        /// <summary>The resolved <c>deployment.environment.name</c> as emitted; null = absent (ADR-003).</summary>
        public required string? Environment { get; init; }

        /// <summary>The <c>service.instance.id</c>: code, else <c>OTEL_RESOURCE_ATTRIBUTES</c>, else one id per process (D4).</summary>
        public string ServiceInstanceId { get; init; } = ResourceSetup.ProcessInstanceId;

        /// <summary>True when the instance id came from code or <c>OTEL_RESOURCE_ATTRIBUTES</c>, false when it is the per-process id.</summary>
        public bool ServiceInstanceIdConfigured { get; init; }

        /// <summary><see cref="TelemetryOptions.MinimumLogLevel"/> as set in code; null = derived from the environment.</summary>
        public LogLevel? CodeMinimumLogLevel { get; init; }

        /// <summary><c>OTEL_RESOURCE_ATTRIBUTES</c> as the helper parsed it (A16).</summary>
        public IReadOnlyDictionary<string, string> EnvResourceAttributes { get; init; } = ParsedResourceAttributes.Empty.Attributes;

        /// <summary>
        /// The generic endpoint (code, else <c>OTEL_EXPORTER_OTLP_ENDPOINT</c>) after resolution, before
        /// any <c>/v1/&lt;signal&gt;</c>; empty when none is usable. Reporting only: exporters use <see cref="SignalTargets"/>.
        /// </summary>
        public required string OtelCollectorEndpoint { get; init; }

        /// <summary>The protocol of <see cref="OtelCollectorEndpoint"/> (explicit, else port-4318 inference, else grpc).</summary>
        public string GenericOtlpProtocol { get; init; } = TelemetryOptions.ProtocolGrpc;

        /// <summary>The OTLP target of each configured signal (contract D1); a missing signal has no OTLP exporter.</summary>
        public required IReadOnlyDictionary<string, OtlpSignalTarget> SignalTargets { get; init; }

        /// <summary>Protocol set in code or a valid <c>OTEL_EXPORTER_OTLP_PROTOCOL</c>; null = per signal.</summary>
        public string? OtlpProtocol { get; init; }

        public required bool DebugLevel { get; init; }

        /// <summary>The generic export timeout (code &gt; <c>OTEL_EXPORTER_OTLP_TIMEOUT</c> &gt; 10 000 ms); each signal's own is in <see cref="ExportSettings"/>.</summary>
        public required int ExportTimeoutMs { get; init; }

        /// <summary>The generic compression, <c>gzip</c> or <c>none</c> (code &gt; <c>OTEL_EXPORTER_OTLP_COMPRESSION</c> &gt; <c>gzip</c>); each signal's own is in <see cref="ExportSettings"/>.</summary>
        public required string Compression { get; init; }

        /// <summary>The exporter settings of each signal with an OTLP target (timeout, compression, headers, TLS; task C8).</summary>
        public IReadOnlyDictionary<string, SignalExportSettings> ExportSettings { get; init; } = new Dictionary<string, SignalExportSettings>();

        /// <summary>The raw values of the OTLP header variables set at resolution (masked in forwarded SDK text); never logged.</summary>
        public IReadOnlyList<string> HeaderTexts { get; init; } = Array.Empty<string>();

        /// <summary>The exporter settings of <paramref name="signal"/>; the defaults when it has none.</summary>
        internal SignalExportSettings Export(string signal)
            => ExportSettings.TryGetValue(signal, out var settings) ? settings : SignalExportSettings.Default;

        /// <summary>The sampler the helper always sets (R6, ADR-002): the SDK never reads <c>OTEL_TRACES_SAMPLER</c> itself.</summary>
        public required Sampler Sampler { get; init; }

        /// <summary>The name diagnostics print for <see cref="Sampler"/> (a spec name, or <c>TelemetryOptions.Sampler</c>).</summary>
        public string SamplerName { get; init; } = SamplerResolver.DefaultName;

        /// <summary>The effective <c>OTEL_PROPAGATORS</c> names (R8); empty = propagation disabled.</summary>
        public IReadOnlyList<string> Propagators { get; init; } = PropagatorResolver.DefaultNames;

        public required LogLevel MinimumLogLevel { get; init; }

        public required IReadOnlyDictionary<string, object> ResourceAttributes { get; init; }

        public required IReadOnlyList<string> AdditionalActivitySources { get; init; }

        public required IReadOnlyList<string> AdditionalMeters { get; init; }

        /// <summary>
        /// The usable <see cref="TelemetryOptions.DisabledTracers"/> patterns: trimmed with the contract set,
        /// blank items dropped, duplicates collapsed (specs/scope-filter SF5); empty = the option has no effect.
        /// </summary>
        public IReadOnlyList<string> DisabledTracers { get; init; } = Array.Empty<string>();

        /// <summary>
        /// The disabled signals after precedence (comma-separated, lowercase): code
        /// <see cref="TelemetryOptions.DisabledSignals"/>, else the entries of
        /// <c>OTEL_HELPER_DISABLED_SIGNALS</c> whose exporters no standard variable (or, for
        /// metrics, no code option) chose.
        /// </summary>
        public required string DisabledSignals { get; init; }

        public required string DisabledMetrics { get; init; }

        /// <summary>Active metric exporters (<c>otlp</c>, <c>prometheus</c>, <c>console</c>); empty = no exporter.</summary>
        public required IReadOnlyList<string> MetricExporters { get; init; }

        /// <summary>The traces exporters (<c>otlp</c>, <c>console</c>) from <c>OTEL_TRACES_EXPORTER</c>, default <c>otlp</c>; empty = <c>none</c>.</summary>
        public IReadOnlyList<string> TracesExporters { get; init; } = new[] { "otlp" };

        /// <summary>The logs exporters (<c>otlp</c>, <c>console</c>) from <c>OTEL_LOGS_EXPORTER</c>, default <c>otlp</c>; empty = <c>none</c>.</summary>
        public IReadOnlyList<string> LogsExporters { get; init; } = new[] { "otlp" };

        /// <summary>The exemplar filter the helper always sets (<c>OTEL_METRICS_EXEMPLAR_FILTER</c>, default <c>trace_based</c>).</summary>
        public OpenTelemetry.Metrics.ExemplarFilterType ExemplarFilter { get; init; } = OpenTelemetry.Metrics.ExemplarFilterType.TraceBased;

        public required long ExportIntervalMs { get; init; }

        public required int PrometheusMetricsPort { get; init; }

        /// <summary>
        /// Bind address of the standalone listener from <c>OTEL_EXPORTER_PROMETHEUS_HOST</c> (A29):
        /// <c>""</c> = every interface (on .NET: every IPv4 interface, the <c>+</c> prefix), else an
        /// IP literal without brackets, ASCII-lowercased (<c>localhost</c> → <c>127.0.0.1</c>).
        /// </summary>
        public string PrometheusMetricsHost { get; init; } = "";

        /// <summary>Whether <c>OTEL_EXPORTER_PROMETHEUS_HOST</c> was <c>::</c> or <c>[::]</c> (every interface; .NET binds IPv4 only).</summary>
        public bool PrometheusHostIPv6Unspecified { get; init; }

        /// <summary>What set the listener port (code option or variable; the default names <c>OTEL_EXPORTER_PROMETHEUS_PORT</c>, contract A29).</summary>
        public string PrometheusPortSource { get; init; } = "OTEL_EXPORTER_PROMETHEUS_PORT";

        /// <summary>
        /// The address the .NET listener binds (fix round 1 of task C12): <c>""</c> = every IPv4
        /// interface; an IPv4 literal; <c>127.0.0.1</c> for the IPv6 loopback (the managed
        /// <c>HttpListener</c> cannot bind an IPv6 literal); null for any other IPv6 address, which
        /// gets no listener (never widened to every interface).
        /// </summary>
        public string? PrometheusBindHost
        {
            get
            {
                if (!PrometheusMetricsHost.Contains(':'))
                {
                    return PrometheusMetricsHost;
                }

                return System.Net.IPAddress.TryParse(PrometheusMetricsHost, out var address) && address.Equals(System.Net.IPAddress.IPv6Loopback)
                    ? "127.0.0.1"
                    : null;
            }
        }

        /// <summary>Whether the <c>prometheus</c> exporter is active with a port above 0 (the listener is wanted).</summary>
        public bool PrometheusListenerWanted
            => PrometheusMetricsPort > 0 && ResolvedMetricExporters().Contains("prometheus");

        /// <summary>The HTTP health paths as configured (code, else the contract default list); matched normalized (<see cref="Tracing.HealthMatching"/>).</summary>
        public required IReadOnlyList<string> HealthPaths { get; init; }

        /// <summary>The HTTP opt-in metrics switch (code &gt; <c>OTEL_HELPER_HTTP_OPT_IN_METRICS</c> &gt; false; A30).</summary>
        public bool HttpOptInMetrics { get; init; }

        /// <summary><c>OTEL_SDK_DISABLED</c> as the SDK reads it (<c>IConfiguration</c>).</summary>
        public required bool SdkDisabled { get; init; }

        public required bool ForwardSdkDiagnostics { get; init; }

        /// <summary><c>OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE</c>, read from <c>IConfiguration</c> as the SDK reads it.</summary>
        public OpenTelemetry.Metrics.MetricReaderTemporalityPreference MetricTemporality { get; init; }

        /// <summary>Whether the temporality variable held a valid value (only then is it applied, so a code <c>Configure&lt;MetricReaderOptions&gt;</c> wins).</summary>
        public bool MetricTemporalityConfigured { get; init; }

        /// <summary>True unless the signal is listed in the disabled signals.</summary>
        public bool IsSignalEnabled(string signal)
            => !DisabledSignals.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
                .Any(s => s.Equals(signal, StringComparison.OrdinalIgnoreCase));

        /// <summary>
        /// The exporters in effect for traces or logs: none when the signal is disabled or the SDK
        /// is; <c>otlp</c> still needs an OTLP target (<see cref="OtlpTarget"/>).
        /// </summary>
        public IReadOnlyList<string> ResolvedSignalExporters(string signal)
            => IsSignalEnabled(signal) && !SdkDisabled
                ? signal == "logs" ? LogsExporters : TracesExporters
                : Array.Empty<string>();

        /// <summary>Metric exporters in effect: none when metrics are disabled or the SDK is.</summary>
        public IReadOnlyList<string> ResolvedMetricExporters()
            => IsSignalEnabled("metrics") && !SdkDisabled ? MetricExporters : Array.Empty<string>();

        /// <summary>Whether the Prometheus listener binds: the exporter is active, the port is above 0 and the host is bindable on .NET.</summary>
        public bool PrometheusListenerActive
            => PrometheusListenerWanted && PrometheusBindHost is not null;

        /// <summary>Protocol of the generic endpoint: explicit, else port 4318 → http/protobuf, else grpc.</summary>
        public string ResolvedOtlpProtocol() => GenericOtlpProtocol;

        /// <summary>The OTLP target of one signal (URL and protocol); null when the signal has none.</summary>
        internal (string Endpoint, string Protocol)? OtlpTarget(string signal)
            => SignalTargets.TryGetValue(signal, out var target) ? (target.Endpoint, target.Protocol) : null;
    }
}

namespace StaffOps.OtelHelper
{
    /// <summary>The resolved OTLP target of one signal.</summary>
    /// <param name="Endpoint">The URL passed to the exporter: <c>scheme://host:port</c> for gRPC; for HTTP/protobuf the full URL (a generic value gets <c>/v1/&lt;signal&gt;</c>).</param>
    /// <param name="Protocol"><c>grpc</c> or <c>http/protobuf</c>.</param>
    /// <param name="Variable">The option or environment variable the endpoint came from.</param>
    /// <param name="PerSignal">Whether it came from a per-signal option or variable.</param>
    internal sealed record OtlpSignalTarget(string Endpoint, string Protocol, string Variable, bool PerSignal);
}
