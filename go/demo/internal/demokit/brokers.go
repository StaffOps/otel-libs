package demokit

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
	"github.com/twmb/franz-go/pkg/kmsg"
)

// Names of the messaging and MongoDB leg (specs/messaging-instrumentation
// MQ-D25 item 1, specs/mongodb-instrumentation MG-D10): one set per language,
// different per system, so every span name and metric label belongs to one hop.
const (
	// KafkaTopic is the per-language topic (one partition, replication 1).
	KafkaTopic = "demo." + Lang + ".orders.kafka"
	// KafkaGroup is the worker's consumer group.
	KafkaGroup = "demo-workers-" + Lang
	// RabbitExchange is the direct exchange the api publishes to.
	RabbitExchange = "demo." + Lang + ".orders.rabbitmq"
	// RabbitQueue is the worker's queue, bound to RabbitExchange with RabbitRoutingKey.
	RabbitQueue = RabbitExchange
	// RabbitRoutingKey is the binding and publish key.
	RabbitRoutingKey = "order"
	// RabbitDLX is the fanout dead-letter exchange of RabbitQueue.
	RabbitDLX = RabbitExchange + ".dlq"
	// RabbitDLQ is the dead-letter queue, bound to RabbitDLX, without a consumer.
	RabbitDLQ = RabbitDLX
	// RabbitDLQMaxLength caps the dead-letter queue (MQ-D25 item 5).
	RabbitDLQMaxLength = 10
	// MongoDatabase differs from the PostgreSQL database demo_<lang>: the
	// Collector names a database node by db.namespace (MG-D2).
	MongoDatabase = "demo_mongo_" + Lang
	// MongoCollection holds one document per ok order id.
	MongoCollection = "orders"
)

// KafkaClientID is the Kafka client.id of a demo app ("api" or "worker"):
// demo-<lang>-<role> (MQ-D25 item 9, MX15 follow-up).
func KafkaClientID(role string) string { return "demo-" + Lang + "-" + role }

// KafkaBootstrap is the bootstrap address (DEMO_KAFKA_BOOTSTRAP). Never
// DEMO_KAFKA_PORT: Kubernetes service links define that name.
func KafkaBootstrap() string { return EnvOr("DEMO_KAFKA_BOOTSTRAP", "demo-kafka:9092") }

// RabbitConfig is where and as whom the apps connect to RabbitMQ.
type RabbitConfig struct {
	Host     string
	Port     int
	User     string
	Password string
}

// URL is the AMQP URL without credentials: the password goes only into the
// SASL setting of the connection (DE-D13), never into a URL string.
func (c RabbitConfig) URL() string { return fmt.Sprintf("amqp://%s:%d/", c.Host, c.Port) }

// Config is the connection config: PLAIN credentials, vhost "/", a 5 s dial
// timeout.
func (c RabbitConfig) Config() amqp.Config {
	return amqp.Config{
		SASL:  []amqp.Authentication{&amqp.PlainAuth{Username: c.User, Password: c.Password}},
		Vhost: "/",
		Dial:  amqp.DefaultDial(5 * time.Second),
	}
}

// LoadRabbitConfig reads DEMO_RABBITMQ_HOST, DEMO_RABBITMQ_PORT_AMQP,
// DEMO_RABBITMQ_USER and the password file DEMO_RABBITMQ_PASSWORD_FILE.
// Never DEMO_RABBITMQ_PORT: Kubernetes service links define that name.
func LoadRabbitConfig() (RabbitConfig, error) {
	password, err := ReadSecretFile("DEMO_RABBITMQ_PASSWORD_FILE")
	if err != nil {
		return RabbitConfig{}, err
	}
	return RabbitConfig{
		Host:     EnvOr("DEMO_RABBITMQ_HOST", "demo-rabbitmq"),
		Port:     EnvPort("DEMO_RABBITMQ_PORT_AMQP", 5672),
		User:     EnvOr("DEMO_RABBITMQ_USER", "demo"),
		Password: password,
	}, nil
}

// CloseAMQP runs close (Channel.Close, Connection.Close) and treats an
// already closed channel or connection as closed: a lost session is closed
// again at its end.
func CloseAMQP(close func() error) error {
	if err := close(); err != nil && !errors.Is(err, amqp.ErrClosed) {
		return err
	}
	return nil
}

// MongoURI is the backend's connection string (DEMO_MONGO_URI).
func MongoURI() string { return EnvOr("DEMO_MONGO_URI", "mongodb://demo-mongo:27017/?replicaSet=demo") }

// RabbitDeclarer is the part of *amqp.Channel the declaration uses.
type RabbitDeclarer interface {
	ExchangeDeclare(name, kind string, durable, autoDelete, internal, noWait bool, args amqp.Table) error
	QueueDeclare(name string, durable, autoDelete, exclusive, noWait bool, args amqp.Table) (amqp.Queue, error)
	QueueBind(name, key, exchange string, noWait bool, args amqp.Table) error
}

// DeclareRabbit declares every object of the RabbitMQ hop (MQ-D25 item 2):
// the fanout dead-letter exchange, the dead-letter queue (x-max-length 10)
// and its binding, the direct exchange, the queue with its
// x-dead-letter-exchange and its binding "order". The api and the worker call
// this one function, so the arguments are identical; an object that already
// exists with them is declared again without error.
func DeclareRabbit(ch RabbitDeclarer) error {
	steps := []func() error{
		func() error {
			return ch.ExchangeDeclare(RabbitDLX, amqp.ExchangeFanout, true, false, false, false, nil)
		},
		func() error {
			_, err := ch.QueueDeclare(RabbitDLQ, true, false, false, false,
				amqp.Table{"x-max-length": int32(RabbitDLQMaxLength)})
			return err
		},
		func() error { return ch.QueueBind(RabbitDLQ, "", RabbitDLX, false, nil) },
		func() error {
			return ch.ExchangeDeclare(RabbitExchange, amqp.ExchangeDirect, true, false, false, false, nil)
		},
		func() error {
			_, err := ch.QueueDeclare(RabbitQueue, true, false, false, false,
				amqp.Table{"x-dead-letter-exchange": RabbitDLX})
			return err
		},
		func() error { return ch.QueueBind(RabbitQueue, RabbitRoutingKey, RabbitExchange, false, nil) },
	}
	for _, step := range steps {
		if err := step(); err != nil {
			return fmt.Errorf("declare rabbitmq topology: %w", err)
		}
	}
	return nil
}

// KafkaDeclareTimeout bounds one topic declaration attempt.
const KafkaDeclareTimeout = 10 * time.Second

// KafkaTopicCheckEvery is how often the api and the worker declare the topic
// again while they run: a replaced broker (emptyDir) loses its topics, and a
// client waiting for the topic's metadata may report no error at all.
const KafkaTopicCheckEvery = 30 * time.Second

// DeclareKafka creates KafkaTopic (one partition, replication 1; broker auto
// creation is off, MQ-D25 item 2), each attempt bounded by
// KafkaDeclareTimeout. TOPIC_ALREADY_EXISTS is success; created is true when
// this call created the topic (it was missing).
func DeclareKafka(ctx context.Context, r kmsg.Requestor) (created bool, err error) {
	ctx, cancel := context.WithTimeout(ctx, KafkaDeclareTimeout)
	defer cancel()
	req := kmsg.NewPtrCreateTopicsRequest()
	req.TimeoutMillis = 10000
	rt := kmsg.NewCreateTopicsRequestTopic()
	rt.Topic = KafkaTopic
	rt.NumPartitions = 1
	rt.ReplicationFactor = 1
	req.Topics = append(req.Topics, rt)
	resp, err := req.RequestWith(ctx, r)
	if err != nil {
		return false, fmt.Errorf("create topic %s: %w", KafkaTopic, err)
	}
	for _, t := range resp.Topics {
		switch err := kerr.ErrorForCode(t.ErrorCode); {
		case err == nil:
			created = created || t.Topic == KafkaTopic
		case !errors.Is(err, kerr.TopicAlreadyExists):
			return false, fmt.Errorf("create topic %s: %w", t.Topic, err)
		}
	}
	return created, nil
}

// IsUnknownTopic reports a Kafka unknown-topic or topic-id error: the topic
// was deleted (a replaced broker loses it) and must be declared again.
func IsUnknownTopic(err error) bool {
	return errors.Is(err, kerr.UnknownTopicOrPartition) || errors.Is(err, kerr.UnknownTopicID)
}

// kafkaClientErrorNames are franz-go's client errors with their stable
// error.type names, checked first (ErrRecordTimeout may wrap the last broker
// error): the rule ext/otelkafka applies to its send spans (telemetry.go
// sendErrorType), so the demo's WARN record and the send span agree.
var kafkaClientErrorNames = []struct {
	err  error
	name string
}{
	{kgo.ErrRecordTimeout, "RECORD_TIMEOUT"},
	{kgo.ErrRecordRetries, "RECORD_RETRIES"},
	{kgo.ErrMaxBuffered, "MAX_BUFFERED"},
	{kgo.ErrClientClosed, "CLIENT_CLOSED"},
}

// KafkaErrorType is the error.type of a failed Kafka send or fetch, as
// ext/otelkafka names it: a franz-go client error's stable name, else the
// Kafka protocol error name of a kerr.Error in the chain (UNKNOWN_TOPIC_ID),
// else ErrorType.
func KafkaErrorType(err error) string {
	for _, f := range kafkaClientErrorNames {
		if errors.Is(err, f.err) {
			return f.name
		}
	}
	var ke *kerr.Error
	if errors.As(err, &ke) && ke != nil && ke.Message != "" {
		return ke.Message
	}
	return ErrorType(err)
}

// HopError is a messaging hop failure the demo names itself; ErrorType gives
// the WARN record's error.type.
type HopError struct{ Type string }

func (e *HopError) Error() string { return e.Type }

// ErrorType is the pinned error.type of the failure.
func (e *HopError) ErrorType() string { return e.Type }

var (
	// ErrNotConnected is a publish while the RabbitMQ session is down.
	ErrNotConnected = &HopError{Type: "not-connected"}
	// ErrBrokerNack is a publish the broker nacked.
	ErrBrokerNack = &HopError{Type: "broker-nack"}
	// ErrChannelClosed is a publish whose channel or connection closed before
	// its confirmation (amqp091 then resolves the confirmation as not acked).
	ErrChannelClosed = &HopError{Type: "channel-closed"}
)

// ReturnedError is a mandatory publish the broker returned (basic.return).
type ReturnedError struct{ Code uint16 }

func (e *ReturnedError) Error() string {
	return fmt.Sprintf("message returned by the broker (reply code %d)", e.Code)
}

// ErrorType names the reply code as the helper does: no-route (312),
// no-consumers (313), else _OTHER.
func (e *ReturnedError) ErrorType() string {
	switch e.Code {
	case amqp.NoRoute:
		return "no-route"
	case amqp.NoConsumers:
		return "no-consumers"
	}
	return "_OTHER"
}

// PublishOutcome is the result of a mandatory, confirmed publish (MQ-D25
// item 2): the wait's error first, then a return (the broker sends
// basic.return before the basic.ack of a returned message, so the
// confirmation alone reads success), then a confirmation that is not an ack:
// a closed channel or connection (closed) when amqp091 resolved it at the
// close, else a broker nack.
func PublishOutcome(acked, closed bool, waitErr error, returnCode uint16, returned bool) error {
	switch {
	case waitErr != nil:
		return waitErr
	case returned:
		return &ReturnedError{Code: returnCode}
	case !acked && closed:
		return ErrChannelClosed
	case !acked:
		return ErrBrokerNack
	}
	return nil
}

// returnDrainEvery is how often a session's tracker moves returns out of its
// buffer, so the buffer never fills and stalls the library's reader.
const returnDrainEvery = 100 * time.Millisecond

// returnBuffer is the capacity of the NotifyReturn channel: the library
// writes a return into it before it dispatches the confirmation that follows.
const returnBuffer = 64

// maxReturnsKept bounds the returns kept for ids nobody asked about (a
// publish that timed out before its check).
const maxReturnsKept = 256

// ReturnTracker matches basic.return frames to publishes by message id (Go
// rule of MQ-D25 item 2): register Chan with Channel.NotifyReturn, set a
// fresh MessageId per publish (NewMessageID) and, once the confirmation
// arrived, ask Returned. amqp091 pushes a return into the buffered channel
// synchronously, before it handles the broker's ack of the same message, so
// draining the channel at the check sees every return of that message.
type ReturnTracker struct {
	mu       sync.Mutex
	ch       chan amqp.Return
	returned map[string]uint16
}

// NewReturnTracker returns an empty tracker.
func NewReturnTracker() *ReturnTracker {
	return &ReturnTracker{ch: make(chan amqp.Return, returnBuffer), returned: map[string]uint16{}}
}

// Chan is the channel to give to Channel.NotifyReturn.
func (t *ReturnTracker) Chan() chan amqp.Return { return t.ch }

// Run drains the buffer every returnDrainEvery until done is closed: the
// session that owns the channel runs it. Draining and Returned share the
// mutex, so a return is always either in the buffer or in the map.
func (t *ReturnTracker) Run(done <-chan struct{}) {
	tick := time.NewTicker(returnDrainEvery)
	defer tick.Stop()
	for {
		select {
		case <-done:
			return
		case <-tick.C:
			t.mu.Lock()
			t.drain()
			t.mu.Unlock()
		}
	}
}

// Returned reports whether the message with id was returned, and its reply
// code; the answer is given once per id.
func (t *ReturnTracker) Returned(id string) (uint16, bool) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.drain()
	code, ok := t.returned[id]
	delete(t.returned, id)
	return code, ok
}

// drain moves the buffered returns into the map; t.mu is held.
func (t *ReturnTracker) drain() {
	for drained := false; !drained; {
		select {
		case r, ok := <-t.ch:
			if !ok {
				drained = true
				break
			}
			if r.MessageId == "" {
				break
			}
			if len(t.returned) >= maxReturnsKept {
				clear(t.returned)
			}
			t.returned[r.MessageId] = r.ReplyCode
		default:
			drained = true
		}
	}
}

// NewMessageID returns an opaque random message id (32 hex digits, a UUID-sized value): a demo-made
// identifier, never a business one, since the helper records MessageId.
func NewMessageID() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	return hex.EncodeToString(b[:])
}

// Backoff is the delay between failed connection or declaration attempts:
// Initial, doubled after each failure up to Max.
type Backoff struct{ Initial, Max time.Duration }

// DefaultBackoff is the demo's reconnect and redeclare backoff.
var DefaultBackoff = Backoff{Initial: time.Second, Max: 10 * time.Second}

// Supervise runs session until ctx ends: one connection or declaration loop
// per broker and process (MQ-D25 item 2). session reports whether it got
// established (its declaration succeeded) and why it ended; it ends without
// an error only when ctx is done. After each end Supervise logs one WARN
// record and waits the backoff, which restarts at Initial after an
// established session. Records carry no trace context: no request is involved.
func Supervise(ctx context.Context, logger *slog.Logger, system string, b Backoff, session func(context.Context) (bool, error)) {
	delay := b.Initial
	for {
		established, err := session(ctx)
		if ctx.Err() != nil {
			return
		}
		if established {
			delay = b.Initial
		}
		msg := "broker session ended"
		if !established {
			msg = "broker not reachable or not declared"
		}
		errText := "ended"
		if err != nil {
			errText = err.Error()
		}
		logger.Warn(msg, "messaging.system.name", system, "error.type", KafkaErrorType(err), "error", errText,
			"demo.retry_seconds", delay.Seconds())
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
		if !established {
			delay = min(2*delay, b.Max)
		}
	}
}

// WaitWithin waits for wg at most d and reports whether it finished: a loop
// stuck in a call that ignores its context is left to the process exit.
func WaitWithin(wg *sync.WaitGroup, d time.Duration) bool {
	done := make(chan struct{})
	go func() {
		wg.Wait()
		close(done)
	}()
	select {
	case <-done:
		return true
	case <-time.After(d):
		return false
	}
}

// Step is one bounded shutdown call (MQ-D25 item 5): flush or close of one
// client, with its own timeout.
type Step struct {
	Name    string
	Timeout time.Duration
	Run     func(ctx context.Context) error
}

// StepsBudget is the time RunSteps can take at most.
func StepsBudget(steps ...Step) time.Duration {
	var total time.Duration
	for _, s := range steps {
		total += s.Timeout
	}
	return total
}

// RunSteps runs the steps one after the other, each under its timeout. A step
// that overruns is abandoned (its goroutine is left to the process exit) and
// the next one runs; a failure or an overrun writes one WARN record.
func RunSteps(logger *slog.Logger, steps ...Step) {
	for _, s := range steps {
		ctx, cancel := context.WithTimeout(context.Background(), s.Timeout)
		done := make(chan error, 1)
		go func(s Step) { done <- s.Run(ctx) }(s)
		select {
		case err := <-done:
			if err != nil {
				logger.Warn("shutdown step failed", "demo.step", s.Name, "error.type", ErrorType(err), "error", err.Error())
			}
		case <-ctx.Done():
			logger.Warn("shutdown step abandoned", "demo.step", s.Name, "demo.timeout_seconds", s.Timeout.Seconds())
		}
		cancel()
	}
}
