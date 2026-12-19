package otelaws

import (
	"context"
	"os"
	"path/filepath"
	"regexp"
	"testing"

	"github.com/aws/aws-sdk-go-v2/service/sqs"
	"go.opentelemetry.io/otel/attribute"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

// AWS SDK call spans are under the helper's scope with the module version
// (SV11); before SM14 they kept otelaws's ScopeName.
func TestScopeOfSpans(t *testing.T) {
	// SV11: scope name and version of the AWS spans.
	exp := installTracer(t)
	stub := &stubTransport{}
	cfg := newConfig(stub)
	Instrument(&cfg)
	if _, err := sqs.NewFromConfig(cfg).ListQueues(context.Background(), &sqs.ListQueuesInput{}); err != nil {
		t.Fatal(err)
	}
	spans := exp.GetSpans()
	if len(spans) != 1 {
		t.Fatalf("%d spans", len(spans))
	}
	if s := spans[0].InstrumentationScope; s.Name != ScopeName || s.Version != Version || s.SchemaURL != "" {
		t.Errorf("span scope = %+v, want %q %q and otelaws's schema URL (none)", s, ScopeName, Version)
	}
}

// The wrapper replaces the name and the version only.
func TestRescopedProviderKeepsSchemaAndAttributes(t *testing.T) {
	exp := tracetest.NewInMemoryExporter()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp))
	t.Cleanup(func() { _ = tp.Shutdown(context.Background()) })
	_, span := rescopedTracerProvider{tp}.Tracer("upstream", trace.WithInstrumentationVersion("9"),
		trace.WithSchemaURL("https://example.com/s"), trace.WithInstrumentationAttributes(attribute.String("k", "v"))).Start(context.Background(), "s")
	span.End()
	if s := exp.GetSpans()[0].InstrumentationScope; s.Name != ScopeName || s.Version != Version || s.SchemaURL != "https://example.com/s" || s.Attributes.Len() != 1 {
		t.Errorf("tracer scope = %+v", s)
	}
}

// otelaws requires no core: Version follows the core version the other ext
// modules require (SV-D11 r13; the release raises all three together).
func TestVersionMatchesTheOtherExtModules(t *testing.T) {
	if !regexp.MustCompile(`^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$`).MatchString(Version) {
		t.Fatalf("Version %q is not a semantic version without a v", Version)
	}
	core := regexp.MustCompile(`(?m)^\s*github\.com/staffops/otel-libs/go v(\S+)`)
	checked := 0
	for _, mod := range []string{"otelsql", "otelredis"} {
		data, err := os.ReadFile(filepath.Join("..", mod, "go.mod"))
		if err != nil {
			continue // a copy outside the repository
		}
		m := core.FindSubmatch(data)
		if m == nil {
			t.Fatalf("ext/%s requires no core", mod)
		}
		checked++
		if string(m[1]) != Version {
			t.Errorf("Version = %q, ext/%s requires core v%s", Version, mod, m[1])
		}
	}
	if checked == 0 {
		t.Skip("the other ext modules are not readable")
	}
}
