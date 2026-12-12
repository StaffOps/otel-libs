package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
)

// message is one stream entry.
type message struct {
	ID     string
	Values map[string]any
}

// stream is the worker's queue access (an interface so the consumer logic is
// testable without Redis).
type stream interface {
	CreateGroup(ctx context.Context) error
	Read(ctx context.Context) ([]message, error)
	Ack(ctx context.Context, id string) error
}

type worker struct {
	logger    *slog.Logger
	tracer    trace.Tracer
	http      *http.Client
	probe     *http.Client
	apiURL    string
	stream    stream
	redisHost string
	redisPort int
}

// Shutdown budget (DE-D7 amendment 2026-12-01): drives in flight get at most
// driveGrace, then the telemetry flush at most FlushTimeout (demokit.Setup),
// together below the pod's terminationGracePeriodSeconds (15 s, demo.sh).
const driveGrace = 8 * time.Second

// maxInFlight caps the drives running at once; a tick at the cap is skipped
// (DE-D7 amendment 2026-12-01), the same cap in the four languages.
const maxInFlight = 32

// skipWarnEvery rate-limits the skipped-tick warning.
const skipWarnEvery = time.Minute

// driveEvery starts fn(1) at once and fn(n) at start + (n-1) x interval, each
// in its own goroutine, so a slow drive never delays or coalesces the next one
// (DE-D7 amendment 2026-12-01, DE19). A tick with maxInFlight drives running
// is skipped (seq does not advance); skipped(n) reports the n ticks skipped
// since the last report, at most once per skipWarnEvery, and once more at stop
// for the ticks skipped since. When ctx is done it starts no more and waits
// for the drives in flight, at most grace.
//
// Soak marker: testing/k8s/soak/soak.py GO_FIX_MARKERS finds the text
// "func driveEvery" in this file at a run's demo tag to know the tag has DE19
// (Go drives at t0, task K-go-int); keep the function in this file under this name.
func driveEvery(ctx context.Context, interval, grace time.Duration, fn func(seq uint64), skipped func(n int)) {
	t := time.NewTicker(interval)
	defer t.Stop()
	var wg sync.WaitGroup
	var running atomic.Int64
	var seq uint64
	var lastWarn time.Time
	pending := 0
	for ctx.Err() == nil {
		if running.Load() >= maxInFlight {
			pending++
			if now := time.Now(); now.Sub(lastWarn) >= skipWarnEvery {
				skipped(pending)
				lastWarn, pending = now, 0
			}
		} else {
			seq++
			running.Add(1)
			wg.Add(1)
			go func(n uint64) {
				defer wg.Done()
				defer running.Add(-1)
				fn(n)
			}(seq)
		}
		select {
		case <-ctx.Done():
		case <-t.C:
		}
	}
	if pending > 0 {
		skipped(pending)
	}
	done := make(chan struct{})
	go func() {
		wg.Wait()
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(grace):
	}
}

// skippedDrives is the rate-limited warning of driveEvery's skipped ticks.
func (w *worker) skippedDrives(n int) {
	w.logger.Warn("drive skipped: too many drives in flight", "demo.drives_in_flight", maxInFlight,
		"demo.ticks_skipped", n)
}

// every calls fn with 1, 2, 3, ... once per interval until ctx is done, one
// call at a time; a call that overruns its tick lets the missed ticks lapse
// (time.Ticker drops them), never a burst (the poller).
func every(ctx context.Context, interval time.Duration, fn func(seq uint64)) {
	t := time.NewTicker(interval)
	defer t.Stop()
	var seq uint64
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			seq++
			fn(seq)
		}
	}
}

// drive sends the seq-th order of the cycle in a new root span demo.drive.
// A non-2xx answer sets ERROR with error.type = the status code and
// demo.outcome=error, records no exception event (none occurs here) and logs
// one WARN record (DE-D8).
func (w *worker) drive(ctx context.Context, seq uint64) {
	order := demokit.OrderFor(seq)
	ctx, span := otelhelper.StartRootSpan(ctx, w.tracer, "demo.drive",
		trace.WithAttributes(demokit.Scenario(order.Scenario)))
	defer span.End()

	body, _ := json.Marshal(order)
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, w.apiURL+"/orders", bytes.NewReader(body))
	if err != nil {
		w.fail(ctx, span, demokit.TypeName(err), 0)
		return
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := w.http.Do(req)
	if err != nil {
		// error.type = the root error's type name, e.g. *net.OpError (DE-D7 r3.5).
		w.fail(ctx, span, demokit.TypeName(err), 0)
		return
	}
	_, _ = io.Copy(io.Discard, resp.Body)
	_ = resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		w.fail(ctx, span, strconv.Itoa(resp.StatusCode), resp.StatusCode)
		return
	}
	span.SetAttributes(demokit.Outcome(false))
}

// waitForAPI blocks until the api's GET /health answers 200 (the api is
// ready only when Redis and the backend are, DE-D11 r3.6), checking every
// interval; false when ctx ends first. The probe goes through w.probe, an
// untraced client: health requests are not part of the demo traffic.
func (w *worker) waitForAPI(ctx context.Context, interval time.Duration) bool {
	start := time.Now()
	w.logger.InfoContext(ctx, "waiting for the api to be ready", "url.path", "/health")
	for {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, w.apiURL+"/health", nil)
		if err == nil {
			if resp, err := w.probe.Do(req); err == nil {
				_, _ = io.Copy(io.Discard, resp.Body)
				_ = resp.Body.Close()
				if resp.StatusCode == http.StatusOK {
					w.logger.InfoContext(ctx, "api ready", "demo.wait_seconds", time.Since(start).Seconds())
					return true
				}
			}
		}
		select {
		case <-ctx.Done():
			return false
		case <-time.After(interval):
		}
	}
}

// fail marks demo.drive failed; statusCode 0 means no answer arrived.
func (w *worker) fail(ctx context.Context, span trace.Span, errorType string, statusCode int) {
	span.SetStatus(codes.Error, "")
	span.SetAttributes(attribute.String("error.type", errorType), demokit.Outcome(true))
	if statusCode == 0 {
		w.logger.WarnContext(ctx, "order request failed", "error.type", errorType)
		return
	}
	w.logger.WarnContext(ctx, "order request failed", "http.response.status_code", statusCode)
}

// poll reads up to ten entries and processes each in its own CONSUMER span.
// The read runs untraced (DE-D11 r3.6): an empty poll leaves no span, and
// XACK of a received message is traced inside its CONSUMER span. The read
// itself happens before any message (and its context) exists, so no
// XREADGROUP span is recorded at all.
func (w *worker) poll(ctx context.Context) {
	msgs, err := w.stream.Read(demokit.Untraced(ctx))
	if err != nil {
		if ctx.Err() != nil {
			return // shutting down: the cancelled read is not a failure
		}
		w.logger.WarnContext(ctx, "stream read failed", "error", err.Error())
		if strings.HasPrefix(err.Error(), "NOGROUP") {
			_ = w.stream.CreateGroup(ctx) // the stream or group was deleted: recreate it
		}
		return
	}
	for _, m := range msgs {
		w.process(m)
	}
}

// process handles one message (DE-D6): the context extracted from the
// message fields is the CONSUMER span's parent and its one link; the span
// starts outside any other active span and the message is acknowledged inside
// it.
func (w *worker) process(m message) {
	carrier := propagation.MapCarrier{}
	for k, v := range m.Values {
		if s, ok := v.(string); ok {
			carrier[k] = s
		}
	}
	parent := otel.GetTextMapPropagator().Extract(context.Background(), carrier)
	ctx, span := w.tracer.Start(parent, "process "+demokit.StreamKey,
		trace.WithSpanKind(trace.SpanKindConsumer),
		trace.WithLinks(trace.LinkFromContext(parent)),
		trace.WithAttributes(demokit.MessagingSystem("redis")...),
		trace.WithAttributes(
			attribute.String("messaging.operation.name", "process"),
			attribute.String("messaging.operation.type", "process"),
			attribute.String("messaging.destination.name", demokit.StreamKey),
			attribute.String("messaging.message.id", m.ID),
			attribute.String("messaging.consumer.group.name", demokit.ConsumerGroup),
			attribute.String("server.address", w.redisHost),
			attribute.Int("server.port", w.redisPort),
		))
	defer span.End()

	orderID, _ := m.Values["order_id"].(string)
	scenario, _ := m.Values["scenario"].(string)
	w.logger.InfoContext(ctx, "order event processed", "order.id", orderID, "demo.scenario", scenario)
	if err := w.stream.Ack(ctx, m.ID); err != nil {
		span.SetStatus(codes.Error, "")
		span.SetAttributes(attribute.String("error.type", demokit.TypeName(err)))
		w.logger.WarnContext(ctx, "order event not acknowledged", "error", err.Error())
	}
}
