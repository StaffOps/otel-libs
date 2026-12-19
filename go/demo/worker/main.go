// Command worker is the Go demo worker (specs/demo-environment DE-D2, DE-D5,
// DE-D6, DE-D7): it drives the fixed scenario cycle against the api (one
// POST /orders per interval, each in a new root span demo.drive) and consumes
// the order events of the Redis stream demo:go:orders (one CONSUMER span per
// message, with the producer's context as parent and as its one link). It also
// consumes the Kafka topic demo.go.orders.kafka (ext/otelkafka) and the
// RabbitMQ queue demo.go.orders.rabbitmq (ext/otelrabbitmq), nacking every
// tenth RabbitMQ message to the dead-letter queue, whose depth it reports as
// a gauge (specs/messaging-instrumentation MQ-D25).
//
// Environment (besides the OTEL_* variables): DEMO_API_URL
// (http://demo-go-api:8080), DEMO_REDIS_ADDR (demo-redis:6379),
// DEMO_REDIS_PASSWORD_FILE (a mounted file, DE-D13), DEMO_INTERVAL_SECONDS
// (5), DEMO_POLL_SECONDS (2), DEMO_KAFKA_BOOTSTRAP (demo-kafka:9092),
// DEMO_RABBITMQ_HOST (demo-rabbitmq), DEMO_RABBITMQ_PORT_AMQP (5672),
// DEMO_RABBITMQ_USER (demo), DEMO_RABBITMQ_PASSWORD_FILE (a mounted file).
package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"github.com/redis/go-redis/v9"
	"github.com/redis/go-redis/v9/maintnotifications"
	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	"github.com/staffops/otel-libs/go/ext/otelkafka"
	"github.com/staffops/otel-libs/go/ext/otelrabbitmq"
	"github.com/staffops/otel-libs/go/ext/otelredis"
	"github.com/twmb/franz-go/pkg/kgo"
)

func main() {
	if err := run(); err != nil {
		log.Printf("demo-go-worker: %v", err)
		os.Exit(1)
	}
}

func run() error {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	logger, flush, err := demokit.Setup(ctx)
	if err != nil {
		return err
	}
	defer flush()

	password, err := demokit.ReadSecretFile("DEMO_REDIS_PASSWORD_FILE")
	if err != nil {
		return err
	}
	redisAddr := demokit.EnvOr("DEMO_REDIS_ADDR", "demo-redis:6379")
	// Maintenance notifications off: go-redis v9.23 otherwise sends CLIENT
	// MAINT_NOTIFICATIONS ON per new connection, which Redis 7.4 rejects with
	// ERR, leaving an ERROR span per connection (DE3a smoke, 2026-11-16).
	rdb := redis.NewClient(&redis.Options{
		Addr:                     redisAddr,
		Password:                 password,
		MaintNotificationsConfig: &maintnotifications.Config{Mode: maintnotifications.ModeDisabled},
	})
	defer func() { _ = rdb.Close() }()
	if err := otelredis.Instrument(rdb); err != nil {
		return fmt.Errorf("instrument redis: %w", err)
	}

	consumer, _ := os.Hostname()
	if consumer == "" {
		consumer = "worker"
	}
	host, port := demokit.HostPort(redisAddr, 6379)
	w := &worker{
		logger:    logger,
		tracer:    otelhelper.GetTracer(demokit.TracerName),
		http:      &http.Client{Transport: otelhelper.NewHTTPTransport(nil), Timeout: 10 * time.Second},
		probe:     &http.Client{Timeout: 2 * time.Second},
		apiURL:    strings.TrimRight(demokit.EnvOr("DEMO_API_URL", "http://demo-"+demokit.Lang+"-api:8080"), "/"),
		stream:    redisStream{rdb: rdb, consumer: consumer},
		redisHost: host,
		redisPort: port,
	}

	if err := w.ensureGroup(ctx); err != nil {
		return err
	}

	rabbitCfg, err := demokit.LoadRabbitConfig()
	if err != nil {
		return err
	}
	rmq, err := otelrabbitmq.New(otelrabbitmq.WithServerAddress(rabbitCfg.Host, rabbitCfg.Port))
	if err != nil {
		return fmt.Errorf("instrument rabbitmq: %w", err)
	}
	kafka := &kafkaHop{logger: logger, declare: declareKafka, open: openKafka}
	rabbit := &rabbitHop{logger: logger, proc: rmq,
		open: func(ctx context.Context) (rabbitConsumer, error) { return openRabbit(ctx, rabbitCfg, rmq) }}

	// The consumers stop at SIGTERM, during the drive grace (MQ-D25 item 5):
	// they are waited for at most consumerStopTimeout from SIGTERM.
	var consumers sync.WaitGroup
	consumers.Add(2)
	go func() {
		defer consumers.Done()
		demokit.Supervise(ctx, logger, "kafka", demokit.DefaultBackoff, kafka.session)
	}()
	go func() {
		defer consumers.Done()
		demokit.Supervise(ctx, logger, "rabbitmq", demokit.DefaultBackoff, rabbit.session)
	}()
	consumersStopped := make(chan bool, 1)
	go func() {
		<-ctx.Done()
		consumersStopped <- demokit.WaitWithin(&consumers, consumerStopTimeout)
	}()

	var wg sync.WaitGroup
	wg.Add(2)
	go func() {
		defer wg.Done()
		// No demo.drive before the api (and through it Redis and the backend)
		// is ready: start-up errors are not demo scenarios (DE-D11 r3.6).
		if !w.waitForAPI(ctx, time.Second) {
			return
		}
		// Drives in flight are not cancelled by SIGTERM: each ends under the
		// client's 10 s timeout and driveEvery waits for it, at most driveGrace (DE-D7 amendment
		// 2026-12-01, DE19).
		driveCtx := context.WithoutCancel(ctx)
		driveEvery(ctx, demokit.EnvSeconds("DEMO_INTERVAL_SECONDS", 5*time.Second), driveGrace,
			func(seq uint64) { w.drive(driveCtx, seq) }, w.skippedDrives)
	}()
	go func() {
		defer wg.Done()
		every(ctx, demokit.EnvSeconds("DEMO_POLL_SECONDS", 2*time.Second), func(uint64) { w.poll(ctx) })
	}()
	logger.Info("demo worker started", "messaging.destination.name", demokit.StreamKey)
	wg.Wait()
	if !<-consumersStopped {
		logger.Warn("consumers still running at shutdown", "demo.timeout_seconds", consumerStopTimeout.Seconds())
	}
	return nil
}

// ensureGroup creates the consumer group (and the stream), waiting for Redis
// for up to a minute; an existing group is fine.
func (w *worker) ensureGroup(ctx context.Context) error {
	var err error
	for attempt := 1; attempt <= 30; attempt++ {
		if err = w.stream.CreateGroup(ctx); err == nil {
			return nil
		}
		w.logger.Warn("consumer group not ready", "attempt", attempt, "error", err.Error())
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(2 * time.Second):
		}
	}
	return fmt.Errorf("create consumer group: %w", err)
}

// redisStream is the queue side of the worker on the instrumented client.
type redisStream struct {
	rdb      *redis.Client
	consumer string
}

// CreateGroup makes sure the consumer group exists, created at "$" with
// MKSTREAM (DE-D7 r3.5). It looks first (TYPE, then XINFO GROUPS) so an
// existing group (BUSYGROUP) or a missing stream (XINFO's "no such key") never
// costs a failing command, which would be an ERROR span. A BUSYGROUP from a
// concurrent creator is still accepted.
func (s redisStream) CreateGroup(ctx context.Context) error {
	typ, err := s.rdb.Type(ctx, demokit.StreamKey).Result()
	if err != nil {
		return err
	}
	if typ == "stream" {
		groups, err := s.rdb.XInfoGroups(ctx, demokit.StreamKey).Result()
		if err != nil {
			return err
		}
		for _, g := range groups {
			if g.Name == demokit.ConsumerGroup {
				return nil
			}
		}
	}
	err = s.rdb.XGroupCreateMkStream(ctx, demokit.StreamKey, demokit.ConsumerGroup, "$").Err()
	if err != nil && strings.HasPrefix(err.Error(), "BUSYGROUP") {
		return nil
	}
	return err
}

// Read is XREADGROUP COUNT 10 without BLOCK (DE-D5). go-redis adds BLOCK for
// any Block >= 0 (BLOCK 0 waits forever), so Block is -1.
func (s redisStream) Read(ctx context.Context) ([]message, error) {
	res, err := s.rdb.XReadGroup(ctx, &redis.XReadGroupArgs{
		Group:    demokit.ConsumerGroup,
		Consumer: s.consumer,
		Streams:  []string{demokit.StreamKey, ">"},
		Count:    10,
		Block:    -1,
	}).Result()
	if errors.Is(err, redis.Nil) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var out []message
	for _, st := range res {
		for _, m := range st.Messages {
			out = append(out, message{ID: m.ID, Values: m.Values})
		}
	}
	return out, nil
}

func (s redisStream) Ack(ctx context.Context, id string) error {
	return s.rdb.XAck(ctx, demokit.StreamKey, demokit.ConsumerGroup, id).Err()
}

// declareKafka creates the topic on a short-lived uninstrumented client.
func declareKafka(ctx context.Context) (bool, error) {
	cl, err := kgo.NewClient(kgo.SeedBrokers(demokit.KafkaBootstrap()), kgo.ClientID(demokit.KafkaClientID("worker")))
	if err != nil {
		return false, err
	}
	defer cl.Close()
	return demokit.DeclareKafka(ctx, cl)
}

// kgoConsumer is a consumer-group client with the helper's hooks; auto-commit
// off, a new group starts at the earliest offset (MQ-D25 items 2 and 3).
type kgoConsumer struct {
	cl       *kgo.Client
	inst     *otelkafka.Kafka
	assigned atomic.Bool
}

func openKafka() (kafkaConsumer, error) {
	inst, err := otelkafka.New()
	if err != nil {
		return nil, err
	}
	c := &kgoConsumer{inst: inst}
	cl, err := kgo.NewClient(append([]kgo.Opt{
		kgo.SeedBrokers(demokit.KafkaBootstrap()),
		kgo.ClientID(demokit.KafkaClientID("worker")),
		kgo.ConsumerGroup(demokit.KafkaGroup),
		kgo.OnPartitionsAssigned(func(_ context.Context, _ *kgo.Client, m map[string][]int32) {
			if len(m[demokit.KafkaTopic]) > 0 {
				c.assigned.Store(true)
			}
		}),
		kgo.OnPartitionsRevoked(func(context.Context, *kgo.Client, map[string][]int32) { c.assigned.Store(false) }),
		kgo.OnPartitionsLost(func(context.Context, *kgo.Client, map[string][]int32) { c.assigned.Store(false) }),
		kgo.ConsumeTopics(demokit.KafkaTopic),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()),
		kgo.DisableAutoCommit(),
		kgo.MetadataMaxAge(30 * time.Second),
	}, inst.ClientOpts()...)...)
	if err != nil {
		return nil, err
	}
	c.cl = cl
	return c, nil
}

// Poll waits at most pollWait, so the session can check its assignment; the
// poll's own deadline and the caller's cancellation are not fetch errors.
func (c *kgoConsumer) Poll(ctx context.Context) ([]*kgo.Record, error) {
	pctx, cancel := context.WithTimeout(ctx, pollWait)
	defer cancel()
	fetches := c.cl.PollFetches(pctx)
	var first error
	fetches.EachError(func(_ string, _ int32, err error) {
		if errors.Is(err, context.DeadlineExceeded) || errors.Is(err, context.Canceled) || errors.Is(err, kgo.ErrClientClosed) {
			return
		}
		if first == nil || (demokit.IsUnknownTopic(err) && !demokit.IsUnknownTopic(first)) {
			first = err
		}
	})
	return fetches.Records(), first
}

func (c *kgoConsumer) Assigned() bool { return c.assigned.Load() }

func (c *kgoConsumer) Process(ctx context.Context, rec *kgo.Record, fn func(context.Context) error) error {
	return c.inst.Process(ctx, rec, fn)
}

func (c *kgoConsumer) Commit(ctx context.Context, rec *kgo.Record) error {
	return c.cl.CommitRecords(ctx, rec)
}

func (c *kgoConsumer) CloseSteps() []demokit.Step {
	return []demokit.Step{
		{Name: "kafka final commit", Timeout: kafkaFinalCommitTimeout, Run: c.cl.CommitUncommittedOffsets},
		{Name: "kafka close", Timeout: kafkaCloseTimeout, Run: func(context.Context) error { c.cl.Close(); return nil }},
	}
}

// amqpConsumer is one RabbitMQ session of the worker.
type amqpConsumer struct {
	conn       *amqp.Connection
	ch         *amqp.Channel
	gauge      *otelrabbitmq.QueueDepth
	deliveries <-chan amqp.Delivery
}

// openRabbit dials (5 s bound) and opens the session; when ctx ends during
// the open the connection is closed, so a call blocked on a broker that does
// not answer returns at once.
func openRabbit(ctx context.Context, cfg demokit.RabbitConfig, rmq *otelrabbitmq.Instrumentation) (rabbitConsumer, error) {
	conn, err := amqp.DialConfig(cfg.URL(), cfg.Config())
	if err != nil {
		return nil, err
	}
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	c := &amqpConsumer{conn: conn}
	c.ch, err = conn.Channel()
	if err == nil {
		err = c.ch.Qos(10, 0, false)
	}
	if err == nil {
		err = demokit.DeclareRabbit(c.ch)
	}
	if err == nil {
		c.deliveries, err = otelrabbitmq.Consume(c.ch, demokit.RabbitQueue, "", false, false, false, false, nil)
	}
	if err == nil {
		c.gauge, err = rmq.RegisterQueueDepth(conn, []string{demokit.RabbitDLQ},
			otelrabbitmq.WithQueueDepthTimeout(time.Second))
	}
	if err != nil {
		_ = conn.Close()
		return nil, err
	}
	return c, nil
}

func (c *amqpConsumer) Deliveries() <-chan amqp.Delivery { return c.deliveries }

func (c *amqpConsumer) CloseSteps() []demokit.Step {
	return []demokit.Step{
		{Name: "rabbitmq gauge unregister", Timeout: gaugeUnregisterTimeout, Run: func(context.Context) error { return c.gauge.Unregister() }},
		{Name: "rabbitmq channel close", Timeout: rabbitChannelCloseTimeout, Run: func(context.Context) error { return demokit.CloseAMQP(c.ch.Close) }},
		{Name: "rabbitmq connection close", Timeout: rabbitConnCloseTimeout, Run: func(context.Context) error { return demokit.CloseAMQP(c.conn.Close) }},
	}
}
