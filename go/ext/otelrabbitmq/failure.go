package otelrabbitmq

import (
	"context"
	"errors"
	"fmt"

	amqp "github.com/rabbitmq/amqp091-go"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

// outcome of a send or a process call (design MQ-D11 item 1).
type outcome int

const (
	outcomeSuccess outcome = iota
	outcomeCancelled
	outcomeFailure
)

// classify applies the contract rule D15: no error is a success; an error
// whose every leaf is context.Canceled is the caller's cancellation (Unset,
// no error.type, no record); anything else, a timeout included, is a failure.
func classify(err error) outcome {
	switch {
	case err == nil:
		return outcomeSuccess
	case isCancellation(err):
		return outcomeCancelled
	}
	return outcomeFailure
}

// maxErrorWalk bounds every walk of an error tree (the core's A29 budget).
const maxErrorWalk = 256

// isCancellation reports whether every leaf of err's Unwrap tree is
// context.Canceled: the core's D15 rule through internal/exclog (which also
// takes a gRPC Canceled status leaf), else this package's own walk.
func isCancellation(err error) bool {
	if exclog.IsCancellation != nil {
		return exclog.IsCancellation(err)
	}
	leaves, budget := 0, maxErrorWalk
	ok := walkLeaves(err, &budget, func(leaf error) bool {
		leaves++
		return leaf == context.Canceled //nolint:errorlint // a leaf, compared as the core does
	})
	return ok && leaves > 0
}

func walkLeaves(err error, budget *int, leaf func(error) bool) bool {
	*budget--
	if *budget < 0 {
		return false
	}
	switch x := err.(type) { //nolint:errorlint // walking the tree by hand
	case interface{ Unwrap() []error }:
		children := x.Unwrap()
		if len(children) == 0 {
			return leaf(err)
		}
		for _, c := range children {
			if c == nil {
				continue
			}
			if !walkLeaves(c, budget, leaf) {
				return false
			}
		}
		return true
	case interface{ Unwrap() error }:
		if next := x.Unwrap(); next != nil {
			return walkLeaves(next, budget, leaf)
		}
	}
	return leaf(err)
}

// amqpErrorType is the lower-hyphen AMQP name of e's reply code, "" for a
// code without one.
func amqpErrorType(e *amqp.Error) string {
	if e == nil {
		return ""
	}
	return amqpReplyNames[e.Code]
}

// sendErrorType is error.type of a failed send (design MQ-D11 item 2): the
// AMQP name of a channel or connection exception in err's chain, else the
// D15 default type, else _OTHER.
func sendErrorType(err error) string {
	var ae *amqp.Error
	if errors.As(err, &ae) {
		if name := amqpErrorType(ae); name != "" {
			return name
		}
	}
	return d15Type(err)
}

// d15Type is the contract's D15 type of err (the core's rule through
// internal/exclog: the first ErrorType() string override, else the semconv
// error type), else %T, else _OTHER.
func d15Type(err error) (s string) {
	defer func() {
		if recover() != nil || s == "" {
			s = errorTypeOther
		}
	}()
	if exclog.TypeOf != nil {
		return exclog.TypeOf(err)
	}
	return fmt.Sprintf("%T", err)
}

// panicError carries a recovered panic value that is not an error: its type
// names the failure and its text is the record's body (the core's WithSpan
// rule for panics).
type panicError struct{ value any }

func (p panicError) Error() (s string) {
	defer func() {
		if recover() != nil {
			s = fmt.Sprintf("panic of type %T", p.value)
		}
	}()
	return fmt.Sprint(p.value)
}

func (p panicError) ErrorType() string { return fmt.Sprintf("%T", p.value) }

// panicFailure is the error a recovered panic value is judged as.
func panicFailure(v any) error {
	if err, ok := v.(error); ok {
		return err
	}
	return panicError{value: v}
}
