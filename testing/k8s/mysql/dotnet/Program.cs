// .NET MySQL probe (specs/semconv-v1.45 SM11, design SV-D9): one run of five
// statements against a real MySQL through MySqlConnector and
// StaffOps.OtelHelper.Sql: CREATE TABLE, a parameterized INSERT and SELECT, a
// duplicate-key INSERT (1062) and a parameterized statement with a syntax error
// (1064). It runs as a Kubernetes Job (testing/k8s/mysql/probe.sh);
// `verify.py mysql` checks what reached Tempo, Loki and Prometheus.
//
// Environment: MYSQL_HOST, MYSQL_PORT, MYSQL_DATABASE, MYSQL_USER,
// MYSQL_PASSWORD_FILE (read once, never printed), PROBE_VARIANT (table name
// suffix) and the standard OTEL_* variables. Exit 0 when every statement had the
// expected outcome and the telemetry flush succeeded, 1 otherwise.
using System.Diagnostics;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using MySqlConnector;
using StaffOps.OtelHelper;
using StaffOps.OtelHelper.Sql;

// Span names and attribute that verify.py mysql looks for (testing/k8s/mysqlprobe.py).
const string RootSpan = "mysql.probe";
const string StepSpan = "mysql.probe.step";
const string StepKey = "probe.step";
const string Scope = "mysql-probe";

string Env(string name, string fallback) =>
    Environment.GetEnvironmentVariable(name) is { Length: > 0 } v ? v : fallback;

MySqlConnectionStringBuilder csb;
string table;
try
{
    var variant = Env("PROBE_VARIANT", "dotnet");
    if (!Regex.IsMatch(variant, "^[a-z0-9-]{1,32}$"))
    {
        throw new ArgumentException("PROBE_VARIANT must be 1-32 characters of [a-z0-9-]");
    }

    var passwordFile = Env("MYSQL_PASSWORD_FILE", "");
    if (passwordFile.Length == 0)
    {
        throw new ArgumentException("MYSQL_PASSWORD_FILE is not set");
    }

    csb = new MySqlConnectionStringBuilder
    {
        Server = Env("MYSQL_HOST", "probe-mysql"),
        Port = uint.Parse(Env("MYSQL_PORT", "3307"), System.Globalization.CultureInfo.InvariantCulture),
        UserID = Env("MYSQL_USER", "probe"),
        Password = File.ReadAllText(passwordFile).TrimEnd('\r', '\n'),
        Database = Env("MYSQL_DATABASE", "probe"),
    };
    table = "probe_" + variant.Replace('-', '_');
    await WaitTcp(csb.Server, (int)csb.Port, TimeSpan.FromSeconds(120));
}
catch (Exception ex) when (ex is ArgumentException or FormatException or OverflowException or IOException or SocketException or OperationCanceledException or UnauthorizedAccessException)
{
    Console.Error.WriteLine($"mysqlprobe: configuration or server: {ex.GetType().Name}");
    return 1;
}

var builder = Host.CreateApplicationBuilder(args);
// The helper's exporter is the only log output.
builder.Logging.ClearProviders();
builder.Services.AddOtelHelper(o => o.AdditionalActivitySources.Add(Scope));
builder.Services.AddOtelHelperSql();

var failures = 0;
using (var host = builder.Build())
{
    await host.StartAsync();
    using var source = new ActivitySource(Scope);
    try
    {
        failures += await Probe(source, csb.ConnectionString, table);
    }
    catch (Exception ex) when (ex is MySqlException or InvalidOperationException or SocketException)
    {
        // Type only: no connection string, no driver text.
        Console.Error.WriteLine($"mysqlprobe: probe failed: {ex.GetType().Name}");
        failures++;
    }

    await host.StopAsync();
    if (!host.Services.ForceFlushOtelHelper(15_000))
    {
        Console.Error.WriteLine("mysqlprobe: telemetry flush incomplete");
        failures++;
    }
}

Console.Error.WriteLine(failures == 0 ? "mysqlprobe: done" : $"mysqlprobe: done with {failures} failure(s)");
return failures == 0 ? 0 : 1;

// The five statements under one root span; returns the number of unexpected outcomes.
static async Task<int> Probe(ActivitySource source, string connectionString, string table)
{
    var failures = 0;
    var id = (long)(BitConverter.ToUInt64(RandomNumberGenerator.GetBytes(8)) >> 2);
    var insert = $"INSERT INTO {table} (id, label) VALUES (@id, @label)";
    using var root = source.StartActivity(RootSpan, ActivityKind.Internal);
    await using var conn = new MySqlConnection(connectionString);
    await conn.OpenAsync();

    async Task Step(string name, Func<Task> body, int? want)
    {
        using var step = source.StartActivity(StepSpan, ActivityKind.Internal);
        step?.SetTag(StepKey, name);
        object? got = null;
        try
        {
            await body();
        }
        catch (MySqlException ex)
        {
            got = ex.Number;
        }
        catch (InvalidOperationException ex)
        {
            got = ex.GetType().Name;
        }

        if (!Equals(got, want))
        {
            Console.Error.WriteLine($"mysqlprobe: unexpected outcome step={name} want={want?.ToString() ?? "none"} got={got ?? "none"}");
            failures++;
        }
    }

    MySqlCommand Command(string sql, bool withLabel = false)
    {
        var cmd = new MySqlCommand(sql, conn);
        cmd.Parameters.AddWithValue("@id", id);
        if (withLabel)
        {
            cmd.Parameters.AddWithValue("@label", "probe");
        }

        return cmd;
    }

    await Step("create", async () =>
    {
        await using var cmd = new MySqlCommand(
            $"CREATE TABLE IF NOT EXISTS {table} (id BIGINT PRIMARY KEY, label VARCHAR(64) NOT NULL)", conn);
        await cmd.ExecuteNonQueryAsync();
    }, null);
    await Step("insert", async () =>
    {
        await using var cmd = Command(insert, withLabel: true);
        await cmd.ExecuteNonQueryAsync();
    }, null);
    await Step("select", async () =>
    {
        await using var cmd = Command($"SELECT label FROM {table} WHERE id = @id");
        if (await cmd.ExecuteScalarAsync() is not "probe")
        {
            throw new InvalidOperationException("select returned an unexpected value");
        }
    }, null);
    await Step("duplicate", async () =>
    {
        await using var cmd = Command(insert, withLabel: true);
        await cmd.ExecuteNonQueryAsync();
    }, 1062);
    await Step("syntax", async () =>
    {
        await using var cmd = Command($"SELECT label FROM {table} WHERE id = @id GROUP BY BY");
        await cmd.ExecuteScalarAsync();
    }, 1064);
    return failures;
}

// Waits for the server without the driver, so no connection span precedes the probe trace.
static async Task WaitTcp(string host, int port, TimeSpan limit)
{
    var deadline = DateTime.UtcNow + limit;
    while (true)
    {
        try
        {
            using var client = new TcpClient();
            using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(3));
            await client.ConnectAsync(host, port, cts.Token);
            return;
        }
        catch (Exception ex) when ((ex is SocketException or OperationCanceledException) && DateTime.UtcNow < deadline)
        {
            await Task.Delay(TimeSpan.FromSeconds(2));
        }
    }
}
