package otelkafka

// ScopeName is the instrumentation scope of every span, metric instrument and
// failure record this package creates (specs/messaging-instrumentation MQ16,
// design MQ-D16, owner ruling of 2026-12-04): the same name in Go, Python,
// Node.js and .NET.
const ScopeName = "StaffOps.OtelHelper.Kafka"

// Version is the release line of this module and the scope version of its
// spans, instruments and records. It equals the core version this module's
// go.mod requires (a test checks it); the release raises both with the tags.
const Version = "0.3.0-rc.3"
