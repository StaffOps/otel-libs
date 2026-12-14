package otelkafka

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/twmb/franz-go/pkg/kerr"
	"github.com/twmb/franz-go/pkg/kgo"
	"github.com/twmb/franz-go/pkg/sasl/plain"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/propagation"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
	"go.opentelemetry.io/otel/semconv/v1.45.0/messagingconv"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

// ── helpers ──────────────────────────────────────────────────────────────

// sendRecord runs the two produce hooks for r: buffered, then the promise's
// outcome err (partition and offset set first on success).
func sendRecord(k *Kafka, r *kgo.Record, partition int32, offset int64, err error) {
	k.hook.OnProduceRecordBuffered(r)
	if err == nil {
		r.Partition, r.Offset = partition, offset
	}
	k.hook.OnProduceRecordUnbuffered(r, err)
}

// consumed is the record a consumer would get for the sent record r.
func consumed(r *kgo.Record) *kgo.Record {
	return &kgo.Record{Topic: r.Topic, Partition: r.Partition, Offset: r.Offset, Key: r.Key, Value: r.Value,
		Headers: append([]kgo.RecordHeader(nil), r.Headers...)}
}

func headerValues(hs []kgo.RecordHeader, key string) []string {
	var out []string
	for _, h := range hs {
		if h.Key == key {
			out = append(out, string(h.Value))
		}
	}
	return out
}

func linkIDs(s []sdktrace.Link) []trace.SpanID {
	var out []trace.SpanID
	for _, l := range s {
		out = append(out, l.SpanContext.SpanID())
	}
	return out
}

func remoteSC(t *testing.T, traceHex, spanHex string) trace.SpanContext {
	t.Helper()
	tid, err := trace.TraceIDFromHex(traceHex)
	if err != nil {
		t.Fatal(err)
	}
	sid, err := trace.SpanIDFromHex(spanHex)
	if err != nil {
		t.Fatal(err)
	}
	return trace.NewSpanContext(trace.SpanContextConfig{TraceID: tid, SpanID: sid, TraceFlags: trace.FlagsSampled, Remote: true})
}

func pointAttrs(set attribute.Set) map[string]any {
	m := map[string]any{}
	for _, kv := range set.ToSlice() {
		m[string(kv.Key)] = kv.Value.AsInterface()
	}
	return m
}

// typedError is a handler error with a D15 override type.
type typedError struct{ typ, msg string }

func (e typedError) Error() string     { return e.msg }
func (e typedError) ErrorType() string { return e.typ }

// ── shape ────────────────────────────────────────────────────────────────

func TestSendAndProcessShape(t *testing.T) {
	// MQ2, MQ3, MQ4, MQ6, MQ7, MQ16: one PRODUCER span "send {topic}" under the
	// record's context, one CONSUMER span "process {topic}" child of it with a
	// creation link; v1.45 keys, the configured address, scope and schema URL.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	k.bind("client-1", "group-1", []string{"broker.example.com:9093"}, nil)
	appCtx, app := p.tp.Tracer("app").Start(context.Background(), "app")
	r := &kgo.Record{Topic: "orders", Value: []byte("v"), Headers: []kgo.RecordHeader{{Key: "x-app", Value: []byte("1")}}, Context: appCtx}
	sendRecord(k, r, 2, 41, nil)
	app.End()

	send := p.span(t, "send orders")
	a := attrsOf(send)
	want := map[string]any{
		"messaging.system.name": "kafka", "messaging.operation.name": "send", "messaging.operation.type": "send",
		"messaging.destination.name": "orders", "messaging.destination.partition.id": "2", "kafka.offset": int64(41),
		"messaging.client.id": "client-1", "server.address": "broker.example.com", "server.port": int64(9093),
	}
	for key, v := range want {
		if a[key] != v {
			t.Errorf("send %s = %v, want %v", key, a[key], v)
		}
	}
	for _, absent := range []string{"kafka.message.tombstone", "kafka.message.key", "messaging.destination.template", "error.type",
		"messaging.consumer.group.name", "network.peer.address", "kafka.cluster.id", "messaging.system", "messaging.operation",
		"messaging.destination", "messaging.kafka.message.offset", "net.peer.name"} {
		if _, ok := a[absent]; ok {
			t.Errorf("send span has %s", absent)
		}
	}
	if send.SpanKind != trace.SpanKindProducer || send.Parent.SpanID() != app.SpanContext().SpanID() || len(send.Links) != 0 ||
		send.Status.Code != codes.Unset || len(send.Events) != 0 {
		t.Errorf("send span kind %v parent %v links %v status %v events %v", send.SpanKind, send.Parent, send.Links, send.Status, send.Events)
	}
	if sc := send.InstrumentationScope; sc.Name != ScopeName || sc.Version != Version || sc.SchemaURL != "https://opentelemetry.io/schemas/1.45.0" {
		t.Errorf("scope = %+v", sc)
	}
	if tp := headerValues(r.Headers, "traceparent"); len(tp) != 1 || !strings.Contains(tp[0], send.SpanContext.SpanID().String()) {
		t.Errorf("traceparent headers = %v, want the send span's", tp)
	}
	if got := headerValues(r.Headers, "x-app"); len(got) != 1 {
		t.Errorf("x-app headers = %v", got)
	}

	var handlerSpan trace.SpanContext
	if err := k.Process(context.Background(), consumed(r), func(ctx context.Context) error {
		handlerSpan = trace.SpanContextFromContext(ctx)
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	proc := p.span(t, "process orders")
	pa := attrsOf(proc)
	for key, v := range map[string]any{
		"messaging.system.name": "kafka", "messaging.operation.name": "process", "messaging.operation.type": "process",
		"messaging.destination.name": "orders", "messaging.consumer.group.name": "group-1",
		"messaging.destination.partition.id": "2", "kafka.offset": int64(41), "messaging.client.id": "client-1",
		"server.address": "broker.example.com", "server.port": int64(9093),
	} {
		if pa[key] != v {
			t.Errorf("process %s = %v, want %v", key, pa[key], v)
		}
	}
	if proc.SpanKind != trace.SpanKindConsumer || proc.Parent.SpanID() != send.SpanContext.SpanID() ||
		!reflect.DeepEqual(linkIDs(proc.Links), []trace.SpanID{send.SpanContext.SpanID()}) || proc.Status.Code != codes.Unset {
		t.Errorf("process span kind %v parent %v links %v status %v", proc.SpanKind, proc.Parent, proc.Links, proc.Status)
	}
	if handlerSpan.SpanID() != proc.SpanContext.SpanID() {
		t.Error("the handler does not run in the process span")
	}
}

func TestProcessParentModes(t *testing.T) {
	// MQ7, MQ9, design MQ-D8: ambient link, link-only per call and per
	// instrumentation, no creation context, extra links (invalid dropped).
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	creation := remoteSC(t, "0af7651916cd43dd8448eb211c80319c", "b7ad6b7169203331")
	headers := []kgo.RecordHeader{{Key: "traceparent", Value: []byte("00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01")}}
	extra := remoteSC(t, "0af7651916cd43dd8448eb211c8031a0", "e000000000000001")
	run := func(k *Kafka, ctx context.Context, rec *kgo.Record, opts ...ProcessOption) {
		t.Helper()
		p.exp.Reset()
		if err := k.Process(ctx, rec, func(context.Context) error { return nil }, opts...); err != nil {
			t.Fatal(err)
		}
	}
	k := p.kafka(t)
	ambientCtx, ambient := p.tp.Tracer("app").Start(context.Background(), "ambient")
	rec := &kgo.Record{Topic: "t", Value: []byte("v"), Headers: headers}

	run(k, ambientCtx, rec, WithLinks(trace.Link{SpanContext: extra}, trace.Link{}))
	s := p.span(t, "process t")
	if s.Parent.SpanID() != creation.SpanID() ||
		!reflect.DeepEqual(linkIDs(s.Links), []trace.SpanID{creation.SpanID(), ambient.SpanContext().SpanID(), extra.SpanID()}) {
		t.Errorf("default: parent %v links %v", s.Parent.SpanID(), linkIDs(s.Links))
	}

	run(k, ambientCtx, rec, LinkOnly())
	s = p.span(t, "process t")
	if s.Parent.SpanID() != ambient.SpanContext().SpanID() || !reflect.DeepEqual(linkIDs(s.Links), []trace.SpanID{creation.SpanID()}) {
		t.Errorf("link-only: parent %v links %v", s.Parent.SpanID(), linkIDs(s.Links))
	}

	kl := p.kafka(t, WithLinkOnly())
	run(kl, context.Background(), rec)
	s = p.span(t, "process t")
	if s.Parent.IsValid() || !reflect.DeepEqual(linkIDs(s.Links), []trace.SpanID{creation.SpanID()}) {
		t.Errorf("WithLinkOnly without ambient: parent %v links %v", s.Parent, linkIDs(s.Links))
	}

	run(k, ambientCtx, &kgo.Record{Topic: "t"})
	s = p.span(t, "process t")
	if s.Parent.SpanID() != ambient.SpanContext().SpanID() || len(s.Links) != 0 {
		t.Errorf("no creation: parent %v links %v", s.Parent.SpanID(), linkIDs(s.Links))
	}
	if _, ok := attrsOf(s)["kafka.message.tombstone"]; !ok {
		t.Error("a null value is not a tombstone")
	}

	// The ambient span is the creation context: one link only.
	run(k, trace.ContextWithRemoteSpanContext(context.Background(), creation), rec)
	s = p.span(t, "process t")
	if !reflect.DeepEqual(linkIDs(s.Links), []trace.SpanID{creation.SpanID()}) {
		t.Errorf("ambient = creation: links %v", linkIDs(s.Links))
	}
	ambient.End()
}

func TestHeadersReplacedOnACopy(t *testing.T) {
	// MQ6, design MQ-D7: the propagation keys are replaced (no duplicate),
	// others kept, baggage injected, the caller's backing array untouched;
	// extraction takes the last value, and fn runs with the baggage.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	bag, err := baggage.Parse("parity=1")
	if err != nil {
		t.Fatal(err)
	}
	ctx := baggage.ContextWithBaggage(context.Background(), bag)
	orig := []kgo.RecordHeader{
		{Key: "traceparent", Value: []byte("00-11111111111111111111111111111111-2222222222222222-01")},
		{Key: "x-app", Value: []byte("1")},
		{Key: "traceparent", Value: []byte("00-11111111111111111111111111111111-3333333333333333-01")},
	}
	snapshot := append([]kgo.RecordHeader(nil), orig...)
	r := &kgo.Record{Topic: "t", Value: []byte("v"), Headers: orig, Context: ctx}
	sendRecord(k, r, 0, 1, nil)
	if !reflect.DeepEqual(orig, snapshot) {
		t.Errorf("the caller's headers changed: %v", orig)
	}
	if tp := headerValues(r.Headers, "traceparent"); len(tp) != 1 || strings.Contains(tp[0], "2222222222222222") {
		t.Errorf("traceparent = %v", tp)
	}
	if b := headerValues(r.Headers, "baggage"); len(b) != 1 || b[0] != "parity=1" {
		t.Errorf("baggage = %v", b)
	}
	if len(headerValues(r.Headers, "tracestate")) != 0 || len(headerValues(r.Headers, "x-app")) != 1 {
		t.Errorf("headers = %v", r.Headers)
	}
	var seen string
	if err := k.Process(context.Background(), consumed(r), func(ctx context.Context) error {
		seen = baggage.FromContext(ctx).Member("parity").Value()
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if seen != "1" {
		t.Errorf("handler baggage = %q", seen)
	}
}

func TestHeaderCarrierLastWins(t *testing.T) {
	// MQ6: a repeated key gives its last value; Set never writes.
	c := headerCarrier{{Key: "a", Value: []byte("1")}, {Key: "b", Value: []byte("2")}, {Key: "a", Value: []byte("3")}}
	if c.Get("a") != "3" || c.Get("b") != "2" || c.Get("z") != "" {
		t.Errorf("Get = %q %q %q", c.Get("a"), c.Get("b"), c.Get("z"))
	}
	if got := c.Keys(); !reflect.DeepEqual(got, []string{"a", "b"}) {
		t.Errorf("Keys = %v", got)
	}
	c.Set("a", "x")
	if c.Get("a") != "3" || len(c) != 3 {
		t.Error("Set wrote the headers")
	}
}

func TestPropagatorsNone(t *testing.T) {
	// MQ6: OTEL_PROPAGATORS=none injects nothing; the process span has no
	// creation parent or link.
	prev := otel.GetTextMapPropagator()
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator())
	t.Cleanup(func() { otel.SetTextMapPropagator(prev) })
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	ctx, app := p.tp.Tracer("app").Start(context.Background(), "app")
	r := &kgo.Record{Topic: "t", Value: []byte("v"), Context: ctx}
	sendRecord(k, r, 0, 1, nil)
	app.End()
	if len(r.Headers) != 0 {
		t.Errorf("headers = %v", r.Headers)
	}
	if err := k.Process(context.Background(), consumed(r), func(context.Context) error { return nil }); err != nil {
		t.Fatal(err)
	}
	if s := p.span(t, "process t"); s.Parent.IsValid() || len(s.Links) != 0 {
		t.Errorf("process parent %v links %v", s.Parent, s.Links)
	}
	// An invalid outbox map writes no line when no propagator reads traceparent.
	diag := captureDiagnostics(t)
	_ = WithOutbox(context.Background(), map[string]string{"traceparent": "bad"})
	if diag.String() != "" {
		t.Errorf("diagnostics = %q", diag.String())
	}
}

// ── failures ─────────────────────────────────────────────────────────────

func TestSendFailures(t *testing.T) {
	// MQ11, MQ12, design MQ-D11: a broker or client failure ends ERROR without
	// description with the Kafka protocol name (wrapped or not), or the D15
	// type; no record; the caller's cancellation stays Unset; sent.messages
	// counts every send with error.type on the failures.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	cases := []struct {
		topic, wantType string
		err             error
	}{
		{"t1", "MESSAGE_TOO_LARGE", fmt.Errorf("%w (uncompressed_bytes=2048)", kerr.MessageTooLarge)},
		{"t2", "UNKNOWN_TOPIC_OR_PARTITION", kerr.UnknownTopicOrPartition},
		{"t3", "*errors.errorString", errors.New("client failure")},
		{"t4", "", context.Canceled},
	}
	recs := captureRecords(t, func() {
		for _, c := range cases {
			sendRecord(k, &kgo.Record{Topic: c.topic, Value: []byte("v"), Context: context.Background()}, 0, 0, c.err)
		}
	})
	if len(recs) != 0 {
		t.Errorf("a send failure wrote records: %v", recs)
	}
	for _, c := range cases {
		s := p.span(t, "send "+c.topic)
		a := attrsOf(s)
		if c.wantType == "" {
			if s.Status.Code != codes.Unset || a["error.type"] != nil {
				t.Errorf("%s: status %v error.type %v", c.topic, s.Status, a["error.type"])
			}
			continue
		}
		if s.Status.Code != codes.Error || s.Status.Description != "" || a["error.type"] != c.wantType || len(s.Events) != 0 {
			t.Errorf("%s: status %+v error.type %v events %v", c.topic, s.Status, a["error.type"], s.Events)
		}
		if _, ok := a["messaging.destination.partition.id"]; ok {
			t.Errorf("%s: a failed send has a partition", c.topic)
		}
	}
	sent := p.metrics(t)["messaging.client.sent.messages"].Data.(metricdata.Sum[int64])
	total, withType := int64(0), 0
	for _, dp := range sent.DataPoints {
		total += dp.Value
		if _, ok := dp.Attributes.Value(semconv.ErrorTypeKey); ok {
			withType++
		}
	}
	if total != 4 || withType != 3 {
		t.Errorf("sent.messages total %d, series with error.type %d", total, withType)
	}
}

func TestSendOffsetRules(t *testing.T) {
	// MX14 review M1: under acks=0 (franz-go counts offsets from 0 without a
	// broker answer) and with an unknown offset (-1) the send span has no
	// kafka.offset; the partition stays.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	sendRecord(k, &kgo.Record{Topic: "unknown-offset", Value: []byte("v"), Context: context.Background()}, 3, -1, nil)
	if a := attrsOf(p.span(t, "send unknown-offset")); a["messaging.destination.partition.id"] != "3" || a["kafka.offset"] != nil {
		t.Errorf("unknown offset: %v", a)
	}
	kn := p.kafka(t)
	kn.bindAcks("", "", []string{"broker.example.com:9092"}, nil, true)
	sendRecord(kn, &kgo.Record{Topic: "no-ack", Value: []byte("v"), Context: context.Background()}, 2, 0, nil)
	if a := attrsOf(p.span(t, "send no-ack")); a["messaging.destination.partition.id"] != "2" || a["kafka.offset"] != nil {
		t.Errorf("acks=0: %v", a)
	}
	// The binding reads acks=0 from a real client's options.
	kc := p.kafka(t)
	cl, err := kgo.NewClient(append([]kgo.Opt{kgo.SeedBrokers("127.0.0.1:1"), kgo.RequiredAcks(kgo.NoAck()), kgo.DisableIdempotentWrite()}, kc.ClientOpts()...)...)
	if err != nil {
		t.Fatal(err)
	}
	cl.Close()
	if b := kc.current(); !b.noAck {
		t.Errorf("binding = %+v, want noAck", b)
	}
	ka := p.kafka(t)
	cl2, err := kgo.NewClient(append([]kgo.Opt{kgo.SeedBrokers("127.0.0.1:1")}, ka.ClientOpts()...)...)
	if err != nil {
		t.Fatal(err)
	}
	cl2.Close()
	if b := ka.current(); b.noAck {
		t.Errorf("binding = %+v, want acks on (the franz-go default)", b)
	}
}

func TestSendErrorTypesAndCancellation(t *testing.T) {
	// MX14 review M3: the franz-go client errors get stable names, before a
	// broker error they wrap; review M2: the core's D15 cancellation rule, so a
	// joined cancellation and real error is a failure.
	for _, c := range []struct {
		err  error
		want string
	}{
		{kgo.ErrRecordTimeout, "RECORD_TIMEOUT"},
		{fmt.Errorf("%w, last err: %w", kgo.ErrRecordTimeout, kerr.NotEnoughReplicas), "RECORD_TIMEOUT"},
		{kgo.ErrRecordRetries, "RECORD_RETRIES"},
		{kgo.ErrMaxBuffered, "MAX_BUFFERED"},
		{fmt.Errorf("produce: %w", kgo.ErrClientClosed), "CLIENT_CLOSED"},
		{kerr.NotEnoughReplicas, "NOT_ENOUGH_REPLICAS"},
		{errors.New("other"), "*errors.errorString"},
	} {
		if got := sendErrorType(c.err); got != c.want {
			t.Errorf("sendErrorType(%v) = %q, want %q", c.err, got, c.want)
		}
	}
	for _, c := range []struct {
		err  error
		want outcome
	}{
		{nil, outcomeSuccess},
		{context.Canceled, outcomeCancelled},
		{fmt.Errorf("w: %w", context.Canceled), outcomeCancelled},
		{errors.Join(context.Canceled, context.Canceled), outcomeCancelled},
		{errors.Join(context.Canceled, errors.New("broker down")), outcomeFailure},
		{context.DeadlineExceeded, outcomeFailure},
	} {
		if got := classify(c.err); got != c.want {
			t.Errorf("classify(%v) = %v, want %v", c.err, got, c.want)
		}
	}
	prev := exclog.IsCancellation
	exclog.IsCancellation = nil
	defer func() { exclog.IsCancellation = prev }()
	if classify(fmt.Errorf("w: %w", context.Canceled)) != outcomeCancelled || classify(errors.New("x")) != outcomeFailure {
		t.Error("classify without the core's rule")
	}
}

func TestProcessFailures(t *testing.T) {
	// MQ11, MQ12, design MQ-D11: a returned error or a panic ends ERROR without
	// description with the D15 type and writes one ERROR record in the span's
	// context; a panic is re-raised; the caller's cancellation is not a failure.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	var sc trace.SpanContext
	recs := captureRecords(t, func() {
		err := k.Process(context.Background(), &kgo.Record{Topic: "fail", Value: []byte("v")}, func(ctx context.Context) error {
			sc = trace.SpanContextFromContext(ctx)
			return typedError{typ: "app.failure", msg: "handler failed"}
		})
		if err == nil || err.Error() != "handler failed" {
			t.Errorf("Process returned %v", err)
		}
	})
	s := p.span(t, "process fail")
	if s.Status.Code != codes.Error || s.Status.Description != "" || attrsOf(s)["error.type"] != "app.failure" || len(s.Events) != 0 {
		t.Errorf("span status %+v attributes %v events %v", s.Status, attrsOf(s), s.Events)
	}
	if len(recs) != 1 {
		t.Fatalf("records = %v", recs)
	}
	r := recs[0]
	if r["level"] != "ERROR" || r["msg"] != "handler failed" || r["exception.message"] != "handler failed" ||
		r["exception.type"] != "app.failure" || r["error.type"] != "app.failure" || r["messaging.destination.name"] != "fail" ||
		r["messaging.operation.name"] != "process" || r["span_id"] != sc.SpanID().String() || r["logger"] != ScopeName {
		t.Errorf("record = %v", r)
	}
	hist := p.metrics(t)["messaging.process.duration"].Data.(metricdata.Histogram[float64])
	if len(hist.DataPoints) != 1 || pointAttrs(hist.DataPoints[0].Attributes)["error.type"] != "app.failure" {
		t.Errorf("process.duration = %+v", hist.DataPoints)
	}

	p.exp.Reset()
	recs = captureRecords(t, func() {
		if err := k.Process(context.Background(), &kgo.Record{Topic: "cancel"}, func(context.Context) error {
			return fmt.Errorf("stopped: %w", context.Canceled)
		}); !errors.Is(err, context.Canceled) {
			t.Errorf("Process returned %v", err)
		}
	})
	if s := p.span(t, "process cancel"); s.Status.Code != codes.Unset || attrsOf(s)["error.type"] != nil || len(recs) != 0 {
		t.Errorf("cancellation: status %v attributes %v records %v", s.Status, attrsOf(s), recs)
	}

	for _, tc := range []struct {
		name     string
		value    any
		wantType string
	}{
		{"panic-error", typedError{typ: "app.panic", msg: "panicked"}, "app.panic"},
		{"panic-value", "boom", "string"},
	} {
		p.exp.Reset()
		var recovered any
		recs = captureRecords(t, func() {
			func() {
				defer func() { recovered = recover() }()
				_ = k.Process(context.Background(), &kgo.Record{Topic: tc.name}, func(context.Context) error { panic(tc.value) })
			}()
		})
		if recovered != tc.value {
			t.Errorf("%s: re-panicked with %v", tc.name, recovered)
		}
		s := p.span(t, "process "+tc.name)
		if s.Status.Code != codes.Error || attrsOf(s)["error.type"] != tc.wantType || len(s.Events) != 0 || len(recs) != 1 {
			t.Errorf("%s: status %v attributes %v events %v records %v", tc.name, s.Status, attrsOf(s), s.Events, recs)
		}
	}
}

func TestProcessArgumentsAndNesting(t *testing.T) {
	// MQ17 ("All" row of design MQ-D17): a nested Process for the same record
	// reuses the running span; R8: nil arguments fail fast; Goexit ends Unset.
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	rec := &kgo.Record{Topic: "n", Value: []byte("v")}
	if err := k.Process(context.Background(), rec, nil); !errors.Is(err, errNilHandler) {
		t.Errorf("nil handler: %v", err)
	}
	if err := k.Process(context.Background(), nil, func(context.Context) error { return nil }); !errors.Is(err, errNilRecord) {
		t.Errorf("nil record: %v", err)
	}
	var nilCtx context.Context
	inner := 0
	if err := k.Process(nilCtx, rec, func(ctx context.Context) error {
		return k.Process(ctx, rec, func(context.Context) error { inner++; return nil })
	}); err != nil || inner != 1 {
		t.Fatalf("nested: err %v inner %d", err, inner)
	}
	if n := len(p.exp.GetSpans()); n != 1 {
		t.Errorf("nested Process made %d spans", n)
	}

	p.exp.Reset()
	done := make(chan struct{})
	go func() {
		defer close(done)
		_ = k.Process(context.Background(), &kgo.Record{Topic: "goexit"}, func(context.Context) error {
			runtime.Goexit()
			return nil
		})
	}()
	<-done
	if s := p.span(t, "process goexit"); s.Status.Code != codes.Unset {
		t.Errorf("Goexit: status %v", s.Status)
	}
}

// ── metrics ──────────────────────────────────────────────────────────────

func TestMetricsSampledAndUnsampled(t *testing.T) {
	// MQ10, design MQ-D14: the four metrics, sampled or not, with the semconv
	// names, units and attributes, never the partition, offset, key or client
	// id; with a sampled span the exemplar names the send or process span.
	useW3C(t)
	for _, sampled := range []bool{false, true} {
		sampler := sdktrace.NeverSample()
		if sampled {
			sampler = sdktrace.AlwaysSample()
		}
		p := newTestProviders(t, sampler)
		k := p.kafka(t, WithMessageKey())
		k.bind("client-1", "group-1", []string{"broker.example.com"}, nil)
		r := &kgo.Record{Topic: "m", Key: []byte("k"), Value: []byte("v"), Context: context.Background()}
		sendRecord(k, r, 0, 7, nil)
		if err := k.Process(context.Background(), consumed(r), func(context.Context) error { return nil }); err != nil {
			t.Fatal(err)
		}
		if !sampled && len(p.exp.GetSpans()) != 0 {
			t.Errorf("unsampled: spans %v", spanNames(p.exp.GetSpans()))
		}
		ms := p.metrics(t)
		wantNames := map[string]string{
			messagingconv.ClientOperationDuration{}.Name(): "s",
			messagingconv.ClientSentMessages{}.Name():      "{message}",
			messagingconv.ClientConsumedMessages{}.Name():  "{message}",
			messagingconv.ProcessDuration{}.Name():         "s",
		}
		if len(ms) != len(wantNames) {
			t.Errorf("instruments = %d, want 4", len(ms))
		}
		for name, unit := range wantNames {
			m, ok := ms[name]
			if !ok || m.Unit != unit {
				t.Errorf("%s: present %v unit %q", name, ok, m.Unit)
				continue
			}
			var sets []attribute.Set
			var exemplars [][]byte
			switch d := m.Data.(type) {
			case metricdata.Histogram[float64]:
				for _, dp := range d.DataPoints {
					sets = append(sets, dp.Attributes)
					for _, e := range dp.Exemplars {
						exemplars = append(exemplars, e.SpanID)
					}
					if dp.Count != 1 {
						t.Errorf("%s: count %d", name, dp.Count)
					}
				}
			case metricdata.Sum[int64]:
				for _, dp := range d.DataPoints {
					sets = append(sets, dp.Attributes)
					for _, e := range dp.Exemplars {
						exemplars = append(exemplars, e.SpanID)
					}
					if dp.Value != 1 {
						t.Errorf("%s: value %d", name, dp.Value)
					}
				}
			}
			if len(sets) != 1 {
				t.Fatalf("%s: %d series", name, len(sets))
			}
			a := pointAttrs(sets[0])
			if a["messaging.system.name"] != "kafka" || a["messaging.destination.name"] != "m" ||
				a["server.address"] != "broker.example.com" || a["server.port"] != int64(9092) {
				t.Errorf("%s: attributes %v", name, a)
			}
			for _, absent := range []string{"messaging.destination.partition.id", "kafka.offset", "kafka.message.key", "messaging.client.id", "error.type"} {
				if _, ok := a[absent]; ok {
					t.Errorf("%s: has %s", name, absent)
				}
			}
			isProcess := strings.Contains(name, "consumed") || strings.Contains(name, "process")
			if isProcess != (a["messaging.consumer.group.name"] == "group-1") {
				t.Errorf("%s: consumer group %v", name, a["messaging.consumer.group.name"])
			}
			if _, hasType := a["messaging.operation.type"]; hasType != (name == "messaging.client.operation.duration") {
				t.Errorf("%s: messaging.operation.type %v", name, a["messaging.operation.type"])
			}
			if !sampled && len(exemplars) != 0 {
				t.Errorf("%s: unsampled exemplar", name)
			}
			if sampled && name == "messaging.process.duration" {
				sid := p.span(t, "process m").SpanContext.SpanID()
				if len(exemplars) == 0 || !bytes.Equal(exemplars[0], sid[:]) {
					t.Errorf("process.duration exemplar = %x, want the process span", exemplars)
				}
			}
		}
	}
}

// ── options ──────────────────────────────────────────────────────────────

func TestMessageKeyOption(t *testing.T) {
	// MQ15, design MQ-D15: off by default; with the option a valid UTF-8 key
	// is cut to 256 code points on both spans; a null or non-UTF-8 key is
	// never recorded.
	long := strings.Repeat("é", 300)
	for _, tc := range []struct {
		key  []byte
		want string
		ok   bool
	}{
		{nil, "", false},
		{[]byte{0xff, 0xfe}, "", false},
		{[]byte("order-1"), "order-1", true},
		{[]byte(long), strings.Repeat("é", 256), true},
		{[]byte(strings.Repeat("a", 256)), strings.Repeat("a", 256), true},
	} {
		got, ok := messageKey(tc.key)
		if got != tc.want || ok != tc.ok {
			t.Errorf("messageKey(%q) = %q, %v", tc.key, got, ok)
		}
	}
	useW3C(t)
	for _, on := range []bool{false, true} {
		p := newTestProviders(t, sdktrace.AlwaysSample())
		var opts []Option
		if on {
			opts = append(opts, WithMessageKey())
		}
		k := p.kafka(t, opts...)
		r := &kgo.Record{Topic: "k", Key: []byte(long), Value: []byte("v"), Context: context.Background()}
		sendRecord(k, r, 0, 1, nil)
		if err := k.Process(context.Background(), consumed(r), func(context.Context) error { return nil }); err != nil {
			t.Fatal(err)
		}
		for _, name := range []string{"send k", "process k"} {
			v, has := attrsOf(p.span(t, name))["kafka.message.key"]
			if has != on || (on && v != strings.Repeat("é", 256)) {
				t.Errorf("option %v, %s: kafka.message.key %v (present %v)", on, name, v, has)
			}
		}
	}
}

func TestDestinationTemplate(t *testing.T) {
	// MQ3, design MQ-D6: a template names the spans, is set as
	// messaging.destination.template and replaces the topic on the metrics; a
	// panicking template function counts as none.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t, WithDestinationTemplate(func(topic string) string {
		if strings.HasPrefix(topic, "tenant.") {
			return "tenant.{id}"
		}
		return ""
	}))
	sendRecord(k, &kgo.Record{Topic: "tenant.42", Value: []byte("v"), Context: context.Background()}, 0, 1, nil)
	sendRecord(k, &kgo.Record{Topic: "plain", Value: []byte("v"), Context: context.Background()}, 0, 1, nil)
	s := p.span(t, "send tenant.{id}")
	if a := attrsOf(s); a["messaging.destination.template"] != "tenant.{id}" || a["messaging.destination.name"] != "tenant.42" {
		t.Errorf("attributes = %v", a)
	}
	_ = p.span(t, "send plain")
	sent := p.metrics(t)["messaging.client.sent.messages"].Data.(metricdata.Sum[int64])
	var templated, named int
	for _, dp := range sent.DataPoints {
		a := pointAttrs(dp.Attributes)
		if a["messaging.destination.template"] == "tenant.{id}" && a["messaging.destination.name"] == nil {
			templated++
		}
		if a["messaging.destination.name"] == "plain" {
			named++
		}
	}
	if templated != 1 || named != 1 {
		t.Errorf("series: templated %d named %d", templated, named)
	}

	diag := captureDiagnostics(t)
	kp := p.kafka(t, WithDestinationTemplate(func(string) string { panic("template failure") }))
	sendRecord(kp, &kgo.Record{Topic: "fallback", Value: []byte("v"), Context: context.Background()}, 0, 1, nil)
	_ = p.span(t, "send fallback")
	if !strings.Contains(diag.String(), "destination-template") || strings.Contains(diag.String(), "template failure") {
		t.Errorf("diagnostics = %q", diag.String())
	}
}

func TestNewOptions(t *testing.T) {
	// R8: invalid option values fail New; WithServerAddress wins over the seed
	// broker; nil options and nil providers are ignored.
	for _, bad := range []Option{WithServerAddress("", 9092), WithServerAddress("h", 0), WithServerAddress("h", 70000)} {
		if _, err := New(bad); !errors.Is(err, errServerAddress) {
			t.Errorf("New(invalid address) = %v", err)
		}
	}
	k, err := New(nil, WithTracerProvider(nil), WithMeterProvider(nil), WithDestinationTemplate(nil), WithServerAddress(" kafka.example.com ", 19092))
	if err != nil {
		t.Fatal(err)
	}
	if b := k.current(); b.host != "kafka.example.com" || b.port != 19092 || !b.hasAddr {
		t.Errorf("unbound address = %+v", b)
	}
	k.bind("", "", []string{"seed.example.com:9092"}, nil)
	if b := k.current(); b.host != "kafka.example.com" || b.port != 19092 {
		t.Errorf("bound address = %+v", b)
	}
}

func TestParseSeed(t *testing.T) {
	// MQ18, design MQ-D6: host and port of a seed broker, never user information.
	for _, tc := range []struct {
		seed string
		host string
		port int
		ok   bool
	}{
		{"localhost:9092", "localhost", 9092, true},
		{"kafka.example.com", "kafka.example.com", 9092, true},
		{" kafka.example.com:19092 ", "kafka.example.com", 19092, true},
		{"[::1]:9093", "::1", 9093, true},
		{"[::1]", "::1", 9092, true},
		{"::1", "::1", 9092, true},
		{"user:secret@kafka.example.com:9094", "kafka.example.com", 9094, true},
		{"", "", 0, false},
		{"[]:9092", "", 0, false},
		{"[::1]x", "", 0, false},
		{"[::1]:0", "", 0, false},
		{"host:notaport", "", 0, false},
		{":9092", "", 0, false},
	} {
		host, port, ok := parseSeed(tc.seed)
		if host != tc.host || port != tc.port || ok != tc.ok {
			t.Errorf("parseSeed(%q) = %q %d %v", tc.seed, host, port, ok)
		}
	}
}

// ── outbox and links ─────────────────────────────────────────────────────

func TestOutboxScope(t *testing.T) {
	// MQ8, design MQ-D9: the send span is a child of the stored context,
	// links to the relay span and injects its own context with the stored
	// baggage; an invalid map falls back to the current context and writes a
	// line per reason, at once and then at most once per interval with the
	// count, never the map's values.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	bag, _ := baggage.Parse("parity=stored")
	bizCtx, biz := p.tp.Tracer("app").Start(baggage.ContextWithBaggage(context.Background(), bag), "business")
	stored := StoreContext(bizCtx)
	biz.End()
	if !strings.Contains(stored["traceparent"], biz.SpanContext().SpanID().String()) || stored["baggage"] != "parity=stored" {
		t.Fatalf("stored = %v", stored)
	}
	if m := StoreContext(nil); len(m) != 0 { //nolint:staticcheck // nil context is accepted
		t.Errorf("StoreContext(nil) = %v", m)
	}

	relayCtx, relay := p.tp.Tracer("app").Start(context.Background(), "relay")
	r := &kgo.Record{Topic: "o", Value: []byte("v"), Context: WithOutbox(relayCtx, stored)}
	sendRecord(k, r, 0, 1, nil)
	relay.End()
	s := p.span(t, "send o")
	if s.Parent.SpanID() != biz.SpanContext().SpanID() || !reflect.DeepEqual(linkIDs(s.Links), []trace.SpanID{relay.SpanContext().SpanID()}) {
		t.Errorf("outbox send: parent %v links %v", s.Parent.SpanID(), linkIDs(s.Links))
	}
	if tp := headerValues(r.Headers, "traceparent"); len(tp) != 1 || !strings.Contains(tp[0], s.SpanContext.SpanID().String()) {
		t.Errorf("traceparent = %v", tp)
	}
	if b := headerValues(r.Headers, "baggage"); len(b) != 1 || b[0] != "parity=stored" {
		t.Errorf("baggage = %v", b)
	}

	diag := captureDiagnostics(t)
	now := time.Date(2026, 12, 12, 0, 0, 0, 0, time.UTC)
	diagNow = func() time.Time { return now }
	t.Cleanup(func() { diagNow = time.Now })
	p.exp.Reset()
	relayCtx, relay = p.tp.Tracer("app").Start(context.Background(), "relay")
	bad := map[string]string{"traceparent": "00-parity-not-a-traceparent-01"}
	sendRecord(k, &kgo.Record{Topic: "bad", Value: []byte("v"), Context: WithOutbox(relayCtx, bad)}, 0, 1, nil)
	relay.End()
	s = p.span(t, "send bad")
	if s.Parent.SpanID() != relay.SpanContext().SpanID() || !reflect.DeepEqual(linkIDs(s.Links), []trace.SpanID{relay.SpanContext().SpanID()}) {
		t.Errorf("invalid map: parent %v links %v", s.Parent.SpanID(), linkIDs(s.Links))
	}
	_ = WithOutbox(relayCtx, bad)            // counted, no line
	now = now.Add(outboxDiagInterval)        // the interval passed
	_ = WithOutbox(relayCtx, bad)            // a line with count=2
	_ = WithOutbox(nil, map[string]string{}) //nolint:staticcheck // missing traceparent, nil context
	out := diag.String()
	lines := strings.Split(strings.TrimSpace(out), "\n")
	if len(lines) != 3 || strings.Count(out, reasonMalformedTraceparent) != 2 || strings.Count(out, reasonMissingTraceparent) != 1 ||
		!strings.Contains(lines[0], "count=1") || !strings.Contains(lines[1], "count=2") || strings.Contains(out, "parity-not-a-traceparent") {
		t.Errorf("diagnostics = %q", out)
	}
}

func TestSendLinksScope(t *testing.T) {
	// MQ9, design MQ-D10: send links are added at start after the relay
	// link, nested scopes add up, invalid ones are dropped, and a record
	// produced from a send span's context does not inherit them.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	l1 := remoteSC(t, "0af7651916cd43dd8448eb211c8031a0", "e000000000000001")
	l2 := remoteSC(t, "0af7651916cd43dd8448eb211c8031a0", "e000000000000002")
	l3 := remoteSC(t, "0af7651916cd43dd8448eb211c8031a0", "e000000000000003")
	relayCtx, relay := p.tp.Tracer("app").Start(context.Background(), "relay")
	ctx := WithSendLinks(relayCtx, trace.Link{SpanContext: l1}, trace.Link{}, trace.Link{SpanContext: l2})
	ctx = WithSendLinks(WithOutbox(ctx, map[string]string{"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}),
		trace.Link{SpanContext: l3})
	r := &kgo.Record{Topic: "l", Value: []byte("v"), Context: ctx}
	sendRecord(k, r, 0, 1, nil)
	relay.End()
	s := p.span(t, "send l")
	want := []trace.SpanID{relay.SpanContext().SpanID(), l1.SpanID(), l2.SpanID(), l3.SpanID()}
	if !reflect.DeepEqual(linkIDs(s.Links), want) {
		t.Errorf("links = %v, want %v", linkIDs(s.Links), want)
	}
	if c := WithSendLinks(nil); c == nil { //nolint:staticcheck // nil context is accepted
		t.Error("WithSendLinks(nil) = nil")
	}

	p.exp.Reset()
	sendRecord(k, &kgo.Record{Topic: "inner", Value: []byte("v"), Context: r.Context}, 0, 2, nil)
	if inner := p.span(t, "send inner"); len(inner.Links) != 0 || inner.Parent.SpanID() != s.SpanContext.SpanID() {
		t.Errorf("inner send: parent %v links %v", inner.Parent.SpanID(), linkIDs(inner.Links))
	}
}

// ── hooks, binding, guard ────────────────────────────────────────────────

// fakeHook stands for another instrumentation's hook (its package is added
// to foreignHookPackages by the test).
type fakeHook struct{}

func TestBindingFromTheClient(t *testing.T) {
	// MQ4, design MQ-D6: the client id, the consumer group and the first seed
	// broker come from the client's options when it is created (franz-go's
	// default id "kgo" is not recorded); the hooks run on real produce calls.
	useW3C(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	cl, err := kgo.NewClient(append([]kgo.Opt{kgo.SeedBrokers("127.0.0.1:1"), kgo.ClientID("client-1")}, k.ClientOpts()...)...)
	if err != nil {
		t.Fatal(err)
	}
	if b := k.current(); b.clientID != "client-1" || b.host != "127.0.0.1" || b.port != 1 || b.disabled {
		t.Errorf("binding = %+v", b)
	}
	done := make(chan error, 1)
	cl.Produce(context.Background(), &kgo.Record{Topic: "unreachable", Value: []byte("v")}, func(_ *kgo.Record, err error) { done <- err })
	cl.Close()
	select {
	case <-done:
	case <-time.After(30 * time.Second):
		t.Fatal("the promise was not called after Close")
	}
	if s := p.span(t, "send unreachable"); attrsOf(s)["messaging.destination.partition.id"] != nil {
		t.Errorf("an unsent record has a partition: %v", attrsOf(s))
	}

	kd := p.kafka(t)
	cl2, err := kgo.NewClient(append([]kgo.Opt{kgo.SeedBrokers("127.0.0.1:1")}, kd.ClientOpts()...)...)
	if err != nil {
		t.Fatal(err)
	}
	cl2.Close()
	if b := kd.current(); b.clientID != "" {
		t.Errorf("default client id recorded: %+v", b)
	}
}

func TestForeignHookGuard(t *testing.T) {
	// MQ17, design MQ-D17: another instrumentation's hook on the client
	// (kotel's package, found by the type of a hook client.OptValue(kgo.WithHooks)
	// returns) turns the helper's send spans off for that client, with one
	// line; a second client keeps the first one's settings, with one line.
	useW3C(t)
	prev := foreignHookPackages
	foreignHookPackages = append(append([]string(nil), prev...), reflect.TypeOf(fakeHook{}).PkgPath())
	t.Cleanup(func() { foreignHookPackages = prev })
	diag := captureDiagnostics(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	var nilHook kgo.Hook
	k.bind("", "", nil, []kgo.Hook{nilHook, k.hook, &fakeHook{}})
	r := &kgo.Record{Topic: "g", Value: []byte("v"), Context: context.Background()}
	sendRecord(k, r, 0, 1, nil)
	if len(p.exp.GetSpans()) != 0 || len(r.Headers) != 0 {
		t.Errorf("guarded client: spans %v headers %v", spanNames(p.exp.GetSpans()), r.Headers)
	}
	k.bind("other", "", nil, nil)
	if k.current().clientID != "" || !k.current().disabled {
		t.Errorf("rebinding changed the settings: %+v", k.current())
	}
	out := diag.String()
	if strings.Count(out, "\n") != 2 || !strings.Contains(out, reflect.TypeOf(fakeHook{}).PkgPath()) || !strings.Contains(out, "second kgo client") {
		t.Errorf("diagnostics = %q", out)
	}

	// The real client's hooks are the helper's own: not foreign.
	k2 := p.kafka(t)
	cl, err := kgo.NewClient(append([]kgo.Opt{kgo.SeedBrokers("127.0.0.1:1")}, k2.ClientOpts()...)...)
	if err != nil {
		t.Fatal(err)
	}
	hooks, ok := cl.OptValue(kgo.WithHooks).([]kgo.Hook)
	cl.Close()
	if !ok || len(hooks) != 1 || k2.current().disabled {
		t.Errorf("OptValue(WithHooks) = %v (%v), binding %+v", hooks, ok, k2.current())
	}
}

func TestEndSendWithoutState(t *testing.T) {
	// The unbuffered hook ignores a record without the helper's state and
	// ends a span once.
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	k.hook.OnProduceRecordUnbuffered(&kgo.Record{Topic: "x"}, nil)
	k.hook.OnProduceRecordUnbuffered(&kgo.Record{Topic: "x", Context: context.Background()}, nil)
	r := &kgo.Record{Topic: "once", Value: []byte("v")} // nil Context: Produce always sets one, the hook copes
	k.hook.OnProduceRecordBuffered(r)
	k.hook.OnProduceRecordUnbuffered(r, nil)
	k.hook.OnProduceRecordUnbuffered(r, errors.New("late"))
	if s := p.span(t, "send once"); s.Status.Code != codes.Unset {
		t.Errorf("status = %v", s.Status)
	}
	if got := len(p.exp.GetSpans()); got != 1 {
		t.Errorf("spans = %d", got)
	}
}

func TestContainedPanic(t *testing.T) {
	// A panic in a hook is recovered and reported once, with its type only.
	diag := captureDiagnostics(t)
	for i := 0; i < 2; i++ {
		func() {
			defer contain("unit")
			panic("secret panic text")
		}()
	}
	out := diag.String()
	if strings.Count(out, "\n") != 1 || !strings.Contains(out, "site=unit") || strings.Contains(out, "secret panic text") {
		t.Errorf("diagnostics = %q", out)
	}
	if spanName(opProcess, "") != "process" {
		t.Error("a span without a destination is not named by its operation")
	}
	if got := errorType(nil); got != errorTypeOther {
		t.Errorf("errorType(nil) = %q", got)
	}
}

// ── secrets, scope, module ───────────────────────────────────────────────

func TestNoSecretsInTelemetry(t *testing.T) {
	// MQ18, design MQ-D18: SASL credentials, header values and payloads never
	// reach a span, a metric, a record or a diagnostics line.
	useW3C(t)
	diag := captureDiagnostics(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	k := p.kafka(t)
	cl, err := kgo.NewClient(append([]kgo.Opt{
		kgo.SeedBrokers("127.0.0.1:1"), kgo.ClientID("client-1"),
		kgo.SASL(plain.Auth{User: "kafka-secret-user", Pass: "kafka-secret-pass"}.AsMechanism()),
	}, k.ClientOpts()...)...)
	if err != nil {
		t.Fatal(err)
	}
	cl.Close()
	r := &kgo.Record{Topic: "s", Key: []byte("kafka-secret-key"), Value: []byte("kafka-secret-payload"), Context: context.Background(),
		Headers: []kgo.RecordHeader{{Key: "x-secret", Value: []byte("kafka-secret-header")}}}
	recs := captureRecords(t, func() {
		sendRecord(k, r, 0, 1, nil)
		_ = k.Process(context.Background(), consumed(r), func(context.Context) error { return errors.New("handler failure") })
		sendRecord(k, &kgo.Record{Topic: "s", Value: []byte("kafka-secret-payload"), Context: context.Background()}, 0, 0, kerr.MessageTooLarge)
	})
	var dump strings.Builder
	for _, s := range p.exp.GetSpans() {
		fmt.Fprintf(&dump, "%s %v %v %v\n", s.Name, s.Attributes, s.Status, s.Events)
	}
	for name, m := range p.metrics(t) {
		fmt.Fprintf(&dump, "%s %+v\n", name, m.Data)
	}
	fmt.Fprintf(&dump, "%v\n%s", recs, diag.String())
	if strings.Contains(dump.String(), "kafka-secret") {
		t.Errorf("telemetry carries a secret:\n%s", dump.String())
	}
	if len(recs) != 1 {
		t.Errorf("records = %d", len(recs))
	}
}

func TestSemconvKeysAndScope(t *testing.T) {
	// MQ3, MQ16, design MQ-D4: the keys are those of semantic conventions
	// v1.45.0, the schema URL is 1.45.0, the scope name is the shared one.
	if semconv.SchemaURL != "https://opentelemetry.io/schemas/1.45.0" {
		t.Errorf("schema URL = %s", semconv.SchemaURL)
	}
	if ScopeName != "StaffOps.OtelHelper.Kafka" {
		t.Errorf("ScopeName = %s", ScopeName)
	}
	for key, want := range map[attribute.Key]string{
		semconv.MessagingSystemNameKey:             "messaging.system.name",
		semconv.MessagingOperationNameKey:          "messaging.operation.name",
		semconv.MessagingOperationTypeKey:          "messaging.operation.type",
		semconv.MessagingDestinationNameKey:        "messaging.destination.name",
		semconv.MessagingDestinationTemplateKey:    "messaging.destination.template",
		semconv.MessagingDestinationPartitionIDKey: "messaging.destination.partition.id",
		semconv.MessagingConsumerGroupNameKey:      "messaging.consumer.group.name",
		semconv.MessagingClientIDKey:               "messaging.client.id",
		semconv.KafkaOffsetKey:                     "kafka.offset",
		semconv.KafkaMessageKeyKey:                 "kafka.message.key",
		semconv.KafkaMessageTombstoneKey:           "kafka.message.tombstone",
	} {
		if string(key) != want {
			t.Errorf("key %s, want %s", key, want)
		}
	}
	if len(durationBuckets) != 14 || durationBuckets[0] != 0.005 || durationBuckets[13] != 10 {
		t.Errorf("buckets = %v", durationBuckets)
	}
	// A meter that cannot create instruments: no panic, one line.
	diag := captureDiagnostics(t)
	_ = newInstruments(failingMeter{sdkmetric.NewMeterProvider().Meter("x")})
	if !strings.Contains(diag.String(), "could not be created") {
		t.Errorf("diagnostics = %q", diag.String())
	}
}

// failingMeter fails every synchronous instrument it is asked for.
type failingMeter struct{ metric.Meter }

func (failingMeter) Float64Histogram(string, ...metric.Float64HistogramOption) (metric.Float64Histogram, error) {
	return nil, errors.New("no histogram")
}

func (failingMeter) Int64Counter(string, ...metric.Int64CounterOption) (metric.Int64Counter, error) {
	return nil, errors.New("no counter")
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
	if m == nil {
		t.Fatal("go.mod requires no core")
	}
	if string(m[1]) != Version {
		t.Errorf("Version = %q, go.mod requires core v%s", Version, m[1])
	}
}

func TestCoreDoesNotRequireAKafkaClient(t *testing.T) {
	// MQ1: the core module requires no Kafka client; only this opt-in module
	// does, and spans appear only through its hooks and Process.
	data, err := os.ReadFile(filepath.Join("..", "..", "go.mod"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(data), "franz-go") || strings.Contains(string(data), "kafka") {
		t.Error("the core go.mod requires a Kafka module")
	}
}

// TestInjectHeadersDropsStaleTracestate: a tracestate the application set for
// another trace does not survive next to the new traceparent (W3C ties the two).
func TestInjectHeadersDropsStaleTracestate(t *testing.T) {
	useW3C(t)
	sc := trace.NewSpanContext(trace.SpanContextConfig{
		TraceID:    trace.TraceID{1},
		SpanID:     trace.SpanID{2},
		TraceFlags: trace.FlagsSampled,
	})
	ctx := trace.ContextWithSpanContext(context.Background(), sc)
	r := &kgo.Record{Headers: []kgo.RecordHeader{
		{Key: "tracestate", Value: []byte("vendor=stale")},
		{Key: "app", Value: []byte("kept")},
	}}
	injectHeaders(ctx, r)
	var keys []string
	for _, h := range r.Headers {
		keys = append(keys, h.Key)
		if h.Key == "tracestate" {
			t.Fatalf("stale tracestate kept: %q", h.Value)
		}
	}
	if len(keys) != 2 || keys[0] != "app" || keys[1] != "traceparent" {
		t.Fatalf("headers = %v, want [app traceparent]", keys)
	}
}
