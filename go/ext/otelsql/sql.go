// Package otelsql provides OpenTelemetry instrumentation for database/sql.
//
// Usage:
//
//	db, closeDB, err := otelsql.Open("pgx", dsn)
//	if err != nil { ... }
//	defer closeDB() // not db.Close(): also unregisters the pool metrics
//	// All subsequent SQL operations produce spans and metrics, including the
//	// db.sql.* connection pool metrics.
//
// Spans and measurements carry db.system.name (semantic conventions v1.45.0)
// and, until 1.0, the legacy db.system key (v1.26.0 values) so existing
// dashboards keep working during the migration. OTEL_SEMCONV_STABILITY_OPT_IN
// containing "database" (and not "database/dup") emits only db.system.name.
//
// They also carry db.namespace (the database name; legacy db.name with the
// legacy keys), resolved by WithDBNamespace, the DSN or PGDATABASE (see
// Open), and a failed operation's span carries db.response.status_code and
// error.type: the PostgreSQL SQLSTATE or the MySQL server error number, or
// error.type=_OTHER without one (design D16).
//
// Spans and db.client.operation.duration points carry server.address and
// server.port: the endpoint configured by WithServerAddress, else read from
// the DSN (PostgreSQL URL or keyword form, go-sql-driver/mysql tcp and unix
// addresses) or PGHOST / PGPORT (see Open). The db.sql.* pool metrics do
// not carry them (specs/semconv-v1.45 B84).
//
// A statement has one span, which carries db.query.summary — the operations
// and tables of the text in order, as written, at most 255 characters, e.g.
// "INSERT orders" or "SELECT orders customers" — and is named by it (semantic
// conventions v1.45). Without a summary (an empty or unrecognized text) it is
// named after db.namespace (not for SQLite), else db.system.name.
// The text is never used for db.operation.name or db.collection.name. See
// design D16, task A57.
//
// Preparing a statement, opening a connection and fetching rows have a span
// only when they fail: a failed prepare is named like its statement, the
// others sql.connector.connect and sql.rows. Transactions have
// sql.conn.begin_tx, sql.tx.commit and sql.tx.rollback. When database/sql
// repeats a call on another connection (driver.ErrBadConn), each attempt has
// its own span and point (specs/semconv-v1.45 SV-D7, SV-D12).
//
// Each statement adds one point to db.client.operation.duration (scope
// StaffOps.OtelHelper.Sql) in the context of its span, so an exemplar opens
// the statement's span (task A43). The value is the span's duration.
//
// A failed operation's exception event keeps only exception.type; the
// error's text and a stack trace go to one ERROR log record in the span's
// context (same trace_id and span_id) through the helper's log channel: OTLP
// while a logs exporter is installed, the stdout JSON fallback otherwise
// (ADR-014, contract task A36). Logs can therefore carry the database's
// error text, which may quote a value from the statement or the data. The
// record also carries db.system.name and, when known, db.response.status_code
// and error.type; a cancellation (context.Canceled) gets no record.
//
// Without otelhelper.Setup (or after Shutdown) these records still go to the
// stdout JSON fallback at the default level (INFO, so ERROR passes): an
// application that uses this package without the helper's Setup sees one
// stdout line per failed operation.
//
// Dependencies: this module requires the helper's core module
// (github.com/staffops/otel-libs/go) for that log channel, so importing it
// also brings the core's dependency graph (the OTLP exporters, gRPC, the
// Prometheus exporter) into the build. An application of this package
// already uses the core in practice; the binary only links what is used.
package otelsql

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"

	"github.com/XSAM/otelsql"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	semconvlegacy "go.opentelemetry.io/otel/semconv/v1.26.0"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"

	// The core links the exception-record hook of internal/exclog (ADR-014).
	_ "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/internal/exclog"
)

// envSemconvOptIn is the standard semantic-convention migration switch.
const envSemconvOptIn = "OTEL_SEMCONV_STABILITY_OPT_IN"

// Option configures Open.
type Option func(*config)

type config struct {
	namespace string
	server    serverEndpoint
}

// WithDBNamespace sets db.namespace (and legacy db.name) on every span and
// measurement of the pool: the database name. It wins over the name parsed
// from the DSN and over PGDATABASE; an empty name is ignored. Pass it when
// the DSN carries no database name the helper can read — a key returned by
// pgx stdlib.RegisterConnConfig, a driver the helper does not parse — or for
// SQLite, which otherwise gets no db.namespace.
func WithDBNamespace(name string) Option {
	return func(c *config) {
		if name != "" {
			c.namespace = name
		}
	}
}

// Open wraps sql.Open with OpenTelemetry instrumentation (traces, metrics and
// db.sql.* pool metrics). The driver name is mapped to a semantic-convention
// database system (see systemAttributes).
//
// db.namespace is resolved in this order (design D16): WithDBNamespace; the
// database name parsed from dataSourceName (PostgreSQL URL or keyword form,
// go-sql-driver/mysql, SQL Server); for the drivers mapped to postgresql
// (pgx, pgx/v5, postgres, postgresql) the PGDATABASE environment variable;
// else none, and one line on stderr naming the driver (never the DSN).
// SQLite (sqlite, sqlite3) gets none from the DSN (a file path is not a
// namespace) and no line.
//
// server.address and server.port are resolved in this order: WithServerAddress;
// the host and port parsed from dataSourceName (PostgreSQL URL — ?host= and
// ?port= win — or keyword form host= / port=; go-sql-driver/mysql
// tcp(host[:port]) and unix(path)); for the postgresql drivers PGHOST and
// PGPORT, unless the DSN or PGSERVICE names a service; else none. A TCP endpoint without
// a port gets the driver's default (5432, 3306), as the Python, Node.js and
// .NET helpers record it; a PostgreSQL socket directory becomes the socket's
// path (<dir>/.s.PGSQL.<port>) and a MySQL unix address its path, both
// without server.port. A host list, a DSN the parse cannot read, another
// MySQL network and other drivers (SQL Server, SQLite) give neither
// attribute and no line. Userinfo, query parameters and the rest of the DSN
// never reach an attribute: a PostgreSQL URL whose password holds an
// unencoded '/', '?' or '#' (net/url would read part of it as the host and
// port) gives none, and a MySQL DSN is split at its last '@' as the driver
// splits it.
//
// A failed operation's span gets db.response.status_code and error.type set
// to the PostgreSQL SQLSTATE or the MySQL server error number, else
// error.type=_OTHER; the duration metric gets the same db.response.status_code
// and error.type (owner ruling R6, 2026-12-01).
// The duration metric has one point per statement, a failed prepare included
// (owner ruling R5), and no db.operation.name (R1).
// A driver that answers driver.ErrSkip makes database/sql prepare the
// statement and run it; that is not a failure. The skipped call has no point
// and, with driver "mysql", no span; with another driver its span stays, Unset.
//
// A panic of the driver in connect, prepare or a statement is a failure like
// an error there; the panic goes on with the same value. A panic while rows
// are read is not seen. A value that Scan cannot convert is not a failure of
// the database (scan.go).
//
// That span's exception event carries only exception.type (the D15 rule:
// the first ErrorType() method in the chain, else semconv.ErrorType); the
// error's text and a stack trace (taken where XSAM records the error, so it
// starts in github.com/XSAM/otelsql) go to one ERROR log record per recorded
// error, in the span's context, also when the span is not sampled. The
// record follows the helper's log level and exporter rules (NewSlogHandler).
//
// closeDB unregisters the pool-metrics callback and closes the pool; call it
// instead of db.Close, or every open/close cycle leaks a callback that keeps
// reporting a closed pool. If the pool metrics can't be registered the
// database is closed and the error returned: telemetry failures are never
// silently dropped.
func Open(driverName, dataSourceName string, opts ...Option) (db *sql.DB, closeDB func() error, err error) {
	var cfg config
	for _, o := range opts {
		if o != nil {
			o(&cfg)
		}
	}
	legacy := legacyKeysEnabled()
	kv := systemAttributes(driverName, legacy)
	system := systemName(driverName)
	ns := resolveNamespace(driverName, dataSourceName, cfg.namespace)
	if ns != "" {
		kv = append(kv, semconv.DBNamespace(ns))
		if legacy {
			kv = append(kv, attribute.String("db.name", ns))
		}
	}
	names := querySpanNames{system: system, fallback: querySpanName(map[string]string{"db.system.name": system, "db.namespace": ns})}
	// server.address / server.port on spans and duration points only: the
	// db.sql.* pool metrics keep their series (B84).
	opKV := append(slices.Clip(kv), resolveServer(driverName, dataSourceName, cfg.server).attributes()...)
	attrs := otelsql.WithAttributes(kv...)
	// The global providers as XSAM would read them, wrapped: a pool opened
	// before Setup still follows the helper's.
	mp := otel.GetMeterProvider()
	// XSAM's meter and the pool metrics under the helper's scope (SV-D11).
	withMeters := otelsql.WithMeterProvider(noDurationMeterProvider{mp: rescopedMeterProvider{mp}})
	db, err = openWrapped(driverName, dataSourceName, otelsql.WithAttributes(opKV...),
		otelsql.WithTracerProvider(dbTracerProvider{
			// RecordError → a type-only exception event + one correlated ERROR
			// record (ADR-014, A36).
			TracerProvider: exclog.TracerProvider(rescopedTracerProvider{otel.GetTracerProvider()},
				// The record names its database and error code (A36 review), sampled or not.
				exclog.WithRecordAttributes(semconv.DBSystemNameKey.String(system)),
				exclog.WithErrorAttributes(spanErrorAttributes)),
			system:   system,
			duration: newOperationDuration(mp, opKV),
		}),
		// Query spans: the semconv name and db.query.summary (design D16, A57).
		otelsql.WithSpanNameFormatter(func(ctx context.Context, method otelsql.Method, query string) string {
			return encodeSpanName(method, names.spanName(ctx, method, query))
		}),
		otelsql.WithAttributesGetter(names.attributes),
		withMeters,
	)
	if err != nil {
		return nil, nil, err
	}
	reg, err := otelsql.RegisterDBStatsMetrics(db, attrs, withMeters)
	if err != nil {
		_ = db.Close()
		return nil, nil, fmt.Errorf("otelsql: register db.sql pool metrics for driver %q: %w", driverName, err)
	}
	return db, func() error { return errors.Join(reg.Unregister(), db.Close()) }, nil
}

// openWrapped is otelsql.Open with the span and error options of the driver,
// except that a driver without driver.DriverContext (modernc.org/sqlite,
// lib/pq) gets a connector too: XSAM reports a failed connection only for a
// connector.
func openWrapped(driverName, dataSourceName string, opts ...otelsql.Option) (*sql.DB, error) {
	// As XSAM does: sql.Open is the only way to the registered driver.
	plain, err := sql.Open(driverName, dataSourceName)
	if err != nil {
		return nil, err
	}
	d := plain.Driver()
	if err := plain.Close(); err != nil {
		return nil, err
	}
	var connector driver.Connector = dsnConnector{driver: d, dsn: dataSourceName}
	if dc, ok := d.(driver.DriverContext); ok {
		if connector, err = dc.OpenConnector(dataSourceName); err != nil {
			return nil, err
		}
	}
	opts = append(opts,
		// The errors of prepare, rows and connect are recorded nowhere else, so
		// their spans are not omitted here: the span layer drops the successful
		// ones. database/sql acts on a ResetSession error itself (it takes
		// another connection) and never returns it.
		otelsql.WithSpanOptions(otelsql.SpanOptions{OmitConnResetSession: true, RecordError: recordsError}),
		otelsql.WithSpanErrorAttributesGetter(errorGetter(d)))
	return otelsql.OpenDB(connector, opts...), nil
}

// dsnConnector opens connections as database/sql does for a driver without
// driver.DriverContext.
type dsnConnector struct {
	driver driver.Driver
	dsn    string
}

func (c dsnConnector) Connect(context.Context) (driver.Conn, error) { return c.driver.Open(c.dsn) }
func (c dsnConnector) Driver() driver.Driver                        { return c.driver }

// querySpanNames names the query spans of one pool (design D16, amendment
// of 2026-12-01, task A57): the spans of the methods that have a query text
// get db.query.summary (querySummary) and that summary as their name, else
// the pool's fallback name (querySpanName: db.namespace, else
// db.system.name). The other spans (connect, begin_tx, commit, rollback,
// rows) keep XSAM's method names.
type querySpanNames struct {
	system   string
	fallback string
}

func isQueryMethod(m otelsql.Method) bool {
	switch m {
	case otelsql.MethodConnExec, otelsql.MethodConnQuery, otelsql.MethodStmtExec, otelsql.MethodStmtQuery,
		otelsql.MethodConnPrepare:
		return true
	}
	return false
}

// spanName is the span name of a method. XSAM calls its formatter for every
// span, sampled or not; the summary cache (summaries) keeps a repeated text to
// one parse.
func (q querySpanNames) spanName(_ context.Context, method otelsql.Method, query string) string {
	if !isQueryMethod(method) {
		return string(method)
	}
	if summary := summaries.get(query, q.system); summary != "" {
		return summary
	}
	return q.fallback
}

// attributes is the XSAM span attributes getter: db.query.summary on a query
// span that has one.
func (q querySpanNames) attributes(_ context.Context, method otelsql.Method, query string, _ []driver.NamedValue) []attribute.KeyValue {
	if !isQueryMethod(method) {
		return nil
	}
	if summary := summaries.get(query, q.system); summary != "" {
		return []attribute.KeyValue{semconv.DBQuerySummary(summary)}
	}
	return nil
}

// spanErrorAttributes are the D16 error attributes of err, for the span, its
// record and its point: the accepted code as db.response.status_code and
// error.type, else error.type=_OTHER. An error whose own methods panic counts
// as one without a code.
func spanErrorAttributes(err error) (attrs []attribute.KeyValue) {
	defer func() {
		if p := recover(); p != nil {
			attrs = []attribute.KeyValue{semconv.ErrorTypeOther}
			warnContained("error-attributes", p,
				"otelsql: the code of a failed database call could not be read (a panic in the error's methods or the helper): error.type is _OTHER")
		}
	}()
	if code, ok := responseStatusCode(err); ok {
		return []attribute.KeyValue{semconv.DBResponseStatusCode(code), semconv.ErrorTypeKey.String(code)}
	}
	return []attribute.KeyValue{semconv.ErrorTypeOther}
}

// trimChars is the contract trim set (design D1 "Trimmed character set"): not
// Unicode whitespace, which strings.TrimSpace would also remove (U+00A0).
const trimChars = " \t\n\r\v\f"

// asciiLower lowercases A-Z only (design D1 "ASCII case folding"):
// strings.ToLower maps non-ASCII letters too (U+0130 to i).
func asciiLower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'A' <= c && c <= 'Z' {
			b[i] = c + ('a' - 'A')
		}
	}
	return string(b)
}

// legacyKeysEnabled reports whether the legacy db.system key is emitted:
// yes unless OTEL_SEMCONV_STABILITY_OPT_IN contains "database" without
// "database/dup" (the semantic-convention migration contract). Tokens are
// trimmed with the contract set and ASCII-folded (A25, as Python and Node).
func legacyKeysEnabled() bool {
	var stable, dup bool
	for _, v := range strings.Split(os.Getenv(envSemconvOptIn), ",") {
		switch asciiLower(strings.Trim(v, trimChars)) {
		case "database":
			stable = true
		case "database/dup":
			dup = true
		}
	}
	return dup || !stable
}

// systemMySQL is the db.system.name of driver "mysql" (go-sql-driver/mysql).
var systemMySQL = semconv.DBSystemNameMySQL.Value.AsString()

// systemName is the db.system.name value systemAttributes uses for driverName.
func systemName(driverName string) string {
	return systemAttributes(driverName, false)[0].Value.AsString()
}

// systemAttributes maps a database/sql driver name to db.system.name and, when
// legacy is true, the legacy db.system attribute. Unknown drivers report
// other_sql.
func systemAttributes(driverName string, legacy bool) []attribute.KeyValue {
	var name, old attribute.KeyValue
	switch strings.ToLower(driverName) {
	case "pgx", "pgx/v5", "postgres", "postgresql":
		name, old = semconv.DBSystemNamePostgreSQL, semconvlegacy.DBSystemPostgreSQL
	case "sqlite", "sqlite3":
		name, old = semconv.DBSystemNameSQLite, semconvlegacy.DBSystemSqlite
	case "mysql":
		name, old = semconv.DBSystemNameMySQL, semconvlegacy.DBSystemMySQL
	case "sqlserver", "mssql":
		// Legacy db.system used "mssql" for SQL Server (semconv ≤ v1.26).
		name, old = semconv.DBSystemNameMicrosoftSQLServer, semconvlegacy.DBSystemMSSQL
	default:
		name, old = semconv.DBSystemNameOtherSQL, semconvlegacy.DBSystemOtherSQL
	}
	if legacy {
		return []attribute.KeyValue{name, old}
	}
	return []attribute.KeyValue{name}
}
