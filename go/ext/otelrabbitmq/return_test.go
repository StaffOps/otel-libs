package otelrabbitmq

// Design MQ-D11 "Corrected 2026-12-16 (owner ruling, MX22)": a returned
// mandatory message ends its deferred-confirm send span ERROR with the reply
// code's name, matched by the span id in the returned traceparent header.

import (
	"context"
	"fmt"
	"sort"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

// returnRig publishes through publishConfirm on one fake channel and exposes
// the tracker's close and return listeners.
type returnRig struct {
	t       *testing.T
	i       *Instrumentation
	key     *struct{ n int }
	closes  chan *amqp.Error
	returns chan amqp.Return
}

func newReturnRig(t *testing.T, i *Instrumentation) *returnRig {
	return &returnRig{t: t, i: i, key: &struct{ n int }{}, closes: make(chan *amqp.Error, 1)}
}

// publish runs one deferred-confirm publish and returns the message the
// client received (with the injected headers).
func (r *returnRig) publish(mandatory bool, conf confirmation, msg amqp.Publishing) amqp.Publishing {
	r.t.Helper()
	var sent amqp.Publishing
	err := r.i.publishConfirm(context.Background(), r.key,
		func(chan *amqp.Error) chan *amqp.Error { return r.closes },
		func(c chan amqp.Return) chan amqp.Return { r.returns = c; return c },
		mandatory, "orders", "rk", msg, nil,
		func(_ context.Context, m amqp.Publishing) (confirmation, error) {
			sent = m
			if conf == nil {
				return nil, nil
			}
			return conf, nil
		})
	if err != nil {
		r.t.Fatal(err)
	}
	return sent
}

// waitEmpty waits until the tracker holds no span: a watcher removes its span
// just after the span ends, and the owner reads a late return on its own.
func (r *returnRig) waitEmpty() {
	r.t.Helper()
	tr := trackerFor(r.key, nil, nil)
	deadline := time.Now().Add(5 * time.Second)
	for {
		tr.mu.Lock()
		left := len(tr.open) + len(tr.ids) + len(tr.returned)
		tr.mu.Unlock()
		if left == 0 {
			return
		}
		if time.Now().After(deadline) {
			r.t.Fatalf("the tracker kept %d entries", left)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func (r *returnRig) giveBack(code uint16, headers amqp.Table) {
	r.returns <- amqp.Return{ReplyCode: code, ReplyText: "NO_ROUTE secret", Exchange: "orders", RoutingKey: "rk", Headers: headers}
}

func TestDeferredConfirmReturnThenAck(t *testing.T) {
	usePropagators(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t, WithConfirmTimeout(5*time.Second))
	base := helperGoroutines.Load()
	r := newReturnRig(t, i)

	for _, tc := range []struct {
		code uint16
		want string
	}{{312, "no-route"}, {313, "no-consumers"}, {999, "_OTHER"}} {
		conf := newFakeConfirmation()
		sent := r.publish(true, conf, amqp.Publishing{Headers: amqp.Table{"app": "kept"}})
		if sent.Headers["traceparent"] == nil {
			t.Fatal("no traceparent injected")
		}
		r.giveBack(tc.code, sent.Headers)
		conf.resolve(true)
		spans := p.waitSpans(t, 1)
		if got := errorTypeOf(spans[0]); got != tc.want || spans[0].Status.Code != codes.Error || spans[0].Status.Description != "" {
			t.Errorf("code %d: error.type = %q, status = %v %q", tc.code, got, spans[0].Status.Code, spans[0].Status.Description)
		}
		p.exp.Reset()
	}
	// A return before a nack (the Python order): the return's code wins.
	conf := newFakeConfirmation()
	sent := r.publish(true, conf, amqp.Publishing{})
	r.giveBack(312, sent.Headers)
	conf.resolve(false)
	if got := errorTypeOf(p.waitSpans(t, 1)[0]); got != "no-route" {
		t.Errorf("return then nack = %q", got)
	}
	p.exp.Reset()

	r.waitEmpty()
	close(r.closes)
	goroutinesSettle(t, base)
}

// A close beats a return: a mandatory publish whose message came back, then a
// channel close before its confirm, ends with the close reason (as a nack
// after a close), whichever the owner reads first.
func TestDeferredConfirmCloseBeatsReturn(t *testing.T) {
	usePropagators(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	base := helperGoroutines.Load()
	r := newReturnRig(t, i)
	conf := newFakeConfirmation()
	sent := r.publish(true, conf, amqp.Publishing{})
	r.giveBack(312, sent.Headers)
	r.closes <- &amqp.Error{Code: amqp.ConnectionForced}
	conf.resolve(false)
	spans := p.waitSpans(t, 1)
	if got := errorTypeOf(spans[0]); got != "connection-forced" {
		t.Errorf("error.type = %q, want the close reason", got)
	}
	r.waitEmpty()
	close(r.closes)
	goroutinesSettle(t, base)
}

// The ordering of amqp091: the return is in the listener when the ack
// resolves the confirmation, while the owner goroutine is busy. The watcher
// waits for the owner, which reads the return first.
func TestDeferredConfirmReturnBusyOwner(t *testing.T) {
	usePropagators(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	base := helperGoroutines.Load()
	release := make(chan struct{})
	hook := func() { <-release }
	ownerHook.Store(&hook)
	t.Cleanup(func() { ownerHook.Store(nil) })
	r := newReturnRig(t, i)
	conf := newFakeConfirmation()
	sent := r.publish(true, conf, amqp.Publishing{}) // the owner starts and blocks in the hook
	r.giveBack(312, sent.Headers)
	conf.resolve(true)
	time.Sleep(50 * time.Millisecond) // the watcher is waiting for the busy owner
	close(release)
	spans := p.waitSpans(t, 1)
	if got := errorTypeOf(spans[0]); got != "no-route" {
		t.Errorf("error.type = %q, want no-route", got)
	}
	close(r.closes)
	goroutinesSettle(t, base)
}

// What a return does not change: no traceparent, another span's id, a
// non-mandatory publish, a channel not in confirm mode.
func TestDeferredConfirmReturnUnmatched(t *testing.T) {
	usePropagators(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	base := helperGoroutines.Load()
	r := newReturnRig(t, i)

	// No header: the confirm's result.
	conf := newFakeConfirmation()
	_ = r.publish(true, conf, amqp.Publishing{})
	r.giveBack(312, nil)
	r.giveBack(312, amqp.Table{"app": "x"})
	r.giveBack(312, amqp.Table{"traceparent": "00-zz-zz-01"})
	conf.resolve(true)
	if s := p.waitSpans(t, 1)[0]; errorTypeOf(s) != "" || s.Status.Code != codes.Unset {
		t.Errorf("no header: %q %v", errorTypeOf(s), s.Status.Code)
	}
	p.exp.Reset()

	// Non-mandatory: never matched, even with its own header.
	conf = newFakeConfirmation()
	sent := r.publish(false, conf, amqp.Publishing{})
	r.giveBack(312, sent.Headers)
	conf.resolve(true)
	if s := p.waitSpans(t, 1)[0]; errorTypeOf(s) != "" || s.Status.Code != codes.Unset {
		t.Errorf("non-mandatory: %q %v", errorTypeOf(s), s.Status.Code)
	}
	p.exp.Reset()

	// Another span's return (same span id, another trace id) is ignored.
	conf = newFakeConfirmation()
	sent = r.publish(true, conf, amqp.Publishing{})
	tp := sent.Headers["traceparent"].(string)
	r.giveBack(312, amqp.Table{"traceparent": "00-" + "0123456789abcdef0123456789abcdef" + tp[35:]})
	conf.resolve(true)
	if s := p.waitSpans(t, 1)[0]; errorTypeOf(s) != "" {
		t.Errorf("another trace: %q", errorTypeOf(s))
	}
	p.exp.Reset()

	// Not in confirm mode: the span ends at return; a later return is ignored.
	sent = r.publish(true, nil, amqp.Publishing{})
	if s := p.waitSpans(t, 1)[0]; errorTypeOf(s) != "" || s.Status.Code != codes.Unset {
		t.Errorf("not confirming: %q %v", errorTypeOf(s), s.Status.Code)
	}
	r.giveBack(312, sent.Headers)
	p.exp.Reset()

	// A late return after the ack: the span ended already, nothing is kept.
	conf = newFakeConfirmation()
	sent = r.publish(true, conf, amqp.Publishing{})
	conf.resolve(true)
	p.waitSpans(t, 1)
	r.giveBack(312, sent.Headers)
	r.waitEmpty()
	if len(p.spans()) != 1 {
		t.Errorf("spans = %d", len(p.spans()))
	}
	close(r.closes)
	goroutinesSettle(t, base)
}

// The library closes the return listener with the close listener; a return
// listener closed alone is no longer read and the tracker keeps working.
func TestDeferredConfirmReturnListenerClosed(t *testing.T) {
	usePropagators(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	base := helperGoroutines.Load()
	r := newReturnRig(t, i)
	_ = r.publish(true, newFakeConfirmation(), amqp.Publishing{})
	close(r.returns)
	conf := newFakeConfirmation()
	_ = r.publish(true, conf, amqp.Publishing{})
	conf.resolve(false)
	spans := p.waitSpans(t, 1)
	if got := errorTypeOf(spans[0]); got != "broker-nack" {
		t.Errorf("after the return listener closed = %q", got)
	}
	// A channel close ends the remaining span and stops the tracker.
	close(r.closes)
	if got := errorTypeOf(p.waitSpans(t, 2)[1]); got != "channel-error" {
		t.Errorf("close = %q", got)
	}
	goroutinesSettle(t, base)
	if returnErrorType(312) != "no-route" || returnErrorType(0) != errorTypeOther {
		t.Error("returnErrorType")
	}
	if returnedSpanContext(nil).IsValid() {
		t.Error("returnedSpanContext(nil)")
	}
}

// On the wire: a mandatory publish with confirms to an exchange with no
// binding is returned (312) and then acked; the span ends ERROR no-route. The
// same publish to a bound queue, and a non-mandatory one, stay Unset; an
// application NotifyReturn listener still receives the return.
func TestReturnAgainstBroker(t *testing.T) {
	uri := brokerURI(t)
	usePropagators(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	admin := adminChannel(t, uri)
	exchange := "otelrabbitmq.test.unbound"
	_ = admin.ExchangeDelete(exchange, false, false)
	if err := admin.ExchangeDeclare(exchange, "direct", false, true, false, false, nil); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = admin.ExchangeDelete(exchange, false, false) })
	bound := testQueue(t, admin, "returns", nil)
	base := helperGoroutines.Load()
	conn, rmq, err := Dial(uri, WithTracerProvider(p.tp), WithMeterProvider(p.mp))
	if err != nil {
		t.Fatal(err)
	}
	ch, err := conn.Channel()
	if err != nil {
		t.Fatal(err)
	}
	if err := ch.Confirm(false); err != nil {
		t.Fatal(err)
	}
	appReturns := ch.NotifyReturn(make(chan amqp.Return, 4))
	publish := func(ex, key string, mandatory bool) {
		t.Helper()
		dc, err := rmq.PublishWithDeferredConfirm(context.Background(), ch, ex, key, mandatory, false, amqp.Publishing{Body: []byte("x")})
		if err != nil {
			t.Fatal(err)
		}
		if !dc.Wait() {
			t.Fatalf("publish to %q/%q not acked", ex, key)
		}
	}
	publish(exchange, "nowhere", true)
	publish("", bound, true)
	publish(exchange, "nowhere", false)
	byDest := map[string][]tracetest.SpanStub{}
	for _, s := range p.waitSpans(t, 3) {
		// By template: the destination name of a named exchange is
		// "{exchange}:{routing key}" (MQ5), the template is the exchange.
		d := attrsOf(s.Attributes)["messaging.destination.template"].(string)
		byDest[d] = append(byDest[d], s)
	}
	unbound := byDest[exchange]
	if len(unbound) != 2 || len(byDest[bound]) != 1 {
		t.Fatalf("spans by destination = %v", byDest)
	}
	var errs []string
	for _, s := range unbound {
		errs = append(errs, errorTypeOf(s))
	}
	sort.Strings(errs)
	if fmt.Sprint(errs) != "[ no-route]" {
		t.Errorf("unbound exchange error types = %q", errs)
	}
	for _, s := range unbound {
		if errorTypeOf(s) == "no-route" && (s.Status.Code != codes.Error || s.Status.Description != "") {
			t.Errorf("returned span status = %v %q", s.Status.Code, s.Status.Description)
		}
	}
	if s := byDest[bound][0]; errorTypeOf(s) != "" || s.Status.Code != codes.Unset {
		t.Errorf("bound queue: %q %v", errorTypeOf(s), s.Status.Code)
	}
	select {
	case ret := <-appReturns:
		if ret.ReplyCode != 312 {
			t.Errorf("application return code = %d", ret.ReplyCode)
		}
	case <-time.After(5 * time.Second):
		t.Error("the application's NotifyReturn listener got nothing")
	}
	_ = conn.Close()
	goroutinesSettle(t, base)
}
