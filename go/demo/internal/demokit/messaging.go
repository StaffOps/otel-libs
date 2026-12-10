package demokit

import (
	"os"
	"strings"
	"sync"

	"go.opentelemetry.io/otel/attribute"
)

// envSemconvOptIn is the OTel variable whose messaging token decides whether
// the deprecated messaging.system key is written (semconv-v1.45 SV-D3, SV-D4).
const envSemconvOptIn = "OTEL_SEMCONV_STABILITY_OPT_IN"

// MessagingSystem returns the messaging system attributes of a demo PRODUCER
// or CONSUMER span (semconv-v1.45 SV10, SV-D4): messaging.system.name always,
// and the deprecated messaging.system next to it unless
// OTEL_SEMCONV_STABILITY_OPT_IN holds messaging without messaging/dup. The
// variable is read once per process (SV-D3), on the first call.
func MessagingSystem(system string) []attribute.KeyValue {
	return messagingSystem(system, processLegacyKept())
}

// processLegacyKept is the process's answer of messagingLegacyFromEnv, read once.
var processLegacyKept = sync.OnceValue(messagingLegacyFromEnv)

// messagingLegacyFromEnv reads the variable now; unset counts as empty.
func messagingLegacyFromEnv() bool {
	return messagingLegacyKept(os.Getenv(envSemconvOptIn))
}

func messagingSystem(system string, legacy bool) []attribute.KeyValue {
	attrs := []attribute.KeyValue{attribute.String("messaging.system.name", system)}
	if legacy {
		attrs = append(attrs, attribute.String("messaging.system", system))
	}
	return attrs
}

// messagingLegacyKept applies the helper's rule to the variable's value:
// comma-separated tokens, trimmed of ASCII white space and compared without
// ASCII case; the old key stays unless messaging is set without messaging/dup.
func messagingLegacyKept(optIn string) bool {
	var stable, dup bool
	for _, token := range strings.Split(optIn, ",") {
		switch asciiLower(strings.Trim(token, asciiSpace)) {
		case "messaging":
			stable = true
		case "messaging/dup":
			dup = true
		}
	}
	return dup || !stable
}

// asciiLower folds A-Z only, so a non-ASCII letter never matches a token.
func asciiLower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'A' <= c && c <= 'Z' {
			b[i] = c + ('a' - 'A')
		}
	}
	return string(b)
}
