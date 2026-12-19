package main

import (
	"context"
	"encoding/json"
	"log/slog"
	"sync/atomic"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	"github.com/staffops/otel-libs/go/ext/otelrabbitmq"
	"github.com/twmb/franz-go/pkg/kgo"
)

// Shutdown of the consumers (MQ-D25 item 5): at SIGTERM each consumer
// finishes the current message and its commit or acknowledgement, during the
// drive grace, then runs its bounded steps: the last Kafka commit and the
// client close; the gauge, the RabbitMQ channel, then its connection. Each
// call has its own timeout, together at most 1.5 s.
const (
	messageCommitTimeout      = 2 * time.Second
	kafkaFinalCommitTimeout   = 500 * time.Millisecond
	kafkaCloseTimeout         = 500 * time.Millisecond
	gaugeUnregisterTimeout    = 200 * time.Millisecond
	rabbitChannelCloseTimeout = 150 * time.Millisecond
	rabbitConnCloseTimeout    = 150 * time.Millisecond
	brokerCloseBudget         = kafkaFinalCommitTimeout + kafkaCloseTimeout + gaugeUnregisterTimeout +
		rabbitChannelCloseTimeout + rabbitConnCloseTimeout
	// consumerStopTimeout bounds the wait for both consumers from SIGTERM:
	// the current message's commit, then the close steps. A consumer stuck
	// past it is left to the process exit.
	consumerStopTimeout = messageCommitTimeout + brokerCloseBudget
)

// Kafka consumer loop timings.
const (
	// pollWait bounds one poll, so the loop sees its assignment state.
	pollWait = 5 * time.Second
	// noAssignmentRebuild: a client without a partition of the topic for this
	// long declares the topic again and is built again (MQ-D25 item 2: an
	// unknown-topic error may never reach a group consumer).
	noAssignmentRebuild = 60 * time.Second
	// fetchWarnEvery rate-limits the fetch-error WARN records.
	fetchWarnEvery = 30 * time.Second
)

// nackEvery is the RabbitMQ message that is nacked on purpose, without
// requeue, so it goes to the dead-letter queue (MQ-D25 item 5).
const nackEvery = 10

// kafkaConsumer is one consumer-group client of the Kafka hop (an interface
// so the loop is testable without a broker). Process is the helper's process
// span (one otelkafka.Kafka per client).
type kafkaConsumer interface {
	// Poll returns the fetched records and the first fetch error, an
	// unknown-topic one first.
	Poll(ctx context.Context) ([]*kgo.Record, error)
	// Assigned reports whether the group gave this client the topic's partition.
	Assigned() bool
	Process(ctx context.Context, rec *kgo.Record, fn func(context.Context) error) error
	Commit(ctx context.Context, rec *kgo.Record) error
	// CloseSteps commits what is left, then closes the client.
	CloseSteps() []demokit.Step
}

// kafkaHop is the worker's Kafka consumer: declare the topic, build a client,
// process and commit each record. An unknown-topic or topic-id error closes
// the client, and the next session declares the topic and builds a new one:
// a client can hold the id of a deleted topic (MQ-D25 item 2).
type kafkaHop struct {
	logger  *slog.Logger
	declare func(context.Context) (bool, error)
	open    func() (kafkaConsumer, error)
	// now is the clock (tests replace it); nil is time.Now.
	now func() time.Time
	// fetch-error WARN rate limit: the first at once, then at most one per
	// fetchWarnEvery with the count suppressed since; a good poll resets it.
	lastFetchWarn time.Time
	suppressed    int
	// inSeries is set by the first client rebuild after an unknown-topic
	// error and cleared by a poll that returns records: one WARN per series.
	inSeries bool
}

func (k *kafkaHop) clock() time.Time {
	if k.now != nil {
		return k.now()
	}
	return time.Now()
}

func (k *kafkaHop) session(ctx context.Context) (bool, error) {
	if _, err := k.declare(ctx); err != nil {
		return false, err
	}
	c, err := k.open()
	if err != nil {
		return false, err
	}
	defer func() { demokit.RunSteps(k.logger, c.CloseSteps()...) }()
	unassignedSince := k.clock()
	lastCheck := k.clock()
	for {
		recs, err := c.Poll(ctx)
		for _, rec := range recs {
			if ctx.Err() != nil {
				break // shutting down: the rest is fetched again by the group
			}
			k.handle(ctx, c, rec)
		}
		if ctx.Err() != nil {
			return true, nil
		}
		if demokit.IsUnknownTopic(err) {
			// franz-go keeps the deleted topic's id: close this client (the
			// deferred steps) and build a new one with fresh metadata.
			if !k.inSeries {
				k.inSeries = true
				k.logger.Warn("kafka client rebuilt: topic id changed", "messaging.system.name", "kafka",
					"messaging.destination.name", demokit.KafkaTopic, "error.type", demokit.KafkaErrorType(err))
			}
			return true, err
		}
		if len(recs) > 0 {
			k.inSeries = false
		}
		k.fetchError(err)
		// A replaced broker loses the topic, and the group client may then
		// report nothing: declare it again every KafkaTopicCheckEvery, and when
		// this created it, build a new client (it holds the old topic's id).
		if now := k.clock(); now.Sub(lastCheck) >= demokit.KafkaTopicCheckEvery {
			lastCheck = now
			created, derr := k.declare(ctx)
			if derr != nil && ctx.Err() == nil {
				k.fetchError(derr)
			}
			if created {
				return true, errTopicRecreated
			}
		}
		switch {
		case c.Assigned():
			unassignedSince = time.Time{}
		case unassignedSince.IsZero():
			unassignedSince = k.clock()
		case k.clock().Sub(unassignedSince) >= noAssignmentRebuild:
			return true, errNoAssignment
		}
	}
}

var (
	errNoAssignment   = &demokit.HopError{Type: "no-assignment"}
	errTopicRecreated = &demokit.HopError{Type: "topic-recreated"}
)

// fetchError writes the rate-limited WARN of a fetch error; nil (a good
// poll) resets the limit.
func (k *kafkaHop) fetchError(err error) {
	if err == nil {
		k.lastFetchWarn, k.suppressed = time.Time{}, 0
		return
	}
	now := k.clock()
	if !k.lastFetchWarn.IsZero() && now.Sub(k.lastFetchWarn) < fetchWarnEvery {
		k.suppressed++
		return
	}
	k.logger.Warn("kafka fetch failed", "messaging.system.name", "kafka",
		"error.type", demokit.KafkaErrorType(err), "error", err.Error(), "demo.suppressed", k.suppressed)
	k.lastFetchWarn, k.suppressed = now, 0
}

// handle processes one record in the helper's process span, then commits it
// (auto-commit is off). The commit is not cancelled by SIGTERM: the current
// message ends with its commit.
func (k *kafkaHop) handle(ctx context.Context, c kafkaConsumer, rec *kgo.Record) {
	_ = c.Process(ctx, rec, func(ctx context.Context) error {
		logProcessed(ctx, k.logger, "kafka", rec.Value)
		return nil
	})
	cctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), messageCommitTimeout)
	defer cancel()
	if err := c.Commit(cctx, rec); err != nil {
		k.logger.WarnContext(ctx, "order event not committed", "messaging.system.name", "kafka",
			"error.type", demokit.KafkaErrorType(err), "error", err.Error())
	}
}

// rabbitConsumer is one RabbitMQ session of the worker: its own connection,
// a channel with the topology declared, the consumer on the queue and the
// dead-letter queue gauge.
type rabbitConsumer interface {
	Deliveries() <-chan amqp.Delivery
	// CloseSteps unregisters the gauge, closes the channel, then the
	// connection (MX15 order).
	CloseSteps() []demokit.Step
}

// rabbitProcessor is the helper's process span (otelrabbitmq.Instrumentation).
type rabbitProcessor interface {
	Process(ctx context.Context, d amqp.Delivery, fn func(context.Context) error, opts ...otelrabbitmq.CallOption) error
}

// rabbitHop is the worker's RabbitMQ consumer: every nackEvery-th message is
// nacked without requeue (dead-lettered), the others acked, each inside its
// process span so a nack is recorded on it (MQ-D12).
type rabbitHop struct {
	logger *slog.Logger
	open   func(ctx context.Context) (rabbitConsumer, error)
	proc   rabbitProcessor
	seen   atomic.Uint64
}

// session opens a connection (declaring the topology again after each
// reconnect, MQ-D25 item 2) and consumes until it closes or ctx ends.
func (r *rabbitHop) session(ctx context.Context) (bool, error) {
	c, err := r.open(ctx)
	if err != nil {
		return false, err
	}
	defer func() { demokit.RunSteps(r.logger, c.CloseSteps()...) }()
	deliveries := c.Deliveries()
	for {
		select {
		case <-ctx.Done():
			return true, nil
		case d, ok := <-deliveries:
			if !ok {
				return true, errConsumerClosed
			}
			r.handle(ctx, d)
		}
	}
}

var errConsumerClosed = &demokit.HopError{Type: "consumer-closed"}

func (r *rabbitHop) handle(ctx context.Context, d amqp.Delivery) {
	nack := r.seen.Add(1)%nackEvery == 0
	_ = r.proc.Process(ctx, d, func(ctx context.Context) error {
		logProcessed(ctx, r.logger, "rabbitmq", d.Body)
		var err error
		if nack {
			err = otelrabbitmq.Nack(ctx, d, false, false)
		} else {
			err = d.Ack(false)
		}
		if err != nil {
			r.logger.WarnContext(ctx, "order event not settled", "messaging.system.name", "rabbitmq",
				"error.type", demokit.ErrorType(err), "error", err.Error())
		}
		return nil
	}, otelrabbitmq.WithQueue(demokit.RabbitQueue))
}

// logProcessed writes the INFO record of a processed order event.
func logProcessed(ctx context.Context, logger *slog.Logger, system string, body []byte) {
	var ev struct {
		OrderID  string `json:"order_id"`
		Scenario string `json:"scenario"`
	}
	_ = json.Unmarshal(body, &ev)
	if !demokit.ValidScenario(ev.Scenario) {
		ev.Scenario = "" // only the four scenario names become an attribute
	}
	logger.InfoContext(ctx, "order event processed", "messaging.system.name", system,
		"order.id", ev.OrderID, "demo.scenario", ev.Scenario)
}
