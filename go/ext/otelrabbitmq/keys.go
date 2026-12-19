package otelrabbitmq

import "go.opentelemetry.io/otel/attribute"

// Attribute keys: semantic conventions v1.45.0 (MQ3, MQ5; design MQ-D4: local
// constants, no older key generation in any mode) and the helper's own
// settlement and gauge keys (MQ13, MQ14; design MQ-D12, MQ-D13).
const (
	keySystemName       = attribute.Key("messaging.system.name")
	keyOperationName    = attribute.Key("messaging.operation.name")
	keyOperationType    = attribute.Key("messaging.operation.type")
	keyDestinationName  = attribute.Key("messaging.destination.name")
	keyDestinationTmpl  = attribute.Key("messaging.destination.template")
	keyDestinationAnon  = attribute.Key("messaging.destination.anonymous")
	keyDestinationTemp  = attribute.Key("messaging.destination.temporary")
	keyMessageID        = attribute.Key("messaging.message.id")
	keyConversationID   = attribute.Key("messaging.message.conversation_id")
	keyRoutingKey       = attribute.Key("rabbitmq.destination.routing_key")
	keyDeliveryTag      = attribute.Key("rabbitmq.message.delivery_tag")
	keyErrorType        = attribute.Key("error.type")
	keyServerAddress    = attribute.Key("server.address")
	keyServerPort       = attribute.Key("server.port")
	keySettlement       = attribute.Key("otelhelper.messaging.settlement")
	keyRequeue          = attribute.Key("otelhelper.messaging.requeue")
	keyGaugeQueueName   = attribute.Key("otelhelper.rabbitmq.queue.name")
	keyGaugeVhostName   = attribute.Key("otelhelper.rabbitmq.vhost.name")
	systemRabbitMQ      = "rabbitmq"
	operationPublish    = "publish"
	operationProcess    = "process"
	operationTypeSend   = "send"
	operationTypeProc   = "process"
	defaultExchangeName = "amq.default"
	settlementNack      = "nack"
	settlementReject    = "reject"
)

// Instrument names and units (MQ10, MQ14; design MQ-D13, MQ-D14).
const (
	metricOperationDuration = "messaging.client.operation.duration"
	metricSentMessages      = "messaging.client.sent.messages"
	metricConsumedMessages  = "messaging.client.consumed.messages"
	metricProcessDuration   = "messaging.process.duration"
	metricQueueMessages     = "otelhelper.rabbitmq.queue.messages"
)

// durationBuckets are the semconv advisory buckets of the two histograms
// (SC45/messaging-metrics.md; design MQ-D14).
var durationBuckets = []float64{0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10}

// error.type values of the helper's own outcomes (design MQ-D11, MQ-D24).
const (
	errorTypeBrokerNack     = "broker-nack"
	errorTypeConfirmTimeout = "confirm-timeout"
	errorTypeChannelError   = "channel-error"
	errorTypeOther          = "_OTHER"
)

// amqpReplyNames maps the AMQP 0-9-1 reply codes of channel and connection
// exceptions to their constant names in lower-hyphen form, the style of the
// semconv examples (SC45/rabbitmq.md:77; design MQ-D11 item 2).
var amqpReplyNames = map[int]string{
	311: "content-too-large",
	312: "no-route",
	313: "no-consumers",
	320: "connection-forced",
	402: "invalid-path",
	403: "access-refused",
	404: "not-found",
	405: "resource-locked",
	406: "precondition-failed",
	501: "frame-error",
	502: "syntax-error",
	503: "command-invalid",
	504: "channel-error",
	505: "unexpected-frame",
	506: "resource-error",
	530: "not-allowed",
	540: "not-implemented",
	541: "internal-error",
}
