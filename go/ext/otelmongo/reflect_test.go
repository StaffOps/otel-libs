package otelmongo

import (
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"sort"
	"strings"
	"testing"

	"go.mongodb.org/mongo-driver/v2/mongo"
)

// The completeness test of design MG-D3 (owner Q15): each wrapper has exactly
// the exported methods of its driver type, plus Unwrap. It fails when a driver
// bump adds or removes a method, naming it, so an uninstrumented method cannot
// appear silently. It also checks the returned types: no wrapper method returns
// a driver type that sends commands, except Unwrap and Database.GridFSBucket
// (GridFS is a recorded gap).
func TestWrapperMethodSetsMatchTheDriver(t *testing.T) {
	pairs := []struct {
		driver, wrapper reflect.Type
	}{
		{reflect.TypeOf(&mongo.Client{}), reflect.TypeOf(&Client{})},
		{reflect.TypeOf(&mongo.Database{}), reflect.TypeOf(&Database{})},
		{reflect.TypeOf(&mongo.Collection{}), reflect.TypeOf(&Collection{})},
		{reflect.TypeOf(mongo.IndexView{}), reflect.TypeOf(IndexView{})},
		{reflect.TypeOf(mongo.SearchIndexView{}), reflect.TypeOf(SearchIndexView{})},
		{reflect.TypeOf(&mongo.Cursor{}), reflect.TypeOf(&Cursor{})},
		{reflect.TypeOf(&mongo.ChangeStream{}), reflect.TypeOf(&ChangeStream{})},
		{reflect.TypeOf(&mongo.Session{}), reflect.TypeOf(&Session{})},
	}
	// Counted at v2.10.1 / v2.10.2 (design MG-D3): 12, 14, 25, 7, 5, 11, 9, 13.
	wantCounts := []int{12, 14, 25, 7, 5, 11, 9, 13}
	for i, p := range pairs {
		d, w := methods(p.driver), methods(p.wrapper)
		delete(w, "Unwrap")
		for name := range d {
			if _, ok := w[name]; !ok {
				t.Errorf("%s.%s has no wrapper method: add it to %s (instrumented if it sends commands)", p.driver, name, p.wrapper)
			}
		}
		for name := range w {
			if _, ok := d[name]; !ok {
				t.Errorf("%s.%s wraps no driver method (removed upstream?)", p.wrapper, name)
			}
		}
		if len(d) != wantCounts[i] {
			t.Logf("%s has %d exported methods (counted %d at v2.10.x)", p.driver, len(d), wantCounts[i])
		}
	}

	commandTypes := map[reflect.Type]bool{}
	for _, v := range []any{&mongo.Client{}, &mongo.Database{}, &mongo.Collection{}, &mongo.Cursor{}, &mongo.ChangeStream{},
		&mongo.Session{}, &mongo.GridFSBucket{}, &mongo.ClientEncryption{}, mongo.IndexView{}, mongo.SearchIndexView{}} {
		typ := reflect.TypeOf(v)
		commandTypes[typ] = true
		if typ.Kind() == reflect.Pointer {
			commandTypes[typ.Elem()] = true
		} else {
			commandTypes[reflect.PointerTo(typ)] = true
		}
	}
	allowed := map[string]bool{"Database.GridFSBucket": true}
	for _, p := range pairs {
		for name, m := range methods(p.wrapper) {
			if name == "Unwrap" {
				continue
			}
			owner := strings.TrimPrefix(p.wrapper.String(), "*otelmongo.")
			owner = strings.TrimPrefix(owner, "otelmongo.")
			for j := 0; j < m.Type.NumOut(); j++ {
				if out := m.Type.Out(j); commandTypes[out] && !allowed[owner+"."+name] {
					t.Errorf("%s.%s returns the driver type %s: return the wrapper", owner, name, out)
				}
			}
		}
	}
}

func methods(t reflect.Type) map[string]reflect.Method {
	out := map[string]reflect.Method{}
	for i := 0; i < t.NumMethod(); i++ {
		m := t.Method(i)
		if m.IsExported() {
			out[m.Name] = m
		}
	}
	return out
}

// TestMethodNames checks the helper on a wrapper type.
func TestMethodNames(t *testing.T) {
	names := make([]string, 0)
	for n := range methods(reflect.TypeOf(&Cursor{})) {
		names = append(names, n)
	}
	sort.Strings(names)
	if len(names) == 0 || names[0] != "All" {
		t.Errorf("Cursor methods = %v", names)
	}
}

// Version is the core version this module requires (the release raises both
// with the tags), as in the other ext modules.
func TestVersionMatchesCoreRequirement(t *testing.T) {
	if !regexp.MustCompile(`^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$`).MatchString(Version) {
		t.Fatalf("Version %q is not a semantic version without a v", Version)
	}
	data, err := os.ReadFile(filepath.Clean("go.mod"))
	if err != nil {
		t.Fatal(err)
	}
	m := regexp.MustCompile(`(?m)^\s*github\.com/staffops/otel-libs/go v(\S+)`).FindSubmatch(data)
	if m == nil {
		t.Fatal("go.mod requires no core")
	}
	if string(m[1]) != Version {
		t.Errorf("Version = %q, go.mod requires core v%s", Version, m[1])
	}
	if !strings.Contains(string(data), "go.mongodb.org/mongo-driver/v2 v2.") {
		t.Error("go.mod does not require the v2 driver")
	}
}

// MG1: the core module requires no MongoDB driver; only this opt-in module
// does, and spans appear only through its wrappers (Connect).
func TestCoreDoesNotRequireTheDriver(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "go.mod"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(data), "mongo-driver") || strings.Contains(string(data), "go.mongodb.org") {
		t.Error("the core go.mod requires a MongoDB module")
	}
}
