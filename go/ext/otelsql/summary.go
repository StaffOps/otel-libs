package otelsql

import (
	"container/list"
	"strings"
	"sync"
	"unicode/utf8"
)

// Query summary and span name of SQL query spans (contract design D16,
// amendment of 2026-12-01, task A57, rule QS; semantic conventions v1.43
// database spans). The same rules are implemented in Python (ext/sql),
// Node.js (-sql) and .NET (DbSpanRules); parity/sql-query-summary.json holds
// the shared vectors every language's tests read.

// maxSummary is the semconv limit of a parsed db.query.summary, in characters
// (Unicode code points); truncation never splits an operation or a target.
const maxSummary = 255

// maxQueryChars caps the text the parse reads: its first 65 536 characters
// (Unicode code points). The rest is ignored (rule QS).
const maxQueryChars = 65536

// sqlDialect selects the lexical rules of the query text.
type sqlDialect int

const (
	dialectOther sqlDialect = iota
	dialectPostgreSQL
	dialectMySQL
)

// dialectOf maps a db.system.name value to its lexical rules.
func dialectOf(system string) sqlDialect {
	switch system {
	case "postgresql":
		return dialectPostgreSQL
	case "mysql", "mariadb":
		return dialectMySQL
	}
	return dialectOther
}

type tokenKind int

const (
	tokWord   tokenKind = iota // keyword or unquoted identifier
	tokQuoted                  // quoted identifier, text as written
	tokPunct                   // ( ) , ; . and any other symbol
	tokOther                   // a number or a parameter: never a name
)

type token struct {
	kind tokenKind
	text string
	up   string // ASCII upper case of a word, computed once
}

func isASCIISpace(c byte) bool {
	return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f'
}

// isNBSP reports a U+00A0 (UTF-8 C2 A0) at byte i; C2 is never a
// continuation byte, so a byte-by-byte scan sees it only at a character start.
func isNBSP(text string, i int) bool {
	return text[i] == 0xC2 && i+1 < len(text) && text[i+1] == 0xA0
}

func isLetter(c byte) bool { return ('a' <= c && c <= 'z') || ('A' <= c && c <= 'Z') }

func isDigit(c byte) bool { return '0' <= c && c <= '9' }

// isWordStartAt: an ASCII letter, '_' or any non-ASCII character but U+00A0.
func isWordStartAt(text string, i int) bool {
	c := text[i]
	return (c >= 0x80 && !isNBSP(text, i)) || c == '_' || isLetter(c)
}

func isWordPartAt(text string, i int) bool {
	return isWordStartAt(text, i) || text[i] == '$' || isDigit(text[i])
}

// prevIsWordPart reports whether the character before byte i is a word
// character (decoded, so a U+00A0 or a multi-byte letter is judged whole).
func prevIsWordPart(text string, i int) bool {
	if i == 0 {
		return false
	}
	r, _ := utf8.DecodeLastRuneInString(text[:i])
	return r == '_' || r == '$' || (r < 0x80 && (isLetter(byte(r)) || isDigit(byte(r)))) || (r >= 0x80 && r != 0xA0)
}

// capText strips a leading UTF-8 byte order mark and keeps the first
// maxQueryChars characters.
func capText(text string) string {
	text = strings.TrimPrefix(text, "\uFEFF")
	n := 0
	for i := range text {
		if n == maxQueryChars {
			return text[:i]
		}
		n++
	}
	return text
}

// lexSQL splits text into tokens, dropping comments and literals (strings,
// dollar-quoted strings, MySQL double-quoted strings). An unterminated
// comment, literal or quoted identifier ends the token stream there, and so
// does a '...' string (or a MySQL "..." string) holding a backslash, in every
// dialect: whether the backslash escapes the quote depends on server settings
// (PostgreSQL standard_conforming_strings, MySQL NO_BACKSLASH_ESCAPES), so
// nothing after it is read (fail closed).
func lexSQL(text string, d sqlDialect) []token {
	var toks []token
	i, n := 0, len(text)
	for i < n {
		c := text[i]
		var next byte
		if i+1 < n {
			next = text[i+1]
		}
		switch {
		case isASCIISpace(c):
			i++
		case isNBSP(text, i):
			i += 2
		case c == '-' && next == '-' && (d != dialectMySQL || i+2 >= n || isASCIISpace(text[i+2])),
			c == '#' && d == dialectMySQL:
			nl := strings.IndexByte(text[i:], '\n')
			if nl < 0 {
				return toks
			}
			i += nl + 1
		case c == '/' && next == '*':
			end, ok := skipBlockComment(text, i, d == dialectPostgreSQL)
			if !ok {
				return toks
			}
			i = end
		case c == '\'' || (c == '"' && d == dialectMySQL):
			end, ok := skipQuoted(text, i, c, false)
			if !ok || strings.IndexByte(text[i:end], '\\') >= 0 {
				return toks
			}
			i = end
		case c == '"' || c == '`':
			end, ok := skipQuoted(text, i, c, false)
			if !ok {
				return toks
			}
			toks = append(toks, token{kind: tokQuoted, text: text[i:end]})
			i = end
		case c == '[' && d == dialectOther:
			end, ok := skipQuoted(text, i, ']', false)
			if !ok {
				return toks
			}
			toks = append(toks, token{kind: tokQuoted, text: text[i:end]})
			i = end
		case c == '$' && d == dialectPostgreSQL && isDigit(next):
			j := i + 1
			for j < n && isDigit(text[j]) {
				j++
			}
			toks = append(toks, token{kind: tokOther, text: text[i:j]})
			i = j
		case c == '$' && d == dialectPostgreSQL && dollarTag(text, i) > 0:
			tag := text[i : i+dollarTag(text, i)]
			end := strings.Index(text[i+len(tag):], tag)
			if end < 0 {
				return toks
			}
			i += len(tag) + end + len(tag)
		case (c == 'E' || c == 'e') && next == '\'' && d == dialectPostgreSQL && !prevIsWordPart(text, i):
			end, ok := skipQuoted(text, i+1, '\'', true)
			if !ok {
				return toks
			}
			i = end
		case isWordStartAt(text, i):
			j := i + 1
			for j < n && isWordPartAt(text, j) {
				j++
			}
			toks = append(toks, token{tokWord, text[i:j], upper(text[i:j])})
			i = j
		case isDigit(c):
			j := i + 1
			for j < n && (isWordPartAt(text, j) || text[j] == '.') {
				j++
			}
			toks = append(toks, token{kind: tokOther, text: text[i:j]})
			i = j
		default:
			toks = append(toks, token{kind: tokPunct, text: text[i : i+1]})
			i++
		}
	}
	return toks
}

// skipBlockComment returns the index after the comment starting at i
// ("/*"); PostgreSQL comments nest. ok is false when it is unterminated.
func skipBlockComment(text string, i int, nested bool) (int, bool) {
	depth := 0
	for j := i; j+1 < len(text); {
		switch {
		case text[j] == '/' && text[j+1] == '*' && (depth == 0 || nested):
			depth++
			j += 2
		case text[j] == '*' && text[j+1] == '/':
			depth--
			j += 2
			if depth == 0 {
				return j, true
			}
		default:
			j++
		}
	}
	return 0, false
}

// skipQuoted returns the index after the quoted text starting at i, whose
// closing character is closer (a doubled closer is part of the text). With
// backslash, a backslash escapes the next character. ok is false when it is
// unterminated.
func skipQuoted(text string, i int, closer byte, backslash bool) (int, bool) {
	for j := i + 1; j < len(text); j++ {
		switch c := text[j]; {
		case backslash && c == '\\':
			j++
		case c == closer:
			if j+1 < len(text) && text[j+1] == closer {
				j++
				continue
			}
			return j + 1, true
		}
	}
	return 0, false
}

// dollarTag returns the length of the PostgreSQL dollar-quote delimiter
// ($$ or $tag$, the tag an identifier without '$') starting at i, or 0.
func dollarTag(text string, i int) int {
	j := i + 1
	if j < len(text) && text[j] == '$' {
		return 2
	}
	if j >= len(text) || !isWordStartAt(text, j) {
		return 0
	}
	for j < len(text) && (isWordStartAt(text, j) || isDigit(text[j])) {
		j++
	}
	if j < len(text) && text[j] == '$' {
		return j + 1 - i
	}
	return 0
}

// Keyword sets of the summary rules (compared ASCII-case-insensitively).
var (
	ddlOps   = set("CREATE", "ALTER", "DROP", "TRUNCATE")
	routines = set("CALL", "EXEC", "EXECUTE")
	commands = set("BEGIN", "START", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE", "SET", "SHOW",
		"RESET", "USE", "EXPLAIN", "ANALYZE", "VACUUM", "GRANT", "REVOKE", "LOCK", "COPY", "PREPARE",
		"DEALLOCATE", "DECLARE", "FETCH", "CLOSE", "LISTEN", "NOTIFY", "UNLISTEN", "DISCARD", "COMMENT",
		"REFRESH", "CLUSTER", "REINDEX", "CHECKPOINT", "DO", "PRAGMA", "ATTACH", "DETACH")
	dmlOps      = set("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "REPLACE")
	setOps      = set("UNION", "INTERSECT", "EXCEPT", "MINUS")
	setQuants   = set("ALL", "DISTINCT")
	notOpAfter  = set("DO", "KEY", "FOR", "ON", "THEN", "AS", "SELECT", "WHERE", "AND", "OR", "BY")
	notOpBefore = set("FROM", "AS")
	ddlMods     = set("OR", "REPLACE", "TEMP", "TEMPORARY", "UNIQUE", "UNLOGGED", "GLOBAL", "LOCAL")
	ddlSkip     = set("IF", "NOT", "EXISTS", "CONCURRENTLY", "ONLY", "ON")
	principals  = set("USER", "ROLE", "LOGIN", "GROUP")
	insertSkip  = set("INTO", "IGNORE", "LOW_PRIORITY", "DELAYED", "HIGH_PRIORITY", "OR", "REPLACE", "ROLLBACK", "ABORT", "FAIL")
	updateSkip  = set("ONLY", "LOW_PRIORITY", "IGNORE", "OR", "REPLACE", "ROLLBACK", "ABORT", "FAIL")
	deleteSkip  = set("LOW_PRIORITY", "QUICK", "IGNORE", "FROM", "ONLY")
	fromSkip    = set("ONLY", "LATERAL")
	kwAS        = set("AS")
	kwTABLE     = set("TABLE")
	kwINTO      = set("INTO")
	queryStarts = set("SELECT", "WITH")
	cteBodies   = set("INSERT", "UPDATE", "DELETE", "MERGE")
	notAnAlias  = set("WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "OUTER", "NATURAL", "ON",
		"USING", "GROUP", "ORDER", "HAVING", "LIMIT", "OFFSET", "UNION", "INTERSECT", "EXCEPT", "MINUS", "SET",
		"VALUES", "RETURNING", "FOR", "WINDOW", "FETCH", "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "WITH",
		"LATERAL", "TABLESAMPLE", "STRAIGHT_JOIN", "PARTITION", "USE", "FORCE", "IGNORE", "INTO", "WHEN", "THEN",
		"ELSE", "END", "AND", "OR", "NOT", "DO", "CONNECT", "START", "QUALIFY", "PIVOT", "UNPIVOT", "OUTPUT",
		"OPTION", "LOCK", "AS", "FROM", "TABLE")
)

func set(words ...string) map[string]bool {
	m := make(map[string]bool, len(words))
	for _, w := range words {
		m[w] = true
	}
	return m
}

func upper(s string) string {
	b := []byte(s)
	for i, c := range b {
		if 'a' <= c && c <= 'z' {
			b[i] = c - ('a' - 'A')
		}
	}
	return string(b)
}

// summarizer walks the tokens of one query text.
type summarizer struct {
	toks  []token
	pos   int
	parts []string
	size  int  // characters of the parts joined by one space
	full  bool // a part did not fit: the summary is complete
}

func (s *summarizer) peek(off int) (token, bool) {
	if i := s.pos + off; i >= 0 && i < len(s.toks) {
		return s.toks[i], true
	}
	return token{}, false
}

// word reports whether the token at off is an unquoted word in words.
func (s *summarizer) word(off int, words map[string]bool) bool {
	t, ok := s.peek(off)
	return ok && t.kind == tokWord && words[t.up]
}

func (s *summarizer) punct(off int, p string) bool {
	t, ok := s.peek(off)
	return ok && t.kind == tokPunct && t.text == p
}

func (s *summarizer) skipWords(words map[string]bool) {
	for s.word(0, words) {
		s.pos++
	}
}

// name reads a possibly qualified name (ident(.ident)*) at the cursor and
// returns it joined by "."; "" (cursor unchanged) when none is there or the
// first identifier is an unquoted clause keyword (notAnAlias).
func (s *summarizer) name() string {
	t, ok := s.peek(0)
	if !ok || (t.kind != tokWord && t.kind != tokQuoted) || (t.kind == tokWord && notAnAlias[t.up]) {
		return "" // a clause keyword is never a name (an unquoted reserved word)
	}
	parts := []string{t.text}
	s.pos++
	for s.punct(0, ".") {
		n, ok := s.peek(1)
		if !ok || (n.kind != tokWord && n.kind != tokQuoted) {
			break
		}
		parts = append(parts, n.text)
		s.pos += 2
	}
	return strings.Join(parts, ".")
}

// tableName reads a FROM / JOIN / USING target: a name not followed by "("
// (a table function such as generate_series(1, 10) is no target).
func (s *summarizer) tableName() string {
	name := s.name()
	if name != "" && s.punct(0, "(") {
		return "" // the cursor stays at "(": its arguments are an expression level
	}
	return name
}

// parenthesizedName reads a name, or "(name)" (UPDATE (orders) SET ...).
func (s *summarizer) parenthesizedName() string {
	if !s.punct(0, "(") {
		return s.name()
	}
	start := s.pos
	s.pos++
	if n := s.name(); n != "" && s.punct(0, ")") {
		s.pos++
		return n
	}
	s.pos = start
	return ""
}

// skipAlias skips "[AS] alias" after a table name.
func (s *summarizer) skipAlias() {
	if s.word(0, kwAS) {
		s.pos++
		if t, ok := s.peek(0); ok && (t.kind == tokWord || t.kind == tokQuoted) {
			s.pos++
		}
		return
	}
	if t, ok := s.peek(0); ok && (t.kind == tokQuoted || (t.kind == tokWord && !notAnAlias[t.up])) {
		s.pos++
	}
}

func (s *summarizer) skipStatement() {
	for s.pos < len(s.toks) && !s.punct(0, ";") {
		s.pos++
	}
}

// emit adds a part while the summary stays within maxSummary characters; the
// first part that does not fit completes the summary.
func (s *summarizer) emit(part string) {
	if part == "" || s.full {
		return
	}
	n := utf8.RuneCountInString(part)
	if len(s.parts) > 0 {
		n++
	}
	if s.size+n > maxSummary {
		s.full = true
		return
	}
	s.parts = append(s.parts, part)
	s.size += n
}

// atQueryStart reports whether the word just read (before the cursor) starts
// a query: a statement start, right after "(", or after a set
// operator (UNION, INTERSECT, EXCEPT, MINUS, optionally ALL / DISTINCT).
func (s *summarizer) atQueryStart(stmtStart bool) bool {
	if stmtStart || s.punct(-2, "(") || s.word(-2, setOps) {
		return true
	}
	return s.word(-2, setQuants) && s.word(-3, setOps)
}

// isOperation decides whether the DML word just read (the cursor is after
// it) is an operation, or a function or identifier spelled like one.
func (s *summarizer) isOperation(kw string, d sqlDialect, stmtStart bool) bool {
	if s.atQueryStart(stmtStart) {
		return true
	}
	if (kw == "REPLACE" || (kw == "INSERT" && d == dialectMySQL)) && s.punct(0, "(") {
		return false // the REPLACE(...) / MySQL INSERT(...) string functions
	}
	if prev, ok := s.peek(-2); ok {
		if prev.kind == tokWord && notOpAfter[prev.up] {
			return false // ON CONFLICT DO UPDATE, FOR UPDATE, THEN UPDATE, AS insert, WHERE replace ...
		}
		if prev.kind == tokPunct && prev.text != ")" {
			return false // o.update, a, merge, x = update ...
		}
	}
	if next, ok := s.peek(0); ok {
		if next.kind == tokPunct && (next.text == "," || next.text == ")" || next.text == "=" || next.text == ";") {
			return false
		}
		if next.kind == tokWord && notOpBefore[next.up] {
			return false
		}
	}
	return true
}

// querySummary is the helper's db.query.summary of a SQL query text: its
// operations and targets in order, as written, joined by one space and cut
// at 255 characters on a part boundary; "" when it finds none. system is the
// db.system.name value (it selects the lexical rules). Only the first
// 65 536 characters are read.
func querySummary(text, system string) string {
	d := dialectOf(system)
	s := &summarizer{toks: lexSQL(capText(text), d)}
	// One entry per open parenthesis: true when it opens a query.
	var parens []bool
	atQuery := func() bool { return len(parens) == 0 || parens[len(parens)-1] }
	start := true
	for s.pos < len(s.toks) && !s.full {
		t := s.toks[s.pos]
		if t.kind == tokPunct {
			switch t.text {
			case ";":
				start = true
				parens = parens[:0]
			case "(":
				parens = append(parens, s.word(1, queryStarts) || (s.word(1, cteBodies) && s.word(-1, kwAS)))
			case ")":
				if len(parens) > 0 {
					parens = parens[:len(parens)-1]
				}
			}
			if t.text != ";" {
				start = false
			}
			s.pos++
			continue
		}
		if t.kind != tokWord {
			start = false
			s.pos++
			continue
		}
		kw := t.up
		stmtStart := start
		if start {
			start = false
			switch {
			case ddlOps[kw]:
				s.ddl()
				s.skipStatement()
				continue
			case routines[kw] || kw == "TABLE":
				s.pos++
				s.emit(t.text)
				s.emit(s.name())
				s.skipStatement()
				continue
			case commands[kw]:
				s.emit(t.text)
				s.skipStatement()
				continue
			case kw == "WITH" || dmlOps[kw]:
			default:
				s.skipStatement()
				continue
			}
		}
		s.pos++
		if !atQuery() {
			continue
		}
		switch {
		case dmlOps[kw]:
			if !s.isOperation(kw, d, stmtStart) {
				continue
			}
			s.emit(t.text)
			switch kw {
			case "INSERT", "REPLACE":
				s.skipWords(insertSkip)
				s.emit(s.name())
			case "UPDATE":
				s.skipWords(updateSkip)
				s.emit(s.parenthesizedName())
			case "DELETE":
				s.skipWords(deleteSkip)
				s.emit(s.name())
			case "MERGE":
				s.skipWords(kwINTO)
				s.emit(s.name())
			}
		case kw == "FROM":
			for {
				s.skipWords(fromSkip)
				target := s.tableName()
				if target == "" {
					break
				}
				s.emit(target)
				s.skipAlias()
				if !s.punct(0, ",") {
					break
				}
				s.pos++
			}
		case kw == "JOIN" || kw == "USING":
			s.skipWords(fromSkip)
			if target := s.tableName(); target != "" {
				s.emit(target)
				s.skipAlias()
			}
		}
	}
	return strings.ToValidUTF8(strings.Join(s.parts, " "), "\uFFFD")
}

// ddl reads "CREATE|ALTER|DROP|TRUNCATE [modifiers] type [IF [NOT] EXISTS] name"
// at the cursor: one operation part ("CREATE TABLE", "TRUNCATE") and the
// target. TRUNCATE takes TABLE as its type only when written.
func (s *summarizer) ddl() {
	op, kw := s.toks[s.pos].text, s.toks[s.pos].up
	typ := ""
	s.pos++
	if kw == "TRUNCATE" {
		if s.word(0, kwTABLE) {
			op += " " + s.toks[s.pos].text
			s.pos++
		}
	} else {
		s.skipWords(ddlMods)
		if t, ok := s.peek(0); ok && t.kind == tokWord {
			op += " " + t.text
			typ = t.up
			s.pos++
			if t.up == "MATERIALIZED" {
				if n, ok := s.peek(0); ok && n.kind == tokWord {
					op += " " + n.text
					s.pos++
				}
			}
		}
	}
	s.emit(op)
	s.skipWords(ddlSkip)
	if principals[typ] {
		return // CREATE USER alice: a principal's name can be personal data, never a target
	}
	s.emit(s.name())
}

// querySpanName is the semconv span name of a SQL query span without a
// summary: the target (db.collection.name, db.stored_procedure.name,
// db.namespace unless the system is sqlite, then server.address with
// ":server.port" when known), else db.system.name. The helper never derives
// db.operation.name from the text (semconv: SHOULD NOT for systems with
// multi-operation queries), so the {db.operation.name} {target} form is not
// used. attrs holds the span's attribute values as strings ("" = absent).
func querySpanName(attrs map[string]string) string {
	for _, key := range []string{"db.collection.name", "db.stored_procedure.name"} {
		if v := attrs[key]; v != "" {
			return v
		}
	}
	if v := attrs["db.namespace"]; v != "" && attrs["db.system.name"] != "sqlite" {
		return v
	}
	if v := attrs["server.address"]; v != "" {
		if p := attrs["server.port"]; p != "" {
			return v + ":" + p
		}
		return v
	}
	return attrs["db.system.name"]
}

// summaryCache memoizes querySummary for the texts a pool runs again and
// again: the XSAM span name formatter (called for every query span, sampled
// or not) and the attributes getter (recording spans) share it. Bounded:
// 512 entries, texts up to 4 096 bytes; least recently used out first. A
// longer text is held in one slot (the last one), so a recording span parses
// it once. The texts stay in process memory and are never exported.
type summaryCache struct {
	mu       sync.Mutex
	capacity int
	order    *list.List // front = most recent; values are cacheEntry
	items    map[cacheKey]*list.Element
	large    cacheEntry // the last text over cacheMaxBytes: the formatter and the getter read it in turn
}

type cacheKey struct{ system, query string }

type cacheEntry struct {
	key     cacheKey
	summary string
}

const (
	cacheEntries  = 512
	cacheMaxBytes = 4096
)

var summaries = newSummaryCache(cacheEntries)

func newSummaryCache(capacity int) *summaryCache {
	return &summaryCache{capacity: capacity, order: list.New(), items: make(map[cacheKey]*list.Element, capacity)}
}

// get returns querySummary(query, system), from the cache when it is there.
func (c *summaryCache) get(query, system string) string {
	key := cacheKey{system, query}
	if len(query) > cacheMaxBytes {
		c.mu.Lock()
		if c.large.key == key {
			v := c.large.summary
			c.mu.Unlock()
			return v
		}
		c.mu.Unlock()
		v := querySummary(query, system)
		c.mu.Lock()
		c.large = cacheEntry{key, v}
		c.mu.Unlock()
		return v
	}
	c.mu.Lock()
	if e, ok := c.items[key]; ok {
		c.order.MoveToFront(e)
		v := e.Value.(cacheEntry).summary
		c.mu.Unlock()
		return v
	}
	c.mu.Unlock()
	v := querySummary(query, system)
	c.mu.Lock()
	defer c.mu.Unlock()
	if _, ok := c.items[key]; !ok {
		c.items[key] = c.order.PushFront(cacheEntry{key, v})
		if c.order.Len() > c.capacity {
			last := c.order.Back()
			c.order.Remove(last)
			delete(c.items, last.Value.(cacheEntry).key)
		}
	}
	return v
}
