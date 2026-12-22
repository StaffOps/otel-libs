package otelkafka

import (
	"context"
	"errors"
	"fmt"
	"net"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
	"go.opentelemetry.io/otel/semconv/v1.45.0/messagingconv"

	// The core links the exception-record hook of internal/exclog (ADR-014).
	_ "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/internal/exclog"
)

// Values of the messaging keys (semantic conventions v1.45.0, design MQ-D6).
const (
	systemKafka    = "kafka"
	opSend         = "send"
	opProcess      = "process"
	errorTypeOther = "_OTHER"
)

// defaultKafkaPort is the port of a seed broker given without one (franz-go's
// default).
const defaultKafkaPort = 9092

// maxKeyCodePoints bounds kafka.message.key (MQ15).
const maxKeyCodePoints = 256

// durationBuckets are the semconv advisory buckets of the two messaging
// duration histograms (SC45/messaging-metrics.md, design MQ-D14).
var durationBuckets = []float64{0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10}

// instruments are the four messaging metrics (MQ10, design MQ-D14).
type instruments struct {
	opDuration   metric.Float64Histogram
	sent         metric.Int64Counter
	consumed     metric.Int64Counter
	procDuration metric.Float64Histogram
}

// newInstruments creates the four instruments on m. An instrument that cannot
// be created records nothing (the semconv constructors return a no-op one)
// and is reported once.
func newInstruments(m metric.Meter) instruments {
	opDuration, err1 := messagingconv.NewClientOperationDuration(m, metric.WithExplicitBucketBoundaries(durationBuckets...))
	sent, err2 := messagingconv.NewClientSentMessages(m)
	consumed, err3 := messagingconv.NewClientConsumedMessages(m)
	procDuration, err4 := messagingconv.NewProcessDuration(m, metric.WithExplicitBucketBoundaries(durationBuckets...))
	if err := errors.Join(err1, err2, err3, err4); err != nil {
		warnOnceAt("instruments", "otelkafka: a messaging metric is not recorded: its instrument could not be created",
			"error_type", fmt.Sprintf("%T", err))
	}
	return instruments{
		opDuration:   opDuration.Inst(),
		sent:         sent.Inst(),
		consumed:     consumed.Inst(),
		procDuration: procDuration.Inst(),
	}
}

// binding is what the spans and points take from the kgo client the
// instrumentation was given to (OnNewClient), or from the options alone
// before that.
type binding struct {
	clientID string
	group    string
	host     string
	port     int
	hasAddr  bool
	// noAck: the client produces with acks=0 (kgo.NoAck), so the offsets
	// franz-go gives the promises are made up (MX14 review M1).
	noAck bool
	// disabled: another instrumentation's hooks are on the client (MQ17).
	disabled bool
}

// serverAttributes are server.address and server.port, when known.
func (b *binding) serverAttributes() []attribute.KeyValue {
	if !b.hasAddr {
		return nil
	}
	return []attribute.KeyValue{semconv.ServerAddressKey.String(b.host), semconv.ServerPortKey.Int(b.port)}
}

// parseSeed reads the host and port of one seed broker as franz-go accepts
// it: "host:port", "host" (port 9092), "[v6]:port", "[v6]", or a bare IPv6
// literal (port 9092). Anything up to a last "@" is dropped, so user
// information can never become server.address (MQ18).
func parseSeed(seed string) (host string, port int, ok bool) {
	s := strings.TrimSpace(seed)
	if i := strings.LastIndexByte(s, '@'); i >= 0 {
		s = s[i+1:]
	}
	if s == "" {
		return "", 0, false
	}
	if strings.HasPrefix(s, "[") {
		end := strings.IndexByte(s, ']')
		if end <= 1 {
			return "", 0, false
		}
		host, rest := s[1:end], s[end+1:]
		if rest == "" {
			return host, defaultKafkaPort, true
		}
		if !strings.HasPrefix(rest, ":") {
			return "", 0, false
		}
		p, ok := validPort(rest[1:])
		if !ok {
			return "", 0, false
		}
		return host, p, true
	}
	if !strings.Contains(s, ":") {
		return s, defaultKafkaPort, true
	}
	h, p, err := net.SplitHostPort(s)
	if err != nil {
		return s, defaultKafkaPort, true // an IPv6 literal without brackets
	}
	n, ok := validPort(p)
	if !ok || h == "" {
		return "", 0, false
	}
	return h, n, true
}

func validPort(s string) (int, bool) {
	n, err := strconv.Atoi(s)
	if err != nil || n < 1 || n > 65535 {
		return 0, false
	}
	return n, true
}

// messageKey is kafka.message.key of key (MQ15): its first 256 code points
// when its bytes are valid UTF-8; nothing for a null or non-UTF-8 key.
func messageKey(key []byte) (string, bool) {
	if key == nil || !utf8.Valid(key) {
		return "", false
	}
	n := 0
	for i := range string(key) {
		if n == maxKeyCodePoints {
			return string(key[:i]), true
		}
		n++
	}
	return string(key), true
}

// spanName is "{operation} {destination}", or the operation alone without a
// destination (design MQ-D6).
func spanName(op, dest string) string {
	if dest == "" {
		return op
	}
	return op + " " + dest
}

// destinationAttribute is the destination of a metric point: the template
// when one applies, else the topic (design MQ-D14).
func destinationAttribute(dest string, isTemplate bool) attribute.KeyValue {
	if isTemplate {
		return semconv.MessagingDestinationTemplateKey.String(dest)
	}
	return semconv.MessagingDestinationNameKey.String(dest)
}

// outcome of a send or a process call (MQ11, design MQ-D11).
type outcome int

const (
	outcomeSuccess outcome = iota
	outcomeCancelled
	outcomeFailure
)

// classify: no error is a success, the caller's cancellation is not a
// failure, anything else (a timeout included) is. Cancellation is the core's
// D15 rule (MX14 review M2): every leaf of err's tree is context.Canceled or
// a gRPC Canceled status, so errors.Join(ctx.Err(), realErr) is a failure.
func classify(err error) outcome {
	switch {
	case err == nil:
		return outcomeSuccess
	case isCancellation(err):
		return outcomeCancelled
	}
	return outcomeFailure
}

// isCancellation is the core's rule through internal/exclog; while the core
// is not linked (never in practice: this package imports it), errors.Is.
func isCancellation(err error) bool {
	if exclog.IsCancellation != nil {
		return exclog.IsCancellation(err)
	}
	return errors.Is(err, context.Canceled)
}

// franzErrorNames are the stable error.type values of the franz-go client
// errors a promise gets (FRANZ v1.22.4 pkg/kgo/errors.go; MX14 review M3).
// They come first: ErrRecordTimeout may wrap the last broker error.
var franzErrorNames = []struct {
	err  error
	name string
}{
	{kgo.ErrRecordTimeout, "RECORD_TIMEOUT"},
	{kgo.ErrRecordRetries, "RECORD_RETRIES"},
	{kgo.ErrMaxBuffered, "MAX_BUFFERED"},
	{kgo.ErrClientClosed, "CLIENT_CLOSED"},
}

// sendErrorType is error.type of a failed send (design MQ-D11 item 2): the
// stable name of a franz-go client error in err's chain (franzErrorNames),
// else the Kafka protocol error name of a kerr.Error in err's chain
// (franz-go wraps it with fmt.Errorf; its Message is the protocol name,
// MESSAGE_TOO_LARGE for code 10; a code franz-go does not know is
// UNKNOWN_SERVER_ERROR), else the D15 default type.
func sendErrorType(err error) string {
	for _, f := range franzErrorNames {
		if errors.Is(err, f.err) {
			return f.name
		}
	}
	var ke *kerr.Error
	if errors.As(err, &ke) && ke != nil && ke.Message != "" {
		return ke.Message
	}
	return errorType(err)
}

// errorType is the D15 type of err (the core's rule through internal/exclog:
// an ErrorType() string override first), else _OTHER.
func errorType(err error) (s string) {
	defer func() {
		if recover() != nil || s == "" {
			s = errorTypeOther
		}
	}()
	if exclog.TypeOf != nil {
		return exclog.TypeOf(err)
	}
	return fmt.Sprintf("%T", err)
}

// panicValue is a recovered panic value that is not an error: the failure
// record's text is fmt.Sprint(v) and its type %T, as WithSpan does.
type panicValue struct{ v any }

func (p panicValue) Error() string     { return fmt.Sprint(p.v) }
func (p panicValue) ErrorType() string { return fmt.Sprintf("%T", p.v) }

// panicError is the error a recovered panic value is recorded as.
func panicError(p any) error {
	if err, ok := p.(error); ok {
		return err
	}
	return panicValue{v: p}
}
