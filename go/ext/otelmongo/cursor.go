package otelmongo

import (
	"context"
	"time"

	"go.mongodb.org/mongo-driver/v2/bson"
	"go.mongodb.org/mongo-driver/v2/mongo"
)

// Cursor wraps *mongo.Cursor. Each getMore a call sends is one CLIENT span
// "getMore {collection}", a sibling of the span that created the cursor under
// the caller's span, with db.mongodb.cursor_id and a link to that span; a call
// served from the buffered batch sends nothing and has no span (design MG-D3).
// All is one span for all its batches. Close's killCursors is cleanup: no
// span.
type Cursor struct {
	// Current is the document the last Next or TryNext returned (the
	// driver's Cursor.Current).
	Current bson.Raw

	c        *mongo.Cursor
	t        *telemetry
	template opSpec
	link     *linkTarget
}

// Unwrap returns the driver cursor. Its calls are not instrumented.
func (c *Cursor) Unwrap() *mongo.Cursor { return c.c }

// ID is the cursor id, 0 once closed or exhausted.
func (c *Cursor) ID() int64 { return c.c.ID() }

// Next is mongo.Cursor.Next with a span per getMore it sends.
func (c *Cursor) Next(ctx context.Context) bool { return c.iterate(ctx, c.c.Next) }

// TryNext is mongo.Cursor.TryNext with a span per getMore it sends.
func (c *Cursor) TryNext(ctx context.Context) bool { return c.iterate(ctx, c.c.TryNext) }

func (c *Cursor) iterate(ctx context.Context, step func(context.Context) bool) bool {
	needed := c.c.RemainingBatchLength() == 0 && c.c.ID() != 0 && c.c.Err() == nil
	it := c.t.newIteration(iterCursor, c.template, c.link)
	defer it.finishOnPanic(ctx, "getMore")
	ok := step(withState(ctx, it))
	var err error
	if !ok && needed {
		err = c.c.Err()
	}
	it.finish(ctx, err, needed, "getMore")
	c.Current = c.c.Current
	return ok
}

// Decode is mongo.Cursor.Decode.
func (c *Cursor) Decode(val any) error { return c.c.Decode(val) }

// Err is mongo.Cursor.Err.
func (c *Cursor) Err() error { return c.c.Err() }

// Close is mongo.Cursor.Close (killCursors: no span).
func (c *Cursor) Close(ctx context.Context) error { return c.c.Close(ctx) }

// All is mongo.Cursor.All: one getMore span for the whole call when it needs
// a batch, none when the first batch held everything.
func (c *Cursor) All(ctx context.Context, results any) error {
	needed := c.c.ID() != 0 && c.c.Err() == nil
	it := c.t.newIteration(iterCursor, c.template, c.link)
	it.single = true
	defer it.finishOnPanic(ctx, "getMore")
	err := c.c.All(withState(ctx, it), results)
	it.finish(ctx, err, needed, "getMore")
	return err
}

// RemainingBatchLength is mongo.Cursor.RemainingBatchLength.
func (c *Cursor) RemainingBatchLength() int { return c.c.RemainingBatchLength() }

// SetBatchSize is mongo.Cursor.SetBatchSize.
func (c *Cursor) SetBatchSize(batchSize int32) { c.c.SetBatchSize(batchSize) }

// SetMaxAwaitTime is mongo.Cursor.SetMaxAwaitTime.
func (c *Cursor) SetMaxAwaitTime(dur time.Duration) { c.c.SetMaxAwaitTime(dur) }

// SetComment is mongo.Cursor.SetComment.
func (c *Cursor) SetComment(comment any) { c.c.SetComment(comment) }

// ChangeStream wraps *mongo.ChangeStream. Each getMore is one span, as for a
// Cursor (an idle stream: about one per await period); a resume after a failed
// getMore ends that getMore span with its error and starts a new aggregate
// span, which later getMore spans link to (design MG-D2, MG-D3).
type ChangeStream struct {
	// Current is the event the last Next or TryNext returned (the driver's
	// ChangeStream.Current).
	Current bson.Raw

	cs       *mongo.ChangeStream
	t        *telemetry
	template opSpec
	link     *linkTarget
}

// Unwrap returns the driver change stream. Its calls are not instrumented.
func (cs *ChangeStream) Unwrap() *mongo.ChangeStream { return cs.cs }

// ID is the stream's cursor id.
func (cs *ChangeStream) ID() int64 { return cs.cs.ID() }

// RemainingBatchLength is mongo.ChangeStream.RemainingBatchLength.
func (cs *ChangeStream) RemainingBatchLength() int { return cs.cs.RemainingBatchLength() }

// SetBatchSize is mongo.ChangeStream.SetBatchSize.
func (cs *ChangeStream) SetBatchSize(size int32) { cs.cs.SetBatchSize(size) }

// Decode is mongo.ChangeStream.Decode.
func (cs *ChangeStream) Decode(val any) error { return cs.cs.Decode(val) }

// Err is mongo.ChangeStream.Err.
func (cs *ChangeStream) Err() error { return cs.cs.Err() }

// Close is mongo.ChangeStream.Close (killCursors: no span).
func (cs *ChangeStream) Close(ctx context.Context) error { return cs.cs.Close(ctx) }

// ResumeToken is mongo.ChangeStream.ResumeToken.
func (cs *ChangeStream) ResumeToken() bson.Raw { return cs.cs.ResumeToken() }

// Next is mongo.ChangeStream.Next with a span per command it sends.
func (cs *ChangeStream) Next(ctx context.Context) bool { return cs.iterate(ctx, cs.cs.Next) }

// TryNext is mongo.ChangeStream.TryNext with a span per command it sends.
func (cs *ChangeStream) TryNext(ctx context.Context) bool { return cs.iterate(ctx, cs.cs.TryNext) }

func (cs *ChangeStream) iterate(ctx context.Context, step func(context.Context) bool) bool {
	needed := cs.cs.RemainingBatchLength() == 0 && cs.cs.ID() != 0 && cs.cs.Err() == nil
	it := cs.t.newIteration(iterStream, cs.template, cs.link)
	defer it.finishOnPanic(ctx, "getMore")
	ok := step(withState(ctx, it))
	var err error
	if !ok && needed {
		err = cs.cs.Err()
	}
	it.finish(ctx, err, needed, "getMore")
	cs.Current = cs.cs.Current
	return ok
}
