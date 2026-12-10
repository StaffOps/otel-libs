// Command mysqlprobe is the Go MySQL probe of specs/semconv-v1.45 SM11 (design
// SV-D9): one run of five statements against a real MySQL through
// ext/otelsql and go-sql-driver/mysql, exported through the helper. It runs as
// a Kubernetes Job (testing/k8s/mysql/probe.sh) and `verify.py mysql` checks
// what reached Tempo, Loki and Prometheus.
//
// The DSN has no interpolateParams, so a statement with arguments takes the
// driver.ErrSkip path (database/sql prepares it and runs the prepared
// statement); the syntax-error statement fails in that PREPARE (1064).
//
// Environment: MYSQL_HOST, MYSQL_PORT, MYSQL_DATABASE, MYSQL_USER,
// MYSQL_PASSWORD_FILE (read once, never printed), PROBE_VARIANT (table name
// suffix, default "go"), and the standard OTEL_* variables.
//
// Exit 0 when every statement had the expected outcome and the telemetry
// flush succeeded, 1 otherwise.
package main

import (
	"context"
	"crypto/rand"
	"database/sql"
	"encoding/binary"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/go-sql-driver/mysql"
	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/ext/otelsql"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"
)

// The span names and attribute verify.py mysql looks for (testing/k8s/mysqlprobe.py).
const (
	rootSpan  = "mysql.probe"
	stepSpan  = "mysql.probe.step"
	stepKey   = "probe.step"
	scopeName = "mysql-probe"
)

var variantRE = regexp.MustCompile(`^[a-z0-9-]{1,32}$`)

func main() {
	os.Exit(run())
}

func run() int {
	logger := slog.New(slog.NewTextHandler(os.Stderr, nil))
	cfg, table, err := config()
	if err != nil {
		logger.Error("mysqlprobe: configuration", "error", err.Error())
		return 1
	}
	if err := waitTCP(cfg.Addr, 120*time.Second); err != nil {
		logger.Error("mysqlprobe: server not reachable", "error", err.Error())
		return 1
	}

	ctx := context.Background()
	shutdown, err := otelhelper.Setup(ctx)
	if err != nil {
		logger.Error("mysqlprobe: otel setup", "error", err.Error())
		return 1
	}
	failures := probe(ctx, cfg, table, logger)

	flushCtx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	if err := shutdown(flushCtx); err != nil {
		logger.Error("mysqlprobe: otel shutdown", "error", err.Error())
		failures++
	}
	if failures > 0 {
		logger.Error("mysqlprobe: done with failures", "failures", failures)
		return 1
	}
	logger.Info("mysqlprobe: done", "table", table)
	return 0
}

// config builds the driver configuration from the environment. The password
// stays in memory: it is never logged and the DSN is never printed.
func config() (*mysql.Config, string, error) {
	variant := envOr("PROBE_VARIANT", "go")
	if !variantRE.MatchString(variant) {
		return nil, "", fmt.Errorf("PROBE_VARIANT must match %s", variantRE)
	}
	path := os.Getenv("MYSQL_PASSWORD_FILE")
	if path == "" {
		return nil, "", errors.New("MYSQL_PASSWORD_FILE is not set")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, "", fmt.Errorf("read MYSQL_PASSWORD_FILE: %w", errors.Unwrap(err))
	}
	cfg := mysql.NewConfig()
	cfg.User = envOr("MYSQL_USER", "probe")
	cfg.Passwd = strings.TrimRight(string(raw), "\r\n")
	cfg.Net = "tcp"
	cfg.Addr = net.JoinHostPort(envOr("MYSQL_HOST", "probe-mysql"), envOr("MYSQL_PORT", "3307"))
	cfg.DBName = envOr("MYSQL_DATABASE", "probe")
	// No InterpolateParams: the ErrSkip path (SV9).
	cfg.InterpolateParams = false
	return cfg, "probe_" + strings.ReplaceAll(variant, "-", "_"), nil
}

func envOr(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

// waitTCP waits until the server accepts a TCP connection, without the driver,
// so no connection span is produced before the probe's own trace.
func waitTCP(addr string, limit time.Duration) error {
	deadline := time.Now().Add(limit)
	for {
		conn, err := net.DialTimeout("tcp", addr, 3*time.Second)
		if err == nil {
			return conn.Close()
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("tcp %s: %w", addr, err)
		}
		time.Sleep(2 * time.Second)
	}
}

// probe runs the five statements under one root span, one step span each, and
// returns how many had an unexpected outcome.
func probe(ctx context.Context, cfg *mysql.Config, table string, logger *slog.Logger) int {
	tracer := otelhelper.GetTracer(scopeName)
	ctx, root := tracer.Start(ctx, rootSpan, trace.WithSpanKind(trace.SpanKindInternal))
	defer root.End()

	db, closeDB, err := otelsql.Open("mysql", cfg.FormatDSN(), otelsql.WithDBNamespace(cfg.DBName))
	if err != nil {
		logger.Error("mysqlprobe: open", "error_type", fmt.Sprintf("%T", err))
		return 1
	}
	defer func() { _ = closeDB() }()
	db.SetMaxOpenConns(1)

	id := randomID()
	insert := "INSERT INTO " + table + " (id, label) VALUES (?, ?)"
	failures := 0
	step := func(name string, fn func(context.Context) error, wantCode uint16) {
		sctx, span := tracer.Start(ctx, stepSpan, trace.WithAttributes(attribute.String(stepKey, name)))
		defer span.End()
		err := fn(sctx)
		var my *mysql.MySQLError
		switch {
		case wantCode == 0 && err == nil:
		case wantCode != 0 && errors.As(err, &my) && my.Number == wantCode:
		default:
			got := "none"
			if errors.As(err, &my) {
				got = fmt.Sprint(my.Number)
			} else if err != nil {
				got = fmt.Sprintf("%T", err)
			}
			logger.Error("mysqlprobe: unexpected outcome", "step", name, "want", wantCode, "got", got)
			failures++
		}
	}

	step("create", func(c context.Context) error {
		_, err := db.ExecContext(c, "CREATE TABLE IF NOT EXISTS "+table+
			" (id BIGINT PRIMARY KEY, label VARCHAR(64) NOT NULL)")
		return err
	}, 0)
	step("insert", func(c context.Context) error {
		_, err := db.ExecContext(c, insert, id, "probe")
		return err
	}, 0)
	step("select", func(c context.Context) error {
		var label string
		if err := db.QueryRowContext(c, "SELECT label FROM "+table+" WHERE id = ?", id).Scan(&label); err != nil {
			return err
		}
		if label != "probe" {
			return fmt.Errorf("select returned an unexpected label")
		}
		return nil
	}, 0)
	step("duplicate", func(c context.Context) error {
		_, err := db.ExecContext(c, insert, id, "probe")
		return err
	}, 1062)
	step("syntax", func(c context.Context) error {
		rows, err := db.QueryContext(c, "SELECT label FROM "+table+" WHERE id = ? GROUP BY BY", id)
		if err == nil {
			_ = rows.Close()
		}
		return err
	}, 1064)
	return failures
}

// randomID is a positive 62-bit key, new for every run, so a rerun against the
// same table inserts a fresh row and the duplicate step still hits 1062.
func randomID() int64 {
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		return time.Now().UnixNano() >> 2
	}
	return int64(binary.BigEndian.Uint64(b[:]) >> 2)
}
