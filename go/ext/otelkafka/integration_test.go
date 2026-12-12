package otelkafka

// Tests against a real Kafka broker (PARITY_KAFKA_BOOTSTRAP, the CI service
// container; skipped without it unless PARITY_REQUIRE_KAFKA is set): the hooks
// on real produce calls, the record a consumer gets, a broker failure and a
// fire-and-forget failure (specs/messaging-instrumentation MX5). The broker
// creates no topic on its own (auto-create is off in CI): each test creates
// the topics it uses, which never collide with the parity cases' topics.

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
	"github.com/twmb/franz-go/pkg/kmsg"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

const (
	envKafkaBootstrap   = "PARITY_KAFKA_BOOTSTRAP"
	envKafkaRequire     = "PARITY_REQUIRE_KAFKA"
	integrationTopic    = "otelkafka.it.messages"
	integrationSmall    = "otelkafka.it.small"
	smallTopicMaxBytes  = "1024"
	integrationClientID = "otelkafka-it"
)

func bootstrap(t *testing.T) string {
	t.Helper()
	addr := os.Getenv(envKafkaBootstrap)
	if addr == "" {
		if os.Getenv(envKafkaRequire) != "" {
			t.Fatalf("%s is set but %s is not", envKafkaRequire, envKafkaBootstrap)
		}
		t.Skipf("needs a Kafka broker (%s unset)", envKafkaBootstrap)
	}
	return addr
}

// topicSpec is a topic to create with one partition and replication 1.
type topicSpec struct {
	name    string
	configs map[string]string
}

// createTopics creates the topics with an uninstrumented client; one that
// already exists is fine.
func createTopics(ctx context.Context, cl *kgo.Client, topics ...topicSpec) error {
	req := kmsg.NewPtrCreateTopicsRequest()
	req.TimeoutMillis = 30000
	for _, ts := range topics {
		rt := kmsg.NewCreateTopicsRequestTopic()
		rt.Topic = ts.name
		rt.NumPartitions = 1
		rt.ReplicationFactor = 1
		for name, value := range ts.configs {
			c := kmsg.NewCreateTopicsRequestTopicConfig()
			c.Name = name
			v := value
			c.Value = &v
			rt.Configs = append(rt.Configs, c)
		}
		req.Topics = append(req.Topics, rt)
	}
	resp, err := req.RequestWith(ctx, cl)
	if err != nil {
		return err
	}
	for _, rt := range resp.Topics {
		if err := kerr.ErrorForCode(rt.ErrorCode); err != nil && !errors.Is(err, kerr.TopicAlreadyExists) {
			return fmt.Errorf("topic %s: %w", rt.Topic, err)
		}
	}
	return nil
}

// randomBytes is n incompressible bytes.
func randomBytes(n int) []byte {
	b := make([]byte, n)
	_, _ = rand.Read(b)
	return b
}

// pollRecord polls cl until it gets the record at partition/offset.
func pollRecord(ctx context.Context, cl *kgo.Client, partition int32, offset int64) (*kgo.Record, error) {
	var last error
	for {
		if err := ctx.Err(); err != nil {
			return nil, fmt.Errorf("record %d@%d not consumed (last fetch error: %v): %w", partition, offset, last, err)
		}
		pctx, cancel := context.WithTimeout(ctx, 5*time.Second)
		fetches := cl.PollFetches(pctx)
		cancel()
		var found *kgo.Record
		fetches.EachRecord(func(r *kgo.Record) {
			if found == nil && r.Partition == partition && r.Offset == offset {
				found = r
			}
		})
		if found != nil {
			return found, nil
		}
		for _, fe := range fetches.Errors() {
			if !errors.Is(fe.Err, context.DeadlineExceeded) && !errors.Is(fe.Err, context.Canceled) {
				last = fe.Err
			}
		}
	}
}

func TestIntegrationSendAndProcess(t *testing.T) {
	// MQ2, MQ4, MQ6, MQ7 against a broker: the acknowledged send span has the
	// partition and offset, the consumed record carries the injected headers,
	// the process span is the send span's child and the handler sees the
	// baggage.
	addr := bootstrap(t)
	useW3C(t)
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	admin, err := kgo.NewClient(kgo.SeedBrokers(addr))
	if err != nil {
		t.Fatal(err)
	}
	defer admin.Close()
	if err := createTopics(ctx, admin, topicSpec{name: integrationTopic}, topicSpec{name: integrationSmall, configs: map[string]string{"max.message.bytes": smallTopicMaxBytes}}); err != nil {
		t.Fatal(err)
	}

	p := newTestProviders(t, sdktrace.AlwaysSample())
	kp := p.kafka(t)
	producer, err := kgo.NewClient(append([]kgo.Opt{kgo.SeedBrokers(addr), kgo.ClientID(integrationClientID),
		kgo.ProducerBatchCompression(kgo.NoCompression())}, kp.ClientOpts()...)...)
	if err != nil {
		t.Fatal(err)
	}
	defer producer.Close()
	bag, _ := baggage.Parse("it=1")
	appCtx, app := p.tp.Tracer("app").Start(baggage.ContextWithBaggage(ctx, bag), "app")
	sent, err := producer.ProduceSync(appCtx, &kgo.Record{Topic: integrationTopic, Value: []byte("hello")}).First()
	app.End()
	if err != nil {
		t.Fatal(err)
	}
	send := p.span(t, "send "+integrationTopic)
	a := attrsOf(send)
	if a["messaging.destination.partition.id"] != "0" || a["kafka.offset"] != sent.Offset || a["messaging.client.id"] != integrationClientID ||
		send.Parent.SpanID() != app.SpanContext().SpanID() || send.Status.Code != codes.Unset {
		t.Errorf("send span: parent %v status %v attributes %v", send.Parent.SpanID(), send.Status, a)
	}

	kc := p.kafka(t)
	consumer, err := kgo.NewClient(append([]kgo.Opt{kgo.SeedBrokers(addr), kgo.ClientID(integrationClientID),
		kgo.ConsumerGroup("otelkafka-it-group"), kgo.ConsumeTopics(integrationTopic),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()), kgo.DisableAutoCommit(),
		kgo.FetchMaxWait(250 * time.Millisecond)}, kc.ClientOpts()...)...)
	if err != nil {
		t.Fatal(err)
	}
	defer consumer.Close()
	got, err := pollRecord(ctx, consumer, sent.Partition, sent.Offset)
	if err != nil {
		t.Fatal(err)
	}
	if tp := headerValues(got.Headers, "traceparent"); len(tp) != 1 || !strings.Contains(tp[0], send.SpanContext.SpanID().String()) {
		t.Errorf("consumed traceparent = %v", tp)
	}
	var seen string
	if err := kc.Process(ctx, got, func(hctx context.Context) error {
		seen = baggage.FromContext(hctx).Member("it").Value()
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	proc := p.span(t, "process "+integrationTopic)
	pa := attrsOf(proc)
	if proc.Parent.SpanID() != send.SpanContext.SpanID() || pa["messaging.consumer.group.name"] != "otelkafka-it-group" ||
		pa["kafka.offset"] != sent.Offset || seen != "1" {
		t.Errorf("process span: parent %v attributes %v baggage %q", proc.Parent.SpanID(), pa, seen)
	}

	// A record over the topic's max.message.bytes, not compressible and sent
	// without compression: the broker answers code 10 (MQ11, design MQ-D21).
	_, err = producer.ProduceSync(ctx, &kgo.Record{Topic: integrationSmall, Value: randomBytes(2048)}).First()
	if !errors.Is(err, kerr.MessageTooLarge) {
		t.Errorf("oversize send: %v, want MESSAGE_TOO_LARGE", err)
	}
	// The same failure through a fire-and-forget Produce marks its span too.
	done := make(chan error, 1)
	producer.Produce(ctx, &kgo.Record{Topic: integrationSmall, Value: randomBytes(2048)}, func(_ *kgo.Record, err error) { done <- err })
	select {
	case <-done:
	case <-ctx.Done():
		t.Fatal("no promise for the fire-and-forget send")
	}
	var failed int
	for _, s := range p.exp.GetSpans() {
		if s.Name == "send "+integrationSmall {
			failed++
			if attrsOf(s)["error.type"] != "MESSAGE_TOO_LARGE" || s.Status.Code != codes.Error {
				t.Errorf("oversize span: status %v attributes %v", s.Status, attrsOf(s))
			}
		}
	}
	if failed != 2 {
		t.Errorf("oversize send spans = %d, want 2", failed)
	}
}
