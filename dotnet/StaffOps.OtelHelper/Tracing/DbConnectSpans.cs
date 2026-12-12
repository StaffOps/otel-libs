using System.Diagnostics;

namespace StaffOps.OtelHelper.Tracing
{
    /// <summary>
    /// specs/semconv-v1.45 SV12 (task SM15): a database connection open that succeeded is not
    /// exported. Npgsql 10 starts a <c>CONNECT &lt;database&gt;</c> activity for each physical open
    /// (not for a pooled one) and MySqlConnector an <c>Open</c> activity for every
    /// <c>OpenAsync</c>, pooled or not: a second CLIENT span with <c>db.system.name</c> next to
    /// the command's. The sanitizing processor clears the activity's
    /// <see cref="ActivityTraceFlags.Recorded"/> flag when it ends, so no export processor added
    /// after it exports it (an export processor the application added before <c>AddOtelHelper</c>
    /// still does).
    /// <para>
    /// A failure is never hidden: an open that ended with status <c>ERROR</c>, an
    /// <c>error.type</c> or an <c>exception</c> event is exported as before, with its record. An
    /// open that has a child span is kept too, so no exported span loses its parent. Nothing is
    /// kept: the child mark is a custom property of the open's own activity. The mark is set when the
    /// child ends: a child that ends after the open (a span the application starts inside the open
    /// and ends later) finds the open already dropped and is exported with a parent id that was
    /// never exported (a known race; neither driver starts such a span).
    /// </para>
    /// </summary>
    internal static class DbConnectSpans
    {
        /// <summary>The custom property set on a connection open when a span under it ends.</summary>
        internal const string HasChildProperty = "staffops.otelhelper.db_connect_has_child";

        private static readonly object Marked = true;

        /// <summary>
        /// Whether <paramref name="activity"/> is a connection open of a driver these rules cover:
        /// Npgsql's activity without <c>db.query.text</c> and <c>db.operation.name</c> (its command
        /// and COPY activities carry one; the duration listener uses the same test), MySqlConnector's
        /// operation <c>Open</c>. The source name is the driver's own.
        /// </summary>
        internal static bool IsConnectionOpen(Activity activity) => activity.Source.Name switch
        {
            DbSpanRules.NpgsqlSource => activity.GetTagItem("db.query.text") is null && activity.GetTagItem("db.operation.name") is null,
            DbSpanRules.MySqlConnectorSource => activity.OperationName == "Open",
            _ => false,
        };

        /// <summary>
        /// Called by the sanitizing processor for every ended activity it sanitized: marks the
        /// connection open above it, and drops a connection open that succeeded and had no child.
        /// Returns whether <paramref name="activity"/> was dropped.
        /// </summary>
        internal static bool OnEnd(Activity activity) => OnEnd(activity, IsConnectionOpen(activity));

        /// <summary>
        /// As <see cref="OnEnd(Activity)"/>, with <paramref name="isOpen"/> classified by the caller before
        /// the other rules ran (a rule that fails strips <c>db.query.text</c>, after which a command would
        /// look like an open: review M1).
        /// </summary>
        internal static bool OnEnd(Activity activity, bool isOpen)
        {
            if (activity.Parent is { } parent && IsConnectionOpen(parent))
            {
                parent.SetCustomProperty(HasChildProperty, Marked);
            }

            if (!isOpen || Failed(activity) || activity.GetCustomProperty(HasChildProperty) is not null)
            {
                return false;
            }

            activity.ActivityTraceFlags &= ~ActivityTraceFlags.Recorded;
            return true;
        }

        private static bool Failed(Activity activity)
        {
            if (activity.Status == ActivityStatusCode.Error || activity.GetTagItem("error.type") is not null)
            {
                return true;
            }

            foreach (var e in activity.Events)
            {
                if (e.Name == "exception")
                {
                    return true;
                }
            }

            return false;
        }
    }
}
