// Command rabbitmqprobe is the Go RabbitMQ probe of
// specs/messaging-instrumentation MX15 (design MQ-D22): one process of one
// role of the k8s01 messaging check, driving ext/otelrabbitmq and amqp091-go
// against a real broker and exporting through the helper. It runs as one
// container of a Kubernetes Job (testing/k8s/messaging/probe.sh) and
// `verify.py messaging` checks what reached Tempo, Loki and Prometheus
// (testing/k8s/messagingprobe.py).
//
// Roles (PROBE_ROLE); every publish goes through the helper with publisher
// confirms on and waits for its confirm:
//   - producer: one root span "mq.probe" with one "mq.probe.step" span per step
//     (send, fail, nack, rpc, linkonly, broker_error, closed_channel, delayed);
//     every publish of a step runs with its step span current;
//   - producer-off: the same root with one step, unsampled (the process runs
//     with OTEL_TRACES_SAMPLER=always_off);
//   - consumer: declares {prefix}.dlq, {prefix}.main (dead-lettering into the
//     DLQ), {prefix}.linkonly and {prefix}.rpc, registers the queue-depth gauge
//     for {prefix}.dlq and {prefix}.missing, and consumes {prefix}.main (7
//     messages) and {prefix}.rpc (1 request, answered through the helper)
//     with manual acks and prefetch 1;
//   - linkonly: consumes {prefix}.linkonly with WithLinkOnly, 2 messages;
//   - ring: consumes {ring prefix}.{PROBE_RING_IN} and, inside each process
//     span, publishes one message to {ring prefix}.{PROBE_RING_OUT}; with
//     PROBE_RING_START it starts the ring: one root span "mq.probe.ring" per
//     message, under which it publishes to {ring prefix}.{PROBE_RING_START}.
//
// The handler outcome is chosen by the message's x-probe-case header: fail and
// unsampled return an error whose ErrorType() is ProbeHandlerError /
// ProbeUnsampledError (then the delivery is nacked without requeue, so it
// dead-letters), nack nacks the delivery inside the handler, delayed sleeps
// PROBE_DELAY_S inside the process span; any other success is acked.
// Producers wait for the consumer-ready and linkonly-ready files in
// PROBE_SYNC_DIR; consumers write theirs once their consume is active.
//
// Environment: PROBE_LANG (go), PROBE_SYSTEM (rabbitmq), PROBE_ROLE,
// PROBE_RUN, PROBE_PREFIX, PROBE_DELAY_S (40), PROBE_TIMEOUT_S (240),
// PROBE_LINGER_S (6), PROBE_SYNC_DIR (/sync), RABBITMQ_HOST, RABBITMQ_PORT
// (5672), RABBITMQ_USER, RABBITMQ_PASSWORD, RABBITMQ_VHOST, PROBE_RING_PREFIX,
// PROBE_RING_IN, PROBE_RING_OUT, PROBE_RING_START, PROBE_RING_MESSAGES (2),
// PROBE_RING_PEERS, and the standard OTEL_* variables. The connection URL is
// built in memory and never logged, nor are the credentials, the vhost,
// payloads or header values: only queue names, cases and error types.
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
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/ext/otelrabbitmq"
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
	probeLang     = "go"
	probeSystem   = "rabbitmq"
	rpcWait       = 30 * time.Second
	closeWait     = 5 * time.Second
)

var (
	runRE   = regexp.MustCompile(`^[a-z0-9-]+$`)
	nameRE  = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)
	indexRE = regexp.MustCompile(`^[0-9]+$`)
)

type settings struct {
	role         string
	run          string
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
	addr         string // host:port, for the reachability wait
	url          string // with the credentials: never logged
}

func main() {
	os.Exit(run())
}

func run() int {
	logger := slog.New(slog.NewTextHandler(os.Stderr, nil))
	cfg, err := config()
	if err != nil {
		logger.Error("rabbitmqprobe: configuration", "error", err.Error())
		return 1
	}
	if err := waitTCP(cfg.addr, cfg.timeout); err != nil {
		logger.Error("rabbitmqprobe: broker not reachable", "error_type", errType(err))
		return 1
	}

	shutdown, err := otelhelper.Setup(context.Background())
	if err != nil {
		logger.Error("rabbitmqprobe: otel setup", "error", err.Error())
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
		failures, cleanup = consumer(ctx, cfg, logger)
	case "linkonly":
		failures, cleanup = linkOnly(ctx, cfg, logger)
	case "ring":
		failures, cleanup = ring(ctx, cfg, logger)
	}
	cancel()

	// The connection stays open through the linger and the shutdown: the
	// queue-depth gauge is collected then.
	logger.Info("rabbitmqprobe: linger", "seconds", cfg.linger.Seconds())
	time.Sleep(cfg.linger)
	flushCtx, flushCancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer flushCancel()
	if err := shutdown(flushCtx); err != nil {
		logger.Error("rabbitmqprobe: otel shutdown", "error", err.Error())
		failures++
	}
	if cleanup != nil {
		cleanup()
	}
	if failures > 0 {
		logger.Error("rabbitmqprobe: done with failures", "role", cfg.role, "failures", failures)
		return 1
	}
	logger.Info("rabbitmqprobe: done", "role", cfg.role)
	return 0
}

// config reads and validates the environment. The credentials and the vhost
// stay in memory (cfg.url) and are never logged.
func config() (settings, error) {
	if v := os.Getenv("PROBE_LANG"); v != probeLang {
		return settings{}, fmt.Errorf("PROBE_LANG must be %s", probeLang)
	}
	if v := os.Getenv("PROBE_SYSTEM"); v != probeSystem {
		return settings{}, fmt.Errorf("PROBE_SYSTEM must be %s for this binary", probeSystem)
	}
	cfg := settings{role: os.Getenv("PROBE_ROLE"), run: os.Getenv("PROBE_RUN")}
	switch cfg.role {
	case "producer", "producer-off", "consumer", "linkonly", "ring":
	default:
		return settings{}, errors.New("PROBE_ROLE must be producer, producer-off, consumer, linkonly or ring")
	}
	if !runRE.MatchString(cfg.run) {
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

	host := os.Getenv("RABBITMQ_HOST")
	if host == "" {
		return settings{}, errors.New("RABBITMQ_HOST is not set")
	}
	port, err := strconv.Atoi(envOr("RABBITMQ_PORT", "5672"))
	if err != nil || port < 1 || port > 65535 {
		return settings{}, errors.New("RABBITMQ_PORT must be a port number")
	}
	user, password, vhost := os.Getenv("RABBITMQ_USER"), os.Getenv("RABBITMQ_PASSWORD"), os.Getenv("RABBITMQ_VHOST")
	if user == "" || password == "" || vhost == "" {
		return settings{}, errors.New("RABBITMQ_USER, RABBITMQ_PASSWORD and RABBITMQ_VHOST must be set")
	}
	cfg.addr = net.JoinHostPort(host, strconv.Itoa(port))
	u := url.URL{
		Scheme:  "amqp",
		User:    url.UserPassword(user, password),
		Host:    cfg.addr,
		Path:    "/" + vhost,
		RawPath: "/" + url.PathEscape(vhost),
	}
	cfg.url = u.String()

	if cfg.role != "ring" {
		cfg.prefix = os.Getenv("PROBE_PREFIX")
		if !nameRE.MatchString(cfg.prefix) {
			return settings{}, fmt.Errorf("PROBE_PREFIX must match %s", nameRE)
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

// waitTCP waits until the broker accepts a TCP connection, without an AMQP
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

var (
	errUnexpectedCase = errors.New("unexpected x-probe-case")
	errNotConfirmed   = errors.New("publish not confirmed (nack or lost to a close)")
	errNoConfirmMode  = errors.New("channel not in confirm mode")
	errClosedStream   = errors.New("delivery channel closed")
)

// handle is the handler body of the cases every consuming role shares.
func handle(ctx context.Context, delay time.Duration, c string) error {
	switch c {
	case "ok", "linkonly", "ring":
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

// expectedError is the error.type the case's handler fails with ("" for none).
func expectedError(c string) string {
	switch c {
	case "fail":
		return "ProbeHandlerError"
	case "unsampled":
		return "ProbeUnsampledError"
	}
	return ""
}

// expectedOutcome reports whether err is the handler outcome the case asks for.
func expectedOutcome(c string, err error) bool {
	want := expectedError(c)
	if want == "" {
		return err == nil
	}
	var pe *probeError
	return errors.As(err, &pe) && pe.kind == want
}

// amqpName is the lower-hyphen AMQP name of a reply code (as the helper's
// error.type), else "amqp-{code}".
func amqpName(code int) string {
	switch code {
	case amqp.ConnectionForced:
		return "connection-forced"
	case amqp.AccessRefused:
		return "access-refused"
	case amqp.NotFound:
		return "not-found"
	case amqp.ResourceLocked:
		return "resource-locked"
	case amqp.PreconditionFailed:
		return "precondition-failed"
	case amqp.ChannelError:
		return "channel-error"
	case amqp.NotAllowed:
		return "not-allowed"
	}
	return "amqp-" + strconv.Itoa(code)
}

// errType names an error for the log: never its text.
func errType(err error) string {
	var pe *probeError
	var ae *amqp.Error
	switch {
	case err == nil:
		return "ok"
	case errors.As(err, &pe):
		return pe.kind
	case errors.As(err, &ae):
		return amqpName(ae.Code)
	case errors.Is(err, context.DeadlineExceeded):
		return "timeout"
	case errors.Is(err, context.Canceled):
		return "canceled"
	case errors.Is(err, errUnexpectedCase):
		return "unexpected-case"
	case errors.Is(err, errNotConfirmed):
		return "not-confirmed"
	case errors.Is(err, errNoConfirmMode):
		return "no-confirm-mode"
	case errors.Is(err, errClosedStream):
		return "deliveries-closed"
	}
	return fmt.Sprintf("%T", err)
}

// message builds a probe message: the case and secret headers and the JSON
// payload.
func message(c string) amqp.Publishing {
	return amqp.Publishing{
		ContentType: "application/json",
		Headers:     amqp.Table{headerCase: c, headerSecret: secretHeader},
		Body:        []byte(`{"case":"` + c + `","secret":"` + secretPayload + `"}`),
	}
}

// caseOf is the delivery's x-probe-case header.
func caseOf(d amqp.Delivery) string {
	c, _ := d.Headers[headerCase].(string)
	return c
}

// publish publishes msg through the helper on a channel in confirm mode and
// waits for the broker's confirm.
func publish(ctx context.Context, rmq *otelrabbitmq.Instrumentation, ch *amqp.Channel, exchange, key string, msg amqp.Publishing) error {
	dc, err := rmq.PublishWithDeferredConfirm(ctx, ch, exchange, key, false, false, msg)
	if err != nil {
		return err
	}
	if dc == nil {
		return errNoConfirmMode
	}
	acked, err := dc.WaitContext(ctx)
	if err != nil {
		return err
	}
	if !acked {
		return errNotConfirmed
	}
	return nil
}

// confirmChannel opens a channel in confirm mode.
func confirmChannel(conn *amqp.Connection) (*amqp.Channel, error) {
	ch, err := conn.Channel()
	if err != nil {
		return nil, err
	}
	if err := ch.Confirm(false); err != nil {
		_ = ch.Close()
		return nil, err
	}
	return ch, nil
}

// consumeQueue opens a channel with prefetch 1 and consumes queue through the
// helper with manual acks.
func consumeQueue(conn *amqp.Connection, queue string, exclusive bool, opts ...otelrabbitmq.CallOption) (*amqp.Channel, <-chan amqp.Delivery, error) {
	ch, err := conn.Channel()
	if err != nil {
		return nil, nil, err
	}
	if err := ch.Qos(1, 0, false); err != nil {
		_ = ch.Close()
		return nil, nil, err
	}
	deliveries, err := otelrabbitmq.Consume(ch, queue, "", false, exclusive, false, false, nil, opts...)
	if err != nil {
		_ = ch.Close()
		return nil, nil, err
	}
	return ch, deliveries, nil
}

// declare declares durable, not exclusive, not auto-delete queues on ch.
func declare(ch *amqp.Channel, args amqp.Table, queues ...string) error {
	for _, q := range queues {
		if _, err := ch.QueueDeclare(q, true, false, false, false, args); err != nil {
			return err
		}
	}
	return nil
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
		s.logger.Info("rabbitmqprobe: step", "step", name, "outcome", "as expected")
		return
	}
	s.failures++
}

// sendOK publishes n messages of case c to queue through the default
// exchange, each confirmed, and reports whether they all succeeded.
func (s *stepper) sendOK(ctx context.Context, rmq *otelrabbitmq.Instrumentation, ch *amqp.Channel, queue, c string, n int) bool {
	ok := true
	for i := 0; i < n; i++ {
		if err := publish(ctx, rmq, ch, "", queue, message(c)); err != nil {
			s.logger.Error("rabbitmqprobe: publish failed", "queue", queue, "case", c, "error_type", errType(err))
			ok = false
		}
	}
	return ok
}

// connect dials the broker through the helper (server.address and server.port
// from the URL; the URL is never logged).
func connect(cfg settings, logger *slog.Logger, opts ...otelrabbitmq.Option) (*amqp.Connection, *otelrabbitmq.Instrumentation, error) {
	conn, rmq, err := otelrabbitmq.Dial(cfg.url, opts...)
	if err != nil {
		logger.Error("rabbitmqprobe: connect", "error_type", errType(err))
		return nil, nil, err
	}
	return conn, rmq, nil
}

func closeConn(conn *amqp.Connection) func() {
	return func() { _ = conn.Close() }
}

func waitConsumers(ctx context.Context, cfg settings, logger *slog.Logger) bool {
	if err := waitSync(ctx, cfg.syncDir, "consumer-ready", "linkonly-ready"); err != nil {
		logger.Error("rabbitmqprobe: consumers not ready", "error_type", errType(err))
		return false
	}
	return true
}

func producer(ctx context.Context, cfg settings, logger *slog.Logger) (int, func()) {
	conn, rmq, err := connect(cfg, logger)
	if err != nil {
		return 1, nil
	}
	cleanup := closeConn(conn)
	pub, err := confirmChannel(conn)
	if err != nil {
		logger.Error("rabbitmqprobe: publish channel", "error_type", errType(err))
		return 1, cleanup
	}
	if !waitConsumers(ctx, cfg, logger) {
		return 1, cleanup
	}
	mainQueue := cfg.prefix + ".main"
	s, root := newStepper(ctx, logger)
	s.step("send", func(c context.Context) bool { return s.sendOK(c, rmq, pub, mainQueue, "ok", 3) })
	s.step("fail", func(c context.Context) bool { return s.sendOK(c, rmq, pub, mainQueue, "fail", 1) })
	s.step("nack", func(c context.Context) bool { return s.sendOK(c, rmq, pub, mainQueue, "nack", 1) })
	s.step("rpc", func(c context.Context) bool { return rpcCall(c, cfg, logger, conn, rmq, pub) })
	s.step("linkonly", func(c context.Context) bool {
		return s.sendOK(c, rmq, pub, cfg.prefix+".linkonly", "linkonly", 2)
	})
	s.step("broker_error", func(c context.Context) bool { return brokerError(c, cfg, logger, conn, rmq) })
	s.step("closed_channel", func(c context.Context) bool {
		ch, err := confirmChannel(conn)
		if err != nil {
			logger.Error("rabbitmqprobe: channel", "error_type", errType(err))
			return false
		}
		if err := ch.Close(); err != nil {
			logger.Error("rabbitmqprobe: channel close", "error_type", errType(err))
			return false
		}
		err = publish(c, rmq, ch, "", mainQueue, message("ok"))
		var ae *amqp.Error
		if !errors.As(err, &ae) || ae.Code != amqp.ChannelError {
			logger.Error("rabbitmqprobe: publish on a closed channel: unexpected outcome", "queue", mainQueue,
				"want", "channel-error", "got", errType(err))
			return false
		}
		logger.Info("rabbitmqprobe: publish on a closed channel failed as expected", "queue", mainQueue, "error_type", errType(err))
		return true
	})
	s.step("delayed", func(c context.Context) bool { return s.sendOK(c, rmq, pub, mainQueue, "delayed", 1) })
	root.End()
	return s.failures, cleanup
}

// rpcCall publishes one rpc request whose reply_to is a server-named,
// exclusive, auto-delete queue consumed through the helper, and waits (at most
// rpcWait) until the reply was processed here.
func rpcCall(ctx context.Context, cfg settings, logger *slog.Logger, conn *amqp.Connection,
	rmq *otelrabbitmq.Instrumentation, pub *amqp.Channel) bool {
	ch, err := conn.Channel()
	if err != nil {
		logger.Error("rabbitmqprobe: reply channel", "error_type", errType(err))
		return false
	}
	defer func() { _ = ch.Close() }()
	q, err := ch.QueueDeclare("", false, true, true, false, nil)
	if err != nil {
		logger.Error("rabbitmqprobe: reply queue", "error_type", errType(err))
		return false
	}
	replies, err := otelrabbitmq.Consume(ch, q.Name, "", false, true, false, false, nil,
		otelrabbitmq.WithQueueFlags(otelrabbitmq.QueueFlags{Anonymous: true, Temporary: true}))
	if err != nil {
		logger.Error("rabbitmqprobe: reply consume", "error_type", errType(err))
		return false
	}
	// Drain what the forwarder still holds once the channel closes.
	defer func() {
		go func() {
			for range replies {
			}
		}()
	}()

	rpcQueue := cfg.prefix + ".rpc"
	correlation := "rpc-" + cfg.run
	req := message("rpc")
	req.ReplyTo = q.Name
	req.CorrelationId = correlation
	if err := publish(ctx, rmq, pub, "", rpcQueue, req); err != nil {
		logger.Error("rabbitmqprobe: rpc request publish failed", "queue", rpcQueue, "error_type", errType(err))
		return false
	}
	timer := time.NewTimer(rpcWait)
	defer timer.Stop()
	select {
	case d, ok := <-replies:
		if !ok {
			logger.Error("rabbitmqprobe: reply consume ended", "error_type", errType(errClosedStream))
			return false
		}
		c := caseOf(d)
		err := rmq.Process(context.Background(), d, func(context.Context) error {
			if c != "rpc-reply" || d.CorrelationId != correlation {
				return errUnexpectedCase
			}
			return nil
		})
		if err != nil {
			_ = d.Nack(false, false)
			logger.Error("rabbitmqprobe: unexpected reply", "case", c, "got", errType(err))
			return false
		}
		if err := d.Ack(false); err != nil {
			logger.Error("rabbitmqprobe: reply ack", "error_type", errType(err))
			return false
		}
		logger.Info("rabbitmqprobe: rpc reply processed", "queue", rpcQueue)
		return true
	case <-timer.C:
		logger.Error("rabbitmqprobe: no rpc reply in time", "queue", rpcQueue)
	case <-ctx.Done():
		logger.Error("rabbitmqprobe: no rpc reply before the deadline", "queue", rpcQueue)
	}
	return false
}

// brokerError publishes to an exchange that was never declared, on a channel
// of its own: the broker closes the channel with 404 (not-found).
func brokerError(ctx context.Context, cfg settings, logger *slog.Logger, conn *amqp.Connection, rmq *otelrabbitmq.Instrumentation) bool {
	ch, err := confirmChannel(conn)
	if err != nil {
		logger.Error("rabbitmqprobe: channel", "error_type", errType(err))
		return false
	}
	defer func() { _ = ch.Close() }()
	closes := ch.NotifyClose(make(chan *amqp.Error, 1))
	exchange := cfg.prefix + ".no-such-exchange"
	err = publish(ctx, rmq, ch, exchange, cfg.prefix+".main", message("ok"))
	if err == nil {
		logger.Error("rabbitmqprobe: publish to a missing exchange succeeded", "exchange", exchange)
		return false
	}
	code := 0
	var ae *amqp.Error
	if errors.As(err, &ae) {
		code = ae.Code
	}
	timer := time.NewTimer(closeWait)
	defer timer.Stop()
	select {
	case e := <-closes:
		if e != nil {
			code = e.Code
		}
	case <-timer.C:
	}
	if code != amqp.NotFound {
		logger.Error("rabbitmqprobe: publish to a missing exchange: unexpected outcome", "exchange", exchange,
			"want", "not-found", "got", errType(err), "close", amqpName(code))
		return false
	}
	logger.Info("rabbitmqprobe: publish to a missing exchange failed as expected", "exchange", exchange, "error_type", amqpName(code))
	return true
}

func producerOff(ctx context.Context, cfg settings, logger *slog.Logger) (int, func()) {
	conn, rmq, err := connect(cfg, logger)
	if err != nil {
		return 1, nil
	}
	cleanup := closeConn(conn)
	pub, err := confirmChannel(conn)
	if err != nil {
		logger.Error("rabbitmqprobe: publish channel", "error_type", errType(err))
		return 1, cleanup
	}
	if !waitConsumers(ctx, cfg, logger) {
		return 1, cleanup
	}
	s, root := newStepper(ctx, logger)
	s.step("unsampled", func(c context.Context) bool { return s.sendOK(c, rmq, pub, cfg.prefix+".main", "unsampled", 1) })
	root.End()
	return s.failures, cleanup
}

// loopResult is what a consume loop saw.
type loopResult struct {
	tally    map[string]int
	failures int
}

// consumeLoop processes deliveries through Process until want were processed
// or ctx ends. fn is the handler body; settle settles the delivery after
// Process returned (with fn's error).
func consumeLoop(ctx context.Context, logger *slog.Logger, rmq *otelrabbitmq.Instrumentation, queue string,
	deliveries <-chan amqp.Delivery, want int, fn func(hctx context.Context, d amqp.Delivery, c string) error,
	settle func(d amqp.Delivery, c string, err error) error) loopResult {
	r := loopResult{tally: map[string]int{}}
	for processed := 0; processed < want; processed++ {
		var d amqp.Delivery
		var ok bool
		select {
		case d, ok = <-deliveries:
		case <-ctx.Done():
			logger.Error("rabbitmqprobe: deadline before the expected count", "queue", queue, "processed", processed, "want", want)
			r.failures++
			return r
		}
		if !ok {
			logger.Error("rabbitmqprobe: consume ended", "queue", queue, "error_type", errType(errClosedStream))
			r.failures++
			return r
		}
		c := caseOf(d)
		r.tally[c]++
		err := rmq.Process(ctx, d, func(hctx context.Context) error { return fn(hctx, d, c) })
		if serr := settle(d, c, err); serr != nil {
			logger.Error("rabbitmqprobe: settlement failed", "queue", queue, "case", c, "error_type", errType(serr))
			r.failures++
		}
		if !expectedOutcome(c, err) {
			logger.Error("rabbitmqprobe: unexpected handler outcome", "queue", queue, "case", c, "got", errType(err))
			r.failures++
			continue
		}
		logger.Info("rabbitmqprobe: processed", "queue", queue, "case", c, "outcome", errType(err))
	}
	return r
}

// settleDefault acks a success and nacks a failure without requeue (a
// dead-letter on a queue that has one); a delivery nacked by its handler is
// already settled.
func settleDefault(d amqp.Delivery, c string, err error) error {
	switch {
	case c == "nack" && err == nil:
		return nil
	case err == nil:
		return d.Ack(false)
	}
	return d.Nack(false, false)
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

func sum(m map[string]int) int {
	n := 0
	for _, v := range m {
		n += v
	}
	return n
}

func consumer(ctx context.Context, cfg settings, logger *slog.Logger) (int, func()) {
	conn, rmq, err := connect(cfg, logger)
	if err != nil {
		return 1, nil
	}
	var gauge *otelrabbitmq.QueueDepth
	cleanup := func() {
		if gauge != nil {
			_ = gauge.Unregister()
		}
		_ = conn.Close()
	}
	mainQueue, dlq := cfg.prefix+".main", cfg.prefix+".dlq"
	rpcQueue, linkQueue, missing := cfg.prefix+".rpc", cfg.prefix+".linkonly", cfg.prefix+".missing"

	setup, err := conn.Channel()
	if err != nil {
		logger.Error("rabbitmqprobe: channel", "error_type", errType(err))
		return 1, cleanup
	}
	if err := declare(setup, nil, dlq); err != nil {
		logger.Error("rabbitmqprobe: declare", "queue", dlq, "error_type", errType(err))
		return 1, cleanup
	}
	deadLetter := amqp.Table{"x-dead-letter-exchange": "", "x-dead-letter-routing-key": dlq}
	if err := declare(setup, deadLetter, mainQueue); err != nil {
		logger.Error("rabbitmqprobe: declare", "queue", mainQueue, "error_type", errType(err))
		return 1, cleanup
	}
	if err := declare(setup, nil, linkQueue, rpcQueue); err != nil {
		logger.Error("rabbitmqprobe: declare", "queues", linkQueue+","+rpcQueue, "error_type", errType(err))
		return 1, cleanup
	}
	_ = setup.Close()
	// The missing queue is expected: no point for it, one diagnostics line.
	if gauge, err = rmq.RegisterQueueDepth(conn, []string{dlq, missing}); err != nil {
		logger.Error("rabbitmqprobe: queue-depth gauge", "error_type", errType(err))
		return 1, cleanup
	}
	_, mainDeliveries, err := consumeQueue(conn, mainQueue, false)
	if err != nil {
		logger.Error("rabbitmqprobe: consume", "queue", mainQueue, "error_type", errType(err))
		return 1, cleanup
	}
	_, rpcDeliveries, err := consumeQueue(conn, rpcQueue, false)
	if err != nil {
		logger.Error("rabbitmqprobe: consume", "queue", rpcQueue, "error_type", errType(err))
		return 1, cleanup
	}
	replies, err := confirmChannel(conn)
	if err != nil {
		logger.Error("rabbitmqprobe: reply channel", "error_type", errType(err))
		return 1, cleanup
	}
	if err := writeSync(cfg.syncDir, "consumer-ready"); err != nil {
		logger.Error("rabbitmqprobe: ready file", "error_type", errType(err))
		return 1, cleanup
	}
	logger.Info("rabbitmqprobe: consume active", "queues", mainQueue+","+rpcQueue)

	mainWant := map[string]int{"ok": 3, "fail": 1, "nack": 1, "delayed": 1, "unsampled": 1}
	mainDone := make(chan loopResult, 1)
	go func() {
		mainDone <- consumeLoop(ctx, logger, rmq, mainQueue, mainDeliveries, sum(mainWant),
			func(hctx context.Context, d amqp.Delivery, c string) error {
				if c == "nack" {
					// Through the Consume delivery's acknowledger: the settlement
					// is recorded on the active process span.
					return d.Nack(false, false)
				}
				return handle(hctx, cfg.delay, c)
			}, settleDefault)
	}()
	rpcWant := map[string]int{"rpc": 1}
	rpc := consumeLoop(ctx, logger, rmq, rpcQueue, rpcDeliveries, sum(rpcWant),
		func(hctx context.Context, d amqp.Delivery, c string) error {
			if c != "rpc" || d.ReplyTo == "" {
				return errUnexpectedCase
			}
			reply := message("rpc-reply")
			reply.CorrelationId = d.CorrelationId
			return publish(hctx, rmq, replies, "", d.ReplyTo, reply)
		}, settleDefault)
	mainRes := <-mainDone

	failures := mainRes.failures + rpc.failures
	if !sameTally(mainRes.tally, mainWant) {
		logger.Error("rabbitmqprobe: unexpected cases", "queue", mainQueue, "got", fmt.Sprint(mainRes.tally), "want", fmt.Sprint(mainWant))
		failures++
	}
	if !sameTally(rpc.tally, rpcWant) {
		logger.Error("rabbitmqprobe: unexpected cases", "queue", rpcQueue, "got", fmt.Sprint(rpc.tally), "want", fmt.Sprint(rpcWant))
		failures++
	}
	return failures, cleanup
}

func linkOnly(ctx context.Context, cfg settings, logger *slog.Logger) (int, func()) {
	conn, rmq, err := connect(cfg, logger, otelrabbitmq.WithLinkOnly())
	if err != nil {
		return 1, nil
	}
	cleanup := closeConn(conn)
	queue := cfg.prefix + ".linkonly"
	setup, err := conn.Channel()
	if err != nil {
		logger.Error("rabbitmqprobe: channel", "error_type", errType(err))
		return 1, cleanup
	}
	if err := declare(setup, nil, queue); err != nil {
		logger.Error("rabbitmqprobe: declare", "queue", queue, "error_type", errType(err))
		return 1, cleanup
	}
	_ = setup.Close()
	_, deliveries, err := consumeQueue(conn, queue, false)
	if err != nil {
		logger.Error("rabbitmqprobe: consume", "queue", queue, "error_type", errType(err))
		return 1, cleanup
	}
	if err := writeSync(cfg.syncDir, "linkonly-ready"); err != nil {
		logger.Error("rabbitmqprobe: ready file", "error_type", errType(err))
		return 1, cleanup
	}
	logger.Info("rabbitmqprobe: consume active", "queue", queue)
	want := map[string]int{"linkonly": 2}
	r := consumeLoop(ctx, logger, rmq, queue, deliveries, sum(want),
		func(hctx context.Context, _ amqp.Delivery, c string) error { return handle(hctx, cfg.delay, c) }, settleDefault)
	if !sameTally(r.tally, want) {
		logger.Error("rabbitmqprobe: unexpected cases", "queue", queue, "got", fmt.Sprint(r.tally), "want", fmt.Sprint(want))
		r.failures++
	}
	return r.failures, cleanup
}

func ring(ctx context.Context, cfg settings, logger *slog.Logger) (int, func()) {
	conn, rmq, err := connect(cfg, logger)
	if err != nil {
		return 1, nil
	}
	cleanup := closeConn(conn)
	n := cfg.ringMessages
	in, out := "", ""
	if cfg.ringIn != "" {
		in = cfg.ringPrefix + "." + cfg.ringIn
	}
	if cfg.ringOut != "" {
		out = cfg.ringPrefix + "." + cfg.ringOut
	}
	setup, err := conn.Channel()
	if err != nil {
		logger.Error("rabbitmqprobe: channel", "error_type", errType(err))
		return 1, cleanup
	}
	for _, q := range []string{in, out} {
		if q == "" {
			continue
		}
		if err := declare(setup, nil, q); err != nil {
			logger.Error("rabbitmqprobe: declare", "queue", q, "error_type", errType(err))
			return 1, cleanup
		}
	}
	_ = setup.Close()

	done := make(chan loopResult, 1)
	if in != "" {
		_, deliveries, err := consumeQueue(conn, in, false)
		if err != nil {
			logger.Error("rabbitmqprobe: consume", "queue", in, "error_type", errType(err))
			return 1, cleanup
		}
		var relay *amqp.Channel
		if out != "" {
			if relay, err = confirmChannel(conn); err != nil {
				logger.Error("rabbitmqprobe: publish channel", "error_type", errType(err))
				return 1, cleanup
			}
		}
		go func() {
			done <- consumeLoop(ctx, logger, rmq, in, deliveries, n,
				func(hctx context.Context, _ amqp.Delivery, c string) error {
					if err := handle(hctx, cfg.delay, c); err != nil || c != "ring" || out == "" {
						return err
					}
					if err := publish(hctx, rmq, relay, "", out, message("ring")); err != nil {
						logger.Error("rabbitmqprobe: ring publish failed", "queue", out, "error_type", errType(err))
						return err
					}
					return nil
				}, settleDefault)
		}()
	}
	if err := writeSync(cfg.syncDir, "ring-ready-"+probeLang); err != nil {
		logger.Error("rabbitmqprobe: ready file", "error_type", errType(err))
		return 1, cleanup
	}
	logger.Info("rabbitmqprobe: ring ready", "in", in, "out", out)

	failures := 0
	if cfg.ringStart != "" {
		peers := make([]string, 0, len(cfg.ringPeers))
		for _, p := range cfg.ringPeers {
			peers = append(peers, "ring-ready-"+p)
		}
		if err := waitSync(ctx, cfg.syncDir, peers...); err != nil {
			logger.Error("rabbitmqprobe: ring peers not ready", "error_type", errType(err))
			return failures + 1, cleanup
		}
		pub, err := confirmChannel(conn)
		if err != nil {
			logger.Error("rabbitmqprobe: publish channel", "error_type", errType(err))
			return failures + 1, cleanup
		}
		tracer := otelhelper.GetTracer(scopeName)
		start := cfg.ringPrefix + "." + cfg.ringStart
		for i := 1; i <= n; i++ {
			rctx, span := tracer.Start(ctx, ringSpan, trace.WithNewRoot(), trace.WithSpanKind(trace.SpanKindInternal),
				trace.WithAttributes(attribute.Int("probe.ring.message", i)))
			err := publish(rctx, rmq, pub, "", start, message("ring"))
			span.End()
			if err != nil {
				logger.Error("rabbitmqprobe: ring start publish failed", "queue", start, "message", i, "error_type", errType(err))
				failures++
				continue
			}
			logger.Info("rabbitmqprobe: ring message sent", "queue", start, "message", i)
		}
	}
	if in != "" {
		r := <-done
		failures += r.failures
		if !sameTally(r.tally, map[string]int{"ring": n}) {
			logger.Error("rabbitmqprobe: unexpected ring cases", "queue", in, "got", fmt.Sprint(r.tally), "want", n)
			failures++
		}
	}
	return failures, cleanup
}
