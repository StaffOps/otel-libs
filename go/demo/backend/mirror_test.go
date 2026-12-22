package main

import (
	"context"
	"errors"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	otelcodes "go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"

	demov1 "github.com/staffops/otel-libs/go/demo/gen/otellibs/demo/v1"
)

// fakeMirror stands in for MongoDB: block waits for the bound, err is a
// server that is down.
type fakeMirror struct {
	mu       sync.Mutex
	calls    []string
	spans    []trace.SpanContext
	deadline []bool
	block    bool
	err      error
}

func (m *fakeMirror) record(ctx context.Context, call string) error {
	m.mu.Lock()
	m.calls = append(m.calls, call)
	m.spans = append(m.spans, trace.SpanContextFromContext(ctx))
	_, ok := ctx.Deadline()
	m.deadline = append(m.deadline, ok)
	m.mu.Unlock()
	if m.block {
		<-ctx.Done()
		return ctx.Err()
	}
	return m.err
}

func (m *fakeMirror) Upsert(ctx context.Context, o orderRow) error {
	return m.record(ctx, "update "+o.ID+" "+o.Customer)
}

func (m *fakeMirror) Find(ctx context.Context, id string) error { return m.record(ctx, "find "+id) }

func placeOK(t *testing.T, f *fixture) {
	t.Helper()
	resp, err := f.svc.PlaceOrder(context.Background(), &demov1.PlaceOrderRequest{OrderId: "ok-7", Customer: "c", Amount: 11, Scenario: "ok"})
	if err != nil || resp.GetOrderId() != "ok-7" {
		t.Fatalf("the order must succeed whatever MongoDB does: %v, %v", resp, err)
	}
	s := f.spans.Ended()[0]
	if s.Name() != "demo.order.process" || s.Status().Code != otelcodes.Unset {
		t.Errorf("demo.order.process status = %v, want Unset", s.Status())
	}
	if r := f.stdout.Records(); len(r) != 0 {
		t.Errorf("a mirror failure writes no demo failure record: %v", r)
	}
	if got := f.points(t); got["ok/ok/"] != 1 || len(got) != 1 {
		t.Errorf("metric points = %v", got)
	}
}

func TestMirrorUpsertsThenFindsInsideTheProcessSpan(t *testing.T) {
	f := newFixture(t)
	m := &fakeMirror{}
	f.svc.mirror = m
	placeOK(t, f)
	if strings.Join(m.calls, ",") != "update ok-7 c,find ok-7" {
		t.Errorf("mirror calls = %v (after PostgreSQL: %v)", m.calls, f.store.calls)
	}
	process := f.spans.Ended()[0].SpanContext().SpanID()
	for i, sc := range m.spans {
		if sc.SpanID() != process || !m.deadline[i] {
			t.Errorf("call %d must run under demo.order.process with the bound", i)
		}
	}
	for _, r := range f.logs.Records() {
		if r.Level == slog.LevelWarn {
			t.Errorf("success writes no WARN: %+v", r)
		}
	}
}

func TestMirrorFailureIsOneWarning(t *testing.T) {
	for name, m := range map[string]*fakeMirror{
		"server down": {err: errors.New("server selection error: context deadline exceeded")},
		"timeout":     {block: true},
	} {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			f.svc.mirror = m
			f.svc.mirrorBound = 20 * time.Millisecond
			start := time.Now()
			placeOK(t, f)
			if time.Since(start) > 2*time.Second {
				t.Errorf("the copy must end at its bound")
			}
			if len(m.calls) != 1 {
				t.Errorf("find must not run after a failed update: %v", m.calls)
			}
			var warns int
			for _, r := range f.logs.Records() {
				if r.Level != slog.LevelWarn {
					continue
				}
				warns++
				if r.Message != "order not mirrored to MongoDB" || r.Attrs["db.system.name"] != "mongodb" || r.Attrs["error.type"] == "" {
					t.Errorf("warning = %+v", r)
				}
				if r.SpanContext.SpanID() != f.spans.Ended()[0].SpanContext().SpanID() {
					t.Error("the WARN record must be in demo.order.process")
				}
			}
			if warns != 1 {
				t.Errorf("WARN records = %d, want 1", warns)
			}
		})
	}
}

func TestMirrorFindFailureIsOneWarning(t *testing.T) {
	f := newFixture(t)
	m := &findFails{}
	f.svc.mirror = m
	placeOK(t, f)
	if n := countWarn(f); n != 1 {
		t.Errorf("WARN records = %d, want 1", n)
	}
}

type findFails struct{ fakeMirror }

func (m *findFails) Find(context.Context, string) error { return errors.New("no documents") }

func countWarn(f *fixture) int {
	n := 0
	for _, r := range f.logs.Records() {
		if r.Level == slog.LevelWarn {
			n++
		}
	}
	return n
}

func TestMirrorOnlyForOKOrders(t *testing.T) {
	f := newFixture(t)
	m := &fakeMirror{}
	f.svc.mirror = m
	_, _ = f.svc.PlaceOrder(context.Background(), &demov1.PlaceOrderRequest{OrderId: "x", Amount: 5000, Scenario: "business_error"})
	_, _ = f.svc.PlaceOrder(context.Background(), &demov1.PlaceOrderRequest{OrderId: "y", Amount: 5, Scenario: "db_error"})
	if len(m.calls) != 0 {
		t.Errorf("only ok orders are copied: %v", m.calls)
	}
}

func TestMirrorBoundIsOneSecond(t *testing.T) {
	if mirrorBound != time.Second {
		t.Errorf("mirrorBound = %v, MG-D10 sets 1 s", mirrorBound)
	}
	// A zero field uses the constant.
	f := newFixture(t)
	m := &fakeMirror{}
	f.svc.mirror = m
	placeOK(t, f)
	if len(m.deadline) != 2 || !m.deadline[0] {
		t.Errorf("calls = %v", m.calls)
	}
}
