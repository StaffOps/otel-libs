package otelredis

import (
	"context"
	"errors"
	"path/filepath"
	"runtime"
	"strings"
	"sync"

	"github.com/redis/go-redis/v9"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

// recordOptions is what every record of this module has (ADR-014, task A52).
var recordOptions = []exclog.Option{
	exclog.WithRecordAttributes(dbSystemName),
	exclog.WithErrorAttributes(func(err error) []attribute.KeyValue { return errorAttributes(err.Error()) }),
	exclog.WithMessage(recordText),
}

// owner is one client given to Instrument. Its pointer is part of the
// context keys below: a call of another client made in the context of this
// one's (a hook of the application) has its own state.
type owner struct {
	cluster bool // its spans are attempts of its calls: a cluster or ring client
}

// recordingProvider is ADR-014 for redisotel's spans: a type-only exception
// event and one correlated ERROR record per failed call. The spans of a cluster
// or ring client are attempts: clusterHook writes the record of the call.
func recordingProvider(tp trace.TracerProvider, client *owner) trace.TracerProvider {
	return exclog.TracerProvider(tp, append(recordOptions[:len(recordOptions):len(recordOptions)],
		exclog.WithRecordFilter(func(ctx context.Context, err error) bool {
			if c := client.callOf(ctx); c != nil && c.quiet {
				return false
			}
			if c := client.clusterCallOf(ctx); c != nil {
				c.failed(ctx, err)
				return false
			}
			// ClusterClient.Watch has no hook: it follows these replies itself.
			return !client.cluster || !isRedirect(err)
		}))...)
}

func isRedirect(err error) bool {
	code := replyCode(errorText(err))
	return code == "MOVED" || code == "ASK"
}

// errorAttributes are the attributes of a failure, on its span and its record:
// a known reply code as db.response.status_code and error.type, else _OTHER.
func errorAttributes(text string) []attribute.KeyValue {
	if code := replyCode(text); code != "" {
		return []attribute.KeyValue{attribute.String("db.response.status_code", code), attribute.String("error.type", code)}
	}
	return []attribute.KeyValue{attribute.String("error.type", "_OTHER")}
}

// errorText is err.Error(), "" when it panics.
func errorText(err error) (text string) {
	defer func() { _ = recover() }()
	return err.Error()
}

// callKey is the private context key of a span's *call.
type callKey struct{ client *owner }

func (o *owner) callOf(ctx context.Context) *call {
	c, _ := ctx.Value(callKey{o}).(*call)
	return c
}

// call is what callHook tells the span of the command or pipeline it runs in.
// The hook returns before redisotel reads quiet and hidden, so they need no lock;
// mu guards deferred, which the command's connection spans append to.
type call struct {
	quiet  bool  // go-redis's own work: no record
	hidden error // the failure go-redis did not return to redisotel's hook

	command  bool // a command of the application: it holds and settles its connection spans (SV12)
	mu       sync.Mutex
	deferred []*deferredSpan // the command's connection spans until it ends (deferred.go)
}

// handshake are the commands go-redis sends when it opens a connection.
var handshake = map[string]bool{"hello": true, "auth": true, "client": true, "select": true, "readonly": true}

// topology are the calls a cluster client makes to learn the cluster.
var topology = map[string]bool{"cluster slots": true, "cluster shards": true, "command": true}

// isOwnWork reports whether redisotel's span name is something go-redis does on
// its own: a dial (up to five per attempt of a command, in a context that is
// not the caller's), the handshake of a connection, which runs inside the
// command that needed it, or a cluster client's look at its topology outside a
// call. If it is fatal, that command fails with the same error and writes the
// record.
func (o *owner) isOwnWork(ctx context.Context, name string) bool {
	if name == "redis.dial" || o.cluster && o.clusterCallOf(ctx) == nil && topology[name] {
		return true
	}
	if o.callOf(ctx) == nil { // not inside a command
		return false
	}
	commands := strings.Fields(strings.TrimPrefix(name, "redis.pipeline "))
	for _, c := range commands {
		if !handshake[c] {
			return false
		}
	}
	return len(commands) > 0
}

// isOptional reports whether cmd is one go-redis sends to every new connection
// and whose failure it ignores: an older server does not know them. They also
// run outside a command (a Pub/Sub connection).
func isOptional(cmd redis.Cmder) bool {
	args := cmd.Args()
	if len(args) < 2 || cmd.Name() != "client" {
		return false
	}
	sub, _ := args[1].(string)
	sub = asciiLower(sub)
	return sub == "setinfo" || sub == "maint_notifications"
}

// firstFailure is the first error of cmds that is not redis.Nil.
func firstFailure(cmds []redis.Cmder) error {
	for _, cmd := range cmds {
		if err := cmd.Err(); err != nil && !errors.Is(err, redis.Nil) {
			return err
		}
	}
	return nil
}

// callHook runs inside redisotel's hook, in the context of its span.
type callHook struct{ client *owner }

// addCallHook hooks client as redisotel does, and a cluster or ring client itself.
func addCallHook(client redis.UniversalClient, o *owner) {
	switch c := client.(type) {
	case *redis.Client:
		c.AddHook(callHook{o})
	case *redis.ClusterClient:
		c.OnNewNode(func(node *redis.Client) { node.AddHook(callHook{o}) })
		c.AddHook(clusterHook{o})
	case *redis.Ring:
		c.OnNewNode(func(node *redis.Client) { node.AddHook(callHook{o}) })
		c.AddHook(clusterHook{o})
	}
}

// isCluster reports whether the spans of client are attempts of its calls.
func isCluster(client redis.UniversalClient) bool {
	_, single := client.(*redis.Client)
	return !single
}

func (callHook) DialHook(next redis.DialHook) redis.DialHook { return next }

func (h callHook) ProcessHook(next redis.ProcessHook) redis.ProcessHook {
	return func(ctx context.Context, cmd redis.Cmder) error {
		if c := h.client.callOf(ctx); c != nil && isOptional(cmd) {
			c.quiet = true
		}
		return next(ctx, cmd)
	}
}

func (h callHook) ProcessPipelineHook(next redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return func(ctx context.Context, cmds []redis.Cmder) error {
		c := h.client.callOf(ctx)
		if c == nil {
			return next(ctx, cmds)
		}
		optional := len(cmds) > 0
		for _, cmd := range cmds {
			optional = optional && isOptional(cmd)
		}
		c.quiet = c.quiet || optional
		err := next(ctx, cmds)
		// A client returns the first error of any kind, so redis.Nil hides a
		// later one; a node of a cluster returns no error of a reply.
		if err == nil || err == redis.Nil { // as redisotel compares
			c.hidden = firstFailure(cmds)
		}
		return err
	}
}

// clusterCallKey is the private context key of a *clusterCall.
type clusterCallKey struct{ client *owner }

func (o *owner) clusterCallOf(ctx context.Context) *clusterCall {
	c, _ := ctx.Value(clusterCallKey{o}).(*clusterCall)
	return c
}

// clusterCall is one call of the application on a cluster or ring client. Its
// attempts may run at the same time (a pipeline over several nodes).
type clusterCall struct {
	mu       sync.Mutex
	attempts []attempt
}

// maxAttempts bounds what a call with many failing attempts keeps: the last ones.
const maxAttempts = 64

type attempt struct {
	ctx context.Context // of its span
	err error
}

func (c *clusterCall) failed(ctx context.Context, err error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if len(c.attempts) == maxAttempts {
		c.attempts = append(c.attempts[:0], c.attempts[1:]...)
	}
	c.attempts = append(c.attempts, attempt{ctx, err})
}

// finish writes the record of the call when it failed: for the error the
// application gets, in the span of the last attempt that had it, else of the
// last failed attempt, else (no node was reached) in the caller's context.
func (c *clusterCall) finish(ctx context.Context, err error) {
	if err == nil || errors.Is(err, redis.Nil) {
		return
	}
	c.mu.Lock()
	in, text := ctx, errorText(err)
	for i := len(c.attempts) - 1; i >= 0; i-- {
		if i == len(c.attempts)-1 || errorText(c.attempts[i].err) == text {
			in = c.attempts[i].ctx
		}
		if errorText(c.attempts[i].err) == text {
			break
		}
	}
	c.mu.Unlock()
	exclog.Record(in, err, recordOptions...)
}

// panicked is deferred: a panic inside the call (a hook or a dialer of the
// application) is a failure with a record, and goes on with its value.
func (c *clusterCall) panicked(ctx context.Context) {
	if r := recover(); r != nil {
		defer panic(r)
		c.finish(ctx, panicFailure(r))
	}
}

// clusterHook runs around a call of a cluster or ring client, redirects and
// retries included.
type clusterHook struct{ client *owner }

func (clusterHook) DialHook(next redis.DialHook) redis.DialHook { return next }

func (h clusterHook) ProcessHook(next redis.ProcessHook) redis.ProcessHook {
	return func(ctx context.Context, cmd redis.Cmder) error {
		c := &clusterCall{}
		defer c.panicked(ctx)
		err := next(context.WithValue(ctx, clusterCallKey{h.client}, c), cmd)
		c.finish(ctx, err)
		return err
	}
}

func (h clusterHook) ProcessPipelineHook(next redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return func(ctx context.Context, cmds []redis.Cmder) error {
		c := &clusterCall{}
		defer c.panicked(ctx)
		err := next(context.WithValue(ctx, clusterCallKey{h.client}, c), cmds)
		failure := err
		if err == nil || errors.Is(err, redis.Nil) {
			failure = firstFailure(cmds)
		}
		c.finish(ctx, failure)
		return err
	}
}

// sourceDir is the directory of this module's files, as the compiler names it.
var sourceDir = func() string {
	_, file, _, _ := runtime.Caller(0)
	return filepath.Dir(file)
}()

func isOwnFile(file string) bool {
	return filepath.Dir(file) == sourceDir && !strings.HasSuffix(file, "_test.go")
}

// isGoRedis reports whether a frame is go-redis's or redisotel's.
func isGoRedis(function string) bool {
	return strings.HasPrefix(function, "github.com/redis/go-redis/")
}

// callerAttributes corrects redisotel's code.* attributes. It takes the first
// frame outside go-redis, which is a hook of this module when go-redis calls
// itself through one (a connection's handshake, a node of a cluster), and reads
// 16 frames, which the hooks can use up. Without an application frame (a
// goroutine of go-redis) the attributes stay.
func callerAttributes(attrs []attribute.KeyValue) []attribute.KeyValue {
	wrong := false
	for _, kv := range attrs {
		if kv.Key == "code.filepath" {
			file := kv.Value.AsString()
			wrong = isOwnFile(file) || strings.Contains(filepath.ToSlash(file), "/redis/go-redis/")
		}
	}
	if !wrong {
		return attrs
	}
	pcs := make([]uintptr, 64)
	frames := runtime.CallersFrames(pcs[:runtime.Callers(2, pcs)])
	var caller runtime.Frame
	for more := true; ; {
		if !more {
			return attrs
		}
		caller, more = frames.Next()
		if strings.HasPrefix(caller.Function, "runtime.") {
			return attrs
		}
		if !isOwnFile(caller.File) && !isGoRedis(caller.Function) {
			break
		}
	}
	out := make([]attribute.KeyValue, len(attrs))
	for i, kv := range attrs {
		switch kv.Key {
		case "code.function":
			kv = kv.Key.String(caller.Function[strings.LastIndexByte(caller.Function, '/')+1:])
		case "code.filepath":
			kv = kv.Key.String(caller.File)
		case "code.lineno":
			kv = kv.Key.Int(caller.Line)
		}
		out[i] = kv
	}
	return out
}
