package otelredis

// specs/semconv-v1.45 SM15 (design SV-D12): database spans per API call.

import (
	"context"
	"errors"
	"fmt"
	"net"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/alicebob/miniredis/v2"
	"github.com/redis/go-redis/v9"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

// spanCount is what one call exported: the CLIENT spans by name, how many of
// them failed, and the records written.
type spanCount struct {
	names   []string
	failed  int
	records int
}

func (c spanCount) String() string {
	return fmt.Sprintf("spans=%d %v failed=%d records=%d", len(c.names), c.names, c.failed, c.records)
}

// TestSV12SpansPerCall measures, for SV12 (one database span per API call),
// the spans go-redis and redisotel export for one call of the application:
// a first call on a new connection, a warm call, a failed call, a call that
// go-redis retries after a LOADING reply (MaxRetries 1), and a refused dial.
func TestSV12SpansPerCall(t *testing.T) {
	cases := []struct {
		name string
		opts func(addr string) *redis.Options
		prep func(*testing.T, *miniredis.Miniredis, *scripted, *redis.Client)
		run  func(context.Context, *redis.Client) error
		fail bool
		want want12
	}{
		{"first call", func(a string) *redis.Options { return &redis.Options{Addr: a} }, nil,
			func(ctx context.Context, c *redis.Client) error { return c.Set(ctx, "sv12", "v", 0).Err() }, false,
			// Q15: the handshake runs in the command and is dropped, the command succeeded
			// (round 1: "connect HELLO CLIENT CLIENT SET", two failed: miniredis refuses both
			// CLIENT commands). The dial runs in go-redis's own goroutine with
			// context.Background() (pool.go queuedNewConn), outside any command: exported.
			want12{"connect SET", 0, 0}},
		{"first call fails", func(a string) *redis.Options { return &redis.Options{Addr: a} },
			func(t *testing.T, m *miniredis.Miniredis, _ *scripted, _ *redis.Client) {
				if _, err := m.Lpush("sv12-list", "x"); err != nil {
					t.Fatal(err)
				}
			},
			func(ctx context.Context, c *redis.Client) error { return c.Get(ctx, "sv12-list").Err() }, true,
			// Q15: the command failed, so its connection spans are exported with their errors;
			// only the command has a record.
			want12{"connect HELLO CLIENT CLIENT GET", 3, 1}},
		{"warm call", func(a string) *redis.Options { return &redis.Options{Addr: a} },
			func(t *testing.T, _ *miniredis.Miniredis, _ *scripted, c *redis.Client) {
				if err := c.Ping(context.Background()).Err(); err != nil {
					t.Fatal(err)
				}
			},
			func(ctx context.Context, c *redis.Client) error { return c.Set(ctx, "sv12", "v", 0).Err() }, false, want12{"SET", 0, 0}},
		{"failed call", func(a string) *redis.Options { return &redis.Options{Addr: a} },
			func(t *testing.T, m *miniredis.Miniredis, _ *scripted, c *redis.Client) {
				if err := c.LPush(context.Background(), "sv12-list", "x").Err(); err != nil {
					t.Fatal(err)
				}
			},
			func(ctx context.Context, c *redis.Client) error { return c.Get(ctx, "sv12-list").Err() }, true, want12{"GET", 1, 1}},
		{"retried call", func(a string) *redis.Options {
			return &redis.Options{Addr: a, MaxRetries: 1, MinRetryBackoff: -1, MaxRetryBackoff: -1}
		},
			func(t *testing.T, _ *miniredis.Miniredis, s *scripted, c *redis.Client) {
				if err := c.Ping(context.Background()).Err(); err != nil {
					t.Fatal(err)
				}
				s.set("GET", "LOADING Redis is loading the dataset in memory")
			},
			func(ctx context.Context, c *redis.Client) error { return c.Get(ctx, "sv12").Err() }, false, want12{"GET", 0, 0}},
		{"retried call, every attempt fails", func(a string) *redis.Options {
			return &redis.Options{Addr: a, MaxRetries: 1, MinRetryBackoff: -1, MaxRetryBackoff: -1}
		},
			func(t *testing.T, _ *miniredis.Miniredis, s *scripted, c *redis.Client) {
				if err := c.Ping(context.Background()).Err(); err != nil {
					t.Fatal(err)
				}
				s.set("GET", "*LOADING Redis is loading the dataset in memory")
			},
			func(ctx context.Context, c *redis.Client) error { return c.Get(ctx, "sv12").Err() }, true, want12{"GET", 1, 1}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := miniredis.RunT(t)
			script := &scripted{}
			srv.Server().SetPreHook(script.hook)
			if err := srv.Set("sv12", "v"); err != nil {
				t.Fatal(err)
			}
			exp := installTracer(t, sdktrace.AlwaysSample())
			rdb := instrumented(t, tc.opts(srv.Addr()))
			if tc.prep != nil {
				tc.prep(t, srv, script, rdb)
			}
			exp.Reset()
			read := captureRecords(t)
			err := tc.run(context.Background(), rdb)
			records := read()
			if (err != nil && err != redis.Nil) != tc.fail {
				t.Fatalf("error = %v, want failed=%v", err, tc.fail)
			}
			got := spanCount{records: len(records)}
			for _, s := range exp.GetSpans() {
				if s.SpanKind != trace.SpanKindClient {
					continue
				}
				got.names = append(got.names, s.Name)
				if s.Status.Code == codes.Error {
					got.failed++
				}
			}
			t.Logf("SV12TABLE|go redisotel|%s|%s", tc.name, got)
			if want := tc.want; strings.Join(got.names, " ") != want.names || got.failed != want.failed || got.records != want.records {
				t.Errorf("SV12: %s; want %q failed=%d records=%d", got, want.names, want.failed, want.records)
			}
		})
	}
	t.Run("refused dial", func(t *testing.T) {
		exp := installTracer(t, sdktrace.AlwaysSample())
		rdb := instrumented(t, &redis.Options{Addr: refusedAddr(t), MaxRetries: 1, MinRetryBackoff: -1, MaxRetryBackoff: -1})
		read := captureRecords(t)
		err := rdb.Get(context.Background(), "k").Err()
		records := read()
		if err == nil {
			t.Fatal("want a dial error")
		}
		got := spanCount{records: len(records)}
		for _, s := range exp.GetSpans() {
			got.names = append(got.names, s.Name)
			if s.Status.Code == codes.Error {
				got.failed++
			}
		}
		t.Logf("SV12TABLE|go redisotel|refused dial|%s", got)
		// The dials (five per attempt, go-redis DialerRetries) run outside the command and
		// are exported, each ERROR; one record, the command's.
		connects, commands := 0, 0
		for _, s := range exp.GetSpans() {
			switch s.Name {
			case "connect":
				connects++
				if s.Status.Code != codes.Error {
					t.Errorf("SV12: a dial span is %v", s.Status)
				}
			case "GET":
				commands++
			}
		}
		if connects < 1 || commands != 1 || connects+commands != len(got.names) || got.records != 1 {
			t.Errorf("SV12: %s; want failed dials, one GET and one record", got)
		}
	})
	t.Run("first call on a real server", func(t *testing.T) {
		for _, tc := range targets(t)[1:] {
			exp := installTracer(t, sdktrace.AlwaysSample())
			rdb := instrumented(t, &redis.Options{Addr: tc.addr, Password: tc.password})
			read := captureRecords(t)
			if err := rdb.Set(context.Background(), "sv12-go", "v", 0).Err(); err != nil {
				t.Fatal(err)
			}
			got := spanCount{records: len(read())}
			for _, s := range exp.GetSpans() {
				got.names = append(got.names, s.Name)
				if s.Status.Code == codes.Error {
					got.failed++
				}
			}
			t.Logf("SV12TABLE|go redisotel|first call, %s|%s", tc.name, got)
			// Q15: the command succeeded, so its handshake (round 1: "connect CLIENT
			// CLIENT SET", Redis 7.4 refusing one optional CLIENT command) is dropped;
			// the dial is outside the command and exported (review round 2, M1).
			if want := "connect SET"; strings.Join(got.names, " ") != want || got.failed != 0 || got.records != 0 {
				t.Errorf("SV12: %s; want %q", got, want)
			}
		}
	})
}

// want12 is what SV12's measurement found for one call (SM15, 2026-12-09).
type want12 struct {
	names   string
	failed  int
	records int
}

// TestSV12DeferredConnectionSpans checks SV12's deferral (Q15) on its own: a
// command keeps at most maxDeferred ended spans, the oldest ended one leaving
// first, and never drops one that has not ended; an exported span replays what
// was done to it with the start time it had; a dropped one ignores later calls;
// a span exported before it ends gets the rest live.
func TestSV12DeferredConnectionSpans(t *testing.T) {
	exp := installTracer(t, sdktrace.AlwaysSample())
	tracer := otel.GetTracerProvider().Tracer("sm15")
	c := &call{command: true}
	starter := func(name string) func(time.Time) trace.Span {
		return func(at time.Time) trace.Span {
			_, s := tracer.Start(context.Background(), name, trace.WithTimestamp(at))
			return s
		}
	}
	for i := 0; i < maxDeferred+3; i++ {
		d := c.deferSpan(context.Background(), starter(fmt.Sprintf("connect-%d", i)))
		d.SetStatus(codes.Error, "")
		d.End()
	}
	c.settleDeferred(true)
	spans := exp.GetSpans()
	if len(spans) != maxDeferred || spans[0].Name != "connect-3" || spans[0].Status.Code != codes.Error {
		t.Fatalf("SV12: %d spans, first %q %v; want %d from connect-3", len(spans), spans[0].Name, spans[0].Status, maxDeferred)
	}
	exp.Reset()

	// Spans that have not ended are never dropped, past the cap too.
	var open []trace.Span
	for i := 0; i < maxDeferred+2; i++ {
		open = append(open, c.deferSpan(context.Background(), starter("open")))
	}
	c.settleDeferred(true)
	for _, d := range open {
		d.End()
	}
	if n := len(exp.GetSpans()); n != maxDeferred+2 {
		t.Errorf("SV12: %d spans exported, want every unended one (%d)", n, maxDeferred+2)
	}
	exp.Reset()

	dropped := c.deferSpan(context.Background(), starter("dropped"))
	if !dropped.IsRecording() {
		t.Error("a pending span records")
	}
	c.settleDeferred(false)
	dropped.SetAttributes(attribute.Int("late", 1))
	dropped.End()
	if dropped.IsRecording() || len(exp.GetSpans()) != 0 {
		t.Errorf("SV12: a dropped span is exported or recording")
	}

	live := c.deferSpan(context.Background(), starter("live"))
	live.SetName("HELLO")
	live.AddEvent("e")
	live.RecordError(errors.New("x"))
	live.AddLink(trace.Link{})
	c.settleDeferred(true)
	live.SetAttributes(attribute.Int("after", 1))
	live.End()
	live.End()
	got := exp.GetSpans()
	if len(got) != 1 || got[0].Name != "HELLO" || len(got[0].Events) != 2 || len(got[0].Attributes) != 1 {
		t.Fatalf("SV12: replayed span %+v", got)
	}
	if !live.SpanContext().Equal(got[0].SpanContext) || !live.SpanContext().IsValid() {
		t.Error("the span context is the real span's once exported")
	}
}

// TestSV12ConnectionWorkOutsideACommand: a dial no command waits for — the
// pool's background fill (MinIdleConns) and a Pub/Sub connection — is
// exported at once with its error, as before the deferral (review round 2, M1).
func TestSV12ConnectionWorkOutsideACommand(t *testing.T) {
	t.Run("MinIdleConns", func(t *testing.T) {
		srv := miniredis.RunT(t)
		var failDial atomic.Bool
		var d net.Dialer
		exp := installTracer(t, sdktrace.AlwaysSample())
		rdb := instrumented(t, &redis.Options{Addr: srv.Addr(), MinIdleConns: 2, DialerRetries: 1,
			Dialer: func(ctx context.Context, network, addr string) (net.Conn, error) {
				if failDial.Load() {
					return nil, errors.New("sv12: background dial fails")
				}
				return d.DialContext(ctx, network, addr)
			}})
		deadline := time.Now().Add(5 * time.Second)
		for (rdb.PoolStats().IdleConns < 2 || rdb.PoolStats().TotalConns < 2) && time.Now().Before(deadline) {
			time.Sleep(10 * time.Millisecond)
		}
		time.Sleep(50 * time.Millisecond)
		failDial.Store(true)
		read := captureRecords(t)
		// The command takes an idle connection; the pool refills in the background and fails.
		// (If the idle connections were not ready yet the command dials itself and fails: its
		// dial is outside the command as well, so the span is exported either way.)
		pingErr := rdb.Ping(context.Background()).Err()
		t.Logf("ping: %v", pingErr)
		failedDial := func() bool {
			for _, s := range exp.GetSpans() {
				if s.Name == "connect" && s.Status.Code == codes.Error {
					return true
				}
			}
			return false
		}
		for !failedDial() && time.Now().Before(deadline) {
			time.Sleep(10 * time.Millisecond)
		}
		records := read()
		if !failedDial() {
			t.Fatalf("SV12: spans %v; want the background fill's ERROR connect", spanNames(exp.GetSpans()))
		}
		if pingErr == nil && len(records) != 0 {
			t.Errorf("records = %d, want none (a dial of go-redis's own, as before)", len(records))
		}
	})
	t.Run("Subscribe", func(t *testing.T) {
		exp := installTracer(t, sdktrace.AlwaysSample())
		rdb := instrumented(t, &redis.Options{Addr: refusedAddr(t), DialerRetries: 1})
		sub := rdb.Subscribe(context.Background(), "sv12")
		_, err := sub.Receive(context.Background())
		_ = sub.Close()
		if err == nil {
			t.Fatal("want a dial error")
		}
		spans := exp.GetSpans()
		failed := 0
		for _, s := range spans {
			if s.Name == "connect" && s.Status.Code == codes.Error {
				failed++
			}
		}
		if failed == 0 {
			t.Errorf("SV12: Pub/Sub spans %v; want an ERROR connect", spanNames(spans))
		}
	})
}

func spanNames(spans tracetest.SpanStubs) []string {
	var out []string
	for _, s := range spans {
		out = append(out, s.Name)
	}
	return out
}

// TestSV12ConnectionSpansBelongToTheirCommand: two goroutines on one client,
// each on a new connection whose handshake it holds. A blocks in BLPOP; B ends
// first. B's success does not drop A's handshake and B's failure does not
// export it; A's own outcome decides it (review round 2, M2). Run with -race.
func TestSV12ConnectionSpansBelongToTheirCommand(t *testing.T) {
	for _, tc := range []struct {
		name           string
		aFails, bFails bool
	}{
		{"A fails, B succeeds", true, false},
		{"A succeeds, B fails", false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			srv := miniredis.RunT(t)
			if _, err := srv.Lpush("sv12-list", "x"); err != nil {
				t.Fatal(err)
			}
			exp := installTracer(t, sdktrace.AlwaysSample())
			rdb := instrumented(t, &redis.Options{Addr: srv.Addr(), MaxRetries: -1, ContextTimeoutEnabled: true})
			read := captureRecords(t)
			aErr := make(chan error, 1)
			go func() {
				if tc.aFails { // a deadline while it waits
					ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
					defer cancel()
					aErr <- rdb.BLPop(ctx, 0, "sv12-wait").Err()
					return
				}
				err := rdb.BLPop(context.Background(), 300*time.Millisecond, "sv12-wait").Err()
				if errors.Is(err, redis.Nil) {
					err = nil
				}
				aErr <- err
			}()
			time.Sleep(50 * time.Millisecond) // A holds its connection
			var bErr error
			if tc.bFails {
				bErr = rdb.Get(context.Background(), "sv12-list").Err()
			} else {
				bErr = rdb.Set(context.Background(), "k", "v", 0).Err()
			}
			errA := <-aErr
			read()
			if (errA != nil) != tc.aFails || (bErr != nil) != tc.bFails {
				t.Fatalf("A error %v, B error %v", errA, bErr)
			}
			hello := 0
			for _, s := range exp.GetSpans() {
				if s.Name == "HELLO" {
					hello++
				}
			}
			t.Logf("SV12TABLE|go redisotel|two goroutines, %s|spans=%v", tc.name, spanNames(exp.GetSpans()))
			// Exactly the failed command's handshake: per client, B's success would have
			// dropped A's (0) and B's failure exported both (2).
			if hello != 1 {
				t.Errorf("SV12: %d HELLO spans %v; want the failed command's one", hello, spanNames(exp.GetSpans()))
			}
		})
	}
}
