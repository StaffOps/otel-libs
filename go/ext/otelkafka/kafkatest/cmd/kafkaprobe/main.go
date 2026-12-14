// Command kafkaprobe is the Go Kafka probe of specs/messaging-instrumentation
// MX15 (design MQ-D22): one process of one role of the k8s01 messaging check,
// driving ext/otelkafka and franz-go against a real broker and exporting
// through the helper. It runs as one container of a Kubernetes Job
// (testing/k8s/messaging/probe.sh) and `verify.py messaging` checks what
// reached Tempo, Loki and Prometheus (testing/k8s/messagingprobe.py).
//
// Roles (PROBE_ROLE):
//   - producer: one root span "mq.probe" with one "mq.probe.step" span per step
//     (send, fail, acks0, linkonly, broker_error, delayed); every send of a step
//     runs with its step span current;
//   - producer-off: the same root with one step, unsampled (the process runs
//     with OTEL_TRACES_SAMPLER=always_off);
//   - consumer: consumes {prefix}.main in group KAFKA_GROUP through Process
//     until it processed 7 records, then commits;
//   - linkonly: the same on {prefix}.linkonly with WithLinkOnly, 2 records;
//   - ring: consumes {ring prefix}.{PROBE_RING_IN} and, inside each process
//     span, sends one record to {ring prefix}.{PROBE_RING_OUT}; with
//     PROBE_RING_START it starts the ring: one root span "mq.probe.ring" per
//     message, under which it sends to {ring prefix}.{PROBE_RING_START}.
//
// The handler outcome is chosen by the record's x-probe-case header: fail and
// unsampled return an error whose ErrorType() is ProbeHandlerError /
// ProbeUnsampledError, delayed sleeps PROBE_DELAY_S inside the process span.
// Producers wait for the consumer-ready and linkonly-ready files in
// PROBE_SYNC_DIR; consumers write theirs once their group assignment arrived
// (or their first poll returned).
//
// Environment: PROBE_LANG (go), PROBE_SYSTEM (kafka), PROBE_ROLE, PROBE_RUN,
// PROBE_PREFIX, PROBE_DELAY_S (40), PROBE_TIMEOUT_S (240), PROBE_LINGER_S (6),
// PROBE_SYNC_DIR (/sync), KAFKA_BOOTSTRAP, KAFKA_GROUP, PROBE_RING_PREFIX,
// PROBE_RING_IN, PROBE_RING_OUT, PROBE_RING_START, PROBE_RING_MESSAGES (2),
// PROBE_RING_PEERS, and the standard OTEL_* variables. Payloads, keys and
// header values are never logged: only topic names, cases and error types.
//
// Exit 0 when the role did what the contract says (expected errors seen as
// expected, counts reached before the deadline, telemetry flush succeeded),
// 1 otherwise.
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/ext/otelkafka"
	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"
)

// The names testing/k8s/messagingprobe.py looks for.
const (
	scopeName     = "mq-probe"
	rootSpan      = "mq.probe"
	stepSpan      = "mq.probe.step"
	ringSpan      = "mq.probe.ring"
	headerCase    = "x-probe-case"
	headerSecret  = "x-probe-secret"
	secretHeader  = "parity-secret-header"
	secretPayload = "parity-secret-payload"
	secretKey     = "parity-secret-key"
	probeLang     = "go"
	probeSystem   = "kafka"
	bigSize       = 4096
)

var (
	runRE   = regexp.MustCompile(`^[a-z0-9-]+$`)
	nameRE  = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)
	indexRE = regexp.MustCompile(`^[0-9]+$`)
)

type settings struct {
	role         string
	prefix       string
	ringPrefix   string
	ringIn       string
	ringOut      string
	ringStart    string
	ringMessages int
	ringPeers    []string
	delay        time.Duration
	timeout      time.Duration
	linger       time.Duration
	syncDir      string
	bootstrap    string
	group        string
}

func main() {
	os.Exit(run())
}

func run() int {
	logger := slog.New(slog.NewTextHandler(os.Stderr, nil))
	cfg, err := config()
	if err != nil {
		logger.Error("kafkaprobe: configuration", "error", err.Error())
		return 1
	}
	if err := waitTCP(cfg.bootstrap, cfg.timeout); err != nil {
		logger.Error("kafkaprobe: broker not reachable", "error_type", errType(err))
		return 1
	}

	shutdown, err := otelhelper.Setup(context.Background())
	if err != nil {
		logger.Error("kafkaprobe: otel setup", "error", err.Error())
		return 1
	}
	ctx, cancel := context.WithTimeout(context.Background(), cfg.timeout)
	var failures int
	var cleanup func()
	switch cfg.role {
	case "producer":
		failures, cleanup = producer(ctx, cfg, logger)
	case "producer-off":
		failures, cleanup = producerOff(ctx, cfg, logger)
	case "consumer":
		failures, cleanup = consumer(ctx, cfg, logger, cfg.prefix+".main", false, "consumer-ready",
			map[string]int{"ok": 3, "fail": 1, "ok-acks0": 1, "delayed": 1, "unsampled": 1})
	case "linkonly":
		failures, cleanup = consumer(ctx, cfg, logger, cfg.prefix+".linkonly", true, "linkonly-ready",
			map[string]int{"linkonly": 2})
	case "ring":
		failures, cleanup = ring(ctx, cfg, logger)
	}
	cancel()

	logger.Info("kafkaprobe: linger", "seconds", cfg.linger.Seconds())
	time.Sleep(cfg.linger)
	flushCtx, flushCancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer flushCancel()
	if err := shutdown(flushCtx); err != nil {
		logger.Error("kafkaprobe: otel shutdown", "error", err.Error())
		failures++
	}
	if cleanup != nil {
		cleanup()
	}
	if failures > 0 {
		logger.Error("kafkaprobe: done with failures", "role", cfg.role, "failures", failures)
		return 1
	}
	logger.Info("kafkaprobe: done", "role", cfg.role)
	return 0
}

// config reads and validates the environment.
func config() (settings, error) {
	if v := os.Getenv("PROBE_LANG"); v != probeLang {
		return settings{}, fmt.Errorf("PROBE_LANG must be %s", probeLang)
	}
	if v := os.Getenv("PROBE_SYSTEM"); v != probeSystem {
		return settings{}, fmt.Errorf("PROBE_SYSTEM must be %s for this binary", probeSystem)
	}
	cfg := settings{role: os.Getenv("PROBE_ROLE")}
	switch cfg.role {
	case "producer", "producer-off", "consumer", "linkonly", "ring":
	default:
		return settings{}, errors.New("PROBE_ROLE must be producer, producer-off, consumer, linkonly or ring")
	}
	if !runRE.MatchString(os.Getenv("PROBE_RUN")) {
		return settings{}, fmt.Errorf("PROBE_RUN must match %s", runRE)
	}
	var err error
	if cfg.delay, err = seconds("PROBE_DELAY_S", "40", true); err != nil {
		return settings{}, err
	}
	if cfg.timeout, err = seconds("PROBE_TIMEOUT_S", "240", false); err != nil {
		return settings{}, err
	}
	if cfg.linger, err = seconds("PROBE_LINGER_S", "6", true); err != nil {
		return settings{}, err
	}
	cfg.syncDir = envOr("PROBE_SYNC_DIR", "/sync")
	cfg.bootstrap = os.Getenv("KAFKA_BOOTSTRAP")
	if _, _, err := net.SplitHostPort(cfg.bootstrap); err != nil {
		return settings{}, errors.New("KAFKA_BOOTSTRAP must be host:port")
	}
	cfg.group = os.Getenv("KAFKA_GROUP")

	if cfg.role != "ring" {
		cfg.prefix = os.Getenv("PROBE_PREFIX")
		if !nameRE.MatchString(cfg.prefix) {
			return settings{}, fmt.Errorf("PROBE_PREFIX must match %s", nameRE)
		}
		if (cfg.role == "consumer" || cfg.role == "linkonly") && !nameRE.MatchString(cfg.group) {
			return settings{}, fmt.Errorf("KAFKA_GROUP must match %s", nameRE)
		}
		return cfg, nil
	}
	cfg.ringPrefix = os.Getenv("PROBE_RING_PREFIX")
	if !nameRE.MatchString(cfg.ringPrefix) {
		return settings{}, fmt.Errorf("PROBE_RING_PREFIX must match %s", nameRE)
	}
	for _, v := range []struct {
		name string
		dst  *string
	}{{"PROBE_RING_IN", &cfg.ringIn}, {"PROBE_RING_OUT", &cfg.ringOut}, {"PROBE_RING_START", &cfg.ringStart}} {
		*v.dst = os.Getenv(v.name)
		if *v.dst != "" && !indexRE.MatchString(*v.dst) {
			return settings{}, fmt.Errorf("%s must be empty or a whole number", v.name)
		}
	}
	if cfg.ringIn == "" && cfg.ringStart == "" {
		return settings{}, errors.New("a ring process needs PROBE_RING_IN or PROBE_RING_START")
	}
	if cfg.ringIn != "" && !nameRE.MatchString(cfg.group) {
		return settings{}, fmt.Errorf("KAFKA_GROUP must match %s", nameRE)
	}
	n, err := strconv.Atoi(envOr("PROBE_RING_MESSAGES", "2"))
	if err != nil || n <= 0 {
		return settings{}, errors.New("PROBE_RING_MESSAGES must be a positive whole number")
	}
	cfg.ringMessages = n
	for _, p := range strings.FieldsFunc(os.Getenv("PROBE_RING_PEERS"), func(r rune) bool { return r == ',' || r == ' ' }) {
		if !runRE.MatchString(p) {
			return settings{}, errors.New("PROBE_RING_PEERS must list language names")
		}
		cfg.ringPeers = append(cfg.ringPeers, p)
	}
	return cfg, nil
}

func seconds(name, fallback string, zeroOK bool) (time.Duration, error) {
	n, err := strconv.Atoi(envOr(name, fallback))
	if err != nil || n < 0 || (n == 0 && !zeroOK) {
		return 0, fmt.Errorf("%s must be a whole number of seconds", name)
	}
	return time.Duration(n) * time.Second, nil
}

func envOr(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

// waitTCP waits until the broker accepts a TCP connection, without a Kafka
// client, so no telemetry is produced before the probe's own.
func waitTCP(addr string, limit time.Duration) error {
	deadline := time.Now().Add(limit)
	for {
		conn, err := net.DialTimeout("tcp", addr, 3*time.Second)
		if err == nil {
			return conn.Close()
		}
		if time.Now().After(deadline) {
			return err
		}
		time.Sleep(2 * time.Second)
	}
}

// writeSync creates (and closes) an empty coordination file.
func writeSync(dir, name string) error {
	f, err := os.OpenFile(filepath.Join(dir, name), os.O_CREATE|os.O_WRONLY, 0o666)
	if err != nil {
		return err
	}
	return f.Close()
}

// waitSync waits, polling every 200 ms, until every named file exists.
func waitSync(ctx context.Context, dir string, names ...string) error {
	for {
		missing := false
		for _, n := range names {
			if _, err := os.Stat(filepath.Join(dir, n)); err != nil {
				missing = true
				break
			}
		}
		if !missing {
			return nil
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(200 * time.Millisecond):
		}
	}
}

// probeError is the handler failure of the fail and unsampled cases; its
// ErrorType is the error.type the helper records (design D15 override).
type probeError struct{ kind string }

func (e *probeError) Error() string     { return "probe handler failure (" + e.kind + ")" }
func (e *probeError) ErrorType() string { return e.kind }

var errUnexpectedCase = errors.New("unexpected x-probe-case")

// handle is the handler body shared by every consuming role.
func handle(ctx context.Context, delay time.Duration, c string) error {
	switch c {
	case "ok", "ok-acks0", "linkonly", "ring":
		return nil
	case "fail":
		return &probeError{kind: "ProbeHandlerError"}
	case "unsampled":
		return &probeError{kind: "ProbeUnsampledError"}
	case "delayed":
		t := time.NewTimer(delay)
		defer t.Stop()
		select {
		case <-t.C:
			return nil
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	return errUnexpectedCase
}

// expectedOutcome reports whether err is the handler outcome the case asks for.
func expectedOutcome(c string, err error) bool {
	want := ""
	switch c {
	case "fail":
		want = "ProbeHandlerError"
	case "unsampled":
		want = "ProbeUnsampledError"
	}
	if want == "" {
		return err == nil
	}
	var pe *probeError
	return errors.As(err, &pe) && pe.kind == want
}

// errType names an error for the log: never its text.
func errType(err error) string {
	var ke *kerr.Error
	var pe *probeError
	switch {
	case err == nil:
		return "ok"
	case errors.As(err, &pe):
		return pe.kind
	case errors.As(err, &ke):
		return ke.Message
	case errors.Is(err, context.DeadlineExceeded):
		return "timeout"
	case errors.Is(err, context.Canceled):
		return "canceled"
	case errors.Is(err, errUnexpectedCase):
		return "unexpected-case"
	}
	return fmt.Sprintf("%T", err)
}

// record builds a probe record: the case and secret headers, the sentinel key
// and the JSON payload (padded with spaces to bigSize when big is set).
func record(topic, c string, big bool) *kgo.Record {
	value := []byte(`{"case":"` + c + `","secret":"` + secretPayload + `"}`)
	if big {
		padded := make([]byte, bigSize)
		copy(padded, value)
		for i := len(value); i < bigSize; i++ {
			padded[i] = ' '
		}
		value = padded
	}
	return &kgo.Record{
		Topic: topic,
		Key:   []byte(secretKey),
		Value: value,
		Headers: []kgo.RecordHeader{
			{Key: headerCase, Value: []byte(c)},
			{Key: headerSecret, Value: []byte(secretHeader)},
		},
	}
}

// caseOf is the record's x-probe-case header (the last value wins).
func caseOf(r *kgo.Record) string {
	c := ""
	for _, h := range r.Headers {
		if h.Key == headerCase {
			c = string(h.Value)
		}
	}
	return c
}

// newProducer is a helper-instrumented producer client with its own
// instrumentation (one per client). The record batches are not compressed, so
// the big record exceeds the topic's max.message.bytes on the broker.
func newProducer(cfg settings, extra ...kgo.Opt) (*kgo.Client, error) {
	k, err := otelkafka.New()
	if err != nil {
		return nil, err
	}
	opts := append([]kgo.Opt{
		kgo.SeedBrokers(cfg.bootstrap),
		kgo.ProducerBatchCompression(kgo.NoCompression()),
	}, extra...)
	return kgo.NewClient(append(opts, k.ClientOpts()...)...)
}

// stepper runs the steps of a producer under one root span.
type stepper struct {
	tracer   trace.Tracer
	ctx      context.Context
	logger   *slog.Logger
	failures int
}

func newStepper(ctx context.Context, logger *slog.Logger) (*stepper, trace.Span) {
	tracer := otelhelper.GetTracer(scopeName)
	ctx, root := tracer.Start(ctx, rootSpan, trace.WithSpanKind(trace.SpanKindInternal),
		trace.WithAttributes(attribute.String("probe.lang", probeLang), attribute.String("probe.system", probeSystem)))
	return &stepper{tracer: tracer, ctx: ctx, logger: logger}, root
}

// step runs fn under an "mq.probe.step" span; fn returns false on an
// unexpected outcome (it logs the detail).
func (s *stepper) step(name string, fn func(context.Context) bool) {
	sctx, span := s.tracer.Start(s.ctx, stepSpan, trace.WithSpanKind(trace.SpanKindInternal),
		trace.WithAttributes(attribute.String("probe.step", name)))
	defer span.End()
	if fn(sctx) {
		s.logger.Info("kafkaprobe: step", "step", name, "outcome", "as expected")
		return
	}
	s.failures++
}

// sendOK sends n records of case c to topic, each acknowledged, and reports
// whether they all succeeded.
func (s *stepper) sendOK(ctx context.Context, cl *kgo.Client, topic, c string, n int) bool {
	ok := true
	for i := 0; i < n; i++ {
		if err := cl.ProduceSync(ctx, record(topic, c, false)).FirstErr(); err != nil {
			s.logger.Error("kafkaprobe: send failed", "topic", topic, "case", c, "error_type", errType(err))
			ok = false
		}
	}
	return ok
}

func waitConsumers(ctx context.Context, cfg settings, logger *slog.Logger) bool {
	if err := waitSync(ctx, cfg.syncDir, "consumer-ready", "linkonly-ready"); err != nil {
		logger.Error("kafkaprobe: consumers not ready", "error_type", errType(err))
		return false
	}
	return true
}

func producer(ctx context.Context, cfg settings, logger *slog.Logger) (int, func()) {
	cl, err := newProducer(cfg, kgo.RequiredAcks(kgo.AllISRAcks()))
	if err != nil {
		logger.Error("kafkaprobe: producer client", "error_type", errType(err))
		return 1, nil
	}
	var acks0 *kgo.Client
	cleanup := func() {
		cl.Close()
		if acks0 != nil {
			acks0.Close()
		}
	}
	if !waitConsumers(ctx, cfg, logger) {
		return 1, cleanup
	}
	mainTopic := cfg.prefix + ".main"
	s, root := newStepper(ctx, logger)
	s.step("send", func(c context.Context) bool { return s.sendOK(c, cl, mainTopic, "ok", 3) })
	s.step("fail", func(c context.Context) bool { return s.sendOK(c, cl, mainTopic, "fail", 1) })
	s.step("acks0", func(c context.Context) bool {
		var err error
		acks0, err = newProducer(cfg, kgo.RequiredAcks(kgo.NoAck()), kgo.DisableIdempotentWrite())
		if err != nil {
			logger.Error("kafkaprobe: acks=0 producer client", "error_type", errType(err))
			return false
		}
		return s.sendOK(c, acks0, mainTopic, "ok-acks0", 1)
	})
	s.step("linkonly", func(c context.Context) bool { return s.sendOK(c, cl, cfg.prefix+".linkonly", "linkonly", 2) })
	s.step("broker_error", func(c context.Context) bool {
		big := cfg.prefix + ".big"
		err := cl.ProduceSync(c, record(big, "big", true)).FirstErr()
		if !errors.Is(err, kerr.MessageTooLarge) {
			logger.Error("kafkaprobe: oversize send: unexpected outcome", "topic", big, "want", "MESSAGE_TOO_LARGE", "got", errType(err))
			return false
		}
		logger.Info("kafkaprobe: oversize send failed as expected", "topic", big, "error_type", errType(err))
		return true
	})
	s.step("delayed", func(c context.Context) bool { return s.sendOK(c, cl, mainTopic, "delayed", 1) })
	root.End()

	failures := s.failures
	for _, c := range []*kgo.Client{cl, acks0} {
		if c == nil {
			continue
		}
		if err := c.Flush(ctx); err != nil {
			logger.Error("kafkaprobe: flush", "error_type", errType(err))
			failures++
		}
	}
	return failures, cleanup
}

func producerOff(ctx context.Context, cfg settings, logger *slog.Logger) (int, func()) {
	cl, err := newProducer(cfg, kgo.RequiredAcks(kgo.AllISRAcks()))
	if err != nil {
		logger.Error("kafkaprobe: producer client", "error_type", errType(err))
		return 1, nil
	}
	if !waitConsumers(ctx, cfg, logger) {
		return 1, cl.Close
	}
	s, root := newStepper(ctx, logger)
	s.step("unsampled", func(c context.Context) bool { return s.sendOK(c, cl, cfg.prefix+".main", "unsampled", 1) })
	root.End()
	failures := s.failures
	if err := cl.Flush(ctx); err != nil {
		logger.Error("kafkaprobe: flush", "error_type", errType(err))
		failures++
	}
	return failures, cl.Close
}

// groupConsumer is a consumer-group client of one topic with its
// instrumentation; ready is closed once its assignment arrived or its first
// poll returned.
type groupConsumer struct {
	cl        *kgo.Client
	k         *otelkafka.Kafka
	ready     chan struct{}
	once      sync.Once
	readyErr  error
	markReady func()
}

func newGroupConsumer(cfg settings, topic string, linkOnly bool, readyFile string, logger *slog.Logger) (*groupConsumer, error) {
	var opts []otelkafka.Option
	if linkOnly {
		opts = append(opts, otelkafka.WithLinkOnly())
	}
	k, err := otelkafka.New(opts...)
	if err != nil {
		return nil, err
	}
	g := &groupConsumer{k: k, ready: make(chan struct{})}
	markReady := func() {
		g.once.Do(func() {
			g.readyErr = writeSync(cfg.syncDir, readyFile)
			if g.readyErr != nil {
				logger.Error("kafkaprobe: ready file", "file", readyFile, "error_type", errType(g.readyErr))
			} else {
				logger.Info("kafkaprobe: consume active", "topic", topic, "file", readyFile)
			}
			close(g.ready)
		})
	}
	g.cl, err = kgo.NewClient(append([]kgo.Opt{
		kgo.SeedBrokers(cfg.bootstrap),
		kgo.ConsumerGroup(cfg.group),
		kgo.ConsumeTopics(topic),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()),
		kgo.DisableAutoCommit(),
		kgo.ProducerBatchCompression(kgo.NoCompression()),
		kgo.OnPartitionsAssigned(func(context.Context, *kgo.Client, map[string][]int32) { markReady() }),
	}, k.ClientOpts()...)...)
	if err != nil {
		return nil, err
	}
	// The first poll also counts as an active consume (contract: assignment or
	// first poll); consumeLoop marks it.
	g.markReady = markReady
	return g, nil
}

// consumeLoop processes records through Process until want records were
// processed or ctx ends; fn is the handler body for one record. It returns the
// tally by case and the number of unexpected outcomes.
func (g *groupConsumer) consumeLoop(ctx context.Context, want int, logger *slog.Logger,
	fn func(hctx context.Context, c string) error) (map[string]int, int) {
	tally := map[string]int{}
	processed, failures := 0, 0
	for processed < want {
		if ctx.Err() != nil {
			logger.Error("kafkaprobe: deadline before the expected count", "processed", processed, "want", want)
			return tally, failures + 1
		}
		fetches := g.cl.PollFetches(ctx)
		if fetches.IsClientClosed() {
			logger.Error("kafkaprobe: client closed")
			return tally, failures + 1
		}
		g.markReady()
		for _, fe := range fetches.Errors() {
			if errors.Is(fe.Err, context.DeadlineExceeded) || errors.Is(fe.Err, context.Canceled) {
				continue
			}
			// Transient fetch errors are retried by the client; the counts decide.
			logger.Warn("kafkaprobe: fetch error", "topic", fe.Topic, "error_type", errType(fe.Err))
		}
		fetches.EachRecord(func(r *kgo.Record) {
			processed++
			c := caseOf(r)
			tally[c]++
			err := g.k.Process(ctx, r, func(hctx context.Context) error { return fn(hctx, c) })
			if !expectedOutcome(c, err) {
				logger.Error("kafkaprobe: unexpected handler outcome", "topic", r.Topic, "case", c, "got", errType(err))
				failures++
				return
			}
			logger.Info("kafkaprobe: processed", "topic", r.Topic, "case", c, "outcome", errType(err))
		})
	}
	return tally, failures
}

// sameTally reports whether got has exactly the expected counts.
func sameTally(got, want map[string]int) bool {
	if len(got) != len(want) {
		return false
	}
	for k, v := range want {
		if got[k] != v {
			return false
		}
	}
	return true
}

func consumer(ctx context.Context, cfg settings, logger *slog.Logger, topic string, linkOnly bool,
	readyFile string, expected map[string]int) (int, func()) {
	g, err := newGroupConsumer(cfg, topic, linkOnly, readyFile, logger)
	if err != nil {
		logger.Error("kafkaprobe: consumer client", "error_type", errType(err))
		return 1, nil
	}
	want := 0
	for _, n := range expected {
		want += n
	}
	tally, failures := g.consumeLoop(ctx, want, logger, func(hctx context.Context, c string) error {
		return handle(hctx, cfg.delay, c)
	})
	if g.readyErr != nil {
		failures++
	}
	if !sameTally(tally, expected) {
		logger.Error("kafkaprobe: unexpected cases", "topic", topic, "got", fmt.Sprint(tally), "want", fmt.Sprint(expected))
		failures++
	}
	cctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	if err := g.cl.CommitUncommittedOffsets(cctx); err != nil {
		logger.Error("kafkaprobe: commit", "error_type", errType(err))
		failures++
	}
	return failures, g.cl.Close
}

func ring(ctx context.Context, cfg settings, logger *slog.Logger) (int, func()) {
	n := cfg.ringMessages
	readyFile := "ring-ready-" + probeLang
	failures := 0
	var cleanup []func()
	closeAll := func() {
		for _, c := range cleanup {
			c()
		}
	}

	// The relay: consume IN, send to OUT inside each process span. The client
	// consumes and produces, so one instrumentation covers both.
	type result struct {
		tally    map[string]int
		failures int
	}
	done := make(chan result, 1)
	var ready <-chan struct{}
	var relay *groupConsumer
	if cfg.ringIn != "" {
		in := cfg.ringPrefix + "." + cfg.ringIn
		var err error
		relay, err = newGroupConsumer(cfg, in, false, readyFile, logger)
		if err != nil {
			logger.Error("kafkaprobe: ring client", "error_type", errType(err))
			return 1, nil
		}
		cleanup = append(cleanup, relay.cl.Close)
		ready = relay.ready
		go func() {
			tally, f := relay.consumeLoop(ctx, n, logger, func(hctx context.Context, c string) error {
				if err := handle(hctx, cfg.delay, c); err != nil || c != "ring" || cfg.ringOut == "" {
					return err
				}
				out := cfg.ringPrefix + "." + cfg.ringOut
				if err := relay.cl.ProduceSync(hctx, record(out, "ring", false)).FirstErr(); err != nil {
					logger.Error("kafkaprobe: ring send failed", "topic", out, "error_type", errType(err))
					return err
				}
				return nil
			})
			done <- result{tally: tally, failures: f}
		}()
	} else {
		if err := writeSync(cfg.syncDir, readyFile); err != nil {
			logger.Error("kafkaprobe: ready file", "file", readyFile, "error_type", errType(err))
			return 1, nil
		}
		closed := make(chan struct{})
		close(closed)
		ready = closed
	}

	if cfg.ringStart != "" {
		select {
		case <-ready:
		case <-ctx.Done():
			logger.Error("kafkaprobe: own consume not active before the deadline")
			return failures + 1, closeAll
		}
		peers := make([]string, 0, len(cfg.ringPeers))
		for _, p := range cfg.ringPeers {
			peers = append(peers, "ring-ready-"+p)
		}
		if err := waitSync(ctx, cfg.syncDir, peers...); err != nil {
			logger.Error("kafkaprobe: ring peers not ready", "error_type", errType(err))
			return failures + 1, closeAll
		}
		starter := relay
		var cl *kgo.Client
		if starter != nil {
			cl = starter.cl
		} else {
			var err error
			cl, err = newProducer(cfg, kgo.RequiredAcks(kgo.AllISRAcks()))
			if err != nil {
				logger.Error("kafkaprobe: ring producer client", "error_type", errType(err))
				return failures + 1, closeAll
			}
			cleanup = append(cleanup, cl.Close)
		}
		tracer := otelhelper.GetTracer(scopeName)
		start := cfg.ringPrefix + "." + cfg.ringStart
		for i := 1; i <= n; i++ {
			rctx, span := tracer.Start(ctx, ringSpan, trace.WithNewRoot(), trace.WithSpanKind(trace.SpanKindInternal),
				trace.WithAttributes(attribute.Int("probe.ring.message", i)))
			err := cl.ProduceSync(rctx, record(start, "ring", false)).FirstErr()
			span.End()
			if err != nil {
				logger.Error("kafkaprobe: ring start send failed", "topic", start, "message", i, "error_type", errType(err))
				failures++
				continue
			}
			logger.Info("kafkaprobe: ring message sent", "topic", start, "message", i)
		}
	}

	if relay != nil {
		r := <-done
		failures += r.failures
		if relay.readyErr != nil {
			failures++
		}
		if !sameTally(r.tally, map[string]int{"ring": n}) {
			logger.Error("kafkaprobe: unexpected ring cases", "got", fmt.Sprint(r.tally), "want", n)
			failures++
		}
		cctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		if err := relay.cl.CommitUncommittedOffsets(cctx); err != nil {
			logger.Error("kafkaprobe: commit", "error_type", errType(err))
			failures++
		}
		if err := relay.cl.Flush(cctx); err != nil {
			logger.Error("kafkaprobe: flush", "error_type", errType(err))
			failures++
		}
	}
	return failures, closeAll
}
