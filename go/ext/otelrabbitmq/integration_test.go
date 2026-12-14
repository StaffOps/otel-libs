package otelrabbitmq

// Tests against a real RabbitMQ (PARITY_RABBITMQ_URI, the CI service
// container; skipped without it unless PARITY_REQUIRE_RABBITMQ is set):
// publish, consume and settle, the confirm nack, the deferred-confirm close
// rules with and without Config.Recovery (design MQ-D24), and the queue-depth
// gauge with and without recovery (MQ-D13, task MX13). A TCP proxy
// (proxy_test.go) pauses the broker's replies and drops the connection.

import (
	"context"
	"fmt"
	"net"
	"net/url"
	"os"
	"strings"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

const (
	envParityRabbitURI     = "PARITY_RABBITMQ_URI"
	envParityRequireRabbit = "PARITY_REQUIRE_RABBITMQ"
)

func brokerURI(t *testing.T) string {
	t.Helper()
	uri := os.Getenv(envParityRabbitURI)
	if uri == "" {
		if os.Getenv(envParityRequireRabbit) != "" {
			t.Fatalf("%s is set but %s is not", envParityRequireRabbit, envParityRabbitURI)
		}
		t.Skipf("needs a RabbitMQ broker (%s unset)", envParityRabbitURI)
	}
	return uri
}

// brokerTarget is the host:port of the URI, and the URI with another host:port.
func brokerTarget(t *testing.T, uri string) (target string, via func(addr string) string) {
	t.Helper()
	u, err := url.Parse(uri)
	if err != nil {
		t.Fatal(err)
	}
	target = u.Host
	if u.Port() == "" {
		target = net.JoinHostPort(u.Hostname(), "5672")
	}
	return target, func(addr string) string {
		v := *u
		v.Host = addr
		return v.String()
	}
}

// adminChannel is a channel of a connection the helper does not instrument.
func adminChannel(t *testing.T, uri string) *amqp.Channel {
	t.Helper()
	conn, err := amqp.Dial(uri)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	ch, err := conn.Channel()
	if err != nil {
		t.Fatal(err)
	}
	return ch
}

// testQueue declares a fresh durable queue (deleted at the end) with args:
// RabbitMQ 4 deprecates transient non-exclusive queues.
func testQueue(t *testing.T, admin *amqp.Channel, name string, args amqp.Table) string {
	t.Helper()
	name = "otelrabbitmq.test." + name
	_, _ = admin.QueueDelete(name, false, false, false)
	if _, err := admin.QueueDeclare(name, true, false, false, false, args); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _, _ = admin.QueueDelete(name, false, false, false) })
	return name
}

func recoveryConfig() amqp.Config {
	return amqp.Config{Recovery: &amqp.Recovery{
		ReconnectionConfig: &amqp.ReconnectionConfig{MaxRetryCount: 400, RetryInterval: 50 * time.Millisecond},
		ConnectionRecovery: &amqp.DefaultConnectionRecovery{},
		TopologyRecovery:   &amqp.DefaultTopologyRecovery{},
	}}
}

func waitState(t *testing.T, states chan *amqp.StateChanged, want amqp.LifeCycleState, d time.Duration) {
	t.Helper()
	timeout := time.After(d)
	for {
		select {
		case sc, ok := <-states:
			if !ok {
				t.Fatalf("the state listener closed before %v", want)
			}
			if sc.To == want {
				return
			}
		case <-timeout:
			t.Fatalf("no change to %v within %v", want, d)
		}
	}
}

func errorTypeOf(s tracetest.SpanStub) string {
	v, _ := attrsOf(s.Attributes)["error.type"].(string)
	return v
}

// MQ2-MQ6, MQ10, MQ13, MQ18 on the wire: publish, consume, process, settle;
// the URI's password and vhost, a header and the payload never reach telemetry.
func TestPublishConsumeAgainstBroker(t *testing.T) {
	uri := brokerURI(t)
	usePropagators(t)
	diag := captureDiag(t)
	base := helperGoroutines.Load()
	p := newTestProviders(t, sdktrace.AlwaysSample())
	admin := adminChannel(t, uri)
	q := testQueue(t, admin, "publish-consume", nil)
	conn, rmq, err := Dial(uri, WithTracerProvider(p.tp), WithMeterProvider(p.mp))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	ch, err := conn.Channel()
	if err != nil {
		t.Fatal(err)
	}
	ctx, app := p.tp.Tracer("app").Start(context.Background(), "app")
	msg := amqp.Publishing{Headers: amqp.Table{"x-parity-secret": "parity-secret-header"}, Body: []byte("parity-secret-payload"), MessageId: "m"}
	for n := 0; n < 2; n++ {
		if err := rmq.Publish(ctx, ch, "", q, false, false, msg); err != nil {
			t.Fatal(err)
		}
	}
	app.End()
	deliveries, err := Consume(ch, q, "", false, false, false, false, nil)
	if err != nil {
		t.Fatal(err)
	}
	for n := 0; n < 2; n++ {
		var d amqp.Delivery
		select {
		case d = <-deliveries:
		case <-time.After(10 * time.Second):
			t.Fatal("no delivery")
		}
		nack := n == 1
		err := rmq.Process(context.Background(), d, func(context.Context) error {
			if nack {
				return d.Nack(false, false)
			}
			return nil
		})
		if err != nil {
			t.Fatal(err)
		}
		if !nack {
			_ = d.Ack(false)
		}
	}
	_ = ch.Close()
	for range deliveries {
	}
	spans := p.spans()
	if len(spans) != 4 {
		t.Fatalf("spans = %d", len(spans))
	}
	u, _ := url.Parse(uri)
	for n, s := range spans {
		a := attrsOf(s.Attributes)
		if a["server.address"] != u.Hostname() {
			t.Errorf("span %d server.address = %v, want %s", n, a["server.address"], u.Hostname())
		}
	}
	if spans[0].Name != "publish "+q || spans[2].Name != "process "+q || spans[2].Parent.SpanID() != spans[0].SpanContext.SpanID() {
		t.Errorf("spans = %s, %s (parent %v)", spans[0].Name, spans[2].Name, spans[2].Parent)
	}
	if a := attrsOf(spans[3].Attributes); a["otelhelper.messaging.settlement"] != "nack" || a["otelhelper.messaging.requeue"] != false || spans[3].Status.Code != codes.Unset {
		t.Errorf("nacked span = %v %v", a, spans[3].Status)
	}
	dump := fmt.Sprint(spans) + fmt.Sprint(p.metrics(t)) + diag.String()
	sentinels := []string{"parity-secret-header", "parity-secret-payload"}
	if pw, ok := u.User.Password(); ok && pw != "" {
		sentinels = append(sentinels, pw)
	}
	if vh := strings.TrimPrefix(u.Path, "/"); vh != "" {
		sentinels = append(sentinels, vh)
	}
	for _, s := range sentinels {
		if strings.Contains(dump, s) {
			t.Errorf("telemetry carries a sentinel %q (MQ18)", s)
		}
	}
	goroutinesSettle(t, base)
}

// MX14 review H1, L4 and the owner ruling of 2026-12-14 on the wire: an RPC
// reply to a server-named queue through the default exchange, consumed with
// Consume(ch, ""): the publish keeps amq.default, the process span is
// "process", anonymous, and names the routing key (SC45/rabbitmq.md:324).
func TestRPCReplyQueueAgainstBroker(t *testing.T) {
	uri := brokerURI(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	conn, rmq, err := Dial(uri, WithTracerProvider(p.tp), WithMeterProvider(p.mp))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	ch, err := conn.Channel()
	if err != nil {
		t.Fatal(err)
	}
	q, err := ch.QueueDeclare("", false, true, true, false, nil)
	if err != nil {
		t.Fatal(err)
	}
	if err := rmq.Publish(context.Background(), ch, "", q.Name, false, false, amqp.Publishing{Body: []byte("x")}); err != nil {
		t.Fatal(err)
	}
	deliveries, err := Consume(ch, "", "", true, false, false, false, nil)
	if err != nil {
		t.Fatal(err)
	}
	select {
	case d := <-deliveries:
		if err := rmq.Process(context.Background(), d, func(context.Context) error { return nil }); err != nil {
			t.Fatal(err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("no delivery")
	}
	_ = ch.Close()
	for range deliveries {
	}
	spans := p.spans()
	if len(spans) != 2 || spans[0].Name != "publish amq.default" || spans[1].Name != "process" {
		t.Fatalf("spans = %v", spans)
	}
	a := attrsOf(spans[1].Attributes)
	if a["messaging.destination.name"] != q.Name || a["messaging.destination.anonymous"] != true || a["messaging.destination.template"] != nil {
		t.Errorf("process attributes = %v", a)
	}
	if a := attrsOf(spans[0].Attributes); a["messaging.destination.name"] != q.Name || a["messaging.destination.template"] != "amq.default" {
		t.Errorf("publish attributes = %v", a)
	}
}

// MQ11, MQ-D21: a reject-publish queue makes the broker nack: broker-nack;
// an accepted message is Unset.
func TestConfirmNackAgainstBroker(t *testing.T) {
	uri := brokerURI(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	admin := adminChannel(t, uri)
	reject := testQueue(t, admin, "reject", amqp.Table{"x-max-length": int32(0), "x-overflow": "reject-publish"})
	accept := testQueue(t, admin, "accept", nil)
	conn, rmq, err := Dial(uri, WithTracerProvider(p.tp), WithMeterProvider(p.mp))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	ch, err := conn.Channel()
	if err != nil {
		t.Fatal(err)
	}
	if err := ch.Confirm(false); err != nil {
		t.Fatal(err)
	}
	dc, err := rmq.PublishWithDeferredConfirm(context.Background(), ch, "", reject, false, false, amqp.Publishing{Body: []byte("x")})
	if err != nil {
		t.Fatal(err)
	}
	if dc.Wait() {
		t.Fatal("the reject-publish queue acked")
	}
	dc, err = rmq.PublishWithDeferredConfirm(context.Background(), ch, "", accept, false, false, amqp.Publishing{Body: []byte("x")})
	if err != nil || !dc.Wait() {
		t.Fatalf("accepted publish: %v", err)
	}
	// The two spans end on watcher goroutines: select them by destination.
	byDest := map[string]tracetest.SpanStub{}
	for _, s := range p.waitSpans(t, 2) {
		byDest[attrsOf(s.Attributes)["messaging.destination.name"].(string)] = s
	}
	rejected, accepted := byDest[reject], byDest[accept]
	if errorTypeOf(rejected) != "broker-nack" || rejected.Status.Code != codes.Error || errorTypeOf(accepted) != "" || accepted.Status.Code != codes.Unset {
		t.Errorf("error types: %s %q, %s %q", reject, errorTypeOf(rejected), accept, errorTypeOf(accepted))
	}
}

// MQ-D24 without recovery: a confirm lost to a connection loss is the close
// reason (frame-error), also when the owner goroutine is busy at the close.
func TestDeferredConfirmConnectionLossAgainstBroker(t *testing.T) {
	uri := brokerURI(t)
	for _, busy := range []bool{false, true} {
		t.Run(fmt.Sprintf("busy=%v", busy), func(t *testing.T) {
			p := newTestProviders(t, sdktrace.AlwaysSample())
			admin := adminChannel(t, uri)
			q := testQueue(t, admin, fmt.Sprintf("loss-%v", busy), nil)
			target, via := brokerTarget(t, uri)
			proxy := newTCPProxy(t, target)
			conn, rmq, err := DialConfig(via(proxy.addr()), amqp.Config{}, WithTracerProvider(p.tp))
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = conn.Close() }()
			ch, err := conn.Channel()
			if err != nil {
				t.Fatal(err)
			}
			if err := ch.Confirm(false); err != nil {
				t.Fatal(err)
			}
			release := make(chan struct{})
			if busy {
				hook := func() { <-release }
				ownerHook.Store(&hook)
				defer ownerHook.Store(nil)
			}
			proxy.hold()
			dc, err := rmq.PublishWithDeferredConfirm(context.Background(), ch, "", q, false, false, amqp.Publishing{Body: []byte("x")})
			if err != nil {
				t.Fatal(err)
			}
			time.Sleep(100 * time.Millisecond) // the broker acked; the ack is held
			proxy.kill()
			if dc.Wait() {
				t.Fatal("a held confirm resolved acked")
			}
			time.Sleep(50 * time.Millisecond)
			close(release)
			proxy.release()
			spans := p.waitSpans(t, 1)
			if got := errorTypeOf(spans[0]); got != "frame-error" {
				t.Errorf("error.type = %q, want the close reason frame-error", got)
			}
		})
	}
}

// givingUpRecovery is a ConnectionRecovery that gives up without cleanup.
type givingUpRecovery struct{}

func (givingUpRecovery) OnConnectionClose(*amqp.Connection, *amqp.Error) {}
func (givingUpRecovery) OnChannelClose(*amqp.Channel, *amqp.Error)       {}

// MQ-D24 with Config.Recovery: the span ends with the close reason before the
// recovery finishes, never broker-nack; a real nack after the recovery is
// broker-nack; a recovery given up without cleanup still ends the span and
// leaves no watcher.
func TestDeferredConfirmRecoveryAgainstBroker(t *testing.T) {
	uri := brokerURI(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	admin := adminChannel(t, uri)
	q := testQueue(t, admin, "recovery", nil)
	reject := testQueue(t, admin, "recovery-reject", amqp.Table{"x-max-length": int32(0), "x-overflow": "reject-publish"})
	target, via := brokerTarget(t, uri)
	proxy := newTCPProxy(t, target)
	conn, rmq, err := DialConfig(via(proxy.addr()), recoveryConfig(), WithTracerProvider(p.tp))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	states := make(chan *amqp.StateChanged, 64)
	conn.NotifyStateChange(states)
	ch, err := conn.Channel()
	if err != nil {
		t.Fatal(err)
	}
	if err := ch.Confirm(false); err != nil {
		t.Fatal(err)
	}
	proxy.hold()
	dc, err := rmq.PublishWithDeferredConfirm(context.Background(), ch, "", q, false, false, amqp.Publishing{Body: []byte("x")})
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(100 * time.Millisecond)
	proxy.setRefuse(true)
	proxy.kill()
	spans := p.waitSpans(t, 1)
	if got := errorTypeOf(spans[0]); got != "frame-error" {
		t.Errorf("error.type = %q, want frame-error", got)
	}
	// New connections are refused: the recovery cannot have finished.
	for drained := false; !drained; {
		select {
		case sc := <-states:
			if sc.To == amqp.StateOpen {
				t.Error("the connection recovered before the span ended")
			}
		default:
			drained = true
		}
	}
	proxy.release()
	proxy.setRefuse(false)
	waitState(t, states, amqp.StateOpen, 60*time.Second)
	<-dc.Done() // the reopen resolves it not acked: ignored
	dc2, err := rmq.PublishWithDeferredConfirm(context.Background(), ch, "", reject, false, false, amqp.Publishing{Body: []byte("x")})
	if err != nil {
		t.Fatal(err)
	}
	_ = dc2.Wait()
	spans = p.waitSpans(t, 2)
	if len(spans) != 2 || errorTypeOf(spans[1]) != "broker-nack" {
		t.Errorf("after recovery: %d spans, error.type %q", len(spans), errorTypeOf(spans[len(spans)-1]))
	}

	// A recovery given up without cleanup.
	p2 := newTestProviders(t, sdktrace.AlwaysSample())
	cfg := recoveryConfig()
	cfg.Recovery.ConnectionRecovery = givingUpRecovery{}
	proxy2 := newTCPProxy(t, target)
	conn2, rmq2, err := DialConfig(via(proxy2.addr()), cfg, WithTracerProvider(p2.tp))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn2.Close() })
	ch2, err := conn2.Channel()
	if err != nil {
		t.Fatal(err)
	}
	if err := ch2.Confirm(false); err != nil {
		t.Fatal(err)
	}
	base := helperGoroutines.Load()
	proxy2.hold()
	if _, err := rmq2.PublishWithDeferredConfirm(context.Background(), ch2, "", q, false, false, amqp.Publishing{Body: []byte("x")}); err != nil {
		t.Fatal(err)
	}
	time.Sleep(100 * time.Millisecond)
	proxy2.kill()
	if got := errorTypeOf(p2.waitSpans(t, 1)[0]); got != "frame-error" {
		t.Errorf("given up: error.type = %q", got)
	}
	// The watcher left; the channel's tracker stays (a recorded limit).
	goroutinesSettle(t, base+1)
}

// MQ14 on the wire, without recovery: the ready count, a missing queue's
// line, and a declare abandoned at the deadline (channel closed, connection
// usable, the next collection right).
func TestQueueDepthAgainstBroker(t *testing.T) {
	uri := brokerURI(t)
	diag := captureDiag(t)
	base := helperGoroutines.Load()
	p := newTestProviders(t, sdktrace.AlwaysSample())
	admin := adminChannel(t, uri)
	q := testQueue(t, admin, "depth", nil)
	if err := admin.Confirm(false); err != nil {
		t.Fatal(err)
	}
	for n := 0; n < 3; n++ {
		dc, err := admin.PublishWithDeferredConfirm("", q, false, false, amqp.Publishing{Body: []byte("x")})
		if err != nil || !dc.Wait() {
			t.Fatalf("seed: %v", err)
		}
	}
	target, via := brokerTarget(t, uri)
	proxy := newTCPProxy(t, target)
	conn, rmq, err := DialConfig(via(proxy.addr()), amqp.Config{}, WithMeterProvider(p.mp), WithTracerProvider(p.tp))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	missing := "otelrabbitmq.test.missing"
	reg, err := rmq.RegisterQueueDepth(conn, []string{missing, q}, WithQueueDepthTimeout(500*time.Millisecond))
	if err != nil {
		t.Fatal(err)
	}
	vhost := conn.Config.Vhost
	read := func() map[string]int64 { return gaugePointsVhost(t, p, vhost) }
	if got := read(); got[q] != 3 || len(got) != 1 {
		t.Errorf("points = %v", got)
	}
	if countLines(diag.String(), missing) != 1 {
		t.Errorf("diagnostics = %q", diag.String())
	}
	proxy.hold()
	if got := read(); len(got) != 0 {
		t.Errorf("points while held = %v", got)
	}
	proxy.release()
	if got := read(); got[q] != 3 {
		t.Errorf("points after the deadline = %v", got)
	}
	ch, err := conn.Channel()
	if err != nil {
		t.Fatalf("the connection is not usable after an abandoned declare: %v", err)
	}
	_ = ch.Close()
	if err := reg.Unregister(); err != nil {
		t.Fatal(err)
	}
	goroutinesSettle(t, base)
}

// MQ-D13 with Config.Recovery (task MX13): a missing queue (404), a connection
// lost during a declare, and Unregister while the connection is down never
// stop the application's connection from recovering.
func TestQueueDepthRecoveryAgainstBroker(t *testing.T) {
	uri := brokerURI(t)
	captureDiag(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	admin := adminChannel(t, uri)
	q := testQueue(t, admin, "depth-recovery", nil)
	if _, err := admin.QueueDeclarePassive(q, false, false, false, false, nil); err != nil {
		t.Fatal(err)
	}
	target, via := brokerTarget(t, uri)
	proxy := newTCPProxy(t, target)
	conn, rmq, err := DialConfig(via(proxy.addr()), recoveryConfig(), WithMeterProvider(p.mp), WithTracerProvider(p.tp))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	states := make(chan *amqp.StateChanged, 64)
	conn.NotifyStateChange(states)
	vhost := conn.Config.Vhost
	reg, err := rmq.RegisterQueueDepth(conn, []string{"otelrabbitmq.test.missing", q}, WithQueueDepthTimeout(500*time.Millisecond))
	if err != nil {
		t.Fatal(err)
	}
	readUntil := func(what string) {
		t.Helper()
		deadline := time.Now().Add(30 * time.Second)
		for {
			if _, ok := gaugePointsVhost(t, p, vhost)[q]; ok {
				return
			}
			if time.Now().After(deadline) {
				t.Fatalf("%s: the queue was never read", what)
			}
			time.Sleep(100 * time.Millisecond)
		}
	}
	_ = gaugePointsVhost(t, p, vhost) // the 404 closes the gauge's channel
	readUntil("after the 404")        // the library reopened it; the missing queue is read last

	proxy.hold()
	_ = gaugePointsVhost(t, p, vhost) // the declare is pending at the deadline: busy
	proxy.setRefuse(true)
	proxy.kill() // the connection is lost during the declare
	proxy.release()
	_ = gaugePointsVhost(t, p, vhost)
	proxy.setRefuse(false)
	waitState(t, states, amqp.StateOpen, 60*time.Second)
	readUntil("after the connection recovered")

	proxy.setRefuse(true)
	proxy.kill()
	if err := reg.Unregister(); err != nil {
		t.Fatal(err)
	}
	proxy.setRefuse(false)
	waitState(t, states, amqp.StateOpen, 60*time.Second)
	ch, err := conn.Channel()
	if err != nil {
		t.Fatalf("the application's connection did not recover: %v", err)
	}
	if err := ch.PublishWithContext(context.Background(), "", q, false, false, amqp.Publishing{Body: []byte("x")}); err != nil {
		t.Fatalf("publish after recovery: %v", err)
	}
	_ = ch.Close()
}

// gaugePointsVhost is gaugePoints for the broker's vhost.
func gaugePointsVhost(t *testing.T, p *testProviders, vhost string) map[string]int64 {
	t.Helper()
	out := map[string]int64{}
	m, ok := p.metrics(t)[metricQueueMessages]
	if !ok {
		return out
	}
	for _, dp := range m.Data.(metricdata.Gauge[int64]).DataPoints {
		a := setAttrs(dp.Attributes)
		if a["otelhelper.rabbitmq.vhost.name"] != vhost {
			t.Errorf("vhost = %v, want %q", a["otelhelper.rabbitmq.vhost.name"], vhost)
		}
		out[a["otelhelper.rabbitmq.queue.name"].(string)] = dp.Value
	}
	return out
}
