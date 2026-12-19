package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	"github.com/staffops/otel-libs/go/demo/internal/demotest"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	otelcodes "go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

type fakeStream struct {
	ackSpan  trace.SpanContext
	readSpan trace.SpanContext
	msgs     []message
	readErr  error
	ackErr   error
	acked    []string
	created  int
}

func (s *fakeStream) CreateGroup(context.Context) error { s.created++; return nil }

func (s *fakeStream) Read(ctx context.Context) ([]message, error) {
	s.readSpan = trace.SpanContextFromContext(ctx)
	return s.msgs, s.readErr
}

func (s *fakeStream) Ack(ctx context.Context, id string) error {
	s.acked = append(s.acked, id)
	s.ackSpan = trace.SpanContextFromContext(ctx)
	return s.ackErr
}

func newWorker(t *testing.T, apiURL string) (*worker, *tracetest.SpanRecorder, *demotest.Logs, *fakeStream) {
	t.Helper()
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.TraceContext{}, propagation.Baggage{}))
	tracer, rec := demotest.Tracer()
	logs := &demotest.Logs{}
	st := &fakeStream{}
	return &worker{logger: logs.Logger(), tracer: tracer, http: http.DefaultClient, apiURL: apiURL, stream: st, redisHost: "demo-redis", redisPort: 6379}, rec, logs, st
}

func TestDriveMapsAnswers(t *testing.T) {
	var got demokit.OrderRequest
	answers := map[string]int{"ok": 201, "business_error": 422, "db_error": 409, "unhandled": 500}
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewDecoder(r.Body).Decode(&got)
		w.WriteHeader(answers[got.Scenario])
	}))
	defer api.Close()

	for seq, want := range map[uint64]struct {
		scenario, errType string
	}{1: {"ok", ""}, 3: {"business_error", "422"}, 6: {"db_error", "409"}, 9: {"unhandled", "500"}} {
		w, rec, logs, _ := newWorker(t, api.URL)
		w.drive(context.Background(), seq)
		s := rec.Ended()[0]
		if s.Name() != "demo.drive" || s.Parent().IsValid() || got.Scenario != want.scenario {
			t.Errorf("seq %d: span %s parent=%v body=%+v", seq, s.Name(), s.Parent(), got)
		}
		attrs := map[string]string{}
		for _, kv := range s.Attributes() {
			attrs[string(kv.Key)] = kv.Value.Emit()
		}
		if attrs["demo.scenario"] != want.scenario {
			t.Errorf("seq %d: demo.scenario = %q", seq, attrs["demo.scenario"])
		}
		if want.errType == "" {
			if s.Status().Code == otelcodes.Error || attrs["demo.outcome"] != "ok" || len(logs.Records()) != 0 {
				t.Errorf("seq %d: ok must not fail: %v %v", seq, s.Status(), attrs)
			}
			continue
		}
		if s.Status().Code != otelcodes.Error || s.Status().Description != "" || attrs["error.type"] != want.errType || attrs["demo.outcome"] != "error" || len(s.Events()) != 0 {
			t.Errorf("seq %d: status=%v attrs=%v events=%d", seq, s.Status(), attrs, len(s.Events()))
		}
		r := logs.Records()
		if len(r) != 1 || r[0].Message != "order request failed" || r[0].Attrs["http.response.status_code"] != want.errType {
			t.Errorf("seq %d: logs = %+v", seq, r)
		}
	}
}

func TestDriveTransportError(t *testing.T) {
	w, rec, logs, _ := newWorker(t, "http://127.0.0.1:1")
	w.http = &http.Client{Timeout: time.Second}
	w.drive(context.Background(), 1)
	s := rec.Ended()[0]
	et := errorTypeOf(s.Attributes())
	if s.Status().Code != otelcodes.Error || len(logs.Records()) != 1 || et != "syscall.Errno" {
		t.Errorf("status=%v error.type=%q logs=%v", s.Status(), et, logs.Records())
	}

	// An invalid URL fails before any request: still ERROR, error.type the root
	// error's type name (connection refused above is syscall.Errno).
	w.apiURL = "http://bad host"
	w.drive(context.Background(), 2)
	if n := len(rec.Ended()); n != 2 {
		t.Fatalf("spans = %d, want 2", n)
	}
	s2 := rec.Ended()[1]
	if et := errorTypeOf(s2.Attributes()); s2.Status().Code != otelcodes.Error || et != "url.InvalidHostError" {
		t.Errorf("second drive: status=%v error.type=%q", s2.Status(), et)
	}
	if len(logs.Records()) != 2 {
		t.Errorf("logs = %d, want 2", len(logs.Records()))
	}
}

func errorTypeOf(kvs []attribute.KeyValue) string {
	for _, kv := range kvs {
		if kv.Key == "error.type" {
			return kv.Value.AsString()
		}
	}
	return ""
}

func TestProcessUsesTheProducerAsParentAndLink(t *testing.T) {
	w, rec, logs, st := newWorker(t, "")
	tracer, _ := demotest.Tracer()
	pctx, producer := tracer.Start(context.Background(), "send demo:go:orders", trace.WithSpanKind(trace.SpanKindProducer))
	carrier := propagation.MapCarrier{}
	otel.GetTextMapPropagator().Inject(pctx, carrier)
	producer.End()
	values := map[string]any{"order_id": "ok-1", "scenario": "ok"}
	for k, v := range carrier {
		values[k] = v
	}
	st.msgs = []message{{ID: "1-0", Values: values}}

	w.poll(context.Background())

	if !st.readSpan.IsValid() || st.readSpan.IsSampled() {
		t.Errorf("the read must run under an unsampled parent: %+v", st.readSpan)
	}
	if n := len(rec.Ended()); n != 1 {
		t.Fatalf("spans = %d, want only the CONSUMER span", n)
	}
	s := rec.Ended()[0]
	psc := producer.SpanContext()
	if s.Name() != "process demo:go:orders" || s.SpanKind() != trace.SpanKindConsumer {
		t.Errorf("span %s kind %v", s.Name(), s.SpanKind())
	}
	if s.Parent().SpanID() != psc.SpanID() || s.SpanContext().TraceID() != psc.TraceID() {
		t.Error("the producer context must be the parent")
	}
	if len(s.Links()) != 1 || s.Links()[0].SpanContext.SpanID() != psc.SpanID() {
		t.Errorf("links = %+v, want one link to the producer", s.Links())
	}
	attrs := map[string]string{}
	for _, kv := range s.Attributes() {
		attrs[string(kv.Key)] = kv.Value.Emit()
	}
	if attrs["messaging.system.name"] != "redis" || attrs["messaging.system"] != "redis" {
		t.Errorf("messaging system keys = %v, want both redis (SV-D4 default)", attrs)
	}
	if attrs["messaging.operation.type"] != "process" || attrs["messaging.message.id"] != "1-0" || attrs["messaging.consumer.group.name"] != "demo-workers" || attrs["messaging.destination.name"] != "demo:go:orders" {
		t.Errorf("attrs = %v", attrs)
	}
	if len(st.acked) != 1 || st.acked[0] != "1-0" {
		t.Errorf("acked = %v", st.acked)
	}
	if st.ackSpan.SpanID() != s.SpanContext().SpanID() {
		t.Error("XACK must run inside the CONSUMER span")
	}
	r := logs.Records()
	if len(r) != 1 || r[0].Message != "order event processed" || r[0].SpanContext.SpanID() != s.SpanContext().SpanID() || r[0].Attrs["order.id"] != "ok-1" || r[0].Attrs["demo.scenario"] != "ok" {
		t.Errorf("logs = %+v", r)
	}
}

func TestPollFailures(t *testing.T) {
	w, rec, logs, st := newWorker(t, "")
	st.readErr = errors.New("NOGROUP No such key")
	w.poll(context.Background())
	if st.created != 1 || len(logs.Records()) != 1 {
		t.Errorf("NOGROUP must recreate the group: created=%d", st.created)
	}

	st.readErr = nil
	st.ackErr = errors.New("down")
	st.msgs = []message{{ID: "2-0", Values: map[string]any{}}} // no context: a root consumer span
	w.poll(context.Background())
	s := rec.Ended()[0]
	if s.Status().Code != otelcodes.Error || s.Parent().IsValid() || len(s.Links()) != 0 {
		t.Errorf("status=%v parent=%v links=%v", s.Status(), s.Parent(), s.Links())
	}
}

func TestEmptyPollLeavesNoSpanOrLog(t *testing.T) {
	w, rec, logs, st := newWorker(t, "")
	w.poll(context.Background())
	if len(rec.Ended()) != 0 || len(logs.Records()) != 0 || st.readSpan.IsSampled() {
		t.Errorf("empty poll: spans=%d logs=%d", len(rec.Ended()), len(logs.Records()))
	}
}

func TestWaitForAPI(t *testing.T) {
	n := 0
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n++
		if r.URL.Path != "/health" || n < 3 {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer api.Close()
	w, _, logs, _ := newWorker(t, api.URL)
	w.probe = api.Client()
	if !w.waitForAPI(context.Background(), time.Millisecond) || n != 3 {
		t.Errorf("waitForAPI: n=%d", n)
	}
	if r := logs.Records(); len(r) != 2 || r[1].Message != "api ready" {
		t.Errorf("logs = %+v", r)
	}

	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	w.apiURL = "http://127.0.0.1:1"
	if w.waitForAPI(ctx, time.Millisecond) {
		t.Error("a cancelled context must stop the wait")
	}
}

func TestEvery(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	var seqs []uint64
	every(ctx, time.Millisecond, func(seq uint64) {
		seqs = append(seqs, seq)
		if seq == 3 {
			cancel()
		}
	})
	if len(seqs) != 3 || seqs[0] != 1 || seqs[2] != 3 {
		t.Errorf("seqs = %v", seqs)
	}
}

func TestDriveEveryStartsAtOnceAndNeverWaitsForASlowDrive(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	start := time.Now()
	var mu sync.Mutex
	starts := map[uint64]time.Duration{}
	release := make(chan struct{})
	driveEvery(ctx, 20*time.Millisecond, time.Second, func(seq uint64) {
		mu.Lock()
		starts[seq] = time.Since(start)
		n := len(starts)
		mu.Unlock()
		if seq == 1 {
			<-release // the first drive hangs until the fourth has started
			return
		}
		if n == 4 {
			close(release)
			cancel()
		}
	}, func(int) {})
	mu.Lock()
	defer mu.Unlock()
	if starts[1] > 100*time.Millisecond {
		t.Errorf("first drive at %v, want at once (t0)", starts[1])
	}
	if len(starts) < 4 {
		t.Fatalf("starts = %v: a hanging drive must not block the next ticks", starts)
	}
	if starts[4] > 2*time.Second {
		t.Errorf("fourth drive at %v, want about 60 ms (a slow CI host is allowed)", starts[4])
	}
}

func TestDriveEveryWaitsForDrivesInFlightBoundedByGrace(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	var finished atomic.Bool
	driveEvery(ctx, time.Hour, time.Second, func(uint64) {
		cancel() // SIGTERM while the drive runs
		time.Sleep(30 * time.Millisecond)
		finished.Store(true)
	}, func(int) {})
	if !finished.Load() {
		t.Error("driveEvery returned before the drive in flight ended")
	}

	ctx2, cancel2 := context.WithCancel(context.Background())
	hang := make(chan struct{})
	defer close(hang)
	began := time.Now()
	driveEvery(ctx2, time.Hour, 20*time.Millisecond, func(uint64) {
		cancel2()
		<-hang
	}, func(int) {})
	if d := time.Since(began); d > 3*time.Second {
		t.Errorf("a hanging drive held shutdown for %v, want at most the grace", d)
	}

	ctx3, cancel3 := context.WithCancel(context.Background())
	cancel3()
	calls := 0
	driveEvery(ctx3, time.Millisecond, time.Second, func(uint64) { calls++ }, func(int) {})
	if calls != 0 {
		t.Errorf("a cancelled context must start no drive, got %d", calls)
	}
}

func TestDriveEverySkipsTicksAtTheInFlightCap(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	hang := make(chan struct{})
	var started atomic.Int64
	var mu sync.Mutex
	var reports []int
	go func() {
		for started.Load() < maxInFlight {
			time.Sleep(time.Millisecond)
		}
		time.Sleep(30 * time.Millisecond) // several ticks at the cap
		cancel()
	}()
	driveEvery(ctx, time.Millisecond, 10*time.Millisecond, func(uint64) {
		started.Add(1)
		<-hang
	}, func(n int) {
		mu.Lock()
		reports = append(reports, n)
		mu.Unlock()
	})
	close(hang)
	mu.Lock()
	defer mu.Unlock()
	if got := started.Load(); got != maxInFlight {
		t.Errorf("started %d drives, want the cap %d", got, maxInFlight)
	}
	// One report of the first skip (then rate-limited), one final report at stop.
	if len(reports) != 2 || reports[0] != 1 || reports[1] < 1 {
		t.Errorf("skip reports = %v, want [1, n>=1]", reports)
	}
}

func TestShutdownBudgetFitsThePodGrace(t *testing.T) {
	// demo.sh sets terminationGracePeriodSeconds: 15 on the app pods
	// (testing/k8s/demo/test_demo_apps.py checks the four languages' constants
	// against it); drive grace + flush must stay below it with a margin.
	if driveGrace != 8*time.Second || driveGrace+demokit.FlushTimeout >= 15*time.Second {
		t.Errorf("drive grace %v + flush %v must stay below the 15 s pod grace", driveGrace, demokit.FlushTimeout)
	}
	// MQ-D25 item 5: the Kafka and RabbitMQ consumers stop at SIGTERM, during
	// the drive grace (the current message and its commit, then their bounded
	// flush and close calls, together at most 1.5 s). Counted after the grace
	// as well, the three terms stay below the pod grace.
	if brokerCloseBudget > 1500*time.Millisecond {
		t.Errorf("consumer flush + close = %v, at most 1.5 s", brokerCloseBudget)
	}
	// The consumers are waited for at most consumerStopTimeout from SIGTERM
	// (the current commit, then the close steps), inside the drive grace.
	if consumerStopTimeout != messageCommitTimeout+brokerCloseBudget || consumerStopTimeout > driveGrace {
		t.Errorf("consumer stop %v must cover commit %v + close %v and end within the drive grace %v",
			consumerStopTimeout, messageCommitTimeout, brokerCloseBudget, driveGrace)
	}
	if max(driveGrace, consumerStopTimeout)+demokit.FlushTimeout >= 15*time.Second {
		t.Errorf("drive grace %v / consumers %v + flush %v must stay below 15 s", driveGrace, consumerStopTimeout, demokit.FlushTimeout)
	}
	steps := (&kgoConsumer{}).CloseSteps()
	steps = append(steps, (&amqpConsumer{}).CloseSteps()...)
	if demokit.StepsBudget(steps...) != brokerCloseBudget {
		t.Errorf("the close steps take %v, the budget says %v", demokit.StepsBudget(steps...), brokerCloseBudget)
	}
	var names []string
	for _, s := range steps {
		names = append(names, s.Name)
	}
	if got := strings.Join(names, ","); got != "kafka final commit,kafka close,rabbitmq gauge unregister,rabbitmq channel close,rabbitmq connection close" {
		t.Errorf("close order = %s (channels before their connection)", got)
	}
}

func TestSkippedDrivesLogsOneWarning(t *testing.T) {
	w, _, logs, _ := newWorker(t, "")
	w.skippedDrives(3)
	r := logs.Records()
	if len(r) != 1 || r[0].Message != "drive skipped: too many drives in flight" {
		t.Errorf("logs = %+v", r)
	}
}

func TestDriveOnAContextWithoutCancelIsNotFailedByShutdown(t *testing.T) {
	gate := make(chan struct{})
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		<-gate
		w.WriteHeader(http.StatusCreated)
	}))
	defer api.Close()
	w, rec, _, _ := newWorker(t, api.URL)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		w.drive(context.WithoutCancel(ctx), 1)
		close(done)
	}()
	cancel()
	time.Sleep(10 * time.Millisecond)
	close(gate)
	<-done
	s := rec.Ended()[0]
	if s.Status().Code == otelcodes.Error || attrOf(s.Attributes(), "demo.outcome") != "ok" {
		t.Errorf("status=%v attrs=%v: shutdown must not fail the drive in flight", s.Status(), s.Attributes())
	}
}

func TestPollReadCancelledByShutdownLogsNothing(t *testing.T) {
	w, _, logs, st := newWorker(t, "")
	st.readErr = context.Canceled
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	w.poll(ctx)
	if len(logs.Records()) != 0 || st.created != 0 {
		t.Errorf("logs=%d created=%d", len(logs.Records()), st.created)
	}
}

func attrOf(kvs []attribute.KeyValue, key string) string {
	for _, kv := range kvs {
		if string(kv.Key) == key {
			return kv.Value.Emit()
		}
	}
	return ""
}
