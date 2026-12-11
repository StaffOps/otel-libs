// Command mongoprobe is the Go MongoDB probe of specs/mongodb-instrumentation
// MT7 (design MG-D8): one run of the MT7 calls against a real replica set
// through ext/otelmongo and the driver v2, exported through the helper. It
// runs as a Kubernetes Job (testing/k8s/mongo/probe.sh) and `verify.py mongo`
// checks what reached Tempo, Loki and Prometheus.
//
// Trace layout (testing/k8s/mongoprobe.py): one root span "mongo.probe", one
// "mongo.probe.step" span (attribute probe.step) per step and one
// "mongo.probe.control" span (attribute probe.control) per failpoint command,
// which runs on database admin through the same instrumented client. The
// failpoints carry the client's appName, so they only hit this probe.
//
// Environment: MONGO_URI (no credentials; never printed), MONGO_DATABASE
// (otelmongo_probe), PROBE_LANG (collection items_<lang>, default go),
// PROBE_IDLE_SECONDS (10) and PROBE_MAX_AWAIT_MS (1000) for the change-stream
// idle, and the standard OTEL_* variables; the appName is OTEL_SERVICE_NAME.
//
// Exit 0 when every step had its expected outcome and the telemetry flush
// succeeded, 1 otherwise.
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/ext/otelmongo"
	"go.mongodb.org/mongo-driver/v2/bson"
	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"
)

// The span names and attributes verify.py mongo looks for (testing/k8s/mongoprobe.py).
const (
	rootSpan    = "mongo.probe"
	stepSpan    = "mongo.probe.step"
	stepKey     = "probe.step"
	controlSpan = "mongo.probe.control"
	controlKey  = "probe.control"
	scopeName   = "mongo-probe"
)

var nameRE = regexp.MustCompile(`^[a-z0-9-]{1,64}$`)

type settings struct {
	uri        string
	database   string
	collection string
	appName    string
	idle       time.Duration
	maxAwait   time.Duration
}

func main() {
	os.Exit(run())
}

func run() int {
	logger := slog.New(slog.NewTextHandler(os.Stderr, nil))
	cfg, err := config()
	if err != nil {
		logger.Error("mongoprobe: configuration", "error", err.Error())
		return 1
	}
	if err := waitTCP(firstHost(cfg.uri), 120*time.Second); err != nil {
		logger.Error("mongoprobe: server not reachable", "error_type", fmt.Sprintf("%T", err))
		return 1
	}

	ctx := context.Background()
	shutdown, err := otelhelper.Setup(ctx)
	if err != nil {
		logger.Error("mongoprobe: otel setup", "error", err.Error())
		return 1
	}
	failures := probe(ctx, cfg, logger)

	flushCtx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	if err := shutdown(flushCtx); err != nil {
		logger.Error("mongoprobe: otel shutdown", "error", err.Error())
		failures++
	}
	if failures > 0 {
		logger.Error("mongoprobe: done with failures", "failures", failures)
		return 1
	}
	logger.Info("mongoprobe: done", "collection", cfg.collection)
	return 0
}

// config reads the environment. The URI is kept in memory and never logged.
func config() (settings, error) {
	lang := envOr("PROBE_LANG", "go")
	if !nameRE.MatchString(lang) {
		return settings{}, fmt.Errorf("PROBE_LANG must match %s", nameRE)
	}
	uri := os.Getenv("MONGO_URI")
	if uri == "" {
		return settings{}, errors.New("MONGO_URI is not set")
	}
	idle, err := positive("PROBE_IDLE_SECONDS", "10")
	if err != nil {
		return settings{}, err
	}
	await, err := positive("PROBE_MAX_AWAIT_MS", "1000")
	if err != nil {
		return settings{}, err
	}
	app := envOr("OTEL_SERVICE_NAME", "mongo-probe-"+lang)
	if len(app) > 128 {
		app = app[:128]
	}
	return settings{
		uri:        uri,
		database:   envOr("MONGO_DATABASE", "otelmongo_probe"),
		collection: "items_" + strings.ReplaceAll(lang, "-", "_"),
		appName:    app,
		idle:       time.Duration(idle) * time.Second,
		maxAwait:   time.Duration(await) * time.Millisecond,
	}, nil
}

func positive(name, fallback string) (int, error) {
	n, err := strconv.Atoi(envOr(name, fallback))
	if err != nil || n <= 0 {
		return 0, fmt.Errorf("%s must be a positive whole number", name)
	}
	return n, nil
}

func envOr(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

// firstHost is the first host:port of a mongodb:// connection string (port
// 27017 when it has none).
func firstHost(uri string) string {
	rest := uri
	if i := strings.Index(rest, "://"); i >= 0 {
		rest = rest[i+3:]
	}
	if i := strings.IndexAny(rest, "/?"); i >= 0 {
		rest = rest[:i]
	}
	if i := strings.LastIndex(rest, "@"); i >= 0 {
		rest = rest[i+1:]
	}
	host := strings.Split(rest, ",")[0]
	if h, err := url.PathUnescape(host); err == nil {
		host = h
	}
	if _, _, err := net.SplitHostPort(host); err != nil {
		host = net.JoinHostPort(host, "27017")
	}
	return host
}

// waitTCP waits until the server accepts a TCP connection, without the driver,
// so no span is produced before the probe's own trace.
func waitTCP(addr string, limit time.Duration) error {
	deadline := time.Now().Add(limit)
	for {
		conn, err := net.DialTimeout("tcp", addr, 3*time.Second)
		if err == nil {
			return conn.Close()
		}
		if time.Now().After(deadline) {
			return err
		}
		time.Sleep(2 * time.Second)
	}
}

// outcome names an error for the comparison and the log: "ok", the server
// code(s), "timeout", "canceled" or the Go type. Never the error text.
func outcome(err error) string {
	switch {
	case err == nil:
		return "ok"
	case errors.Is(err, context.Canceled):
		return "canceled"
	}
	if codes := mongo.ErrorCodes(err); len(codes) > 0 {
		parts := make([]string, 0, len(codes))
		for _, c := range codes {
			parts = append(parts, strconv.Itoa(c))
		}
		return strings.Join(parts, ",")
	}
	if mongo.IsTimeout(err) {
		return "timeout"
	}
	return fmt.Sprintf("%T", err)
}

// hasCode reports whether err carries the server code (a command error, a
// write error of a write or bulk exception, or a write-concern error).
func hasCode(err error, code int) bool {
	for _, c := range mongo.ErrorCodes(err) {
		if c == code {
			return true
		}
	}
	return false
}

// probe runs the MT7 calls under one root span and returns how many had an
// unexpected outcome.
func probe(ctx context.Context, cfg settings, logger *slog.Logger) int {
	tracer := otelhelper.GetTracer(scopeName)
	ctx, root := tracer.Start(ctx, rootSpan, trace.WithSpanKind(trace.SpanKindInternal))
	defer root.End()

	client, err := otelmongo.Connect(ctx, cfg.uri,
		otelmongo.WithClientOptions(options.Client().SetAppName(cfg.appName)))
	if err != nil {
		logger.Error("mongoprobe: connect", "error_type", fmt.Sprintf("%T", err))
		return 1
	}
	defer func() {
		dctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_ = client.Disconnect(dctx)
	}()
	admin := client.Database("admin")
	db := client.Database(cfg.database)
	coll := db.Collection(cfg.collection)
	byID := func(id int) bson.D { return bson.D{{Key: "_id", Value: id}} }
	sortByID := bson.D{{Key: "_id", Value: 1}}

	failures := 0
	// step runs fn under a step span; want returns "" when the outcome is the
	// expected one, else what was expected (for the log).
	step := func(name string, fn func(context.Context) error, want func(error) string) {
		sctx, span := tracer.Start(ctx, stepSpan, trace.WithAttributes(attribute.String(stepKey, name)))
		defer span.End()
		err := fn(sctx)
		if expected := want(err); expected != "" {
			logger.Error("mongoprobe: unexpected outcome", "step", name, "want", expected, "got", outcome(err))
			failures++
		}
	}
	ok := func(err error) string {
		if err != nil {
			return "ok"
		}
		return ""
	}
	code := func(c int) func(error) string {
		return func(err error) string {
			if err != nil && hasCode(err, c) {
				return ""
			}
			return strconv.Itoa(c)
		}
	}
	// control sets (or clears) the failCommand failpoint through the same client, on admin.
	control := func(name string, mode any, data bson.D) {
		cctx, span := tracer.Start(ctx, controlSpan, trace.WithAttributes(attribute.String(controlKey, name)))
		defer span.End()
		cmd := bson.D{{Key: "configureFailPoint", Value: "failCommand"}, {Key: "mode", Value: mode}}
		if data != nil {
			cmd = append(cmd, bson.E{Key: "data", Value: append(data, bson.E{Key: "appName", Value: cfg.appName})})
		}
		if err := admin.RunCommand(cctx, cmd).Err(); err != nil {
			logger.Error("mongoprobe: failpoint", "control", name, "got", outcome(err))
			failures++
		}
	}
	once := bson.D{{Key: "times", Value: int32(1)}}
	findCount := func(c context.Context, opts *options.FindOptionsBuilder, want int) error {
		cur, err := coll.Find(c, bson.D{}, opts)
		if err != nil {
			return err
		}
		n := 0
		for cur.Next(c) {
			n++
		}
		err = cur.Err()
		_ = cur.Close(c)
		if err != nil {
			return err
		}
		if n != want {
			return fmt.Errorf("find returned %d documents, want %d", n, want)
		}
		return nil
	}
	inTransaction := func(c context.Context, body func(context.Context) error, commit bool) error {
		sess, err := client.StartSession()
		if err != nil {
			return err
		}
		defer sess.EndSession(c)
		if err := sess.StartTransaction(); err != nil {
			return err
		}
		sctx := otelmongo.NewSessionContext(c, sess)
		if err := body(sctx); err != nil {
			_ = sess.AbortTransaction(c)
			return err
		}
		if commit {
			return sess.CommitTransaction(c)
		}
		return sess.AbortTransaction(c)
	}

	// 1. reset
	control("reset", "off", nil)
	// 2. seed
	step("seed", func(c context.Context) error {
		if _, err := coll.DeleteMany(c, bson.D{}); err != nil {
			return err
		}
		docs := make([]any, 0, 5)
		for i := 1; i <= 5; i++ {
			docs = append(docs, bson.D{{Key: "_id", Value: i}, {Key: "n", Value: 0}})
		}
		_, err := coll.InsertMany(c, docs)
		return err
	}, ok)
	// 3. find: one batch, no getMore.
	step("find", func(c context.Context) error {
		return findCount(c, options.Find().SetSort(sortByID), 5)
	}, ok)
	// 4. cursor: batch size 2, find + two getMore.
	step("cursor", func(c context.Context) error {
		return findCount(c, options.Find().SetSort(sortByID).SetBatchSize(2), 5)
	}, ok)
	// 5-6. retried find: HostUnreachable (6) once, the retry succeeds.
	control("retry_find", once, bson.D{
		{Key: "failCommands", Value: bson.A{"find"}}, {Key: "blockConnection", Value: true},
		{Key: "blockTimeMS", Value: int32(200)}, {Key: "errorCode", Value: int32(6)},
	})
	step("retry_find", func(c context.Context) error {
		return coll.FindOne(c, byID(1)).Err()
	}, ok)
	// 7-8. failpoint error: BadValue (2), not retryable.
	control("failpoint_error", once, bson.D{
		{Key: "failCommands", Value: bson.A{"find"}}, {Key: "errorCode", Value: int32(2)},
	})
	step("failpoint_error", func(c context.Context) error {
		return coll.FindOne(c, byID(1)).Err()
	}, code(2))
	// 9. duplicate key on a single insert.
	step("duplicate_insert", func(c context.Context) error {
		_, err := coll.InsertOne(c, byID(1))
		return err
	}, code(11000))
	// 10. duplicate key in an ordered mixed bulk.
	step("duplicate_bulk", func(c context.Context) error {
		_, err := coll.BulkWrite(c, []mongo.WriteModel{
			mongo.NewInsertOneModel().SetDocument(byID(6)),
			mongo.NewUpdateOneModel().SetFilter(byID(6)).SetUpdate(bson.D{{Key: "$set", Value: bson.D{{Key: "n", Value: 1}}}}),
			mongo.NewInsertOneModel().SetDocument(byID(1)),
		})
		return err
	}, code(11000))
	// 11. a committed transaction.
	step("transaction", func(c context.Context) error {
		return inTransaction(c, func(s context.Context) error {
			if _, err := coll.InsertOne(s, bson.D{{Key: "_id", Value: 100}, {Key: "n", Value: 0}}); err != nil {
				return err
			}
			_, err := coll.UpdateOne(s, byID(100), bson.D{{Key: "$set", Value: bson.D{{Key: "n", Value: 1}}}})
			return err
		}, true)
	}, ok)
	// 12. an aborted transaction.
	step("abort", func(c context.Context) error {
		return inTransaction(c, func(s context.Context) error {
			_, err := coll.InsertOne(s, byID(200))
			return err
		}, false)
	}, ok)
	// 13. a change stream left idle: about one getMore per await period.
	step("change_stream", func(c context.Context) error {
		cs, err := coll.Watch(c, mongo.Pipeline{}, options.ChangeStream().SetMaxAwaitTime(cfg.maxAwait))
		if err != nil {
			return err
		}
		events := 0
		deadline := time.Now().Add(cfg.idle)
		for time.Now().Before(deadline) {
			if cs.TryNext(c) {
				events++
				continue
			}
			if err := cs.Err(); err != nil {
				_ = cs.Close(c)
				return err
			}
		}
		if events > 0 {
			logger.Info("mongoprobe: change events while idle", "events", events)
		}
		return cs.Close(c)
	}, ok)
	// 14-15. a find blocked on the server, cancelled by the caller after 200 ms.
	control("cancelled_find", once, bson.D{
		{Key: "failCommands", Value: bson.A{"find"}}, {Key: "blockConnection", Value: true},
		{Key: "blockTimeMS", Value: int32(2000)},
	})
	step("cancelled_find", func(c context.Context) error {
		cctx, cancel := context.WithCancel(c)
		defer cancel()
		timer := time.AfterFunc(200*time.Millisecond, cancel)
		defer timer.Stop()
		return coll.FindOne(cctx, byID(1)).Err()
	}, func(err error) string {
		if errors.Is(err, context.Canceled) {
			return ""
		}
		return "canceled"
	})
	// 16. a server-side timeout: the driver sends maxTimeMS from the context
	// deadline (driver v2 has no MaxTime option); the scan takes 1 s. The
	// client-side deadline may fire first: both outcomes are accepted.
	step("timeout", func(c context.Context) error {
		tctx, cancel := context.WithTimeout(c, 500*time.Millisecond)
		defer cancel()
		cur, err := coll.Find(tctx, bson.D{{Key: "$where", Value: "sleep(200) || false"}})
		if err != nil {
			return err
		}
		for cur.Next(tctx) {
		}
		err = cur.Err()
		_ = cur.Close(c)
		return err
	}, func(err error) string {
		switch {
		case err != nil && hasCode(err, 50):
			logger.Info("mongoprobe: timeout step", "outcome", "server maxTimeMS (50)")
			return ""
		case err != nil && mongo.IsTimeout(err):
			logger.Info("mongoprobe: timeout step", "outcome", "client-side deadline")
			return ""
		}
		return "50 or timeout"
	})
	// 17-18. a failed sensitive command: no text may be recorded.
	control("sensitive", once, bson.D{
		{Key: "failCommands", Value: bson.A{"createUser"}}, {Key: "errorCode", Value: int32(2)},
	})
	step("sensitive", func(c context.Context) error {
		return db.RunCommand(c, bson.D{
			{Key: "createUser", Value: "probe_user"}, {Key: "pwd", Value: "probe-test-only"}, {Key: "roles", Value: bson.A{}},
		}).Err()
	}, code(2))
	return failures
}
