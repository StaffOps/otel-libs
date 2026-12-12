package otelsql

import (
	"database/sql/driver"
	"reflect"
	"runtime"
	"strings"

	"go.opentelemetry.io/otel/attribute"
)

// A value that Scan cannot convert is not a database failure (owner ruling of
// 2026-12-08). Up to Go 1.26 database/sql converts and XSAM sees nothing. On Go
// 1.27 a driver may convert (driver.RowsColumnScanner), and XSAM records the
// errors of its ScanColumn on the sql.rows span like those of NextRow.
//
// One difference stays: a value the driver itself cannot decode (a malformed
// date from the server) fails the fetch up to Go 1.26, and is reported; on 1.27
// these drivers decode it in ScanColumn, and it is ignored.
//
// The error itself does not tell the two apart: a conversion can fail with any
// error, also one of the application's sql.Scanner. The method that returned it
// does, for a driver that reads the whole row in NextRow and only converts
// bytes in memory in ScanColumn.

// convertsInMemory lists the packages of the drivers read to work that way: pgx
// v5.13.0 (stdlib/sql_go1.27.go) and go-sql-driver/mysql v1.11.0
// (rows_column_scanner.go). The errors of any other driver's ScanColumn are
// recorded, because one of them may be a lost connection.
var convertsInMemory = map[string]bool{
	"github.com/jackc/pgx/v5/stdlib": true,
	"github.com/go-sql-driver/mysql": true,
}

// errorGetter is XSAM's span error getter for the pools of driver d: errorNotice
// without the conversion errors. XSAM then records an ignored error on the
// pending sql.rows span, which drops it: only a notice starts that span, and
// database/sql does not scan after a failed fetch.
func errorGetter(d driver.Driver) func(error) []attribute.KeyValue {
	t := reflect.TypeOf(d)
	if t != nil && t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	if t == nil || !convertsInMemory[t.PkgPath()] {
		return errorNotice
	}
	return func(err error) []attribute.KeyValue {
		if reportedByScanColumn() {
			return nil
		}
		return errorNotice(err)
	}
}

// reportedByScanColumn reports whether XSAM's recordSpanError, which is on the
// stack, was called by its ScanColumn. Only that caller counts: a Scanner may
// run a query of its own, whose failure has an outer ScanColumn further down.
// With other names (a new XSAM, an obfuscated binary) the error is recorded.
func reportedByScanColumn() bool {
	const xsam = "github.com/XSAM/otelsql."
	var pcs [8]uintptr
	frames := runtime.CallersFrames(pcs[:runtime.Callers(2, pcs[:])])
	for {
		f, more := frames.Next()
		if f.Function == xsam+"recordSpanError" && more {
			caller, _ := frames.Next()
			return strings.HasPrefix(caller.Function, xsam) && strings.HasSuffix(caller.Function, ".ScanColumn")
		}
		if !more {
			return false
		}
	}
}
