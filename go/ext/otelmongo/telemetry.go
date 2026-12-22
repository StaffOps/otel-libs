package otelmongo

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"go.mongodb.org/mongo-driver/v2/bson"
	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/metric/noop"
	semconv "go.opentelemetry.io/otel/semconv/v1.45.0"
	"go.opentelemetry.io/otel/semconv/v1.45.0/dbconv"
	"go.opentelemetry.io/otel/trace"

	// The core links the exception-record hook of internal/exclog (ADR-014).
	_ "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/internal/exclog"
)

// Attribute keys (semantic conventions v1.45.0; db.mongodb.cursor_id is the
// MongoDB driver specification's, design MG-D2).
const (
	keyDBSystemName       = attribute.Key("db.system.name")
	keyDBSystemLegacy     = attribute.Key("db.system")
	keyDBNamespace        = attribute.Key("db.namespace")
	keyDBCollection       = attribute.Key("db.collection.name")
	keyDBOperation        = attribute.Key("db.operation.name")
	keyDBBatchSize        = attribute.Key("db.operation.batch.size")
	keyDBStatusCode       = attribute.Key("db.response.status_code")
	keyErrorType          = attribute.Key("error.type")
	keyServerAddress      = attribute.Key("server.address")
	keyServerPort         = attribute.Key("server.port")
	keyNetworkPeerAddress = attribute.Key("network.peer.address")
	keyNetworkPeerPort    = attribute.Key("network.peer.port")
	keyCursorID           = attribute.Key("db.mongodb.cursor_id")
)

// systemMongoDB is the db.system.name (and legacy db.system) value.
const systemMongoDB = "mongodb"

// attemptEventName is the span event of a failed attempt that was retried
// (owner rulings Q16 and Q19, design MG-D2).
const attemptEventName = "otelhelper.db.attempt_failed"

// errorTypeOther is error.type when nothing better is known.
const errorTypeOther = "_OTHER"

// operationDurationName is the semconv database duration instrument.
const operationDurationName = "db.client.operation.duration"

// envSemconvOptIn is the standard semantic-convention migration switch.
const envSemconvOptIn = "OTEL_SEMCONV_STABILITY_OPT_IN"

// opSpec describes one operation span: what the call targets and how its
// attempts are told apart.
type opSpec struct {
	name      string // db.operation.name: the command the call sends (design MG-D2 table)
	db        string // db.namespace; "" for none
	coll      string // db.collection.name; "" for none
	batch     int    // db.operation.batch.size when >= 2
	sensitive bool   // a sensitive command: no failure message (MG3)
	bulk      bool   // a bulk: a retry must repeat the txnNumber (MG-D2)
	// fromCommand: name is a placeholder; the first command started names
	// the span (a runCommand whose document could not be read).
	fromCommand bool
}

// telemetry is what every wrapper of one Client shares.
type telemetry struct {
	tracer       trace.Tracer
	hist         metric.Float64Histogram
	server       serverEndpoint
	legacy       bool
	metricTarget bool
}

func newTelemetry(server serverEndpoint, cfg *config) *telemetry {
	tp := cfg.tp
	if tp == nil {
		tp = otel.GetTracerProvider()
	}
	mp := cfg.mp
	if mp == nil {
		mp = otel.GetMeterProvider()
	}
	tracer := exclog.TracerProvider(tp,
		exclog.WithRecordAttributes(keyDBSystemName.String(systemMongoDB)),
		exclog.WithErrorAttributes(failureAttributes),
		exclog.WithMessage(recordMessage),
		exclog.WithScope(ScopeName, Version),
	).Tracer(ScopeName, trace.WithInstrumentationVersion(Version), trace.WithSchemaURL(semconv.SchemaURL))
	var hist metric.Float64Histogram = noop.Float64Histogram{}
	d, err := dbconv.NewClientOperationDuration(
		mp.Meter(ScopeName, metric.WithInstrumentationVersion(Version), metric.WithSchemaURL(semconv.SchemaURL)),
		metric.WithExplicitBucketBoundaries(0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10))
	if err != nil {
		diagLogger.Error("otelmongo: "+operationDurationName+" is not recorded: the instrument could not be created", "error", err)
	} else if h := d.Inst(); h != nil {
		hist = h
	}
	return &telemetry{tracer: tracer, hist: hist, server: server, legacy: legacyKeysEnabled(), metricTarget: cfg.metricTarget}
}

// legacyKeysEnabled is the contract rule "Database semconv opt-in": the legacy
// db.system key is emitted unless OTEL_SEMCONV_STABILITY_OPT_IN holds
// "database" without "database/dup" (the same reading as ext/otelsql).
func legacyKeysEnabled() bool {
	var stable, dup bool
	for _, v := range strings.Split(os.Getenv(envSemconvOptIn), ",") {
		switch asciiLower(strings.Trim(v, " \t\n\r\v\f")) {
		case "database":
			stable = true
		case "database/dup":
			dup = true
		}
	}
	return dup || !stable
}

// asciiLower lowercases A-Z only (contract design D1 "ASCII case folding").
func asciiLower(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'A' <= c && c <= 'Z' {
			b[i] = c + ('a' - 'A')
		}
	}
	return string(b)
}

// spanName is the semconv name (v1.45 database-spans "Name"): {op} {collection},
// else {op} {namespace}, else {op} {server.address[:server.port]}, else {op}.
func (t *telemetry) spanName(spec opSpec) string {
	switch {
	case spec.name == "":
		return systemMongoDB
	case spec.coll != "":
		return spec.name + " " + spec.coll
	case spec.db != "":
		return spec.name + " " + spec.db
	case t.server.address != "" && t.server.port != 0:
		return spec.name + " " + t.server.address + ":" + strconv.Itoa(t.server.port)
	case t.server.address != "":
		return spec.name + " " + t.server.address
	}
	return spec.name
}

// spanAttributes are the attributes a span gets at its start.
func (t *telemetry) spanAttributes(spec opSpec) []attribute.KeyValue {
	attrs := make([]attribute.KeyValue, 0, 9)
	attrs = append(attrs, keyDBSystemName.String(systemMongoDB))
	if t.legacy {
		attrs = append(attrs, keyDBSystemLegacy.String(systemMongoDB))
	}
	if spec.db != "" {
		attrs = append(attrs, keyDBNamespace.String(spec.db))
	}
	if spec.coll != "" {
		attrs = append(attrs, keyDBCollection.String(spec.coll))
	}
	if spec.name != "" {
		attrs = append(attrs, keyDBOperation.String(spec.name))
	}
	if spec.batch >= 2 {
		attrs = append(attrs, keyDBBatchSize.Int(spec.batch))
	}
	return append(attrs, t.serverAttributes()...)
}

func (t *telemetry) serverAttributes() []attribute.KeyValue {
	if t.server.address == "" {
		return nil
	}
	attrs := []attribute.KeyValue{keyServerAddress.String(t.server.address)}
	if t.server.port != 0 {
		attrs = append(attrs, keyServerPort.Int(t.server.port))
	}
	return attrs
}

// metricAttributes are the MG6 attributes of a point: never network.peer.*,
// cursor ids or the legacy key; db.namespace and db.collection.name only with
// the metric target on.
func (t *telemetry) metricAttributes(spec opSpec, failure []attribute.KeyValue) []attribute.KeyValue {
	attrs := make([]attribute.KeyValue, 0, 8)
	attrs = append(attrs, keyDBSystemName.String(systemMongoDB))
	if t.metricTarget && spec.db != "" {
		attrs = append(attrs, keyDBNamespace.String(spec.db))
	}
	if t.metricTarget && spec.coll != "" {
		attrs = append(attrs, keyDBCollection.String(spec.coll))
	}
	if spec.name != "" {
		attrs = append(attrs, keyDBOperation.String(spec.name))
	}
	attrs = append(attrs, t.serverAttributes()...)
	return append(attrs, failure...)
}

// startSpan starts a CLIENT span of spec at start under ctx's span.
func (t *telemetry) startSpan(ctx context.Context, spec opSpec, start time.Time, links ...trace.Link) (context.Context, trace.Span) {
	opts := []trace.SpanStartOption{
		trace.WithSpanKind(trace.SpanKindClient),
		trace.WithTimestamp(start),
		trace.WithAttributes(t.spanAttributes(spec)...),
	}
	if len(links) > 0 {
		opts = append(opts, trace.WithLinks(links...))
	}
	return t.tracer.Start(ctx, t.spanName(spec), opts...)
}

// outcome of an operation (design MG-D5).
type outcome int

const (
	outcomeSuccess outcome = iota
	outcomeCancelled
	outcomeFailure
)

// classify applies MG4: no error, or mongo.ErrNoDocuments (an empty result),
// is a success; the caller's cancellation is not a failure; anything else
// (a timeout included) is. Cancellation is the core's D15 rule
// (specs/messaging-instrumentation MX14 review M2): every leaf of err's tree is
// context.Canceled or a gRPC Canceled status, so errors.Join(ctx.Err(),
// realErr) is a failure.
func classify(err error) outcome {
	switch {
	case err == nil, errors.Is(err, mongo.ErrNoDocuments):
		return outcomeSuccess
	case isCancellation(err):
		return outcomeCancelled
	}
	return outcomeFailure
}

// isCancellation is the core's rule through internal/exclog; while the core
// is not linked (never in practice: this package imports it), errors.Is.
func isCancellation(err error) bool {
	if exclog.IsCancellation != nil {
		return exclog.IsCancellation(err)
	}
	return errors.Is(err, context.Canceled)
}

// finish ends span at end with the outcome of err, writes the failure record
// through internal/exclog (in the span's context, sampled or not) and records
// the duration point in ctx, the span's context, so the exemplar names the
// operation span (design MG-D6).
func (t *telemetry) finish(ctx context.Context, span trace.Span, spec opSpec, start, end time.Time, err error) {
	var failure []attribute.KeyValue
	if classify(err) == outcomeFailure {
		failure = failureAttributes(err)
		span.SetAttributes(failure...)
		span.SetStatus(codes.Error, "")
		span.RecordError(recordError(err, spec.sensitive), trace.WithTimestamp(end))
	}
	span.End(trace.WithTimestamp(end))
	elapsed := end.Sub(start)
	if elapsed < 0 {
		elapsed = 0
	}
	t.hist.Record(ctx, elapsed.Seconds(), metric.WithAttributeSet(attribute.NewSet(t.metricAttributes(spec, failure)...)))
}

// failureAttributes are db.response.status_code and error.type of a failure:
// the server code (serverCode) twice, else error.type = the D15 default type.
func failureAttributes(err error) []attribute.KeyValue {
	if code, ok := serverCode(err); ok {
		return []attribute.KeyValue{keyDBStatusCode.String(code), keyErrorType.String(code)}
	}
	return []attribute.KeyValue{keyErrorType.String(errorType(err))}
}

// errorType is the D15 default type (the core's rule through
// internal/exclog) of failureCause(err), else _OTHER.
func errorType(err error) (s string) {
	defer func() {
		if recover() != nil || s == "" {
			s = errorTypeOther
		}
	}()
	err = failureCause(err)
	if exclog.TypeOf != nil {
		return exclog.TypeOf(err)
	}
	return fmt.Sprintf("%T", err)
}

// failureCause is the error whose type names a failure (design MG-D5,
// corrected 2026-12-11): semconv v1.45 db/mongodb.md note [5] prefers the
// original error to a generic wrapper. The driver wraps every client-side
// failure in a code-less mongo.CommandError around its internal
// x/mongo/driver.Error (mongo.wrapErrors), so a timeout, a closed connection
// and a server error would otherwise share one type. The caller's deadline
// is context.DeadlineExceeded, which the driver wraps when a read or write
// hits the context deadline (x/mongo/driver/topology transformNetworkError);
// any other failure skips the code-less wrappers (mongo.LabeledError values
// without a positive code that wrap another error) down to the first other
// error, such as a network failure's x/mongo/driver/topology.ConnectionError.
// A chain of labeled errors only (a server error, a code-less server reply)
// keeps err. No x/mongo/driver import (MG-D5 item 4).
func failureCause(err error) error {
	if errors.Is(err, context.DeadlineExceeded) {
		return context.DeadlineExceeded
	}
	for e := err; e != nil; e = errors.Unwrap(e) {
		if codelessWrapper(e) {
			continue
		}
		if _, labeled := e.(mongo.LabeledError); labeled { //nolint:errorlint // this link only, not the chain
			return err
		}
		return e
	}
	return err
}

// codelessWrapper reports whether e is a driver wrapper without a server
// code: a mongo.LabeledError that wraps another error and whose codes are
// all zero.
func codelessWrapper(e error) bool {
	if _, labeled := e.(mongo.LabeledError); !labeled || errors.Unwrap(e) == nil { //nolint:errorlint // this link only
		return false
	}
	for _, c := range mongo.ErrorCodes(e) {
		if c > 0 {
			return false
		}
	}
	return true
}

// serverCode is the server code of a failure as a decimal string (design
// MG-D5): for a bulk write the write error with the lowest request index, then
// the first write-concern error, then the client bulk's top-level error; else
// the first positive code of mongo.ErrorCodes (a client-side error reports
// [0], which is not a server code).
func serverCode(err error) (string, bool) {
	var bwe mongo.BulkWriteException
	if errors.As(err, &bwe) {
		if c, ok := bulkWriteCode(bwe); ok {
			return c, true
		}
	}
	var cbwe mongo.ClientBulkWriteException
	if errors.As(err, &cbwe) {
		if c, ok := clientBulkWriteCode(cbwe); ok {
			return c, true
		}
	}
	for _, c := range mongo.ErrorCodes(err) {
		if c > 0 {
			return strconv.Itoa(c), true
		}
	}
	return "", false
}

func bulkWriteCode(e mongo.BulkWriteException) (string, bool) {
	best, found := 0, false
	for _, we := range e.WriteErrors {
		if we.Code > 0 && (!found || we.Index < best) {
			best, found = we.Index, true
		}
	}
	if found {
		for _, we := range e.WriteErrors {
			if we.Index == best && we.Code > 0 {
				return strconv.Itoa(we.Code), true
			}
		}
	}
	if e.WriteConcernError != nil && e.WriteConcernError.Code > 0 {
		return strconv.Itoa(e.WriteConcernError.Code), true
	}
	return "", false
}

func clientBulkWriteCode(e mongo.ClientBulkWriteException) (string, bool) {
	best, found := 0, false
	for i, we := range e.WriteErrors {
		if we.Code > 0 && (!found || i < best) {
			best, found = i, true
		}
	}
	if found {
		return strconv.Itoa(e.WriteErrors[best].Code), true
	}
	for _, wce := range e.WriteConcernErrors {
		if wce.Code > 0 {
			return strconv.Itoa(wce.Code), true
		}
	}
	if e.WriteError != nil && e.WriteError.Code > 0 {
		return strconv.Itoa(e.WriteError.Code), true
	}
	return "", false
}

// sensitiveError marks the failure of a sensitive command: its record carries
// no message (MG3, MG5). Its type and codes are the wrapped error's.
type sensitiveError struct{ err error }

func (s sensitiveError) Error() string     { return "" }
func (s sensitiveError) Unwrap() error     { return s.err }
func (s sensitiveError) ErrorType() string { return errorType(s.err) }

// typedError gives the span's exception event and the record the type of
// errorType (failureCause), the same as the span's error.type of a failure
// without a server code.
type typedError struct{ err error }

func (t typedError) Error() string     { return t.err.Error() }
func (t typedError) Unwrap() error     { return t.err }
func (t typedError) ErrorType() string { return errorType(t.err) }

func recordError(err error, sensitive bool) error {
	if sensitive {
		return sensitiveError{err: err}
	}
	return typedError{err: err}
}

// recordMessage is the record text of err (exclog.WithMessage): empty for a
// sensitive command, else the error's text.
func recordMessage(err error) string {
	var s sensitiveError
	if errors.As(err, &s) {
		return ""
	}
	return err.Error()
}

// sensitiveCommands are the commands whose content and failure text are never
// recorded (MongoDB command logging and monitoring specification, "Security";
// design MG-D4). Compared in lower case.
var sensitiveCommands = map[string]bool{
	"authenticate": true, "saslstart": true, "saslcontinue": true, "getnonce": true,
	"createuser": true, "updateuser": true, "copydbgetnonce": true, "copydbsaslstart": true, "copydb": true,
}

// commandSpec is the spec of a runCommand: the command's first key names the
// operation (design MG-D2 table); a hello or isMaster with
// speculativeAuthenticate is sensitive too.
func commandSpec(db string, cmd any) opSpec {
	spec := opSpec{db: db, name: "runCommand", fromCommand: true}
	raw, err := marshalCommand(cmd)
	if err != nil {
		return spec
	}
	elem, err := raw.IndexErr(0)
	if err != nil {
		return spec
	}
	key, err := elem.KeyErr()
	if err != nil || key == "" {
		return spec
	}
	spec.name, spec.fromCommand = key, false
	lower := asciiLower(key)
	spec.sensitive = sensitiveCommands[lower]
	if lower == "hello" || lower == "ismaster" {
		if _, err := raw.LookupErr("speculativeAuthenticate"); err == nil {
			spec.sensitive = true
		}
	}
	return spec
}

// marshalCommand encodes a runCommand argument; a bson.Raw is used as is.
func marshalCommand(cmd any) (raw bson.Raw, err error) {
	defer func() {
		if p := recover(); p != nil {
			raw, err = nil, fmt.Errorf("otelmongo: command not encodable: %v", p)
		}
	}()
	if r, ok := cmd.(bson.Raw); ok {
		return r, nil
	}
	b, err := bson.Marshal(cmd)
	return bson.Raw(b), err
}

// bulkOperationName is db.operation.name of a collection bulkWrite (design
// MG-D2): the command of a single model type (insert, update, delete), else
// bulkWrite. [UpdateOne, UpdateMany] and [UpdateOne, ReplaceOne] are mixed.
func bulkOperationName(models []mongo.WriteModel) string {
	first := ""
	for i, m := range models {
		k := modelKind(m)
		if k == "" || (i > 0 && k != first) {
			return "bulkWrite"
		}
		first = k
	}
	switch first {
	case "InsertOne":
		return "insert"
	case "UpdateOne", "UpdateMany", "ReplaceOne":
		return "update"
	case "DeleteOne", "DeleteMany":
		return "delete"
	}
	return "bulkWrite"
}

func modelKind(m mongo.WriteModel) string {
	switch m.(type) {
	case *mongo.InsertOneModel:
		return "InsertOne"
	case *mongo.UpdateOneModel:
		return "UpdateOne"
	case *mongo.UpdateManyModel:
		return "UpdateMany"
	case *mongo.ReplaceOneModel:
		return "ReplaceOne"
	case *mongo.DeleteOneModel:
		return "DeleteOne"
	case *mongo.DeleteManyModel:
		return "DeleteMany"
	}
	return ""
}
