package otelsql

import (
	"net"
	"net/url"
	"os"
	"path"
	"strconv"
	"strings"

	"go.opentelemetry.io/otel/attribute"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
)

// The libpq default connection variables, read for the drivers mapped to
// postgresql when the DSN names no host (or no port).
const (
	envPGHost    = "PGHOST"
	envPGPort    = "PGPORT"
	envPGService = "PGSERVICE"
)

// Default ports of the parsed syntaxes: a TCP endpoint without a port in the
// DSN gets the one the driver uses.
const (
	defaultPortPostgreSQL = 5432
	defaultPortMySQL      = 3306
)

// serverEndpoint is the configured database endpoint of a pool: host is a
// host name, an IP address or a Unix socket path; port is 0 when not
// recorded (always for a socket path).
type serverEndpoint struct {
	host string
	port int
}

// WithServerAddress sets server.address and server.port on every span and
// db.client.operation.duration point of the pool: the database host as the
// application configured it (a host name, an IP address, or a Unix socket
// path) and its port. It wins over the endpoint parsed from the DSN and over
// PGHOST / PGPORT. An empty host is ignored; a port outside 1–65535 is not
// recorded. Pass it when the DSN carries no endpoint the helper can read: a
// key returned by pgx stdlib.RegisterConnConfig, a driver the helper does
// not parse. Never pass a value that carries credentials.
func WithServerAddress(host string, port int) Option {
	return func(c *config) {
		if host != "" {
			c.server = serverEndpoint{host: host, port: validPort(port)}
		}
	}
}

// attributes are the server.address and server.port of a pool (none
// when unknown). Not on the db.sql.* pool metrics, which keep their series.
func (e serverEndpoint) attributes() []attribute.KeyValue {
	if e.host == "" {
		return nil
	}
	kv := []attribute.KeyValue{semconv.ServerAddress(e.host)}
	if e.port > 0 {
		kv = append(kv, semconv.ServerPort(e.port))
	}
	return kv
}

// resolveServer is the configured endpoint of a pool: option > DSN >
// PGHOST / PGPORT (postgresql drivers, unless the DSN or PGSERVICE names a
// service) > none. A TCP endpoint without a port gets the driver's default port, as the
// other helpers record it; a PostgreSQL socket directory becomes the
// socket's path (<dir>/.s.PGSQL.<port>) without server.port, as Node.js
// records it. A list of hosts, a socket without a path, a host the parse
// cannot vouch for (validHost) and the drivers the helper does not parse
// give none: semantic conventions v1.45 ask to omit server.address without a
// safe, stable value (docs/db/database-spans.md "Database server address").
// It never logs or returns userinfo, query parameters or any other part of
// the DSN: a URL whose userinfo the URL parser would split wrongly (an
// unencoded '/', '?' or '#' in a password) gives none (postgresURLServer).
func resolveServer(driverName, dsn string, option serverEndpoint) serverEndpoint {
	if option.host != "" {
		return option // the application's value, used as given
	}
	var e serverEndpoint
	switch familyOf(driverName) {
	case familyPostgreSQL:
		e = postgresServer(dsn)
	case familyMySQL:
		e = mysqlServer(dsn)
	}
	if e.host == "" || !validHost(e.host) {
		return serverEndpoint{}
	}
	return e
}

// validHost rejects a host with a character no host name, IP address or
// socket path of the parsed syntaxes needs but credentials, option lists
// and host lists carry.
func validHost(h string) bool {
	return !strings.ContainsAny(h, "@,=?#;(){}' \t\n\r\v\f")
}

// validPort is p when it is a TCP port, else 0.
func validPort(p int) int {
	if p < 1 || p > 65535 {
		return 0
	}
	return p
}

// parsePort reads a decimal port; 0 for anything else (a port the driver
// would reject is not recorded).
func parsePort(s string) int {
	if s == "" || len(s) > 5 || strings.Trim(s, "0123456789") != "" {
		return 0
	}
	p, _ := strconv.Atoi(s)
	return validPort(p)
}

// postgresServer reads host and port of a libpq DSN (URL or keyword form)
// as pgx and lib/pq read them, then PGHOST / PGPORT for what the DSN leaves
// out (not with service=, whose file decides).
func postgresServer(dsn string) serverEndpoint {
	var host, port string
	var service bool
	if hasPrefixFold(dsn, "postgres://") || hasPrefixFold(dsn, "postgresql://") {
		var ok bool
		if host, port, service, ok = postgresURLServer(dsn); !ok {
			return serverEndpoint{}
		}
	} else {
		kv, ok := parseKeywords(dsn)
		if !ok {
			return serverEndpoint{}
		}
		_, service = kv["service"]
		// pgx v5.13 does not read hostaddr=: only host= names the endpoint.
		host, port = kv["host"], kv["port"]
	}
	// PGSERVICE names a service file entry like service= (L3).
	service = service || os.Getenv(envPGService) != ""
	if !service {
		if host == "" {
			host = os.Getenv(envPGHost)
		}
		if port == "" {
			port = os.Getenv(envPGPort)
		}
	}
	if host == "" || strings.Contains(host, ",") || strings.Contains(port, ",") {
		return serverEndpoint{} // the driver's default search, or a host list
	}
	p := defaultPortPostgreSQL
	if port != "" {
		if p = parsePort(port); p == 0 {
			return serverEndpoint{} // the driver rejects it
		}
	}
	if strings.HasPrefix(host, "/") {
		// libpq's socket directory: the socket is <dir>/.s.PGSQL.<port>, the
		// directory cleaned as pgx joins it (filepath.Join in NetworkAddress).
		return serverEndpoint{host: path.Join(host, ".s.PGSQL."+strconv.Itoa(p))}
	}
	return serverEndpoint{host: host, port: p}
}

// postgresURLServer reads host and port of a libpq URL: the authority
// (userinfo split off by the URL parser, or by hand for libpq's
// percent-encoded socket host, which net/url rejects), then ?host= and
// ?port=, which win as in pgx. ok is false for a URL the parse cannot read.
//
// An '@' in the path means the userinfo held an unencoded '/': net/url then
// read part of the userinfo as host:port (postgres://admin:12345/rest@db/x
// gives host "admin", port "12345"), so such a URL gives none (review H1).
// So does an '@' in the query or fragment of a URL without userinfo: an
// unencoded '?' or '#' in a password (postgres://u:12?x@db/x) cuts it the
// same way.
func postgresURLServer(dsn string) (host, port string, service, ok bool) {
	if u, err := url.Parse(dsn); err == nil {
		if strings.Contains(u.Path, "@") || strings.Contains(u.RawPath, "@") ||
			(u.User == nil && (strings.Contains(u.RawQuery, "@") || strings.Contains(u.Fragment, "@"))) {
			return "", "", false, false
		}
		if strings.Contains(u.Host, ",") {
			return "", "", false, true // a host list
		}
		host, port = u.Hostname(), u.Port()
		if u.Host != "" && host == "" {
			return "", "", false, false
		}
		q := u.Query()
		service = q.Has("service")
		if q.Has("host") {
			host = q.Get("host")
		}
		if q.Has("port") {
			port = q.Get("port")
		}
		return host, port, service, true
	}
	scheme := strings.Index(dsn, "://") + 3
	rest := dsn[scheme:]
	end := strings.IndexAny(rest, "/?#")
	if end < 0 {
		end = len(rest)
	}
	// As above: an '@' after the authority and before the query is userinfo
	// cut by an unencoded '/' (review H1).
	tail := rest[end:]
	if q := strings.IndexByte(tail, '?'); q >= 0 {
		tail = tail[:q]
	}
	if strings.Contains(tail, "@") || (!strings.Contains(rest[:end], "@") && strings.Contains(rest[end:], "@")) {
		return "", "", false, false
	}
	authority := rest[strings.LastIndexByte(rest[:end], '@')+1 : end]
	if !hasPrefixFold(authority, "%2F") || strings.Contains(authority, ",") {
		return "", "", false, false
	}
	if i := strings.LastIndexByte(authority, ':'); i >= 0 {
		authority, port = authority[:i], authority[i+1:]
	}
	h, err := url.PathUnescape(authority)
	if err != nil {
		return "", "", false, false
	}
	// The query still wins; parse it on its own (the authority made the URL fail).
	if q := strings.IndexByte(rest[end:], '?'); q >= 0 {
		query := rest[end+q+1:]
		if f := strings.IndexByte(query, '#'); f >= 0 {
			query = query[:f]
		}
		if values, err := url.ParseQuery(query); err == nil {
			service = values.Has("service")
			if values.Has("host") {
				h = values.Get("host")
			}
			if values.Has("port") {
				port = values.Get("port")
			}
		}
	}
	return h, port, service, true
}

// mysqlServer reads the address of a go-sql-driver DSN
// [user[:pass]@][net[(addr)]]/dbname[?params] as the driver splits it: the
// database starts at the last '/', the credentials end at the last '@'
// before it. tcp (host[:port], IPv6 in brackets; default port 3306) and
// unix (the socket path, no port) are read; without an address, or for
// another network (a registered dialer), none: the driver's implicit
// default is not a configured address.
func mysqlServer(dsn string) serverEndpoint {
	slash := strings.LastIndexByte(dsn, '/')
	if slash < 0 {
		return serverEndpoint{}
	}
	head := dsn[:slash]
	netAddr := head[strings.LastIndexByte(head, '@')+1:]
	open := strings.IndexByte(netAddr, '(')
	if open < 0 || !strings.HasSuffix(netAddr, ")") {
		return serverEndpoint{}
	}
	network, addr := netAddr[:open], netAddr[open+1:len(netAddr)-1]
	if addr == "" {
		return serverEndpoint{}
	}
	switch network {
	case "tcp", "tcp4", "tcp6":
		host, port, err := net.SplitHostPort(addr)
		if err != nil {
			// No port: the driver appends :3306 (a bare IPv6 address is bracketed first).
			return serverEndpoint{host: strings.TrimSuffix(strings.TrimPrefix(addr, "["), "]"), port: defaultPortMySQL}
		}
		p := parsePort(port)
		if host == "" || p == 0 {
			return serverEndpoint{}
		}
		return serverEndpoint{host: host, port: p}
	case "unix":
		return serverEndpoint{host: addr}
	}
	return serverEndpoint{}
}
