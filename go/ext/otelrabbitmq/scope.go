package otelrabbitmq

// ScopeName is the instrumentation scope of every span, metric instrument and
// log record this package creates (specs/messaging-instrumentation MQ16,
// design MQ-D16): the same name in Go, Python, Node.js and .NET.
const ScopeName = "StaffOps.OtelHelper.RabbitMQ"

// Version is the release line of this module and the scope version of its
// spans, instruments and records. It equals the core version this module's
// go.mod requires (a test checks it); the release raises both with the tags.
const Version = "0.3.0-rc.3"

// schemaURL is the semantic-conventions schema of the scope (MQ3, MQ-D4).
const schemaURL = "https://opentelemetry.io/schemas/1.45.0"
