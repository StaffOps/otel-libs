package otelkafka

// The Go runner of the kafka_message parity cases (parity/README.md
// "Messaging cases", design MQ-D21 of specs/messaging-instrumentation, task
// MX5). The core runner (go/parity_test.go) validates these cases and skips
// them, so the core never requires franz-go; this runner reads the same
// fixture and runs each case against the broker of PARITY_KAFKA_BOOTSTRAP,
// one at a time, through paritytest.RunBrokerCases (the gate, the shared go
// status, strict xfail). Readers: the spans through a processor on the
// helper's SDK TracerProvider (start order); the failure records from the
// helper's stdout JSON channel (no logs exporter is configured), selected by
// messaging.system.name; the metrics from a MeterProvider with a manual
// reader passed by WithMeterProvider; the diagnostics from this package's
// diagnostics channel.

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/propagation"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"

	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/internal/paritytest"
)

// Broker objects and fixed values of parity/README.md "Messaging cases".
const (
	parityTopic       = "parity.messages"
	paritySmall       = "parity.small"
	parityGroup       = "parity-group"
	parityClientID    = "parity-client"
	parityStoredTP    = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
	parityStoredSpan  = "b7ad6b7169203331"
	parityDecoyTP     = "00-11111111111111111111111111111111-2222222222222222-01"
	parityExtraTrace  = "0af7651916cd43dd8448eb211c8031a0"
	parityMalformedTP = "00-parity-not-a-traceparent-01"
)

func parityFixturePath() string {
	if p := os.Getenv("PARITY_CASES"); p != "" {
		return p
	}
	return filepath.Join("..", "..", "..", "parity", "cases.json")
}

func TestKafkaParity(t *testing.T) {
	// Every kafka_message case with the shared go status, against a
	// real broker.
	cases, err := paritytest.Load(parityFixturePath())
	if err != nil {
		t.Fatal(err)
	}
	paritytest.RunBrokerCases(t, cases, "kafka_message", runKafkaCase)
}

// spanRecorder keeps the spans in start order.
type spanRecorder struct {
	mu    sync.Mutex
	spans []sdktrace.ReadWriteSpan
}

func (r *spanRecorder) OnStart(_ context.Context, s sdktrace.ReadWriteSpan) {
	r.mu.Lock()
	r.spans = append(r.spans, s)
	r.mu.Unlock()
}
func (r *spanRecorder) OnEnd(sdktrace.ReadOnlySpan)      {}
func (r *spanRecorder) Shutdown(context.Context) error   { return nil }
func (r *spanRecorder) ForceFlush(context.Context) error { return nil }

// scoped are the spans of this package's scope, in start order.
func (r *spanRecorder) scoped() []sdktrace.ReadWriteSpan {
	r.mu.Lock()
	defer r.mu.Unlock()
	var out []sdktrace.ReadWriteSpan
	for _, s := range r.spans {
		if s.InstrumentationScope().Name == ScopeName {
			out = append(out, s)
		}
	}
	return out
}

// kafkaCaseRun is the state of one case.
type kafkaCaseRun struct {
	c        paritytest.Case
	addr     string
	host     string
	port     int
	admin    *kgo.Client
	producer *kgo.Client
	kCons    *Kafka
	parent   trace.Span
	consumer trace.Span
	// what the process step saw
	headers    []string
	processed  bool
	baggageVal string
	hasBaggage bool
}

// runKafkaCase runs one case in the order of parity/README.md and returns its
// snapshot, or an adapter error.
func runKafkaCase(t *testing.T, c paritytest.Case, addr string) (map[string]any, string) {
	if len(c.Code) > 0 {
		return nil, "unsupported code key(s) " + strings.Join(paritytest.SortedKeys(c.Code), ", ")
	}
	host, port, ok := parseSeed(addr)
	if !ok {
		return nil, "PARITY_KAFKA_BOOTSTRAP is not host:port"
	}
	r := &kafkaCaseRun{c: c, addr: addr, host: host, port: port}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()

	// (1) Broker objects, with a client the helper does not instrument.
	var err error
	r.admin, err = kgo.NewClient(kgo.SeedBrokers(addr), kgo.ProducerBatchCompression(kgo.NoCompression()))
	if err != nil {
		return nil, "admin client: " + err.Error()
	}
	defer r.admin.Close()
	if err := createTopics(ctx, r.admin, topicSpec{name: parityTopic},
		topicSpec{name: paritySmall, configs: map[string]string{"max.message.bytes": smallTopicMaxBytes}}); err != nil {
		return nil, "topics: " + err.Error()
	}

	// (2) The helper with the case's environment, then the package.
	isolateEnv(t, c.Env)
	diag := captureDiagnostics(t)
	shutdown, err := otelhelper.Setup(ctx)
	if err != nil {
		return nil, "Setup: " + err.Error()
	}
	defer func() {
		sctx, scancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer scancel()
		_ = shutdown(sctx)
	}()
	tp, ok := otelhelper.SDKTracerProvider()
	if !ok {
		return nil, "span reader: SDKTracerProvider() found no SDK provider"
	}
	rec := &spanRecorder{}
	tp.RegisterSpanProcessor(rec)
	defer tp.UnregisterSpanProcessor(rec)
	reader := sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	defer func() { _ = mp.Shutdown(context.Background()) }()
	opts := []Option{WithMeterProvider(mp)}
	if c.Input["key_option"] == true {
		opts = append(opts, WithMessageKey())
	}
	if tmpl, _ := c.Input["template"].(string); tmpl != "" {
		opts = append(opts, WithDestinationTemplate(func(string) string { return tmpl }))
	}
	kProd, err := New(opts...)
	if err != nil {
		return nil, "New: " + err.Error()
	}
	if r.kCons, err = New(opts...); err != nil {
		return nil, "New: " + err.Error()
	}
	prodOpts := []kgo.Opt{kgo.SeedBrokers(addr), kgo.ClientID(parityClientID), kgo.ProducerBatchCompression(kgo.NoCompression())}
	if c.Input["no_ack"] == true {
		// acks=0 (MX14): franz-go needs idempotent writes off for it.
		prodOpts = append(prodOpts, kgo.RequiredAcks(kgo.NoAck()), kgo.DisableIdempotentWrite())
	}
	r.producer, err = kgo.NewClient(append(prodOpts, kProd.ClientOpts()...)...)
	if err != nil {
		return nil, "producer: " + err.Error()
	}
	defer r.producer.Close()

	// (3) The scenario, its records on stdout.
	stop, err := captureStdout()
	if err != nil {
		return nil, "stdout capture: " + err.Error()
	}
	scenarioErr := r.scenario(ctx)
	_ = tp.ForceFlush(ctx)
	out := stop()
	if scenarioErr != "" {
		return nil, scenarioErr
	}
	// (4) The snapshot.
	return r.snapshot(rec.scoped(), reader, out, diag.String()), ""
}

// isolateEnv removes the OTel and helper variables of the parent environment
// and sets the case's (restored when the test ends), as the core's childEnv.
func isolateEnv(t *testing.T, env map[string]string) {
	for _, kv := range os.Environ() {
		k, _, _ := strings.Cut(kv, "=")
		if strings.HasPrefix(k, "OTEL_") || k == "SERVICE_NAME" || k == "ENVIRONMENT" {
			t.Setenv(k, "")
			_ = os.Unsetenv(k)
		}
	}
	t.Setenv("OTEL_HELPER_METRICS_PORT", "0") // never bind :9464 in tests
	for k, v := range env {
		t.Setenv(k, v)
	}
}

// ── step 3: scenarios ────────────────────────────────────────────────────

// appContext is the context of the sends: the baggage parity=1 and the span
// parity-parent, unless parent is none.
func (r *kafkaCaseRun) appContext(ctx context.Context) context.Context {
	m, _ := baggage.NewMemberRaw("parity", "1")
	b, _ := baggage.New(m)
	ctx = baggage.ContextWithBaggage(ctx, b)
	if r.c.Input["parent"] == "none" {
		return ctx
	}
	ctx, r.parent = otel.Tracer("parity.app").Start(ctx, "parity-parent")
	return ctx
}

func (r *kafkaCaseRun) endParent() {
	if r.parent != nil {
		r.parent.End()
	}
}

// record is a record of the case: the header x-parity-app, the sentinels, the
// decoy traceparent, the key.
func (r *kafkaCaseRun) record(topic string, value []byte) *kgo.Record {
	rec := &kgo.Record{Topic: topic, Value: value, Headers: []kgo.RecordHeader{{Key: "x-parity-app", Value: []byte("1")}}}
	if r.c.Input["sentinels"] == true {
		rec.Headers = append(rec.Headers, kgo.RecordHeader{Key: "x-parity-secret", Value: []byte("parity-secret-header")})
	}
	if r.c.Input["preset_traceparent"] == true {
		rec.Headers = append(rec.Headers, kgo.RecordHeader{Key: "traceparent", Value: []byte(parityDecoyTP)})
	}
	if key, ok := r.c.Input["message_key"].(string); ok {
		rec.Key = []byte(key)
	}
	return rec
}

func (r *kafkaCaseRun) payload() []byte {
	if r.c.Input["tombstone"] == true {
		return nil // a null value (MX14: kafka.message.tombstone)
	}
	if r.c.Input["sentinels"] == true {
		return []byte("parity-secret-payload")
	}
	return []byte("parity-message")
}

// storedMap is the outbox map of stored_context (default valid).
func (r *kafkaCaseRun) storedMap() map[string]string {
	switch r.c.Input["stored_context"] {
	case "missing_traceparent":
		return map[string]string{"baggage": "parity=stored"}
	case "malformed_traceparent":
		return map[string]string{"traceparent": parityMalformedTP}
	}
	return map[string]string{"traceparent": parityStoredTP, "baggage": "parity=stored"}
}

// extraLinks are the extra_links valid links, then one invalid link.
func (r *kafkaCaseRun) extraLinks() []trace.Link {
	n, _ := r.c.Input["extra_links"].(float64)
	if n <= 0 {
		return nil
	}
	tid, _ := trace.TraceIDFromHex(parityExtraTrace)
	var links []trace.Link
	for i := 0; i < int(n); i++ {
		sid, _ := trace.SpanIDFromHex(fmt.Sprintf("e%015x", i+1))
		links = append(links, trace.Link{SpanContext: trace.NewSpanContext(trace.SpanContextConfig{
			TraceID: tid, SpanID: sid, TraceFlags: trace.FlagsSampled, Remote: true})})
	}
	return append(links, trace.Link{})
}

// scenario runs the calls of the case's scenario; the sends' own errors are
// the telemetry under test, not adapter errors.
func (r *kafkaCaseRun) scenario(ctx context.Context) string {
	in := r.c.Input
	appCtx := r.appContext(ctx)
	sendCtx := appCtx
	if links := r.extraLinks(); len(links) > 0 {
		sendCtx = WithSendLinks(sendCtx, links...)
	}
	switch sc, _ := in["scenario"].(string); sc {
	case "send_then_process", "handler_failure", "outbox_relay":
		if sc == "outbox_relay" {
			sendCtx = WithOutbox(sendCtx, r.storedMap())
		}
		var sent *kgo.Record
		var err error
		if in["duplicate_traceparent"] == true {
			sent, err = r.sendDuplicate(appCtx)
		} else {
			sent, err = r.producer.ProduceSync(sendCtx, r.record(parityTopic, r.payload())).First()
		}
		r.endParent()
		if err != nil {
			return "send: " + err.Error()
		}
		return r.process(ctx, sent)
	case "send_fire_and_forget":
		topic, value := parityTopic, r.payload()
		if in["oversize"] == true {
			topic, value = paritySmall, randomBytes(2048)
		}
		done := make(chan struct{})
		r.producer.Produce(sendCtx, r.record(topic, value), func(*kgo.Record, error) { close(done) })
		select {
		case <-done:
		case <-ctx.Done():
			r.endParent()
			return "fire-and-forget: the promise was not called"
		}
		r.endParent()
	case "broker_failure":
		_, _ = r.producer.ProduceSync(sendCtx, r.record(paritySmall, randomBytes(2048))).First()
		r.endParent()
	default:
		r.endParent()
		return fmt.Sprintf("unsupported scenario %v", in["scenario"])
	}
	return ""
}

// sendDuplicate sends, with the uninstrumented client, a record whose
// traceparent header is there twice: the decoy first, parity-parent last.
func (r *kafkaCaseRun) sendDuplicate(appCtx context.Context) (*kgo.Record, error) {
	m := propagation.MapCarrier{}
	propagation.TraceContext{}.Inject(appCtx, m)
	rec := r.record(parityTopic, r.payload())
	rec.Headers = append(rec.Headers,
		kgo.RecordHeader{Key: "traceparent", Value: []byte(parityDecoyTP)},
		kgo.RecordHeader{Key: "traceparent", Value: []byte(m["traceparent"])})
	return r.admin.ProduceSync(context.Background(), rec).First()
}

// parityHandlerError is the handler failure with the case's D15 override type.
type parityHandlerError struct{ typ string }

func (e parityHandlerError) Error() string     { return "parity handler failure" }
func (e parityHandlerError) ErrorType() string { return e.typ }

// process receives sent with a group consumer of parity-group and hands it to
// Process, inside parity-consumer with process_parent consumer.
func (r *kafkaCaseRun) process(ctx context.Context, sent *kgo.Record) string {
	cons, err := kgo.NewClient(append([]kgo.Opt{kgo.SeedBrokers(r.addr), kgo.ClientID(parityClientID),
		kgo.ConsumerGroup(parityGroup), kgo.ConsumeTopics(sent.Topic),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()), kgo.DisableAutoCommit(),
		kgo.FetchMaxWait(250 * time.Millisecond)}, r.kCons.ClientOpts()...)...)
	if err != nil {
		return "consumer: " + err.Error()
	}
	defer cons.Close()
	got, err := pollRecord(ctx, cons, sent.Partition, sent.Offset)
	if err != nil {
		return "consume: " + err.Error()
	}
	for _, h := range got.Headers {
		r.headers = append(r.headers, h.Key)
	}
	sort.Strings(r.headers)
	r.processed = true

	procCtx := context.Background()
	if r.c.Input["process_parent"] == "consumer" {
		procCtx, r.consumer = otel.Tracer("parity.app").Start(procCtx, "parity-consumer")
	}
	var popts []ProcessOption
	if r.c.Input["link_only"] == true {
		popts = append(popts, LinkOnly())
	}
	if links := r.extraLinks(); len(links) > 0 {
		popts = append(popts, WithLinks(links...))
	}
	_ = r.kCons.Process(procCtx, got, func(hctx context.Context) error {
		if m := baggage.FromContext(hctx).Member("parity"); m.Key() != "" {
			r.baggageVal, r.hasBaggage = m.Value(), true
		}
		if r.c.Input["scenario"] != "handler_failure" {
			return nil
		}
		if r.c.Input["handler_error"] == "cancelled" {
			return context.Canceled
		}
		typ, _ := r.c.Input["error_type"].(string)
		return parityHandlerError{typ: typ}
	}, popts...)
	if r.consumer != nil {
		r.consumer.End()
	}
	return ""
}

// ── step 4: snapshot ─────────────────────────────────────────────────────

// snapshot builds the snapshot fields of parity/README.md "Messaging cases".
func (r *kafkaCaseRun) snapshot(spans []sdktrace.ReadWriteSpan, reader *sdkmetric.ManualReader, stdout, diagnostics string) map[string]any {
	index := map[trace.SpanID]int{}
	for i, s := range spans {
		index[s.SpanContext().SpanID()] = i
	}
	extras := map[string]string{}
	for i := 0; i < 16; i++ {
		extras[fmt.Sprintf("e%015x", i+1)] = "extra:" + strconv.Itoa(i)
	}
	ref := func(id trace.SpanID, named string) string {
		switch {
		case !id.IsValid():
			return named
		case r.parent != nil && id == r.parent.SpanContext().SpanID():
			return "app"
		case r.consumer != nil && id == r.consumer.SpanContext().SpanID():
			return "consumer"
		case id.String() == parityStoredSpan:
			return "stored"
		}
		if i, ok := index[id]; ok {
			return "span:" + strconv.Itoa(i)
		}
		if e, ok := extras[id.String()]; ok {
			return e
		}
		return "other"
	}
	hexRef := func(h string) string {
		b, err := hex.DecodeString(h)
		if err != nil || len(b) != 8 {
			return "none"
		}
		var id trace.SpanID
		copy(id[:], b)
		return ref(id, "none")
	}
	attrMap := func(kvs []attribute.KeyValue) map[string]any {
		m := map[string]any{}
		for _, kv := range kvs {
			m[string(kv.Key)] = kv.Value.AsInterface()
		}
		return m
	}

	names := []any{}
	spanMap := map[string]any{}
	var dumpSpans []any
	for i, s := range spans {
		names = append(names, s.Name())
		attrs := attrMap(s.Attributes())
		eventNames := []any{}
		var events []any
		for _, e := range s.Events() {
			eventNames = append(eventNames, e.Name)
			events = append(events, map[string]any{"name": e.Name, "attributes": attrMap(e.Attributes)})
		}
		links := []any{}
		for _, l := range s.Links() {
			links = append(links, ref(l.SpanContext.SpanID(), "other"))
		}
		spanMap[strconv.Itoa(i)] = map[string]any{
			"name":               s.Name(),
			"kind":               strings.ToUpper(s.SpanKind().String()),
			"scope":              s.InstrumentationScope().Name,
			"schema_url":         s.InstrumentationScope().SchemaURL,
			"status":             strings.ToUpper(s.Status().Code.String()),
			"status_description": s.Status().Description,
			"server_address":     r.serverAddressField(attrs),
			"attributes":         attrs,
			"event_names":        eventNames,
			"links":              links,
			"parent":             ref(s.Parent().SpanID(), "root"),
		}
		dumpSpans = append(dumpSpans, map[string]any{"name": s.Name(), "attributes": attrs,
			"status_description": s.Status().Description, "events": events})
	}
	snap := map[string]any{"span_names": names, "spans": spanMap}

	records, dumpRecords := r.records(stdout, hexRef)
	snap["records"] = records
	snap["record_count"] = len(records)
	metrics, dumpMetrics := r.metrics(reader, hexRef)
	snap["metrics"] = metrics
	if r.processed {
		headers := []any{}
		for _, h := range r.headers {
			headers = append(headers, h)
		}
		snap["message_headers"] = headers
	}
	if r.hasBaggage {
		snap["handler_baggage"] = r.baggageVal
	}
	snap["diagnostics"] = diagnostics
	snap["helper_log"] = diagnostics
	dump, err := json.Marshal(map[string]any{"spans": dumpSpans, "records": dumpRecords, "metrics": dumpMetrics,
		"diagnostics": diagnostics, "console": stdout})
	if err != nil {
		return map[string]any{"error": "dump: " + err.Error()}
	}
	snap["dump"] = string(dump)

	// The matcher compares JSON values: numbers become float64.
	raw, err := json.Marshal(snap)
	if err != nil {
		return map[string]any{"error": "snapshot: " + err.Error()}
	}
	var out map[string]any
	if err := json.Unmarshal(raw, &out); err != nil {
		return map[string]any{"error": "snapshot: " + err.Error()}
	}
	return out
}

// serverAddressField is configured when server.address and server.port are
// the host and port of the gate's address.
func (r *kafkaCaseRun) serverAddressField(attrs map[string]any) string {
	addr, ok := attrs["server.address"]
	switch {
	case !ok:
		return "absent"
	case addr == r.host && attrs["server.port"] == int64(r.port):
		return "configured"
	}
	return "other"
}

// records reads the helper's stdout JSON failure records of Kafka spans.
func (r *kafkaCaseRun) records(stdout string, spanRef func(string) string) (map[string]any, []any) {
	out := map[string]any{}
	var dump []any
	sc := bufio.NewScanner(strings.NewReader(stdout))
	sc.Buffer(make([]byte, 0, 64*1024), 16*1024*1024)
	for sc.Scan() {
		var line map[string]any
		if json.Unmarshal(sc.Bytes(), &line) != nil || line["messaging.system.name"] != systemKafka {
			continue
		}
		attrs := map[string]any{}
		for k, v := range line {
			switch k {
			case "time", "level", "msg", "logger", "trace_id", "span_id":
			default:
				attrs[k] = v
			}
		}
		ctxRef := "none"
		if id, ok := line["span_id"].(string); ok {
			ctxRef = spanRef(id)
		}
		out[strconv.Itoa(len(out))] = map[string]any{
			"severity":   line["level"],
			"body":       line["msg"],
			"attributes": attrs,
			"context":    ctxRef,
		}
		dump = append(dump, map[string]any{"body": line["msg"], "attributes": attrs})
	}
	return out, dump
}

// metrics reads the instruments of this package's scope.
func (r *kafkaCaseRun) metrics(reader *sdkmetric.ManualReader, spanRef func(string) string) (map[string]any, []any) {
	out := map[string]any{}
	var dump []any
	var rm metricdata.ResourceMetrics
	if err := reader.Collect(context.Background(), &rm); err != nil {
		return map[string]any{"error": err.Error()}, nil
	}
	type series struct {
		key   string
		value map[string]any
	}
	for _, sm := range rm.ScopeMetrics {
		if sm.Scope.Name != ScopeName {
			continue
		}
		for _, m := range sm.Metrics {
			var list []series
			var total float64
			add := func(set attribute.Set, count float64, spanID []byte) {
				attrs := map[string]any{}
				var parts []string
				for _, kv := range set.ToSlice() {
					attrs[string(kv.Key)] = kv.Value.AsInterface()
					parts = append(parts, fmt.Sprintf("%s=%v", kv.Key, kv.Value.Emit()))
				}
				sort.Strings(parts)
				exemplar := "none"
				if len(spanID) == 8 {
					exemplar = spanRef(hex.EncodeToString(spanID))
				}
				total += count
				list = append(list, series{key: strings.Join(parts, "\x00"), value: map[string]any{
					"attributes":     attrs,
					"count":          count,
					"server_address": r.serverAddressField(attrs),
					"exemplar":       exemplar,
				}})
				dump = append(dump, attrs)
			}
			switch d := m.Data.(type) {
			case metricdata.Histogram[float64]:
				for _, dp := range d.DataPoints {
					var sid []byte
					if len(dp.Exemplars) > 0 {
						sid = dp.Exemplars[0].SpanID
					}
					add(dp.Attributes, float64(dp.Count), sid)
				}
			case metricdata.Sum[int64]:
				for _, dp := range d.DataPoints {
					var sid []byte
					if len(dp.Exemplars) > 0 {
						sid = dp.Exemplars[0].SpanID
					}
					add(dp.Attributes, float64(dp.Value), sid)
				}
			default:
				continue
			}
			if len(list) == 0 {
				continue
			}
			sort.Slice(list, func(i, j int) bool { return list[i].key < list[j].key })
			ser := map[string]any{}
			for i, s := range list {
				ser[strconv.Itoa(i)] = s.value
			}
			out[m.Name] = map[string]any{"scope": sm.Scope.Name, "schema_url": sm.Scope.SchemaURL, "unit": m.Unit,
				"count": total, "series": ser}
		}
	}
	return out, dump
}
