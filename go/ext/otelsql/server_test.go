package otelsql

import (
	"context"
	"strconv"
	"strings"
	"testing"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
)

// B84 (SM10 follow-up, owner ruling 2026-12-10): server.address and
// server.port from the configured endpoint, on spans and duration points.
func TestResolveServer(t *testing.T) {
	tests := []struct {
		name, driver, dsn string
		env               map[string]string
		want              serverEndpoint
	}{
		{"pg url", "pgx", "postgres://u:secret@db.example.com:15432/orders?sslmode=disable", nil, serverEndpoint{"db.example.com", 15432}},
		{"pg url default port", "postgres", "postgresql://u:secret@db.example.com/orders", nil, serverEndpoint{"db.example.com", 5432}},
		{"pg url ipv6", "pgx/v5", "postgres://u@[::1]:5433/orders", nil, serverEndpoint{"::1", 5433}},
		{"pg url query host wins", "pgx", "postgres://u:p@ignored:1/orders?host=db.example.com&port=6543", nil, serverEndpoint{"db.example.com", 6543}},
		{"pg url socket query", "pgx", "postgres:///orders?host=/var/run/postgresql", nil, serverEndpoint{"/var/run/postgresql/.s.PGSQL.5432", 0}},
		{"pg url encoded socket", "pgx", "postgres://u:p@%2Fvar%2Frun%2Fpostgresql/orders", nil, serverEndpoint{"/var/run/postgresql/.s.PGSQL.5432", 0}},
		{"pg url encoded socket port", "pgx", "postgres://%2Ftmp:5433/orders", nil, serverEndpoint{"/tmp/.s.PGSQL.5433", 0}},
		{"pg url encoded socket query wins", "pgx", "postgres://%2Ftmp/orders?sslmode=disable&port=5433#frag", nil, serverEndpoint{"/tmp/.s.PGSQL.5433", 0}},
		{"pg url encoded socket query host", "pgx", "postgres://%2Ftmp/orders?host=db.example.com", nil, serverEndpoint{"db.example.com", 5432}},
		{"pg url encoded socket service", "pgx", "postgres://%2Ftmp/orders?service=prod", map[string]string{envPGPort: "7000"}, serverEndpoint{"/tmp/.s.PGSQL.5432", 0}},
		{"pg url bad escape", "pgx", "postgres://%2F%zz/orders", nil, serverEndpoint{}},
		{"pg url not a socket", "pgx", "postgres://u:p@[::1/orders", nil, serverEndpoint{}},
		{"pg url port only", "pgx", "postgres://:5432/orders", nil, serverEndpoint{}},
		{"pg url host list", "pgx", "postgres://u:p@h1:5432,h2:5432/orders", nil, serverEndpoint{}},
		{"pg url no host uses PGHOST", "pgx", "postgres:///orders", map[string]string{envPGHost: "db.example.com", envPGPort: "7000"}, serverEndpoint{"db.example.com", 7000}},
		{"pg url no host", "pgx", "postgres:///orders", nil, serverEndpoint{}},
		{"pg keywords", "postgres", "host=db.example.com port=6432 user=u password='a b' dbname=orders", nil, serverEndpoint{"db.example.com", 6432}},
		{"pg keywords default port", "pgx", "host=db.example.com dbname=orders", nil, serverEndpoint{"db.example.com", 5432}},
		// pgx v5.13 does not read hostaddr= (review L2).
		{"pg keywords hostaddr ignored", "pgx", "hostaddr=10.1.2.80 dbname=orders", nil, serverEndpoint{}},
		{"pg keywords socket dir", "pgx", "host=/var/run/postgresql/ port=5433", nil, serverEndpoint{"/var/run/postgresql/.s.PGSQL.5433", 0}},
		// The directory cleaned as pgx joins it (review L1).
		{"pg keywords socket dir doubled slash", "pgx", "host=/tmp// port=5433", nil, serverEndpoint{"/tmp/.s.PGSQL.5433", 0}},
		{"pg keywords socket dir dot", "pgx", "host=/var/run/./pg", nil, serverEndpoint{"/var/run/pg/.s.PGSQL.5432", 0}},
		// PGSERVICE is a service like service= (review L3).
		{"pg PGSERVICE skips PGHOST", "pgx", "dbname=orders", map[string]string{envPGService: "prod", envPGHost: "db.example.com"}, serverEndpoint{}},
		{"pg PGSERVICE keeps the DSN host", "pgx", "host=db.example.com", map[string]string{envPGService: "prod", envPGPort: "7000"}, serverEndpoint{"db.example.com", 5432}},
		{"pg keywords host list", "pgx", "host=h1,h2 dbname=orders", nil, serverEndpoint{}},
		{"pg keywords bad port", "pgx", "host=db.example.com port=abc", nil, serverEndpoint{}},
		{"pg keywords port out of range", "pgx", "host=db.example.com port=70000", nil, serverEndpoint{}},
		{"pg PGHOST fallback", "pgx", "dbname=orders", map[string]string{envPGHost: "db.example.com"}, serverEndpoint{"db.example.com", 5432}},
		{"pg PGHOST list", "pgx", "dbname=orders", map[string]string{envPGHost: "h1,h2"}, serverEndpoint{}},
		{"pg service skips PGHOST", "pgx", "service=prod dbname=orders", map[string]string{envPGHost: "db.example.com"}, serverEndpoint{}},
		{"pg registered config key", "pgx", "registeredConnConfig0", map[string]string{envPGHost: "db.example.com"}, serverEndpoint{}},
		{"pg malformed", "pgx", "host='unterminated", nil, serverEndpoint{}},
		{"mysql tcp", "mysql", "u:secret@tcp(db.example.com:3307)/orders?parseTime=true", nil, serverEndpoint{"db.example.com", 3307}},
		{"mysql tcp default port", "mysql", "u:secret@tcp(db.example.com)/orders", nil, serverEndpoint{"db.example.com", 3306}},
		{"mysql tcp ipv6", "mysql", "u@tcp([::1]:3306)/orders", nil, serverEndpoint{"::1", 3306}},
		{"mysql tcp ipv6 no port", "mysql", "u@tcp([::1])/orders", nil, serverEndpoint{"::1", 3306}},
		{"mysql unix", "mysql", "u:p@unix(/var/run/mysqld/mysqld.sock)/orders", nil, serverEndpoint{"/var/run/mysqld/mysqld.sock", 0}},
		{"mysql password with @ / ( )", "mysql", "u:p@s(s)/w@tcp(db.example.com:3306)/orders", nil, serverEndpoint{"db.example.com", 3306}},
		{"mysql no address", "mysql", "u:p@/orders", nil, serverEndpoint{}},
		{"mysql default network", "mysql", "/orders", nil, serverEndpoint{}},
		{"mysql custom network", "mysql", "u:p@cloudsql(project:region:instance)/orders", nil, serverEndpoint{}},
		{"mysql password only", "mysql", "u:a(b)/c", nil, serverEndpoint{}},
		{"sqlite", "sqlite", "file:/var/lib/app.db", nil, serverEndpoint{}},
		{"sql server not parsed", "sqlserver", "sqlserver://u:p@db.example.com:1433?database=orders", nil, serverEndpoint{}},
		{"unknown driver", "oracle", "oracle://u:p@db.example.com/orders", nil, serverEndpoint{}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Setenv(envPGHost, "")
			t.Setenv(envPGPort, "")
			t.Setenv(envPGService, "")
			for k, v := range tt.env {
				t.Setenv(k, v)
			}
			if got := resolveServer(tt.driver, tt.dsn, serverEndpoint{}); got != tt.want {
				t.Errorf("resolveServer(%q, %q) = %+v, want %+v", tt.driver, tt.dsn, got, tt.want)
			}
		})
	}
}

// The option wins over the DSN and PGHOST; an empty host is ignored and a
// port outside 1–65535 is not recorded.
func TestWithServerAddressPrecedence(t *testing.T) {
	t.Setenv(envPGHost, "env.example.com")
	t.Setenv(envPGPort, "")
	t.Setenv(envPGService, "")
	var cfg config
	WithServerAddress("opt.example.com", 6000)(&cfg)
	if got := resolveServer("pgx", "host=dsn.example.com", cfg.server); got != (serverEndpoint{"opt.example.com", 6000}) {
		t.Errorf("option: got %+v", got)
	}
	cfg = config{}
	WithServerAddress("", 6000)(&cfg)
	if got := resolveServer("pgx", "host=dsn.example.com", cfg.server); got != (serverEndpoint{"dsn.example.com", 5432}) {
		t.Errorf("empty option: got %+v, want the DSN's endpoint", got)
	}
	cfg = config{}
	WithServerAddress("opt.example.com", 0)(&cfg)
	if got := cfg.server.attributes(); len(got) != 1 || got[0].Key != "server.address" {
		t.Errorf("port 0: attributes = %v, want server.address only", got)
	}
	WithServerAddress("opt.example.com", 65536)(&cfg)
	if cfg.server.port != 0 {
		t.Errorf("port 65536 recorded: %d", cfg.server.port)
	}
}

// No part of the DSN other than host and port reaches the endpoint.
func TestResolveServerNeverLeaksSecrets(t *testing.T) {
	t.Setenv(envPGHost, "")
	t.Setenv(envPGPort, "")
	t.Setenv(envPGService, "")
	for _, tc := range []struct {
		driver, dsn string
		secrets     []string
		none        bool // the parse cannot vouch for any endpoint
	}{
		{"pgx", "postgres://admin:hunter2@db.example.com/orders?password=hunter2", []string{"hunter2", "admin"}, false},
		{"pgx", "postgres://admin:hunter2@%2Ftmp/orders", []string{"hunter2", "admin"}, false},
		{"pgx", "postgres://admin@db.example.com/orders?host=hunter2@x", []string{"hunter2", "admin"}, false},
		{"pgx", "host=db.example.com password=hunter2", []string{"hunter2"}, false},
		{"pgx", "password=hunter2 host=hunter2@db", []string{"hunter2"}, false},
		// Review H1: an unencoded '/' in the userinfo; net/url reads "admin:12345" as host:port.
		{"pgx", "postgres://admin:12345/rest@db.example.com/x", []string{"admin", "12345", "rest"}, true},
		{"pgx", "postgres://tok/en@db/x", []string{"tok", "en@"}, true},
		// The same with an unencoded '?' or '#' in the password.
		{"pgx", "postgres://u:12345?x@db.example.com/x", []string{"12345"}, true},
		{"pgx", "postgres://u:12345#x@db.example.com/x", []string{"12345"}, true},
		// The %2F socket form: userinfo after the socket host, or cut by '?'.
		{"pgx", "postgres://%2Ftmp/12345@db/orders", []string{"12345"}, true},
		{"pgx", "postgres://%2Ftmp:5433?pw=12345@db/orders", []string{"12345"}, true},
		{"mysql", "admin:hunter2@tcp(db.example.com:3306)/orders?password=hunter2", []string{"hunter2", "admin"}, false},
		{"mysql", "admin:hunter2(x)@tcp(db.example.com)/orders", []string{"hunter2", "admin"}, false},
		{"mysql", "admin:hunter2", []string{"hunter2", "admin"}, true},
		{"mysql", "admin:hunter2/x", []string{"hunter2", "admin"}, true},
	} {
		e := resolveServer(tc.driver, tc.dsn, serverEndpoint{})
		got := e.host + " " + strconv.Itoa(e.port)
		for _, secret := range tc.secrets {
			if strings.Contains(got, secret) {
				t.Errorf("resolveServer(%q) = %+v leaks %q", tc.dsn, e, secret)
			}
		}
		if tc.none && e != (serverEndpoint{}) {
			t.Errorf("resolveServer(%q) = %+v, want none", tc.dsn, e)
		}
	}
}

// Through Open: the span and the db.client.operation.duration point carry
// server.address and server.port, the db.sql.* pool metrics do not.
func TestOpenServerAddressOnSpanAndDuration(t *testing.T) {
	exp, reader := installProviders(t)
	db := openFake(t, WithDBNamespace("orders"), WithServerAddress("db.example.com", 5432))
	if _, err := db.ExecContext(context.Background(), "ok"); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(context.Background(), "pg"); err == nil {
		t.Fatal("want the fake 23505 failure")
	}
	set := attribute.NewSet(execSpan(t, exp).Attributes...)
	if v, _ := set.Value("server.address"); v.AsString() != "db.example.com" {
		t.Errorf("span server.address = %q, want db.example.com", v.Emit())
	}
	if v, _ := set.Value("server.port"); v.AsInt64() != 5432 {
		t.Errorf("span server.port = %q, want 5432", v.Emit())
	}
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		t.Fatal(err)
	}
	var points, pool int
	for _, sm := range rm.ScopeMetrics {
		for _, m := range sm.Metrics {
			for _, attrs := range dataPointAttributes(m.Data) {
				_, hasAddr := attrs.Value("server.address")
				_, hasPort := attrs.Value("server.port")
				switch {
				case m.Name == "db.client.operation.duration":
					points++
					if !hasAddr || !hasPort {
						t.Errorf("duration point without server.address / server.port: %v", attrs.ToSlice())
					}
				case strings.HasPrefix(m.Name, "db.sql."):
					pool++
					if hasAddr || hasPort {
						t.Errorf("pool metric %s carries server attributes: %v", m.Name, attrs.ToSlice())
					}
				}
			}
		}
	}
	if points != 2 {
		t.Errorf("duration points = %d, want 2 (success and failure)", points)
	}
	if pool == 0 {
		t.Error("no pool metric points")
	}
}

// Without an endpoint (the fake driver's DSN is not parsed) neither key is set.
func TestOpenWithoutServerAddress(t *testing.T) {
	exp, reader := installProviders(t)
	db := openFake(t, WithDBNamespace("orders"))
	if _, err := db.ExecContext(context.Background(), "ok"); err != nil {
		t.Fatal(err)
	}
	set := attribute.NewSet(execSpan(t, exp).Attributes...)
	for _, k := range []attribute.Key{"server.address", "server.port"} {
		if set.HasValue(k) {
			t.Errorf("span carries %s without a configured endpoint", k)
		}
	}
	for _, p := range durationPoints(t, reader) {
		if p.HasValue("server.address") || p.HasValue("server.port") {
			t.Errorf("duration point carries a server attribute: %v", p.ToSlice())
		}
	}
}

func dataPointAttributes(data metricdata.Aggregation) []attribute.Set {
	var sets []attribute.Set
	switch d := data.(type) {
	case metricdata.Histogram[float64]:
		for _, dp := range d.DataPoints {
			sets = append(sets, dp.Attributes)
		}
	case metricdata.Histogram[int64]:
		for _, dp := range d.DataPoints {
			sets = append(sets, dp.Attributes)
		}
	case metricdata.Sum[int64]:
		for _, dp := range d.DataPoints {
			sets = append(sets, dp.Attributes)
		}
	case metricdata.Sum[float64]:
		for _, dp := range d.DataPoints {
			sets = append(sets, dp.Attributes)
		}
	case metricdata.Gauge[int64]:
		for _, dp := range d.DataPoints {
			sets = append(sets, dp.Attributes)
		}
	case metricdata.Gauge[float64]:
		for _, dp := range d.DataPoints {
			sets = append(sets, dp.Attributes)
		}
	}
	return sets
}
