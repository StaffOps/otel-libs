package otelkafka

import (
	"reflect"
	"sync/atomic"

	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/metric"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
	"go.opentelemetry.io/otel/trace"
)

// Kafka is the helper's instrumentation of one franz-go client: its hooks
// (ClientOpts) give the send spans, and Process gives the process span of a
// record the client consumed. Create one per kgo.Client.
type Kafka struct {
	cfg     config
	tracer  trace.Tracer
	inst    instruments
	hook    *hook
	unbound binding
	bound   atomic.Pointer[binding]
}

// New returns an instrumentation that takes its TracerProvider and
// MeterProvider from the options, else from the globals when New runs (call
// otelhelper.Setup first). An invalid option value is an error.
func New(opts ...Option) (*Kafka, error) {
	var cfg config
	for _, o := range opts {
		if o != nil {
			o(&cfg)
		}
	}
	if cfg.err != nil {
		return nil, cfg.err
	}
	tp := cfg.tp
	if tp == nil {
		tp = otel.GetTracerProvider()
	}
	mp := cfg.mp
	if mp == nil {
		mp = otel.GetMeterProvider()
	}
	k := &Kafka{
		cfg:     cfg,
		tracer:  tp.Tracer(ScopeName, trace.WithInstrumentationVersion(Version), trace.WithSchemaURL(semconv.SchemaURL)),
		inst:    newInstruments(mp.Meter(ScopeName, metric.WithInstrumentationVersion(Version), metric.WithSchemaURL(semconv.SchemaURL))),
		unbound: binding{host: cfg.host, port: cfg.port, hasAddr: cfg.hasAddr},
	}
	k.hook = &hook{k: k}
	return k, nil
}

// ClientOpts returns the options that install the instrumentation's hooks on
// a client: pass them to kgo.NewClient. Every record the client produces then
// gets a send span (a record produced by a client without them gets none).
func (k *Kafka) ClientOpts() []kgo.Opt {
	return []kgo.Opt{kgo.WithHooks(k.hook)}
}

// current is the binding of the client the hooks were given to, else the one
// of the options alone.
func (k *Kafka) current() *binding {
	if b := k.bound.Load(); b != nil {
		return b
	}
	return &k.unbound
}

// bindClient reads what the telemetry needs from the client's options when
// the client is created (HookNewClient runs before any client goroutine).
func (k *Kafka) bindClient(cl *kgo.Client) {
	clientID, _ := cl.OptValue(kgo.ClientID).(string)
	if clientID == franzDefaultClientID {
		clientID = "" // not configured by the application (MQ4: "when configured")
	}
	group, _ := cl.OptValue(kgo.ConsumerGroup).(string)
	seeds, _ := cl.OptValue(kgo.SeedBrokers).([]string)
	hooks, _ := cl.OptValue(kgo.WithHooks).([]kgo.Hook)
	acks, _ := cl.OptValue(kgo.RequiredAcks).(kgo.Acks)
	k.bindAcks(clientID, group, seeds, hooks, acks == kgo.NoAck())
}

// bind records the client's settings, with acknowledgements on.
func (k *Kafka) bind(clientID, group string, seeds []string, hooks []kgo.Hook) {
	k.bindAcks(clientID, group, seeds, hooks, false)
}

// bindAcks records the client's settings. Only the first client is kept: a
// second one writes a line and keeps the first one's settings.
func (k *Kafka) bindAcks(clientID, group string, seeds []string, hooks []kgo.Hook, noAck bool) {
	b := &binding{clientID: clientID, group: group, noAck: noAck}
	switch {
	case k.cfg.hasAddr:
		b.host, b.port, b.hasAddr = k.cfg.host, k.cfg.port, true
	case len(seeds) > 0:
		b.host, b.port, b.hasAddr = parseSeed(seeds[0])
	}
	if pkg := foreignHook(hooks); pkg != "" {
		b.disabled = true
		warnOnceAt("foreign:"+pkg, "otelkafka: the client also has another Kafka instrumentation's hooks; the helper writes no send span for this client",
			"package", pkg)
	}
	if !k.bound.CompareAndSwap(nil, b) {
		warnOnceAt("rebound", "otelkafka: one Kafka instrumentation was given to a second kgo client; its telemetry keeps the first client's settings (create one per client)")
	}
}

// franzDefaultClientID is the client id franz-go sends when the application
// sets none; it is not recorded as messaging.client.id.
const franzDefaultClientID = "kgo"

// foreignHookPackages are the packages whose hooks also trace produced
// records (design MQ-D17): franz-go's kotel plugin.
var foreignHookPackages = []string{"github.com/twmb/franz-go/plugin/kotel"}

// foreignHook returns the package of the first hook that comes from
// foreignHookPackages, else "".
func foreignHook(hooks []kgo.Hook) string {
	for _, h := range hooks {
		if _, own := h.(*hook); own {
			continue
		}
		t := reflect.TypeOf(h)
		for t != nil && t.Kind() == reflect.Pointer {
			t = t.Elem()
		}
		if t == nil {
			continue
		}
		for _, p := range foreignHookPackages {
			if t.PkgPath() == p {
				return p
			}
		}
	}
	return ""
}

// hook implements the franz-go hooks of the instrumentation.
type hook struct{ k *Kafka }

var (
	_ kgo.HookNewClient               = (*hook)(nil)
	_ kgo.HookProduceRecordBuffered   = (*hook)(nil)
	_ kgo.HookProduceRecordUnbuffered = (*hook)(nil)
)

// OnNewClient binds the instrumentation to the client.
func (h *hook) OnNewClient(cl *kgo.Client) {
	defer contain("bind")
	h.k.bindClient(cl)
}

// OnProduceRecordBuffered starts the send span of r and injects its context
// into r's headers.
func (h *hook) OnProduceRecordBuffered(r *kgo.Record) {
	defer contain("send-start")
	h.k.startSend(r)
}

// OnProduceRecordUnbuffered ends the send span of r with the outcome the
// promise gets, and records the send metrics.
func (h *hook) OnProduceRecordUnbuffered(r *kgo.Record, err error) {
	defer contain("send-end")
	h.k.endSend(r, err)
}

// destination is the destination of topic in span names and metrics: its
// template when WithDestinationTemplate gives one, else the topic.
func (k *Kafka) destination(topic string) (dest string, isTemplate bool) {
	if k.cfg.template == nil {
		return topic, false
	}
	tmpl := k.template(topic)
	if tmpl == "" {
		return topic, false
	}
	return tmpl, true
}

// template calls the application's template function, which must not panic
// the send or the process call.
func (k *Kafka) template(topic string) (tmpl string) {
	defer func() {
		if p := recover(); p != nil {
			warnContained("destination-template", p)
			tmpl = ""
		}
	}()
	return k.cfg.template(topic)
}
