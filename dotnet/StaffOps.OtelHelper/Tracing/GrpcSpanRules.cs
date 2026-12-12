using System.Diagnostics;
using System.Globalization;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// The gRPC rule of the sanitizing processor (specs/semconv-v1.45 SV-D3, task SM6). Semantic
    /// conventions v1.45 name the status <c>rpc.status_code</c>; the GrpcNetClient and ASP.NET Core
    /// instrumentations 1.21.0 still write <c>rpc.response.status_code</c>, which is renamed (no
    /// released 0.2.x output carried it). An ASP.NET Core span without the experimental gRPC key is
    /// HTTP-shaped and carries only the framework's <c>grpc.status_code</c> (the number as text): it gets
    /// <c>rpc.status_code</c> and <c>rpc.system.name</c> next to it. A call to a method or service the
    /// application does not have ends in an endpoint of grpc-dotnet that writes no gRPC tag at all; its route
    /// names it (<see cref="UnimplementedRoute"/>). Only the spans of the two
    /// instrumentations are touched, never an application's own. Idempotent. Delete the rename when
    /// the contrib packages write the v1.45 key (contrib #6071).
    /// </summary>
    internal static class GrpcSpanRules
    {
        internal const string StatusCodeKey = "rpc.status_code";
        internal const string SystemNameKey = "rpc.system.name";
        internal const string OldStatusCodeKey = "rpc.response.status_code";

        /// <summary>The tag <c>Grpc.AspNetCore.Server</c> and <c>Grpc.Net.Client</c> write: the numeric code as text.</summary>
        internal const string FrameworkStatusCodeKey = "grpc.status_code";

        /// <summary>
        /// The route constraint of grpc-dotnet's endpoints for unknown methods and services
        /// (<c>pkg.Svc/{unimplementedMethod:grpcunimplemented}</c>). Routing sets the route before the
        /// middleware runs, also for a CORS preflight, so the route alone does not say that the endpoint
        /// answered: that is a <c>POST</c> that ended with HTTP 200 (<see cref="IsUnimplemented"/>).
        /// </summary>
        internal const string UnimplementedRoute = ":grpcunimplemented}";

        private const string Unimplemented = "UNIMPLEMENTED";

        /// <summary>The canonical names by code (<c>grpc/doc/statuscodes.md</c>).</summary>
        private static readonly string[] Names =
        {
            "OK", "CANCELLED", "UNKNOWN", "INVALID_ARGUMENT", "DEADLINE_EXCEEDED", "NOT_FOUND", "ALREADY_EXISTS",
            "PERMISSION_DENIED", "RESOURCE_EXHAUSTED", "FAILED_PRECONDITION", "ABORTED", "OUT_OF_RANGE",
            "UNIMPLEMENTED", "INTERNAL", "UNAVAILABLE", "DATA_LOSS", "UNAUTHENTICATED",
        };

        /// <summary>Applies the rule to an ASP.NET Core SERVER or a gRPC CLIENT span; other spans are left alone.</summary>
        /// <param name="activity">The span.</param>
        /// <param name="rpcServerSpans">Whether the application turned RPC-shaped server spans on.</param>
        internal static void Apply(Activity activity, bool rpcServerSpans = false)
        {
            if (activity.OperationName is not (HttpExceptionDetail.ServerOperation or HttpExceptionDetail.GrpcClientOperation))
            {
                return;
            }

            var status = StatusCode(activity);
            if (status is null && IsUnimplemented(activity))
            {
                status = Unimplemented;

                // What the instrumentation does for an UNIMPLEMENTED a handler returns: ERROR with the code
                // name on an RPC-shaped span (the semconv server rule), nothing on an HTTP-shaped one.
                if (rpcServerSpans)
                {
                    activity.SetStatus(ActivityStatusCode.Error);
                    activity.SetTag("error.type", Unimplemented);
                }
            }

            if (status is null)
            {
                return;
            }

            if (!Equals(activity.GetTagItem(StatusCodeKey), status))
            {
                activity.SetTag(StatusCodeKey, status);
            }

            if (activity.GetTagItem(OldStatusCodeKey) is not null)
            {
                activity.SetTag(OldStatusCodeKey, null);
            }

            if (activity.GetTagItem(SystemNameKey) is null)
            {
                activity.SetTag(SystemNameKey, "grpc");
            }
        }

        /// <summary>Whether grpc-dotnet's endpoint for unknown methods and services answered the request of <paramref name="activity"/>.</summary>
        private static bool IsUnimplemented(Activity activity)
            => activity.OperationName == HttpExceptionDetail.ServerOperation
                && activity.GetTagItem("http.route") is string route && route.Contains(UnimplementedRoute, StringComparison.Ordinal)
                && activity.GetTagItem("http.request.method") is "POST"
                && activity.GetTagItem("http.response.status_code") is 200;

        /// <summary>
        /// The canonical status name of a gRPC span: <c>rpc.status_code</c>, else
        /// <c>rpc.response.status_code</c>, else the name of <c>rpc.grpc.status_code</c> or
        /// <c>grpc.status_code</c>; null when the span carries none.
        /// </summary>
        internal static string? StatusCode(Activity activity)
            => activity.GetTagItem(StatusCodeKey) as string
                ?? activity.GetTagItem(OldStatusCodeKey) as string
                ?? NameOf(activity.GetTagItem("rpc.grpc.status_code"))
                ?? NameOf(activity.GetTagItem(FrameworkStatusCodeKey));

        /// <summary>The canonical name of a numeric code (a number or its text); an unknown number as text; null for anything else.</summary>
        internal static string? NameOf(object? code)
        {
            var text = code switch
            {
                string s => s,
                int i => i.ToString(CultureInfo.InvariantCulture),
                long l => l.ToString(CultureInfo.InvariantCulture),
                _ => null,
            };
            return int.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out var number)
                ? number < Names.Length ? Names[number] : number.ToString(CultureInfo.InvariantCulture)
                : null;
        }
    }
}
