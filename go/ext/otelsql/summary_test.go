package otelsql

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"github.com/XSAM/otelsql"
	"go.opentelemetry.io/otel/attribute"
)

// summaryVectors is parity/sql-query-summary.json (design D16, A57): the
// shared vectors every language's tests read.
type summaryVectors struct {
	Summaries []struct {
		ID      string   `json:"id"`
		System  string   `json:"system"`
		Query   string   `json:"query"`
		Repeat  [][2]any `json:"repeat"`
		Summary *string  `json:"summary"`
	} `json:"summaries"`
	Names []struct {
		ID         string            `json:"id"`
		Attributes map[string]string `json:"attributes"`
		Name       string            `json:"name"`
	} `json:"names"`
}

func loadSummaryVectors(t *testing.T) summaryVectors {
	t.Helper()
	path := filepath.Join("..", "..", "..", "parity", "sql-query-summary.json")
	if cases := os.Getenv("PARITY_CASES"); cases != "" {
		path = filepath.Join(filepath.Dir(cases), "sql-query-summary.json")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("shared vectors: %v", err)
	}
	var v summaryVectors
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatalf("shared vectors: %v", err)
	}
	if len(v.Summaries) == 0 || len(v.Names) == 0 {
		t.Fatal("shared vectors: empty")
	}
	return v
}

func TestQuerySummarySharedVectors(t *testing.T) {
	v := loadSummaryVectors(t)
	for _, c := range v.Summaries {
		t.Run(c.ID, func(t *testing.T) {
			want := ""
			if c.Summary != nil {
				want = *c.Summary
			}
			query := c.Query
			if c.Repeat != nil {
				var b strings.Builder
				for _, r := range c.Repeat {
					b.WriteString(strings.Repeat(r[0].(string), int(r[1].(float64))))
				}
				query = b.String()
			}
			if got := querySummary(query, c.System); got != want {
				t.Errorf("querySummary(%.80q, %s) = %q, want %q", query, c.System, got, want)
			}
		})
	}
}

func TestQuerySpanNameSharedVectors(t *testing.T) {
	v := loadSummaryVectors(t)
	for _, c := range v.Names {
		t.Run(c.ID, func(t *testing.T) {
			if got := querySpanName(c.Attributes); got != c.Name {
				t.Errorf("querySpanName(%v) = %q, want %q", c.Attributes, got, c.Name)
			}
		})
	}
}

// TestQuerySummaryInvalidUTF8 covers what only Go can be given: bytes that
// are not UTF-8 (the language-neutral edges are shared vectors).
func TestQuerySummaryInvalidUTF8(t *testing.T) {
	if got := querySummary("SELECT * FROM t\xc2", "postgresql"); got != "SELECT t\uFFFD" {
		t.Errorf("got %q", got)
	}
}

func TestSummaryCache(t *testing.T) {
	c := newSummaryCache(2)
	if got := c.get("SELECT * FROM a", "postgresql"); got != "SELECT a" {
		t.Fatal(got)
	}
	_ = c.get("SELECT * FROM b", "postgresql")
	_ = c.get("SELECT * FROM a", "postgresql") // hit: a becomes the most recent
	_ = c.get("SELECT * FROM c", "postgresql") // evicts b
	if c.order.Len() != 2 {
		t.Fatalf("len = %d", c.order.Len())
	}
	if _, ok := c.items[cacheKey{"postgresql", "SELECT * FROM b"}]; ok {
		t.Error("b not evicted")
	}
	if _, ok := c.items[cacheKey{"mysql", "SELECT * FROM a"}]; ok {
		t.Error("the system is part of the key")
	}
	long := "SELECT * FROM t " + strings.Repeat(" ", cacheMaxBytes)
	if got := c.get(long, "postgresql"); got != "SELECT t" || c.order.Len() != 2 {
		t.Errorf("a long text stays out of the LRU: %q, len %d", got, c.order.Len())
	}
	// The one-entry slot: the same long text again is served from it (a
	// recording span asks twice), keyed by system and the whole text.
	if c.large.key != (cacheKey{"postgresql", long}) || c.large.summary != "SELECT t" {
		t.Errorf("large slot = %+v", c.large.key.system)
	}
	c.large.summary = "from-slot"
	if got := c.get(long, "postgresql"); got != "from-slot" {
		t.Errorf("slot not used: %q", got)
	}
	if got := c.get(long, "mysql"); got != "SELECT t" || c.large.key.system != "mysql" {
		t.Errorf("another system replaces the slot: %q", got)
	}
	other := long + "JOIN u"
	if got := c.get(other, "mysql"); got != "SELECT t u" {
		t.Errorf("another long text: %q", got)
	}
}

func TestSummaryCacheConcurrent(t *testing.T) {
	c := newSummaryCache(8)
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			for j := 0; j < 200; j++ {
				q := "SELECT * FROM t" + string(rune('a'+(i+j)%12))
				if got := c.get(q, "postgresql"); got != q[:7]+q[14:] {
					t.Errorf("%q -> %q", q, got)
					return
				}
			}
		}(i)
	}
	wg.Wait()
}

func TestQuerySpanNamesFormatterAndGetter(t *testing.T) {
	q := querySpanNames{system: "postgresql", fallback: "demo_go"}
	ctx := context.Background()
	for _, m := range []otelsql.Method{otelsql.MethodConnExec, otelsql.MethodConnQuery, otelsql.MethodStmtExec, otelsql.MethodStmtQuery} {
		if got := q.spanName(ctx, m, "SELECT * FROM orders"); got != "SELECT orders" {
			t.Errorf("%s name = %q", m, got)
		}
		if got := q.spanName(ctx, m, "ok"); got != "demo_go" {
			t.Errorf("%s fallback name = %q", m, got)
		}
		if got := q.attributes(ctx, m, "SELECT * FROM orders", nil); len(got) != 1 || got[0] != attribute.String("db.query.summary", "SELECT orders") {
			t.Errorf("%s attributes = %v", m, got)
		}
		if got := q.attributes(ctx, m, "ok", nil); got != nil {
			t.Errorf("%s attributes without a summary = %v", m, got)
		}
	}
	for _, m := range []otelsql.Method{otelsql.MethodConnPrepare, otelsql.MethodRows, otelsql.MethodConnectorConnect, otelsql.MethodTxCommit} {
		if got := q.spanName(ctx, m, "SELECT * FROM orders"); got != string(m) {
			t.Errorf("%s name = %q, want XSAM's", m, got)
		}
		if got := q.attributes(ctx, m, "SELECT * FROM orders", nil); got != nil {
			t.Errorf("%s attributes = %v", m, got)
		}
	}
}

// TestOpenNamesQuerySpansBySummary runs real statements (SQLite): the query
// spans carry db.query.summary and are named by it; the rows span keeps its
// XSAM name; a text without a summary (VALUES) is named db.system.name
// (SQLite: its db.namespace is never a name target).
func TestOpenNamesQuerySpansBySummary(t *testing.T) {
	exp, _ := installProviders(t)
	db, closeDB, err := Open("sqlite", ":memory:", WithDBNamespace("main"))
	if err != nil {
		t.Fatal(err)
	}
	defer closeDB()
	ctx := context.Background()
	if _, err := db.ExecContext(ctx, "CREATE TABLE orders (id INTEGER)"); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, "INSERT INTO orders (id) VALUES (?)", 1); err != nil {
		t.Fatal(err)
	}
	var n int
	if err := db.QueryRowContext(ctx, "SELECT count(*) FROM orders o").Scan(&n); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, "VACUUM"); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, "VALUES (1)"); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, "PRAGMA user_version = 1"); err != nil {
		t.Fatal(err)
	}
	got := map[string]string{}
	var names []string
	for _, s := range exp.GetSpans() {
		names = append(names, s.Name)
		set := attribute.NewSet(s.Attributes...)
		if v, ok := set.Value("db.query.summary"); ok {
			got[s.Name] = v.AsString()
		}
	}
	for _, want := range []string{"CREATE TABLE orders", "INSERT orders", "SELECT orders", "VACUUM", "PRAGMA"} {
		if got[want] != want {
			t.Errorf("span %q: db.query.summary = %q (spans %v)", want, got[want], names)
		}
	}
	joined := "," + strings.Join(names, ",") + ","
	if !strings.Contains(joined, ",sqlite,") {
		t.Errorf("no span named sqlite for VALUES (spans %v)", names)
	}
	if strings.Contains(joined, ",sql.conn.exec,") || strings.Contains(joined, ",sql.conn.query,") {
		t.Errorf("a query span kept its XSAM name (spans %v)", names)
	}
	if !strings.Contains(joined, ",sql.rows,") {
		t.Errorf("sql.rows renamed (spans %v)", names)
	}
}
