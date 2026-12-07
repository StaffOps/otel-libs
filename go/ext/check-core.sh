#!/bin/sh
# Tests one ext module against the core version its go.mod requires, without the
# branch's `replace`: what a consumer of the module gets. A core that is too old
# fails here (a missing internal package does not build; a core that does not
# redact url.query fails TestRequiredCoreRedactsServerQuery; a module other
# than otelsql needs its own copy of that test).
#
# Run it BEFORE pushing a go/ext/<module>/v* tag: the Go module proxy serves and
# keeps a tag as soon as it is pushed, so a CI run on the tag is too late.
#
#   docker run --rm -v "$PWD:/src:ro" -w /src golang:1.26 sh go/ext/check-core.sh otelsql
set -eu
module=${1:?usage: check-core.sh <ext module directory, e.g. otelsql>}
core=github.com/staffops/otel-libs/go
cd "$(dirname "$0")/$module"
if ! grep -q "$core v" go.mod; then
  echo "check-core: ext/$module does not require the core: nothing to check"
  exit 0
fi
tmp=$(mktemp -d)
cp go.mod go.sum "$tmp/"
go mod edit -dropreplace="$core" "$tmp/go.mod"
export GOWORK=off GOFLAGS="${GOFLAGS:-} -mod=mod -buildvcs=false"
# -mod=mod may raise the core to a newer version that has a missing package, and
# -dropreplace keeps a replace that names a version: either would test another
# core than the one a consumer gets, so compare before and after the tests.
want=$(awk -v m="$core" '{for (i = 1; i < NF; i++) if ($i == m && $(i + 1) ~ /^v/) {print $(i + 1); exit}}' go.mod)
same_core() {
  got=$(go list -modfile="$tmp/go.mod" -m -f '{{.Version}}{{with .Replace}} => {{.Path}}{{end}}' "$core")
  [ "$got" = "$want" ] || { echo "check-core: tested core $got, go.mod requires $want" >&2; exit 1; }
}
same_core
go list -modfile="$tmp/go.mod" -m "$core" go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp
go vet -modfile="$tmp/go.mod" ./...
go test -modfile="$tmp/go.mod" -count=1 ./...
same_core
echo "check-core: ext/$module works with its required core"
