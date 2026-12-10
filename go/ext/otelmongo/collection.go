package otelmongo

import (
	"context"

	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
)

// Collection wraps *mongo.Collection. Span names are "{operation}
// {collection}", db.operation.name the command each call sends (design MG-D2
// table).
type Collection struct {
	c      *mongo.Collection
	client *Client
}

func (coll *Collection) spec(op string) opSpec {
	return opSpec{name: op, db: coll.c.Database().Name(), coll: coll.c.Name()}
}

// Unwrap returns the driver collection. Its calls are not instrumented.
func (coll *Collection) Unwrap() *mongo.Collection { return coll.c }

// Clone returns the wrapper of a copy of the collection.
func (coll *Collection) Clone(opts ...options.Lister[options.CollectionOptions]) *Collection {
	return &Collection{c: coll.c.Clone(opts...), client: coll.client}
}

// Name is the collection name.
func (coll *Collection) Name() string { return coll.c.Name() }

// Database returns the wrapper of the collection's database.
func (coll *Collection) Database() *Database {
	return &Database{d: coll.c.Database(), client: coll.client}
}

// BulkWrite is one span whatever the number of batches, named by the model
// types (one type: insert, update or delete; mixed: bulkWrite), with
// db.operation.batch.size for two models or more. An empty list is refused by
// the driver before any command: no span.
func (coll *Collection) BulkWrite(ctx context.Context, models []mongo.WriteModel, opts ...options.Lister[options.BulkWriteOptions]) (*mongo.BulkWriteResult, error) {
	if len(models) == 0 {
		return coll.c.BulkWrite(ctx, models, opts...)
	}
	spec := coll.spec(bulkOperationName(models))
	spec.batch, spec.bulk = len(models), true
	return run(coll.client.t, ctx, spec, func(ctx context.Context) (*mongo.BulkWriteResult, error) {
		return coll.c.BulkWrite(ctx, models, opts...)
	})
}

// InsertOne sends insert.
func (coll *Collection) InsertOne(ctx context.Context, document any, opts ...options.Lister[options.InsertOneOptions]) (*mongo.InsertOneResult, error) {
	return run(coll.client.t, ctx, coll.spec("insert"), func(ctx context.Context) (*mongo.InsertOneResult, error) {
		return coll.c.InsertOne(ctx, document, opts...)
	})
}

// InsertMany sends insert, in as many batches as needed: one span, without
// db.operation.batch.size (one operation with several documents, owner Q20).
func (coll *Collection) InsertMany(ctx context.Context, documents any, opts ...options.Lister[options.InsertManyOptions]) (*mongo.InsertManyResult, error) {
	spec := coll.spec("insert")
	spec.bulk = true
	return run(coll.client.t, ctx, spec, func(ctx context.Context) (*mongo.InsertManyResult, error) {
		return coll.c.InsertMany(ctx, documents, opts...)
	})
}

// DeleteOne sends delete.
func (coll *Collection) DeleteOne(ctx context.Context, filter any, opts ...options.Lister[options.DeleteOneOptions]) (*mongo.DeleteResult, error) {
	return run(coll.client.t, ctx, coll.spec("delete"), func(ctx context.Context) (*mongo.DeleteResult, error) {
		return coll.c.DeleteOne(ctx, filter, opts...)
	})
}

// DeleteMany sends delete.
func (coll *Collection) DeleteMany(ctx context.Context, filter any, opts ...options.Lister[options.DeleteManyOptions]) (*mongo.DeleteResult, error) {
	return run(coll.client.t, ctx, coll.spec("delete"), func(ctx context.Context) (*mongo.DeleteResult, error) {
		return coll.c.DeleteMany(ctx, filter, opts...)
	})
}

// UpdateByID sends update.
func (coll *Collection) UpdateByID(ctx context.Context, id any, update any, opts ...options.Lister[options.UpdateOneOptions]) (*mongo.UpdateResult, error) {
	return run(coll.client.t, ctx, coll.spec("update"), func(ctx context.Context) (*mongo.UpdateResult, error) {
		return coll.c.UpdateByID(ctx, id, update, opts...)
	})
}

// UpdateOne sends update.
func (coll *Collection) UpdateOne(ctx context.Context, filter any, update any, opts ...options.Lister[options.UpdateOneOptions]) (*mongo.UpdateResult, error) {
	return run(coll.client.t, ctx, coll.spec("update"), func(ctx context.Context) (*mongo.UpdateResult, error) {
		return coll.c.UpdateOne(ctx, filter, update, opts...)
	})
}

// UpdateMany sends update.
func (coll *Collection) UpdateMany(ctx context.Context, filter any, update any, opts ...options.Lister[options.UpdateManyOptions]) (*mongo.UpdateResult, error) {
	return run(coll.client.t, ctx, coll.spec("update"), func(ctx context.Context) (*mongo.UpdateResult, error) {
		return coll.c.UpdateMany(ctx, filter, update, opts...)
	})
}

// ReplaceOne sends update.
func (coll *Collection) ReplaceOne(ctx context.Context, filter any, replacement any, opts ...options.Lister[options.ReplaceOptions]) (*mongo.UpdateResult, error) {
	return run(coll.client.t, ctx, coll.spec("update"), func(ctx context.Context) (*mongo.UpdateResult, error) {
		return coll.c.ReplaceOne(ctx, filter, replacement, opts...)
	})
}

// Aggregate sends aggregate and returns its cursor.
func (coll *Collection) Aggregate(ctx context.Context, pipeline any, opts ...options.Lister[options.AggregateOptions]) (*Cursor, error) {
	return cursor(coll.client.t, ctx, coll.spec("aggregate"), func(ctx context.Context) (*mongo.Cursor, error) {
		return coll.c.Aggregate(ctx, pipeline, opts...)
	})
}

// CountDocuments sends aggregate (semconv: the command name).
func (coll *Collection) CountDocuments(ctx context.Context, filter any, opts ...options.Lister[options.CountOptions]) (int64, error) {
	return run(coll.client.t, ctx, coll.spec("aggregate"), func(ctx context.Context) (int64, error) {
		return coll.c.CountDocuments(ctx, filter, opts...)
	})
}

// EstimatedDocumentCount sends count.
func (coll *Collection) EstimatedDocumentCount(ctx context.Context, opts ...options.Lister[options.EstimatedDocumentCountOptions]) (int64, error) {
	return run(coll.client.t, ctx, coll.spec("count"), func(ctx context.Context) (int64, error) {
		return coll.c.EstimatedDocumentCount(ctx, opts...)
	})
}

// Distinct sends distinct; the result's error ends the span.
func (coll *Collection) Distinct(ctx context.Context, fieldName string, filter any, opts ...options.Lister[options.DistinctOptions]) *mongo.DistinctResult {
	ctx, op := coll.client.t.startOp(ctx, coll.spec("distinct"))
	defer op.endOnPanic()
	dr := coll.c.Distinct(ctx, fieldName, filter, opts...)
	var err error
	if dr != nil {
		err = dr.Err()
	}
	op.end(err)
	return dr
}

// Find sends find and returns its cursor.
func (coll *Collection) Find(ctx context.Context, filter any, opts ...options.Lister[options.FindOptions]) (*Cursor, error) {
	return cursor(coll.client.t, ctx, coll.spec("find"), func(ctx context.Context) (*mongo.Cursor, error) {
		return coll.c.Find(ctx, filter, opts...)
	})
}

// FindOne sends find. mongo.ErrNoDocuments is an empty result: not a failure.
func (coll *Collection) FindOne(ctx context.Context, filter any, opts ...options.Lister[options.FindOneOptions]) *mongo.SingleResult {
	return single(coll.client.t, ctx, coll.spec("find"), func(ctx context.Context) *mongo.SingleResult {
		return coll.c.FindOne(ctx, filter, opts...)
	})
}

// FindOneAndDelete sends findAndModify.
func (coll *Collection) FindOneAndDelete(ctx context.Context, filter any, opts ...options.Lister[options.FindOneAndDeleteOptions]) *mongo.SingleResult {
	return single(coll.client.t, ctx, coll.spec("findAndModify"), func(ctx context.Context) *mongo.SingleResult {
		return coll.c.FindOneAndDelete(ctx, filter, opts...)
	})
}

// FindOneAndReplace sends findAndModify.
func (coll *Collection) FindOneAndReplace(ctx context.Context, filter any, replacement any, opts ...options.Lister[options.FindOneAndReplaceOptions]) *mongo.SingleResult {
	return single(coll.client.t, ctx, coll.spec("findAndModify"), func(ctx context.Context) *mongo.SingleResult {
		return coll.c.FindOneAndReplace(ctx, filter, replacement, opts...)
	})
}

// FindOneAndUpdate sends findAndModify.
func (coll *Collection) FindOneAndUpdate(ctx context.Context, filter any, update any, opts ...options.Lister[options.FindOneAndUpdateOptions]) *mongo.SingleResult {
	return single(coll.client.t, ctx, coll.spec("findAndModify"), func(ctx context.Context) *mongo.SingleResult {
		return coll.c.FindOneAndUpdate(ctx, filter, update, opts...)
	})
}

// Watch opens a change stream on the collection: span "aggregate {collection}".
func (coll *Collection) Watch(ctx context.Context, pipeline any, opts ...options.Lister[options.ChangeStreamOptions]) (*ChangeStream, error) {
	return watch(coll.client.t, ctx, coll.spec("aggregate"), func(ctx context.Context) (*mongo.ChangeStream, error) {
		return coll.c.Watch(ctx, pipeline, opts...)
	})
}

// Indexes returns the wrapper of the collection's index view.
func (coll *Collection) Indexes() IndexView { return IndexView{iv: coll.c.Indexes(), coll: coll} }

// SearchIndexes returns the wrapper of the collection's search index view.
func (coll *Collection) SearchIndexes() SearchIndexView {
	return SearchIndexView{siv: coll.c.SearchIndexes(), coll: coll}
}

// Drop sends drop.
func (coll *Collection) Drop(ctx context.Context, opts ...options.Lister[options.DropCollectionOptions]) error {
	return run0(coll.client.t, ctx, coll.spec("drop"), func(ctx context.Context) error {
		return coll.c.Drop(ctx, opts...)
	})
}

// IndexView wraps mongo.IndexView.
type IndexView struct {
	iv   mongo.IndexView
	coll *Collection
}

// Unwrap returns the driver index view. Its calls are not instrumented.
func (iv IndexView) Unwrap() mongo.IndexView { return iv.iv }

// List sends listIndexes and returns its cursor.
func (iv IndexView) List(ctx context.Context, opts ...options.Lister[options.ListIndexesOptions]) (*Cursor, error) {
	return cursor(iv.coll.client.t, ctx, iv.coll.spec("listIndexes"), func(ctx context.Context) (*mongo.Cursor, error) {
		return iv.iv.List(ctx, opts...)
	})
}

// ListSpecifications sends listIndexes.
func (iv IndexView) ListSpecifications(ctx context.Context, opts ...options.Lister[options.ListIndexesOptions]) ([]mongo.IndexSpecification, error) {
	return run(iv.coll.client.t, ctx, iv.coll.spec("listIndexes"), func(ctx context.Context) ([]mongo.IndexSpecification, error) {
		return iv.iv.ListSpecifications(ctx, opts...)
	})
}

// CreateOne sends createIndexes.
func (iv IndexView) CreateOne(ctx context.Context, model mongo.IndexModel, opts ...options.Lister[options.CreateIndexesOptions]) (string, error) {
	return run(iv.coll.client.t, ctx, iv.coll.spec("createIndexes"), func(ctx context.Context) (string, error) {
		return iv.iv.CreateOne(ctx, model, opts...)
	})
}

// CreateMany sends createIndexes.
func (iv IndexView) CreateMany(ctx context.Context, models []mongo.IndexModel, opts ...options.Lister[options.CreateIndexesOptions]) ([]string, error) {
	return run(iv.coll.client.t, ctx, iv.coll.spec("createIndexes"), func(ctx context.Context) ([]string, error) {
		return iv.iv.CreateMany(ctx, models, opts...)
	})
}

// DropOne sends dropIndexes.
func (iv IndexView) DropOne(ctx context.Context, name string, opts ...options.Lister[options.DropIndexesOptions]) error {
	return run0(iv.coll.client.t, ctx, iv.coll.spec("dropIndexes"), func(ctx context.Context) error {
		return iv.iv.DropOne(ctx, name, opts...)
	})
}

// DropWithKey sends dropIndexes.
func (iv IndexView) DropWithKey(ctx context.Context, keySpecDocument any, opts ...options.Lister[options.DropIndexesOptions]) error {
	return run0(iv.coll.client.t, ctx, iv.coll.spec("dropIndexes"), func(ctx context.Context) error {
		return iv.iv.DropWithKey(ctx, keySpecDocument, opts...)
	})
}

// DropAll sends dropIndexes.
func (iv IndexView) DropAll(ctx context.Context, opts ...options.Lister[options.DropIndexesOptions]) error {
	return run0(iv.coll.client.t, ctx, iv.coll.spec("dropIndexes"), func(ctx context.Context) error {
		return iv.iv.DropAll(ctx, opts...)
	})
}

// SearchIndexView wraps mongo.SearchIndexView.
type SearchIndexView struct {
	siv  mongo.SearchIndexView
	coll *Collection
}

// Unwrap returns the driver search index view. Its calls are not instrumented.
func (siv SearchIndexView) Unwrap() mongo.SearchIndexView { return siv.siv }

// List sends aggregate ($listSearchIndexes) and returns its cursor.
func (siv SearchIndexView) List(ctx context.Context, searchIdxOpts options.Lister[options.SearchIndexesOptions], opts ...options.Lister[options.ListSearchIndexesOptions]) (*Cursor, error) {
	return cursor(siv.coll.client.t, ctx, siv.coll.spec("aggregate"), func(ctx context.Context) (*mongo.Cursor, error) {
		return siv.siv.List(ctx, searchIdxOpts, opts...)
	})
}

// CreateOne sends createSearchIndexes.
func (siv SearchIndexView) CreateOne(ctx context.Context, model mongo.SearchIndexModel, opts ...options.Lister[options.CreateSearchIndexesOptions]) (string, error) {
	return run(siv.coll.client.t, ctx, siv.coll.spec("createSearchIndexes"), func(ctx context.Context) (string, error) {
		return siv.siv.CreateOne(ctx, model, opts...)
	})
}

// CreateMany sends createSearchIndexes.
func (siv SearchIndexView) CreateMany(ctx context.Context, models []mongo.SearchIndexModel, opts ...options.Lister[options.CreateSearchIndexesOptions]) ([]string, error) {
	return run(siv.coll.client.t, ctx, siv.coll.spec("createSearchIndexes"), func(ctx context.Context) ([]string, error) {
		return siv.siv.CreateMany(ctx, models, opts...)
	})
}

// DropOne sends dropSearchIndex.
func (siv SearchIndexView) DropOne(ctx context.Context, name string, opts ...options.Lister[options.DropSearchIndexOptions]) error {
	return run0(siv.coll.client.t, ctx, siv.coll.spec("dropSearchIndex"), func(ctx context.Context) error {
		return siv.siv.DropOne(ctx, name, opts...)
	})
}

// UpdateOne sends updateSearchIndex.
func (siv SearchIndexView) UpdateOne(ctx context.Context, name string, definition any, opts ...options.Lister[options.UpdateSearchIndexOptions]) error {
	return run0(siv.coll.client.t, ctx, siv.coll.spec("updateSearchIndex"), func(ctx context.Context) error {
		return siv.siv.UpdateOne(ctx, name, definition, opts...)
	})
}
