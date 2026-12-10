package otelmongo

// The Go runner of the mongo_command parity cases (parity/README.md
// "mongo_command", design MG-D8 of specs/mongodb-instrumentation, task MT4).
// The core runner (go/parity_test.go) validates these cases and skips them,
// so the core never requires the driver; this runner reads the same fixture,
// applies the shared "go" status (strict xfail, as the core) and runs each
// case against the replica set of PARITY_MONGO_URI, one at a time (the server
// has one failCommand failpoint). Readers: the spans through a processor on
// the helper's SDK TracerProvider; the records from the helper's stdout JSON
// channel (no logs exporter is configured, so the records take that channel,
// with the scope in the logger field); the metric from a MeterProvider with a
// manual reader passed by WithMeterProvider (an SDK MeterProvider's readers
// are fixed when it is built).

import (
	"bufio"
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"go.mongodb.org/mongo-driver/v2/bson"
	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"

	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/internal/paritytest"
)

const (
	envParityMongoURI     = "PARITY_MONGO_URI"
	envParityRequireMongo = "PARITY_REQUIRE_MONGO"
	parityDB              = "parity_mongo"
	parityColl            = "items"
	parityColl2           = "items2"
)

func parityFixturePath() string {
	if p := os.Getenv("PARITY_CASES"); p != "" {
		return p
	}
	return filepath.Join("..", "..", "..", "parity", "cases.json")
}

// TestMongoParity runs every mongo_command case with the shared go status.
func TestMongoParity(t *testing.T) {
	cases, err := paritytest.Load(parityFixturePath())
	if err != nil {
		t.Fatal(err)
	}
	uri := os.Getenv(envParityMongoURI)
	ran := 0
	for _, c := range cases {
		if c.Kind != "mongo_command" {
			continue
		}
		ran++
		t.Run(c.ID, func(t *testing.T) {
			if errs := paritytest.ValidateCase(c); len(errs) > 0 {
				t.Fatalf("fixture error (fails regardless of status): %s", strings.Join(errs, "; "))
			}
			status := c.Status["go"]
			if strings.HasPrefix(status, "skip:") {
				t.Skip(status)
			}
			if uri == "" {
				if os.Getenv(envParityRequireMongo) != "" {
					t.Fatalf("%s is set but %s is not: the mongo_command cases cannot run", envParityRequireMongo, envParityMongoURI)
				}
				t.Skipf("case needs a MongoDB replica set (%s unset; see parity/README.md)", envParityMongoURI)
			}
			snap, adapterErr := runMongoCase(t, c, uri)
			if adapterErr != "" {
				t.Fatalf("adapter error (fails regardless of status): %s", adapterErr)
			}
			mismatches := paritytest.MatchExpect(c.Expect, snap)
			switch {
			case status == "pass" && len(mismatches) > 0:
				t.Errorf("parity case %s failed:\n  %s", c.ID, strings.Join(mismatches, "\n  "))
			case status != "pass" && len(mismatches) == 0:
				t.Errorf("XPASS (strict): %s passes but is marked %q — flip its go status to \"pass\"", c.ID, status)
			case status != "pass":
				t.Skipf("XFAIL %s (expected): %s", status, strings.Join(mismatches, "; "))
			}
		})
	}
	if ran == 0 {
		t.Fatal("the fixture has no mongo_command case")
	}
}

// spanRecorder keeps the spans in start order (OnStart), so span_names is in
// start order even for the backdated getMore spans.
type spanRecorder struct {
	mu    sync.Mutex
	spans []sdktrace.ReadWriteSpan
}

func (r *spanRecorder) OnStart(_ context.Context, s sdktrace.ReadWriteSpan) {
	r.mu.Lock()
	r.spans = append(r.spans, s)
	r.mu.Unlock()
}
func (r *spanRecorder) OnEnd(sdktrace.ReadOnlySpan)      {}
func (r *spanRecorder) Shutdown(context.Context) error   { return nil }
func (r *spanRecorder) ForceFlush(context.Context) error { return nil }

// dbSpans are the spans of this package's scope, in start order.
func (r *spanRecorder) dbSpans() []sdktrace.ReadWriteSpan {
	r.mu.Lock()
	defer r.mu.Unlock()
	var out []sdktrace.ReadWriteSpan
	for _, s := range r.spans {
		if s.InstrumentationScope().Name == ScopeName {
			out = append(out, s)
		}
	}
	return out
}

// mongoCaseRun is the state of one case.
type mongoCaseRun struct {
	c        paritytest.Case
	uri      string
	address  string
	appName  string
	admin    *mongo.Client
	client   *Client
	rec      *spanRecorder
	reader   *sdkmetric.ManualReader
	labels   map[string][2]int // operation_name_table: label -> [first, end) in dbSpans
	opTime   bson.Timestamp    // change_stream_resume: the seeding client's cluster time
	closedCl bool
}

// runMongoCase runs one case in the order of parity/README.md and returns its
// snapshot, or an adapter error.
func runMongoCase(t *testing.T, c paritytest.Case, uri string) (map[string]any, string) {
	if len(c.Code) > 0 {
		return nil, "unsupported code key(s) " + strings.Join(paritytest.SortedKeys(c.Code), ", ")
	}
	server, err := configuredAddress(uri)
	if err != nil {
		return nil, "PARITY_MONGO_URI: " + err.Error()
	}
	r := &mongoCaseRun{c: c, uri: uri, address: server.address, appName: "parity-" + c.ID, labels: map[string][2]int{}}
	ctx := context.Background()

	// (1) Seed with a client the helper does not instrument.
	r.admin, err = mongo.Connect(options.Client().ApplyURI(uri))
	if err != nil {
		return nil, "seed client: " + err.Error()
	}
	defer func() { _ = r.admin.Disconnect(context.Background()) }()
	if err := r.failpointOff(ctx); err != nil {
		return nil, "failpoint off: " + err.Error()
	}
	defer func() {
		// (4) after the snapshot: failpoint off, database dropped.
		_ = r.failpointOff(context.Background())
		_ = r.admin.Database(parityDB).Drop(context.Background())
	}()
	if err := r.admin.Database(parityDB).Drop(ctx); err != nil {
		return nil, "drop: " + err.Error()
	}
	if err := r.seed(ctx); err != nil {
		return nil, "seed: " + err.Error()
	}
	if fp, ok := c.Input["failpoint"].(map[string]any); ok {
		if err := r.failpointOn(ctx, fp); err != nil {
			return nil, "failpoint: " + err.Error()
		}
	}

	// (2) The helper with the case's environment, the package, the client.
	isolateEnv(t, c.Env)
	shutdown, err := otelhelper.Setup(ctx)
	if err != nil {
		return nil, "Setup: " + err.Error()
	}
	defer func() {
		sctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = shutdown(sctx)
	}()
	tp, ok := otelhelper.SDKTracerProvider()
	if !ok {
		return nil, "span reader: SDKTracerProvider() found no SDK provider"
	}
	r.rec = &spanRecorder{}
	tp.RegisterSpanProcessor(r.rec)
	defer tp.UnregisterSpanProcessor(r.rec)
	r.reader = sdkmetric.NewManualReader()
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(r.reader))
	defer func() { _ = mp.Shutdown(context.Background()) }()
	retryReads := true
	if v, ok := c.Input["retry_reads"].(bool); ok {
		retryReads = v
	}
	opts := []Option{WithMeterProvider(mp), WithClientOptions(options.Client().SetAppName(r.appName).SetRetryReads(retryReads))}
	if v, ok := c.Input["metric_target"].(bool); ok && !v {
		opts = append(opts, WithoutMetricTarget())
	}
	r.client, err = Connect(ctx, uri, opts...)
	if err != nil {
		return nil, "Connect: " + err.Error()
	}
	defer func() {
		if !r.closedCl {
			_ = r.client.Disconnect(context.Background())
		}
	}()

	// (3) The scenario under parity-parent, its records on stdout.
	stop, err := captureStdout()
	if err != nil {
		return nil, "stdout capture: " + err.Error()
	}
	var parent trace.Span
	runCtx := ctx
	if c.Input["parent"] != "none" {
		runCtx, parent = otel.Tracer("parity.app").Start(ctx, "parity-parent")
	}
	scenarioErr := r.scenario(runCtx)
	if parent != nil {
		parent.End()
	}
	_ = tp.ForceFlush(ctx)
	out := stop()
	if scenarioErr != "" {
		return nil, scenarioErr
	}
	return r.snapshot(parent, out), ""
}

// isolateEnv removes the OTel and helper variables of the parent environment
// and sets the case's (restored when the test ends), as the core's childEnv.
func isolateEnv(t *testing.T, env map[string]string) {
	for _, kv := range os.Environ() {
		k, _, _ := strings.Cut(kv, "=")
		if strings.HasPrefix(k, "OTEL_") || k == "SERVICE_NAME" || k == "ENVIRONMENT" {
			t.Setenv(k, "")
			_ = os.Unsetenv(k)
		}
	}
	t.Setenv("OTEL_HELPER_METRICS_PORT", "0") // never bind :9464 in tests
	for k, v := range env {
		t.Setenv(k, v)
	}
}

// captureStdout redirects os.Stdout until stop, which returns what was written.
func captureStdout() (stop func() string, err error) {
	rd, w, err := os.Pipe()
	if err != nil {
		return nil, err
	}
	orig := os.Stdout
	os.Stdout = w
	var buf strings.Builder
	done := make(chan struct{})
	go func() { _, _ = io.Copy(&buf, rd); close(done) }()
	return func() string {
		os.Stdout = orig
		_ = w.Close()
		<-done
		_ = rd.Close()
		return buf.String()
	}, nil
}

// ── step 1: seed and failpoint ───────────────────────────────────────────

func (r *mongoCaseRun) items() *mongo.Collection {
	return r.admin.Database(parityDB).Collection(parityColl)
}

func ids(from, to int) []any {
	docs := make([]any, 0, to-from+1)
	for i := from; i <= to; i++ {
		docs = append(docs, bson.D{{Key: "_id", Value: i}})
	}
	return docs
}

func (r *mongoCaseRun) seed(ctx context.Context) error {
	var docs []any
	switch r.c.Input["scenario"] {
	case "find", "cleanup_commands", "operation_name_table":
		docs = ids(1, 3)
	case "find_one", "find_one_cancelled", "insert_many_ordered_duplicate", "insert_many_unordered_duplicate",
		"bulk_write_mixed_ordered_duplicate", "bulk_write_unordered_duplicate_update":
		docs = ids(1, 1)
	case "cursor_batches":
		docs = ids(1, 5)
	case "count_names":
		docs = ids(1, 2)
	case "bulk_names_and_size":
		docs = []any{bson.D{{Key: "_id", Value: 1}, {Key: "n", Value: 0}}, bson.D{{Key: "_id", Value: 2}, {Key: "n", Value: 0}}}
	case "client_bulk_write_errors":
		validator := bson.D{{Key: "$jsonSchema", Value: bson.D{{Key: "required", Value: bson.A{"x"}}}}}
		if err := r.admin.Database(parityDB).CreateCollection(ctx, parityColl2, options.CreateCollection().SetValidator(validator)); err != nil {
			return err
		}
		docs = ids(1, 1)
	case "change_stream_resume":
		reply, err := r.admin.Database(parityDB).RunCommand(ctx, bson.D{{Key: "ping", Value: 1}}).Raw()
		if err != nil {
			return err
		}
		ts, i, ok := reply.Lookup("operationTime").TimestampOK()
		if !ok {
			return fmt.Errorf("ping reply has no operationTime (not a replica set?)")
		}
		r.opTime = bson.Timestamp{T: ts, I: i}
		docs = ids(1, 1)
	}
	if len(docs) == 0 {
		return nil
	}
	_, err := r.items().InsertMany(ctx, docs)
	return err
}

func (r *mongoCaseRun) failpointOff(ctx context.Context) error {
	return r.admin.Database("admin").RunCommand(ctx, bson.D{{Key: "configureFailPoint", Value: "failCommand"}, {Key: "mode", Value: "off"}}).Err()
}

func (r *mongoCaseRun) failpointOn(ctx context.Context, fp map[string]any) error {
	var mode any = "alwaysOn"
	if m, ok := fp["mode"].(map[string]any); ok {
		mode = bson.D{{Key: "times", Value: bsonValue(m["times"])}}
	}
	data := bson.D{}
	src, _ := fp["data"].(map[string]any)
	for _, k := range paritytest.SortedKeys(src) {
		data = append(data, bson.E{Key: k, Value: bsonValue(src[k])})
	}
	data = append(data, bson.E{Key: "appName", Value: r.appName})
	return r.admin.Database("admin").RunCommand(ctx, bson.D{
		{Key: "configureFailPoint", Value: "failCommand"}, {Key: "mode", Value: mode}, {Key: "data", Value: data},
	}).Err()
}

// bsonValue turns the fixture's JSON numbers into int32 when whole (error
// codes, block times, counts), recursively.
func bsonValue(v any) any {
	switch x := v.(type) {
	case float64:
		if x == math.Trunc(x) && math.Abs(x) < math.MaxInt32 {
			return int32(x)
		}
		return x
	case []any:
		out := bson.A{}
		for _, e := range x {
			out = append(out, bsonValue(e))
		}
		return out
	case map[string]any:
		out := bson.D{}
		for _, k := range paritytest.SortedKeys(x) {
			out = append(out, bson.E{Key: k, Value: bsonValue(x[k])})
		}
		return out
	}
	return v
}

// ── step 3: scenarios ────────────────────────────────────────────────────

func (r *mongoCaseRun) coll() *Collection { return r.client.Database(parityDB).Collection(parityColl) }

func sortByID() bson.D { return bson.D{{Key: "_id", Value: 1}} }

// scenario runs the calls of the case's scenario; the calls' own errors are
// the telemetry under test, not adapter errors.
func (r *mongoCaseRun) scenario(ctx context.Context) string {
	coll := r.coll()
	switch sc, _ := r.c.Input["scenario"].(string); sc {
	case "find":
		cur, err := coll.Find(ctx, bson.D{}, options.Find().SetSort(sortByID()).SetBatchSize(2))
		if err != nil {
			return "find: " + err.Error()
		}
		cur.Next(ctx)
		cur.Next(ctx)
		_ = cur.Close(ctx)
	case "find_one":
		callCtx := ctx
		if ms, ok := r.c.Input["client_timeout_ms"].(float64); ok {
			var cancel context.CancelFunc
			callCtx, cancel = context.WithTimeout(ctx, time.Duration(ms)*time.Millisecond)
			defer cancel()
		}
		_ = coll.FindOne(callCtx, bson.D{{Key: "_id", Value: 1}}).Err()
	case "find_one_cancelled":
		callCtx, cancel := context.WithCancel(ctx)
		timer := time.AfterFunc(200*time.Millisecond, cancel)
		_ = coll.FindOne(callCtx, bson.D{{Key: "_id", Value: 1}}).Err()
		timer.Stop()
		cancel()
	case "cursor_batches":
		cur, err := coll.Find(ctx, bson.D{}, options.Find().SetSort(sortByID()).SetBatchSize(2))
		if err != nil {
			return "find: " + err.Error()
		}
		for cur.Next(ctx) {
		}
		_ = cur.Close(ctx)
	case "insert_many_ordered_duplicate":
		_, _ = coll.InsertMany(ctx, []any{bson.D{{Key: "_id", Value: 2}}, bson.D{{Key: "_id", Value: 1}}, bson.D{{Key: "_id", Value: 3}}})
	case "insert_many_unordered_duplicate":
		_, _ = coll.InsertMany(ctx, []any{bson.D{{Key: "_id", Value: 1}}, bson.D{{Key: "_id", Value: 2}}, bson.D{{Key: "_id", Value: 2}}},
			options.InsertMany().SetOrdered(false))
	case "bulk_write_mixed_ordered_duplicate":
		_, _ = coll.BulkWrite(ctx, []mongo.WriteModel{insertModel(2), updateModel(2, 1), insertModel(1)})
	case "bulk_write_unordered_duplicate_update":
		_, _ = coll.BulkWrite(ctx, []mongo.WriteModel{insertModel(1), updateModel(1, 1)}, options.BulkWrite().SetOrdered(false))
	case "insert_many_two_batches":
		if _, err := coll.InsertMany(ctx, ids(0, 100000)); err != nil {
			return "insertMany: " + err.Error()
		}
	case "bulk_names_and_size":
		replace := func(id int) mongo.WriteModel {
			return mongo.NewReplaceOneModel().SetFilter(bson.D{{Key: "_id", Value: id}}).SetReplacement(bson.D{{Key: "n", Value: 1}})
		}
		updateAll := mongo.NewUpdateManyModel().SetFilter(bson.D{}).SetUpdate(bson.D{{Key: "$set", Value: bson.D{{Key: "n", Value: 2}}}})
		for i, models := range [][]mongo.WriteModel{
			{insertModel(10), insertModel(11)},
			{updateModel(1, 2), updateModel(2, 2)},
			{replace(1), replace(2)},
			{updateModel(1, 2), updateAll},
			{updateModel(1, 2), replace(2)},
			{insertModel(12)},
		} {
			if _, err := coll.BulkWrite(ctx, models); err != nil {
				return fmt.Sprintf("bulkWrite %d: %v", i, err)
			}
		}
		if _, err := coll.InsertMany(ctx, ids(13, 14)); err != nil {
			return "insertMany: " + err.Error()
		}
	case "client_bulk_write":
		if _, err := r.client.BulkWrite(ctx, []mongo.ClientBulkWrite{clientInsert(parityColl, 1), clientInsert(parityColl2, 1)}); err != nil {
			return "client bulkWrite: " + err.Error()
		}
	case "client_bulk_write_errors":
		_, _ = r.client.BulkWrite(ctx, []mongo.ClientBulkWrite{clientInsert(parityColl2, 5), clientInsert(parityColl, 1)},
			options.ClientBulkWrite().SetOrdered(false))
	case "change_stream_resume":
		wctx, cancel := context.WithTimeout(ctx, 30*time.Second)
		defer cancel()
		cs, err := coll.Watch(wctx, mongo.Pipeline{}, options.ChangeStream().SetBatchSize(0).SetStartAtOperationTime(&r.opTime))
		if err != nil {
			return "watch: " + err.Error()
		}
		if !cs.Next(wctx) {
			_ = cs.Close(ctx)
			return fmt.Sprintf("change stream: no event (err %v)", cs.Err())
		}
		_ = cs.Close(ctx)
	case "count_names":
		_, _ = coll.CountDocuments(ctx, bson.D{})
		_, _ = coll.EstimatedDocumentCount(ctx)
	case "cleanup_commands":
		cur, err := coll.Find(ctx, bson.D{}, options.Find().SetBatchSize(1))
		if err != nil {
			return "find: " + err.Error()
		}
		cur.Next(ctx)
		_ = cur.Close(ctx)
		sess, err := r.client.StartSession()
		if err != nil {
			return "session: " + err.Error()
		}
		_ = coll.FindOne(NewSessionContext(ctx, sess), bson.D{{Key: "_id", Value: 1}}).Err()
		sess.EndSession(ctx)
		_ = r.client.Disconnect(ctx)
		r.closedCl = true
	case "sensitive_command":
		_ = r.client.Database(parityDB).RunCommand(ctx, bson.D{
			{Key: "createUser", Value: "parity_user"}, {Key: "pwd", Value: "parity-test-only"}, {Key: "roles", Value: bson.A{}},
		}).Err()
	case "operation_name_table":
		return r.operationNameTable(ctx)
	default:
		return "unknown scenario " + sc
	}
	return ""
}

func insertModel(id int) mongo.WriteModel {
	return mongo.NewInsertOneModel().SetDocument(bson.D{{Key: "_id", Value: id}})
}

func updateModel(id, n int) mongo.WriteModel {
	return mongo.NewUpdateOneModel().SetFilter(bson.D{{Key: "_id", Value: id}}).SetUpdate(bson.D{{Key: "$set", Value: bson.D{{Key: "n", Value: n}}}})
}

func clientInsert(coll string, id int) mongo.ClientBulkWrite {
	return mongo.ClientBulkWrite{Database: parityDB, Collection: coll, Model: mongo.NewClientInsertOneModel().SetDocument(bson.D{{Key: "_id", Value: id}})}
}

// label runs one call of the operation-name table and remembers which spans
// it started.
func (r *mongoCaseRun) label(name string, call func()) {
	first := len(r.rec.dbSpans())
	call()
	r.labels[name] = [2]int{first, len(r.rec.dbSpans())}
}

// operationNameTable is one call per row of the shared table (MG-D2), in the
// order of parity/README.md; the calls' errors are part of what is measured.
func (r *mongoCaseRun) operationNameTable(ctx context.Context) string {
	db := r.client.Database(parityDB)
	coll := r.coll()
	id := func(v any) bson.D { return bson.D{{Key: "_id", Value: v}} }
	set := func(n int) bson.D { return bson.D{{Key: "$set", Value: bson.D{{Key: "n", Value: n}}}} }
	r.label("find", func() {
		if cur, err := coll.Find(ctx, bson.D{}); err == nil {
			_ = cur.Close(ctx)
		}
	})
	r.label("findOne", func() { _ = coll.FindOne(ctx, id(1)).Err() })
	r.label("insertOne", func() { _, _ = coll.InsertOne(ctx, id(10)) })
	r.label("insertMany", func() { _, _ = coll.InsertMany(ctx, ids(11, 12)) })
	r.label("updateOne", func() { _, _ = coll.UpdateOne(ctx, id(1), set(1)) })
	r.label("updateMany", func() { _, _ = coll.UpdateMany(ctx, bson.D{}, set(2)) })
	r.label("replaceOne", func() { _, _ = coll.ReplaceOne(ctx, id(1), bson.D{{Key: "n", Value: 3}}) })
	r.label("deleteOne", func() { _, _ = coll.DeleteOne(ctx, id(10)) })
	r.label("deleteMany", func() { _, _ = coll.DeleteMany(ctx, id(bson.D{{Key: "$in", Value: bson.A{11, 12}}})) })
	r.label("findOneAndUpdate", func() { _ = coll.FindOneAndUpdate(ctx, id(1), set(4)).Err() })
	r.label("findOneAndReplace", func() { _ = coll.FindOneAndReplace(ctx, id(1), bson.D{{Key: "n", Value: 5}}).Err() })
	r.label("findOneAndDelete", func() { _ = coll.FindOneAndDelete(ctx, id(3)).Err() })
	r.label("countDocuments", func() { _, _ = coll.CountDocuments(ctx, bson.D{}) })
	r.label("estimatedDocumentCount", func() { _, _ = coll.EstimatedDocumentCount(ctx) })
	r.label("distinct", func() { _ = coll.Distinct(ctx, "_id", bson.D{}).Err() })
	r.label("aggregate", func() {
		if cur, err := coll.Aggregate(ctx, mongo.Pipeline{}); err == nil {
			_ = cur.Close(ctx)
		}
	})
	r.label("createIndex", func() { _, _ = coll.Indexes().CreateOne(ctx, mongo.IndexModel{Keys: bson.D{{Key: "n", Value: 1}}}) })
	r.label("listIndexes", func() {
		if cur, err := coll.Indexes().List(ctx); err == nil {
			_ = cur.Close(ctx)
		}
	})
	r.label("dropIndex", func() { _ = coll.Indexes().DropOne(ctx, "n_1") })
	r.label("listCollections", func() {
		if cur, err := db.ListCollections(ctx, bson.D{}); err == nil {
			_ = cur.Close(ctx)
		}
	})
	r.label("listDatabases", func() { _, _ = r.client.ListDatabases(ctx, bson.D{}) })
	r.label("createCollection", func() { _ = db.CreateCollection(ctx, "c2") })
	r.label("createView", func() { _ = db.CreateView(ctx, "v2", parityColl, mongo.Pipeline{}) })
	r.label("renameCollection", func() {
		_ = r.client.Database("admin").RunCommand(ctx, bson.D{
			{Key: "renameCollection", Value: parityDB + ".c2"}, {Key: "to", Value: parityDB + ".c3"},
		}).Err()
	})
	r.label("dropCollection", func() { _ = db.Collection("c3").Drop(ctx) })
	r.label("bulkWriteOneType", func() { _, _ = coll.BulkWrite(ctx, []mongo.WriteModel{insertModel(20), insertModel(21)}) })
	r.label("bulkWriteMixed", func() { _, _ = coll.BulkWrite(ctx, []mongo.WriteModel{insertModel(22), updateModel(22, 1)}) })
	r.label("runCommand", func() { _ = db.RunCommand(ctx, bson.D{{Key: "ping", Value: 1}}).Err() })
	r.label("watch", func() {
		if cs, err := coll.Watch(ctx, mongo.Pipeline{}, options.ChangeStream().SetMaxAwaitTime(time.Millisecond)); err == nil {
			cs.TryNext(ctx)
			_ = cs.Close(ctx)
		}
	})
	for i, outcome := range []string{"commitTransaction", "abortTransaction"} {
		sess, err := r.client.StartSession()
		if err != nil {
			return "session: " + err.Error()
		}
		if err := sess.StartTransaction(); err != nil {
			return "start transaction: " + err.Error()
		}
		if _, err := coll.InsertOne(NewSessionContext(ctx, sess), id(30+i)); err != nil {
			return "insert in transaction: " + err.Error()
		}
		r.label(outcome, func() {
			if outcome == "commitTransaction" {
				_ = sess.CommitTransaction(ctx)
			} else {
				_ = sess.AbortTransaction(ctx)
			}
		})
		sess.EndSession(ctx)
	}
	return ""
}

// ── step 4: snapshot ─────────────────────────────────────────────────────

func (r *mongoCaseRun) snapshot(parent trace.Span, stdout string) map[string]any {
	spans := r.rec.dbSpans()
	var parentID trace.SpanID
	if parent != nil {
		parentID = parent.SpanContext().SpanID()
	}
	index := map[trace.SpanID]int{}
	for i, s := range spans {
		index[s.SpanContext().SpanID()] = i
	}
	ref := func(id trace.SpanID, named string) string {
		switch {
		case !id.IsValid():
			return named
		case parent != nil && id == parentID:
			return "app"
		}
		if i, ok := index[id]; ok {
			return "span:" + strconv.Itoa(i)
		}
		return "other"
	}
	cursors := map[int64]int{}
	cursorRef := func(v attribute.Value) any {
		if v.Type() != attribute.INT64 {
			return fmt.Sprintf("<non-int:%s>", strings.ToLower(v.Type().String()))
		}
		n := v.AsInt64()
		if n == 0 {
			return "cursor:0"
		}
		k, ok := cursors[n]
		if !ok {
			k = len(cursors) + 1
			cursors[n] = k
		}
		return "cursor:" + strconv.Itoa(k)
	}
	attrMap := func(kvs []attribute.KeyValue) map[string]any {
		m := map[string]any{}
		for _, kv := range kvs {
			if kv.Key == keyCursorID {
				m[string(kv.Key)] = cursorRef(kv.Value)
				continue
			}
			m[string(kv.Key)] = kv.Value.AsInterface()
		}
		return m
	}
	names := []any{}
	spanMap := map[string]any{}
	for i, s := range spans {
		names = append(names, s.Name())
		attrs := attrMap(s.Attributes())
		events := map[string]any{}
		eventNames := []any{}
		for j, e := range s.Events() {
			eventNames = append(eventNames, e.Name)
			events[strconv.Itoa(j)] = map[string]any{"name": e.Name, "attributes": attrMap(e.Attributes)}
		}
		links := []any{}
		for _, l := range s.Links() {
			links = append(links, ref(l.SpanContext.SpanID(), "other"))
		}
		entry := map[string]any{
			"name":                   s.Name(),
			"kind":                   strings.ToUpper(s.SpanKind().String()),
			"scope":                  s.InstrumentationScope().Name,
			"status":                 strings.ToUpper(s.Status().Code.String()),
			"status_description":     s.Status().Description,
			"server_address":         r.serverAddressField(attrs),
			"status_code_consistent": statusCodeConsistent(attrs),
			"attributes":             attrs,
			"event_names":            eventNames,
			"events":                 events,
			"links":                  links,
			"parent":                 ref(s.Parent().SpanID(), "root"),
			"duration_s":             s.EndTime().Sub(s.StartTime()).Seconds(),
		}
		spanMap[strconv.Itoa(i)] = entry
	}
	snap := map[string]any{"span_names": names, "spans": spanMap}
	if ro, ok := parent.(sdktrace.ReadOnlySpan); ok {
		keys := []string{}
		for _, kv := range ro.Attributes() {
			keys = append(keys, string(kv.Key))
		}
		sort.Strings(keys)
		snap["app_span_attribute_keys"] = keys
	}
	hexRef := func(hexID string) string {
		b, err := hex.DecodeString(hexID)
		if err != nil || len(b) != 8 {
			return "none"
		}
		var id trace.SpanID
		copy(id[:], b)
		return ref(id, "none")
	}
	records := r.records(stdout, hexRef)
	snap["records"] = records
	snap["record_count"] = len(records)
	snap["metric"] = r.metric(cursorRef, hexRef)
	if r.c.Input["scenario"] == "operation_name_table" {
		table := map[string]any{}
		for label, span := range r.labels {
			var ops []string
			for _, s := range spans[span[0]:span[1]] {
				for _, kv := range s.Attributes() {
					if kv.Key == keyDBOperation {
						ops = append(ops, kv.Value.AsString())
					}
				}
			}
			if len(ops) == 0 {
				table[label] = "<none>"
			} else {
				table[label] = strings.Join(ops, ",")
			}
		}
		snap["operation_names"] = table
	}
	// The core's child writes its snapshot as JSON and the parent reads it
	// back: the same here, so numbers are float64 for the matcher.
	raw, err := json.Marshal(snap)
	if err != nil {
		return map[string]any{"error": "snapshot: " + err.Error()}
	}
	var out map[string]any
	if err := json.Unmarshal(raw, &out); err != nil {
		return map[string]any{"error": "snapshot: " + err.Error()}
	}
	return out
}

func (r *mongoCaseRun) serverAddressField(attrs map[string]any) string {
	v, ok := attrs[string(keyServerAddress)]
	switch {
	case !ok:
		return "absent"
	case v == r.address:
		return "configured"
	}
	return "other"
}

// statusCodeConsistent: db.response.status_code absent, or a decimal string
// equal to error.type.
func statusCodeConsistent(attrs map[string]any) bool {
	code, ok := attrs[string(keyDBStatusCode)]
	if !ok {
		return true
	}
	s, isStr := code.(string)
	if !isStr || s == "" {
		return false
	}
	for _, ch := range s {
		if ch < '0' || ch > '9' {
			return false
		}
	}
	return attrs[string(keyErrorType)] == s
}

// records reads the helper's stdout JSON records of this package's scope.
func (r *mongoCaseRun) records(stdout string, spanRef func(string) string) map[string]any {
	out := map[string]any{}
	sc := bufio.NewScanner(strings.NewReader(stdout))
	sc.Buffer(make([]byte, 0, 64*1024), 16*1024*1024)
	for sc.Scan() {
		var line map[string]any
		if json.Unmarshal(sc.Bytes(), &line) != nil || line["logger"] != ScopeName {
			continue
		}
		attrs := map[string]any{}
		for k, v := range line {
			switch k {
			case "time", "level", "msg", "logger", "trace_id", "span_id":
			default:
				attrs[k] = v
			}
		}
		ctxRef := "none"
		if id, ok := line["span_id"].(string); ok {
			ctxRef = spanRef(id)
		}
		out[strconv.Itoa(len(out))] = map[string]any{
			"scope":      line["logger"],
			"severity":   line["level"],
			"body":       line["msg"],
			"attributes": attrs,
			"context":    ctxRef,
		}
	}
	return out
}

// metric reads db.client.operation.duration of this package's scope.
func (r *mongoCaseRun) metric(cursorRef func(attribute.Value) any, spanRef func(string) string) map[string]any {
	var rm metricdata.ResourceMetrics
	if err := r.reader.Collect(context.Background(), &rm); err != nil {
		return map[string]any{"count": 0, "error": err.Error()}
	}
	for _, sm := range rm.ScopeMetrics {
		if sm.Scope.Name != ScopeName {
			continue
		}
		for _, m := range sm.Metrics {
			h, ok := m.Data.(metricdata.Histogram[float64])
			if m.Name != operationDurationName || !ok {
				continue
			}
			type series struct {
				key   string
				value map[string]any
			}
			var list []series
			total := uint64(0)
			for _, dp := range h.DataPoints {
				attrs := map[string]any{}
				var parts []string
				for _, kv := range dp.Attributes.ToSlice() {
					v := kv.Value.AsInterface()
					if kv.Key == keyCursorID {
						v = cursorRef(kv.Value)
					}
					attrs[string(kv.Key)] = v
					parts = append(parts, fmt.Sprintf("%s=%v", kv.Key, v))
				}
				sort.Strings(parts)
				exemplar := "none"
				if len(dp.Exemplars) > 0 && len(dp.Exemplars[0].SpanID) == 8 {
					exemplar = spanRef(hex.EncodeToString(dp.Exemplars[0].SpanID))
				}
				total += dp.Count
				list = append(list, series{key: strings.Join(parts, "\x00"), value: map[string]any{
					"attributes":     attrs,
					"count":          dp.Count,
					"server_address": r.serverAddressField(attrs),
					"exemplar":       exemplar,
				}})
			}
			sort.Slice(list, func(i, j int) bool { return list[i].key < list[j].key })
			out := map[string]any{}
			for i, s := range list {
				out[strconv.Itoa(i)] = s.value
			}
			return map[string]any{"scope": sm.Scope.Name, "unit": m.Unit, "count": total, "series": out}
		}
	}
	return map[string]any{"count": 0}
}
