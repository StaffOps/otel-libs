package demokit

import (
	"os"
	"testing"

	"go.opentelemetry.io/otel/attribute"
)

// The opt-in table Python, Node.js and .NET test too (the unset input is
// TestMessagingSystemReadsTheVariable here).
func TestMessagingSystemFollowsTheOptIn(t *testing.T) {
	cases := []struct {
		optIn  string
		legacy bool
	}{
		{"", true},
		{"http,database", true},
		{"messaging/dup", true},
		{"messaging,messaging/dup", true},
		{"messaging", false},
		{" MESSAGING \t", false},
		{"http, Messaging ,rpc", false},
		{"messagingx", true},
		{"messaging/old", true},
		{"messaging,,", false},
		{",messaging", false},
		{"messaging,messaging", false},
	}
	for _, c := range cases {
		if got := messagingLegacyKept(c.optIn); got != c.legacy {
			t.Errorf("optIn %q: legacy %v, want %v", c.optIn, got, c.legacy)
		}
	}
}

func TestMessagingSystemAttributes(t *testing.T) {
	both := []attribute.KeyValue{
		attribute.String("messaging.system.name", "redis"),
		attribute.String("messaging.system", "redis"),
	}
	for _, c := range []struct {
		legacy bool
		want   []attribute.KeyValue
	}{{true, both}, {false, both[:1]}} {
		got := messagingSystem("redis", c.legacy)
		if len(got) != len(c.want) {
			t.Fatalf("legacy %v: %v, want %v", c.legacy, got, c.want)
		}
		for i := range got {
			if got[i] != c.want[i] {
				t.Errorf("legacy %v: %v, want %v", c.legacy, got, c.want)
			}
		}
	}
}

func TestMessagingSystemReadsTheVariable(t *testing.T) {
	t.Setenv(envSemconvOptIn, "messaging")
	if messagingLegacyFromEnv() {
		t.Error("messaging only: the old key must go")
	}
	// Unset (t.Setenv restores the value after the test).
	if err := os.Unsetenv(envSemconvOptIn); err != nil {
		t.Fatal(err)
	}
	if !messagingLegacyFromEnv() {
		t.Error("unset: the old key must stay")
	}
	// The exported function answers once per process: two calls agree.
	first, second := MessagingSystem("redis"), MessagingSystem("redis")
	if len(first) != len(second) || first[0].Key != "messaging.system.name" {
		t.Errorf("MessagingSystem: %v then %v", first, second)
	}
}
