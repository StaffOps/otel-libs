package otelredis

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	otelhelper "github.com/staffops/otel-libs/go"
	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

// TestRequiredCoreRedactsServerQuery guards the release order
// (specs/semconv-v1.45 tasks, SM2). This module requires a core version and,
// through it, an otelhttp version. A core older than the one that redacts
// url.query, together with otelhttp v0.73.0 or newer, exports every inbound
// query value. With the replace in go.mod this runs against the core next to
// it; CI also runs it without the replace, against the version a consumer gets.
func TestRequiredCoreRedactsServerQuery(t *testing.T) {
	exp := tracetest.NewInMemoryExporter()
	prev := otel.GetTracerProvider()
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp)))
	defer otel.SetTracerProvider(prev)
	otelhelper.NewHTTPHandler(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}), "").
		ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/orders?token=s3cr3t", nil))
	spans := exp.GetSpans()
	if len(spans) != 1 {
		t.Fatalf("got %d spans, want the SERVER span", len(spans))
	}
	for _, kv := range spans[0].Attributes {
		if strings.Contains(kv.Value.String(), "s3cr3t") {
			t.Errorf("%s = %q: tag the core first and bump the require in go.mod (release skill)", kv.Key, kv.Value.String())
		}
	}
}
