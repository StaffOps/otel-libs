package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	"github.com/staffops/otel-libs/go/demo/internal/demotest"
	"github.com/twmb/franz-go/pkg/kerr"
	otelcodes "go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
)

// fakeSender is one messaging hop: it keeps what it was sent and the span
// current in the send's context; block waits for the context (a stalled
// broker), hang ignores it.
type fakeSender struct {
	mu     sync.Mutex
	bodies []string
	spans  []trace.SpanContext
	ctxs   []context.Context
	err    error
	block  bool
	hang   chan struct{}
}

func (s *fakeSender) Send(ctx context.Context, body []byte) error {
	s.mu.Lock()
	s.bodies = append(s.bodies, string(body))
	s.spans = append(s.spans, trace.SpanContextFromContext(ctx))
	s.ctxs = append(s.ctxs, ctx)
	s.mu.Unlock()
	if s.hang != nil {
		<-s.hang
	}
	if s.block {
		<-ctx.Done()
		return ctx.Err()
	}
	return s.err
}

func (s *fakeSender) sent() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.bodies)
}

type outboxKey struct{}

// withEvents gives the fixture both hops and records the outbox calls.
func withEvents(t *testing.T, f *apiFixture) (kafka, rabbit *fakeSender, stored *[]map[string]string) {
	t.Helper()
	kafka, rabbit = &fakeSender{}, &fakeSender{}
	f.a.kafka, f.a.rabbit, f.a.declared = kafka, rabbit, &declared{}
	var mu sync.Mutex
	var maps []map[string]string
	prevStore, prevOutbox := storeContext, withOutbox
	storeContext = func(ctx context.Context) map[string]string {
		m := prevStore(ctx)
		mu.Lock()
		maps = append(maps, m)
		mu.Unlock()
		return m
	}
	withOutbox = func(ctx context.Context, m map[string]string) context.Context {
		return context.WithValue(prevOutbox(ctx, m), outboxKey{}, m)
	}
	t.Cleanup(func() { storeContext, withOutbox = prevStore, prevOutbox })
	return kafka, rabbit, &maps
}

func warnings(f *apiFixture) []demotest.Record {
	var out []demotest.Record
	for _, r := range f.logs.Records() {
		if r.Level == slog.LevelWarn {
			out = append(out, r)
		}
	}
	return out
}

func TestOKOrderSendsBothHopsWithTheOutboxShape(t *testing.T) {
	f := newAPI(t)
	kafka, rabbit, stored := withEvents(t, f)
	if rr := f.post(`{"order_id":"ok-1","customer":"c","amount":11,"scenario":"ok"}`); rr.Code != http.StatusCreated {
		t.Fatalf("code = %d", rr.Code)
	}
	accept := f.span(t, "demo.order.accept")
	relay := f.span(t, "demo.outbox.relay")
	if relay.SpanKind() != trace.SpanKindInternal || relay.Parent().SpanID() != accept.SpanContext().SpanID() ||
		relay.Status().Code != otelcodes.Unset {
		t.Errorf("relay kind=%v parent=%v status=%v", relay.SpanKind(), relay.Parent().SpanID(), relay.Status())
	}
	// The stored context is demo.order.accept's: the send span is its child.
	if len(*stored) != 1 || !strings.Contains((*stored)[0]["traceparent"], accept.SpanContext().SpanID().String()) {
		t.Errorf("stored = %v, want accept's context", *stored)
	}
	// The relay publishes with the stored map under its own span: the send
	// span links to the relay.
	if rabbit.sent() != 1 || rabbit.spans[0].SpanID() != relay.SpanContext().SpanID() {
		t.Fatalf("rabbit sends = %d, span %v", rabbit.sent(), rabbit.spans)
	}
	if m, _ := rabbit.ctxs[0].Value(outboxKey{}).(map[string]string); m["traceparent"] != (*stored)[0]["traceparent"] {
		t.Errorf("the publish must run under WithOutbox(stored): %v", m)
	}
	// Kafka: a plain send under demo.order.accept.
	if kafka.sent() != 1 || kafka.spans[0].SpanID() != accept.SpanContext().SpanID() {
		t.Errorf("kafka sends = %d, span %v", kafka.sent(), kafka.spans)
	}
	var ev orderEvent
	if err := json.Unmarshal([]byte(kafka.bodies[0]), &ev); err != nil || ev.OrderID != "ok-1" || ev.Scenario != "ok" ||
		kafka.bodies[0] != rabbit.bodies[0] {
		t.Errorf("bodies = %v %v", kafka.bodies, rabbit.bodies)
	}
	if w := warnings(f); len(w) != 0 {
		t.Errorf("warnings = %+v", w)
	}
}

func TestOnlyOKOrdersSendEvents(t *testing.T) {
	f := newAPI(t)
	kafka, rabbit, _ := withEvents(t, f)
	f.orders.err = errors.New("x")
	f.post(`{"order_id":"o","customer":"c","amount":11,"scenario":"business_error"}`)
	f.orders.err = nil
	// A successful backend call for another scenario (not in the cycle) still
	// sends nothing.
	f.post(`{"order_id":"o","customer":"c","amount":11,"scenario":"db_error"}`)
	if kafka.sent()+rabbit.sent() != 0 {
		t.Errorf("sends = %d %d", kafka.sent(), rabbit.sent())
	}
}

func TestHopFailuresAreOneWarningEachAndStill201(t *testing.T) {
	for name, c := range map[string]struct {
		kafkaErr, rabbitErr error
		want                map[string]string
	}{
		"kafka down":       {kafkaErr: kerr.UnknownTopicOrPartition, want: map[string]string{"kafka": "UNKNOWN_TOPIC_OR_PARTITION"}},
		"rabbitmq return":  {rabbitErr: &demokit.ReturnedError{Code: 312}, want: map[string]string{"rabbitmq": "no-route"}},
		"rabbitmq nack":    {rabbitErr: demokit.ErrBrokerNack, want: map[string]string{"rabbitmq": "broker-nack"}},
		"rabbitmq offline": {rabbitErr: demokit.ErrNotConnected, want: map[string]string{"rabbitmq": "not-connected"}},
		"both":             {kafkaErr: errors.New("x"), rabbitErr: errors.New("y"), want: map[string]string{"kafka": "*errors.errorString", "rabbitmq": "*errors.errorString"}},
	} {
		t.Run(name, func(t *testing.T) {
			f := newAPI(t)
			kafka, rabbit, _ := withEvents(t, f)
			kafka.err, rabbit.err = c.kafkaErr, c.rabbitErr
			if rr := f.post(`{"order_id":"ok-1","customer":"c","amount":11,"scenario":"ok"}`); rr.Code != http.StatusCreated {
				t.Fatalf("code = %d", rr.Code)
			}
			got := map[string]string{}
			accept := f.span(t, "demo.order.accept")
			for _, w := range warnings(f) {
				if w.Message != "order event not published" || w.SpanContext.SpanID() != accept.SpanContext().SpanID() {
					t.Errorf("warning = %+v", w)
				}
				got[w.Attrs["messaging.system.name"]] = w.Attrs["error.type"]
			}
			if len(got) != len(c.want) || len(warnings(f)) != len(c.want) {
				t.Fatalf("warnings = %v, want %v", got, c.want)
			}
			for k, v := range c.want {
				if got[k] != v {
					t.Errorf("%s error.type = %q, want %q", k, got[k], v)
				}
			}
			if accept.Status().Code != otelcodes.Unset {
				t.Errorf("accept status = %v", accept.Status())
			}
		})
	}
}

func TestBothHopsShareOneBound(t *testing.T) {
	if eventsBound != 2*time.Second {
		t.Errorf("eventsBound = %v, MQ-D25 item 4 sets 2 s", eventsBound)
	}
	f := newAPI(t)
	kafka, rabbit, _ := withEvents(t, f)
	f.a.eventsBound = 50 * time.Millisecond
	kafka.block = true                // returns at the bound with the context's error
	rabbit.hang = make(chan struct{}) // ignores the context: abandoned at the bound
	defer close(rabbit.hang)
	start := time.Now()
	rr := f.post(`{"order_id":"ok-1","customer":"c","amount":11,"scenario":"ok"}`)
	if rr.Code != http.StatusCreated || time.Since(start) > time.Second {
		t.Fatalf("code = %d after %v: the order is answered at the bound", rr.Code, time.Since(start))
	}
	got := map[string]string{}
	for _, w := range warnings(f) {
		got[w.Attrs["messaging.system.name"]] = w.Attrs["error.type"]
	}
	want := demokit.ErrorType(context.DeadlineExceeded)
	if len(warnings(f)) != 2 || got["kafka"] != want || got["rabbitmq"] != want {
		t.Errorf("warnings = %v (both started together, both at the one bound)", got)
	}
}

func TestDefaultBoundApplies(t *testing.T) {
	f := newAPI(t)
	kafka, _, _ := withEvents(t, f)
	f.a.sendEvents(context.Background(), "ok-1", "ok")
	if dl, ok := kafka.ctxs[0].Deadline(); !ok || time.Until(dl) > eventsBound {
		t.Errorf("deadline = %v %v", dl, ok)
	}
}

func TestHealthWaitsForTheFirstDeclarationThenLatches(t *testing.T) {
	f := newAPI(t)
	withEvents(t, f)
	health := func() int {
		rr := httptest.NewRecorder()
		f.a.routes().ServeHTTP(rr, httptest.NewRequest(http.MethodGet, "/health", nil))
		return rr.Code
	}
	if health() != http.StatusServiceUnavailable {
		t.Error("not ready before any declaration")
	}
	f.a.declared.Kafka()
	if health() != http.StatusServiceUnavailable {
		t.Error("not ready with only Kafka declared")
	}
	f.a.declared.Rabbit()
	if health() != http.StatusOK {
		t.Error("ready once both are declared")
	}
	// Latched: nothing makes it unready again (a later outage).
	if !f.a.declared.Ready() {
		t.Error("latch")
	}
}

// countingDeclare is a topic declaration: the first call fails (broker not
// up), later ones report created when missing is set.
type countingDeclare struct {
	mu      sync.Mutex
	n       int
	missing bool
}

func (d *countingDeclare) declare(context.Context) (bool, error) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.n++
	if d.n == 1 {
		return false, errors.New("broker not up") // start: retried
	}
	created := d.missing
	d.missing = false
	return created, nil
}

func (d *countingDeclare) count() int {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.n
}

func TestKafkaHopRedeclaresAfterAnySendFailure(t *testing.T) {
	logs := &demotest.Logs{}
	var mu sync.Mutex
	var produceErr error
	k := newKafkaHop(logs.Logger(), func(context.Context, []byte) error {
		mu.Lock()
		defer mu.Unlock()
		return produceErr
	}, func() error { return nil })
	k.checkEvery = time.Hour // only the failures trigger here
	d := &declared{}
	decl := &countingDeclare{}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		demokit.Supervise(ctx, logs.Logger(), "kafka", demokit.Backoff{Initial: time.Millisecond, Max: time.Millisecond}, k.session(decl.declare, d.Kafka))
		close(done)
	}()
	waitFor(t, func() bool { return decl.count() == 2 && d.kafka.Load() })
	if err := k.Send(ctx, nil); err != nil {
		t.Fatal(err)
	}
	time.Sleep(10 * time.Millisecond)
	if decl.count() != 2 {
		t.Errorf("a good send declares nothing: %d", decl.count())
	}
	// The broker was replaced and lost the topic: franz-go waits for its
	// metadata until the 2 s bound, so the send fails with the deadline,
	// never with UNKNOWN_TOPIC_OR_PARTITION. That still redeclares.
	decl.mu.Lock()
	decl.missing = true
	decl.mu.Unlock()
	mu.Lock()
	produceErr = context.DeadlineExceeded
	mu.Unlock()
	if err := k.Send(ctx, nil); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err = %v", err)
	}
	_ = k.Send(ctx, nil) // a second signal while one is pending is dropped
	waitFor(t, func() bool { return decl.count() >= 3 })
	mu.Lock()
	produceErr = kerr.UnknownTopicOrPartition
	mu.Unlock()
	_ = k.Send(ctx, nil)
	waitFor(t, func() bool { return decl.count() >= 4 })
	cancel()
	<-done
	var missing int
	for _, r := range logs.Records() {
		if r.Message == "kafka topic was missing: declared again" {
			missing++
		}
	}
	if missing != 1 {
		t.Errorf("records = %+v, want one WARN for the recreated topic", logs.Records())
	}
}

func TestKafkaHopRebuildsTheClientAfterUnknownTopicID(t *testing.T) {
	logs := &demotest.Logs{}
	var mu sync.Mutex
	produceErr := error(kerr.UnknownTopicID)
	rebuilds := 0
	k := newKafkaHop(logs.Logger(), func(context.Context, []byte) error {
		mu.Lock()
		defer mu.Unlock()
		return produceErr
	}, func() error {
		mu.Lock()
		defer mu.Unlock()
		rebuilds++
		return nil
	})
	k.checkEvery = time.Hour
	k.minRebuildGap = 0
	count := func() int { mu.Lock(); defer mu.Unlock(); return rebuilds }
	decl := &countingDeclare{n: 1} // already past the failing first call
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		demokit.Supervise(ctx, logs.Logger(), "kafka", demokit.Backoff{Initial: time.Millisecond, Max: time.Millisecond},
			k.session(decl.declare, func() {}))
		close(done)
	}()
	waitFor(t, func() bool { return decl.count() == 2 })
	// The recreated topic has a new id: the send fails with UNKNOWN_TOPIC_ID,
	// the loop declares (already exists) and rebuilds the client.
	_ = k.Send(ctx, nil)
	waitFor(t, func() bool { return count() == 1 })
	_ = k.Send(ctx, nil) // same series: rebuilt again, no second WARN
	waitFor(t, func() bool { return count() == 2 })
	mu.Lock()
	produceErr = nil
	mu.Unlock()
	_ = k.Send(ctx, nil) // a good send ends the series
	mu.Lock()
	produceErr = kerr.UnknownTopicOrPartition
	mu.Unlock()
	_ = k.Send(ctx, nil) // a new series: WARN again
	waitFor(t, func() bool { return count() == 3 })
	cancel()
	<-done
	var warns int
	for _, r := range logs.Records() {
		if r.Message == "kafka client rebuilt: topic id changed" {
			warns++
		}
	}
	if warns != 2 || decl.count() < 5 {
		t.Errorf("rebuild WARNs = %d (one per series), declarations = %d", warns, decl.count())
	}
}

func TestKafkaHopRebuildIsRateLimitedAndFailureEndsTheSession(t *testing.T) {
	k := newKafkaHop((&demotest.Logs{}).Logger(), nil, func() error { return errors.New("bad option") })
	if err := k.rebuildClient(); err == nil {
		t.Error("a failed rebuild is reported")
	}
	calls := 0
	k.rebuild = func() error { calls++; return nil }
	_ = k.rebuildClient() // within minRebuildGap of the failed attempt
	if calls != 0 {
		t.Errorf("rebuilds within %v: %d", k.minRebuildGap, calls)
	}
	k.lastRebuild = time.Now().Add(-time.Minute)
	_ = k.rebuildClient()
	if calls != 1 {
		t.Errorf("rebuilds = %d", calls)
	}
	// A failed rebuild ends the loop's session (Supervise retries).
	k2 := newKafkaHop((&demotest.Logs{}).Logger(), nil, func() error { return errors.New("bad option") })
	k2.checkEvery = time.Hour
	notify(k2.rebuildReq)
	established, err := k2.session(func(context.Context) (bool, error) { return false, nil }, func() {})(context.Background())
	if !established || err == nil {
		t.Errorf("established=%v err=%v", established, err)
	}
}

func TestKafkaWarningUsesTheHelperErrorType(t *testing.T) {
	f := newAPI(t)
	kafka, _, _ := withEvents(t, f)
	kafka.err = fmt.Errorf("produce: %w", kerr.UnknownTopicID)
	f.post(`{"order_id":"ok-1","customer":"c","amount":11,"scenario":"ok"}`)
	w := warnings(f)
	if len(w) != 1 || w[0].Attrs["error.type"] != "UNKNOWN_TOPIC_ID" {
		t.Errorf("warnings = %+v", w)
	}
}

func TestKafkaHopRedeclaresPeriodically(t *testing.T) {
	k := newKafkaHop((&demotest.Logs{}).Logger(), func(context.Context, []byte) error { return nil }, func() error { return nil })
	if k.checkEvery != demokit.KafkaTopicCheckEvery {
		t.Errorf("checkEvery = %v", k.checkEvery)
	}
	k.checkEvery = 5 * time.Millisecond
	decl := &countingDeclare{}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		demokit.Supervise(ctx, (&demotest.Logs{}).Logger(), "kafka", demokit.Backoff{Initial: time.Millisecond, Max: time.Millisecond},
			k.session(decl.declare, func() {}))
		close(done)
	}()
	// Without any send, the topic is declared again (a silent client).
	waitFor(t, func() bool { return decl.count() >= 5 })
	cancel()
	<-done
}

func TestKafkaHopDeclarationFailureEndsTheSession(t *testing.T) {
	k := newKafkaHop((&demotest.Logs{}).Logger(), func(context.Context, []byte) error { return nil }, func() error { return nil })
	k.checkEvery = time.Millisecond
	calls := 0
	established, err := k.session(func(context.Context) (bool, error) {
		calls++
		if calls == 2 {
			return false, errors.New("broker down")
		}
		return false, nil
	}, func() {})(context.Background())
	if !established || err == nil {
		t.Errorf("established=%v err=%v", established, err)
	}
}

// fakeRabbitChannel is one RabbitMQ session.
type fakeRabbitChannel struct {
	fakeSender
	done   chan struct{}
	closed []string
}

func (c *fakeRabbitChannel) Done() <-chan struct{} { return c.done }

func (c *fakeRabbitChannel) CloseSteps() []demokit.Step {
	step := func(name string) demokit.Step {
		return demokit.Step{Name: name, Timeout: time.Second, Run: func(context.Context) error {
			c.mu.Lock()
			c.closed = append(c.closed, name)
			c.mu.Unlock()
			return nil
		}}
	}
	return []demokit.Step{step("channel"), step("connection")}
}

func TestRabbitHopReconnectsAndRedeclaresAfterAClose(t *testing.T) {
	h := &rabbitHop{logger: (&demotest.Logs{}).Logger()}
	if err := h.Send(context.Background(), nil); !errors.Is(err, demokit.ErrNotConnected) {
		t.Errorf("no session: %v", err)
	}
	var mu sync.Mutex
	var opened []*fakeRabbitChannel
	opens := 0
	open := func(context.Context) (rabbitChannel, error) {
		mu.Lock()
		defer mu.Unlock()
		opens++
		if opens == 1 {
			return nil, errors.New("connection refused") // not up yet: retried
		}
		c := &fakeRabbitChannel{done: make(chan struct{})}
		opened = append(opened, c)
		return c, nil
	}
	sessions := func() []*fakeRabbitChannel {
		mu.Lock()
		defer mu.Unlock()
		return append([]*fakeRabbitChannel(nil), opened...)
	}
	d := &declared{}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		demokit.Supervise(ctx, h.logger, "rabbitmq", demokit.Backoff{Initial: time.Millisecond, Max: time.Millisecond}, h.session(open, d.Rabbit))
		close(done)
	}()
	waitFor(t, func() bool { return len(sessions()) == 1 && d.rabbit.Load() })
	if err := h.Send(ctx, []byte("x")); err != nil || sessions()[0].sent() != 1 {
		t.Fatalf("send on the session: %v", err)
	}
	// The broker closes the channel (a 404, or a restart): the session is
	// closed, channel before connection, and a new one declares again.
	close(sessions()[0].done)
	waitFor(t, func() bool { return len(sessions()) == 2 })
	first := sessions()[0]
	first.mu.Lock()
	if strings.Join(first.closed, ",") != "channel,connection" {
		t.Errorf("close order = %v", first.closed)
	}
	first.mu.Unlock()
	waitFor(t, func() bool { return h.Send(ctx, []byte("y")) == nil })
	cancel()
	<-done
	second := sessions()[1]
	second.mu.Lock()
	defer second.mu.Unlock()
	if strings.Join(second.closed, ",") != "channel,connection" {
		t.Errorf("shutdown closes the last session: %v", second.closed)
	}
	if err := h.Send(context.Background(), nil); !errors.Is(err, demokit.ErrNotConnected) {
		t.Errorf("after shutdown: %v", err)
	}
}

func TestShutdownBudgetFitsThePodGrace(t *testing.T) {
	// MQ-D25 item 5: after the HTTP drain, the broker clients' flush and
	// close calls each have a timeout, together at most 1.5 s; drain, that
	// term and the telemetry flush stay below the 15 s pod grace.
	if brokerCloseBudget > 1500*time.Millisecond {
		t.Errorf("broker flush + close = %v, at most 1.5 s", brokerCloseBudget)
	}
	// The broker loops (the RabbitMQ session closes inside its loop) are
	// waited for at most loopsStopTimeout, which covers those close steps.
	if loopsStopTimeout < rabbitChannelCloseTimeout+rabbitConnCloseTimeout {
		t.Errorf("loops wait %v shorter than the RabbitMQ close steps", loopsStopTimeout)
	}
	total := httpDrainTimeout + kafkaFlushTimeout + loopsStopTimeout + kafkaCloseTimeout + demokit.FlushTimeout
	if total >= 15*time.Second {
		t.Errorf("drain + Kafka flush + loops wait + Kafka close + telemetry flush = %v, must stay below 15 s", total)
	}
	sess := (&fakeRabbitChannel{}).CloseSteps()
	if len(sess) != 2 || sess[0].Name != "channel" {
		t.Error("channels close before their connection")
	}
}

func waitFor(t *testing.T, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatal("condition not reached")
		}
		time.Sleep(time.Millisecond)
	}
}
