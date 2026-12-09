package otelhelper

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"regexp"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

// ── A51: the helper line for an HTTP/2 3xx on OTLP/gRPC (design D1 "OTLP export
// redirects", amendments (2), (8), (12) and (13)) ──

const grpcRedirectToken = "a51-redirect-token"

var grpcRedirectLine = regexp.MustCompile(`redirects are not followed[^\n]*signal=(\w+)[^\n]*status=(\d+)`)

// h2cStatusServer answers every HTTP/2 (cleartext) request with code, a
// token-carrying Location for a 3xx, and no gRPC body or trailers, as fakeotlp
// does for x-parity-grpc-redirect. It returns the endpoint and the request count.
func h2cStatusServer(t *testing.T, code int) (string, *atomic.Int64) {
	t.Helper()
	hits := &atomic.Int64{}
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := &http.Server{
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			hits.Add(1)
			if code >= 300 && code <= 399 {
				w.Header().Set("Location", "http://"+r.Host+"/redirected"+r.URL.Path+"?token="+grpcRedirectToken)
			}
			w.WriteHeader(code)
		}),
		ReadHeaderTimeout: 5 * time.Second,
		Protocols:         new(http.Protocols),
	}
	srv.Protocols.SetUnencryptedHTTP2(true)
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(func() { _ = srv.Close() })
	return "http://" + ln.Addr().String(), hits
}

func grpcExport(endpoint string, compression string) *signalExport {
	return &signalExport{
		configured:  true,
		protocol:    ProtocolGRPC,
		endpointURL: endpoint,
		compression: compression,
		timeout:     5 * time.Second,
		headers:     map[string]string{"x-a51-header": "a51-header-value"},
		dropTLS:     true,
	}
}

func redirectLines(out string) [][]string {
	var lines [][]string
	for _, m := range grpcRedirectLine.FindAllStringSubmatch(out, -1) {
		lines = append(lines, m[1:])
	}
	return lines
}

func TestOTLPGRPCRedirectReported(t *testing.T) {
	for _, signal := range []string{signalTraces, signalMetrics, signalLogs} {
		for _, compression := range []string{CompressionNone, CompressionGzip} {
			t.Run(signal+"/"+compression, func(t *testing.T) {
				logs := captureDiag(t)
				endpoint, hits := h2cStatusServer(t, http.StatusTemporaryRedirect)
				for i := 0; i < 2; i++ {
					if err := exportOnce(t, signal, grpcExport(endpoint, compression)); err == nil {
						t.Fatal("an HTTP/2 307 must fail the export")
					}
				}
				out := logs.String()
				if got := redirectLines(out); len(got) != 1 || got[0][0] != signal || got[0][1] != "307" {
					t.Fatalf("want one line signal=%s status=307, got %q in %q", signal, got, out)
				}
				if strings.Contains(out, grpcRedirectToken) || strings.Contains(out, "/redirected") {
					t.Errorf("the Location must never be printed: %q", out)
				}
				if hits.Load() != 2 {
					t.Errorf("want one request per export (Unknown is not retried), got %d", hits.Load())
				}
			})
		}
	}
}

func TestOTLPGRPCRedirectOncePerStatus(t *testing.T) {
	logs := captureDiag(t)
	for _, code := range []int{307, 308, 307} {
		endpoint, _ := h2cStatusServer(t, code)
		_ = exportOnce(t, signalTraces, grpcExport(endpoint, CompressionNone))
	}
	got := redirectLines(logs.String())
	if fmt.Sprint(got) != "[[traces 307] [traces 308]]" {
		t.Errorf("want one line per status, got %v", got)
	}
}

func TestOTLPGRPCNonRedirectStatusWritesNoLine(t *testing.T) {
	logs := captureDiag(t)
	endpoint, _ := h2cStatusServer(t, http.StatusNotFound) // Unimplemented: not retried
	if err := exportOnce(t, signalTraces, grpcExport(endpoint, CompressionNone)); err == nil {
		t.Fatal("a 404 must fail the export")
	}
	if got := redirectLines(logs.String()); len(got) != 0 {
		t.Errorf("a non-3xx status must not write the redirect line: %v", got)
	}
}

func TestGRPCRedirectStatus(t *testing.T) {
	tests := []struct {
		name string
		err  error
		want int
	}{
		{"307", status.Error(codes.Unknown, "unexpected HTTP status code received from server: 307 (Temporary Redirect)"), 307},
		{"308 with content-type note", status.Error(codes.Unknown, "unexpected HTTP status code received from server: 308 (Permanent Redirect); malformed header: missing HTTP content-type"), 308},
		{"300 bare", status.Error(codes.Unknown, "unexpected HTTP status code received from server: 300"), 300},
		{"unavailable", status.Error(codes.Unavailable, "connection error: desc = \"transport: Error while dialing\""), 0},
		{"503 mapped to unavailable", status.Error(codes.Unavailable, "unexpected HTTP status code received from server: 503 (Service Unavailable)"), 0},
		{"unknown 200", status.Error(codes.Unknown, "unexpected HTTP status code received from server: 200 (OK); malformed header: missing HTTP content-type"), 0},
		{"unknown 3070", status.Error(codes.Unknown, "unexpected HTTP status code received from server: 3070"), 0},
		{"server text", status.Error(codes.Unknown, "app: unexpected HTTP status code received from server: 307"), 0},
		{"short", status.Error(codes.Unknown, "unexpected HTTP status code received from server: 30"), 0},
		{"not a status", errors.New("unexpected HTTP status code received from server: 307"), 0},
		{"nil", nil, 0},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, ok := grpcRedirectStatus(tt.err)
			if got != tt.want || ok != (tt.want != 0) {
				t.Errorf("grpcRedirectStatus = %d, %v; want %d", got, ok, tt.want)
			}
		})
	}
}

func TestGRPCRedirectInterceptorPassesTheErrorThrough(t *testing.T) {
	logs := captureDiag(t)
	want := status.Error(codes.Unknown, "unexpected HTTP status code received from server: 307 (Temporary Redirect)")
	icpt := grpcRedirectInterceptor(signalLogs)
	invoke := func(err error) error {
		return icpt(context.Background(), "/m", nil, nil, nil, func(context.Context, string, any, any, *grpc.ClientConn, ...grpc.CallOption) error {
			return err
		})
	}
	if err := invoke(want); err != want { //nolint:errorlint // the same value must come back
		t.Errorf("the error must be returned as is: %v", err)
	}
	if err := invoke(nil); err != nil {
		t.Errorf("success: %v", err)
	}
	if got := redirectLines(logs.String()); fmt.Sprint(got) != "[[logs 307]]" {
		t.Errorf("got %v", got)
	}
}

// grpc-go appends up to 1 KiB of a non-gRPC response body to the status
// message ("\ndata: %q"); a redirector's body repeats the Location. The
// helper's SDK error line and the sanitized status never carry it.
func TestOTLPGRPCRedirectBodyNeverReachesTheSDKError(t *testing.T) {
	logs := captureDiag(t)
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := &http.Server{
		Handler: http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			loc := "https://user:pw-a51-secret@other.example/v1?token=" + grpcRedirectToken
			w.Header().Set("Location", loc)
			w.Header().Set("Content-Type", "text/html")
			w.WriteHeader(http.StatusTemporaryRedirect)
			_, _ = w.Write([]byte(`<a href="` + loc + `">Temporary Redirect</a>`))
		}),
		ReadHeaderTimeout: 5 * time.Second,
		Protocols:         new(http.Protocols),
	}
	srv.Protocols.SetUnencryptedHTTP2(true)
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(func() { _ = srv.Close() })
	exportErr := exportOnce(t, signalTraces, grpcExport("http://"+ln.Addr().String(), CompressionGzip))
	if exportErr == nil {
		t.Fatal("want a failed export")
	}
	if !strings.Contains(exportErr.Error(), grpcRedirectToken) {
		t.Fatalf("precondition: grpc-go no longer appends the body (%q); revisit dropGRPCData", exportErr.Error())
	}
	san := sanitizeSDKError(exportErr)
	st, _ := status.FromError(san)
	(&sdkErrorHandler{}).Handle(exportErr)
	for _, text := range []string{san.Error(), st.Message(), logs.String()} {
		if strings.Contains(text, grpcRedirectToken) || strings.Contains(text, "pw-a51-secret") || strings.Contains(text, "other.example") {
			t.Errorf("the response body leaked: %q", text)
		}
	}
	if !strings.Contains(san.Error(), "\ndata: <response body omitted: ") || st.Code() != codes.Unknown {
		t.Errorf("want the body replaced by its size and the code kept: %q %v", san.Error(), st.Code())
	}
	if got := redirectLines(logs.String()); len(got) != 1 {
		t.Errorf("want the redirect line: %v", got)
	}
}

func TestDropGRPCData(t *testing.T) {
	tests := []struct{ in, want string }{
		{"plain", "plain"},
		{"x\ndata: \"<a href=\\\"u?token=t\\\">\"", "x\ndata: <response body omitted: 20 bytes>"},
		{"a\ndata: \"one\"\nb\ndata: \"\"", "a\ndata: <response body omitted: 3 bytes>\nb\ndata: <response body omitted: 0 bytes>"},
		{"x\ndata: <response body omitted: 3 bytes>", "x\ndata: <response body omitted: 3 bytes>"},
		{"x\ndata: \"cut token=t", "x\ndata: <response body omitted: 12 bytes>"},
		{"e1\ndata: \"b\"\ne2 kept", "e1\ndata: <response body omitted: 1 bytes>\ne2 kept"},
	}
	for _, tt := range tests {
		if got := dropGRPCData(tt.in); got != tt.want {
			t.Errorf("dropGRPCData(%q) = %q, want %q", tt.in, got, tt.want)
		}
	}
}
