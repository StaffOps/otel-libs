// Package mysqltest tests ext/otelsql against real databases: MySQL
// (go-sql-driver/mysql), PostgreSQL (pgx) and SQLite. It has no library code
// and is never released. cmd/mysqlprobe is the Go MySQL probe of the k8s01
// check (specs/semconv-v1.45 SM11, testing/k8s/mysql/): a test tool, built
// into a test image only.
//
// It is a module of its own so that the drivers stay out of
// ext/otelsql/go.mod: a requirement there, even one only tests use, would
// raise the driver version of every application that uses the package, and
// go-sql-driver/mysql (MPL-2.0) is approved for tests only
// (specs/semconv-v1.45 SV-D7 item 5, Q11).
//
// The databases come from SQL_TEST_MYSQL and SQL_TEST_POSTGRES (URLs, as for
// the other languages). A missing one skips its tests, or fails them with
// SQL_TEST_REQUIRE=1.
package mysqltest
