package demokit

import (
	"testing"

	"go.opentelemetry.io/otel/attribute"
)

func TestMessagingSystemFollowsTheOptIn(t *testing.T) {
	both := []attribute.KeyValue{
		attribute.String("messaging.system.name", "redis"),
		attribute.String("messaging.system", "redis"),
	}
	nameOnly := both[:1]
	cases := []struct {
		optIn string
		want  []attribute.KeyValue
	}{
		{"", both},
		{"http,database", both},
		{"messaging/dup", both},
		{"messaging,messaging/dup", both},
		{"messaging", nameOnly},
		{" MESSAGING \t", nameOnly},
		{"http, Messaging ,rpc", nameOnly},
		{"messagingx", both},
		{"messaging/old", both},
	}
	for _, c := range cases {
		got := messagingSystem("redis", c.optIn)
		if len(got) != len(c.want) {
			t.Errorf("optIn %q: %v, want %v", c.optIn, got, c.want)
			continue
		}
		for i := range got {
			if got[i] != c.want[i] {
				t.Errorf("optIn %q: %v, want %v", c.optIn, got, c.want)
			}
		}
	}
}

func TestMessagingSystemReadsTheVariable(t *testing.T) {
	t.Setenv(envSemconvOptIn, "messaging")
	if got := MessagingSystem("redis"); len(got) != 1 || got[0].Key != "messaging.system.name" {
		t.Errorf("messaging only: %v", got)
	}
	t.Setenv(envSemconvOptIn, "")
	if got := MessagingSystem("redis"); len(got) != 2 {
		t.Errorf("unset: %v", got)
	}
}
