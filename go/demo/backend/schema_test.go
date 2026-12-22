package main

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	otelcodes "go.opentelemetry.io/otel/codes"

	demov1 "github.com/staffops/otel-libs/go/demo/gen/otellibs/demo/v1"
)

// withSchema gives the fixture a keeper whose apply recreates the schema in
// the fake store; clock is its time.
func withSchema(f *fixture, clock *time.Time) *int {
	applies := 0
	f.svc.schema = &schemaKeeper{now: func() time.Time { return *clock }, apply: func(context.Context) error {
		applies++
		f.store.missing = ""
		return nil
	}}
	return &applies
}

func messages(f *fixture, msg string) int {
	n := 0
	for _, r := range f.logs.Records() {
		if r.Message == msg {
			n++
		}
	}
	return n
}

func TestMissingSchemaIsAppliedAgainAndTheOrderRetried(t *testing.T) {
	for _, code := range []string{sqlStateUndefinedTable, sqlStateUndefinedFunction} {
		t.Run(code, func(t *testing.T) {
			f := newFixture(t)
			clock := time.Unix(1000, 0)
			applies := withSchema(f, &clock)
			f.store.missing = code
			resp, err := f.svc.PlaceOrder(context.Background(), &demov1.PlaceOrderRequest{OrderId: "ok-1", Customer: "c", Amount: 11, Scenario: "ok"})
			if err != nil || resp.GetOrderId() != "ok-1" {
				t.Fatalf("the order is retried once on the applied schema: %v, %v", resp, err)
			}
			if *applies != 1 || messages(f, "postgres schema missing: applied again") != 1 {
				t.Errorf("applies=%d logs=%+v", *applies, f.logs.Records())
			}
			if s := f.spans.Ended()[0]; s.Status().Code != otelcodes.Unset {
				t.Errorf("demo.order.process = %v, want Unset", s.Status())
			}
		})
	}
}

func TestSchemaReapplyIsSerializedRateLimitedAndWarnsOncePerSeries(t *testing.T) {
	f := newFixture(t)
	clock := time.Unix(1000, 0)
	applies := withSchema(f, &clock)
	place := func(id string) error {
		_, err := f.svc.PlaceOrder(context.Background(), &demov1.PlaceOrderRequest{OrderId: id, Customer: "c", Amount: 11, Scenario: "ok"})
		return err
	}
	f.store.missing = sqlStateUndefinedTable
	if err := place("ok-1"); err != nil {
		t.Fatal(err)
	}
	// Another order finds it missing 1 s later (a concurrent order that ran
	// before the application): no second application, but the recent one
	// lets it retry.
	clock = clock.Add(time.Second)
	f.svc.schema.apply = func(context.Context) error { *applies++; return nil } // would not fix it
	f.store.missing = sqlStateUndefinedTable
	err := place("ok-2")
	if *applies != 1 {
		t.Errorf("applied %d times within %v", *applies, schemaReapplyEvery)
	}
	if err == nil {
		t.Error("the store still misses the schema: the one retry fails")
	}
	// A success ends the series; a later loss warns again.
	f.store.missing = ""
	if err := place("ok-3"); err != nil {
		t.Fatal(err)
	}
	clock = clock.Add(time.Minute)
	f.store.missing = sqlStateUndefinedTable
	f.svc.schema.apply = func(context.Context) error { *applies++; f.store.missing = ""; return nil }
	if err := place("ok-4"); err != nil {
		t.Fatal(err)
	}
	if *applies != 2 || messages(f, "postgres schema missing: applied again") != 2 {
		t.Errorf("applies=%d warnings=%d (one per series)", *applies, messages(f, "postgres schema missing: applied again"))
	}
}

func TestSchemaApplyFailureFailsTheOrderWithoutRetry(t *testing.T) {
	f := newFixture(t)
	clock := time.Unix(1000, 0)
	withSchema(f, &clock)
	f.svc.schema.apply = func(context.Context) error { return errors.New("connection refused") }
	f.store.missing = sqlStateUndefinedTable
	_, err := f.svc.PlaceOrder(context.Background(), &demov1.PlaceOrderRequest{OrderId: "ok-1", Customer: "c", Amount: 11, Scenario: "ok"})
	if err == nil || messages(f, "postgres schema not applied") != 1 || len(f.store.calls) != 1 {
		t.Errorf("err=%v calls=%v logs=%+v", err, f.store.calls, f.logs.Records())
	}
}

func TestDBErrorScenarioAfterSchemaLossStillAnswersOrderExists(t *testing.T) {
	f := newFixture(t)
	clock := time.Unix(1000, 0)
	withSchema(f, &clock)
	f.store.missing = sqlStateUndefinedFunction
	_, err := f.svc.PlaceOrder(context.Background(), &demov1.PlaceOrderRequest{OrderId: "o", Customer: "c", Amount: 5, Scenario: demokit.ScenarioDBError})
	if err == nil {
		t.Fatal("db_error must fail")
	}
	if got := f.points(t); got["db_error/error/"+demokit.TypeOrderExists] != 1 {
		t.Errorf("points = %v (the retried insert hits the trigger)", got)
	}
}

func TestNoKeeperNoRetry(t *testing.T) {
	f := newFixture(t)
	f.store.missing = sqlStateUndefinedTable
	if _, err := f.svc.PlaceOrder(context.Background(), &demov1.PlaceOrderRequest{OrderId: "ok-1", Customer: "c", Amount: 11, Scenario: "ok"}); err == nil || len(f.store.calls) != 1 {
		t.Errorf("err=%v calls=%v", err, f.store.calls)
	}
	var k *schemaKeeper
	k.ok()
	if (&schemaKeeper{}).clock().IsZero() {
		t.Error("clock")
	}
}
