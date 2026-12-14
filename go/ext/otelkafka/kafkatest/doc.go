// Package kafkatest holds the Go Kafka probe of the k8s01 messaging check
// (specs/messaging-instrumentation MX15, design MQ-D22; testing/k8s/messaging/):
// cmd/kafkaprobe drives ext/otelkafka and franz-go against a real broker and
// exports through the helper. It has no library code and is never released: a
// test tool, built into a test image only.
//
// It is a module of its own so that the probe stays out of ext/otelkafka's
// released module, its coverage gate and its govulncheck scope. Its go.mod
// lists the same requirements as ext/otelkafka (go.sum is a copy of that
// module's), with replace directives to the branch's core and ext/otelkafka.
package kafkatest
