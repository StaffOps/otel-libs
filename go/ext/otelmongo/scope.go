package otelmongo

// ScopeName is the instrumentation scope of every span, metric instrument and
// log record this package creates (specs/mongodb-instrumentation MG8, design
// MG-D9, owner rulings Q11 and Q14): the same name in Go, Python, Node.js and,
// for the metric and the records, .NET.
const ScopeName = "StaffOps.OtelHelper.Mongo"

// Version is the release line of this module and the scope version of its
// spans, instruments and records. It equals the core version this module's
// go.mod requires (a test checks it); the release raises both with the tags.
const Version = "0.3.0-rc.3"
