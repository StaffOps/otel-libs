using System.Diagnostics.Metrics;
using System.Text.RegularExpressions;
using StaffOps.OtelHelper.Metrics;
using StaffOps.OtelHelper.Tracing;
using Xunit;

namespace StaffOps.OtelHelper.Tests;

/// <summary>
/// specs/semconv-v1.45 SV11, design SV-D11 r13 (task SM14): the meter the helper owns is
/// <c>StaffOps.OtelHelper.Sql</c> with the package version and schema URL 1.45.0; the driver and
/// contrib sources keep their native names (Q9). In the <c>EnvVarTests</c> collection with the
/// other tests that listen to the helper meter.
/// </summary>
[Collection("EnvVarTests")]
public sealed class ScopeTests
{
    private const string Schema145 = "https://opentelemetry.io/schemas/1.45.0";

    /// SV11: the helper meter scope (name, version, schema URL).
    [Fact]
    public void Helper_Meter_Has_The_Package_Version_And_Schema_Url_1_45()
    {
        var meters = new List<Meter>();
        using var listener = new MeterListener
        {
            InstrumentPublished = (instrument, _) =>
            {
                if (instrument.Meter.Name == DbOperationDuration.MeterName)
                {
                    lock (meters)
                    {
                        meters.Add(instrument.Meter);
                    }
                }
            },
        };
        listener.Start();
        // Creates the process-wide meter, or reuses one another test holds (published at Start).
        DbOperationDuration.Acquire(new[] { DbMetricViews.NpgsqlMeter }).Dispose();

        Meter[] seen;
        lock (meters)
        {
            seen = meters.ToArray();
        }

        Assert.NotEmpty(seen);
        foreach (var meter in seen)
        {
            Assert.Equal(HelperVersion.Value, meter.Version);
            Assert.Equal(Schema145, meter.TelemetrySchemaUrl); // one URL for db.client.operation.duration (M3)
        }
    }

    /// SV11: the scope version is the package version.
    [Fact]
    public void Package_Version_Is_The_Csproj_Version_Not_The_Assembly_Version()
    {
        var csproj = FindUp(Path.Combine("StaffOps.OtelHelper", "StaffOps.OtelHelper.csproj"));
        var version = Regex.Match(File.ReadAllText(csproj), "<Version>([^<]+)</Version>").Groups[1].Value;
        Assert.False(string.IsNullOrEmpty(version));
        Assert.Equal(version, HelperVersion.Value);
        Assert.NotEqual(typeof(HelperVersion).Assembly.GetName().Version?.ToString(), HelperVersion.Value);
    }

    [Theory]
    [InlineData("0.3.0-rc.5+0123abcd", "0.3.0-rc.5")]
    [InlineData("0.3.0-rc.5", "0.3.0-rc.5")]
    [InlineData("1.0.0+", "1.0.0")]
    [InlineData("+abc", "1.2.3.4")]
    [InlineData("", "1.2.3.4")]
    [InlineData(null, "1.2.3.4")]
    public void Package_Version_Drops_Build_Metadata_Else_Falls_Back(string? informational, string expected)
        => Assert.Equal(expected, HelperVersion.Of(informational, new Version(1, 2, 3, 4)));

    [Fact]
    public void Package_Version_Without_Any_Version_Is_Null()
        => Assert.Null(HelperVersion.Of(null, null));

    [Fact]
    public void Driver_And_Contrib_Sources_Keep_Their_Native_Names()
    {
        // Q9: documented exceptions, not re-scoped (the table in specs/semconv-v1.45 SV-D11 r13).
        Assert.Equal("Npgsql", DbSpanRules.NpgsqlSource);
        Assert.Equal("MySqlConnector", DbSpanRules.MySqlConnectorSource);
        Assert.Equal("OpenTelemetry.Instrumentation.SqlClient", DbSpanRules.SqlClientSource);
        Assert.Equal("OpenTelemetry.Instrumentation.StackExchangeRedis", DbSpanRules.StackExchangeRedisSource);
        Assert.Equal("AWSSDK.", AwsSpanRules.SourcePrefix);
        Assert.Equal("StaffOps.OtelHelper.Sql", DbOperationDuration.MeterName);
    }

    private static string FindUp(string relative)
    {
        for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir is not null; dir = dir.Parent)
        {
            var candidate = Path.Combine(dir.FullName, relative);
            if (File.Exists(candidate))
            {
                return candidate;
            }
        }

        throw new FileNotFoundException(relative);
    }
}
