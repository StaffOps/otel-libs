package otelmongo

// Tests against a real MongoDB replica set (PARITY_MONGO_URI, the CI step of
// .github/actions/mongo; skipped without it unless PARITY_REQUIRE_MONGO is
// set): every wrapper method once, the duplicate-key and transaction rules
// (specs/mongodb-instrumentation MT4).

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"
	"time"

	"go.mongodb.org/mongo-driver/v2/bson"
	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
	"go.mongodb.org/mongo-driver/v2/mongo/readpref"
	"go.opentelemetry.io/otel/codes"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"

	otelhelper "github.com/staffops/otel-libs/go"
)

const testDB = "otelmongo_test"

func serverURI(t *testing.T) string {
	t.Helper()
	uri := os.Getenv(envParityMongoURI)
	if uri == "" {
		if os.Getenv(envParityRequireMongo) != "" {
			t.Fatalf("%s is set but %s is not", envParityRequireMongo, envParityMongoURI)
		}
		t.Skipf("needs a MongoDB replica set (%s unset)", envParityMongoURI)
	}
	return uri
}

func spanNamed(spans []tracetest.SpanStub, name string) []tracetest.SpanStub {
	var out []tracetest.SpanStub
	for _, s := range spans {
		if s.Name == name {
			out = append(out, s)
		}
	}
	return out
}

// Every wrapper method once; the command-sending ones each have their span.
func TestWrappersAgainstServer(t *testing.T) {
	uri := serverURI(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	client, err := Connect(ctx, uri, WithTracerProvider(p.tp), WithMeterProvider(p.mp))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = client.Disconnect(context.Background()) }()
	id := func(v any) bson.D { return bson.D{{Key: "_id", Value: v}} }
	set := bson.D{{Key: "$set", Value: bson.D{{Key: "n", Value: 1}}}}

	if err := client.Ping(ctx, readpref.Primary()); err != nil {
		t.Fatal(err)
	}
	client.AppendDriverInfo(options.DriverInfo{Name: "otelmongo-test"})
	_ = client.NumberSessionsInProgress()
	if _, err := client.ListDatabaseNames(ctx, bson.D{}); err != nil {
		t.Fatal(err)
	}
	if _, err := client.ListDatabases(ctx, bson.D{}); err != nil {
		t.Fatal(err)
	}
	db := client.Database(testDB)
	if db.Name() != testDB || db.Client() != client || db.Unwrap() == nil || db.GridFSBucket() == nil {
		t.Fatal("database accessors")
	}
	if err := db.Drop(ctx); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = db.Drop(context.Background()) }()
	if err := db.CreateCollection(ctx, "a"); err != nil {
		t.Fatal(err)
	}
	coll := db.Collection("a")
	if coll.Name() != "a" || coll.Database().Name() != testDB || coll.Clone().Name() != "a" || coll.Unwrap() == nil {
		t.Fatal("collection accessors")
	}
	if _, err := coll.InsertOne(ctx, id(1)); err != nil {
		t.Fatal(err)
	}
	if _, err := coll.InsertOne(ctx, id(1)); err == nil {
		t.Fatal("duplicate insertOne succeeded")
	}
	if _, err := coll.InsertMany(ctx, []any{id(2), id(3), id(4), id(5)}); err != nil {
		t.Fatal(err)
	}
	if _, err := coll.InsertMany(ctx, []any{id(6), id(2)}); err == nil {
		t.Fatal("duplicate insertMany succeeded")
	}
	_, _ = coll.UpdateByID(ctx, 1, set)
	_, _ = coll.UpdateOne(ctx, id(1), set)
	_, _ = coll.UpdateMany(ctx, bson.D{}, set)
	_, _ = coll.ReplaceOne(ctx, id(1), bson.D{{Key: "n", Value: 2}})
	_, _ = coll.CountDocuments(ctx, bson.D{})
	_, _ = coll.EstimatedDocumentCount(ctx)
	_ = coll.Distinct(ctx, "_id", bson.D{})
	if err := coll.FindOne(ctx, id(999)).Err(); !errors.Is(err, mongo.ErrNoDocuments) {
		t.Fatalf("FindOne miss: %v", err)
	}
	_ = coll.FindOneAndUpdate(ctx, id(1), set)
	_ = coll.FindOneAndReplace(ctx, id(1), bson.D{{Key: "n", Value: 3}})
	_ = coll.FindOneAndDelete(ctx, id(6))
	if _, err := coll.BulkWrite(ctx, nil); err == nil {
		t.Error("empty bulkWrite succeeded")
	}
	if _, err := coll.BulkWrite(ctx, []mongo.WriteModel{insertModel(7), insertModel(1)}); err == nil {
		t.Error("duplicate bulkWrite succeeded")
	}
	cur, err := coll.Find(ctx, bson.D{}, options.Find().SetBatchSize(2))
	if err != nil {
		t.Fatal(err)
	}
	var docs []bson.M
	if err := cur.All(ctx, &docs); err != nil || len(docs) < 5 {
		t.Fatalf("All: %v %d", err, len(docs))
	}
	cur, err = coll.Find(ctx, bson.D{}, options.Find().SetBatchSize(1).SetSort(bson.D{{Key: "_id", Value: 1}}))
	if err != nil {
		t.Fatal(err)
	}
	cur.SetBatchSize(1)
	cur.SetComment("otelmongo")
	if !cur.TryNext(ctx) || cur.Current == nil || cur.Decode(&bson.M{}) != nil || cur.Err() != nil {
		t.Fatal("TryNext")
	}
	if !cur.Next(ctx) || cur.ID() == 0 || cur.RemainingBatchLength() != 0 || cur.Unwrap() == nil {
		t.Fatal("Next")
	}
	// maxAwaitTimeMS is for tailable awaitData cursors only: on this find cursor
	// the server refuses the next getMore (BadValue), so set it after the last
	// one, before Close (killCursors does not send it).
	cur.SetMaxAwaitTime(time.Second)
	_ = cur.Close(ctx)
	if c, err := coll.Aggregate(ctx, mongo.Pipeline{}); err == nil {
		_ = c.Close(ctx)
	}
	iv := coll.Indexes()
	_ = iv.Unwrap()
	_, _ = iv.CreateOne(ctx, mongo.IndexModel{Keys: bson.D{{Key: "n", Value: 1}}})
	_, _ = iv.CreateMany(ctx, []mongo.IndexModel{{Keys: bson.D{{Key: "m", Value: 1}}}, {Keys: bson.D{{Key: "k", Value: 1}}}})
	if c, err := iv.List(ctx); err == nil {
		_ = c.Close(ctx)
	}
	_, _ = iv.ListSpecifications(ctx)
	_ = iv.DropOne(ctx, "n_1")
	_ = iv.DropWithKey(ctx, bson.D{{Key: "m", Value: 1}})
	_ = iv.DropAll(ctx)
	siv := coll.SearchIndexes() // not Atlas: these fail, and their spans are ERROR
	_ = siv.Unwrap()
	if c, err := siv.List(ctx, options.SearchIndexes()); err == nil {
		_ = c.Close(ctx)
	}
	_, _ = siv.CreateOne(ctx, mongo.SearchIndexModel{Definition: bson.D{}})
	_, _ = siv.CreateMany(ctx, []mongo.SearchIndexModel{{Definition: bson.D{}}})
	_ = siv.DropOne(ctx, "x")
	_ = siv.UpdateOne(ctx, "x", bson.D{})
	docsStage := mongo.Pipeline{{{Key: "$documents", Value: bson.A{bson.D{{Key: "x", Value: 1}}}}}}
	if c, err := db.Aggregate(ctx, docsStage); err == nil {
		_ = c.Close(ctx)
	}
	_ = db.RunCommand(ctx, bson.D{{Key: "ping", Value: 1}}).Err()
	if c, err := db.RunCommandCursor(ctx, bson.D{{Key: "listCollections", Value: 1}}); err == nil {
		_ = c.Close(ctx)
	}
	_, _ = db.ListCollectionSpecifications(ctx, bson.D{})
	if c, err := db.ListCollections(ctx, bson.D{}); err == nil {
		_ = c.Close(ctx)
	}
	_, _ = db.ListCollectionNames(ctx, bson.D{})
	_ = db.CreateView(ctx, "v", "a", mongo.Pipeline{})
	if cs, err := db.Watch(ctx, mongo.Pipeline{}); err == nil {
		_ = cs.Close(ctx)
	}
	if cs, err := client.Watch(ctx, mongo.Pipeline{}); err == nil {
		_ = cs.Close(ctx)
	}
	cs, err := coll.Watch(ctx, mongo.Pipeline{}, options.ChangeStream().SetMaxAwaitTime(time.Millisecond))
	if err != nil {
		t.Fatal(err)
	}
	cs.SetBatchSize(10)
	_ = cs.TryNext(ctx)
	if _, err := coll.InsertOne(ctx, id(100)); err != nil {
		t.Fatal(err)
	}
	wctx, wcancel := context.WithTimeout(ctx, 20*time.Second)
	if !cs.Next(wctx) || cs.Current == nil || cs.Decode(&bson.M{}) != nil || cs.Err() != nil || cs.ResumeToken() == nil {
		t.Fatalf("change stream Next: %v", cs.Err())
	}
	wcancel()
	_, _ = cs.ID(), cs.RemainingBatchLength()
	_ = cs.Unwrap()
	_ = cs.Close(ctx)
	if _, err := client.BulkWrite(ctx, nil); err == nil {
		t.Error("empty client bulkWrite succeeded")
	}
	if _, err := client.BulkWrite(ctx, []mongo.ClientBulkWrite{{Database: testDB, Collection: "a",
		Model: mongo.NewClientInsertOneModel().SetDocument(id(300))}}); err != nil {
		t.Error(err)
	}
	if err := coll.Drop(ctx); err != nil {
		t.Fatal(err)
	}

	spans := p.exp.GetSpans()
	for _, name := range []string{"ping admin", "listDatabases admin", "dropDatabase otelmongo_test", "create a", "insert a",
		"update a", "aggregate a", "count a", "distinct a", "find a", "findAndModify a", "getMore a", "createIndexes a",
		"listIndexes a", "dropIndexes a", "aggregate otelmongo_test", "ping otelmongo_test", "listCollections otelmongo_test",
		"create v", "aggregate admin", "bulkWrite admin", "drop a", "createSearchIndexes a", "dropSearchIndex a", "updateSearchIndex a"} {
		if len(spanNamed(spans, name)) == 0 {
			t.Errorf("no span %q", name)
		}
	}
	for _, s := range spans {
		if strings.HasPrefix(s.Name, "killCursors") || strings.HasPrefix(s.Name, "endSessions") {
			t.Errorf("cleanup span %q", s.Name)
		}
		if s.InstrumentationScope.Name != ScopeName || s.SpanKind != trace.SpanKindClient {
			t.Errorf("span %q scope %q kind %v", s.Name, s.InstrumentationScope.Name, s.SpanKind)
		}
	}
	dups := 0
	for _, s := range spans {
		if a := attrsOf(s); a["db.response.status_code"] == "11000" && a["error.type"] == "11000" && s.Status.Code == codes.Error {
			dups++
		}
	}
	if dups != 3 { // insertOne, insertMany, bulkWrite
		t.Errorf("duplicate-key failures = %d, want 3", dups)
	}
	for _, s := range spanNamed(spans, "find a") {
		if s.Status.Code == codes.Error {
			t.Errorf("a find failed (the FindOne miss is not a failure): %v", attrsOf(s))
		}
	}
	if gm := spanNamed(spans, "getMore a"); len(gm) == 0 || len(gm[0].Links) != 1 {
		t.Errorf("getMore spans = %+v", gm)
	}
}

// Transactions (design MG-D2, MG-D3): commit and abort spans, WithTransaction's
// INTERNAL span parenting the callback's operations and the commit.
func TestTransactionsAgainstServer(t *testing.T) {
	uri := serverURI(t)
	p := newTestProviders(t, sdktrace.AlwaysSample())
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	client, err := Connect(ctx, uri, WithTracerProvider(p.tp), WithMeterProvider(p.mp))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = client.Disconnect(context.Background()) }()
	db := client.Database(testDB + "_txn")
	defer func() { _ = db.Drop(context.Background()) }()
	coll := db.Collection("t")
	if err := db.CreateCollection(ctx, "t"); err != nil {
		t.Fatal(err)
	}
	id := func(v int) bson.D { return bson.D{{Key: "_id", Value: v}} }

	if err := client.UseSession(ctx, func(sctx context.Context) error {
		if SessionFromContext(sctx) == nil {
			t.Error("UseSession: no session wrapper")
		}
		_, err := coll.InsertOne(sctx, id(1))
		return err
	}); err != nil {
		t.Fatal(err)
	}
	if err := client.UseSessionWithOptions(ctx, options.Session(), func(sctx context.Context) error {
		_, err := coll.InsertOne(sctx, id(2))
		return err
	}); err != nil {
		t.Fatal(err)
	}
	sess, err := client.StartSession()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := sess.WithTransaction(ctx, func(sctx context.Context) (any, error) {
		if s := SessionFromContext(sctx); s == nil || s.Client() != client {
			t.Error("WithTransaction: no session wrapper")
		}
		return coll.InsertOne(sctx, id(3))
	}); err != nil {
		t.Fatal(err)
	}
	appErr := errors.New("application error")
	if _, err := sess.WithTransaction(ctx, func(sctx context.Context) (any, error) {
		_, _ = coll.InsertOne(sctx, id(4))
		return nil, appErr
	}); !errors.Is(err, appErr) {
		t.Fatalf("WithTransaction: %v", err)
	}
	for i, commit := range []bool{true, false} {
		if err := sess.StartTransaction(); err != nil {
			t.Fatal(err)
		}
		if _, err := coll.InsertOne(NewSessionContext(ctx, sess), id(10+i)); err != nil {
			t.Fatal(err)
		}
		if !sess.TransactionRunning() {
			t.Error("TransactionRunning")
		}
		if commit {
			err = sess.CommitTransaction(ctx)
		} else {
			err = sess.AbortTransaction(ctx)
		}
		if err != nil {
			t.Fatal(err)
		}
	}
	if err := sess.CommitTransaction(ctx); err == nil {
		t.Error("commit without a transaction succeeded")
	}
	_ = sess.StartTransaction()
	_, _ = coll.InsertOne(NewSessionContext(ctx, sess), id(20))
	_, _, _ = sess.ID(), sess.SnapshotTime(), sess.Unwrap()
	if ct := sess.ClusterTime(); ct != nil {
		_ = sess.AdvanceClusterTime(ct)
	}
	if ot := sess.OperationTime(); ot != nil {
		_ = sess.AdvanceOperationTime(ot)
	}
	// EndSession aborts the running transaction: an abortTransaction span.
	sess.EndSession(ctx)
	var noCtx context.Context
	if SessionFromContext(context.Background()) != nil || SessionFromContext(noCtx) != nil {
		t.Error("SessionFromContext without a session")
	}

	spans := p.exp.GetSpans()
	txns := spanNamed(spans, "transaction")
	commits := spanNamed(spans, "commitTransaction admin")
	aborts := spanNamed(spans, "abortTransaction admin")
	if len(txns) != 2 || txns[0].SpanKind != trace.SpanKindInternal || len(attrsOf(txns[0])) != 0 {
		t.Fatalf("transaction spans = %+v", txns)
	}
	if txns[1].Status.Code != codes.Error {
		t.Errorf("failed WithTransaction status = %v", txns[1].Status)
	}
	// One commit from WithTransaction, one explicit, one failed explicit (no transaction).
	if len(commits) != 3 || commits[0].Parent.SpanID() != txns[0].SpanContext.SpanID() {
		t.Errorf("commit spans = %d, first parent %s, transaction %s", len(commits), commits[0].Parent.SpanID(), txns[0].SpanContext.SpanID())
	}
	if commits[2].Status.Code != codes.Error {
		t.Errorf("the commit without a transaction is not ERROR: %v", commits[2].Status)
	}
	// One from the failed WithTransaction, one explicit, one from EndSession.
	if len(aborts) != 3 {
		t.Errorf("abort spans = %d, want 3", len(aborts))
	}
	for _, s := range aborts {
		if s.Status.Code == codes.Error {
			t.Errorf("an abort span is ERROR: %v", attrsOf(s))
		}
	}
	inTxn := 0
	for _, s := range spanNamed(spans, "insert t") {
		if s.Parent.SpanID() == txns[0].SpanContext.SpanID() || s.Parent.SpanID() == txns[1].SpanContext.SpanID() {
			inTxn++
		}
	}
	if inTxn != 2 {
		t.Errorf("inserts under the transaction spans = %d, want 2", inTxn)
	}
}

// SF10-style protection (specs/scope-filter SF-D11): a pattern on the helper's
// prefix leaves this package's spans recorded; the default providers are the
// helper's. No server needed: the ping fails in server selection.
func TestDisabledTracersKeepMongoSpans(t *testing.T) {
	shutdown, err := otelhelper.Setup(context.Background(),
		otelhelper.WithServiceName("sf-mongo"), otelhelper.WithEndpoint("http://127.0.0.1:1"),
		otelhelper.WithMetricExporters("none"), otelhelper.WithDisabledSignals([]string{"logs"}),
		otelhelper.WithDisabledTracers([]string{"StaffOps.OtelHelper.*", "go.mongodb.org/*"}))
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		sctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
		defer cancel()
		_ = shutdown(sctx)
	}()
	tp, ok := otelhelper.SDKTracerProvider()
	if !ok {
		t.Fatal("no SDK tracer provider installed")
	}
	exp := tracetest.NewInMemoryExporter()
	tp.RegisterSpanProcessor(sdktrace.NewSimpleSpanProcessor(exp))
	client, err := Connect(context.Background(), "mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=50")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = client.Disconnect(context.Background()) }()
	stop, err := captureStdout()
	if err != nil {
		t.Fatal(err)
	}
	_ = client.Ping(context.Background(), nil)
	_ = stop()
	spans := exp.GetSpans()
	if len(spans) != 1 || spans[0].InstrumentationScope.Name != ScopeName {
		t.Fatalf("spans = %+v: the pattern disabled the helper's own scope", spans)
	}
}
