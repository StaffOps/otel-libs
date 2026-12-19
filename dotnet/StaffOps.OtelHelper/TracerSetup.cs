using System;
using Microsoft.Extensions.DependencyInjection;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Instrumentation.AspNetCore;
using OpenTelemetry.Instrumentation.GrpcNetClient;
using OpenTelemetry.Instrumentation.Http;
using OpenTelemetry.Trace;
using StaffOps.OtelHelper.Diagnostics;
using StaffOps.OtelHelper.Exporters;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// Tracing in two phases (design D-NET3): the instrumentations are registered when
    /// <c>AddOtelHelper</c> runs; every value — sources, sampler, resource, filters, the
    /// exporter — is applied when the provider is built, from <see cref="ResolvedTelemetry"/>.
    /// </summary>
    internal static class TracerSetup
    {
        /// <summary>Eager part: service-registering calls only.</summary>
        internal static TracerProviderBuilder AddHelperInstrumentation(this TracerProviderBuilder builder)
            => builder
                .AddAspNetCoreInstrumentation()
                .AddHttpClientInstrumentation()
                .AddGrpcClientInstrumentation();

        /// <summary>
        /// Deferred values of the instrumentation options (design D-NET8): the health filters of the
        /// server, HttpClient and gRPC client instrumentations (contract normalization, the code
        /// <see cref="TelemetryOptions.HealthPaths"/> or the default list, and the whole
        /// <c>grpc.health.v1.Health</c> service), and one CLIENT span per gRPC call. A filtered
        /// server request is still counted in <c>http.server.request.duration</c> (the framework
        /// meter does not see the filter), and its children are not sampled under the ParentBased
        /// default (the filter clears the <c>Recorded</c> flag).
        /// </summary>
        internal static void ConfigureInstrumentationOptions(IServiceCollection services)
        {
            services.AddOptions<AspNetCoreTraceInstrumentationOptions>()
                .Configure<IServiceProvider>((opts, sp) =>
                {
                    if (!ResolvedAccess.TryGet(sp, out var resolved))
                    {
                        return;
                    }

                    var healthPaths = HealthMatching.PathSet(resolved.HealthPaths);
                    opts.Filter = httpContext => !HealthMatching.IsServerHealth(httpContext, healthPaths);

                    // ADR-014 decision 4 (task C20, design D-NET18): no message or stack on the SERVER span;
                    // ServerFailures adds the type-only event and writes the correlated record.
                    opts.RecordException = false;
                });
            services.AddOptions<HttpClientTraceInstrumentationOptions>()
                .Configure<IServiceProvider>((opts, sp) =>
                {
                    if (!ResolvedAccess.TryGet(sp, out var resolved))
                    {
                        return;
                    }

                    // Also the gRPC health service (contract A5 rulings: gRPC client health calls are
                    // excluded), for a call that reaches HttpClient without the gRPC instrumentation.
                    var healthPaths = HealthMatching.PathSet(resolved.HealthPaths);
                    opts.FilterHttpRequestMessage = req =>
                    {
                        if (!HealthMatching.IsHealth(HealthMatching.ClientPath(req), healthPaths))
                        {
                            return true;
                        }

                        // No trace context on the wire either, as Go's NewHTTPTransport (C11 fix rounds 1
                        // and 2): a traceparent here would name a span that is never exported. The
                        // instrumentation injected with the OpenTelemetry propagator before calling the
                        // filter (only what it wrote is removed); the runtime's own injection is
                        // restricted by HelperRuntimePropagator (ClientPaths).
                        HealthMatching.RemoveInjectedTraceContext(req, System.Diagnostics.Activity.Current);
                        return false;
                    };
                    HealthMatching.ClientPaths = healthPaths;

                    // ADR-014 decision 4 (task C20): no message or stack on the CLIENT span and no record
                    // (the server explains the failure); the type-only event comes from the enricher below.
                    opts.RecordException = false;
                });

            // After every Configure, so an application's enricher (set before or after AddOtelHelper) is
            // wrapped, not replacing the helper's (fix round 2026-11-30, dev M2). No helper event when the
            // application turned RecordException back on: upstream records it and the sanitizing processor
            // rewrites it to type-only (one event, dev M1).
            services.PostConfigure<HttpClientTraceInstrumentationOptions>(opts =>
            {
                var previous = opts.EnrichWithException;
                opts.EnrichWithException = (activity, exception) =>
                {
                    if (!opts.RecordException)
                    {
                        ServerFailures.AddClientTypeOnlyEvent(activity, exception);
                    }

                    previous?.Invoke(activity, exception);
                };
            });
            services.AddOptions<GrpcClientTraceInstrumentationOptions>()
                .Configure(opts =>
                {
                    // One CLIENT span per call (DN7): the gRPC span, not also HttpClient's POST.
                    opts.SuppressDownstreamInstrumentation = true;
                    opts.Filter = req => !HealthMatching.IsGrpcHealthMethod(HealthMatching.ClientPath(req));
                });
        }

        /// <summary>Deferred part, at provider build.</summary>
        internal static void ApplyResolved(IServiceProvider sp, TracerProviderBuilder builder)
        {
            if (!ResolvedAccess.TryGet(sp, out var resolved))
            {
                return;
            }

            builder.ConfigureResource(r => ResourceSetup.Apply(r, resolved, sp, "traces"));

            // The failure channel of this container (task C23) and the ASP.NET Core server records (task
            // C20): active whatever the traces exporters, as the records go to the log pipeline.
            var failureChannel = sp.GetRequiredService<Logging.FailureChannel>();
            failureChannel.Activate();
            sp.GetRequiredService<ServerFailures>().Start();

            // Always set (R6, ADR-002). OTEL_TRACES_EXPORTER=none keeps the resolved sampler (Go and
            // Python keep an SDK provider there): an inbound sampled flag reaches what HttpClient sends
            // on. Traces disabled (DisabledSignals): roots are not sampled and a remote parent's flag is
            // followed; what is propagated is the no-op tracer's (PropagatorSetup, pass-through only).
            builder.SetSampler(resolved.IsSignalEnabled("traces") ? resolved.Sampler : new ParentBasedSampler(new AlwaysOffSampler()));

            // The sanitizing processor (D-NET14, C14a) before every export processor below, and also
            // when the helper exports no traces (an exporter the application adds still sees it). The
            // helper's exporters run its rules again on each batch, for a span changed after it ended.
            var exceptionLogger = new Lazy<Microsoft.Extensions.Logging.ILogger?>(() => ExceptionLogger(sp));
            var awsExceptionLogger = new Lazy<Microsoft.Extensions.Logging.ILogger?>(() => ExceptionLogger(sp, Logging.DbExceptionLog.AwsCategory));
            var mongoExceptionLogger = new Lazy<Microsoft.Extensions.Logging.ILogger?>(() => ExceptionLogger(sp, Logging.DbExceptionLog.MongoCategory));
            var sanitizer = new SanitizingProcessor(sp.GetRequiredService<IOtelHelperDiagnostics>())
            {
                ExceptionLogger = () => exceptionLogger.Value,
                AwsExceptionLogger = () => awsExceptionLogger.Value,
                MongoExceptionLogger = () => mongoExceptionLogger.Value,
                MongoRules = sp.GetService<MongoRulesMarker>() is not null,
                FailureLogger = () => failureChannel.Logger,
                GrpcServerSpans = GrpcServerTracingCheck.KeyIsTrue(sp.GetService<Microsoft.Extensions.Configuration.IConfiguration>()),
            };
            builder.AddProcessor(sanitizer);

            // DisabledTracers (specs/scope-filter SF-D6.d): the names the helper subscribes, without the
            // disabled ones. Reported with traces and the SDK on, as Go and Python (which keep an SDK
            // provider under OTEL_TRACES_EXPORTER=none); silent otherwise (SF4).
            var diagnostics = sp.GetRequiredService<IOtelHelperDiagnostics>();
            var plan = DisabledTracers.For(resolved);
            if (resolved.IsSignalEnabled("traces") && !resolved.SdkDisabled)
            {
                DisabledTracers.Report(plan, diagnostics);
            }

            // "Off" (disabled signal, OTEL_TRACES_EXPORTER=none, or OTEL_SDK_DISABLED): instrumentation
            // registered, no source and no exporter (D-NET3, contract row "Signal on/off").
            var exporters = resolved.ResolvedSignalExporters("traces");
            if (exporters.Count == 0)
            {
                return;
            }

            foreach (var source in plan.Sources)
            {
                builder.AddSource(source);
            }

            if (resolved.DebugLevel)
            {
                builder.AddProcessor(new DebugMarkerProcessor());
            }

            if (exporters.Contains("otlp")
                && OtlpExporters.OptionsFor("traces", resolved, diagnostics, sp.GetRequiredService<ExporterClients>()) is { } otlp)
            {
                builder.AddProcessor(CreateOtlpProcessor(sp, resolved, otlp, diagnostics, sanitizer));
            }

            // OTEL_TRACES_EXPORTER=console (or the alias logging): the SDK console exporter, built
            // directly because AddConsoleExporter registers services, which this deferred step cannot.
            if (exporters.Contains("console"))
            {
                builder.AddProcessor(new SimpleActivityExportProcessor(new SanitizingConsoleActivityExporter(new ConsoleExporterOptions(), sanitizer)));
            }
        }

        /// <summary>
        /// The ADR-014 logger, or null when the container is already disposed (a late MySqlConnector
        /// event exported during shutdown: its record is best-effort).
        /// </summary>
        internal static Microsoft.Extensions.Logging.ILogger? ExceptionLogger(IServiceProvider sp, string category = Logging.DbExceptionLog.Category)
        {
            try
            {
                return sp.GetService<Microsoft.Extensions.Logging.ILoggerFactory>()?.CreateLogger(category);
            }
            catch (ObjectDisposedException)
            {
                return null;
            }
        }

        /// <summary>
        /// The OTLP batch processor: queue size and delay from the SDK's options, the export deadline
        /// of traces (A18: <c>OTEL_BSP_EXPORT_TIMEOUT</c> is not honored) and the batch size clamped to
        /// the queue size (A18: the SDK constructor would throw). The exporter sanitizes each batch
        /// (<see cref="SanitizingOtlpTraceExporter"/>, C14a).
        /// </summary>
        internal static BatchActivityExportProcessor CreateOtlpProcessor(IServiceProvider sp, ResolvedTelemetry resolved, OtlpExporterOptions otlp, IOtelHelperDiagnostics diagnostics, SanitizingProcessor? sanitizer = null)
        {
            var batch = sp.GetRequiredService<Microsoft.Extensions.Options.IOptionsMonitor<BatchExportActivityProcessorOptions>>()
                .Get(Microsoft.Extensions.Options.Options.DefaultName);
            ExportSettingsResolver.WarnIgnoredOptionTimeout(
                nameof(BatchExportActivityProcessorOptions) + "." + nameof(BatchExportActivityProcessorOptions.ExporterTimeoutMilliseconds), "OTEL_BSP_EXPORT_TIMEOUT",
                () => batch.ExporterTimeoutMilliseconds != new BatchExportActivityProcessorOptions().ExporterTimeoutMilliseconds, diagnostics);
            return new BatchActivityExportProcessor(
                new SanitizingOtlpTraceExporter(otlp, sanitizer ?? new SanitizingProcessor(diagnostics)),
                batch.MaxQueueSize,
                batch.ScheduledDelayMilliseconds,
                OtlpExporters.TimeoutFor("traces", resolved),
                ExportSettingsResolver.ClampBatchSize("OTEL_BSP", nameof(BatchExportActivityProcessorOptions), batch.MaxQueueSize, batch.MaxExportBatchSize, diagnostics));
        }
    }
}
