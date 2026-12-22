package otelhelper

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"strings"
	"testing"
	"time"
	"unicode/utf8"
)

// Task A69 (design D1, amendment 2026-12-09): a query is at most maxQuery bytes,
// cut between two parameters only.

// Whatever the query, the result is a whole number of its parts, then REDACTED.
func TestRedactQueryBound(t *testing.T) {
	for _, part := range []string{"sig=", "sig=s3cr3t", "a", "a=1", "", "é=%C3%A9", "%73ig=s3cr3t", "a=" + strings.Repeat("%20", 300)} {
		want := redactQuery(part)
		for _, repeat := range []int{1, 2, 150, 157, 158, 200, 227, 228, 400, 1 << 20 / (len(part) + 1)} {
			raw := strings.Repeat(part+"&", repeat)
			start := time.Now()
			got := redactQuery(raw)
			if d := time.Since(start); d > 2*time.Second {
				t.Errorf("%q x %d took %v", part, repeat, d)
			}
			if len(got) > maxQuery || !utf8.ValidString(got) {
				t.Fatalf("%q x %d: %d bytes", part, repeat, len(got))
			}
			whole := strings.Repeat(want+"&", repeat)
			if len(whole) <= maxQuery {
				if got != whole {
					t.Fatalf("%q x %d: a result that fits was changed", part, repeat)
				}
			} else {
				kept, cut := strings.CutSuffix(got, "&REDACTED")
				if !cut {
					t.Fatalf("%q x %d: no closing REDACTED", part, repeat)
				}
				for _, p := range strings.Split(kept, "&") {
					if p != want {
						t.Fatalf("%q x %d: part %q is not whole", part, repeat, p)
					}
				}
			}
			if again := redactQuery(got); again != got {
				t.Fatalf("%q x %d: a second pass changed the result", part, repeat)
			}
		}
	}
	// Every length around the limit: whole, or cut before the last parameter.
	for n := maxQuery - 30; n <= maxQuery+10; n++ {
		raw := "page=2&v=" + strings.Repeat("x", n-len("page=2&v="))
		want := raw
		if n > maxQuery {
			want = "page=2&REDACTED"
		}
		if got := redactQuery(raw); got != want {
			t.Errorf("%d bytes: got %d bytes", n, len(got))
		}
		// With one more parameter there must be room for the closing part.
		if got := redactQuery(raw + "&sig=s3cr3t"); len(got) > maxQuery || strings.Contains(got, "s3cr3t") {
			t.Errorf("%d bytes and a signature: %d bytes", n, len(got))
		}
	}
	if got := redactQuery("sig=" + strings.Repeat("s", 1<<20) + "&a=1"); got != "sig=REDACTED&a=1" {
		t.Errorf("a long value that is redacted must not cost the rest: %.40q", got)
	}
}

func TestRedactURLQueryBoundsTheFragment(t *testing.T) {
	long := strings.Repeat("sig=&", 1000)
	for u, want := range map[string]string{
		"https://h/p?a=1#" + long:                  "https://h/p?a=1#REDACTED",
		"https://h/p#" + long:                      "https://h/p#REDACTED",
		"https://h/p#" + long + "?sig=s":           "https://h/p#REDACTED?sig=REDACTED",
		"https://h/#/cb?access_token=t":            "https://h/#/cb?access_token=REDACTED",
		"https://h/p?a=1#" + long[:maxQuery]:       "https://h/p?a=1#" + long[:maxQuery],
		"https://h/" + long + "?a=1":               "https://h/REDACTED?a=1", // one path segment above 2048 bytes (A71)
		"https://h/p?" + strings.Repeat("a", 3000): "https://h/p?REDACTED",
	} {
		if got := redactURLQuery(u); got != want {
			t.Errorf("redactURLQuery(%.30q…) = %.60q…, want %.60q…", u, got, want)
		}
	}
}

// A reverse proxy that forwards a hostile query: neither its server span nor its
// client span may cost the spans exported with them. Real servers, OTLP/gRPC.
func TestProxiedHostileQueryKeepsTheBatch(t *testing.T) {
	for name, query := range map[string]string{
		"sig":      strings.Repeat("sig=&", 200_000),
		"fragment": "a=1#" + strings.Repeat("sig=&", 200_000),
	} {
		t.Run(name, func(t *testing.T) {
			lifecycleTest(t)
			clearOTelEnvA29(t)
			endpoint, received := otlpReceiver(t)
			t.Setenv(EnvMetricsExporter, "none")
			t.Setenv(EnvLogsExporter, "none")
			shutdown, err := Setup(context.Background(), WithServiceName("svc"), WithEndpoint(endpoint))
			if err != nil {
				t.Fatal(err)
			}
			_, span := GetTracer("t").Start(context.Background(), "neighbour")
			span.End()
			forwarded := make(chan int, 1)
			backend := httptest.NewServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) { forwarded <- len(r.URL.RawQuery) }))
			defer backend.Close()
			target, _ := url.Parse(backend.URL)
			proxy := httputil.NewSingleHostReverseProxy(target)
			proxy.Transport = NewHTTPTransport(nil)
			front := httptest.NewServer(NewHTTPHandler(proxy, ""))
			defer front.Close()
			conn := rawGet(t, front.Listener.Addr().String(), "/proxied?"+query)
			if !strings.HasPrefix(conn, "HTTP/1.1 200") {
				t.Fatalf("answer = %.80q", conn)
			}
			if n := <-forwarded; n != len(query) {
				t.Errorf("the backend got %d bytes of query, want all %d", n, len(query))
			}
			front.Close()
			if err := shutdown(context.Background()); err != nil {
				t.Errorf("Shutdown: %v", err)
			}
			raw := received()
			if !bytes.Contains(raw, []byte("neighbour")) || bytes.Count(raw, []byte("/proxied")) != 2 || len(raw) > 4*maxQuery+4096 {
				t.Errorf("received %d bytes, the neighbour %v, %d spans of the request", len(raw), bytes.Contains(raw, []byte("neighbour")), bytes.Count(raw, []byte("/proxied")))
			}
		})
	}
}

// rawGet sends one request with target as it is and returns the answer.
func rawGet(t *testing.T, addr, target string) string {
	t.Helper()
	conn, err := net.Dial("tcp", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	if _, err := fmt.Fprintf(conn, "GET %s HTTP/1.1\r\nHost: h\r\nConnection: close\r\n\r\n", target); err != nil {
		t.Fatal(err)
	}
	answer, _ := io.ReadAll(conn)
	return string(answer)
}
