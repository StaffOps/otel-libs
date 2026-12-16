package otelrabbitmq

// The Go runner of the amqp_message parity cases (parity/README.md
// "Messaging cases", design MQ-D21 of specs/messaging-instrumentation, task
// MX6). The core runner (go/parity_test.go) validates these cases and skips
// them, so the core never requires the client; this runner reads the same
// fixture and runs each case through paritytest.RunBrokerCases (the gate, the
// shared go status, strict xfail, one case at a time) against the broker of
// PARITY_RABBITMQ_URI. Readers: the spans through a processor on the helper's
// SDK TracerProvider (start order); the records from the helper's stdout JSON
// channel (no logs exporter is configured, so a record takes that channel, its
// scope in the logger field); the metrics from a MeterProvider with a manual
// reader passed with WithMeterProvider (an SDK MeterProvider's readers are
// fixed when it is built), collected once; the diagnostics from this
// package's diagLogger.

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	amqp "github.com/rabbitmq/amqp091-go"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/baggage"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"

	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/internal/paritytest"
)

const (
	parityExchange   = "parity.exchange"
	parityQueue      = "parity.queue"
	parityKey        = "parity.key"
	parityReject     = "parity.reject"
	parityUnbound    = "parity.unbound" // a direct exchange never bound (MX22)
	parityDLQ        = "parity.dlq"
	parityMissing    = "parity.missing"
	parityTemporary  = "parity.temporary"
	parityStoredTP   = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
	parityStoredSpan = "b7ad6b7169203331"
	parityDecoyTP    = "00-11111111111111111111111111111111-2222222222222222-01"
	parityExtraTrace = "0af7651916cd43dd8448eb211c8031a0"
)

func parityFixturePath() string {
	if p := os.Getenv("PARITY_CASES"); p != "" {
		return p
	}
	return filepath.Join("..", "..", "..", "parity", "cases.json")
}

// TestRabbitMQParity runs every amqp_message case with the shared go status.
func TestRabbitMQParity(t *testing.T) {
	cases, err := paritytest.Load(parityFixturePath())
	if err != nil {
		t.Fatal(err)
	}
	paritytest.RunBrokerCases(t, cases, "amqp_message", runAMQPCase)
}

// spanRecorder keeps the spans in start order and counts the ended ones.
type spanRecorder struct {
	mu    sync.Mutex
	spans []sdktrace.ReadWriteSpan
	ended map[trace.SpanID]bool
}

func (r *spanRecorder) OnStart(_ context.Context, s sdktrace.ReadWriteSpan) {
	r.mu.Lock()
	r.spans = append(r.spans, s)
	r.mu.Unlock()
}

func (r *spanRecorder) OnEnd(s sdktrace.ReadOnlySpan) {
	r.mu.Lock()
	r.ended[s.SpanContext().SpanID()] = true
	r.mu.Unlock()
}
func (r *spanRecorder) Shutdown(context.Context) error   { return nil }
func (r *spanRecorder) ForceFlush(context.Context) error { return nil }

// pkgSpans are the spans of this package's scope, in start order.
func (r *spanRecorder) pkgSpans() []sdktrace.ReadWriteSpan {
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

// waitEnded waits until every package span started so far has ended (a
// deferred-confirm span ends on the watcher goroutine).
func (r *spanRecorder) waitEnded(d time.Duration) bool {
	deadline := time.Now().Add(d)
	for {
		all := true
		spans := r.pkgSpans()
		r.mu.Lock()
		for _, s := range spans {
			if !r.ended[s.SpanContext().SpanID()] {
				all = false
			}
		}
		r.mu.Unlock()
		if all {
			return true
		}
		if time.Now().After(deadline) {
			return false
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// parityError is the handler's failure, with its D15 override type.
type parityError struct{ typ, msg string }

func (e parityError) Error() string     { return e.msg }
func (e parityError) ErrorType() string { return e.typ }

// amqpCaseRun is the state of one case.
type amqpCaseRun struct {
	c        paritytest.Case
	uri      string
	host     string
	port     int64
	inst     *Instrumentation
	conn     *amqp.Connection
	admin    *amqp.Channel
	rec      *spanRecorder
	reader   *sdkmetric.ManualReader
	parent   trace.Span
	consumer trace.Span
	extra    []trace.Link
	headers  []any
	baggage  *string
	gauge    *QueueDepth
}

func (r *amqpCaseRun) str(key, def string) string {
	if v, ok := r.c.Input[key].(string); ok {
		return v
	}
	return def
}

func (r *amqpCaseRun) flag(key string) bool {
	v, _ := r.c.Input[key].(bool)
	return v
}

// runAMQPCase runs one case in the order of parity/README.md and returns its
// snapshot, or an adapter error.
func runAMQPCase(t *testing.T, c paritytest.Case, uri string) (map[string]any, string) {
	if len(c.Code) > 0 {
		return nil, "unsupported code key(s) " + strings.Join(paritytest.SortedKeys(c.Code), ", ")
	}
	u, err := url.Parse(uri)
	if err != nil {
		return nil, "PARITY_RABBITMQ_URI does not parse"
	}
	port := int64(5672)
	if u.Port() != "" {
		port, _ = strconv.ParseInt(u.Port(), 10, 64)
	}
	r := &amqpCaseRun{c: c, uri: uri, host: u.Hostname(), port: port}
	ctx := context.Background()

	// (1) Broker objects, with a connection the helper does not instrument.
	adminConn, err := amqp.Dial(uri)
	if err != nil {
		return nil, "admin connection: " + err.Error()
	}
	defer func() { _ = adminConn.Close() }()
	if msg := r.setupBroker(adminConn); msg != "" {
		return nil, msg
	}

	// (2) The helper with the case's environment, the package.
	isolateEnv(t, c.Env)
	shutdown, err := otelhelper.Setup(ctx)
	if err != nil {
		return nil, "Setup: " + err.Error()
	}
	defer func() {
		sctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = shutdown(sctx)
	}()
	tp, ok := otelhelper.SDKTracerProvider()
	if !ok {
		return nil, "span reader: SDKTracerProvider() found no SDK provider"
	}
	r.rec = &spanRecorder{ended: map[trace.SpanID]bool{}}
	tp.RegisterSpanProcessor(r.rec)
	defer tp.UnregisterSpanProcessor(r.rec)
	r.reader = sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(r.reader))
	defer func() { _ = mp.Shutdown(context.Background()) }()
	diag := &syncBuffer{}
	prevDiag := diagLogger
	diagLogger = slog.New(slog.NewTextHandler(diag, &slog.HandlerOptions{Level: slog.LevelDebug}))
	defer func() { diagLogger = prevDiag }()
	resetOutboxReasons(t)
	r.conn, r.inst, err = Dial(uri, WithMeterProvider(mp))
	if err != nil {
		return nil, "Dial: " + err.Error()
	}
	defer func() { _ = r.conn.Close() }()
	for i := 0; i < intInput(c.Input["extra_links"]); i++ {
		sid := fmt.Sprintf("e%015x", i+1)
		r.extra = append(r.extra, trace.Link{SpanContext: remoteParent(t, parityExtraTrace, sid)})
	}

	// (3) The scenario, its records on stdout.
	stop, err := captureStdout()
	if err != nil {
		return nil, "stdout capture: " + err.Error()
	}
	scenarioErr := r.scenario(ctx)
	if !r.rec.waitEnded(10 * time.Second) {
		scenarioErr = "a span of the package did not end"
	}
	_ = tp.ForceFlush(ctx)
	if scenarioErr != "" {
		_ = stop()
		return nil, scenarioErr
	}
	snap := r.snapshot(stop, diag)
	if r.gauge != nil {
		_ = r.gauge.Unregister()
	}
	return snap, ""
}

func intInput(v any) int {
	switch n := v.(type) {
	case float64:
		return int(n)
	case json.Number:
		i, _ := n.Int64()
		return int(i)
	}
	return 0
}

// setupBroker creates the missing broker objects (a passive check first, so
// objects other runners declared are kept) and purges the queues. Queues and
// the exchange are durable, not exclusive, not auto-delete (parity/README.md):
// RabbitMQ 4 deprecates transient non-exclusive queues
// (transient_nonexcl_queues), and the four runners declare them the same way.
func (r *amqpCaseRun) setupBroker(conn *amqp.Connection) string {
	ch, err := conn.Channel()
	if err != nil {
		return "admin channel: " + err.Error()
	}
	ensure := func(passive, declare func(*amqp.Channel) error) error {
		if passive(ch) == nil {
			return nil
		}
		// The 404 closed the channel.
		if ch, err = conn.Channel(); err != nil {
			return err
		}
		return declare(ch)
	}
	steps := []struct {
		passive, declare func(*amqp.Channel) error
	}{
		{func(c *amqp.Channel) error {
			return c.ExchangeDeclarePassive(parityExchange, amqp.ExchangeDirect, false, false, false, false, nil)
		}, func(c *amqp.Channel) error {
			return c.ExchangeDeclare(parityExchange, amqp.ExchangeDirect, true, false, false, false, nil)
		}},
		{func(c *amqp.Channel) error {
			return c.ExchangeDeclarePassive(parityUnbound, amqp.ExchangeDirect, false, false, false, false, nil)
		}, func(c *amqp.Channel) error {
			return c.ExchangeDeclare(parityUnbound, amqp.ExchangeDirect, true, false, false, false, nil)
		}},
	}
	for _, q := range []struct {
		name string
		args amqp.Table
	}{{parityQueue, nil}, {parityReject, amqp.Table{"x-max-length": int32(0), "x-overflow": "reject-publish"}}, {parityDLQ, nil}} {
		q := q
		steps = append(steps, struct {
			passive, declare func(*amqp.Channel) error
		}{func(c *amqp.Channel) error {
			_, err := c.QueueDeclarePassive(q.name, false, false, false, false, nil)
			return err
		}, func(c *amqp.Channel) error {
			_, err := c.QueueDeclare(q.name, true, false, false, false, q.args)
			return err
		}})
	}
	for _, s := range steps {
		if err := ensure(s.passive, s.declare); err != nil {
			return "broker objects: " + err.Error()
		}
	}
	if err := ch.QueueBind(parityQueue, parityKey, parityExchange, false, nil); err != nil {
		return "bind: " + err.Error()
	}
	for _, q := range []string{parityQueue, parityReject, parityDLQ} {
		if _, err := ch.QueuePurge(q, false); err != nil {
			return "purge: " + err.Error()
		}
	}
	r.admin = ch
	return ""
}

// message is the case's message.
func (r *amqpCaseRun) message() amqp.Publishing {
	m := amqp.Publishing{
		Headers:       amqp.Table{"x-parity-app": "1"},
		MessageId:     "parity-message-id",
		CorrelationId: "parity-correlation-id",
		Body:          []byte("parity"),
	}
	if r.flag("sentinels") {
		m.Headers["x-parity-secret"] = "parity-secret-header"
		m.Body = []byte("parity-secret-payload")
	}
	if r.flag("preset_traceparent") {
		m.Headers["traceparent"] = parityDecoyTP
	}
	return m
}

func (r *amqpCaseRun) callOptions() []CallOption {
	var opts []CallOption
	if tmpl := r.str("template", ""); tmpl != "" {
		opts = append(opts, WithDestinationTemplate(tmpl))
	}
	return opts
}

// scenario runs step 3.
func (r *amqpCaseRun) scenario(ctx context.Context) string {
	scenario := r.str("scenario", "")
	if scenario == "queue_depth" {
		return r.queueDepth()
	}
	ch, err := r.conn.Channel()
	if err != nil {
		return "channel: " + err.Error()
	}
	defer func() { _ = ch.Close() }()

	// The queue to process from (declared before the send, on the consuming
	// connection: an exclusive queue belongs to it).
	queue, flags := parityQueue, QueueFlags{}
	exchange, key := parityExchange, parityKey
	if r.str("exchange", "named") == "default" {
		exchange, key = "", parityQueue
	}
	switch r.str("queue", "named") {
	case "anonymous":
		q, err := ch.QueueDeclare("", false, true, true, false, nil)
		if err != nil {
			return "anonymous queue: " + err.Error()
		}
		queue = q.Name
	case "temporary":
		q, err := ch.QueueDeclare(parityTemporary, false, true, true, false, nil)
		if err != nil {
			return "temporary queue: " + err.Error()
		}
		queue, flags = q.Name, QueueFlags{Temporary: true}
	}
	if queue != parityQueue {
		if err := ch.QueueBind(queue, parityKey, parityExchange, false, nil); err != nil {
			return "bind: " + err.Error()
		}
	}
	if exchange == "" {
		// The default exchange routes on the queue name (MX14: an anonymous
		// queue is the RPC-reply pattern).
		key = queue
	}

	// The send, inside parity-parent with the baggage parity=1.
	bag, _ := baggage.Parse("parity=1")
	sendCtx := baggage.ContextWithBaggage(ctx, bag)
	if r.str("parent", "app") != "none" {
		sendCtx, r.parent = otel.Tracer("parity.app").Start(sendCtx, "parity-parent")
	}
	if len(r.extra) > 0 {
		sendCtx = WithSendLinks(sendCtx, append(append([]trace.Link(nil), r.extra...), trace.Link{})...)
	}
	if scenario == "outbox_relay" {
		stored := map[string]string{"traceparent": parityStoredTP, "baggage": "parity=stored"}
		switch r.str("stored_context", "valid") {
		case "missing_traceparent":
			delete(stored, "traceparent")
		case "malformed_traceparent":
			stored["traceparent"] = "00-parity-not-a-traceparent-01"
		}
		sendCtx = WithOutbox(sendCtx, stored)
	}
	var sendErr error
	if scenario == "closed_channel" {
		// A publish on a channel the application closed (MX14): amqp091's
		// ErrClosed, code 504. The error is the telemetry under test.
		closed, err := r.conn.Channel()
		if err != nil {
			return "channel: " + err.Error()
		}
		if err := closed.Close(); err != nil {
			return "close: " + err.Error()
		}
		if err := r.inst.Publish(sendCtx, closed, exchange, key, false, false, r.message(), r.callOptions()...); err == nil {
			sendErr = fmt.Errorf("the publish on a closed channel succeeded")
		}
	} else if scenario == "broker_failure" {
		if err := ch.Confirm(false); err != nil {
			return "confirm: " + err.Error()
		}
		dc, err := r.inst.PublishWithDeferredConfirm(sendCtx, ch, "", parityReject, false, false, r.message(), r.callOptions()...)
		if err == nil && dc != nil {
			<-dc.Done()
		}
		sendErr = err
	} else if scenario == "returned_message" {
		// A mandatory publish to an exchange with no binding (MX22): the
		// broker returns the message (312), then acks it.
		if err := ch.Confirm(false); err != nil {
			return "confirm: " + err.Error()
		}
		dc, err := r.inst.PublishWithDeferredConfirm(sendCtx, ch, parityUnbound, parityKey, true, false, r.message(), r.callOptions()...)
		if err == nil && dc != nil {
			<-dc.Done()
		}
		sendErr = err
	} else {
		sendErr = r.inst.Publish(sendCtx, ch, exchange, key, false, false, r.message(), r.callOptions()...)
	}
	if r.parent != nil {
		r.parent.End()
	}
	if sendErr != nil {
		return "publish: " + sendErr.Error()
	}
	if scenario == "broker_failure" || scenario == "closed_channel" || scenario == "returned_message" {
		return ""
	}
	return r.process(ch, queue, flags)
}

// process receives the message with Consume and hands it to Process.
func (r *amqpCaseRun) process(ch *amqp.Channel, queue string, flags QueueFlags) string {
	deliveries, err := Consume(ch, queue, "parity-consumer", false, false, false, false, nil, WithQueueFlags(flags))
	if err != nil {
		return "consume: " + err.Error()
	}
	defer func() {
		_ = ch.Cancel("parity-consumer", false)
		_ = ch.Close()
		for range deliveries {
		}
	}()
	var d amqp.Delivery
	select {
	case d = <-deliveries:
	case <-time.After(10 * time.Second):
		return "no delivery within 10 s"
	}
	names := make([]string, 0, len(d.Headers))
	for k := range d.Headers {
		names = append(names, k)
	}
	sort.Strings(names)
	for _, n := range names {
		r.headers = append(r.headers, n)
	}

	pctx := context.Background()
	if r.str("process_parent", "none") == "consumer" {
		pctx, r.consumer = otel.Tracer("parity.app").Start(pctx, "parity-consumer")
	}
	opts := r.callOptions()
	if r.flag("link_only") {
		opts = append(opts, LinkOnly())
	}
	if len(r.extra) > 0 {
		opts = append(opts, WithLinks(append(append([]trace.Link(nil), r.extra...), trace.Link{})...))
	}
	scenario := r.str("scenario", "")
	settled := false
	handler := func(hctx context.Context) error {
		if m := baggage.FromContext(hctx).Member("parity"); m.Key() != "" {
			v := m.Value()
			r.baggage = &v
		}
		settlement := r.str("settlement", "")
		if scenario == "nack" && settlement == "" {
			settlement = "nack"
		}
		requeue := r.flag("requeue")
		switch settlement {
		case "nack":
			settled = true
			_ = d.Nack(false, requeue)
		case "reject":
			settled = true
			_ = d.Reject(requeue)
		}
		if scenario != "handler_failure" {
			return nil
		}
		if r.str("handler_error", "exception") == "cancelled" {
			return context.Canceled
		}
		return parityError{typ: r.str("error_type", ""), msg: "parity handler failure"}
	}
	err = r.inst.Process(pctx, d, handler, opts...)
	if r.consumer != nil {
		r.consumer.End()
	}
	if !settled {
		if err != nil {
			_ = d.Nack(false, false)
		} else {
			_ = d.Ack(false)
		}
	}
	return ""
}

// queueDepth publishes three messages to parity.dlq outside the helper and
// registers the gauge; the snapshot's collection reads it.
func (r *amqpCaseRun) queueDepth() string {
	if err := r.admin.Confirm(false); err != nil {
		return "confirm: " + err.Error()
	}
	for n := 0; n < 3; n++ {
		dc, err := r.admin.PublishWithDeferredConfirm("", parityDLQ, false, false, amqp.Publishing{Body: []byte("parity")})
		if err != nil || dc == nil || !dc.Wait() {
			return fmt.Sprintf("seed parity.dlq: %v", err)
		}
	}
	queues := []string{parityDLQ}
	if r.flag("missing_queue") {
		queues = append(queues, parityMissing)
	}
	g, err := r.inst.RegisterQueueDepth(r.conn, queues)
	if err != nil {
		return "RegisterQueueDepth: " + err.Error()
	}
	r.gauge = g
	return ""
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

// captureStdout redirects os.Stdout until stop, which returns what was written.
func captureStdout() (stop func() string, err error) {
	rd, w, err := os.Pipe()
	if err != nil {
		return nil, err
	}
	orig := os.Stdout
	os.Stdout = w
	var buf strings.Builder
	done := make(chan struct{})
	go func() { _, _ = io.Copy(&buf, rd); close(done) }()
	return func() string {
		os.Stdout = orig
		_ = w.Close()
		<-done
		_ = rd.Close()
		return buf.String()
	}, nil
}

// ── step 4: snapshot ─────────────────────────────────────────────────────

func (r *amqpCaseRun) ref(id trace.SpanID, index map[trace.SpanID]int, invalid string) string {
	switch {
	case !id.IsValid():
		return invalid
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
	for i, l := range r.extra {
		if l.SpanContext.SpanID() == id {
			return "extra:" + strconv.Itoa(i)
		}
	}
	return "other"
}

func (r *amqpCaseRun) serverAddress(attrs map[string]any) string {
	v, ok := attrs[string(keyServerAddress)]
	switch {
	case !ok:
		return "absent"
	case v == r.host && attrs[string(keyServerPort)] == r.port:
		return "configured"
	}
	return "other"
}

func (r *amqpCaseRun) snapshot(stop func() string, diag *syncBuffer) map[string]any {
	spans := r.rec.pkgSpans()
	index := map[trace.SpanID]int{}
	for i, s := range spans {
		index[s.SpanContext().SpanID()] = i
	}
	names := []any{}
	spanMap := map[string]any{}
	var dumpSpans []any
	for i, s := range spans {
		names = append(names, s.Name())
		attrs := attrsOf(s.Attributes())
		eventNames := []any{}
		var events []any
		for _, e := range s.Events() {
			eventNames = append(eventNames, e.Name)
			events = append(events, map[string]any{"name": e.Name, "attributes": attrsOf(e.Attributes)})
		}
		links := []any{}
		for _, l := range s.Links() {
			links = append(links, r.ref(l.SpanContext.SpanID(), index, "other"))
		}
		spanMap[strconv.Itoa(i)] = map[string]any{
			"name":               s.Name(),
			"kind":               strings.ToUpper(s.SpanKind().String()),
			"scope":              s.InstrumentationScope().Name,
			"schema_url":         s.InstrumentationScope().SchemaURL,
			"status":             strings.ToUpper(s.Status().Code.String()),
			"status_description": s.Status().Description,
			"server_address":     r.serverAddress(attrs),
			"attributes":         attrs,
			"event_names":        eventNames,
			"links":              links,
			"parent":             r.ref(s.Parent().SpanID(), index, "root"),
		}
		dumpSpans = append(dumpSpans, map[string]any{"name": s.Name(), "attributes": attrs,
			"status_description": s.Status().Description, "events": events})
	}
	hexRef := func(h string) string {
		b, err := hex.DecodeString(h)
		if err != nil || len(b) != 8 {
			return "none"
		}
		var id trace.SpanID
		copy(id[:], b)
		return r.ref(id, index, "none")
	}
	metrics, metricAttrs := r.metrics(hexRef)
	console := stop()
	records := r.records(console, hexRef)
	diagText := diag.String()
	snap := map[string]any{
		"span_names":   names,
		"spans":        spanMap,
		"records":      records,
		"record_count": len(records),
		"metrics":      metrics,
		"diagnostics":  diagText,
		"helper_log":   diagText,
		"console":      console,
		"log":          diagText + console,
	}
	if len(r.headers) > 0 {
		snap["message_headers"] = r.headers
	}
	if r.baggage != nil {
		snap["handler_baggage"] = *r.baggage
	}
	var dumpRecords []any
	for _, rec := range records {
		m := rec.(map[string]any)
		dumpRecords = append(dumpRecords, map[string]any{"body": m["body"], "attributes": m["attributes"]})
	}
	dump, _ := json.Marshal(map[string]any{"spans": dumpSpans, "records": dumpRecords, "metrics": metricAttrs})
	snap["dump"] = string(dump) + "\n" + diagText + "\n" + console
	// The core's child writes its snapshot as JSON and the parent reads it
	// back: the same here, so numbers are float64 for the matcher.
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

// records reads the helper's stdout JSON records of this package's scope.
func (r *amqpCaseRun) records(stdout string, spanRef func(string) string) map[string]any {
	out := map[string]any{}
	sc := bufio.NewScanner(strings.NewReader(stdout))
	sc.Buffer(make([]byte, 0, 64*1024), 16*1024*1024)
	for sc.Scan() {
		var line map[string]any
		if json.Unmarshal(sc.Bytes(), &line) != nil || line["logger"] != ScopeName || line[string(keySystemName)] != systemRabbitMQ {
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
	}
	return out
}

// metrics reads every instrument of this package's scope, and the attribute
// sets for the dump.
func (r *amqpCaseRun) metrics(spanRef func(string) string) (map[string]any, []any) {
	out := map[string]any{}
	var sets []any
	var rm metricdata.ResourceMetrics
	if err := r.reader.Collect(context.Background(), &rm); err != nil {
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
			total := float64(0)
			add := func(set attribute.Set, count, value float64, exemplarSpan []byte) {
				attrs := attrsOf(set.ToSlice())
				sets = append(sets, attrs)
				var parts []string
				for k, v := range attrs {
					parts = append(parts, fmt.Sprintf("%s=%v", k, v))
				}
				sort.Strings(parts)
				exemplar := "none"
				if len(exemplarSpan) == 8 {
					exemplar = spanRef(hex.EncodeToString(exemplarSpan))
				}
				entry := map[string]any{"attributes": attrs, "count": count, "server_address": r.serverAddress(attrs), "exemplar": exemplar}
				if m.Name == metricQueueMessages {
					entry["value"] = value
				}
				list = append(list, series{key: strings.Join(parts, "\x00"), value: entry})
			}
			switch data := m.Data.(type) {
			case metricdata.Histogram[float64]:
				for _, dp := range data.DataPoints {
					var ex []byte
					if len(dp.Exemplars) > 0 {
						ex = dp.Exemplars[0].SpanID
					}
					total += float64(dp.Count)
					add(dp.Attributes, float64(dp.Count), 0, ex)
				}
			case metricdata.Sum[int64]:
				for _, dp := range data.DataPoints {
					var ex []byte
					if len(dp.Exemplars) > 0 {
						ex = dp.Exemplars[0].SpanID
					}
					total += float64(dp.Value)
					add(dp.Attributes, float64(dp.Value), float64(dp.Value), ex)
				}
			case metricdata.Gauge[int64]:
				for _, dp := range data.DataPoints {
					total++
					add(dp.Attributes, 1, float64(dp.Value), nil)
				}
			default:
				continue
			}
			if len(list) == 0 {
				continue
			}
			sort.Slice(list, func(i, j int) bool { return list[i].key < list[j].key })
			byIndex := map[string]any{}
			for i, s := range list {
				byIndex[strconv.Itoa(i)] = s.value
			}
			out[m.Name] = map[string]any{"scope": sm.Scope.Name, "schema_url": sm.Scope.SchemaURL, "unit": m.Unit, "count": total, "series": byIndex}
		}
	}
	return out, sets
}
