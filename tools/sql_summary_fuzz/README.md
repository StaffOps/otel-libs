# SQL query summary differential run (contract task A57)

Rule QS — the helper's `db.query.summary` and the SQL query span name
(contract design D16, "Amendment 2026-12-01 — SQL query span names") — is
implemented four times:

| Language | File |
|---|---|
| Go | `go/ext/otelsql/summary.go` |
| Python | `python/staffops_otel_helper/_sql_summary.py` |
| Node.js | `nodejs/packages/otel-helper-sql/src/internal/summary.ts` |
| .NET | `dotnet/StaffOps.OtelHelper/Tracing/DbQuerySummary.cs` |

The guard every suite runs is the vector file
[`parity/sql-query-summary.json`](../../parity/sql-query-summary.json). This
directory adds a differential run: one seeded corpus (the vectors, random SQL
fragments over every dialect, the 255-character and 65 536-character limits
with BMP and astral characters) through all four implementations, every
output compared.

```sh
tools/sql_summary_fuzz/run.sh                     # new work dir, 60 000 random inputs, seed 5703
tools/sql_summary_fuzz/run.sh /tmp/a57 20000 42   # work dir, count, seed
```

Docker only, one container at a time (`--cpus 2 --memory 4g`): Python
(`gen.py`, then the Python runner), Go, Node.js (type stripping), .NET, then
`cmp.py`, which exits 1 and prints up to 20 inputs when any output differs.
Run it after changing rule QS in any language; a difference found here
becomes a vector in `parity/sql-query-summary.json` (never only a fix).
`corpus-small.json` is a 500-input sample of the generator (seed 5703) for a
quick look at the inputs; the runners read the corpus `gen.py` writes.
