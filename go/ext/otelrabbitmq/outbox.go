package otelrabbitmq

import (
	"context"
	"time"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/baggage"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
)

type ctxKey int

const (
	keyOutboxScope ctxKey = iota
	keySendLinks
	keyProcessState
)

// StoreContext returns the trace context and baggage of ctx as a string map
// (traceparent, tracestate, baggage, as OTEL_PROPAGATORS writes them), to be
// saved with an outbox row and given to WithOutbox by the relay (MQ8, design
// MQ-D9).
func StoreContext(ctx context.Context) map[string]string {
	c := propagation.MapCarrier{}
	otel.GetTextMapPropagator().Inject(ctx, c)
	return map[string]string(c)
}

// outboxScope is what WithOutbox stores in the context.
type outboxScope struct {
	stored trace.SpanContext // the stored context; invalid when the map holds none
	bag    baggage.Baggage   // the stored baggage, injected as is
	relay  trace.SpanContext // the span active when the scope was entered
}

// Outbox diagnostics reasons (MQ8; parity/README.md "Messaging cases"). The
// lines name the reason and never the map's values.
const (
	reasonMissingTraceparent   = "missing traceparent"
	reasonMalformedTraceparent = "malformed traceparent"
	outboxDiagInterval         = 5 * time.Minute
)

var outboxReasons = map[string]*rateLimitedReason{
	reasonMissingTraceparent:   {interval: outboxDiagInterval},
	reasonMalformedTraceparent: {interval: outboxDiagInterval},
}

// WithOutbox returns a context in which every publish is a send span child of
// the stored context (a map from StoreContext), with a link to the span
// current in ctx (the relay's span), injecting its own context and the stored
// baggage (MQ8, design MQ-D9). A map without a valid trace context leaves the
// send spans under ctx's span, with the same link, and writes one diagnostics
// line per reason (missing or malformed traceparent): the first occurrence at
// once, then at most one per reason every 5 minutes, with the count since the
// previous line (the same rule as ext/otelkafka). With a global propagator
// that reads no traceparent (OTEL_PROPAGATORS=none) no line is written.
func WithOutbox(ctx context.Context, stored map[string]string) context.Context {
	carrier := propagation.MapCarrier{}
	for k, v := range stored {
		carrier[k] = v
	}
	prop := otel.GetTextMapPropagator()
	extracted := prop.Extract(context.Background(), carrier)
	scope := &outboxScope{
		stored: trace.SpanContextFromContext(extracted),
		bag:    baggage.FromContext(extracted),
		relay:  trace.SpanContextFromContext(ctx),
	}
	if !scope.stored.IsValid() && readsTraceparent(prop.Fields()) {
		reason := reasonMalformedTraceparent
		if stored["traceparent"] == "" {
			reason = reasonMissingTraceparent
		}
		if n, due := outboxReasons[reason].occur(); due {
			diagLogger.Warn("otelrabbitmq: an outbox stored context has no valid trace context ("+reason+"); the send spans of the scope use the current context",
				"reason", reason, "count", n)
		}
	}
	return context.WithValue(ctx, keyOutboxScope, scope)
}

func readsTraceparent(fields []string) bool {
	for _, f := range fields {
		if f == "traceparent" {
			return true
		}
	}
	return false
}

// WithSendLinks returns a context whose publishes start their send spans with
// these links, after any links ctx already carries (MQ9, design MQ-D10).
// Invalid span contexts are dropped.
func WithSendLinks(ctx context.Context, links ...trace.Link) context.Context {
	prev := sendLinksFrom(ctx)
	all := make([]trace.Link, 0, len(prev)+len(links))
	all = append(all, prev...)
	all = append(all, validLinks(links)...)
	return context.WithValue(ctx, keySendLinks, all)
}

func sendLinksFrom(ctx context.Context) []trace.Link {
	links, _ := ctx.Value(keySendLinks).([]trace.Link)
	return links
}
