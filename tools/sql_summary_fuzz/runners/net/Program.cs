using System.Text.Json;
using StaffOps.OtelHelper.Tracing;

var cases = JsonDocument.Parse(File.ReadAllText("/w/corpus.json")).RootElement.EnumerateArray()
    .Select(c => DbQuerySummary.Summarize(c.GetProperty("q").GetString(), c.GetProperty("s").GetString()))
    .ToList();
File.WriteAllText("/w/out.net.json", JsonSerializer.Serialize(cases));
