package otelaws

import (
	"context"
	"testing"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	ddbtypes "github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
	"github.com/aws/aws-sdk-go-v2/service/sns"
	"github.com/aws/aws-sdk-go-v2/service/sqs"
	"go.opentelemetry.io/otel/attribute"
)

// TestMessagingSystemModes (specs/semconv-v1.45 SV3, design SV-D4): SQS and SNS
// spans always carry messaging.system.name; messaging.system stays with its
// v1.43 value unless the variable holds messaging without messaging/dup.
func TestMessagingSystemModes(t *testing.T) {
	for optIn, legacy := range map[string]bool{
		"": true, "http,database,rpc": true, "messaging/dup": true, "messaging,messaging/dup": true,
		"messaging": false, "rpc, Messaging ": false,
	} {
		t.Run("optin="+optIn, func(t *testing.T) {
			t.Setenv(envSemconvOptIn, optIn)
			exp := installTracer(t)
			cfg := fakeConfig(awsFake(t))
			Instrument(&cfg)
			ctx := context.Background()
			_, _ = sqs.NewFromConfig(cfg).SendMessage(ctx, &sqs.SendMessageInput{QueueUrl: aws.String("https://sqs.us-east-1.amazonaws.com/123456789012/q"), MessageBody: aws.String("m")})
			const topic = "arn:aws:sns:us-east-1:123456789012:orders"
			_, _ = sns.NewFromConfig(cfg).Publish(ctx, &sns.PublishInput{TopicArn: aws.String(topic), Message: aws.String("m")})
			spans := exp.GetSpans()
			if len(spans) != 2 {
				t.Fatalf("got %d spans, want 2", len(spans))
			}
			for i, want := range []struct{ name, system, old, op string }{
				{"SQS.SendMessage", "aws.sqs", "aws_sqs", "SendMessage"},
				{"SNS.Publish", "aws.sns", "aws.sns", "Publish"},
			} {
				set := attribute.NewSet(spans[i].Attributes...)
				if spans[i].Name != want.name {
					t.Errorf("span %d = %s, want %s", i, spans[i].Name, want.name)
				}
				if v, _ := set.Value("messaging.system.name"); v.AsString() != want.system {
					t.Errorf("%s: messaging.system.name = %q, want %q", want.name, v.AsString(), want.system)
				}
				if v, ok := set.Value("messaging.system"); ok != legacy || (ok && v.AsString() != want.old) {
					t.Errorf("%s: messaging.system = %q (present %v), want present %v with %q", want.name, v.AsString(), ok, legacy, want.old)
				}
				if v, _ := set.Value("messaging.operation.name"); v.AsString() != want.op {
					t.Errorf("%s: messaging.operation.name = %q, want %q", want.name, v.AsString(), want.op)
				}
			}
			snsSet := attribute.NewSet(spans[1].Attributes...)
			if v, _ := snsSet.Value("aws.sns.topic.arn"); v.AsString() != topic {
				t.Errorf("aws.sns.topic.arn = %q, want %q (B23)", v.AsString(), topic)
			}
		})
	}
}

// A messaging span is recognized by either key and either spelling, and both
// keys in one batch give one system.
func TestMessagingSystemInputs(t *testing.T) {
	for _, in := range [][]attribute.KeyValue{
		{messagingSystemNameKey.String("aws.sqs")},
		{messagingSystemNameKey.String("aws_sqs")},
		{messagingSystemKey.String("aws.sqs")},
		{messagingSystemKey.String("aws_sqs")},
		{messagingSystemNameKey.String("aws.sqs"), messagingSystemKey.String("aws_sqs")},
	} {
		got := mapAttributes(in, legacyKeys{messaging: true}, "SendMessage")
		set := attribute.NewSet(got...)
		name, _ := set.Value(messagingSystemNameKey)
		old, _ := set.Value(messagingSystemKey)
		op, _ := set.Value(messagingOpKey)
		if len(got) != 3 || name.AsString() != "aws.sqs" || old.AsString() != "aws_sqs" || op.AsString() != "SendMessage" {
			t.Errorf("mapAttributes(%v) = %v", in, got)
		}
	}
	other := attribute.NewSet(mapAttributes([]attribute.KeyValue{messagingSystemNameKey.String("aws.new")}, legacyKeys{}, "")...)
	if v, _ := other.Value(messagingSystemNameKey); v.AsString() != "aws.new" || other.HasValue(messagingSystemKey) {
		t.Errorf("an unknown system must pass unchanged: %v", other.ToSlice())
	}
}

// B23: DynamoDB spans gain db.operation.name.
func TestDynamoDBOperationName(t *testing.T) {
	exp := installTracer(t)
	cfg := fakeConfig(awsFake(t))
	Instrument(&cfg)
	_, _ = dynamodb.NewFromConfig(cfg).PutItem(context.Background(), &dynamodb.PutItemInput{TableName: aws.String("T"),
		Item: map[string]ddbtypes.AttributeValue{"pk": &ddbtypes.AttributeValueMemberS{Value: "v"}}})
	set := attribute.NewSet(exp.GetSpans()[0].Attributes...)
	if v, _ := set.Value("db.operation.name"); v.AsString() != "PutItem" {
		t.Errorf("db.operation.name = %q, want PutItem", v.AsString())
	}
}
