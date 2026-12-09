package otelhelper

import (
	"errors"
	"fmt"
	randv1 "math/rand"
	randv2 "math/rand/v2"
	"reflect"
	"strings"
	"testing"

	"github.com/staffops/otel-libs/go/internal/exclog"
)

// ── A70: contained helper failures are loud (design D16 amendment 2026-12-09) ──

type a70Error struct{}

func (a70Error) Error() string { return "a70-secret-text" }

func TestWarnContainedOncePerSiteAndType(t *testing.T) {
	logs := captureDiag(t)
	warnContained("a", errors.New("a70-secret-text"), "otelhelper: lost a")
	warnContained("a", errors.New("other text"), "otelhelper: lost a")
	warnContained("a", a70Error{}, "otelhelper: lost a")
	warnContained("b", a70Error{}, "otelhelper: lost b")
	warnContained("a", "a panic value", "otelhelper: lost a")
	out := logs.String()
	if n := strings.Count(out, "lost a"); n != 3 {
		t.Errorf("want three lines for site a (three types), got %d: %q", n, out)
	}
	if n := strings.Count(out, "lost b"); n != 1 {
		t.Errorf("want one line for site b, got %d", n)
	}
	for _, typ := range []string{"error_type=*errors.errorString", "error_type=otelhelper.a70Error", "error_type=string"} {
		if !strings.Contains(out, typ) {
			t.Errorf("missing %s in %q", typ, out)
		}
	}
	if strings.Contains(out, "a70-secret-text") || strings.Contains(out, "a panic value") {
		t.Errorf("only the type may be printed: %q", out)
	}
}

func TestWarnContainedIsBounded(t *testing.T) {
	logs := captureDiag(t)
	for i := 0; i < containedMax+10; i++ {
		// A distinct type per call: arrays of different lengths.
		v := reflect.New(reflect.ArrayOf(i+1, reflect.TypeOf(byte(0)))).Elem().Interface()
		warnContained("bound", v, "otelhelper: lost")
	}
	out := logs.String()
	if n := strings.Count(out, "otelhelper: lost"); n != containedMax {
		t.Errorf("want %d lines, got %d", containedMax, n)
	}
	if n := strings.Count(out, "further failures of the helper's own code are not reported"); n != 1 {
		t.Errorf("want one overflow line, got %d", n)
	}
	n := 0
	deprecationsWarned.Range(func(k, _ any) bool {
		if strings.HasPrefix(k.(string), "contained:") {
			n++
		}
		return true
	})
	if n > containedMax+1 {
		t.Errorf("state must stay bounded: %d keys", n)
	}
}

// The core installs exclog.Contained; a panic in an ext module's callback is
// reported once per site and type.
func TestExclogContainedReachesTheDiagChannel(t *testing.T) {
	logs := captureDiag(t)
	if exclog.Contained == nil {
		t.Fatal("the core must set exclog.Contained")
	}
	exclog.Contained("record-message", "boom")
	exclog.Contained("record-message", "boom again")
	out := logs.String()
	if n := strings.Count(out, "site=record-message"); n != 1 || strings.Contains(out, "boom") {
		t.Errorf("want one line, type only: %q", out)
	}
}

// A failure while recording a handler panic is reported per type (the key
// held only the site before A70).
func TestHTTPPanicRecordingFailureKeyedByType(t *testing.T) {
	logs := captureDiag(t)
	warnContained("http-panic", fmt.Errorf("x"), "otelhelper: the panic of an HTTP handler could not be recorded")
	warnContained("http-panic", a70Error{}, "otelhelper: the panic of an HTTP handler could not be recorded")
	if n := strings.Count(logs.String(), "could not be recorded"); n != 2 {
		t.Errorf("want two lines (two types), got %d", n)
	}
}

// The key holds the package path: math/rand and math/rand/v2 both print
// "*rand.Rand" with %T, and are two types (review LOW 6).
func TestWarnContainedKeysOnThePackagePath(t *testing.T) {
	logs := captureDiag(t)
	warnContained("pkg", &randv1.Rand{}, "otelhelper: lost pkg")
	warnContained("pkg", &randv2.Rand{}, "otelhelper: lost pkg")
	if n := strings.Count(logs.String(), "lost pkg"); n != 2 {
		t.Errorf("want two lines for two types with the same %%T, got %d", n)
	}
	if got := containedKey(&randv2.Rand{}); got != "*math/rand/v2.Rand" {
		t.Errorf("containedKey = %q", got)
	}
	if containedKey(nil) != "nil" || containedKey([]int{}) != "[]int" {
		t.Errorf("unnamed types fall back to the %%T form")
	}
}
