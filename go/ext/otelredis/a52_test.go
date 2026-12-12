package otelredis

// ADR-014, contract task A52: a failed call's exception event keeps only
// exception.type, and one ERROR log record in the span's context carries the
// text, without what the reply quotes, and the stack (stdout fallback here: no
// logs exporter).

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/alicebob/miniredis/v2"
	"github.com/alicebob/miniredis/v2/server"
	"github.com/redis/go-redis/v9"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/noop"
)

// captureRecords redirects os.Stdout until the returned function is called; it
// returns the JSON lines written meanwhile.
func captureRecords(t *testing.T) func() []map[string]any {
	t.Helper()
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	prev := os.Stdout
	os.Stdout = w
	done := make(chan []string)
	go func() {
		var lines []string
		sc := bufio.NewScanner(r)
		sc.Buffer(make([]byte, 0, 64<<10), 1<<20)
		for sc.Scan() {
			lines = append(lines, sc.Text())
		}
		_, _ = io.Copy(io.Discard, r)
		done <- lines
	}()
	restored := false
	restore := func() {
		if !restored {
			restored = true
			os.Stdout = prev
			_ = w.Close()
		}
	}
	t.Cleanup(restore)
	return func() []map[string]any {
		restore()
		var out []map[string]any
		for _, l := range <-done {
			var m map[string]any
			if err := json.Unmarshal([]byte(l), &m); err != nil {
				t.Fatalf("stdout line is not JSON: %q", l)
			}
			out = append(out, m)
		}
		return out
	}
}

// installTracer is a TracerProvider with sampler for one test.
func installTracer(t *testing.T, sampler sdktrace.Sampler) *tracetest.InMemoryExporter {
	t.Helper()
	exp := tracetest.NewInMemoryExporter()
	setProvider(t, sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp), sdktrace.WithSampler(sampler)))
	return exp
}

func setProvider(t *testing.T, tp trace.TracerProvider) {
	t.Helper()
	prev := otel.GetTracerProvider()
	otel.SetTracerProvider(tp)
	t.Cleanup(func() { otel.SetTracerProvider(prev) })
}

func instrumented(t *testing.T, opts *redis.Options) *redis.Client {
	t.Helper()
	rdb := redis.NewClient(opts)
	t.Cleanup(func() { _ = rdb.Close() })
	if err := Instrument(rdb); err != nil {
		t.Fatal(err)
	}
	return rdb
}

func refusedAddr(t *testing.T) string {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = ln.Close() }()
	return ln.Addr().String()
}

// record is what a call must write; a nil one: no record.
type record struct {
	text string // of the record, exact unless it ends with *
	code string // db.response.status_code and error.type; "": _OTHER and no code
}

func checkRecord(t *testing.T, r map[string]any, want record) {
	t.Helper()
	msg, _ := r["msg"].(string)
	if prefix, ok := strings.CutSuffix(want.text, "*"); ok && !strings.HasPrefix(msg, prefix) || !ok && msg != want.text {
		t.Errorf("msg = %q, want %q", msg, want.text)
	}
	if r["exception.message"] != r["msg"] || r["level"] != "ERROR" || r["logger"] != "otel-helper" || r["db.system.name"] != "redis" {
		t.Errorf("record = %v", r)
	}
	if typ, _ := r["exception.type"].(string); typ == "" || strings.Contains(typ, "exclog") {
		t.Errorf("exception.type = %q, want the error's", typ)
	}
	code, hasCode := r["db.response.status_code"]
	if want.code == "" && (hasCode || r["error.type"] != "_OTHER") || want.code != "" && (code != want.code || r["error.type"] != want.code) {
		t.Errorf("code/error.type = %v/%v, want %q", code, r["error.type"], want.code)
	}
	if stack, _ := r["exception.stacktrace"].(string); !strings.Contains(stack, "_test.go:") {
		t.Errorf("exception.stacktrace misses the caller: %q", stack)
	}
}

func TestFailedCallsWriteOneRecord(t *testing.T) {
	const key = "a52-go-str"
	canceled, cancel := context.WithCancel(context.Background())
	cancel()
	expired, cancelExpired := context.WithDeadline(context.Background(), time.Now().Add(-time.Second))
	defer cancelExpired()
	ctx := context.Background()
	calls := []struct {
		name   string
		run    func(*redis.Client) error
		fails  bool // the span is ERROR
		want   *record
		server bool // a real Redis only
		noSpan bool
	}{
		{name: "success", run: func(c *redis.Client) error { return c.Set(ctx, key, "v", 0).Err() }},
		{name: "not found", run: func(c *redis.Client) error { return c.Get(ctx, "a52-go-missing").Err() }},
		{name: "not found in a pipeline", run: func(c *redis.Client) error {
			_, err := c.Pipelined(ctx, func(p redis.Pipeliner) error { p.Get(ctx, "a52-go-missing"); p.Get(ctx, key); return nil })
			return err
		}},
		{name: "wrong type", fails: true, want: &record{"WRONGTYPE Operation against a key holding the wrong kind of value", "WRONGTYPE"},
			run: func(c *redis.Client) error { return c.LPush(ctx, key, secret).Err() }},
		{name: "unknown command", fails: true, want: &record{"ERR unknown command *", "ERR"},
			run: func(c *redis.Client) error { return c.Do(ctx, "NOSUCHCMD", secret, "it's "+secret).Err() }},
		{name: "consumer group", fails: true, want: &record{"NOGROUP No such key '?' in XREADGROUP with GROUP option", "NOGROUP"},
			run: func(c *redis.Client) error {
				return c.XReadGroup(ctx, &redis.XReadGroupArgs{Group: secret, Consumer: "c", Streams: []string{secret, ">"}}).Err()
			}},
		{name: "acl password", server: true, fails: true, want: &record{"ERR Error in ACL SETUSER modifier '?': Syntax error", "ERR"},
			run: func(c *redis.Client) error { return c.Do(ctx, "ACL", "SETUSER", "a52", "x>"+secret+"' "+secret).Err() }},
		// redisotel's default filter: no span for a command with a password, so no record.
		{name: "auth", server: true, noSpan: true,
			run: func(c *redis.Client) error { return c.Do(ctx, "AUTH", "nobody", secret).Err() }},
		{name: "pipeline", fails: true, want: &record{"WRONGTYPE Operation*", "WRONGTYPE"},
			run: func(c *redis.Client) error {
				_, err := c.Pipelined(ctx, func(p redis.Pipeliner) error { p.LPush(ctx, key, secret); p.Do(ctx, "NOSUCHCMD", secret); return nil })
				return err
			}},
		{name: "pipeline failure behind redis.Nil", fails: true, want: &record{"WRONGTYPE Operation*", "WRONGTYPE"},
			run: func(c *redis.Client) error {
				_, err := c.Pipelined(ctx, func(p redis.Pipeliner) error { p.Get(ctx, "a52-go-missing"); p.LPush(ctx, key, secret); return nil })
				return err
			}},
		{name: "transaction", fails: true, want: &record{"WRONGTYPE Operation*", "WRONGTYPE"},
			run: func(c *redis.Client) error {
				_, err := c.TxPipelined(ctx, func(p redis.Pipeliner) error { p.Set(ctx, "a52-go-tx", "v", 0); p.LPush(ctx, key, secret); return nil })
				return err
			}},
		{name: "canceled", fails: true, run: func(c *redis.Client) error { return c.Get(canceled, key).Err() }},
		{name: "deadline", fails: true, want: &record{text: "context deadline exceeded"},
			run: func(c *redis.Client) error { return c.Get(expired, key).Err() }},
	}
	for _, tc := range targets(t) {
		for _, sampled := range []bool{true, false} {
			name := tc.name + "/unsampled"
			sampler := sdktrace.NeverSample()
			if sampled {
				name, sampler = tc.name+"/sampled", sdktrace.AlwaysSample()
			}
			t.Run(name, func(t *testing.T) {
				exp := installTracer(t, sampler)
				rdb := instrumented(t, &redis.Options{Addr: tc.addr, Password: tc.password})
				_ = rdb.Set(ctx, key, "v", 0).Err()
				for _, c := range calls {
					if c.server && tc.name != "redis" {
						continue
					}
					t.Run(c.name, func(t *testing.T) {
						exp.Reset()
						read := captureRecords(t)
						err := c.run(rdb)
						records := read()
						if c.fails && err == nil {
							t.Fatal("the call did not fail")
						}
						if c.want == nil && len(records) != 0 {
							t.Errorf("records = %v, want none", records)
						}
						if c.want != nil {
							if len(records) != 1 {
								t.Fatalf("records = %v, want one", records)
							}
							checkRecord(t, records[0], *c.want)
							if line, _ := json.Marshal(records[0]); strings.Contains(string(line), secret) {
								t.Errorf("the record quotes an argument: %s", line)
							}
							if id, _ := records[0]["trace_id"].(string); len(id) != 32 {
								t.Errorf("trace_id = %q", id)
							}
						}
						if !sampled || c.noSpan {
							if n := len(exp.GetSpans()); n != 0 {
								t.Errorf("%d spans exported", n)
							}
							return
						}
						checkSpans(t, exp.GetSpans(), c.fails, records)
					})
				}
			})
		}
	}
}

// checkSpans checks the span of the call, the last to end.
func checkSpans(t *testing.T, spans tracetest.SpanStubs, fails bool, records []map[string]any) {
	t.Helper()
	if len(spans) == 0 {
		t.Fatal("no span")
	}
	s := spans[len(spans)-1]
	if !fails {
		if s.Status.Code != codes.Unset || len(s.Events) != 0 {
			t.Errorf("status = %+v events = %v, want Unset and none", s.Status, s.Events)
		}
		return
	}
	if s.Status.Code != codes.Error || s.Status.Description != "" {
		t.Errorf("status = %+v, want ERROR without description", s.Status)
	}
	if len(s.Events) != 1 || len(s.Events[0].Attributes) != 1 || s.Events[0].Attributes[0].Key != "exception.type" {
		t.Fatalf("events = %+v, want one exception event with its type only", s.Events)
	}
	for _, r := range records {
		if r["trace_id"] != s.SpanContext.TraceID().String() || r["span_id"] != s.SpanContext.SpanID().String() {
			t.Errorf("record ids = %v/%v, want the span's", r["trace_id"], r["span_id"])
		}
		if got := s.Events[0].Attributes[0].Value.AsString(); r["exception.type"] != got {
			t.Errorf("exception.type: record %v, event %v", r["exception.type"], got)
		}
		if v, _ := attr(s, "error.type"); r["error.type"] != v {
			t.Errorf("error.type: record %v, span %v", r["error.type"], v)
		}
	}
}

// go-redis retries a command and, for each attempt, the dial (five times, in a
// context that is not the caller's): one record, the command's.
func TestRefusedConnectionWritesOneRecord(t *testing.T) {
	exp := installTracer(t, sdktrace.AlwaysSample())
	rdb := instrumented(t, &redis.Options{Addr: refusedAddr(t), MaxRetries: 1, DialerRetryTimeout: time.Millisecond})
	read := captureRecords(t)
	err := rdb.Get(context.Background(), "k").Err()
	records := read()
	if err == nil {
		t.Fatal("want a dial error")
	}
	if len(records) != 1 {
		t.Fatalf("%d records, want the command's: %v", len(records), records)
	}
	checkRecord(t, records[0], record{text: "dial tcp 127.0.0.1:*"})
	dials := 0
	for _, s := range exp.GetSpans() {
		if s.Name == "connect" {
			dials++
			if s.Status.Code != codes.Error || len(s.Events) != 1 || len(s.Events[0].Attributes) != 1 {
				t.Errorf("dial span: status %+v, events %v", s.Status, s.Events)
			}
			if typ := s.Events[0].Attributes[0].Value.AsString(); typ != "*net.OpError" {
				t.Errorf("dial exception.type = %q", typ)
			}
		}
	}
	if dials < 5 {
		t.Errorf("%d dial spans: the test no longer covers the dial retries", dials)
	}
	checkSpans(t, exp.GetSpans(), true, records)
}

// A new connection sends CLIENT commands an older server refuses; go-redis
// ignores that, so a healthy application must not log an error for it.
func TestHandshakeWritesNoRecord(t *testing.T) {
	for _, tc := range targets(t) {
		t.Run(tc.name, func(t *testing.T) {
			exp := installTracer(t, sdktrace.AlwaysSample())
			rdb := instrumented(t, &redis.Options{Addr: tc.addr, Password: tc.password})
			read := captureRecords(t)
			ctx := context.Background()
			err := rdb.Set(ctx, "a52-go-hs", "v", 0).Err()
			sub := rdb.Subscribe(ctx, "a52-go-chan") // a connection of its own, outside a command
			_, subErr := sub.Receive(ctx)
			_ = sub.Close()
			records := read()
			if err != nil || subErr != nil {
				t.Fatal(err, subErr)
			}
			failed := 0
			for _, s := range exp.GetSpans() {
				if s.Status.Code == codes.Error {
					failed++
				}
			}
			// SV12 (Q15): a successful call drops its handshake spans, so a refused CLIENT command
			// shows only on the Pub/Sub connection (outside a command) or not at all; the failed
			// handshake of a failed call is covered by sm15_test.go ("first call fails": no record).
			t.Logf("%d failed spans", failed)
			if len(records) != 0 {
				t.Errorf("records = %v, want none", records)
			}
		})
	}
	t.Run("a server without HELLO", func(t *testing.T) {
		srv := miniredis.RunT(t)
		srv.Server().SetPreHook(func(c *server.Peer, cmd string, _ ...string) bool {
			if cmd != "HELLO" {
				return false
			}
			c.WriteError("ERR unknown command `HELLO`, with args beginning with: `3`, ")
			return true
		})
		installTracer(t, sdktrace.AlwaysSample())
		rdb := instrumented(t, &redis.Options{Addr: srv.Addr()})
		read := captureRecords(t)
		err := rdb.Set(context.Background(), "k", "v", 0).Err()
		if records := read(); err != nil || len(records) != 0 {
			t.Errorf("err = %v, records = %v, want none: go-redis goes on without HELLO", err, records)
		}
	})
	t.Run("a fatal one is the command's record", func(t *testing.T) {
		srv := miniredis.RunT(t)
		srv.RequireAuth("right")
		exp := installTracer(t, sdktrace.AlwaysSample())
		rdb := instrumented(t, &redis.Options{Addr: srv.Addr(), Password: "wrong-" + secret})
		read := captureRecords(t)
		err := rdb.Get(context.Background(), "k").Err()
		records := read()
		if err == nil || len(records) != 1 {
			t.Fatalf("err = %v, records = %v, want one", err, records)
		}
		checkSpans(t, exp.GetSpans(), true, records)
	})
}

// A command of the application inside another one (its own hook) is not a handshake.
func TestNestedCommandKeepsItsRecord(t *testing.T) {
	installTracer(t, sdktrace.AlwaysSample())
	rdb := instrumented(t, &redis.Options{Addr: miniredis.RunT(t).Addr()})
	ctx := context.Background()
	_ = rdb.Set(ctx, "k", "v", 0).Err()
	rdb.AddHook(nestedHook{rdb})
	read := captureRecords(t)
	if err := rdb.Get(ctx, "k").Err(); err != nil {
		t.Fatal(err)
	}
	if records := read(); len(records) != 1 || records[0]["error.type"] != "WRONGTYPE" {
		t.Errorf("records = %v, want the LPUSH one", records)
	}
}

type nestedHook struct{ rdb *redis.Client }

func (nestedHook) DialHook(next redis.DialHook) redis.DialHook { return next }
func (nestedHook) ProcessPipelineHook(next redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return next
}
func (h nestedHook) ProcessHook(next redis.ProcessHook) redis.ProcessHook {
	return func(ctx context.Context, cmd redis.Cmder) error {
		if cmd.Name() == "get" {
			_ = h.rdb.LPush(ctx, "k", "x").Err()
		}
		return next(ctx, cmd)
	}
}

type panicHook struct {
	nestedHook
	value any
}

func (h panicHook) ProcessHook(redis.ProcessHook) redis.ProcessHook {
	return func(context.Context, redis.Cmder) error { panic(h.value) }
}

// A panic inside the call is a failure: its text is on the record, not on the
// span (the SDK's End would put it there), and it goes on with its value.
func TestPanicInACall(t *testing.T) {
	for _, value := range []any{errors.New("boom a52"), "boom a52"} {
		exp := installTracer(t, sdktrace.AlwaysSample())
		rdb := instrumented(t, &redis.Options{Addr: miniredis.RunT(t).Addr()})
		rdb.AddHook(panicHook{value: value})
		read := captureRecords(t)
		func() {
			defer func() {
				if r := recover(); r != value {
					t.Errorf("recovered %v, want the value", r)
				}
			}()
			_ = rdb.Get(context.Background(), "k").Err()
		}()
		records := read()
		if len(records) != 1 {
			t.Fatalf("records = %v, want one", records)
		}
		checkRecord(t, records[0], record{text: "boom a52"})
		checkSpans(t, exp.GetSpans(), true, records)
	}
}

// Thousands of calls without a recording span: each works, and a failed one
// still writes one record.
func TestManyCallsWithoutARecordingSpan(t *testing.T) {
	for name, tp := range map[string]trace.TracerProvider{
		"no-op":     noop.NewTracerProvider(),
		"unsampled": sdktrace.NewTracerProvider(sdktrace.WithSampler(sdktrace.NeverSample())),
	} {
		t.Run(name, func(t *testing.T) {
			setProvider(t, tp)
			rdb := instrumented(t, &redis.Options{Addr: miniredis.RunT(t).Addr()})
			ctx := context.Background()
			read := captureRecords(t)
			const n = 3000
			failed := 0
			for i := 0; i < n; i++ {
				if err := rdb.Set(ctx, "k", "v", 0).Err(); err != nil {
					t.Error(err)
					break
				}
				if i%10 == 0 {
					if err := rdb.LPush(ctx, "k", "v").Err(); err == nil || !strings.HasPrefix(err.Error(), "WRONGTYPE") {
						t.Errorf("LPUSH = %v", err)
					}
					failed++
				}
			}
			if records := read(); len(records) != failed {
				t.Errorf("%d records, want %d", len(records), failed)
			}
		})
	}
}

// textVectors are the same in Python (tests/test_a52_redis.py) and Node.js
// (otel-helper-redis/test/records.test.cjs).
var textVectors = [][2]string{
	{"WRONGTYPE Operation against a key holding the wrong kind of value", "WRONGTYPE Operation against a key holding the wrong kind of value"},
	{"READONLY You can't write against a read only replica.", "READONLY You can't write against a read only replica."},
	{"ERR unknown command 'FOO', with args beginning with: 's3' 'it's' ", "ERR unknown command 'FOO', with args beginning with: ?"},
	{"ERR unknown command `FOO`, with args beginning with: `s3`, `x`, ", "ERR unknown command `FOO`, with args beginning with: ?"},
	{"ERR unknown command 'AUTH s3', with args beginning with: ", "ERR unknown command '?', with args beginning with: ?"},
	{"ERR unknown subcommand 's3'. Try CONFIG HELP.", "ERR unknown subcommand '?'. Try CONFIG HELP."},
	{"ERR wrong number of arguments for 'config|set' command", "ERR wrong number of arguments for 'config|set' command"},
	{"NOPERM User bob has no permissions to run the 'get' command", "NOPERM User bob has no permissions to run the 'get' command"},
	{"ERR option 'x' command y's3'", "ERR option '?'"},
	{"ERR Error in ACL SETUSER modifier '>s3's3': Syntax error", "ERR Error in ACL SETUSER modifier '?': Syntax error"},
	{"NOGROUP No such key 's3' or consumer group 's3' in XREADGROUP with GROUP option", "NOGROUP No such key '?' in XREADGROUP with GROUP option"},
	{"redis: can't parse int reply: \"s3\"", "redis: can't parse int reply: \"?\""},
	{"ERR modifier 's3 without an end", "ERR modifier '?'"},
	{"Protocol Error: b's3 s3'", "Protocol Error: b'?'"},
	{"ERR Unknown option given: s3", "ERR Unknown option given: ?"},
	{"ERR Syntax error at offset 4 near s3 s3", "ERR Syntax error at offset 4 near ?"},
	{"ERR Unknown node s3", "ERR Unknown node ?"},
	{"", ""},
}

// credentialVectors are the same in Python (tests/test_a53_aws.py) and Node.js
// (otel-helper/test/credentials.test.cjs).
var credentialVectors = [][2]string{
	{"The specified key does not exist.", "The specified key does not exist."},
	{"The security token included in the request is invalid.", "The security token included in the request is invalid."},
	{"Signature expired: 20261208T000000Z is now earlier than 20261208T001500Z", "Signature expired: 20261208T000000Z is now earlier than 20261208T001500Z"},
	{"token: \"98765\", near: \"= 98765\"", "token: \"98765\", near: \"= 98765\""},
	{"\"https://b.example.com/k?X-Amz-Credential=s3&X-Amz-Signature=s3&x=1\"", "\"https://b.example.com/k?X-Amz-Credential=REDACTED&X-Amz-Signature=REDACTED&x=1\""},
	{"https://b.example.com/k?X%2DAmz%2DSignature=s3&x=1", "https://b.example.com/k?X%2DAmz%2DSignature=REDACTED&x=1"},
	{"x-amz-date:1\nx-amz-security-token:s3/s3+s3==\nhost", "x-amz-date:1\nx-amz-security-token:REDACTED\nhost"},
	{"x-amz-security-token:s3==\\nhost", "x-amz-security-token:REDACTED\\nhost"},
	{"Authorization=AWS4-HMAC-SHA256 Credential=s3/x, SignedHeaders=host, Signature=s3", "Authorization=REDACTED"},
	{"header 'AWS4-HMAC-SHA256 Credential=s3/x, Signature=s3'", "header 'AWS4-HMAC-SHA256 Credential=REDACTED, Signature=REDACTED'"},
	{"{\"SecretAccessKey\": \"s3\", \"SessionToken\":\"s3\"}", "{\"SecretAccessKey\": \"REDACTED\", \"SessionToken\":\"REDACTED\"}"},
	{`{\"SecretAccessKey\": \"s3\", \"SessionToken\":\"s3\"}`, `{\"SecretAccessKey\": \"REDACTED\", \"SessionToken\":\"REDACTED\"}`},
	{`{\\\"SecretAccessKey\\\":\\\"s3\\\"}`, `{\\\"SecretAccessKey\\\":\\\"REDACTED\\\"}`},
	{"<SecretAccessKey>s3</SecretAccessKey><ns:SessionToken a=\"1\">s3 s3", "<SecretAccessKey>REDACTED</SecretAccessKey><ns:SessionToken a=\"1\">REDACTED"},
	{"invalid XML received. Further retries may succeed:\nb'<a>s3</a>'", "invalid XML received. Further retries may succeed: (not shown)"},
	{"Unexpected token 's', \"s3 \"s3\"\" is not valid JSON", "Unexpected token 's', \"?\" is not valid JSON"},
	{"https://example.com/?a?X-Amz-Signature=s3", "https://example.com/?a?X-Amz-Signature=REDACTED"},
	{"aws-secret-access-key=s3 aws-session-token: s3", "aws-secret-access-key=REDACTED aws-session-token: REDACTED"},
	{"the secret access key: s3, the session token = s3", "the secret access key: REDACTED, the session token = REDACTED"},
	{"{&quot;SecretAccessKey&quot;:&quot;s3&quot;,&#34;SessionToken&#34;: &#34;s3&#34;}", "{&quot;SecretAccessKey&quot;:&quot;REDACTED&quot;,&#34;SessionToken&#34;: &#34;REDACTED&#34;}"},
	{"key ASIAEXAMPLEFAKEKEY02 is not valid", "key REDACTED is not valid"},
	{"proxy http://user:s3@proxy.example.com:3128", "proxy http://REDACTED@proxy.example.com:3128"},
	{"proxy http://user:s3@s3@proxy.example.com:3128", "proxy http://REDACTED@proxy.example.com:3128"},
	{"x?%zz=1&amp;Signature=s3", "x?%zz=1&amp;Signature=REDACTED"},
}

func TestRecordText(t *testing.T) {
	for _, v := range textVectors {
		if got := cleanText(v[0]); got != v[1] {
			t.Errorf("cleanText(%q) = %q, want %q", v[0], got, v[1])
		}
	}
	for _, v := range credentialVectors {
		if got := maskCredentials(v[0], false); got != v[1] {
			t.Errorf("maskCredentials(%q) = %q, want %q", v[0], got, v[1])
		}
	}
	if got := cleanText("ERR " + strings.Repeat("é", 100_000)); len(got) > maxRecordText+len(cutMarker) || !strings.HasSuffix(got, "é"+cutMarker) {
		t.Errorf("a long text: %d bytes, end %q", len(got), got[len(got)-40:])
	}
	if got := cleanText("ERR modifier '" + strings.Repeat("s3", 100_000) + "'"); got != "ERR modifier '?'"+cutMarker {
		t.Errorf("a long value: %.80q", got)
	}
	// A URL across either limit, after texts that get shorter: no part of its password stays.
	for _, limit := range []int{maxRecordText, maxScan} {
		for _, filler := range []string{strings.Repeat("a", limit-25), "Signature=" + strings.Repeat("a", limit-35)} {
			if got := cleanText(filler + " https://user:s3cr3tpassword@example.com/"); strings.Contains(got, "s3cr3t") {
				t.Errorf("limit %d: %q", limit, got[len(got)-80:])
			}
		}
	}
	// A quoted body is dropped although the words that tell it are past the limit.
	if got := maskCredentials("Unexpected token, \""+strings.Repeat("s3cr3t ", maxRecordText/4)+"\" is not valid JSON", false); strings.Contains(got, "s3cr3t") {
		t.Errorf("a long quoted body: %.80q", got)
	}
	if got := cleanText("bad \xff\xfe byte"); got != "bad \uFFFD byte" {
		t.Errorf("invalid UTF-8 = %q", got)
	}
}
