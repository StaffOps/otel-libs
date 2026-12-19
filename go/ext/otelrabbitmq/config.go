package otelrabbitmq

import (
	"errors"
	"fmt"
	"strings"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"
)

// DefaultConfirmTimeout bounds how long a span of PublishWithDeferredConfirm
// waits for its publisher confirm (design MQ-D24 "Go deferred confirms" rule
// 3; a chosen value, owner answer Q11).
const DefaultConfirmTimeout = 30 * time.Second

// Option configures New, Dial and DialConfig.
type Option interface{ apply(*config) }

// CallOption configures one Publish, PublishWithDeferredConfirm, Process or
// Consume call. Each call uses the options that concern it and ignores the
// others.
type CallOption interface{ applyCall(*callConfig) }

type config struct {
	tp             trace.TracerProvider
	mp             metric.MeterProvider
	host           string
	port           int
	hasServer      bool
	confirmTimeout time.Duration
	linkOnly       bool
	err            error
}

type callConfig struct {
	err      error
	template string
	linkOnly bool
	links    []trace.Link
	queue    string
	hasQueue bool
	flags    QueueFlags
}

type optionFunc func(*config)

func (f optionFunc) apply(c *config) { f(c) }

type callOptionFunc func(*callConfig)

func (f callOptionFunc) applyCall(c *callConfig) { f(c) }

// WithTracerProvider sets the TracerProvider of the spans (default: the global
// one when New runs, which otelhelper.Setup installs). nil is ignored.
func WithTracerProvider(tp trace.TracerProvider) Option {
	return optionFunc(func(c *config) {
		if tp != nil {
			c.tp = tp
		}
	})
}

// WithMeterProvider sets the MeterProvider of the messaging metrics and of
// the queue-depth gauge (default: the global one when New runs). nil is
// ignored.
func WithMeterProvider(mp metric.MeterProvider) Option {
	return optionFunc(func(c *config) {
		if mp != nil {
			c.mp = mp
		}
	})
}

// WithServerAddress sets server.address and server.port of every span and
// point (design MQ-D6): the configured broker host and port of a connection
// made without Dial or DialConfig. Dial and DialConfig take them from the URL;
// this option wins over the URL. A host with a scheme, userinfo, a path or a
// space, or a port outside [0, 65535], makes New fail (contract R8: invalid
// code values fail fast). Port 0 leaves server.port out.
func WithServerAddress(host string, port int) Option {
	return optionFunc(func(c *config) {
		switch {
		case host == "":
			c.err = errors.Join(c.err, errors.New("otelrabbitmq: WithServerAddress: empty host"))
		case strings.ContainsAny(host, "@/? \t\r\n"):
			c.err = errors.Join(c.err, errors.New("otelrabbitmq: WithServerAddress: the host must be a host name or an IP address, not a URL"))
		case port < 0 || port > 65535:
			c.err = errors.Join(c.err, fmt.Errorf("otelrabbitmq: WithServerAddress: port %d is outside [0, 65535]", port))
		default:
			c.host, c.port, c.hasServer = host, port, true
		}
	})
}

// WithConfirmTimeout bounds how long a span of PublishWithDeferredConfirm
// waits for the broker's confirm: a span still open after d ends ERROR with
// error.type=confirm-timeout (design MQ-D24). Default DefaultConfirmTimeout.
// d <= 0 makes New fail.
func WithConfirmTimeout(d time.Duration) Option {
	return optionFunc(func(c *config) {
		if d <= 0 {
			c.err = errors.Join(c.err, fmt.Errorf("otelrabbitmq: WithConfirmTimeout: %v is not positive", d))
			return
		}
		c.confirmTimeout = d
	})
}

// WithLinkOnly makes every process span of the Instrumentation link to the
// message's creation context instead of being its child (design MQ-D8, MQ7):
// its parent is the context passed to Process, or a root. LinkOnly does it for
// one call.
func WithLinkOnly() Option {
	return optionFunc(func(c *config) { c.linkOnly = true })
}

// LinkOnly is WithLinkOnly for one Process call.
func LinkOnly() CallOption {
	return callOptionFunc(func(c *callConfig) { c.linkOnly = true })
}

// errEmptyTemplate is returned by the call given WithDestinationTemplate("").
var errEmptyTemplate = errors.New("otelrabbitmq: WithDestinationTemplate: the template is empty")

// WithDestinationTemplate sets messaging.destination.template, which replaces
// the default template (the exchange for a publish, the queue for a process)
// in the span name and on the metrics (MQ3, MQ5). An empty template is an
// invalid value (R8: fail fast in code): the call given it (Publish,
// PublishWithDeferredConfirm, Process, Consume) returns an error and does
// nothing else.
func WithDestinationTemplate(template string) CallOption {
	return callOptionFunc(func(c *callConfig) {
		if template == "" {
			c.err = errEmptyTemplate
			return
		}
		c.template = template
	})
}

// WithLinks adds links to a process span, at its start (MQ9). Invalid span
// contexts are dropped. For send spans use WithSendLinks on the context.
func WithLinks(links ...trace.Link) CallOption {
	return callOptionFunc(func(c *callConfig) { c.links = append(c.links, validLinks(links)...) })
}

// WithQueue names the queue a delivery came from, for a delivery that did not
// come through Consume (Channel.Get, a raw Channel.Consume). A delivery from
// Consume already carries its queue.
func WithQueue(queue string) CallOption {
	return callOptionFunc(func(c *callConfig) { c.queue, c.hasQueue = queue, true })
}

// QueueFlags describe a queue the helper cannot see declared (design MQ-D6):
// Anonymous for a server-named queue (a name starting with "amq.gen-" is
// detected without it), Temporary for an exclusive or auto-delete queue.
type QueueFlags struct {
	Anonymous bool
	Temporary bool
}

// WithQueueFlags sets the flags of the consumed queue: pass it to Consume (its
// deliveries carry them) or to Process.
func WithQueueFlags(f QueueFlags) CallOption {
	return callOptionFunc(func(c *callConfig) { c.flags = f })
}

func newCallConfig(linkOnly bool, opts []CallOption) callConfig {
	cc := callConfig{linkOnly: linkOnly}
	for _, o := range opts {
		if o != nil {
			o.applyCall(&cc)
		}
	}
	return cc
}

// validLinks drops the links whose span context is not valid (MQ9).
func validLinks(links []trace.Link) []trace.Link {
	out := make([]trace.Link, 0, len(links))
	for _, l := range links {
		if l.SpanContext.IsValid() {
			out = append(out, l)
		}
	}
	return out
}

// Dial connects with amqp.Dial and returns the connection with an
// Instrumentation whose server.address and server.port are the URL's host
// and port (never its userinfo or vhost, MQ18). Invalid options fail before
// the connection is made.
func Dial(url string, opts ...Option) (*amqp.Connection, *Instrumentation, error) {
	return dial(url, opts, func() (*amqp.Connection, error) { return amqp.Dial(url) })
}

// DialConfig is Dial with amqp.DialConfig and its config (Config.Recovery
// included: the deferred-confirm spans follow its recovery, design MQ-D24).
func DialConfig(url string, cfg amqp.Config, opts ...Option) (*amqp.Connection, *Instrumentation, error) {
	return dial(url, opts, func() (*amqp.Connection, error) { return amqp.DialConfig(url, cfg) })
}

func dial(url string, opts []Option, connect func() (*amqp.Connection, error)) (*amqp.Connection, *Instrumentation, error) {
	uri, err := amqp.ParseURI(url)
	if err != nil {
		// amqp091's own error, as amqp.Dial would return it; never logged here.
		return nil, nil, err
	}
	inst, err := New(append([]Option{WithServerAddress(uri.Host, uri.Port)}, opts...)...)
	if err != nil {
		return nil, nil, err
	}
	conn, err := connect()
	if err != nil {
		return nil, nil, err
	}
	return conn, inst, nil
}

// New returns an Instrumentation for a connection made without Dial or
// DialConfig; WithServerAddress gives its configured address (without it the
// spans and points have no server.*). It fails on an invalid option.
func New(opts ...Option) (*Instrumentation, error) {
	cfg := &config{confirmTimeout: DefaultConfirmTimeout}
	for _, o := range opts {
		if o != nil {
			o.apply(cfg)
		}
	}
	if cfg.err != nil {
		return nil, cfg.err
	}
	if cfg.tp == nil {
		cfg.tp = otel.GetTracerProvider()
	}
	if cfg.mp == nil {
		cfg.mp = otel.GetMeterProvider()
	}
	return newInstrumentation(cfg), nil
}
