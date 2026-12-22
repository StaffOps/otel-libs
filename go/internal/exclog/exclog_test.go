package exclog

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"time"

	"go.opentelemetry.io/otel/attribute"

	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

type emitted struct {
	ctx   context.Context
	err   error
	attrs []attribute.KeyValue
}

// stubEmit replaces Emit for one test and records its calls.
func stubEmit(t *testing.T, typ string) *[]emitted {
	t.Helper()
	var calls []emitted
	prev := Emit
	Emit = func(ctx context.Context, err error, attrs []attribute.KeyValue) string {
		calls = append(calls, emitted{ctx, err, attrs})
		return typ
	}
	t.Cleanup(func() { Emit = prev })
	return &calls
}

func provider(t *testing.T, sampler sdktrace.Sampler, opts ...Option) (*tracetest.InMemoryExporter, trace.Tracer) {
	t.Helper()
	exp := tracetest.NewInMemoryExporter()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exp), sdktrace.WithSampler(sampler))
	t.Cleanup(func() { _ = tp.Shutdown(context.Background()) })
	return exp, TracerProvider(tp, opts...).Tracer("test")
}

func TestRecordErrorTypeOnlyEventAndOneEmit(t *testing.T) {
	calls := stubEmit(t, "my.Type")
	exp, tr := provider(t, sdktrace.AlwaysSample())
	ctx, span := tr.Start(context.Background(), "op")
	at := time.Unix(1700000000, 0)
	err := errors.New("duplicate 'secret'")
	span.RecordError(err, trace.WithTimestamp(at), trace.WithStackTrace(true), trace.WithAttributes())
	span.RecordError(nil) // nothing
	span.End()

	if len(*calls) != 1 || (*calls)[0].err != err {
		t.Fatalf("Emit calls = %v, want one with err", *calls)
	}
	if got := trace.SpanFromContext((*calls)[0].ctx).SpanContext(); !got.Equal(span.SpanContext()) || !got.Equal(trace.SpanFromContext(ctx).SpanContext()) {
		t.Errorf("Emit context span = %v, want %v", got, span.SpanContext())
	}
	s := exp.GetSpans()[0]
	if len(s.Events) != 1 {
		t.Fatalf("events = %v", s.Events)
	}
	e := s.Events[0]
	if e.Name != "exception" || !e.Time.Equal(at) || len(e.Attributes) != 1 || e.Attributes[0].Key != "exception.type" || e.Attributes[0].Value.AsString() != "my.Type" {
		t.Errorf("event = %+v, want exception with only exception.type=my.Type at %v", e, at)
	}
}

func TestRecordErrorWithoutHookUsesTheGoType(t *testing.T) {
	prev := Emit
	Emit = nil
	t.Cleanup(func() { Emit = prev })
	exp, tr := provider(t, sdktrace.AlwaysSample())
	_, span := tr.Start(context.Background(), "op")
	span.RecordError(errors.New("x"))
	span.End()
	if v := exp.GetSpans()[0].Events[0].Attributes[0].Value.AsString(); v != "*errors.errorString" {
		t.Errorf("exception.type = %q", v)
	}
}

func TestRecordErrorEmptyTypeFallsBackAndUnsampledStillEmits(t *testing.T) {
	calls := stubEmit(t, "")
	exp, tr := provider(t, sdktrace.NeverSample())
	_, span := tr.Start(context.Background(), "op")
	if span.IsRecording() {
		t.Fatal("want a non-recording span")
	}
	span.RecordError(errors.New("x"))
	span.End()
	if len(*calls) != 1 {
		t.Errorf("Emit calls = %d, want 1 (unsampled spans keep their ids)", len(*calls))
	}
	if len(exp.GetSpans()) != 0 {
		t.Error("an unsampled span was exported")
	}
	// The empty type path with a recording span.
	exp2, tr2 := provider(t, sdktrace.AlwaysSample())
	_, s2 := tr2.Start(context.Background(), "op2")
	s2.RecordError(errors.New("y"))
	s2.End()
	if v := exp2.GetSpans()[0].Events[0].Attributes[0].Value.AsString(); v != "*errors.errorString" {
		t.Errorf("exception.type = %q, want %%T for an empty hook type", v)
	}
}

type uncomparable struct{ parts []string }

func (u uncomparable) Error() string { return fmt.Sprint(u.parts) }

func TestRecordAttributesAndSameErrorSkipped(t *testing.T) {
	calls := stubEmit(t, "T")
	sys := attribute.String("db.system.name", "postgresql")
	exp, tr := provider(t, sdktrace.AlwaysSample(), nil, WithRecordAttributes(sys),
		WithErrorAttributes(func(err error) []attribute.KeyValue {
			if err.Error() == "panic" {
				panic("getter")
			}
			return []attribute.KeyValue{attribute.String("error.type", "23505")}
		}))
	_, span := tr.Start(context.Background(), "op")
	base := errors.New("dup")
	span.RecordError(base)
	span.RecordError(base)                            // the same value: skipped (pgx Rows.Err then Close)
	span.RecordError(fmt.Errorf("wrapped: %w", base)) // Is(new, base) but not Is(base, new): a new error
	span.RecordError(errors.New("panic"))             // getter panics: static attributes only
	u := uncomparable{[]string{"a"}}
	span.RecordError(u)
	span.RecordError(u) // == panics on an uncomparable value: counted as different
	span.End()
	if len(*calls) != 5 {
		t.Fatalf("Emit calls = %d, want 5", len(*calls))
	}
	if got := (*calls)[0].attrs; len(got) != 2 || got[0] != sys || got[1].Value.AsString() != "23505" {
		t.Errorf("record attributes = %v", got)
	}
	if got := (*calls)[2].attrs; len(got) != 1 || got[0] != sys {
		t.Errorf("a panicking getter: attributes = %v, want the static ones", got)
	}
	if n := len(exp.GetSpans()[0].Events); n != 5 {
		t.Errorf("events = %d, want 5", n)
	}
}

// A52: WithMessage changes the record's text only; WithRecordFilter keeps the
// event and writes no record.
func TestMessageAndFilter(t *testing.T) {
	calls := stubEmit(t, "")
	prev := TypeOf
	TypeOf = func(err error) string { return "type of " + err.Error() }
	t.Cleanup(func() { TypeOf = prev })
	errQuiet, errCause := errors.New("quiet"), errors.New("cause")
	exp, tr := provider(t, sdktrace.AlwaysSample(),
		WithMessage(func(err error) string {
			if errors.Is(err, errCause) {
				panic("no text")
			}
			return "safe"
		}),
		WithRecordFilter(func(ctx context.Context, err error) bool {
			if !trace.SpanFromContext(ctx).SpanContext().IsValid() {
				t.Error("the filter did not get the span's context")
			}
			if err.Error() == "filter panics" {
				panic(err)
			}
			return err != errQuiet
		}))
	_, span := tr.Start(context.Background(), "op")
	for _, err := range []error{errors.New("secret"), errQuiet, errCause, errors.New("filter panics")} {
		span.RecordError(err)
	}
	span.End()
	var texts []string
	for _, c := range *calls {
		texts = append(texts, c.err.Error())
		if got := c.err.(interface{ ErrorType() string }).ErrorType(); got == "type of "+c.err.Error() {
			t.Errorf("ErrorType = %q, want the original error's", got)
		}
	}
	if want := []string{"safe", messageFailed, "safe"}; fmt.Sprint(texts) != fmt.Sprint(want) {
		t.Errorf("records = %q, want %q", texts, want)
	}
	if !errors.Is((*calls)[1].err, errCause) {
		t.Error("the record's error must unwrap to the original (the cancellation rule)")
	}
	events := exp.GetSpans()[0].Events
	if len(events) != 4 || events[1].Attributes[0].Value.AsString() != "type of quiet" {
		t.Errorf("events = %v, want four, the quiet one with its type", events)
	}
}

func TestRecordWritesWithoutASpan(t *testing.T) {
	calls := stubEmit(t, "")
	opts := []Option{WithRecordAttributes(attribute.String("k", "v")), WithMessage(func(error) string { return "safe" }),
		WithRecordFilter(func(context.Context, error) bool { return false })}
	Record(context.Background(), nil, opts...)
	Record(context.Background(), errors.New("secret"), opts...)
	if len(*calls) != 1 || (*calls)[0].err.Error() != "safe" || len((*calls)[0].attrs) != 1 {
		t.Errorf("records = %v, want one with the options' text and attributes", *calls)
	}
}

// A70 (design D16 amendment 2026-12-09): a panic in a callback is reported
// through Contained with its site and the recovered value; a panicking
// Contained never reaches the instrumentation.
func TestCallbackPanicsAreReportedThroughContained(t *testing.T) {
	stubEmit(t, "")
	var sites []string
	prev := Contained
	Contained = func(site string, v any) { sites = append(sites, fmt.Sprintf("%s:%T", site, v)) }
	t.Cleanup(func() { Contained = prev })
	_, tr := provider(t, sdktrace.AlwaysSample(),
		WithMessage(func(error) string { panic("message") }),
		WithErrorAttributes(func(error) []attribute.KeyValue { panic(errors.New("attrs")) }))
	_, span := tr.Start(context.Background(), "op")
	span.RecordError(errors.New("x"))
	span.End()
	if fmt.Sprint(sites) != "[record-message:string record-attributes:*errors.errorString]" {
		t.Errorf("sites = %v", sites)
	}
	Contained = func(string, any) { panic("reporter") }
	_, span = tr.Start(context.Background(), "op2")
	span.RecordError(errors.New("y")) // must not panic
	span.End()
	Contained = nil
	_, span = tr.Start(context.Background(), "op3")
	span.RecordError(errors.New("z")) // nil hook: silent
	span.End()
}

// MG8 / owner ruling Q14 (specs/mongodb-instrumentation, task MT4): WithScope
// writes the records through EmitScoped with the scope; an empty name, or a
// core without EmitScoped, writes them through Emit.
func TestWithScopeUsesEmitScoped(t *testing.T) {
	calls := stubEmit(t, "T")
	var scoped []string
	prev := EmitScoped
	EmitScoped = func(_ context.Context, err error, attrs []attribute.KeyValue, name, version string) string {
		scoped = append(scoped, fmt.Sprintf("%s@%s:%s:%d", name, version, err.Error(), len(attrs)))
		return "S"
	}
	t.Cleanup(func() { EmitScoped = prev })
	sys := WithRecordAttributes(attribute.String("db.system.name", "mongodb"))
	exp, tr := provider(t, sdktrace.AlwaysSample(), sys, WithScope("pkg.Scope", "1.2.3"))
	_, span := tr.Start(context.Background(), "op")
	span.RecordError(errors.New("x"))
	span.End()
	Record(context.Background(), errors.New("y"), WithScope("pkg.Scope", "1.2.3"))
	if want := "[pkg.Scope@1.2.3:x:1 pkg.Scope@1.2.3:y:0]"; fmt.Sprint(scoped) != want || len(*calls) != 0 {
		t.Errorf("scoped = %v, Emit calls = %d; want %s and none", scoped, len(*calls), want)
	}
	if v := exp.GetSpans()[0].Events[0].Attributes[0].Value.AsString(); v != "S" {
		t.Errorf("exception.type = %q, want EmitScoped's", v)
	}
	Record(context.Background(), errors.New("z"), WithScope("", "1"))
	EmitScoped = nil
	Record(context.Background(), errors.New("w"), WithScope("pkg.Scope", "1"))
	if len(*calls) != 2 || len(scoped) != 2 {
		t.Errorf("Emit calls = %d (want 2: empty name, no EmitScoped), scoped = %v", len(*calls), scoped)
	}
}
