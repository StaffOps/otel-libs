package otelmongo

import (
	"errors"
	"net"
	"net/url"
	"sort"
	"strconv"
	"strings"
)

// defaultPort is MongoDB's default port: a single endpoint on it gets no
// server.port (semantic conventions v1.45, design MG-D2).
const defaultPort = 27017

// maxAddressEndpoints bounds how many seed endpoints server.address lists.
const maxAddressEndpoints = 5

// serverEndpoint is the configured address of a client: server.address and,
// for a single endpoint on another port than defaultPort, server.port.
type serverEndpoint struct {
	address string
	port    int // 0: no server.port
}

// Connection-string errors. They never quote the string: it may carry
// credentials.
var (
	errEmptyURI   = errors.New("otelmongo: the connection string is empty")
	errSchemeURI  = errors.New(`otelmongo: the connection string must start with "mongodb://" or "mongodb+srv://"`)
	errInvalidURI = errors.New("otelmongo: the connection string has no valid host list")
)

// configuredAddress reads server.address and server.port from a MongoDB
// connection string as design MG-D2 defines them: the seed endpoints sorted
// and comma-joined (at most five), with their ports when there are several
// and one of them is not the default port; "mongodb+srv://<host>" for an SRV
// string; never the credentials or the query string. It splits the string as
// the driver does (go.mongodb.org/mongo-driver/v2 x/mongo/driver/connstring:
// user information up to the first "@", the hosts up to the first "/", "?"
// or "@"), so a string the driver accepts is read the same way. An empty or
// unreadable string is an error (contract R8: fail fast).
func configuredAddress(uri string) (serverEndpoint, error) {
	if uri == "" {
		return serverEndpoint{}, errEmptyURI
	}
	rest, srv := strings.CutPrefix(uri, "mongodb+srv://")
	if !srv {
		var ok bool
		if rest, ok = strings.CutPrefix(uri, "mongodb://"); !ok {
			return serverEndpoint{}, errSchemeURI
		}
	}
	if _, after, found := strings.Cut(rest, "@"); found {
		rest = after
	}
	hosts := rest
	if i := strings.IndexAny(rest, "/?@"); i >= 0 {
		if rest[i] != '/' {
			return serverEndpoint{}, errInvalidURI
		}
		hosts = rest[:i]
	}
	var eps []endpoint
	for _, raw := range strings.Split(hosts, ",") {
		if raw == "" {
			continue
		}
		ep, ok := parseEndpoint(raw)
		if !ok {
			return serverEndpoint{}, errInvalidURI
		}
		eps = append(eps, ep)
	}
	switch {
	case len(eps) == 0:
		return serverEndpoint{}, errInvalidURI
	case srv:
		// The driver accepts exactly one SRV name, without a port.
		if len(eps) != 1 || eps[0].explicitPort || eps[0].socket {
			return serverEndpoint{}, errInvalidURI
		}
		return serverEndpoint{address: "mongodb+srv://" + eps[0].host}, nil
	case len(eps) == 1:
		ep := eps[0]
		if ep.socket || ep.port == defaultPort {
			return serverEndpoint{address: ep.host}, nil
		}
		return serverEndpoint{address: ep.host, port: ep.port}, nil
	}
	withPorts := false
	for _, ep := range eps {
		withPorts = withPorts || (!ep.socket && ep.port != defaultPort)
	}
	names := make([]string, 0, len(eps))
	for _, ep := range eps {
		names = append(names, ep.text(withPorts))
	}
	sort.Strings(names)
	if len(names) > maxAddressEndpoints {
		names = names[:maxAddressEndpoints]
	}
	return serverEndpoint{address: strings.Join(names, ",")}, nil
}

// endpoint is one seed endpoint of a connection string.
type endpoint struct {
	host         string // without brackets for IPv6; the path for a socket
	port         int
	explicitPort bool
	socket       bool
}

// text is the endpoint in a list: the host, or host:port (IPv6 bracketed).
func (e endpoint) text(withPort bool) string {
	if !withPort || e.socket {
		return e.host
	}
	return net.JoinHostPort(e.host, strconv.Itoa(e.port))
}

// parseEndpoint reads "host", "host:port", "[ipv6]", "[ipv6]:port" or a
// percent-encoded Unix socket path ending in ".sock".
func parseEndpoint(raw string) (endpoint, bool) {
	text, err := url.PathUnescape(raw)
	if err != nil || text == "" {
		return endpoint{}, false
	}
	if strings.HasSuffix(text, ".sock") {
		return endpoint{host: text, socket: true}, true
	}
	host, portText := text, ""
	if strings.HasPrefix(text, "[") {
		end := strings.Index(text, "]")
		if end < 0 {
			return endpoint{}, false
		}
		host = text[1:end]
		switch tail := text[end+1:]; {
		case tail == "":
		case strings.HasPrefix(tail, ":"):
			portText = tail[1:]
			if portText == "" {
				return endpoint{}, false
			}
		default:
			return endpoint{}, false
		}
	} else if i := strings.LastIndex(text, ":"); i >= 0 {
		host, portText = text[:i], text[i+1:]
		if portText == "" || strings.Contains(host, ":") {
			return endpoint{}, false
		}
	}
	if host == "" {
		return endpoint{}, false
	}
	ep := endpoint{host: host, port: defaultPort}
	if portText != "" {
		p, err := strconv.Atoi(portText)
		if err != nil || p < 1 || p > 65535 || strconv.Itoa(p) != portText {
			return endpoint{}, false
		}
		ep.port, ep.explicitPort = p, true
	}
	return ep, true
}
