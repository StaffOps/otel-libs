package main

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	"github.com/staffops/otel-libs/go/demo/internal/demotest"
	"github.com/staffops/otel-libs/go/ext/otelkafka"
	"github.com/staffops/otel-libs/go/ext/otelrabbitmq"
	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	otelcodes "go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric/noop"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

// producerContext is a sampled remote producer span context and its
// traceparent.
func producerContext(t *testing.T) (trace.SpanContext, string) {
	t.Helper()
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
	tid, _ := trace.TraceIDFromHex("0102030405060708090a0b0c0d0e0f10")
	sid, _ := trace.SpanIDFromHex("1112131415161718")
	sc := trace.NewSpanContext(trace.SpanContextConfig{TraceID: tid, SpanID: sid, TraceFlags: trace.FlagsSampled, Remote: true})
	return sc, fmt.Sprintf("00-%s-%s-01", tid, sid)
}

func testProviders() (*sdktrace.TracerProvider, *tracetest.SpanRecorder) {
	rec := tracetest.NewSpanRecorder()
	return sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(rec)), rec
}

// fakeKafka is one consumer client: polls hands out the batches in order,
// then blocks until ctx ends.
type fakeKafka struct {
	mu         sync.Mutex
	unassigned bool // the group gave this client no partition
	empty      bool // Poll returns at once with nothing (the poll's bound)
	inst       *otelkafka.Kafka
	polls      []kafkaPoll
	commits    []string
	ctxErrs    []error
	closed     []string
}

type kafkaPoll struct {
	recs []*kgo.Record
	err  error
}

func (f *fakeKafka) Poll(ctx context.Context) ([]*kgo.Record, error) {
	f.mu.Lock()
	if len(f.polls) > 0 {
		p := f.polls[0]
		f.polls = f.polls[1:]
		f.mu.Unlock()
		return p.recs, p.err
	}
	empty := f.empty
	f.mu.Unlock()
	if empty {
		return nil, nil
	}
	<-ctx.Done()
	return nil, ctx.Err()
}

func (f *fakeKafka) Assigned() bool { return !f.unassigned }

func (f *fakeKafka) Process(ctx context.Context, rec *kgo.Record, fn func(context.Context) error) error {
	return f.inst.Process(ctx, rec, fn)
}

func (f *fakeKafka) Commit(ctx context.Context, rec *kgo.Record) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.commits = append(f.commits, string(rec.Value))
	f.ctxErrs = append(f.ctxErrs, ctx.Err())
	if string(rec.Value) == "fail-commit" {
		return errors.New("commit refused")
	}
	return nil
}

func (f *fakeKafka) CloseSteps() []demokit.Step {
	step := func(name string) demokit.Step {
		return demokit.Step{Name: name, Timeout: time.Second, Run: func(context.Context) error {
			f.mu.Lock()
			f.closed = append(f.closed, name)
			f.mu.Unlock()
			return nil
		}}
	}
	return []demokit.Step{step("final commit"), step("close")}
}

func (f *fakeKafka) state() (commits, closed []string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.commits...), append([]string(nil), f.closed...)
}

func kafkaRecord(tp, value string) *kgo.Record {
	return &kgo.Record{Topic: demokit.KafkaTopic, Value: []byte(value),
		Headers: []kgo.RecordHeader{{Key: "traceparent", Value: []byte(tp)}}}
}

func TestKafkaSessionProcessesCommitsAndRebuildsAfterUnknownTopic(t *testing.T) {
	producer, tp := producerContext(t)
	provider, rec := testProviders()
	inst, err := otelkafka.New(otelkafka.WithTracerProvider(provider), otelkafka.WithMeterProvider(noop.NewMeterProvider()))
	if err != nil {
		t.Fatal(err)
	}
	logs := &demotest.Logs{}
	first := &fakeKafka{inst: inst, polls: []kafkaPoll{
		{recs: []*kgo.Record{kafkaRecord(tp, `{"order_id":"ok-1","scenario":"ok"}`), kafkaRecord(tp, "fail-commit")}},
		{err: errors.New("transient fetch error")},
		{err: kerr.UnknownTopicID}, // the topic was deleted: a new client is built
	}}
	second := &fakeKafka{inst: inst}
	clients := []*fakeKafka{first, second}
	var mu sync.Mutex
	declares, opens := 0, 0
	k := &kafkaHop{
		logger: logs.Logger(),
		declare: func(context.Context) (bool, error) {
			mu.Lock()
			defer mu.Unlock()
			declares++
			if declares == 1 {
				return false, errors.New("broker not up")
			}
			return false, nil
		},
		open: func() (kafkaConsumer, error) {
			mu.Lock()
			defer mu.Unlock()
			c := clients[opens]
			opens++
			return c, nil
		},
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		demokit.Supervise(ctx, logs.Logger(), "kafka", demokit.Backoff{Initial: time.Millisecond, Max: time.Millisecond}, k.session)
		close(done)
	}()
	waitUntil(t, func() bool { mu.Lock(); defer mu.Unlock(); return opens == 2 })
	cancel()
	<-done

	if declares != 3 {
		t.Errorf("declarations = %d, want 3 (failed start, start, after unknown topic)", declares)
	}
	commits, closed := first.state()
	if strings.Join(commits, "|") != `{"order_id":"ok-1","scenario":"ok"}|fail-commit` {
		t.Errorf("commits = %v", commits)
	}
	if strings.Join(closed, ",") != "final commit,close" {
		t.Errorf("first client close = %v (closed before it is built again)", closed)
	}
	if _, closed := second.state(); strings.Join(closed, ",") != "final commit,close" {
		t.Errorf("second client close at shutdown = %v", closed)
	}
	spans := rec.Ended()
	if len(spans) != 2 {
		t.Fatalf("spans = %d", len(spans))
	}
	for _, s := range spans {
		if s.Name() != "process "+demokit.KafkaTopic || s.SpanKind() != trace.SpanKindConsumer ||
			s.Parent().SpanID() != producer.SpanID() || len(s.Links()) != 1 || s.Links()[0].SpanContext.SpanID() != producer.SpanID() ||
			s.Status().Code != otelcodes.Unset {
			t.Errorf("span %s kind=%v parent=%v links=%d status=%v", s.Name(), s.SpanKind(), s.Parent().SpanID(), len(s.Links()), s.Status())
		}
	}
	var info, commitWarn, fetchWarn int
	for _, r := range logs.Records() {
		switch r.Message {
		case "order event processed":
			info++
			if r.SpanContext.SpanID() != spans[0].SpanContext().SpanID() && r.SpanContext.SpanID() != spans[1].SpanContext().SpanID() {
				t.Error("the INFO record is in the process span")
			}
		case "order event not committed":
			commitWarn++
		case "kafka fetch failed":
			fetchWarn++
		}
	}
	if info != 2 || commitWarn != 1 || fetchWarn != 1 {
		t.Errorf("info=%d commitWarn=%d fetchWarn=%d", info, commitWarn, fetchWarn)
	}
}

func TestKafkaShutdownFinishesTheCurrentRecordAndItsCommit(t *testing.T) {
	_, tp := producerContext(t)
	provider, _ := testProviders()
	inst, _ := otelkafka.New(otelkafka.WithTracerProvider(provider), otelkafka.WithMeterProvider(noop.NewMeterProvider()))
	ctx, cancel := context.WithCancel(context.Background())
	c := &fakeKafka{inst: inst, polls: []kafkaPoll{{recs: []*kgo.Record{kafkaRecord(tp, "a"), kafkaRecord(tp, "b")}}}}
	// SIGTERM arrives while the first record is processed.
	wrapped := &cancelOnProcess{fakeKafka: c, cancel: cancel}
	k := &kafkaHop{logger: (&demotest.Logs{}).Logger(), declare: func(context.Context) (bool, error) { return false, nil },
		open: func() (kafkaConsumer, error) { return wrapped, nil }}
	established, err := k.session(ctx)
	commits, closed := c.state()
	if !established || err != nil || strings.Join(commits, ",") != "a" || strings.Join(closed, ",") != "final commit,close" {
		t.Errorf("established=%v err=%v commits=%v closed=%v", established, err, commits, closed)
	}
	if c.ctxErrs[0] != nil {
		t.Error("the current record's commit is not cancelled by SIGTERM")
	}
}

type cancelOnProcess struct {
	*fakeKafka
	cancel context.CancelFunc
}

func (c *cancelOnProcess) Process(ctx context.Context, rec *kgo.Record, fn func(context.Context) error) error {
	c.cancel()
	return c.fakeKafka.Process(ctx, rec, fn)
}

func TestKafkaSessionRebuildsAfterAMinuteWithoutAssignment(t *testing.T) {
	var mu sync.Mutex
	clock := time.Unix(0, 0)
	now := func() time.Time {
		mu.Lock()
		defer mu.Unlock()
		clock = clock.Add(10 * time.Second) // each poll takes 10 s
		return clock
	}
	c := &fakeKafka{unassigned: true, empty: true}
	k := &kafkaHop{logger: (&demotest.Logs{}).Logger(), now: now, declare: func(context.Context) (bool, error) { return false, nil },
		open: func() (kafkaConsumer, error) { return c, nil }}
	established, err := k.session(context.Background())
	if !established || !errors.Is(err, errNoAssignment) {
		t.Fatalf("established=%v err=%v", established, err)
	}
	if _, closed := c.state(); strings.Join(closed, ",") != "final commit,close" {
		t.Errorf("the client is closed before it is built again: %v", closed)
	}
	// An assigned client is never rebuilt for that reason.
	ctx, cancel := context.WithCancel(context.Background())
	assigned := &fakeKafka{empty: true}
	polls := 0
	k.open = func() (kafkaConsumer, error) { return &countPolls{fakeKafka: assigned, n: &polls, cancel: cancel}, nil }
	if established, err := k.session(ctx); !established || err != nil {
		t.Errorf("assigned: established=%v err=%v", established, err)
	}
}

// countPolls cancels the session after 20 polls.
type countPolls struct {
	*fakeKafka
	n      *int
	cancel context.CancelFunc
}

func (c *countPolls) Poll(ctx context.Context) ([]*kgo.Record, error) {
	*c.n++
	if *c.n == 20 {
		c.cancel()
	}
	return c.fakeKafka.Poll(ctx)
}

func TestKafkaTopicMissingAfterBrokerLossIsDeclaredAndConsumed(t *testing.T) {
	// The broker pod was replaced (emptyDir): the topic is gone, and the
	// group client still believes it is assigned and reports nothing. The
	// periodic declaration creates the topic, the client is rebuilt, and the
	// new client consumes.
	_, tp := producerContext(t)
	provider, rec := testProviders()
	inst, _ := otelkafka.New(otelkafka.WithTracerProvider(provider), otelkafka.WithMeterProvider(noop.NewMeterProvider()))
	var mu sync.Mutex
	clock := time.Unix(0, 0)
	now := func() time.Time {
		mu.Lock()
		defer mu.Unlock()
		clock = clock.Add(5 * time.Second) // one bounded poll
		return clock
	}
	stale := &fakeKafka{inst: inst, empty: true} // silent: no record, no error
	fresh := &fakeKafka{inst: inst, polls: []kafkaPoll{{recs: []*kgo.Record{kafkaRecord(tp, `{"order_id":"ok-2","scenario":"ok"}`)}}}}
	clients := []*fakeKafka{stale, fresh}
	var declares []bool
	opens := 0
	missing := false
	k := &kafkaHop{logger: (&demotest.Logs{}).Logger(), now: now,
		declare: func(context.Context) (bool, error) {
			mu.Lock()
			defer mu.Unlock()
			created := missing
			missing = false
			declares = append(declares, created)
			return created, nil
		},
		open: func() (kafkaConsumer, error) {
			mu.Lock()
			defer mu.Unlock()
			c := clients[opens]
			opens++
			if opens == 1 {
				missing = true // the broker is replaced after the first client started
			}
			return c, nil
		}}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		demokit.Supervise(ctx, k.logger, "kafka", demokit.Backoff{Initial: time.Millisecond, Max: time.Millisecond}, k.session)
		close(done)
	}()
	waitUntil(t, func() bool { commits, _ := fresh.state(); return len(commits) == 1 })
	cancel()
	<-done
	mu.Lock()
	defer mu.Unlock()
	if opens != 2 || len(declares) != 3 || !declares[1] || declares[2] {
		t.Errorf("opens=%d declares=%v (start, periodic check that created it, start of the new client)", opens, declares)
	}
	if _, closed := stale.state(); strings.Join(closed, ",") != "final commit,close" {
		t.Errorf("the stale client is closed: %v", closed)
	}
	if len(rec.Ended()) != 1 {
		t.Errorf("process spans = %d", len(rec.Ended()))
	}
}

func TestKafkaUnknownTopicIDRebuildsTheClientWithOneWarningPerSeries(t *testing.T) {
	_, tp := producerContext(t)
	provider, rec := testProviders()
	inst, _ := otelkafka.New(otelkafka.WithTracerProvider(provider), otelkafka.WithMeterProvider(noop.NewMeterProvider()))
	idErr := fmt.Errorf("fetch: %w", kerr.UnknownTopicID)
	clients := []*fakeKafka{
		{inst: inst, polls: []kafkaPoll{{err: idErr}}},
		{inst: inst, polls: []kafkaPoll{{err: idErr}}},                                              // same series: no second WARN
		{inst: inst, polls: []kafkaPoll{{recs: []*kgo.Record{kafkaRecord(tp, "a")}}, {err: idErr}}}, // consumes, then a new series
		{inst: inst, polls: []kafkaPoll{{recs: []*kgo.Record{kafkaRecord(tp, "b")}}}},
	}
	var mu sync.Mutex
	opens := 0
	logs := &demotest.Logs{}
	k := &kafkaHop{logger: logs.Logger(), declare: func(context.Context) (bool, error) { return false, nil },
		open: func() (kafkaConsumer, error) {
			mu.Lock()
			defer mu.Unlock()
			c := clients[opens]
			opens++
			return c, nil
		}}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		demokit.Supervise(ctx, logs.Logger(), "kafka", demokit.Backoff{Initial: time.Millisecond, Max: time.Millisecond}, k.session)
		close(done)
	}()
	waitUntil(t, func() bool { commits, _ := clients[3].state(); return len(commits) == 1 })
	cancel()
	<-done
	for i, c := range clients[:3] {
		if _, closed := c.state(); strings.Join(closed, ",") != "final commit,close" {
			t.Errorf("client %d not closed before the rebuild: %v", i, closed)
		}
	}
	var rebuilt, ended int
	for _, r := range logs.Records() {
		switch r.Message {
		case "kafka client rebuilt: topic id changed":
			rebuilt++
			if r.Attrs["error.type"] != "UNKNOWN_TOPIC_ID" {
				t.Errorf("error.type = %q", r.Attrs["error.type"])
			}
		case "broker session ended":
			ended++
			if r.Attrs["error.type"] != "UNKNOWN_TOPIC_ID" {
				t.Errorf("session WARN error.type = %q (the kerr name)", r.Attrs["error.type"])
			}
		}
	}
	if rebuilt != 2 || ended != 3 || len(rec.Ended()) != 2 {
		t.Errorf("rebuild WARNs = %d (one per series), session ends = %d, spans = %d", rebuilt, ended, len(rec.Ended()))
	}
}

func TestKafkaFetchWarningsAreRateLimited(t *testing.T) {
	logs := &demotest.Logs{}
	clock := time.Unix(0, 0)
	k := &kafkaHop{logger: logs.Logger(), now: func() time.Time { return clock }}
	fail := errors.New("fetch failed")
	k.fetchError(fail) // first: at once
	clock = clock.Add(10 * time.Second)
	k.fetchError(fail) // suppressed
	k.fetchError(fail) // suppressed
	clock = clock.Add(25 * time.Second)
	k.fetchError(fail) // 35 s after the first: written with the count
	k.fetchError(nil)  // a good poll resets
	k.fetchError(fail) // at once again
	r := logs.Records()
	if len(r) != 3 || r[0].Attrs["demo.suppressed"] != "0" || r[1].Attrs["demo.suppressed"] != "2" || r[2].Attrs["demo.suppressed"] != "0" {
		t.Errorf("records = %+v", r)
	}
}

func TestKafkaSessionOpenFailure(t *testing.T) {
	k := &kafkaHop{logger: (&demotest.Logs{}).Logger(), declare: func(context.Context) (bool, error) { return false, nil },
		open: func() (kafkaConsumer, error) { return nil, errors.New("bad option") }}
	if established, err := k.session(context.Background()); established || err == nil {
		t.Errorf("established=%v err=%v", established, err)
	}
}

// fakeAck settles deliveries in memory.
type fakeAck struct {
	mu      sync.Mutex
	settled []string
}

func (a *fakeAck) Ack(tag uint64, multiple bool) error { return a.add(fmt.Sprintf("ack %d", tag)) }
func (a *fakeAck) Nack(tag uint64, multiple, requeue bool) error {
	return a.add(fmt.Sprintf("nack %d requeue=%v", tag, requeue))
}
func (a *fakeAck) Reject(tag uint64, requeue bool) error { return a.add(fmt.Sprintf("reject %d", tag)) }

func (a *fakeAck) add(s string) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.settled = append(a.settled, s)
	if strings.HasPrefix(s, "ack 3") {
		return amqp.ErrClosed
	}
	return nil
}

// fakeRabbit is one RabbitMQ session of the worker.
type fakeRabbit struct {
	mu         sync.Mutex
	deliveries chan amqp.Delivery
	closed     []string
}

func (f *fakeRabbit) Deliveries() <-chan amqp.Delivery { return f.deliveries }

func (f *fakeRabbit) CloseSteps() []demokit.Step {
	step := func(name string) demokit.Step {
		return demokit.Step{Name: name, Timeout: time.Second, Run: func(context.Context) error {
			f.mu.Lock()
			f.closed = append(f.closed, name)
			f.mu.Unlock()
			return nil
		}}
	}
	return []demokit.Step{step("gauge"), step("channel"), step("connection")}
}

func TestRabbitSessionNacksEveryTenthAndReconnects(t *testing.T) {
	producer, tp := producerContext(t)
	provider, rec := testProviders()
	rmq, err := otelrabbitmq.New(otelrabbitmq.WithTracerProvider(provider), otelrabbitmq.WithMeterProvider(noop.NewMeterProvider()),
		otelrabbitmq.WithServerAddress("demo-rabbitmq", 5672))
	if err != nil {
		t.Fatal(err)
	}
	ack := &fakeAck{}
	first := &fakeRabbit{deliveries: make(chan amqp.Delivery, 20)}
	for i := 1; i <= 12; i++ {
		first.deliveries <- amqp.Delivery{Acknowledger: ack, DeliveryTag: uint64(i), Exchange: demokit.RabbitExchange,
			RoutingKey: demokit.RabbitRoutingKey, Headers: amqp.Table{"traceparent": tp},
			Body: []byte(`{"order_id":"ok-1","scenario":"ok"}`)}
	}
	close(first.deliveries) // the broker closed the channel
	second := &fakeRabbit{deliveries: make(chan amqp.Delivery)}
	sessions := []*fakeRabbit{first, second}
	var mu sync.Mutex
	opens := 0
	logs := &demotest.Logs{}
	r := &rabbitHop{logger: logs.Logger(), proc: rmq, open: func(context.Context) (rabbitConsumer, error) {
		mu.Lock()
		defer mu.Unlock()
		opens++
		if opens == 1 {
			return nil, errors.New("connection refused")
		}
		return sessions[opens-2], nil
	}}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		demokit.Supervise(ctx, logs.Logger(), "rabbitmq", demokit.Backoff{Initial: time.Millisecond, Max: time.Millisecond}, r.session)
		close(done)
	}()
	waitUntil(t, func() bool { mu.Lock(); defer mu.Unlock(); return opens == 3 })
	cancel()
	<-done

	ack.mu.Lock()
	settled := strings.Join(ack.settled, ",")
	ack.mu.Unlock()
	want := "ack 1,ack 2,ack 3,ack 4,ack 5,ack 6,ack 7,ack 8,ack 9,nack 10 requeue=false,ack 11,ack 12"
	if settled != want {
		t.Errorf("settled = %s", settled)
	}
	for _, s := range []*fakeRabbit{first, second} {
		if strings.Join(s.closed, ",") != "gauge,channel,connection" {
			t.Errorf("close order = %v (the channel before its connection)", s.closed)
		}
	}
	spans := rec.Ended()
	if len(spans) != 12 {
		t.Fatalf("spans = %d", len(spans))
	}
	for i, s := range spans {
		attrs := map[string]string{}
		for _, kv := range s.Attributes() {
			attrs[string(kv.Key)] = kv.Value.Emit()
		}
		if s.Name() != "process "+demokit.RabbitQueue || s.SpanKind() != trace.SpanKindConsumer || s.Status().Code != otelcodes.Unset ||
			s.Parent().SpanID() != producer.SpanID() || len(s.Links()) != 1 {
			t.Errorf("span %d: %s kind=%v status=%v links=%d", i, s.Name(), s.SpanKind(), s.Status(), len(s.Links()))
		}
		nacked := attrs["otelhelper.messaging.settlement"] == "nack" && attrs["otelhelper.messaging.requeue"] == "false"
		if nacked != (i == 9) {
			t.Errorf("span %d settlement attrs = %v", i, attrs)
		}
	}
	var settleWarn int
	for _, rec := range logs.Records() {
		if rec.Message == "order event not settled" {
			settleWarn++
		}
	}
	if settleWarn != 1 {
		t.Errorf("a failed ack writes one WARN: %d", settleWarn)
	}
}

func TestLogProcessedKeepsOnlyKnownScenarios(t *testing.T) {
	logs := &demotest.Logs{}
	logProcessed(context.Background(), logs.Logger(), "kafka", []byte(`{"order_id":"o","scenario":"<script>"}`))
	logProcessed(context.Background(), logs.Logger(), "kafka", []byte(`not json`))
	r := logs.Records()
	if r[0].Attrs["demo.scenario"] != "" || r[0].Attrs["order.id"] != "o" || r[1].Attrs["messaging.system.name"] != "kafka" {
		t.Errorf("records = %+v", r)
	}
}

func waitUntil(t *testing.T, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatal("condition not reached")
		}
		time.Sleep(time.Millisecond)
	}
}
