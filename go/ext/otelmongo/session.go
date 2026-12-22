package otelmongo

import (
	"context"
	"time"

	"go.mongodb.org/mongo-driver/v2/bson"
	"go.mongodb.org/mongo-driver/v2/mongo"
	"go.mongodb.org/mongo-driver/v2/mongo/options"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
)

// Session wraps *mongo.Session. CommitTransaction and AbortTransaction are
// operation spans ("commitTransaction admin", "abortTransaction admin") when
// they send a command; WithTransaction is an INTERNAL span "transaction"
// without db.* attributes that parents the callback's operation spans and the
// commits it sends (design MG-D2, MG-D3). Pass the session to the wrapper's
// operations with NewSessionContext.
type Session struct {
	s      *mongo.Session
	client *Client
}

type sessionKey struct{}

// NewSessionContext returns ctx carrying s for the driver (mongo.NewSessionContext)
// and for SessionFromContext.
func NewSessionContext(ctx context.Context, s *Session) context.Context {
	return context.WithValue(mongo.NewSessionContext(ctx, s.s), sessionKey{}, s)
}

// SessionFromContext returns the wrapper of the session ctx carries for the
// driver, or nil. Callbacks of Client.UseSession and Session.WithTransaction
// get such a context.
func SessionFromContext(ctx context.Context) *Session {
	if ctx == nil {
		return nil
	}
	s, _ := ctx.Value(sessionKey{}).(*Session)
	if s == nil || s.s != mongo.SessionFromContext(ctx) {
		return nil
	}
	return s
}

// Unwrap returns the driver session. Its calls are not instrumented.
func (s *Session) Unwrap() *mongo.Session { return s.s }

// ID is mongo.Session.ID.
func (s *Session) ID() bson.Raw { return s.s.ID() }

// EndSession is mongo.Session.EndSession. When a transaction is running the
// driver aborts it: an abortTransaction span, never ERROR (the driver
// swallows abort errors).
func (s *Session) EndSession(ctx context.Context) {
	it := s.client.t.newIteration(iterTxn, opSpec{db: "admin"}, nil)
	s.s.EndSession(withState(ctx, it))
	it.finish(ctx, nil, false, "abortTransaction")
}

// WithTransaction is mongo.Session.WithTransaction under an INTERNAL span
// "transaction". fn gets a context carrying the session (SessionFromContext);
// each commit or abort the driver sends is a span under "transaction".
func (s *Session) WithTransaction(ctx context.Context, fn func(ctx context.Context) (any, error), opts ...options.Lister[options.TransactionOptions]) (any, error) {
	if ctx == nil {
		ctx = context.Background()
	}
	start := time.Now()
	ctx, span := s.client.t.tracer.Start(ctx, "transaction", trace.WithSpanKind(trace.SpanKindInternal), trace.WithTimestamp(start))
	it := s.client.t.newIteration(iterTxn, opSpec{db: "admin"}, nil)
	it.backdate = false
	defer func() {
		// A panic (the callback's or the driver's) still ends the spans.
		if p := recover(); p != nil {
			it.finish(ctx, driverPanic{value: p}, false, "commitTransaction")
			span.SetStatus(codes.Error, "")
			span.End()
			panic(p)
		}
	}()
	res, err := s.s.WithTransaction(withState(ctx, it), func(sctx context.Context) (any, error) {
		return fn(context.WithValue(sctx, sessionKey{}, s))
	}, opts...)
	it.finish(ctx, err, false, "commitTransaction")
	if classify(err) == outcomeFailure {
		span.SetStatus(codes.Error, "")
	}
	span.End()
	return res, err
}

// StartTransaction is mongo.Session.StartTransaction (no command).
func (s *Session) StartTransaction(opts ...options.Lister[options.TransactionOptions]) error {
	return s.s.StartTransaction(opts...)
}

// AbortTransaction sends abortTransaction when the transaction sent a
// command: one span, never ERROR from the server (the driver swallows abort
// errors and returns nil).
func (s *Session) AbortTransaction(ctx context.Context) error {
	it := s.client.t.newIteration(iterTxn, opSpec{db: "admin"}, nil)
	defer it.finishOnPanic(ctx, "abortTransaction")
	err := s.s.AbortTransaction(withState(ctx, it))
	it.finish(ctx, err, true, "abortTransaction")
	return err
}

// CommitTransaction sends commitTransaction when the transaction sent a
// command: one span, retries included (an attempt event each).
func (s *Session) CommitTransaction(ctx context.Context) error {
	it := s.client.t.newIteration(iterTxn, opSpec{db: "admin"}, nil)
	defer it.finishOnPanic(ctx, "commitTransaction")
	err := s.s.CommitTransaction(withState(ctx, it))
	it.finish(ctx, err, true, "commitTransaction")
	return err
}

// ClusterTime is mongo.Session.ClusterTime.
func (s *Session) ClusterTime() bson.Raw { return s.s.ClusterTime() }

// SnapshotTime is mongo.Session.SnapshotTime.
func (s *Session) SnapshotTime() bson.Timestamp { return s.s.SnapshotTime() }

// AdvanceClusterTime is mongo.Session.AdvanceClusterTime.
func (s *Session) AdvanceClusterTime(d bson.Raw) error { return s.s.AdvanceClusterTime(d) }

// OperationTime is mongo.Session.OperationTime.
func (s *Session) OperationTime() *bson.Timestamp { return s.s.OperationTime() }

// AdvanceOperationTime is mongo.Session.AdvanceOperationTime.
func (s *Session) AdvanceOperationTime(ts *bson.Timestamp) error { return s.s.AdvanceOperationTime(ts) }

// Client returns the wrapper of the session's client.
func (s *Session) Client() *Client { return s.client }

// TransactionRunning is mongo.Session.TransactionRunning.
func (s *Session) TransactionRunning() bool { return s.s.TransactionRunning() }
