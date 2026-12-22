#!/usr/bin/env bash
# Differential run of rule QS (contract task A57): the same seeded corpus through
# the Go, Python, Node.js and .NET implementations, compared by cmp.py.
#
#   tools/sql_summary_fuzz/run.sh [work-dir] [count] [seed]
#
# Docker only, one container at a time (--cpus 2 --memory 4g). The work
# directory (default: a new mktemp -d) receives staged copies of the four
# implementations, corpus.json and out.<lang>.json; the repository is mounted
# read-only. Nothing is pruned or removed except the containers it runs (--rm).
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
here="$root/tools/sql_summary_fuzz"
work="${1:-$(mktemp -d)}"
count="${2:-60000}"
seed="${3:-5703}"
limits=(--cpus 2 --memory 4g)
mkdir -p "$work/go" "$work/py" "$work/node" "$work/net"

# Stage: each runner beside a copy of its language's implementation.
sed 's/^package otelsql/package main/' "$root/go/ext/otelsql/summary.go" > "$work/go/summary.go"
cp "$here/runners/go/main.go" "$here/runners/go/go.mod" "$work/go/"
cp "$root/python/staffops_otel_helper/_sql_summary.py" "$here/runners/py/run.py" "$work/py/"
# Node type stripping cannot erase a constructor parameter property.
sed 's/constructor(readonly toks: readonly Token\[\]) {}/readonly toks: readonly Token[]; constructor(toks: readonly Token[]) { this.toks = toks; }/' \
  "$root/nodejs/packages/otel-helper-sql/src/internal/summary.ts" > "$work/node/summary.ts"
cp "$here/runners/node/run.ts" "$work/node/"
sed 's/internal static class DbQuerySummary/public static class DbQuerySummary/' \
  "$root/dotnet/StaffOps.OtelHelper/Tracing/DbQuerySummary.cs" > "$work/net/DbQuerySummary.cs"
cp "$here/runners/net/Program.cs" "$here/runners/net/net.csproj" "$work/net/"
cp "$here/gen.py" "$here/cmp.py" "$root/parity/sql-query-summary.json" "$work/"

docker run --rm "${limits[@]}" -v "$work:/w" -w /w python:3.13-slim \
  sh -c "python gen.py --vectors /w/sql-query-summary.json --out /w/corpus.json --count $count --seed $seed && python py/run.py"
docker run --rm "${limits[@]}" -v "$work:/w" -w /w/go golang:1.26 go run .
docker run --rm "${limits[@]}" -v "$work:/w" -w /w/node node:24-slim node run.ts
docker run --rm "${limits[@]}" -v "$work:/w" -w /tmp mcr.microsoft.com/dotnet/sdk:10.0@sha256:fe0fd4e93bd2fbb47c883b7a6369e5c8d3db8bf01cdc5981f6ee35fbdf3ff4fb \
  sh -c 'cp -r /w/net /tmp/n && cd /tmp/n && dotnet run -c Release'
docker run --rm "${limits[@]}" -v "$work:/w" -w /w python:3.13-slim python cmp.py /w
