package otelmongo

import (
	"context"

	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
	"go.mongodb.org/mongo-driver/v2/mongo/readpref"
)

// Client wraps *mongo.Client: each method that sends commands has one CLIENT
// span per call (specs/mongodb-instrumentation MG2). Build it with Connect.
type Client struct {
	c *mongo.Client
	t *telemetry
}

// Connect builds the driver client for uri, with the helper's command monitor
// in front of any monitor the client options carry, and returns the wrapper.
// uri is the configured address of every span and point (server.address,
// server.port; design MG-D2): an empty or unreadable uri is an error before
// the driver is called (contract R8). ctx is accepted for the helper's
// contract; the v2 driver's Connect takes none and connects lazily.
//
// Call it after otelhelper.Setup: the default providers are the global ones
// when Connect runs. A second ApplyURI among the client options changes where
// the driver connects, not the configured address the telemetry reports.
func Connect(ctx context.Context, uri string, opts ...Option) (*Client, error) {
	_ = ctx
	server, err := configuredAddress(uri)
	if err != nil {
		return nil, err
	}
	cfg := newConfig(opts)
	dc, err := mongo.Connect(clientOptions(uri, cfg)...)
	if err != nil {
		return nil, err
	}
	return &Client{c: dc, t: newTelemetry(server, cfg)}, nil
}

// clientOptions are the driver options of Connect: uri, then the
// application's options, then the helper's monitor chained in front of the
// application's. The last element sets Monitor only: options.Client() would
// also set a default HTTPClient, which MergeClientOptions would let replace
// the application's SetHTTPClient.
func clientOptions(uri string, cfg *config) []*options.ClientOptions {
	all := append([]*options.ClientOptions{options.Client().ApplyURI(uri)}, cfg.clientOpts...)
	next := options.MergeClientOptions(all...).Monitor
	return append(all, &options.ClientOptions{Monitor: newMonitor(next)})
}

// Unwrap returns the driver client. Its calls are not instrumented.
func (c *Client) Unwrap() *mongo.Client { return c.c }

// AppendDriverInfo is mongo.Client.AppendDriverInfo (no command).
func (c *Client) AppendDriverInfo(info options.DriverInfo) { c.c.AppendDriverInfo(info) }

// Disconnect is mongo.Client.Disconnect. Its endSessions command is cleanup:
// no span.
func (c *Client) Disconnect(ctx context.Context) error { return c.c.Disconnect(ctx) }

// Ping sends ping on admin: span "ping admin".
func (c *Client) Ping(ctx context.Context, rp *readpref.ReadPref) error {
	return run0(c.t, ctx, opSpec{name: "ping", db: "admin"}, func(ctx context.Context) error {
		return c.c.Ping(ctx, rp)
	})
}

// StartSession is mongo.Client.StartSession (no command); the session's
// commit and abort have spans.
func (c *Client) StartSession(opts ...options.Lister[options.SessionOptions]) (*Session, error) {
	s, err := c.c.StartSession(opts...)
	if err != nil {
		return nil, err
	}
	return &Session{s: s, client: c}, nil
}

// Database returns the wrapper of a database.
func (c *Client) Database(name string, opts ...options.Lister[options.DatabaseOptions]) *Database {
	return &Database{d: c.c.Database(name, opts...), client: c}
}

// ListDatabases sends listDatabases on admin.
func (c *Client) ListDatabases(ctx context.Context, filter any, opts ...options.Lister[options.ListDatabasesOptions]) (mongo.ListDatabasesResult, error) {
	return run(c.t, ctx, opSpec{name: "listDatabases", db: "admin"}, func(ctx context.Context) (mongo.ListDatabasesResult, error) {
		return c.c.ListDatabases(ctx, filter, opts...)
	})
}

// ListDatabaseNames sends listDatabases on admin.
func (c *Client) ListDatabaseNames(ctx context.Context, filter any, opts ...options.Lister[options.ListDatabasesOptions]) ([]string, error) {
	return run(c.t, ctx, opSpec{name: "listDatabases", db: "admin"}, func(ctx context.Context) ([]string, error) {
		return c.c.ListDatabaseNames(ctx, filter, opts...)
	})
}

// UseSession is mongo.Client.UseSession; fn's context carries the session
// (SessionFromContext returns its wrapper).
func (c *Client) UseSession(ctx context.Context, fn func(context.Context) error) error {
	return c.c.UseSession(ctx, func(sctx context.Context) error { return fn(c.sessionContext(sctx)) })
}

// UseSessionWithOptions is mongo.Client.UseSessionWithOptions; fn's context
// carries the session.
func (c *Client) UseSessionWithOptions(ctx context.Context, opts *options.SessionOptionsBuilder, fn func(context.Context) error) error {
	return c.c.UseSessionWithOptions(ctx, opts, func(sctx context.Context) error { return fn(c.sessionContext(sctx)) })
}

// Watch opens a change stream on the deployment: span "aggregate admin".
func (c *Client) Watch(ctx context.Context, pipeline any, opts ...options.Lister[options.ChangeStreamOptions]) (*ChangeStream, error) {
	return watch(c.t, ctx, opSpec{name: "aggregate", db: "admin"}, func(ctx context.Context) (*mongo.ChangeStream, error) {
		return c.c.Watch(ctx, pipeline, opts...)
	})
}

// NumberSessionsInProgress is mongo.Client.NumberSessionsInProgress.
func (c *Client) NumberSessionsInProgress() int { return c.c.NumberSessionsInProgress() }

// BulkWrite is a client bulkWrite: one span "bulkWrite admin" whatever the
// number of batches, with db.operation.batch.size for two writes or more. An
// empty list is refused by the driver before any command: no span.
func (c *Client) BulkWrite(ctx context.Context, writes []mongo.ClientBulkWrite, opts ...options.Lister[options.ClientBulkWriteOptions]) (*mongo.ClientBulkWriteResult, error) {
	if len(writes) == 0 {
		return c.c.BulkWrite(ctx, writes, opts...)
	}
	return run(c.t, ctx, opSpec{name: "bulkWrite", db: "admin", batch: len(writes), bulk: true}, func(ctx context.Context) (*mongo.ClientBulkWriteResult, error) {
		return c.c.BulkWrite(ctx, writes, opts...)
	})
}

// sessionContext adds the wrapper of the driver session sctx carries.
func (c *Client) sessionContext(sctx context.Context) context.Context {
	if ds := mongo.SessionFromContext(sctx); ds != nil {
		return context.WithValue(sctx, sessionKey{}, &Session{s: ds, client: c})
	}
	return sctx
}

// ── shared call shapes ───────────────────────────────────────────────────

// run is one operation span around call.
func run[T any](t *telemetry, ctx context.Context, spec opSpec, call func(context.Context) (T, error)) (T, error) {
	ctx, op := t.startOp(ctx, spec)
	defer op.endOnPanic()
	v, err := call(ctx)
	op.end(err)
	return v, err
}

// run0 is run for a call that returns only an error.
func run0(t *telemetry, ctx context.Context, spec opSpec, call func(context.Context) error) error {
	ctx, op := t.startOp(ctx, spec)
	defer op.endOnPanic()
	err := call(ctx)
	op.end(err)
	return err
}

// single is run for a call that returns a *mongo.SingleResult: the result's
// error ends the span (mongo.ErrNoDocuments is an empty result, not a
// failure). Reading it here loads the document the result already holds.
func single(t *telemetry, ctx context.Context, spec opSpec, call func(context.Context) *mongo.SingleResult) *mongo.SingleResult {
	ctx, op := t.startOp(ctx, spec)
	defer op.endOnPanic()
	sr := call(ctx)
	var err error
	if sr != nil {
		err = sr.Err()
	}
	op.end(err)
	return sr
}

// cursor is run for a call that returns a cursor: the span gets the cursor id
// while the cursor stays open, and the cursor's getMore spans link to it.
func cursor(t *telemetry, ctx context.Context, spec opSpec, call func(context.Context) (*mongo.Cursor, error)) (*Cursor, error) {
	ctx, op := t.startOp(ctx, spec)
	defer op.endOnPanic()
	cur, err := call(ctx)
	if cur != nil {
		op.setCursorID(cur.ID())
	}
	op.end(err)
	if cur == nil {
		return nil, err
	}
	return &Cursor{c: cur, t: t, template: opSpec{db: spec.db, coll: spec.coll}, link: newLinkTarget(op.spanContext())}, err
}

// watch is cursor for a change stream.
func watch(t *telemetry, ctx context.Context, spec opSpec, call func(context.Context) (*mongo.ChangeStream, error)) (*ChangeStream, error) {
	ctx, op := t.startOp(ctx, spec)
	defer op.endOnPanic()
	cs, err := call(ctx)
	if cs != nil {
		op.setCursorID(cs.ID())
	}
	op.end(err)
	if cs == nil {
		return nil, err
	}
	return &ChangeStream{cs: cs, t: t, template: opSpec{db: spec.db, coll: spec.coll}, link: newLinkTarget(op.spanContext())}, err
}
