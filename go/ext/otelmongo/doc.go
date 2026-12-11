// Package otelmongo provides OpenTelemetry instrumentation for the MongoDB Go
// driver v2 (go.mongodb.org/mongo-driver/v2, v2.5.0 or later): wrapper types
// over the driver's, built by Connect (specs/mongodb-instrumentation, design
// MG-D3; the driver has no operation-level hook).
//
// Usage:
//
//	shutdown, err := otelhelper.Setup(ctx) // first: Connect takes the global providers
//	client, err := otelmongo.Connect(ctx, "mongodb://db.example.com:27017/?replicaSet=rs0")
//	if err != nil { ... }
//	defer client.Disconnect(ctx)
//	orders := client.Database("shop").Collection("orders")
//	_, err = orders.InsertOne(ctx, bson.D{{Key: "_id", Value: 1}})
//
// Connect takes the connection string, which is also the configured address
// of every span and point, and Options: WithClientOptions (driver client
// options; a command monitor among them still receives every event),
// WithTracerProvider, WithMeterProvider, WithoutMetricTarget. An empty or
// unreadable connection string is an error before the driver is called. A
// second ApplyURI passed through WithClientOptions changes where the driver
// connects, not the address the telemetry reports. The
// types Client, Database, Collection, IndexView, SearchIndexView, Cursor,
// ChangeStream and Session have the driver types' methods (a test compares
// the method sets with every driver bump); Unwrap returns the driver value,
// whose calls are not instrumented.
//
// Spans (semantic conventions v1.45.0): one CLIENT span per API call, retries,
// server selection and pool checkout included, named "{operation}
// {collection}" (else "{operation} {database}", else "{operation}
// {server.address}"), with db.system.name=mongodb, db.namespace,
// db.collection.name, db.operation.name (the command the call sends: insert
// for InsertOne and InsertMany, aggregate for CountDocuments, count for
// EstimatedDocumentCount, findAndModify for FindOneAnd*, the first key of a
// RunCommand document), server.address (and server.port for a single endpoint
// on another port than 27017) from the connection string, and the last
// attempt's server in network.peer.address / network.peer.port. A bulkWrite of
// two models or more carries db.operation.batch.size; InsertMany does not. The
// legacy db.system key is added unless OTEL_SEMCONV_STABILITY_OPT_IN holds
// "database" without "database/dup". No query text is recorded
// (db.query.text, db.statement, db.query.summary are never set).
//
// Cursors and change streams: each getMore the caller's Next, TryNext or All
// sends is a span "getMore {collection}", a sibling of the span that created
// the cursor, with db.mongodb.cursor_id and a link to that span; a call served
// from the buffered batch sends nothing and has no span; All is one span. An
// idle change stream or tailable cursor has about one getMore span per await
// period. A change-stream resume ends the failed getMore span with its error
// and starts an "aggregate" span. killCursors and endSessions have no span.
//
// Transactions: Session.CommitTransaction and AbortTransaction are spans
// "commitTransaction admin" / "abortTransaction admin" when they send a
// command (an abort is never ERROR: the driver swallows its errors);
// Session.WithTransaction is an INTERNAL span "transaction" without db.*
// attributes, the parent of the callback's operations and of the commits the
// driver sends. Pass a session to the wrapper's operations with
// NewSessionContext; the callbacks of Client.UseSession and
// Session.WithTransaction get a context SessionFromContext reads.
//
// Failures: a call that returns an error ends ERROR with an empty description;
// a server code becomes db.response.status_code and error.type (for a bulk
// write, the write error with the lowest request index, then the write-concern
// error); without one, error.type is the Go error type of the cause, not of
// the driver's code-less mongo.CommandError wrapper: the caller's deadline is
// context.deadlineExceededError, a network failure the driver's
// topology.ConnectionError (semconv db/mongodb.md note [5]). mongo.ErrNoDocuments
// and the caller's cancellation (context.Canceled) are not failures; a timeout
// is. A failed attempt that the driver retried is a span event
// otelhelper.db.attempt_failed (error.type, the code, the attempt's peer, no
// message). The exception event keeps exception.type only; the error text goes
// to one ERROR log record in the span's context, sampled or not, through the
// helper's log channel, with db.system.name and the codes; a sensitive command
// (createUser, saslStart, ...) records no text. Unsampled calls keep their
// record, whose trace_id points at a trace the backend does not store. A
// driver call that panics ends its span ERROR (the record names the panic's
// type only) and records the point; the panic goes on to the caller.
//
// Metric: db.client.operation.duration (s, semconv buckets) once per call,
// equal to the span's duration, recorded in the span's context (its exemplar
// is the operation span), with db.system.name, db.namespace,
// db.collection.name (both dropped by WithoutMetricTarget), db.operation.name,
// server.address / server.port and, on a failure, error.type and
// db.response.status_code; never network.peer.*, cursor ids or query text.
//
// Scope: spans, the metric and the records are under StaffOps.OtelHelper.Mongo
// (ScopeName) with the module version, a scope the helper's
// WithDisabledTracers never disables.
//
// Not instrumented (recorded gaps): GridFS (Database.GridFSBucket returns the
// driver's bucket) and client-side encryption (mongo.ClientEncryption needs
// Unwrap()); libraries, ODMs and helpers that take or build *mongo.Client or
// *mongo.Collection themselves bypass the wrappers and emit nothing.
//
// Dependencies: this module requires the helper's core module
// (github.com/staffops/otel-libs/go) for the record channel.
package otelmongo
