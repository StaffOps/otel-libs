package main

import (
	"context"
	"database/sql"
	"errors"
	"log/slog"
	"sync"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	otelhelper "github.com/staffops/otel-libs/go"
	"github.com/staffops/otel-libs/go/demo/internal/demokit"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	demov1 "github.com/staffops/otel-libs/go/demo/gen/otellibs/demo/v1"
)

// Statements: every value is a bind parameter (DR1), so db.query.text never
// holds an order id, customer or amount.
const (
	upsertSQL = `INSERT INTO orders (id, customer, amount, scenario, updated_at)
VALUES ($1, $2, $3, $4, now())
ON CONFLICT (id) DO UPDATE SET customer = EXCLUDED.customer, amount = EXCLUDED.amount,
  scenario = EXCLUDED.scenario, updated_at = EXCLUDED.updated_at`
	insertSQL = `INSERT INTO orders (id, customer, amount, scenario, updated_at)
VALUES ($1, $2, $3, $4, now())`
	selectSQL = `SELECT id, customer, amount, scenario, updated_at FROM orders WHERE id = $1`
)

// sqlStateUniqueViolation is the SQLSTATE the schema's trigger raises.
const sqlStateUniqueViolation = "23505"

// SQLSTATEs of a database that lost the demo schema (a replaced
// demo-postgres pod, emptyDir): the table, or the trigger's function.
const (
	sqlStateUndefinedTable    = "42P01"
	sqlStateUndefinedFunction = "42883"
)

// schemaReapplyEvery is the least time between two schema applications.
const schemaReapplyEvery = 5 * time.Second

// schemaMissing reports an undefined table or function: the schema is gone.
func schemaMissing(err error) bool {
	var pgErr *pgconn.PgError
	return errors.As(err, &pgErr) && (pgErr.Code == sqlStateUndefinedTable || pgErr.Code == sqlStateUndefinedFunction)
}

// schemaKeeper applies schema.sql again when an order finds it missing
// (MQ-D25 item 6: PostgreSQL recovery): idempotent as at start-up, one
// application at a time, at most once per schemaReapplyEvery, one WARN per
// series (until an order succeeds). A nil apply disables it.
type schemaKeeper struct {
	apply    func(ctx context.Context) error
	mu       sync.Mutex
	lastOK   time.Time
	lastTry  time.Time
	inSeries bool
	now      func() time.Time
}

func (k *schemaKeeper) clock() time.Time {
	if k.now != nil {
		return k.now()
	}
	return time.Now()
}

// ensure applies the schema unless it was tried within schemaReapplyEvery,
// and reports whether it is applied (now, or by a recent success), so the
// caller retries its order once.
func (k *schemaKeeper) ensure(ctx context.Context, logger *slog.Logger) bool {
	if k == nil || k.apply == nil {
		return false
	}
	k.mu.Lock()
	defer k.mu.Unlock()
	now := k.clock()
	if !k.lastTry.IsZero() && now.Sub(k.lastTry) < schemaReapplyEvery {
		return !k.lastOK.IsZero() && now.Sub(k.lastOK) < schemaReapplyEvery
	}
	k.lastTry = now
	if err := k.apply(ctx); err != nil {
		logger.WarnContext(ctx, "postgres schema not applied", "db.system.name", "postgresql",
			"error.type", demokit.ErrorType(err), "error", err.Error())
		return false
	}
	k.lastOK = now
	if !k.inSeries {
		k.inSeries = true
		logger.WarnContext(ctx, "postgres schema missing: applied again", "db.system.name", "postgresql")
	}
	return true
}

// ok ends a series: an order's database work succeeded.
func (k *schemaKeeper) ok() {
	if k == nil {
		return
	}
	k.mu.Lock()
	k.inSeries = false
	k.mu.Unlock()
}

// orderRow is one row of the orders table.
type orderRow struct {
	ID, Customer, Scenario string
	Amount                 float64
	UpdatedAt              time.Time
}

// store is the backend's database access (an interface so the service logic
// is testable without PostgreSQL).
type store interface {
	Upsert(ctx context.Context, o orderRow) error
	Insert(ctx context.Context, o orderRow) error
	Get(ctx context.Context, id string) (orderRow, error)
}

// sqlStore runs the statements on the instrumented pool.
type sqlStore struct{ db *sql.DB }

func (s *sqlStore) Upsert(ctx context.Context, o orderRow) error {
	_, err := s.db.ExecContext(ctx, upsertSQL, o.ID, o.Customer, o.Amount, o.Scenario)
	return err
}

func (s *sqlStore) Insert(ctx context.Context, o orderRow) error {
	_, err := s.db.ExecContext(ctx, insertSQL, o.ID, o.Customer, o.Amount, o.Scenario)
	return err
}

func (s *sqlStore) Get(ctx context.Context, id string) (orderRow, error) {
	var r orderRow
	err := s.db.QueryRowContext(ctx, selectSQL, id).Scan(&r.ID, &r.Customer, &r.Amount, &r.Scenario, &r.UpdatedAt)
	return r, err
}

// mirrorBound is the one bound of the MongoDB upsert and find of an ok order
// together, also the driver's server-selection timeout (MG-D10).
const mirrorBound = time.Second

// mirror is the backend's MongoDB copy of an ok order (MT11, MG-D10; an
// interface so the service is testable without MongoDB): an updateOne with
// upsert and a findOne on the same _id, the PostgreSQL order id.
type mirror interface {
	Upsert(ctx context.Context, o orderRow) error
	Find(ctx context.Context, id string) error
}

// orderService implements demo.v1.OrderService.
type orderService struct {
	demov1.UnimplementedOrderServiceServer
	store  store
	tracer trace.Tracer
	logger *slog.Logger
	ins    *demokit.Instruments
	run    string
	// mirror is nil when the MongoDB leg is off; mirrorBound is its bound
	// (a field so tests can shorten it).
	mirror      mirror
	mirrorBound time.Duration
	// schema applies schema.sql again when it is found missing (nil: never).
	schema *schemaKeeper
}

// PlaceOrder handles one order in the demo span demo.order.process, the owning
// span of the backend's failures (DE-D8). otelhelper.WithSpan applies the A45
// rule to it (contract design D15): a returned error marks it (status ERROR
// without description, error.type from the error's ErrorType() method, no
// exception event) and writes the one ERROR record with the message and the
// stack in its context. The custom metrics are recorded inside the span (so
// they get trace_based exemplars); the gRPC status, with a constant message,
// is built after the span ended.
func (s *orderService) PlaceOrder(ctx context.Context, req *demov1.PlaceOrderRequest) (*demov1.PlaceOrderResponse, error) {
	if !demokit.ValidScenario(req.GetScenario()) {
		return nil, status.Error(codes.InvalidArgument, "unknown scenario")
	}
	var id string
	err := otelhelper.WithSpan(ctx, s.tracer, "demo.order.process", func(ctx context.Context) error {
		start := time.Now()
		var err error
		id, err = s.process(ctx, req)
		if schemaMissing(err) && s.schema.ensure(ctx, s.logger) {
			id, err = s.process(ctx, req) // once, on the schema applied again
		}
		if err == nil {
			s.schema.ok()
		}
		if err == nil {
			s.logger.InfoContext(ctx, "order processed", "order.id", id, "demo.scenario", req.GetScenario())
		}
		attrs := metric.WithAttributes(demokit.MetricAttributes(req.GetScenario(), err)...)
		s.ins.Processed.Add(ctx, 1, attrs)
		s.ins.Duration.Record(ctx, time.Since(start).Seconds(), attrs)
		return err
	}, trace.WithAttributes(
		demokit.Scenario(req.GetScenario()),
		attribute.String("order.id", req.GetOrderId()),
	))
	if err != nil {
		code, msg := grpcStatus(err)
		return nil, status.Error(code, msg)
	}
	return &demov1.PlaceOrderResponse{OrderId: id, Status: "processed"}, nil
}

// process is the business logic: the amount rule first (business_error),
// then the trigger-raised duplicate for db_error, else upsert and read back.
func (s *orderService) process(ctx context.Context, req *demov1.PlaceOrderRequest) (string, error) {
	if req.GetAmount() > demokit.MaxOrderAmount {
		return "", &demokit.OrderRejectedError{Run: s.run}
	}
	row := orderRow{ID: req.GetOrderId(), Customer: req.GetCustomer(), Amount: req.GetAmount(), Scenario: req.GetScenario()}
	if req.GetScenario() == demokit.ScenarioDBError {
		row.ID = demokit.DuplicateID(s.run)
		err := s.store.Insert(ctx, row)
		if err == nil {
			return "", errors.New("the dup- trigger did not fire: check demo/sql/schema.sql")
		}
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == sqlStateUniqueViolation {
			return "", &demokit.OrderExistsError{ID: row.ID, Err: err}
		}
		return "", err
	}
	if err := s.store.Upsert(ctx, row); err != nil {
		return "", err
	}
	got, err := s.store.Get(ctx, row.ID)
	if err != nil {
		return "", err
	}
	if req.GetScenario() == demokit.ScenarioOK {
		s.mirrorOrder(ctx, got)
	}
	return got.ID, nil
}

// mirrorOrder copies the order to MongoDB after the PostgreSQL work, best
// effort (MG-D10): both calls share one bound; a failure (the package wrote
// its own ERROR record) writes one WARN record and the order still succeeds,
// demo.order.process stays Unset.
func (s *orderService) mirrorOrder(ctx context.Context, row orderRow) {
	if s.mirror == nil {
		return
	}
	bound := s.mirrorBound
	if bound <= 0 {
		bound = mirrorBound
	}
	mctx, cancel := context.WithTimeout(ctx, bound)
	defer cancel()
	err := s.mirror.Upsert(mctx, row)
	if err == nil {
		err = s.mirror.Find(mctx, row.ID)
	}
	if err != nil {
		s.logger.WarnContext(ctx, "order not mirrored to MongoDB", "db.system.name", "mongodb",
			"error.type", demokit.ErrorType(err), "error", err.Error())
	}
}

// GetOrder reads one stored order; NOT_FOUND when absent.
func (s *orderService) GetOrder(ctx context.Context, req *demov1.GetOrderRequest) (*demov1.Order, error) {
	r, err := s.store.Get(ctx, req.GetOrderId())
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, status.Error(codes.NotFound, "order not found")
	case err != nil:
		return nil, status.Error(codes.Internal, "internal error")
	}
	return &demov1.Order{
		OrderId:   r.ID,
		Customer:  r.Customer,
		Amount:    r.Amount,
		Scenario:  r.Scenario,
		UpdatedAt: r.UpdatedAt.UTC().Format(time.RFC3339),
	}, nil
}

// grpcStatus maps a failure to its gRPC code and constant message (design
// "Scenario table"); the message never carries the run token.
func grpcStatus(err error) (codes.Code, string) {
	var (
		rejected *demokit.OrderRejectedError
		exists   *demokit.OrderExistsError
	)
	switch {
	case errors.As(err, &rejected):
		return codes.FailedPrecondition, "order rejected"
	case errors.As(err, &exists):
		return codes.AlreadyExists, "order exists"
	}
	return codes.Internal, "order failed"
}
