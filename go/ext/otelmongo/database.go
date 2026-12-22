package otelmongo

import (
	"context"

	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
)

// Database wraps *mongo.Database.
type Database struct {
	d      *mongo.Database
	client *Client
}

func (db *Database) spec(op string) opSpec { return opSpec{name: op, db: db.d.Name()} }

// Unwrap returns the driver database. Its calls are not instrumented.
func (db *Database) Unwrap() *mongo.Database { return db.d }

// Client returns the wrapper of the database's client.
func (db *Database) Client() *Client { return db.client }

// Name is the database name.
func (db *Database) Name() string { return db.d.Name() }

// Collection returns the wrapper of a collection.
func (db *Database) Collection(name string, opts ...options.Lister[options.CollectionOptions]) *Collection {
	return &Collection{c: db.d.Collection(name, opts...), client: db.client}
}

// Aggregate runs a database aggregation: span "aggregate {db}".
func (db *Database) Aggregate(ctx context.Context, pipeline any, opts ...options.Lister[options.AggregateOptions]) (*Cursor, error) {
	return cursor(db.client.t, ctx, db.spec("aggregate"), func(ctx context.Context) (*mongo.Cursor, error) {
		return db.d.Aggregate(ctx, pipeline, opts...)
	})
}

// RunCommand runs a command: db.operation.name is the command's first key
// (design MG-D2; cardinality bounded by the commands the application runs).
// A sensitive command (createUser, saslStart, ...) records no failure text.
func (db *Database) RunCommand(ctx context.Context, runCommand any, opts ...options.Lister[options.RunCmdOptions]) *mongo.SingleResult {
	return single(db.client.t, ctx, commandSpec(db.d.Name(), runCommand), func(ctx context.Context) *mongo.SingleResult {
		return db.d.RunCommand(ctx, runCommand, opts...)
	})
}

// RunCommandCursor is RunCommand for a command that returns a cursor.
func (db *Database) RunCommandCursor(ctx context.Context, runCommand any, opts ...options.Lister[options.RunCmdOptions]) (*Cursor, error) {
	return cursor(db.client.t, ctx, commandSpec(db.d.Name(), runCommand), func(ctx context.Context) (*mongo.Cursor, error) {
		return db.d.RunCommandCursor(ctx, runCommand, opts...)
	})
}

// Drop sends dropDatabase.
func (db *Database) Drop(ctx context.Context) error {
	return run0(db.client.t, ctx, db.spec("dropDatabase"), db.d.Drop)
}

// ListCollectionSpecifications sends listCollections.
func (db *Database) ListCollectionSpecifications(ctx context.Context, filter any, opts ...options.Lister[options.ListCollectionsOptions]) ([]mongo.CollectionSpecification, error) {
	return run(db.client.t, ctx, db.spec("listCollections"), func(ctx context.Context) ([]mongo.CollectionSpecification, error) {
		return db.d.ListCollectionSpecifications(ctx, filter, opts...)
	})
}

// ListCollections sends listCollections and returns its cursor.
func (db *Database) ListCollections(ctx context.Context, filter any, opts ...options.Lister[options.ListCollectionsOptions]) (*Cursor, error) {
	return cursor(db.client.t, ctx, db.spec("listCollections"), func(ctx context.Context) (*mongo.Cursor, error) {
		return db.d.ListCollections(ctx, filter, opts...)
	})
}

// ListCollectionNames sends listCollections.
func (db *Database) ListCollectionNames(ctx context.Context, filter any, opts ...options.Lister[options.ListCollectionsOptions]) ([]string, error) {
	return run(db.client.t, ctx, db.spec("listCollections"), func(ctx context.Context) ([]string, error) {
		return db.d.ListCollectionNames(ctx, filter, opts...)
	})
}

// Watch opens a change stream on the database: span "aggregate {db}".
func (db *Database) Watch(ctx context.Context, pipeline any, opts ...options.Lister[options.ChangeStreamOptions]) (*ChangeStream, error) {
	return watch(db.client.t, ctx, db.spec("aggregate"), func(ctx context.Context) (*mongo.ChangeStream, error) {
		return db.d.Watch(ctx, pipeline, opts...)
	})
}

// CreateCollection sends create: span "create {name}".
func (db *Database) CreateCollection(ctx context.Context, name string, opts ...options.Lister[options.CreateCollectionOptions]) error {
	spec := db.spec("create")
	spec.coll = name
	return run0(db.client.t, ctx, spec, func(ctx context.Context) error {
		return db.d.CreateCollection(ctx, name, opts...)
	})
}

// CreateView sends create for a view: span "create {viewName}".
func (db *Database) CreateView(ctx context.Context, viewName, viewOn string, pipeline any, opts ...options.Lister[options.CreateViewOptions]) error {
	spec := db.spec("create")
	spec.coll = viewName
	return run0(db.client.t, ctx, spec, func(ctx context.Context) error {
		return db.d.CreateView(ctx, viewName, viewOn, pipeline, opts...)
	})
}

// GridFSBucket returns the driver's bucket, not instrumented: GridFS emits no
// spans in Go (a recorded gap, design MG-D3).
func (db *Database) GridFSBucket(opts ...options.Lister[options.BucketOptions]) *mongo.GridFSBucket {
	return db.d.GridFSBucket(opts...)
}
