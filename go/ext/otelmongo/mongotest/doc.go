// Package mongotest holds the Go MongoDB probe of the k8s01 check
// (specs/mongodb-instrumentation MT7, design MG-D8; testing/k8s/mongo/):
// cmd/mongoprobe drives ext/otelmongo against a real replica set and exports
// through the helper. It has no library code and is never released: a test
// tool, built into a test image only.
//
// It is a module of its own so that the probe stays out of ext/otelmongo's
// released module, its coverage gate and its govulncheck scope. Its go.mod
// lists the same requirements as ext/otelmongo (go.sum is a copy of that
// module's), with replace directives to the branch's core and ext/otelmongo.
package mongotest
