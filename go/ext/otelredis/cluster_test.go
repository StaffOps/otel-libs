package otelredis

// The cluster rule (contract design D16, amendment of 2026-12-08): one ERROR
// record if and only if the application's call fails, with the error the
// application gets.

import (
	"context"
	"errors"
	"fmt"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/alicebob/miniredis/v2"
	"github.com/alicebob/miniredis/v2/server"
	"github.com/redis/go-redis/v9"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// scripted answers the next calls of a command with the errors queued for it
// ("" lets the server answer); "*" repeats.
type scripted struct {
	mu      sync.Mutex
	replies map[string][]string
}

func (s *scripted) set(cmd string, replies ...string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.replies = map[string][]string{cmd: replies}
}

func (s *scripted) hook(c *server.Peer, cmd string, _ ...string) bool {
	if cmd == "ASKING" { // miniredis does not know it
		c.WriteOK()
		return true
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	queue := s.replies[cmd]
	if len(queue) == 0 {
		return false
	}
	reply, repeat := strings.CutPrefix(queue[0], "*")
	if !repeat {
		s.replies[cmd] = queue[1:]
	}
	if reply == "" {
		return false
	}
	c.WriteError(reply)
	return true
}

func clusterClient(t *testing.T) (*redis.ClusterClient, *scripted, string) {
	t.Helper()
	srv := miniredis.RunT(t)
	script := &scripted{}
	srv.Server().SetPreHook(script.hook)
	c := redis.NewClusterClient(&redis.ClusterOptions{Addrs: []string{srv.Addr()}, MinRetryBackoff: -1, MaxRetryBackoff: -1})
	t.Cleanup(func() { _ = c.Close() })
	if err := Instrument(c); err != nil {
		t.Fatal(err)
	}
	if err := c.Set(context.Background(), "{a}str", "v", 0).Err(); err != nil {
		t.Fatal(err)
	}
	return c, script, srv.Addr()
}

func TestClusterCalls(t *testing.T) {
	ctx := context.Background()
	const wrongType = "WRONGTYPE Operation against a key holding the wrong kind of value"
	get := func(c *redis.ClusterClient) error { return c.Get(ctx, "{a}str").Err() }
	pipe := func(tx bool, build func(redis.Pipeliner)) func(*redis.ClusterClient) error {
		return func(c *redis.ClusterClient) error {
			run := c.Pipelined
			if tx {
				run = c.TxPipelined
			}
			_, err := run(ctx, func(p redis.Pipeliner) error { build(p); return nil })
			return err
		}
	}
	push := func(p redis.Pipeliner) { p.Set(ctx, "{a}x", "1", 0); p.LPush(ctx, "{a}str", secret) }
	canceled, cancel := context.WithCancel(ctx)
	cancel()
	moved := func(addr string) string { return "MOVED 1 " + addr }
	for _, tc := range []struct {
		name   string
		cmd    string                     // scripted replies: of this command
		script func(addr string) []string // on the node
		run    func(*redis.ClusterClient) error
		ok     bool // the application gets no error
		want   *record
		failed int // ERROR spans
	}{
		{name: "success", run: get, ok: true},
		{name: "missing key", run: func(c *redis.ClusterClient) error { return c.Get(ctx, "{a}missing").Err() }},
		{name: "error reply", run: func(c *redis.ClusterClient) error { return c.LPush(ctx, "{a}str", secret).Err() },
			want: &record{wrongType, "WRONGTYPE"}, failed: 1},
		{name: "MOVED, then a reply", cmd: "GET", script: func(a string) []string { return []string{moved(a)} }, run: get, ok: true, failed: 1},
		{name: "ASK, then a reply", cmd: "GET", script: func(a string) []string { return []string{"ASK 1 " + a} }, run: get, ok: true, failed: 1},
		{name: "TRYAGAIN, then a reply", cmd: "GET", script: func(string) []string { return []string{"TRYAGAIN later"} }, run: get, ok: true},
		{name: "MOVED, then an error", cmd: "LPUSH", script: func(a string) []string { return []string{moved(a)} },
			run:  func(c *redis.ClusterClient) error { return c.LPush(ctx, "{a}str", secret).Err() },
			want: &record{wrongType, "WRONGTYPE"}, failed: 2},
		{name: "redirects run out", cmd: "GET", script: func(a string) []string { return []string{"*" + moved(a)} }, run: get,
			want: &record{"MOVED 1 127.0.0.1:*", "MOVED"}, failed: 4},
		{name: "canceled", run: func(c *redis.ClusterClient) error { return c.Get(canceled, "{a}str").Err() }, failed: 1},
		{name: "pipeline", run: pipe(false, push), want: &record{wrongType, "WRONGTYPE"}, failed: 1},
		{name: "transaction", run: pipe(true, push), want: &record{wrongType, "WRONGTYPE"}, failed: 1},
		{name: "pipeline failure behind redis.Nil", run: pipe(false, func(p redis.Pipeliner) { p.Get(ctx, "{a}missing"); p.LPush(ctx, "{a}str", secret) }),
			want: &record{wrongType, "WRONGTYPE"}, failed: 1},
		{name: "pipeline with a missing key", run: pipe(false, func(p redis.Pipeliner) { p.Get(ctx, "{a}missing"); p.Get(ctx, "{a}str") })},
		{name: "pipeline MOVED, then a reply", cmd: "SET", script: func(a string) []string { return []string{moved(a)} },
			run: pipe(false, func(p redis.Pipeliner) { p.Set(ctx, "{a}x", "1", 0); p.Get(ctx, "{a}str") }), ok: true, failed: 1},
		{name: "pipeline, redirects run out", cmd: "SET", script: func(a string) []string { return []string{"*" + moved(a)} },
			run: pipe(false, func(p redis.Pipeliner) { p.Set(ctx, "{a}x", "1", 0) }), want: &record{"MOVED 1 127.0.0.1:*", "MOVED"}, failed: 4},
	} {
		for _, sampled := range []bool{true, false} {
			t.Run(fmt.Sprintf("%s/sampled=%v", tc.name, sampled), func(t *testing.T) {
				sampler := sdktrace.NeverSample()
				if sampled {
					sampler = sdktrace.AlwaysSample()
				}
				exp := installTracer(t, sampler)
				c, script, addr := clusterClient(t)
				if tc.cmd != "" {
					script.set(tc.cmd, tc.script(addr)...)
				}
				time.Sleep(20 * time.Millisecond) // the client's own look at the topology
				exp.Reset()
				read := captureRecords(t)
				err := tc.run(c)
				records := read()
				if (err == nil) != tc.ok {
					t.Fatalf("err = %v", err)
				}
				if tc.want == nil && len(records) != 0 || tc.want != nil && len(records) != 1 {
					t.Fatalf("%d records for %v: %v", len(records), err, records)
				}
				failed := map[string]string{} // span_id → exception.type
				for _, s := range exp.GetSpans() {
					if s.Status.Code == codes.Error && s.Name != "CLIENT" { // the handshake of a connection
						failed[s.SpanContext.SpanID().String()] = s.Events[0].Attributes[0].Value.AsString()
					}
				}
				if tc.want != nil {
					r := records[0]
					checkRecord(t, r, *tc.want)
					if stack, _ := r["exception.stacktrace"].(string); !strings.HasPrefix(strings.Split(stack, "\n")[1], "github.com/redis/go-redis/") {
						t.Errorf("first frame = %q, want go-redis", strings.Split(stack, "\n")[1])
					}
					if id, _ := r["span_id"].(string); sampled && failed[id] != r["exception.type"] {
						t.Errorf("the record is not in the span of the attempt that had the error: %v, %v", r["span_id"], failed)
					}
				}
				if sampled && tc.name != "TRYAGAIN, then a reply" && len(failed) != tc.failed {
					t.Errorf("%d ERROR spans, want %d", len(failed), tc.failed)
				}
			})
		}
	}
}

// No node to ask: there is no span, and the call still writes its record.
func TestClusterWithoutANode(t *testing.T) {
	installTracer(t, sdktrace.AlwaysSample())
	c := redis.NewClusterClient(&redis.ClusterOptions{Addrs: []string{refusedAddr(t)}, MaxRedirects: -1, DialerRetries: 1})
	t.Cleanup(func() { _ = c.Close() })
	if err := Instrument(c); err != nil {
		t.Fatal(err)
	}
	read := captureRecords(t)
	err := c.Get(context.Background(), "k").Err()
	if records := read(); err == nil || len(records) != 1 {
		t.Fatalf("err = %v, records = %v, want one", err, records)
	}
}

func TestRingCalls(t *testing.T) {
	exp := installTracer(t, sdktrace.AlwaysSample())
	srv := miniredis.RunT(t)
	script := &scripted{}
	srv.Server().SetPreHook(script.hook)
	c := redis.NewRing(&redis.RingOptions{Addrs: map[string]string{"a": srv.Addr()}, MinRetryBackoff: -1, MaxRetryBackoff: -1})
	t.Cleanup(func() { _ = c.Close() })
	if err := Instrument(c); err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	_ = c.Set(ctx, "str", "v", 0).Err()
	for name, run := range map[string]func() error{
		"command": func() error { return c.LPush(ctx, "str", secret).Err() },
		"pipeline": func() error {
			_, err := c.Pipelined(ctx, func(p redis.Pipeliner) error { p.Get(ctx, "no"); p.LPush(ctx, "str", secret); return nil })
			return err
		},
	} {
		exp.Reset()
		read := captureRecords(t)
		err := run()
		if records := read(); err == nil || len(records) != 1 || records[0]["error.type"] != "WRONGTYPE" {
			t.Errorf("%s: err = %v, records = %v", name, err, records)
		}
	}
}

// ClusterClient.Watch cannot be hooked: the redirect it follows writes no record.
func TestClusterWatchFollowsARedirect(t *testing.T) {
	installTracer(t, sdktrace.AlwaysSample())
	c, script, addr := clusterClient(t)
	ctx := context.Background()
	script.set("WATCH", "MOVED 1 "+addr)
	read := captureRecords(t)
	err := c.Watch(ctx, func(tx *redis.Tx) error { return tx.Get(ctx, "{a}str").Err() }, "{a}str")
	if records := read(); err != nil || len(records) != 0 {
		t.Errorf("err = %v, records = %v, want none", err, records)
	}
	// A failure inside it is an ordinary one.
	read = captureRecords(t)
	err = c.Watch(ctx, func(tx *redis.Tx) error { return tx.LPush(ctx, "{a}str", "x").Err() }, "{a}str")
	if records := read(); err == nil || len(records) != 1 {
		t.Errorf("err = %v, records = %v, want one", err, records)
	}
}

func TestClusterCallKeepsTheLastAttempts(t *testing.T) {
	c := &clusterCall{}
	for i := 0; i < 10*maxAttempts; i++ {
		c.failed(context.Background(), errors.New(strconv.Itoa(i)))
	}
	if len(c.attempts) != maxAttempts || c.attempts[maxAttempts-1].err.Error() != strconv.Itoa(10*maxAttempts-1) {
		t.Errorf("%d attempts kept, last %v", len(c.attempts), c.attempts[len(c.attempts)-1].err)
	}
}

// code.* names the application's line, not a hook of this module.
func TestCallerAttributes(t *testing.T) {
	_, thisFile, _, _ := runtime.Caller(0)
	for _, kind := range []string{"client", "cluster"} {
		t.Run(kind, func(t *testing.T) {
			exp := installTracer(t, sdktrace.AlwaysSample())
			srv := miniredis.RunT(t)
			ctx := context.Background()
			var c redis.UniversalClient = redis.NewClient(&redis.Options{Addr: srv.Addr()})
			if kind == "cluster" {
				c = redis.NewClusterClient(&redis.ClusterOptions{Addrs: []string{srv.Addr()}})
			}
			t.Cleanup(func() { _ = c.Close() })
			if err := Instrument(c); err != nil {
				t.Fatal(err)
			}
			_ = c.Set(ctx, "k", "v", 0).Err()
			_, _ = c.TxPipelined(ctx, func(p redis.Pipeliner) error { p.Get(ctx, "k"); return nil })
			seen := 0
			for _, s := range exp.GetSpans() {
				set := attribute.NewSet(s.Attributes...)
				file, ok := set.Value("code.filepath")
				if !ok {
					continue
				}
				line, _ := set.Value("code.lineno")
				function, _ := set.Value("code.function")
				if isOwnFile(file.AsString()) {
					t.Errorf("%s names %s:%d", s.Name, file.AsString(), line.AsInt64())
				}
				if s.Name == "SET" || s.Name == "MULTI GET EXEC" || s.Name == "HELLO" && kind == "client" {
					seen++
					if file.AsString() != thisFile || line.AsInt64() == 0 || !strings.Contains(function.AsString(), "TestCallerAttributes") {
						t.Errorf("%s: %s:%d %s, want the test", s.Name, file.AsString(), line.AsInt64(), function.AsString())
					}
				}
			}
			if seen < 2 {
				t.Errorf("%d spans checked", seen)
			}
		})
	}
}

// The client looks at the topology on its own, in the background and from node
// to node; a call that needs it reports the failure.
func TestClusterTopologyWritesNoRecord(t *testing.T) {
	exp := installTracer(t, sdktrace.AlwaysSample())
	c, script, _ := clusterClient(t)
	script.set("CLUSTER", "*ERR no topology")
	read := captureRecords(t)
	c.ReloadState(context.Background())
	failed := func() bool {
		for _, s := range exp.GetSpans() {
			if s.Name == "CLUSTER SLOTS" && s.Status.Code == codes.Error {
				return true
			}
		}
		return false
	}
	for i := 0; i < 200 && !failed(); i++ {
		time.Sleep(10 * time.Millisecond)
	}
	if records := read(); !failed() || len(records) != 0 {
		t.Errorf("topology failed = %v, records = %v, want none", failed(), records)
	}
}

// bombHook panics on GET once on is set: a hook of the application.
type bombHook struct {
	on    *atomic.Bool
	value any
}

func (bombHook) DialHook(next redis.DialHook) redis.DialHook { return next }
func (h bombHook) ProcessHook(next redis.ProcessHook) redis.ProcessHook {
	return func(ctx context.Context, cmd redis.Cmder) error {
		if h.on.Load() && cmd.Name() == "get" {
			panic(h.value)
		}
		return next(ctx, cmd)
	}
}
func (h bombHook) ProcessPipelineHook(next redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return func(ctx context.Context, cmds []redis.Cmder) error {
		if h.on.Load() {
			panic(h.value)
		}
		return next(ctx, cmds)
	}
}

// A panic inside a call has one record and goes on with its own value, also
// when it is in the cluster client's hooks and no node has a span.
func TestPanicInAClusterCall(t *testing.T) {
	ctx := context.Background()
	type value struct{ s string }
	for _, kind := range []string{"cluster", "ring"} {
		for _, where := range []string{"node", "client"} {
			for _, call := range []string{"command", "pipeline"} {
				if where == "node" && call == "pipeline" {
					continue // go-redis runs it in a goroutine of its own: the process ends
				}
				t.Run(kind+"/"+where+"/"+call, func(t *testing.T) {
					exp := installTracer(t, sdktrace.AlwaysSample())
					srv := miniredis.RunT(t)
					hook := bombHook{on: &atomic.Bool{}, value: value{"boom"}}
					var c redis.UniversalClient = redis.NewClusterClient(&redis.ClusterOptions{Addrs: []string{srv.Addr()}})
					if kind == "ring" {
						c = redis.NewRing(&redis.RingOptions{Addrs: map[string]string{"a": srv.Addr()}})
					}
					t.Cleanup(func() { _ = c.Close() })
					if err := Instrument(c); err != nil {
						t.Fatal(err)
					}
					if where == "node" {
						_ = c.Set(ctx, "k", "v", 0).Err()
						each := func(_ context.Context, n *redis.Client) error { n.AddHook(hook); return nil }
						switch x := c.(type) {
						case *redis.Ring:
							_ = x.ForEachShard(ctx, each)
						case *redis.ClusterClient:
							_ = x.ForEachShard(ctx, each)
						}
					} else {
						c.AddHook(hook)
					}
					if err := c.Set(ctx, "k", "v", 0).Err(); err != nil {
						t.Fatal(err)
					}
					hook.on.Store(true)
					exp.Reset()
					read := captureRecords(t)
					var got any
					func() {
						defer func() { got = recover() }()
						if call == "command" {
							c.Get(ctx, "k")
						} else {
							_, _ = c.Pipelined(ctx, func(p redis.Pipeliner) error { p.Get(ctx, "k"); return nil })
						}
					}()
					records := read()
					if got != hook.value {
						t.Errorf("recovered %v, want the panic's own value", got)
					}
					if len(records) != 1 || records[0]["msg"] != "{boom}" || records[0]["exception.type"] != "otelredis.value" {
						t.Errorf("records = %v, want one", records)
					}
				})
			}
		}
	}
}

// otherClientHook uses another client with the context of a call.
type otherClientHook struct{ use func(context.Context) }

func (otherClientHook) DialHook(next redis.DialHook) redis.DialHook { return next }
func (h otherClientHook) ProcessHook(next redis.ProcessHook) redis.ProcessHook {
	return func(ctx context.Context, cmd redis.Cmder) error {
		if cmd.Name() == "get" {
			h.use(ctx)
		}
		return next(ctx, cmd)
	}
}
func (otherClientHook) ProcessPipelineHook(next redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return next
}

// The state of a call belongs to its client: another client used inside it
// (a hook of the application) writes its own record.
func TestAnotherClientInsideACall(t *testing.T) {
	ctx := context.Background()
	for _, kind := range []string{"client", "cluster"} {
		t.Run(kind, func(t *testing.T) {
			installTracer(t, sdktrace.AlwaysSample())
			outer, _, addr := clusterClient(t)
			inner, _, _ := clusterClient(t)
			var other redis.UniversalClient = inner
			if kind == "client" {
				other = instrumented(t, &redis.Options{Addr: miniredis.RunT(t).Addr()})
				_ = other.Set(ctx, "{a}str", "v", 0).Err()
			}
			outers := []interface {
				redis.UniversalClient
				AddHook(redis.Hook)
			}{outer, instrumented(t, &redis.Options{Addr: addr})}
			hook := otherClientHook{func(ctx context.Context) {
				_ = other.LPush(ctx, "{a}str", "x").Err()
				_ = other.Do(ctx, "client", "nosuch").Err() // not a handshake: the application's
			}}
			for _, c := range outers {
				_ = c.Set(ctx, "{a}str", "v", 0).Err()
				c.AddHook(hook)
				read := captureRecords(t)
				err := c.Get(ctx, "{a}str").Err()
				if records := read(); err != nil || len(records) != 2 {
					t.Errorf("%T: err = %v, %d records %v, want the two of the other client", c, err, len(records), records)
				}
			}
		})
	}
}

// The record of an error that no attempt had is in the span of the last one,
// and an attempt may still fail while the call ends (run with -race).
func TestFinishUsesTheLastAttempt(t *testing.T) {
	installTracer(t, sdktrace.AlwaysSample())
	tracer := otel.Tracer("t")
	first, _ := tracer.Start(context.Background(), "first")
	last, span := tracer.Start(context.Background(), "last")
	c := &clusterCall{}
	c.failed(first, errors.New("a"))
	c.failed(last, errors.New("b"))
	read := captureRecords(t)
	c.finish(context.Background(), errors.New("aggregated"))
	if records := read(); len(records) != 1 || records[0]["span_id"] != span.SpanContext().SpanID().String() {
		t.Errorf("records = %v, want one in the last attempt's span", records)
	}

	read = captureRecords(t)
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		for i := 0; i < 2*maxAttempts; i++ {
			c.failed(first, errors.New("late"))
		}
	}()
	c.finish(context.Background(), errors.New("aggregated"))
	wg.Wait()
	if records := read(); len(records) != 1 {
		t.Errorf("%d records, want one", len(records))
	}
}
