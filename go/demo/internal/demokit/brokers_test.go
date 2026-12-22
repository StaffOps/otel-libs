package demokit

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"github.com/staffops/otel-libs/go/demo/internal/demotest"
	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
	"github.com/twmb/franz-go/pkg/kmsg"
)

func TestBrokerNames(t *testing.T) {
	for _, c := range [][2]string{
		{KafkaTopic, "demo.go.orders.kafka"},
		{KafkaGroup, "demo-workers-go"},
		{KafkaClientID("api"), "demo-go-api"},
		{RabbitExchange, "demo.go.orders.rabbitmq"},
		{RabbitQueue, "demo.go.orders.rabbitmq"},
		{RabbitRoutingKey, "order"},
		{RabbitDLX, "demo.go.orders.rabbitmq.dlq"},
		{RabbitDLQ, "demo.go.orders.rabbitmq.dlq"},
		{MongoDatabase, "demo_mongo_go"},
		{MongoCollection, "orders"},
		{fmt.Sprint(RabbitDLQMaxLength), "10"},
	} {
		if c[0] != c[1] {
			t.Errorf("name %q, want %q", c[0], c[1])
		}
	}
}

func TestBrokerEnvironment(t *testing.T) {
	dir := t.TempDir()
	pw := filepath.Join(dir, "password")
	if err := os.WriteFile(pw, []byte("s3cret\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("DEMO_RABBITMQ_PASSWORD_FILE", pw)
	t.Setenv("DEMO_RABBITMQ_HOST", "")
	t.Setenv("DEMO_RABBITMQ_PORT_AMQP", "")
	t.Setenv("DEMO_RABBITMQ_USER", "")
	t.Setenv("DEMO_KAFKA_BOOTSTRAP", "")
	t.Setenv("DEMO_MONGO_URI", "")
	cfg, err := LoadRabbitConfig()
	if err != nil {
		t.Fatal(err)
	}
	if cfg.Host != "demo-rabbitmq" || cfg.Port != 5672 || cfg.User != "demo" || cfg.Password != "s3cret" {
		t.Errorf("defaults = %+v", cfg)
	}
	if u := cfg.URL(); u != "amqp://demo-rabbitmq:5672/" || strings.Contains(u, "s3cret") {
		t.Errorf("URL = %q: no credentials in the URL", u)
	}
	c := cfg.Config()
	plain, ok := c.SASL[0].(*amqp.PlainAuth)
	if c.Vhost != "/" || c.Dial == nil || !ok || plain.Username != "demo" || plain.Password != "s3cret" {
		t.Errorf("config = %+v", c)
	}
	if KafkaBootstrap() != "demo-kafka:9092" || MongoURI() != "mongodb://demo-mongo:27017/?replicaSet=demo" {
		t.Errorf("defaults: %s %s", KafkaBootstrap(), MongoURI())
	}

	t.Setenv("DEMO_RABBITMQ_HOST", "rmq")
	t.Setenv("DEMO_RABBITMQ_PORT_AMQP", "5673")
	t.Setenv("DEMO_RABBITMQ_USER", "u")
	t.Setenv("DEMO_KAFKA_BOOTSTRAP", "k:1")
	t.Setenv("DEMO_MONGO_URI", "mongodb://m")
	// Kubernetes service-link names are never read.
	t.Setenv("DEMO_RABBITMQ_PORT", "tcp://10.0.0.1:5672")
	t.Setenv("DEMO_KAFKA_PORT", "tcp://10.0.0.2:9092")
	cfg, _ = LoadRabbitConfig()
	if cfg.URL() != "amqp://rmq:5673/" || cfg.User != "u" || KafkaBootstrap() != "k:1" || MongoURI() != "mongodb://m" {
		t.Errorf("overrides = %+v %s %s", cfg, KafkaBootstrap(), MongoURI())
	}

	t.Setenv("DEMO_RABBITMQ_PASSWORD_FILE", "")
	if _, err := LoadRabbitConfig(); err == nil {
		t.Error("a missing password file must fail")
	}
}

// fakeChannel records the declarations of a RabbitMQ channel; failAt makes
// the n-th call (from 1) fail.
type fakeChannel struct {
	calls  []string
	failAt int
}

func (c *fakeChannel) next(call string) error {
	c.calls = append(c.calls, call)
	if len(c.calls) == c.failAt {
		return &amqp.Error{Code: amqp.PreconditionFailed, Reason: "PRECONDITION_FAILED"}
	}
	return nil
}

func (c *fakeChannel) ExchangeDeclare(name, kind string, durable, autoDelete, internal, noWait bool, args amqp.Table) error {
	return c.next(fmt.Sprintf("exchange %s %s durable=%v auto=%v internal=%v args=%v", name, kind, durable, autoDelete, internal, args))
}

func (c *fakeChannel) QueueDeclare(name string, durable, autoDelete, exclusive, noWait bool, args amqp.Table) (amqp.Queue, error) {
	return amqp.Queue{Name: name}, c.next(fmt.Sprintf("queue %s durable=%v auto=%v exclusive=%v args=%v", name, durable, autoDelete, exclusive, args))
}

func (c *fakeChannel) QueueBind(name, key, exchange string, noWait bool, args amqp.Table) error {
	return c.next(fmt.Sprintf("bind %s %q %s", name, key, exchange))
}

func TestDeclareRabbitDeclaresEveryObject(t *testing.T) {
	want := []string{
		"exchange demo.go.orders.rabbitmq.dlq fanout durable=true auto=false internal=false args=map[]",
		"queue demo.go.orders.rabbitmq.dlq durable=true auto=false exclusive=false args=map[x-max-length:10]",
		`bind demo.go.orders.rabbitmq.dlq "" demo.go.orders.rabbitmq.dlq`,
		"exchange demo.go.orders.rabbitmq direct durable=true auto=false internal=false args=map[]",
		"queue demo.go.orders.rabbitmq durable=true auto=false exclusive=false args=map[x-dead-letter-exchange:demo.go.orders.rabbitmq.dlq]",
		`bind demo.go.orders.rabbitmq "order" demo.go.orders.rabbitmq`,
	}
	ch := &fakeChannel{}
	// Twice: a declaration of existing objects with the same arguments is
	// the same calls, and succeeds (idempotent).
	for range 2 {
		if err := DeclareRabbit(ch); err != nil {
			t.Fatal(err)
		}
	}
	if !reflect.DeepEqual(ch.calls, append(append([]string(nil), want...), want...)) {
		t.Errorf("calls =\n%s", strings.Join(ch.calls, "\n"))
	}
	// The x-max-length argument is an int32 (AMQP long), the same in both apps.
	for at := 1; at <= len(want); at++ {
		ch := &fakeChannel{failAt: at}
		err := DeclareRabbit(ch)
		var ae *amqp.Error
		if !errors.As(err, &ae) || len(ch.calls) != at {
			t.Errorf("failure at call %d: err=%v calls=%d (must stop there)", at, err, len(ch.calls))
		}
	}
}

// fakeRequestor answers CreateTopics with the given code or error.
type fakeRequestor struct {
	code int16
	err  error
	req  *kmsg.CreateTopicsRequest
}

func (r *fakeRequestor) Request(ctx context.Context, req kmsg.Request) (kmsg.Response, error) {
	ct, _ := req.(*kmsg.CreateTopicsRequest)
	r.req = ct
	if _, ok := ctx.Deadline(); !ok {
		return nil, errors.New("no attempt bound")
	}
	if r.err != nil {
		return nil, r.err
	}
	resp := kmsg.NewPtrCreateTopicsResponse()
	topic := kmsg.NewCreateTopicsResponseTopic()
	topic.Topic = KafkaTopic
	topic.ErrorCode = r.code
	resp.Topics = append(resp.Topics, topic)
	return resp, nil
}

func TestDeclareKafka(t *testing.T) {
	ok := &fakeRequestor{}
	if created, err := DeclareKafka(context.Background(), ok); err != nil || !created {
		t.Fatalf("created=%v err=%v", created, err)
	}
	topic := ok.req.Topics[0]
	if len(ok.req.Topics) != 1 || topic.Topic != KafkaTopic || topic.NumPartitions != 1 || topic.ReplicationFactor != 1 {
		t.Errorf("request = %+v", ok.req.Topics)
	}
	if created, err := DeclareKafka(context.Background(), &fakeRequestor{code: kerr.TopicAlreadyExists.Code}); err != nil || created {
		t.Errorf("already exists must be success, not created: %v %v", created, err)
	}
	if _, err := DeclareKafka(context.Background(), &fakeRequestor{code: kerr.InvalidReplicationFactor.Code}); !errors.Is(err, kerr.InvalidReplicationFactor) {
		t.Errorf("err = %v", err)
	}
	down := errors.New("dial tcp: connection refused")
	if _, err := DeclareKafka(context.Background(), &fakeRequestor{err: down}); !errors.Is(err, down) {
		t.Errorf("err = %v", err)
	}
}

func TestIsUnknownTopic(t *testing.T) {
	for err, want := range map[error]bool{
		kerr.UnknownTopicOrPartition:                            true,
		kerr.UnknownTopicID:                                     true,
		fmt.Errorf("produce: %w", kerr.UnknownTopicOrPartition): true,
		kerr.NotLeaderForPartition:                              false,
		errors.New("x"):                                         false,
	} {
		if IsUnknownTopic(err) != want {
			t.Errorf("IsUnknownTopic(%v) != %v", err, want)
		}
	}
	if IsUnknownTopic(nil) {
		t.Error("nil")
	}
}

func TestKafkaErrorTypeMatchesTheHelper(t *testing.T) {
	for err, want := range map[error]string{
		fmt.Errorf("x: %w", kerr.UnknownTopicID):                                  "UNKNOWN_TOPIC_ID",
		kerr.UnknownTopicOrPartition:                                              "UNKNOWN_TOPIC_OR_PARTITION",
		fmt.Errorf("%w, last err: %w", kgo.ErrRecordTimeout, kerr.UnknownTopicID): "RECORD_TIMEOUT",
		kgo.ErrClientClosed:                                                       "CLIENT_CLOSED",
		&HopError{Type: "no-assignment"}:                                          "no-assignment",
	} {
		if got := KafkaErrorType(err); got != want {
			t.Errorf("KafkaErrorType(%v) = %q, want %q", err, got, want)
		}
	}
	if KafkaErrorType(context.DeadlineExceeded) != ErrorType(context.DeadlineExceeded) {
		t.Error("other errors keep ErrorType")
	}
}

func TestPublishOutcome(t *testing.T) {
	timeout := context.DeadlineExceeded
	for name, c := range map[string]struct {
		acked    bool
		closed   bool
		waitErr  error
		code     uint16
		returned bool
		want     string
	}{
		"closed":                {acked: false, closed: true, want: "channel-closed"},
		"acked":                 {acked: true, want: ""},
		"returned no-route":     {acked: true, code: 312, returned: true, want: "no-route"},
		"returned no-consumers": {acked: true, code: 313, returned: true, want: "no-consumers"},
		"returned other":        {acked: true, code: 320, returned: true, want: "_OTHER"},
		"nacked":                {acked: false, want: "broker-nack"},
		"wait timed out":        {waitErr: timeout, returned: true, want: ErrorType(timeout)},
	} {
		err := PublishOutcome(c.acked, c.closed, c.waitErr, c.code, c.returned)
		if ErrorType(err) != c.want {
			t.Errorf("%s: error.type = %q, want %q (%v)", name, ErrorType(err), c.want, err)
		}
	}
	if !strings.Contains((&ReturnedError{Code: 312}).Error(), "312") || ErrNotConnected.Error() != "not-connected" {
		t.Error("messages")
	}
}

func TestReturnTrackerMatchesByMessageID(t *testing.T) {
	tr := NewReturnTracker()
	if _, ok := tr.Returned("a"); ok {
		t.Error("nothing returned yet")
	}
	// The library writes the return before it dispatches the ack.
	tr.Chan() <- amqp.Return{MessageId: "a", ReplyCode: amqp.NoRoute}
	tr.Chan() <- amqp.Return{ReplyCode: amqp.NoRoute} // no id: ignored
	tr.Chan() <- amqp.Return{MessageId: "b", ReplyCode: amqp.NoConsumers}
	if code, ok := tr.Returned("a"); !ok || code != amqp.NoRoute {
		t.Errorf("a: %d %v", code, ok)
	}
	if _, ok := tr.Returned("a"); ok {
		t.Error("the answer is given once")
	}
	if code, ok := tr.Returned("b"); !ok || code != amqp.NoConsumers {
		t.Errorf("b kept for its own check: %d %v", code, ok)
	}
	// Returns nobody asks about are bounded.
	for i := range maxReturnsKept + 5 {
		tr.Chan() <- amqp.Return{MessageId: fmt.Sprint(i)}
		if i%returnBuffer == returnBuffer-1 {
			tr.Returned("x")
		}
	}
	tr.Returned("x")
	if len(tr.returned) > maxReturnsKept {
		t.Errorf("kept %d returns", len(tr.returned))
	}
	// A closed channel (the AMQP channel closed) is drained without blocking.
	close(tr.ch)
	if _, ok := tr.Returned("zz"); ok {
		t.Error("closed")
	}
}

func TestReturnTrackerRunDrainsTheBuffer(t *testing.T) {
	tr := NewReturnTracker()
	done := make(chan struct{})
	stopped := make(chan struct{})
	go func() { tr.Run(done); close(stopped) }()
	// More returns than the buffer holds never block the library's reader.
	for i := range 3 * returnBuffer {
		select {
		case tr.Chan() <- amqp.Return{MessageId: fmt.Sprint(i), ReplyCode: amqp.NoRoute}:
		case <-time.After(5 * time.Second):
			t.Fatal("the buffer was not drained")
		}
	}
	close(done)
	<-stopped
	last := fmt.Sprint(3*returnBuffer - 1)
	if code, ok := tr.Returned(last); !ok || code != amqp.NoRoute {
		t.Errorf("a drained return is still answered: %d %v", code, ok)
	}
}

func TestWaitWithin(t *testing.T) {
	var wg sync.WaitGroup
	if !WaitWithin(&wg, time.Second) {
		t.Error("an empty group is done")
	}
	wg.Add(1)
	if WaitWithin(&wg, 10*time.Millisecond) {
		t.Error("a stuck loop is not waited for past the bound")
	}
	wg.Done()
}

func TestNewMessageIDIsUnique(t *testing.T) {
	a, b := NewMessageID(), NewMessageID()
	if len(a) != 32 || a == b {
		t.Errorf("ids %q %q", a, b)
	}
}

func TestCloseAMQPIgnoresClosed(t *testing.T) {
	if CloseAMQP(func() error { return amqp.ErrClosed }) != nil || CloseAMQP(func() error { return nil }) != nil {
		t.Error("closed is closed")
	}
	boom := errors.New("boom")
	if !errors.Is(CloseAMQP(func() error { return boom }), boom) {
		t.Error("other errors are kept")
	}
}

func TestSuperviseRedeclaresWithBackoff(t *testing.T) {
	logs := &demotest.Logs{}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var mu sync.Mutex
	var starts []time.Time
	// Session 1 and 2 fail to declare, 3 is established and lost (a 404 or a
	// broker restart), 4 is established and ends with ctx.
	results := []struct {
		established bool
		err         error
	}{{false, errors.New("refused")}, {false, errors.New("refused")}, {true, &HopError{Type: "channel-closed"}}, {true, nil}}
	n := 0
	done := make(chan struct{})
	go func() {
		Supervise(ctx, logs.Logger(), "rabbitmq", Backoff{Initial: 10 * time.Millisecond, Max: 15 * time.Millisecond},
			func(sctx context.Context) (bool, error) {
				mu.Lock()
				starts = append(starts, time.Now())
				r := results[n]
				n++
				mu.Unlock()
				if n == len(results) {
					cancel()
					<-sctx.Done()
				}
				return r.established, r.err
			})
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Supervise did not stop with ctx")
	}
	if n != 4 {
		t.Fatalf("sessions = %d, want 4 (declaration again after each end)", n)
	}
	// Backoff: 10 ms, then doubled and capped at 15 ms, then 10 ms again
	// after an established session.
	gaps := []time.Duration{starts[1].Sub(starts[0]), starts[2].Sub(starts[1]), starts[3].Sub(starts[2])}
	if gaps[0] < 10*time.Millisecond || gaps[1] < 15*time.Millisecond || gaps[2] < 10*time.Millisecond {
		t.Errorf("gaps = %v", gaps)
	}
	recs := logs.Records()
	if len(recs) != 3 {
		t.Fatalf("records = %+v, want one WARN per abnormal end", recs)
	}
	if recs[0].Message != "broker not reachable or not declared" || recs[0].Attrs["messaging.system.name"] != "rabbitmq" ||
		recs[2].Message != "broker session ended" || recs[2].Attrs["error.type"] != "channel-closed" {
		t.Errorf("records = %+v", recs)
	}
}

func TestSuperviseStopsDuringTheBackoff(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		Supervise(ctx, (&demotest.Logs{}).Logger(), "kafka", Backoff{Initial: time.Hour, Max: time.Hour},
			func(context.Context) (bool, error) { return false, nil })
		close(done)
	}()
	time.Sleep(10 * time.Millisecond)
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Supervise must stop in its backoff wait")
	}
}

func TestRunStepsBoundsEachStep(t *testing.T) {
	logs := &demotest.Logs{}
	var order []string
	var mu sync.Mutex
	add := func(s string) {
		mu.Lock()
		order = append(order, s)
		mu.Unlock()
	}
	steps := []Step{
		{Name: "flush", Timeout: time.Second, Run: func(context.Context) error { add("flush"); return nil }},
		{Name: "stuck", Timeout: 20 * time.Millisecond, Run: func(context.Context) error { add("stuck"); select {} }},
		{Name: "fails", Timeout: time.Second, Run: func(context.Context) error { add("fails"); return errors.New("boom") }},
		{Name: "close", Timeout: time.Second, Run: func(ctx context.Context) error {
			if _, ok := ctx.Deadline(); !ok {
				return errors.New("no deadline")
			}
			add("close")
			return nil
		}},
	}
	start := time.Now()
	RunSteps(logs.Logger(), steps...)
	if time.Since(start) > time.Second {
		t.Errorf("an overrun step must be abandoned at its timeout")
	}
	if strings.Join(order, ",") != "flush,stuck,fails,close" {
		t.Errorf("order = %v", order)
	}
	recs := logs.Records()
	if len(recs) != 2 || recs[0].Message != "shutdown step abandoned" || recs[0].Attrs["demo.step"] != "stuck" ||
		recs[1].Message != "shutdown step failed" || recs[1].Attrs["demo.step"] != "fails" {
		t.Errorf("records = %+v", recs)
	}
	if StepsBudget(steps...) != 3*time.Second+20*time.Millisecond || StepsBudget() != 0 {
		t.Errorf("budget = %v", StepsBudget(steps...))
	}
}
