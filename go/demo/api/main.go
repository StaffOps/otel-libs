// Command api is the Go demo api (specs/demo-environment DE-D2, DE-D5,
// DE-D6, DE-D8): HTTP server of POST /orders, Redis quote cache client
// (ext/otelredis), gRPC client of demo.v1.OrderService and producer of the
// order event on the Redis stream demo:go:orders, with the W3C context
// injected into the message fields. For an ok order it also sends the event
// to Kafka (ext/otelkafka) and, through the outbox relay, to RabbitMQ
// (ext/otelrabbitmq), specs/messaging-instrumentation MQ-D25.
//
// Environment (besides the OTEL_* variables): DEMO_HTTP_PORT (8080),
// DEMO_BACKEND_ADDR (demo-go-backend:50051), DEMO_REDIS_ADDR
// (demo-redis:6379), DEMO_REDIS_PASSWORD_FILE (a mounted file, DE-D13),
// DEMO_KAFKA_BOOTSTRAP (demo-kafka:9092), DEMO_RABBITMQ_HOST (demo-rabbitmq),
// DEMO_RABBITMQ_PORT_AMQP (5672), DEMO_RABBITMQ_USER (demo),
// DEMO_RABBITMQ_PASSWORD_FILE (a mounted file).
package main

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"sync"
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
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	healthpb "google.golang.org/grpc/health/grpc_health_v1"

	demov1 "github.com/staffops/otel-libs/go/demo/gen/otellibs/demo/v1"
)

func main() {
	if err := run(); err != nil {
		log.Printf("demo-go-api: %v", err)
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

	// Plaintext inside the cluster: the mesh (ztunnel) encrypts pod traffic.
	conn, err := grpc.NewClient(demokit.EnvOr("DEMO_BACKEND_ADDR", "demo-"+demokit.Lang+"-backend:50051"),
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		otelhelper.GRPCDialOption())
	if err != nil {
		return fmt.Errorf("grpc client: %w", err)
	}
	defer func() { _ = conn.Close() }()

	rabbitCfg, err := demokit.LoadRabbitConfig()
	if err != nil {
		return err
	}
	producer := &kafkaProducer{}
	if err := producer.rebuild(); err != nil {
		return err
	}
	kafka := newKafkaHop(logger, func(ctx context.Context, body []byte) error {
		return producer.client().ProduceSync(ctx, &kgo.Record{Topic: demokit.KafkaTopic, Value: body}).FirstErr()
	}, producer.rebuild)
	rmq, err := otelrabbitmq.New(otelrabbitmq.WithServerAddress(rabbitCfg.Host, rabbitCfg.Port))
	if err != nil {
		return fmt.Errorf("instrument rabbitmq: %w", err)
	}
	rabbit := &rabbitHop{logger: logger}
	decl := &declared{}

	host, port := demokit.HostPort(redisAddr, 6379)
	a := &api{
		logger:    logger,
		tracer:    otelhelper.GetTracer(demokit.TracerName),
		cache:     redisCache{rdb},
		queue:     redisQueue{rdb},
		orders:    demov1.NewOrderServiceClient(conn),
		run:       demokit.RunID(),
		redisHost: host,
		redisPort: port,
		ready:     newReadiness(readyCheck(rdb, healthpb.NewHealthClient(conn))),
		kafka:     kafka,
		rabbit:    rabbit,
		declared:  decl,
	}

	// The broker loops outlive the HTTP drain: requests in flight still send.
	brokersCtx, stopBrokers := context.WithCancel(context.Background())
	defer stopBrokers()
	var loops sync.WaitGroup
	loops.Add(2)
	go func() {
		defer loops.Done()
		demokit.Supervise(brokersCtx, logger, "kafka", demokit.DefaultBackoff,
			kafka.session(func(ctx context.Context) (bool, error) { return demokit.DeclareKafka(ctx, producer.client()) }, decl.Kafka))
	}()
	go func() {
		defer loops.Done()
		demokit.Supervise(brokersCtx, logger, "rabbitmq", demokit.DefaultBackoff,
			rabbit.session(func(ctx context.Context) (rabbitChannel, error) { return openRabbit(ctx, rabbitCfg, rmq) }, decl.Rabbit))
	}()

	srv := &http.Server{
		Addr:              ":" + strconv.Itoa(demokit.EnvPort("DEMO_HTTP_PORT", 8080)),
		Handler:           a.routes(),
		ReadHeaderTimeout: 10 * time.Second,
	}
	srvErr := make(chan error, 1)
	go func() { srvErr <- srv.ListenAndServe() }()
	logger.Info("demo api listening", "server.address", srv.Addr)

	var runErr error
	select {
	case <-ctx.Done():
	case runErr = <-srvErr:
		if errors.Is(runErr, http.ErrServerClosed) {
			runErr = nil
		}
	}
	drainCtx, cancel := context.WithTimeout(context.Background(), httpDrainTimeout)
	defer cancel()
	_ = srv.Shutdown(drainCtx)
	// MQ-D25 item 5: server stopped; flush the Kafka producer; stop the broker
	// loops (the RabbitMQ session closes its channel, then its connection),
	// waiting for them at most loopsStopTimeout; close the Kafka client; the
	// telemetry flush (deferred) comes last.
	demokit.RunSteps(logger, demokit.Step{Name: "kafka flush", Timeout: kafkaFlushTimeout, Run: func(ctx context.Context) error { return producer.client().Flush(ctx) }})
	stopBrokers()
	if !demokit.WaitWithin(&loops, loopsStopTimeout) {
		logger.Warn("broker loops still running at shutdown", "demo.timeout_seconds", loopsStopTimeout.Seconds())
	}
	demokit.RunSteps(logger,
		demokit.Step{Name: "kafka close", Timeout: kafkaCloseTimeout, Run: func(context.Context) error { producer.client().Close(); return nil }})
	return runErr
}

// rabbitSession is the api's RabbitMQ session: its own connection and one
// confirm channel with the topology declared and a return listener.
type rabbitSession struct {
	rmq     *otelrabbitmq.Instrumentation
	conn    *amqp.Connection
	ch      *amqp.Channel
	returns *demokit.ReturnTracker
	done    chan struct{}
}

// openRabbit dials (5 s bound) and opens the session; when ctx ends during
// the open the connection is closed, so a call blocked on a broker that does
// not answer returns at once.
func openRabbit(ctx context.Context, cfg demokit.RabbitConfig, rmq *otelrabbitmq.Instrumentation) (rabbitChannel, error) {
	conn, err := amqp.DialConfig(cfg.URL(), cfg.Config())
	if err != nil {
		return nil, err
	}
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	ch, err := conn.Channel()
	if err == nil {
		err = demokit.DeclareRabbit(ch)
	}
	if err == nil {
		err = ch.Confirm(false)
	}
	if err != nil {
		_ = conn.Close()
		return nil, err
	}
	s := &rabbitSession{rmq: rmq, conn: conn, ch: ch, returns: demokit.NewReturnTracker(), done: make(chan struct{})}
	ch.NotifyReturn(s.returns.Chan())
	connClosed := conn.NotifyClose(make(chan *amqp.Error, 1))
	chClosed := ch.NotifyClose(make(chan *amqp.Error, 1))
	go s.returns.Run(s.done)
	go func() {
		select {
		case <-connClosed:
		case <-chClosed:
		}
		close(s.done)
	}()
	return s, nil
}

// Send publishes mandatory with a fresh message id and waits for the
// confirmation; a return of that id makes it a failure (MQ-D25 item 2).
func (s *rabbitSession) Send(ctx context.Context, body []byte) error {
	id := demokit.NewMessageID()
	dc, err := s.rmq.PublishWithDeferredConfirm(ctx, s.ch, demokit.RabbitExchange, demokit.RabbitRoutingKey, true, false,
		amqp.Publishing{ContentType: "application/json", DeliveryMode: amqp.Persistent, MessageId: id, Body: body})
	if err != nil {
		return err
	}
	acked, waitErr := dc.WaitContext(ctx)
	code, returned := s.returns.Returned(id)
	// amqp091 resolves pending confirmations as not acked when the channel or
	// connection closes: that is a closed channel, not a broker nack.
	closed := s.ch.IsClosed() || s.conn.IsClosed()
	return demokit.PublishOutcome(acked, closed, waitErr, code, returned)
}

func (s *rabbitSession) Done() <-chan struct{} { return s.done }

func (s *rabbitSession) CloseSteps() []demokit.Step {
	return []demokit.Step{
		{Name: "rabbitmq channel close", Timeout: rabbitChannelCloseTimeout, Run: func(context.Context) error { return demokit.CloseAMQP(s.ch.Close) }},
		{Name: "rabbitmq connection close", Timeout: rabbitConnCloseTimeout, Run: func(context.Context) error { return demokit.CloseAMQP(s.conn.Close) }},
	}
}

// readyCheck reports whether Redis answers PING and the backend's
// grpc.health.v1 answers SERVING, each within one second (DE-D11 r3.6). It
// runs untraced; the gRPC client handler also drops health RPCs.
func readyCheck(rdb *redis.Client, health healthpb.HealthClient) func(ctx context.Context) bool {
	return func(ctx context.Context) bool {
		ctx, cancel := context.WithTimeout(demokit.Untraced(ctx), time.Second)
		defer cancel()
		if rdb.Ping(ctx).Err() != nil {
			return false
		}
		resp, err := health.Check(ctx, &healthpb.HealthCheckRequest{})
		return err == nil && resp.GetStatus() == healthpb.HealthCheckResponse_SERVING
	}
}

// redisCache is the quote cache on the instrumented client.
type redisCache struct{ rdb *redis.Client }

// Get returns the cached quote; found is false on a miss.
func (c redisCache) Get(ctx context.Context, key string) (string, bool, error) {
	v, err := c.rdb.Get(ctx, key).Result()
	if errors.Is(err, redis.Nil) {
		return "", false, nil
	}
	return v, err == nil, err
}

func (c redisCache) Set(ctx context.Context, key, value string, ttl time.Duration) error {
	return c.rdb.Set(ctx, key, value, ttl).Err()
}

// redisQueue appends order events to the stream.
type redisQueue struct{ rdb *redis.Client }

func (q redisQueue) Add(ctx context.Context, stream string, values map[string]any) (string, error) {
	return q.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: stream,
		MaxLen: demokit.StreamMaxLen,
		Approx: true,
		Values: values,
	}).Result()
}

// kafkaProducer holds the api's franz-go producer client, which the Kafka
// hop replaces after an unknown-topic-id result: a fresh client loads fresh
// metadata with the recreated topic's id. One otelkafka.Kafka per client.
type kafkaProducer struct {
	mu sync.RWMutex
	cl *kgo.Client
}

func (p *kafkaProducer) client() *kgo.Client {
	p.mu.RLock()
	defer p.mu.RUnlock()
	return p.cl
}

// rebuild builds a new client and swaps it in; the old one is closed in the
// background (its buffered records fail with CLIENT_CLOSED, which ends their
// send spans).
func (p *kafkaProducer) rebuild() error {
	inst, err := otelkafka.New()
	if err != nil {
		return fmt.Errorf("instrument kafka: %w", err)
	}
	cl, err := kgo.NewClient(append([]kgo.Opt{
		kgo.SeedBrokers(demokit.KafkaBootstrap()),
		kgo.ClientID(demokit.KafkaClientID("api")),
		kgo.RequiredAcks(kgo.AllISRAcks()),
		kgo.MetadataMaxAge(30 * time.Second),
		// A send opened during an outage ends within 10 s (MX19 cross-language rule).
		kgo.RecordDeliveryTimeout(10 * time.Second),
		// Not idempotent: franz-go never fails an idempotent record once a
		// request was sent (producer.go:592-596, v1.22.4), so after a broker
		// replacement the records, their promises and the helper's send spans
		// stayed open; without it the context or the delivery timeout ends them.
		kgo.DisableIdempotentWrite(),
	}, inst.ClientOpts()...)...)
	if err != nil {
		return fmt.Errorf("kafka client: %w", err)
	}
	p.mu.Lock()
	old := p.cl
	p.cl = cl
	p.mu.Unlock()
	if old != nil {
		go old.Close()
	}
	return nil
}
