using System.Reflection;

namespace StaffOps.OtelHelper
{
    /// <summary>
    /// The helper's package version, the scope version of the meters it owns (specs/semconv-v1.45
    /// SV11, design SV-D11 r13): the assembly's <see cref="AssemblyInformationalVersionAttribute"/>
    /// without build metadata (<c>0.3.0-rc.5</c>, not <c>0.3.0-rc.5+&lt;commit&gt;</c>), because
    /// <see cref="AssemblyName.Version"/> reads <c>0.3.0.0</c> and is not the package version Go,
    /// Python and Node.js report.
    /// </summary>
    internal static class HelperVersion
    {
        /// <summary>The package version, or the assembly version when the attribute is absent.</summary>
        internal static readonly string? Value = Of(typeof(HelperVersion).Assembly);

        /// <summary>The package version of <paramref name="assembly"/>.</summary>
        internal static string? Of(Assembly assembly)
            => Of(assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion, assembly.GetName().Version);

        /// <summary>
        /// <paramref name="informational"/> without its build metadata (the part from <c>+</c>), else
        /// <paramref name="fallback"/> as text (also when nothing precedes the <c>+</c>).
        /// </summary>
        internal static string? Of(string? informational, Version? fallback)
        {
            if (string.IsNullOrEmpty(informational))
            {
                return fallback?.ToString();
            }

            var plus = informational.IndexOf('+', StringComparison.Ordinal);
            if (plus == 0)
            {
                return fallback?.ToString(); // build metadata only: no version text
            }

            return plus < 0 ? informational : informational[..plus];
        }
    }
}
