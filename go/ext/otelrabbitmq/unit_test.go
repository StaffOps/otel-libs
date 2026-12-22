package otelrabbitmq

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

// MQ3, MQ-D4: v1.45 keys only, compared with the v1.45.0 registry names.
func TestKeysAreSemconv145(t *testing.T) {
	want := map[attribute.Key]string{
		keySystemName: "messaging.system.name", keyOperationName: "messaging.operation.name",
		keyOperationType: "messaging.operation.type", keyDestinationName: "messaging.destination.name",
		keyDestinationTmpl: "messaging.destination.template", keyDestinationAnon: "messaging.destination.anonymous",
		keyDestinationTemp: "messaging.destination.temporary", keyMessageID: "messaging.message.id",
		keyConversationID: "messaging.message.conversation_id", keyRoutingKey: "rabbitmq.destination.routing_key",
		keyDeliveryTag: "rabbitmq.message.delivery_tag", keyErrorType: "error.type",
		keyServerAddress: "server.address", keyServerPort: "server.port",
	}
	for k, v := range want {
		if string(k) != v {
			t.Errorf("key %q, want %q", k, v)
		}
		for _, legacy := range []string{"messaging.system", "messaging.rabbitmq.", "messaging.url", "net.peer.", "messaging.operation"} {
			if string(k) == legacy || (strings.HasSuffix(legacy, ".") && strings.HasPrefix(string(k), legacy)) {
				t.Errorf("legacy key %q", k)
			}
		}
	}
	if ScopeName != "StaffOps.OtelHelper.RabbitMQ" || schemaURL != "https://opentelemetry.io/schemas/1.45.0" {
		t.Errorf("scope %q schema %q", ScopeName, schemaURL)
	}
}

func TestDestinations(t *testing.T) {
	for _, c := range []struct{ ex, key, want string }{
		{"orders", "created", "orders:created"}, {"orders", "", "orders"}, {"", "q", "q"}, {"", "", "amq.default"},
	} {
		if got := sendDestination(c.ex, c.key); got != c.want {
			t.Errorf("sendDestination(%q, %q) = %q, want %q", c.ex, c.key, got, c.want)
		}
	}
	for _, c := range []struct{ ex, key, part, want string }{
		{"ex", "rk", "q", "ex:rk:q"},
		{"", "q", "q", "q"},
		{"ex", "rk", "", "ex:rk"},
		{"ex", "", "", "ex"},
		{"", "", "", ""},
		// MX14 review H1: an RPC reply (default exchange, routing key = the
		// anonymous or temporary queue) keeps the routing key, the queue part
		// being dropped (SC45/rabbitmq.md:324).
		{"", "amq.gen-1", "", "amq.gen-1"},
		{"", "tmp", "", "tmp"},
		{"ex", "amq.gen-1", "", "ex:amq.gen-1"},
	} {
		if got := processDestination(c.ex, c.key, c.part); got != c.want {
			t.Errorf("processDestination(%q, %q, %q) = %q, want %q", c.ex, c.key, c.part, got, c.want)
		}
	}
	// Owner ruling 2026-12-14 (MX14): the default exchange's template is the
	// routing key, except amq.gen-, amq.rabbitmq.reply-to and an empty key.
	for _, c := range []struct{ ex, key, want string }{
		{"orders", "created", "orders"}, {"orders", "", "orders"}, {"orders", "amq.gen-1", "orders"},
		{"", "work", "work"}, {"", "", "amq.default"}, {"", "amq.gen-JzTY20BRgKO", "amq.default"},
		{"", "amq.rabbitmq.reply-to", "amq.default"}, {"", "amq.rabbitmq.reply-to.g1h2AA==.xyz", "amq.default"},
		{"", "amq.genx", "amq.genx"},
	} {
		if got := sendTemplate(c.ex, c.key); got != c.want {
			t.Errorf("sendTemplate(%q, %q) = %q, want %q", c.ex, c.key, got, c.want)
		}
	}
	if !isServerNamed("amq.gen-abc") || isServerNamed("orders") {
		t.Error("isServerNamed")
	}
	for _, c := range []struct{ tmpl, ex, want string }{{"t", "ex", "t"}, {"", "ex", "ex"}, {"", "", "amq.default"}} {
		if got := metricDestination(c.tmpl, c.ex); len(got) != 1 || got[0].Key != keyDestinationTmpl || got[0].Value.AsString() != c.want {
			t.Errorf("metricDestination(%q, %q) = %v", c.tmpl, c.ex, got)
		}
	}
}

func TestOptionsValidation(t *testing.T) {
	for name, opts := range map[string][]Option{
		"timeout zero":   {WithConfirmTimeout(0)},
		"empty host":     {WithServerAddress("", 5672)},
		"url host":       {WithServerAddress("user:pass@host", 5672)},
		"port too large": {WithServerAddress("host", 70000)},
		"negative port":  {WithServerAddress("host", -1)},
	} {
		if _, err := New(opts...); err == nil {
			t.Errorf("%s: New did not fail", name)
		}
	}
	i, err := New(nil, WithTracerProvider(nil), WithMeterProvider(nil), WithServerAddress("rabbit.example.com", 0), WithLinkOnly())
	if err != nil {
		t.Fatal(err)
	}
	if i.host != "rabbit.example.com" || i.port != 0 || !i.linkOnly || i.confirmTimeout != DefaultConfirmTimeout {
		t.Errorf("instrumentation = %+v", i)
	}
	if got := attrsOf(i.serverAttributes()); len(got) != 1 || got["server.address"] != "rabbit.example.com" {
		t.Errorf("server attributes = %v", got)
	}
	cc := newCallConfig(false, []CallOption{nil, WithDestinationTemplate("t"), WithQueue("q"), LinkOnly(),
		WithLinks(trace.Link{}, trace.Link{SpanContext: remoteParent(t, "0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331")})})
	if cc.err != nil || cc.template != "t" || cc.queue != "q" || !cc.hasQueue || !cc.linkOnly || len(cc.links) != 1 {
		t.Errorf("call config = %+v", cc)
	}
}

// MX14 review L5 (R8): an empty template fails fast in every call that takes
// it; nothing is published, consumed or processed, no span is started.
func TestEmptyTemplateFailsFast(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	if cc := newCallConfig(false, []CallOption{WithDestinationTemplate("")}); !errors.Is(cc.err, errEmptyTemplate) {
		t.Errorf("call config err = %v", cc.err)
	}
	// A later valid template does not clear the error.
	if cc := newCallConfig(false, []CallOption{WithDestinationTemplate(""), WithDestinationTemplate("t")}); !errors.Is(cc.err, errEmptyTemplate) {
		t.Errorf("call config err = %v, want it kept", cc.err)
	}
	ch := &amqp.Channel{} // never used: the option is checked first
	bad := WithDestinationTemplate("")
	if err := i.Publish(context.Background(), ch, "ex", "rk", false, false, amqp.Publishing{}, bad); !errors.Is(err, errEmptyTemplate) {
		t.Errorf("Publish err = %v", err)
	}
	if dc, err := i.PublishWithDeferredConfirm(context.Background(), ch, "ex", "rk", false, false, amqp.Publishing{}, bad); dc != nil || !errors.Is(err, errEmptyTemplate) {
		t.Errorf("PublishWithDeferredConfirm = %v, %v", dc, err)
	}
	if out, err := Consume(ch, "q", "", false, false, false, false, nil, bad); out != nil || !errors.Is(err, errEmptyTemplate) {
		t.Errorf("Consume = %v, %v", out, err)
	}
	called := false
	err := i.Process(context.Background(), amqp.Delivery{}, func(context.Context) error { called = true; return nil }, bad)
	if !errors.Is(err, errEmptyTemplate) || called {
		t.Errorf("Process err = %v, handler called = %v", err, called)
	}
	if n := len(p.spans()); n != 0 {
		t.Errorf("spans = %d, want 0", n)
	}
}

// MQ-D6, MQ18: Dial takes host and port from the URL, never its userinfo or
// vhost; invalid options fail before the connection is made.
func TestDialAddressAndErrors(t *testing.T) {
	called := false
	conn := func() (*amqp.Connection, error) { called = true; return nil, errors.New("refused") }
	if _, _, err := dial("amqp://u:secret@rabbit.example.com:5673/vh", []Option{WithConfirmTimeout(-1)}, conn); err == nil || called {
		t.Errorf("err = %v, connected = %v; want an option error before connecting", err, called)
	}
	if _, _, err := dial("http://x", nil, conn); err == nil {
		t.Error("a non-AMQP URL was accepted")
	}
	if _, _, err := dial("amqp://u:secret@rabbit.example.com:5673/vh", nil, conn); err == nil || !called {
		t.Errorf("err = %v; want the connection error", err)
	}
	var got *Instrumentation
	_, got, err := dial("amqp://u:secret@rabbit.example.com:5673/vh", nil, func() (*amqp.Connection, error) { return nil, nil })
	if err != nil || got.host != "rabbit.example.com" || got.port != 5673 {
		t.Fatalf("instrumentation = %+v, %v", got, err)
	}
	_, got, _ = dial("amqp://u:secret@rabbit.example.com:5673/vh", []Option{WithServerAddress("configured.example.com", 1)},
		func() (*amqp.Connection, error) { return nil, nil })
	if got.host != "configured.example.com" || got.port != 1 {
		t.Errorf("WithServerAddress does not win: %+v", got)
	}
	// The exported wrappers reach the same path (a closed port: a dial error).
	if _, _, err := Dial("amqp://127.0.0.1:1/"); err == nil {
		t.Error("Dial to a closed port succeeded")
	}
	if _, _, err := DialConfig("amqp://127.0.0.1:1/", amqp.Config{Dial: amqp.DefaultDial(time.Second)}); err == nil {
		t.Error("DialConfig to a closed port succeeded")
	}
}

func TestNilArguments(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	ctx := context.Background()
	if err := i.Publish(ctx, nil, "", "q", false, false, amqp.Publishing{}); !errors.Is(err, errNilChannel) {
		t.Errorf("Publish: %v", err)
	}
	if _, err := i.PublishWithDeferredConfirm(ctx, nil, "", "q", false, false, amqp.Publishing{}); !errors.Is(err, errNilChannel) {
		t.Errorf("PublishWithDeferredConfirm: %v", err)
	}
	if _, err := Consume(nil, "q", "", false, false, false, false, nil); !errors.Is(err, errNilChannel) {
		t.Errorf("Consume: %v", err)
	}
	if err := i.Process(ctx, amqp.Delivery{}, nil); !errors.Is(err, errNilHandler) {
		t.Errorf("Process: %v", err)
	}
	if _, err := i.RegisterQueueDepth(nil, []string{"q"}); err == nil {
		t.Error("RegisterQueueDepth(nil) succeeded")
	}
	if len(p.spans()) != 0 {
		t.Error("a nil argument made a span")
	}
}

// MQ2, MQ5, MQ6, MQ10: the send span, the injected headers and the points.
func TestPublishSpanHeadersAndMetrics(t *testing.T) {
	usePropagators(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t, WithServerAddress("rabbit.example.com", 5672))
	bag, _ := baggage.Parse("parity=1")
	ctx, parent := p.tp.Tracer("app").Start(baggage.ContextWithBaggage(context.Background(), bag), "parent")
	headers := amqp.Table{"x-app": "1", "traceparent": "00-11111111111111111111111111111111-2222222222222222-01", "tracestate": "stale=1"}
	var sent amqp.Publishing
	err := i.publish(ctx, "orders", "created", amqp.Publishing{Headers: headers, MessageId: "m1", CorrelationId: "c1", Body: []byte("secret body")}, nil,
		func(_ context.Context, m amqp.Publishing) error { sent = m; return nil })
	parent.End()
	if err != nil {
		t.Fatal(err)
	}
	if headers["traceparent"] != "00-11111111111111111111111111111111-2222222222222222-01" || len(headers) != 3 {
		t.Errorf("the caller's table was changed: %v", headers)
	}
	var keys []string
	for k := range sent.Headers {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	if fmt.Sprint(keys) != "[baggage traceparent x-app]" || sent.Headers["baggage"] != "parity=1" {
		t.Errorf("sent headers = %v", sent.Headers)
	}
	spans := p.spans()
	if len(spans) != 1 {
		t.Fatalf("spans = %d", len(spans))
	}
	s := spans[0]
	if s.Name != "publish orders" || s.SpanKind != trace.SpanKindProducer || s.Parent.SpanID() != parent.SpanContext().SpanID() ||
		s.Status.Code != codes.Unset || len(s.Links) != 0 || len(s.Events) != 0 {
		t.Errorf("span = %+v", s)
	}
	if want := "00-" + s.SpanContext.TraceID().String() + "-" + s.SpanContext.SpanID().String() + "-01"; sent.Headers["traceparent"] != want {
		t.Errorf("traceparent = %v, want %s", sent.Headers["traceparent"], want)
	}
	a := attrsOf(s.Attributes)
	for k, v := range map[string]any{
		"messaging.system.name": "rabbitmq", "messaging.operation.name": "publish", "messaging.operation.type": "send",
		"messaging.destination.name": "orders:created", "messaging.destination.template": "orders",
		"rabbitmq.destination.routing_key": "created", "messaging.message.id": "m1",
		"messaging.message.conversation_id": "c1", "server.address": "rabbit.example.com", "server.port": int64(5672),
	} {
		if a[k] != v {
			t.Errorf("%s = %v, want %v", k, a[k], v)
		}
	}
	if s.InstrumentationScope.Version != Version || s.InstrumentationScope.SchemaURL != schemaURL {
		t.Errorf("scope = %+v", s.InstrumentationScope)
	}
	m := p.metrics(t)
	h := m[metricOperationDuration].Data.(metricdata.Histogram[float64])
	if len(h.DataPoints) != 1 || h.DataPoints[0].Count != 1 || m[metricOperationDuration].Unit != "s" {
		t.Fatalf("duration = %+v", m[metricOperationDuration])
	}
	da := setAttrs(h.DataPoints[0].Attributes)
	if da["messaging.destination.template"] != "orders" || da["messaging.operation.type"] != "send" ||
		da["messaging.destination.name"] != nil || da["rabbitmq.destination.routing_key"] != nil || da["messaging.message.id"] != nil {
		t.Errorf("duration attributes = %v", da)
	}
	sid := s.SpanContext.SpanID()
	if ex := h.DataPoints[0].Exemplars; len(ex) == 0 || string(ex[0].SpanID) != string(sid[:]) {
		t.Errorf("exemplar = %v, want the send span", ex)
	}
	c := m[metricSentMessages].Data.(metricdata.Sum[int64])
	if len(c.DataPoints) != 1 || c.DataPoints[0].Value != 1 || m[metricSentMessages].Unit != "{message}" {
		t.Errorf("sent = %+v", m[metricSentMessages])
	}
	if ca := setAttrs(c.DataPoints[0].Attributes); ca["messaging.operation.type"] != nil || ca["messaging.destination.template"] != "orders" {
		t.Errorf("sent attributes = %v", ca)
	}
}

// The default exchange, a template, nil headers kept nil with propagators none.
func TestPublishDefaultExchangeTemplateAndNoPropagator(t *testing.T) {
	prev := otel.GetTextMapPropagator()
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator())
	t.Cleanup(func() { otel.SetTextMapPropagator(prev) })
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	var sent amqp.Publishing
	do := func(_ context.Context, m amqp.Publishing) error { sent = m; return nil }
	if err := i.publish(context.Background(), "", "work", amqp.Publishing{}, nil, do); err != nil {
		t.Fatal(err)
	}
	if sent.Headers != nil {
		t.Errorf("headers = %v, want nil", sent.Headers)
	}
	if err := i.publish(context.Background(), "ex", "", amqp.Publishing{}, []CallOption{WithDestinationTemplate("tmpl")}, do); err != nil {
		t.Fatal(err)
	}
	// Owner ruling 2026-12-14 (MX14): the default exchange's template is the
	// routing key (the queue), except amq.gen-, amq.rabbitmq.reply-to and an
	// empty key; an application template still wins.
	for _, key := range []string{"amq.gen-x", "amq.rabbitmq.reply-to", ""} {
		if err := i.publish(context.Background(), "", key, amqp.Publishing{}, nil, do); err != nil {
			t.Fatal(err)
		}
	}
	if err := i.publish(context.Background(), "", "work", amqp.Publishing{}, []CallOption{WithDestinationTemplate("app")}, do); err != nil {
		t.Fatal(err)
	}
	spans := p.spans()
	want := []string{"publish work", "publish tmpl", "publish amq.default", "publish amq.default", "publish amq.default", "publish app"}
	if len(spans) != len(want) {
		t.Fatalf("spans = %v", spans)
	}
	for n, s := range spans {
		if s.Name != want[n] {
			t.Errorf("span %d name = %q, want %q", n, s.Name, want[n])
		}
		if a := attrsOf(s.Attributes); a["messaging.destination.template"] != strings.TrimPrefix(want[n], "publish ") {
			t.Errorf("span %d template = %v", n, a["messaging.destination.template"])
		}
	}
	a0, a1 := attrsOf(spans[0].Attributes), attrsOf(spans[1].Attributes)
	if a0["messaging.destination.name"] != "work" || a0["server.address"] != nil {
		t.Errorf("default exchange attributes = %v", a0)
	}
	if a1["messaging.destination.name"] != "ex" || a1["rabbitmq.destination.routing_key"] != nil {
		t.Errorf("template attributes = %v", a1)
	}
	if a := attrsOf(spans[2].Attributes); a["messaging.destination.name"] != "amq.gen-x" {
		t.Errorf("amq.gen- attributes = %v", a)
	}
	if a := attrsOf(spans[4].Attributes); a["messaging.destination.name"] != "amq.default" {
		t.Errorf("empty key attributes = %v", a)
	}
	got := map[any]int{}
	for _, name := range []string{metricOperationDuration, metricSentMessages} {
		switch data := p.metrics(t)[name].Data.(type) {
		case metricdata.Sum[int64]:
			for _, dp := range data.DataPoints {
				got[setAttrs(dp.Attributes)["messaging.destination.template"]] += int(dp.Value)
			}
		case metricdata.Histogram[float64]:
			for _, dp := range data.DataPoints {
				got[setAttrs(dp.Attributes)["messaging.destination.template"]] += int(dp.Count)
			}
		}
	}
	if got["work"] != 2 || got["amq.default"] != 6 || got["tmpl"] != 2 || got["app"] != 2 {
		t.Errorf("metric templates = %v", got)
	}
}

// MQ11: failures, cancellation, a panic in the client.
func TestPublishFailures(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	recs := captureRecords(t)
	ctx := context.Background()
	for _, err := range []error{
		&amqp.Error{Code: amqp.NotFound, Reason: "NOT_FOUND - no exchange 'secret'"},
		fmt.Errorf("channel shutdown error: %w", &amqp.Error{Code: amqp.ConnectionForced}),
		&amqp.Error{Code: 999},
		errors.New("plain"),
		context.Canceled,
		context.DeadlineExceeded,
	} {
		e := err
		_ = i.publish(ctx, "ex", "rk", amqp.Publishing{}, nil, func(context.Context, amqp.Publishing) error { return e })
	}
	func() {
		defer func() {
			if r := recover(); r != "boom" {
				t.Errorf("recovered %v", r)
			}
		}()
		_ = i.publish(ctx, "ex", "rk", amqp.Publishing{}, nil, func(context.Context, amqp.Publishing) error { panic("boom") })
	}()
	spans := p.spans()
	want := []string{"not-found", "connection-forced", "*amqp091.Error", "*errors.errorString", "", "context.deadlineExceededError", "string"}
	if len(spans) != len(want) {
		t.Fatalf("spans = %d", len(spans))
	}
	for n, s := range spans {
		got, _ := attrsOf(s.Attributes)["error.type"].(string)
		if got != want[n] {
			t.Errorf("span %d error.type = %q, want %q", n, got, want[n])
		}
		if (want[n] == "") != (s.Status.Code == codes.Unset) || s.Status.Description != "" || len(s.Events) != 0 {
			t.Errorf("span %d status = %+v events = %v", n, s.Status, s.Events)
		}
	}
	if len(*recs) != 0 {
		t.Errorf("a send failure wrote %d records (MQ12: none)", len(*recs))
	}
	m := p.metrics(t)
	sent := m[metricSentMessages].Data.(metricdata.Sum[int64])
	total := int64(0)
	for _, dp := range sent.DataPoints {
		total += dp.Value
	}
	if total != int64(len(want)) {
		t.Errorf("sent.messages = %d, want %d (failures counted)", total, len(want))
	}
}

func TestPublishGoexitEndsSpan(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	done := make(chan struct{})
	go func() {
		defer close(done)
		_ = i.publish(context.Background(), "ex", "", amqp.Publishing{}, nil, func(context.Context, amqp.Publishing) error {
			runtimeGoexit()
			return nil
		})
	}()
	<-done
	if s := p.spans(); len(s) != 1 || s[0].Status.Code != codes.Unset {
		t.Errorf("spans = %v", s)
	}
}

// MQ8, MQ-D9: outbox, valid and invalid maps, diagnostics.
func TestOutbox(t *testing.T) {
	usePropagators(t)
	resetOutboxReasons(t)
	diag := captureDiag(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	tr := p.tp.Tracer("app")

	// StoreContext round trip.
	bag, _ := baggage.Parse("k=v")
	bctx, biz := tr.Start(baggage.ContextWithBaggage(context.Background(), bag), "business")
	stored := StoreContext(bctx)
	biz.End()
	if stored["traceparent"] == "" || stored["baggage"] != "k=v" {
		t.Fatalf("stored = %v", stored)
	}

	relayCtx, relay := tr.Start(context.Background(), "relay")
	var sent []amqp.Publishing
	do := func(_ context.Context, m amqp.Publishing) error { sent = append(sent, m); return nil }
	_ = i.publish(WithOutbox(relayCtx, stored), "ex", "rk", amqp.Publishing{}, nil, do)
	_ = i.publish(WithOutbox(relayCtx, map[string]string{"baggage": "parity=stored"}), "ex", "rk", amqp.Publishing{}, nil, do)
	_ = i.publish(WithOutbox(relayCtx, map[string]string{"traceparent": "00-parity-not-a-traceparent-01"}), "ex", "rk", amqp.Publishing{}, nil, do)
	_ = WithOutbox(relayCtx, map[string]string{}) // a second missing one: counted, no line
	relay.End()
	spans := p.spans()
	if len(spans) != 3 {
		t.Fatalf("spans = %d", len(spans))
	}
	if spans[0].Parent.SpanID() != biz.SpanContext().SpanID() || len(spans[0].Links) != 1 ||
		spans[0].Links[0].SpanContext.SpanID() != relay.SpanContext().SpanID() {
		t.Errorf("valid outbox span: parent %v links %v", spans[0].Parent, spans[0].Links)
	}
	if sent[0].Headers["baggage"] != "k=v" || !strings.Contains(sent[0].Headers["traceparent"].(string), spans[0].SpanContext.SpanID().String()) {
		t.Errorf("valid outbox headers = %v", sent[0].Headers)
	}
	for _, n := range []int{1, 2} {
		if spans[n].Parent.SpanID() != relay.SpanContext().SpanID() || len(spans[n].Links) != 1 {
			t.Errorf("invalid outbox span %d: parent %v links %v", n, spans[n].Parent, spans[n].Links)
		}
	}
	if sent[1].Headers["baggage"] != "parity=stored" {
		t.Errorf("the stored baggage was not injected: %v", sent[1].Headers)
	}
	text := diag.String()
	if countLines(text, "missing traceparent") != 1 || countLines(text, "malformed traceparent") != 1 ||
		strings.Contains(text, "parity=stored") || strings.Contains(text, "not-a-traceparent") {
		t.Errorf("diagnostics = %q", text)
	}
	// After the interval the next line carries the count since the last one.
	r := outboxReasons[reasonMissingTraceparent]
	r.mu.Lock()
	r.last = time.Now().Add(-2 * outboxDiagInterval)
	r.mu.Unlock()
	_ = WithOutbox(relayCtx, nil)
	if !strings.Contains(diag.String(), "count=2") {
		t.Errorf("no count=2 line: %q", diag.String())
	}
}

func resetOutboxReasons(t *testing.T) {
	t.Helper()
	for _, r := range outboxReasons {
		r.mu.Lock()
		r.last, r.pending = time.Time{}, 0
		r.mu.Unlock()
	}
}

func TestRateLimitedReasonClock(t *testing.T) {
	now := time.Unix(1000, 0)
	r := &rateLimitedReason{interval: time.Minute, now: func() time.Time { return now }}
	if n, due := r.occur(); !due || n != 1 {
		t.Errorf("first = %d %v", n, due)
	}
	if _, due := r.occur(); due {
		t.Error("second within the interval is due")
	}
	now = now.Add(2 * time.Minute)
	if n, due := r.occur(); !due || n != 2 {
		t.Errorf("after the interval = %d %v", n, due)
	}
}

// MQ9: send links from the context, invalid ones dropped, appended.
func TestSendLinks(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	l1 := trace.Link{SpanContext: remoteParent(t, "0af7651916cd43dd8448eb211c8031a0", "e000000000000001")}
	l2 := trace.Link{SpanContext: remoteParent(t, "0af7651916cd43dd8448eb211c8031a0", "e000000000000002")}
	ctx := WithSendLinks(WithSendLinks(context.Background(), l1, trace.Link{}), l2)
	_ = i.publish(ctx, "ex", "", amqp.Publishing{}, nil, func(context.Context, amqp.Publishing) error { return nil })
	s := p.spans()[0]
	if len(s.Links) != 2 || s.Links[0].SpanContext.SpanID() != l1.SpanContext.SpanID() || s.Links[1].SpanContext.SpanID() != l2.SpanContext.SpanID() {
		t.Errorf("links = %v", s.Links)
	}
}

// MQ7: parent and links, default and link-only; MQ6: baggage in the handler.
func TestProcessParentLinksAndBaggage(t *testing.T) {
	usePropagators(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t, WithServerAddress("rabbit.example.com", 5672))
	creation := remoteParent(t, "0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331")
	headers := amqp.Table{"traceparent": []byte("00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"), "baggage": "parity=1", "x-other": "secret"}
	acker := &fakeAcker{}
	d := wrappedDelivery(t, acker, "orders.billing", QueueFlags{}, amqp.Delivery{
		Headers: headers, Exchange: "orders", RoutingKey: "created", DeliveryTag: 7, MessageId: "m", CorrelationId: "c",
	})
	consumerCtx, consumer := p.tp.Tracer("app").Start(context.Background(), "consumer")
	extra := trace.Link{SpanContext: remoteParent(t, "0af7651916cd43dd8448eb211c8031a0", "e000000000000001")}
	var seen string
	err := i.Process(consumerCtx, d, func(ctx context.Context) error {
		seen = baggage.FromContext(ctx).Member("parity").Value()
		if !trace.SpanFromContext(ctx).SpanContext().IsValid() {
			t.Error("the handler has no span")
		}
		return nil
	}, WithLinks(extra, trace.Link{}))
	if err != nil {
		t.Fatal(err)
	}
	_ = i.Process(consumerCtx, d, func(context.Context) error { return nil }, LinkOnly())
	_ = i.Process(context.Background(), d, func(context.Context) error { return nil }, LinkOnly())
	consumer.End()
	if seen != "1" {
		t.Errorf("handler baggage = %q", seen)
	}
	spans := p.spans()
	if len(spans) != 3 {
		t.Fatalf("spans = %d", len(spans))
	}
	s := spans[0]
	if s.Name != "process orders.billing" || s.SpanKind != trace.SpanKindConsumer || s.Parent.SpanID() != creation.SpanID() ||
		len(s.Links) != 3 || s.Links[0].SpanContext.SpanID() != creation.SpanID() ||
		s.Links[1].SpanContext.SpanID() != consumer.SpanContext().SpanID() || s.Links[2].SpanContext.SpanID() != extra.SpanContext.SpanID() {
		t.Errorf("default span: parent %v links %v", s.Parent, s.Links)
	}
	a := attrsOf(s.Attributes)
	for k, v := range map[string]any{
		"messaging.operation.name": "process", "messaging.operation.type": "process",
		"messaging.destination.name": "orders:created:orders.billing", "messaging.destination.template": "orders.billing",
		"rabbitmq.destination.routing_key": "created", "rabbitmq.message.delivery_tag": int64(7),
		"messaging.message.id": "m", "messaging.message.conversation_id": "c", "server.port": int64(5672),
	} {
		if a[k] != v {
			t.Errorf("%s = %v, want %v", k, a[k], v)
		}
	}
	if _, ok := a["messaging.destination.anonymous"]; ok {
		t.Error("a named queue is anonymous")
	}
	if spans[1].Parent.SpanID() != consumer.SpanContext().SpanID() || len(spans[1].Links) != 1 {
		t.Errorf("link-only under a span: parent %v links %v", spans[1].Parent, spans[1].Links)
	}
	if spans[2].Parent.IsValid() || len(spans[2].Links) != 1 || spans[2].Links[0].SpanContext.SpanID() != creation.SpanID() {
		t.Errorf("link-only without a span: parent %v links %v", spans[2].Parent, spans[2].Links)
	}
	if strings.Contains(fmt.Sprint(a), "secret") {
		t.Error("a header value reached the span")
	}
	if headers["traceparent"] == nil || len(headers) != 3 {
		t.Error("the delivery's headers were changed")
	}
}

// MQ5, MQ-D6: anonymous and temporary queues, unknown queue, WithQueue, a
// delivery without creation context.
func TestProcessQueueForms(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	acker := &fakeAcker{}
	ok := func(context.Context) error { return nil }
	anon := wrappedDelivery(t, acker, "amq.gen-x", QueueFlags{}, amqp.Delivery{Exchange: "ex", RoutingKey: "rk", DeliveryTag: 1})
	temp := wrappedDelivery(t, acker, "tmp", QueueFlags{Temporary: true}, amqp.Delivery{Exchange: "ex", RoutingKey: "rk", DeliveryTag: 2})
	raw := amqp.Delivery{Acknowledger: acker, RoutingKey: "q", DeliveryTag: 3}
	// MX14 review H1: RPC replies on the default exchange to a server-named
	// queue, by name and as Consume(ch, "") records it (review L4).
	rpc := wrappedDelivery(t, acker, "amq.gen-r", QueueFlags{}, amqp.Delivery{RoutingKey: "amq.gen-r", DeliveryTag: 4})
	rpcEmpty := wrappedDelivery(t, acker, "", QueueFlags{Anonymous: true}, amqp.Delivery{RoutingKey: "amq.gen-s", DeliveryTag: 5})
	ctx, app := p.tp.Tracer("app").Start(context.Background(), "app")
	_ = i.Process(ctx, anon, ok)
	_ = i.Process(ctx, temp, ok)
	_ = i.Process(ctx, raw, ok)
	_ = i.Process(ctx, raw, ok, WithQueue("q"), WithDestinationTemplate("tmpl"))
	_ = i.Process(ctx, raw, ok, WithQueue("named"), WithQueueFlags(QueueFlags{Anonymous: true}))
	_ = i.Process(ctx, rpc, ok)
	_ = i.Process(ctx, rpcEmpty, ok)
	app.End()
	spans := p.spans()
	want := []struct {
		name, dest string
		tmpl       any
		anon, temp any
	}{
		{"process", "ex:rk", nil, true, nil},
		{"process", "ex:rk", nil, nil, true},
		{"process", "q", nil, nil, nil},
		{"process tmpl", "q", "tmpl", nil, nil},
		{"process", "q", nil, true, nil},
		{"process", "amq.gen-r", nil, true, nil},
		{"process", "amq.gen-s", nil, true, nil},
	}
	if len(spans) != len(want) {
		t.Fatalf("spans = %d, want %d", len(spans), len(want))
	}
	for n, w := range want {
		a := attrsOf(spans[n].Attributes)
		if spans[n].Name != w.name || a["messaging.destination.name"] != w.dest || a["messaging.destination.template"] != w.tmpl ||
			a["messaging.destination.anonymous"] != w.anon || a["messaging.destination.temporary"] != w.temp {
			t.Errorf("span %d = %s %v", n, spans[n].Name, a)
		}
		if spans[n].Parent.SpanID() != app.SpanContext().SpanID() || len(spans[n].Links) != 0 {
			t.Errorf("span %d without creation context: parent %v links %v", n, spans[n].Parent, spans[n].Links)
		}
	}
}

type typedFailure struct{}

func (typedFailure) Error() string     { return "parity handler failure" }
func (typedFailure) ErrorType() string { return "parity.handler_error" }

// MQ11, MQ12: failure, override, record, cancellation, panics, metrics.
func TestProcessFailures(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	recs := captureRecords(t)
	acker := &fakeAcker{}
	d := wrappedDelivery(t, acker, "q", QueueFlags{}, amqp.Delivery{Exchange: "ex", RoutingKey: "rk", DeliveryTag: 1})
	ctx := context.Background()
	if err := i.Process(ctx, d, func(context.Context) error { return typedFailure{} }); !errors.Is(err, typedFailure{}) {
		t.Errorf("Process returned %v", err)
	}
	_ = i.Process(ctx, d, func(context.Context) error { return fmt.Errorf("stop: %w", context.Canceled) })
	_ = i.Process(ctx, d, func(context.Context) error { return errors.Join(context.Canceled, errors.New("other")) })
	for _, v := range []any{"boom", errors.New("panic error")} {
		func() {
			defer func() {
				if r := recover(); r != v {
					t.Errorf("recovered %v, want %v", r, v)
				}
			}()
			_ = i.Process(ctx, d, func(context.Context) error { panic(v) })
		}()
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		_ = i.Process(ctx, d, func(context.Context) error { runtimeGoexit(); return nil })
	}()
	<-done
	spans := p.spans()
	want := []string{"parity.handler_error", "", "*errors.joinError", "string", "*errors.errorString", ""}
	if len(spans) != len(want) {
		t.Fatalf("spans = %d", len(spans))
	}
	for n, s := range spans {
		got, _ := attrsOf(s.Attributes)["error.type"].(string)
		if got != want[n] || (want[n] == "") != (s.Status.Code == codes.Unset) || s.Status.Description != "" || len(s.Events) != 0 {
			t.Errorf("span %d: error.type %q status %+v events %v", n, got, s.Status, s.Events)
		}
	}
	if len(*recs) != 4 {
		t.Fatalf("records = %d, want 4", len(*recs))
	}
	r := (*recs)[0]
	if r.scope != ScopeName+"@"+Version || r.err.Error() != "parity handler failure" ||
		trace.SpanContextFromContext(r.ctx).SpanID() != spans[0].SpanContext.SpanID() {
		t.Errorf("record = %+v", r)
	}
	for k, v := range map[string]any{"messaging.system.name": "rabbitmq", "messaging.destination.name": "ex:rk:q",
		"messaging.operation.name": "process", "error.type": "parity.handler_error"} {
		if r.attrs[k] != v {
			t.Errorf("record %s = %v, want %v", k, r.attrs[k], v)
		}
	}
	if (*recs)[2].err.Error() != "boom" {
		t.Errorf("panic record = %q", (*recs)[2].err.Error())
	}
	m := p.metrics(t)
	consumed := m[metricConsumedMessages].Data.(metricdata.Sum[int64])
	if len(consumed.DataPoints) != 1 || consumed.DataPoints[0].Value != int64(len(want)) {
		t.Errorf("consumed = %+v", consumed)
	}
	if ca := setAttrs(consumed.DataPoints[0].Attributes); ca["messaging.destination.template"] != "q" || ca["messaging.operation.name"] != "process" || ca["rabbitmq.message.delivery_tag"] != nil {
		t.Errorf("consumed attributes = %v", ca)
	}
	proc := m[metricProcessDuration].Data.(metricdata.Histogram[float64])
	types := map[any]uint64{}
	for _, dp := range proc.DataPoints {
		types[setAttrs(dp.Attributes)["error.type"]] += dp.Count
	}
	if types[nil] != 2 || types["parity.handler_error"] != 1 || types["string"] != 1 {
		t.Errorf("process.duration error types = %v", types)
	}
	if len(acker.calls) != 0 {
		t.Errorf("the helper settled: %v", acker.calls)
	}
}

// MQ-D17 "All": a Process call inside one for the same delivery adds no span.
func TestProcessNestedSameDelivery(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	acker := &fakeAcker{}
	d := wrappedDelivery(t, acker, "q", QueueFlags{}, amqp.Delivery{DeliveryTag: 1})
	other := wrappedDelivery(t, acker, "q", QueueFlags{}, amqp.Delivery{DeliveryTag: 2})
	_ = i.Process(context.Background(), d, func(ctx context.Context) error {
		_ = i.Process(ctx, d, func(context.Context) error { return nil })
		return i.Process(ctx, other, func(context.Context) error { return nil })
	})
	if n := len(p.spans()); n != 2 {
		t.Errorf("spans = %d, want 2 (one per delivery)", n)
	}
}

// MQ13, MQ-D12: settlement attributes, multiple, after the end, helpers.
func TestSettlement(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	acker := &fakeAcker{}
	src := make(chan amqp.Delivery, 3)
	for tag := uint64(1); tag <= 3; tag++ {
		src <- amqp.Delivery{Acknowledger: acker, DeliveryTag: tag}
	}
	out := wrapDeliveries(src, acker, "q", QueueFlags{})
	d1, d2, d3 := <-out, <-out, <-out
	ctx := context.Background()

	// d1 and d2 active together; d2 nacks with multiple=true: both marked.
	started, release := make(chan struct{}), make(chan struct{})
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		_ = i.Process(ctx, d1, func(context.Context) error { close(started); <-release; return nil })
	}()
	<-started
	_ = i.Process(ctx, d2, func(context.Context) error { return d2.Nack(true, true) })
	close(release)
	<-finished
	// d3 rejects then fails: attributes and ERROR; a nack after the end changes nothing.
	_ = i.Process(ctx, d3, func(context.Context) error { _ = d3.Reject(false); return typedFailure{} })
	_ = d3.Nack(false, true)
	_ = d1.Ack(false)
	close(src)
	for range out {
	}
	spans := p.spans()
	byTag := map[int64]map[string]any{}
	for _, s := range spans {
		a := attrsOf(s.Attributes)
		byTag[a["rabbitmq.message.delivery_tag"].(int64)] = a
	}
	for _, tag := range []int64{1, 2} {
		if byTag[tag]["otelhelper.messaging.settlement"] != "nack" || byTag[tag]["otelhelper.messaging.requeue"] != true || byTag[tag]["error.type"] != nil {
			t.Errorf("tag %d = %v", tag, byTag[tag])
		}
	}
	if byTag[3]["otelhelper.messaging.settlement"] != "reject" || byTag[3]["otelhelper.messaging.requeue"] != false || byTag[3]["error.type"] != "parity.handler_error" {
		t.Errorf("tag 3 = %v", byTag[3])
	}
	if fmt.Sprint(acker.calls) != "[nack 2 true true reject 3 false nack 3 false true ack 1 false]" {
		t.Errorf("channel calls = %v", acker.calls)
	}

	// A delivery that did not come through Consume: the Nack and Reject helpers.
	raw := amqp.Delivery{Acknowledger: acker, DeliveryTag: 9}
	_ = i.Process(ctx, raw, func(ctx context.Context) error { return Nack(ctx, raw, false, false) })
	_ = i.Process(ctx, raw, func(ctx context.Context) error { return Reject(ctx, raw, true) })
	_ = Nack(ctx, raw, false, false) // outside a span: the channel only
	spans = p.spans()
	if a := attrsOf(spans[len(spans)-2].Attributes); a["otelhelper.messaging.settlement"] != "nack" {
		t.Errorf("Nack helper: %v", a)
	}
	if a := attrsOf(spans[len(spans)-1].Attributes); a["otelhelper.messaging.settlement"] != "reject" || a["otelhelper.messaging.requeue"] != true {
		t.Errorf("Reject helper: %v", a)
	}
}

func TestAcknowledgerWithoutChannel(t *testing.T) {
	st := &settlements{active: map[uint64]*processState{}}
	a := &acknowledger{st: st}
	if a.Ack(1, false) == nil || a.Nack(1, false, false) == nil || a.Reject(1, false) == nil {
		t.Error("a nil channel did not fail")
	}
	// A delivery from another channel is forwarded unchanged.
	src := make(chan amqp.Delivery, 1)
	other := &fakeAcker{}
	src <- amqp.Delivery{Acknowledger: other}
	close(src)
	out := wrapDeliveries(src, &fakeAcker{}, "q", QueueFlags{})
	if d := <-out; d.Acknowledger != other {
		t.Error("another channel's delivery was wrapped")
	}
	for range out {
	}
	ps := &processState{ack: uncomparableAcker{}}
	if ps.sameDelivery(amqp.Delivery{Acknowledger: uncomparableAcker{}}) {
		t.Error("an uncomparable acknowledger compared equal")
	}
}

type uncomparableAcker struct{ _ []int }

func (uncomparableAcker) Ack(uint64, bool) error        { return nil }
func (uncomparableAcker) Nack(uint64, bool, bool) error { return nil }
func (uncomparableAcker) Reject(uint64, bool) error     { return nil }

// MQ-D24 "Go deferred confirms", with a fake channel: every outcome.
func TestDeferredConfirmOutcomes(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t, WithConfirmTimeout(time.Second))
	base := helperGoroutines.Load()
	ctx := context.Background()

	type fakeChannel struct{ name string }
	publishOn := func(key *fakeChannel, listener chan *amqp.Error, conf confirmation, err error) error {
		return i.publishConfirm(ctx, key, func(c chan *amqp.Error) chan *amqp.Error { return listener }, nil, false, "ex", "rk", amqp.Publishing{}, nil,
			func(context.Context, amqp.Publishing) (confirmation, error) { return conf, err })
	}
	errorTypes := func(n int) []string {
		spans := p.waitSpans(t, n)
		var out []string
		for _, s := range spans {
			v, _ := attrsOf(s.Attributes)["error.type"].(string)
			out = append(out, v)
		}
		return out
	}

	// Ack, nack, not confirming, publish error.
	l := make(chan *amqp.Error, 1)
	ack, nack := newFakeConfirmation(), newFakeConfirmation()
	ch := &fakeChannel{"a"}
	_ = publishOn(ch, l, ack, nil)
	_ = publishOn(ch, l, nack, nil)
	_ = publishOn(ch, l, nil, nil)
	_ = publishOn(ch, l, nil, &amqp.Error{Code: amqp.ChannelError})
	ack.resolve(true)
	nack.resolve(false)
	got := errorTypes(4)
	sort.Strings(got)
	if fmt.Sprint(got) != "[  broker-nack channel-error]" {
		t.Errorf("error types = %q", got)
	}
	close(l)
	goroutinesSettle(t, base)
	p.exp.Reset()

	// Without recovery: the close is notified, the listener closed, then the
	// pending confirms resolve not acked: the close reason, never broker-nack.
	l = make(chan *amqp.Error, 1)
	c1, c2 := newFakeConfirmation(), newFakeConfirmation()
	ch = &fakeChannel{"b"}
	_ = publishOn(ch, l, c1, nil)
	_ = publishOn(ch, l, c2, nil)
	l <- &amqp.Error{Code: amqp.ConnectionForced, Reason: "CONNECTION_FORCED - secret"}
	close(l)
	c1.resolve(false)
	c2.resolve(false)
	if got := errorTypes(2); fmt.Sprint(got) != "[connection-forced connection-forced]" {
		t.Errorf("closed without recovery = %q", got)
	}
	goroutinesSettle(t, base)
	p.exp.Reset()

	// With recovery: the close ends the spans at once, before the reopen
	// resolves them; a later nack of the next generation is broker-nack.
	l = make(chan *amqp.Error, 1)
	pending := newFakeConfirmation()
	ch = &fakeChannel{"c"}
	_ = publishOn(ch, l, pending, nil)
	l <- &amqp.Error{Code: amqp.FrameError}
	if got := errorTypes(1); got[0] != "frame-error" {
		t.Errorf("recovery close = %q", got)
	}
	pending.resolve(false) // the library's reset after the reopen: ignored
	later := newFakeConfirmation()
	_ = publishOn(ch, l, later, nil)
	later.resolve(false)
	if got := errorTypes(2); got[1] != "broker-nack" {
		t.Errorf("after recovery = %q", got)
	}
	if len(p.spans()) != 2 {
		t.Errorf("spans = %d", len(p.spans()))
	}
	// The application closes the channel: channel-error.
	appClosed := newFakeConfirmation()
	_ = publishOn(ch, l, appClosed, nil)
	close(l)
	appClosed.resolve(false)
	if got := errorTypes(3); got[2] != "channel-error" {
		t.Errorf("application close = %q", got)
	}
	goroutinesSettle(t, base)
	p.exp.Reset()

	// The confirm timeout.
	i2 := p.inst(t, WithConfirmTimeout(50*time.Millisecond))
	l = make(chan *amqp.Error, 1)
	_ = i2.publishConfirm(ctx, &fakeChannel{"d"}, func(c chan *amqp.Error) chan *amqp.Error { return l }, nil, false, "ex", "", amqp.Publishing{}, nil,
		func(context.Context, amqp.Publishing) (confirmation, error) { return newFakeConfirmation(), nil })
	if got := errorTypes(1); got[0] != "confirm-timeout" {
		t.Errorf("timeout = %q", got)
	}
	close(l)
	goroutinesSettle(t, base)
	p.exp.Reset()

	// Recovery given up without cleanup: the close ends the span, the watcher
	// leaves; only the tracker waits on the never-closed listener.
	l = make(chan *amqp.Error, 1)
	never := newFakeConfirmation()
	_ = publishOn(&fakeChannel{"e"}, l, never, nil)
	l <- &amqp.Error{Code: amqp.FrameError}
	if got := errorTypes(1); got[0] != "frame-error" {
		t.Errorf("given up = %q", got)
	}
	goroutinesSettle(t, base+1)
	close(l)
	goroutinesSettle(t, base)
}

// MQ-D24 rule 2: the channel closes while the owner goroutine is busy; the
// classification reads the waiting notification first.
func TestDeferredConfirmBusyOwner(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	base := helperGoroutines.Load()
	release := make(chan struct{})
	hook := func() { <-release }
	ownerHook.Store(&hook)
	t.Cleanup(func() { ownerHook.Store(nil) })
	l := make(chan *amqp.Error, 1)
	conf := newFakeConfirmation()
	key := &struct{ n int }{1}
	_ = i.publishConfirm(context.Background(), key, func(chan *amqp.Error) chan *amqp.Error { return l }, nil, false, "ex", "", amqp.Publishing{}, nil,
		func(context.Context, amqp.Publishing) (confirmation, error) { return conf, nil })
	// Recovery-style close (the listener stays open), then the not-acked resolve.
	l <- &amqp.Error{Code: amqp.ConnectionForced}
	conf.resolve(false)
	time.Sleep(50 * time.Millisecond) // the watcher is waiting for the busy owner
	close(release)
	spans := p.waitSpans(t, 1)
	if v := attrsOf(spans[0].Attributes)["error.type"]; v != "connection-forced" {
		t.Errorf("error.type = %v, want the close reason", v)
	}
	close(l)
	goroutinesSettle(t, base)
}

// The tracker answers after it stopped; a second tracker replaces a closed one.
func TestTrackerAfterStop(t *testing.T) {
	base := helperGoroutines.Load()
	key := &struct{ n int }{2}
	l := make(chan *amqp.Error, 1)
	tr := trackerFor(key, func(chan *amqp.Error) chan *amqp.Error { return l }, nil)
	if trackerFor(key, nil, nil) != tr {
		t.Error("a running tracker was replaced")
	}
	close(l)
	<-tr.done
	if got := tr.classify(&sendSpan{gen: tr.gen}, false); got != errorTypeChannelError {
		t.Errorf("classify after stop = %q", got)
	}
	goroutinesSettle(t, base)
	tr2 := trackerFor(key, nil, nil) // nil notify: a listener nobody writes
	if tr2 == tr {
		t.Error("a stopped tracker was reused")
	}
	s := &sendSpan{ended: make(chan struct{})}
	tr.add(s) // a closed tracker keeps no span
	if len(tr.open) != 0 {
		t.Error("a closed tracker kept a span")
	}
	tr2.listener <- nil // ignored
	close(tr2.listener)
	goroutinesSettle(t, base)
	if closeReason(&amqp.Error{Code: 1}) != errorTypeOther || closeReason(nil) != errorTypeOther {
		t.Error("closeReason of an unknown code")
	}
}

func TestErrorHelpers(t *testing.T) {
	// The core's rule (exclog.IsCancellation, MX14 review M2), then this
	// package's own walk without it.
	prevCancel := exclog.IsCancellation
	t.Cleanup(func() { exclog.IsCancellation = prevCancel })
	for _, rule := range []func(error) bool{prevCancel, nil} {
		exclog.IsCancellation = rule
		if !isCancellation(context.Canceled) || !isCancellation(fmt.Errorf("w: %w", context.Canceled)) ||
			!isCancellation(fmt.Errorf("wrapped: %w", context.Canceled)) || isCancellation(errors.Join(context.Canceled, errors.New("x"))) ||
			isCancellation(errors.New("x")) || isCancellation(context.DeadlineExceeded) {
			t.Errorf("isCancellation (core rule %v)", rule != nil)
		}
		var deep error = context.Canceled
		for n := 0; n < maxErrorWalk+5; n++ {
			deep = fmt.Errorf("w: %w", deep)
		}
		if isCancellation(deep) {
			t.Errorf("a chain over the budget counted as a cancellation (core rule %v)", rule != nil)
		}
	}
	exclog.IsCancellation = prevCancel
	if classify(nil) != outcomeSuccess || classify(context.Canceled) != outcomeCancelled || classify(errors.New("x")) != outcomeFailure {
		t.Error("classify")
	}
	if got := sendErrorType(&amqp.Error{Code: amqp.PreconditionFailed}); got != "precondition-failed" {
		t.Errorf("sendErrorType = %q", got)
	}
	prev := exclog.TypeOf
	exclog.TypeOf = func(error) string { panic("x") }
	if got := d15Type(errors.New("x")); got != errorTypeOther {
		t.Errorf("d15Type with a panicking hook = %q", got)
	}
	exclog.TypeOf = nil
	if got := d15Type(errors.New("x")); got != "*errors.errorString" {
		t.Errorf("d15Type without the core = %q", got)
	}
	exclog.TypeOf = prev
	if !strings.Contains((panicError{value: badStringer{}}).Error(), "PANIC") {
		t.Error("panicError with a panicking String")
	}
	if amqpErrorType(nil) != "" {
		t.Error("amqpErrorType(nil)")
	}
}

type badStringer struct{}

func (badStringer) String() string { panic("no") }

func TestWarnContainedOnce(t *testing.T) {
	warnOnce.Delete("unit-site") // per process: -count=2 must see the line again
	diag := captureDiag(t)
	warnContained("unit-site", errors.New("secret text"))
	warnContained("unit-site", errors.New("secret text"))
	if n := countLines(diag.String(), "unit-site"); n != 1 || strings.Contains(diag.String(), "secret text") {
		t.Errorf("lines = %d: %q", n, diag.String())
	}
}

func TestTableCarrier(t *testing.T) {
	c := tableCarrier{"a": "x", "b": []byte("y"), "c": 3}
	if c.Get("a") != "x" || c.Get("b") != "y" || c.Get("c") != "" || c.Get("missing") != "" {
		t.Error("Get")
	}
	c.Set("d", "z")
	keys := c.Keys()
	sort.Strings(keys)
	if fmt.Sprint(keys) != "[a b c d]" {
		t.Errorf("keys = %v", keys)
	}
	if injectHeaders(context.Background(), nil) != nil {
		t.Error("nil headers became a table")
	}
}

// Version is the core version this module requires (the release raises both
// with the tags), as in the other ext modules.
func TestVersionMatchesCoreRequirement(t *testing.T) {
	if !regexp.MustCompile(`^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$`).MatchString(Version) {
		t.Fatalf("Version %q is not a semantic version without a v", Version)
	}
	data, err := os.ReadFile(filepath.Clean("go.mod"))
	if err != nil {
		t.Fatal(err)
	}
	m := regexp.MustCompile(`(?m)^\s*github\.com/staffops/otel-libs/go v(\S+)`).FindSubmatch(data)
	if m == nil || string(m[1]) != Version {
		t.Errorf("Version = %q, go.mod requires core %q", Version, m)
	}
	if !strings.Contains(string(data), "github.com/rabbitmq/amqp091-go v1.") {
		t.Error("go.mod does not require amqp091-go v1")
	}
}

// MQ1: the core module requires no RabbitMQ client.
func TestCoreDoesNotRequireTheClient(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "go.mod"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(data), "amqp") {
		t.Error("the core go.mod requires an AMQP module")
	}
}

// MQ-D9 (MX5 correction): no outbox line when the propagator reads no
// traceparent (OTEL_PROPAGATORS=none).
func TestOutboxWithoutTraceContextPropagator(t *testing.T) {
	prev := otel.GetTextMapPropagator()
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(propagation.Baggage{}))
	t.Cleanup(func() { otel.SetTextMapPropagator(prev) })
	resetOutboxReasons(t)
	diag := captureDiag(t)
	_ = WithOutbox(context.Background(), map[string]string{"baggage": "a=b"})
	if diag.String() != "" {
		t.Errorf("diagnostics = %q", diag.String())
	}
	if readsTraceparent(nil) {
		t.Error("readsTraceparent(nil)")
	}
}

// A client panic during a deferred-confirm publish ends the span ERROR and
// goes on to the caller; the span leaves the tracker.
func TestDeferredConfirmPublishPanics(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	base := helperGoroutines.Load()
	l := make(chan *amqp.Error, 1)
	key := &struct{ n int }{3}
	func() {
		defer func() {
			if r := recover(); r != "client bug" {
				t.Errorf("recovered %v", r)
			}
		}()
		_ = i.publishConfirm(context.Background(), key, func(chan *amqp.Error) chan *amqp.Error { return l }, nil, false, "ex", "", amqp.Publishing{}, nil,
			func(context.Context, amqp.Publishing) (confirmation, error) { panic("client bug") })
	}()
	done := make(chan struct{})
	go func() {
		defer close(done)
		_ = i.publishConfirm(context.Background(), key, func(chan *amqp.Error) chan *amqp.Error { return l }, nil, false, "ex", "", amqp.Publishing{}, nil,
			func(context.Context, amqp.Publishing) (confirmation, error) { runtimeGoexit(); return nil, nil })
	}()
	<-done
	spans := p.spans()
	if len(spans) != 2 || attrsOf(spans[0].Attributes)["error.type"] != "string" || spans[1].Status.Code != codes.Unset {
		t.Errorf("spans = %v", spans)
	}
	tr := trackerFor(key, nil, nil)
	tr.mu.Lock()
	open := len(tr.open)
	tr.mu.Unlock()
	if open != 0 {
		t.Errorf("open spans = %d", open)
	}
	close(l)
	goroutinesSettle(t, base)
}

// MQ-D14 (MX6 correction, review H1): without a template (an anonymous queue,
// a delivery without its queue) the points carry the exchange, never the
// composite destination or the routing key: one series for any routing key.
func TestProcessMetricsWithoutTemplateUseTheExchange(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	i := p.inst(t)
	acker := &fakeAcker{}
	ok := func(context.Context) error { return nil }
	for _, rk := range []string{"rk-1", "rk-2"} {
		d := wrappedDelivery(t, acker, "amq.gen-x", QueueFlags{}, amqp.Delivery{Exchange: "ex", RoutingKey: rk, DeliveryTag: 1})
		_ = i.Process(context.Background(), d, ok)
		_ = i.Process(context.Background(), amqp.Delivery{Acknowledger: acker, Exchange: "ex", RoutingKey: rk, DeliveryTag: 2}, ok)
	}
	_ = i.Process(context.Background(), amqp.Delivery{Acknowledger: acker, RoutingKey: "rk-3", DeliveryTag: 3}, ok)
	m := p.metrics(t)
	for _, name := range []string{metricConsumedMessages, metricProcessDuration} {
		var sets []map[string]any
		switch data := m[name].Data.(type) {
		case metricdata.Sum[int64]:
			for _, dp := range data.DataPoints {
				sets = append(sets, setAttrs(dp.Attributes))
			}
		case metricdata.Histogram[float64]:
			for _, dp := range data.DataPoints {
				sets = append(sets, setAttrs(dp.Attributes))
			}
		}
		got := map[any]int{}
		for _, a := range sets {
			if a["messaging.destination.name"] != nil || a["rabbitmq.destination.routing_key"] != nil {
				t.Errorf("%s carries a composite or a routing key: %v", name, a)
			}
			got[a["messaging.destination.template"]]++
		}
		if len(sets) != 2 || got["ex"] != 1 || got["amq.default"] != 1 {
			t.Errorf("%s series = %v, want one for ex and one for amq.default", name, sets)
		}
	}
}

// MQ-D12: multiple with delivery tag 0 settles every outstanding delivery
// (AMQP 0-9-1); without multiple, tag 0 matches nothing.
func TestSettlementTagZeroMultiple(t *testing.T) {
	p := newTestProviders(t, sdktrace.AlwaysSample())
	tr := p.tp.Tracer("test")
	st := &settlements{active: map[uint64]*processState{}}
	var states []*processState
	for tag := uint64(1); tag <= 2; tag++ {
		_, span := tr.Start(context.Background(), "process q")
		ps := &processState{span: span, tag: tag, active: true}
		st.active[tag] = ps
		states = append(states, ps)
	}
	st.mark(0, false, "nack", true)
	st.mark(0, true, "reject", false)
	for _, ps := range states {
		ps.end()
		ps.span.End()
	}
	got := 0
	for _, s := range p.exp.GetSpans() {
		a := attrsOf(s.Attributes)
		if a["otelhelper.messaging.settlement"] != "reject" || a["otelhelper.messaging.requeue"] != false {
			t.Errorf("span %v: %v", s.Name, a)
		}
		got++
	}
	if got != 2 {
		t.Fatalf("spans = %d, want 2", got)
	}
}
