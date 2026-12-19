/**
 * Query summary and span name of SQL query spans (contract design D16,
 * amendment of 2026-12-01, task A57, rule QS; semantic conventions v1.45
 * database spans): a query span is named `{db.query.summary}` — its
 * operations and targets in order, as written, at most 255 characters, never
 * cut inside a part; without a summary, the target, else `db.system.name`.
 * The text is never used for `db.operation.name` or `db.collection.name`
 * (semconv: SHOULD NOT for systems with multi-operation queries). Only the
 * first 65 536 characters of a text are read.
 *
 * The same rules run in Go (`ext/otelsql/summary.go`), Python
 * (`_sql_summary.py`) and .NET (`DbSpanRules`); `parity/sql-query-summary.json`
 * holds the shared vectors every language's tests read.
 */

export const MAX_SUMMARY = 255;
export const MAX_QUERY_CHARS = 65536;

const Dialect = { Other: 0, PostgreSql: 1, MySql: 2 } as const;
type Dialect = (typeof Dialect)[keyof typeof Dialect];
const Kind = { Word: 0, Quoted: 1, Punct: 2, Number: 3 } as const;
type Kind = (typeof Kind)[keyof typeof Kind];

interface Token { readonly kind: Kind; readonly text: string }

function dialectOf(system: unknown): Dialect {
  if (system === 'postgresql') return Dialect.PostgreSql;
  if (system === 'mysql' || system === 'mariadb') return Dialect.MySql;
  return Dialect.Other;
}

const NBSP = '\u00a0';
const isAsciiSpace = (c: string): boolean => c === ' ' || c === '\t' || c === '\n' || c === '\r' || c === '\v' || c === '\f';
const isLetter = (c: string): boolean => (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
const isDigit = (c: string): boolean => c >= '0' && c <= '9';
/** An ASCII letter, `_` or any non-ASCII character but U+00A0. */
const isWordStart = (c: string): boolean => (c.charCodeAt(0) >= 0x80 && c !== NBSP) || c === '_' || isLetter(c);
const isWordPart = (c: string): boolean => isWordStart(c) || c === '$' || isDigit(c);

/** Index after the comment at `i` (`/*`); PostgreSQL comments nest. -1: unterminated. */
function skipBlockComment(text: string, i: number, nested: boolean): number {
  let depth = 0;
  let j = i;
  while (j + 1 < text.length) {
    if (text[j] === '/' && text[j + 1] === '*' && (depth === 0 || nested)) {
      depth += 1;
      j += 2;
    } else if (text[j] === '*' && text[j + 1] === '/') {
      depth -= 1;
      j += 2;
      if (depth === 0) return j;
    } else {
      j += 1;
    }
  }
  return -1;
}

/** Index after the quoted text at `i` (a doubled closer is text). -1: unterminated. */
function skipQuoted(text: string, i: number, closer: string, backslash: boolean): number {
  for (let j = i + 1; j < text.length; j += 1) {
    const c = text[j];
    if (backslash && c === '\\') {
      j += 1;
    } else if (c === closer) {
      if (text[j + 1] === closer) {
        j += 1;
      } else {
        return j + 1;
      }
    }
  }
  return -1;
}

/** Length of the dollar-quote delimiter (`$$`, `$tag$`, the tag an identifier without `$`) at `i`, or 0. */
function dollarTag(text: string, i: number): number {
  let j = i + 1;
  if (text[j] === '$') return 2;
  if (j >= text.length || !isWordStart(text.charAt(j))) return 0;
  while (j < text.length && (isWordStart(text.charAt(j)) || isDigit(text.charAt(j)))) j += 1;
  return text[j] === '$' ? j + 1 - i : 0;
}

/** The text without a leading byte order mark, cut after {@link MAX_QUERY_CHARS} code points. */
function capText(text: string): string {
  const t = text.startsWith('\ufeff') ? text.slice(1) : text;
  if (t.length <= MAX_QUERY_CHARS) return t;
  let n = 0;
  let i = 0;
  while (i < t.length && n < MAX_QUERY_CHARS) {
    const c = t.charCodeAt(i);
    const next = t.charCodeAt(i + 1);
    i += c >= 0xd800 && c <= 0xdbff && next >= 0xdc00 && next <= 0xdfff ? 2 : 1;
    n += 1;
  }
  return t.slice(0, i);
}

/**
 * Tokens of `text`; comments and literals are dropped, an unterminated one
 * ends the stream, and so does a `'...'` string (or a MySQL `"..."` string)
 * holding a backslash, in every dialect: whether it escapes the quote depends
 * on server settings (`standard_conforming_strings`, `NO_BACKSLASH_ESCAPES`),
 * so nothing after it is read (fail closed).
 */
function lex(text: string, d: Dialect): Token[] {
  const toks: Token[] = [];
  let i = 0;
  const n = text.length;
  while (i < n) {
    const c = text.charAt(i);
    const next = text.charAt(i + 1);
    if (isAsciiSpace(c) || c === NBSP) {
      i += 1;
    } else if ((c === '-' && next === '-' && (d !== Dialect.MySql || i + 2 >= n || isAsciiSpace(text.charAt(i + 2)))) || (c === '#' && d === Dialect.MySql)) {
      const nl = text.indexOf('\n', i);
      if (nl < 0) return toks;
      i = nl + 1;
    } else if (c === '/' && next === '*') {
      i = skipBlockComment(text, i, d === Dialect.PostgreSql);
      if (i < 0) return toks;
    } else if (c === "'" || (c === '"' && d === Dialect.MySql)) {
      const end = skipQuoted(text, i, c, false);
      if (end < 0 || text.slice(i, end).includes('\\')) return toks;
      i = end;
    } else if (c === '"' || c === '`' || (c === '[' && d === Dialect.Other)) {
      const end = skipQuoted(text, i, c === '[' ? ']' : c, false);
      if (end < 0) return toks;
      toks.push({ kind: Kind.Quoted, text: text.slice(i, end) });
      i = end;
    } else if (c === '$' && d === Dialect.PostgreSql && isDigit(next)) {
      let j = i + 1;
      while (j < n && isDigit(text.charAt(j))) j += 1;
      toks.push({ kind: Kind.Number, text: text.slice(i, j) });
      i = j;
    } else if (c === '$' && d === Dialect.PostgreSql && dollarTag(text, i) > 0) {
      const tag = text.slice(i, i + dollarTag(text, i));
      const end = text.indexOf(tag, i + tag.length);
      if (end < 0) return toks;
      i = end + tag.length;
    } else if ((c === 'E' || c === 'e') && next === "'" && d === Dialect.PostgreSql && (i === 0 || !isWordPart(text.charAt(i - 1)))) {
      i = skipQuoted(text, i + 1, "'", true);
      if (i < 0) return toks;
    } else if (isWordStart(c)) {
      let j = i + 1;
      while (j < n && isWordPart(text.charAt(j))) j += 1;
      toks.push({ kind: Kind.Word, text: text.slice(i, j) });
      i = j;
    } else if (isDigit(c)) {
      let j = i + 1;
      while (j < n && (isWordPart(text.charAt(j)) || text[j] === '.')) j += 1;
      toks.push({ kind: Kind.Number, text: text.slice(i, j) });
      i = j;
    } else {
      toks.push({ kind: Kind.Punct, text: c });
      i += 1;
    }
  }
  return toks;
}

const words = (...w: string[]): ReadonlySet<string> => new Set(w);
const DDL = words('CREATE', 'ALTER', 'DROP', 'TRUNCATE');
const ROUTINES = words('CALL', 'EXEC', 'EXECUTE');
const COMMANDS = words('BEGIN', 'START', 'COMMIT', 'END', 'ROLLBACK', 'SAVEPOINT', 'RELEASE', 'SET', 'SHOW', 'RESET', 'USE',
  'EXPLAIN', 'ANALYZE', 'VACUUM', 'GRANT', 'REVOKE', 'LOCK', 'COPY', 'PREPARE', 'DEALLOCATE', 'DECLARE', 'FETCH', 'CLOSE',
  'LISTEN', 'NOTIFY', 'UNLISTEN', 'DISCARD', 'COMMENT', 'REFRESH', 'CLUSTER', 'REINDEX', 'CHECKPOINT', 'DO', 'PRAGMA', 'ATTACH', 'DETACH');
const DML = words('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'MERGE', 'REPLACE');
const SET_OPS = words('UNION', 'INTERSECT', 'EXCEPT', 'MINUS');
const SET_QUANTS = words('ALL', 'DISTINCT');
const NOT_OP_AFTER = words('DO', 'KEY', 'FOR', 'ON', 'THEN', 'AS', 'SELECT', 'WHERE', 'AND', 'OR', 'BY');
const NOT_OP_BEFORE = words('FROM', 'AS');
const DDL_MODS = words('OR', 'REPLACE', 'TEMP', 'TEMPORARY', 'UNIQUE', 'UNLOGGED', 'GLOBAL', 'LOCAL');
const DDL_SKIP = words('IF', 'NOT', 'EXISTS', 'CONCURRENTLY', 'ONLY', 'ON');
const PRINCIPALS = words('USER', 'ROLE', 'LOGIN', 'GROUP');
const INSERT_SKIP = words('INTO', 'IGNORE', 'LOW_PRIORITY', 'DELAYED', 'HIGH_PRIORITY', 'OR', 'REPLACE', 'ROLLBACK', 'ABORT', 'FAIL');
const UPDATE_SKIP = words('ONLY', 'LOW_PRIORITY', 'IGNORE', 'OR', 'REPLACE', 'ROLLBACK', 'ABORT', 'FAIL');
const DELETE_SKIP = words('LOW_PRIORITY', 'QUICK', 'IGNORE', 'FROM', 'ONLY');
const FROM_SKIP = words('ONLY', 'LATERAL');
const QUERY_STARTS = words('SELECT', 'WITH');
const CTE_BODIES = words('INSERT', 'UPDATE', 'DELETE', 'MERGE');
const KW_AS = words('AS');
const KW_TABLE = words('TABLE');
const KW_INTO = words('INTO');
const NOT_AN_ALIAS = words('WHERE', 'JOIN', 'INNER', 'LEFT', 'RIGHT', 'FULL', 'CROSS', 'OUTER', 'NATURAL', 'ON', 'USING', 'GROUP',
  'ORDER', 'HAVING', 'LIMIT', 'OFFSET', 'UNION', 'INTERSECT', 'EXCEPT', 'MINUS', 'SET', 'VALUES', 'RETURNING', 'FOR', 'WINDOW',
  'FETCH', 'SELECT', 'INSERT', 'UPDATE', 'DELETE', 'MERGE', 'WITH', 'LATERAL', 'TABLESAMPLE', 'STRAIGHT_JOIN', 'PARTITION',
  'USE', 'FORCE', 'IGNORE', 'INTO', 'WHEN', 'THEN', 'ELSE', 'END', 'AND', 'OR', 'NOT', 'DO', 'CONNECT', 'START', 'QUALIFY',
  'PIVOT', 'UNPIVOT', 'OUTPUT', 'OPTION', 'LOCK', 'AS', 'FROM', 'TABLE');

/** ASCII upper case (`toUpperCase` maps non-ASCII letters too). */
const upper = (s: string): string => s.replace(/[a-z]+/g, (m) => m.toUpperCase());

/** Code points of `s` (a surrogate pair is one). */
function codePoints(s: string): number {
  let n = 0;
  for (let i = 0; i < s.length; i += 1) {
    const c = s.charCodeAt(i);
    const prev = i > 0 ? s.charCodeAt(i - 1) : 0;
    if (!(c >= 0xdc00 && c <= 0xdfff && prev >= 0xd800 && prev <= 0xdbff)) n += 1;
  }
  return n;
}

class Summarizer {
  pos = 0;
  readonly parts: string[] = [];
  size = 0;
  full = false;
  constructor(readonly toks: readonly Token[]) {}

  peek(off = 0): Token | undefined {
    const i = this.pos + off;
    return i >= 0 ? this.toks[i] : undefined;
  }

  word(off: number, set: ReadonlySet<string>): boolean {
    const t = this.peek(off);
    return t?.kind === Kind.Word && set.has(upper(t.text));
  }

  punct(off: number, p: string): boolean {
    const t = this.peek(off);
    return t?.kind === Kind.Punct && t.text === p;
  }

  skipWords(set: ReadonlySet<string>): void {
    while (this.word(0, set)) this.pos += 1;
  }

  /** A possibly qualified name joined by `.`; '' when none (or an unquoted clause keyword) is at the cursor. */
  name(): string {
    const t = this.peek();
    if (t === undefined || (t.kind !== Kind.Word && t.kind !== Kind.Quoted) || (t.kind === Kind.Word && NOT_AN_ALIAS.has(upper(t.text)))) return '';
    const parts = [t.text];
    this.pos += 1;
    while (this.punct(0, '.')) {
      const n = this.peek(1);
      if (n === undefined || (n.kind !== Kind.Word && n.kind !== Kind.Quoted)) break;
      parts.push(n.text);
      this.pos += 2;
    }
    return parts.join('.');
  }

  /** A FROM / JOIN / USING target; a name followed by `(` (a table function) is none. */
  tableName(): string {
    const name = this.name();
    return name !== '' && this.punct(0, '(') ? '' : name;
  }

  /** A name, or `(name)` (`UPDATE (orders) SET ...`). */
  parenthesizedName(): string {
    if (!this.punct(0, '(')) return this.name();
    const start = this.pos;
    this.pos += 1;
    const name = this.name();
    if (name !== '' && this.punct(0, ')')) {
      this.pos += 1;
      return name;
    }
    this.pos = start;
    return '';
  }

  skipAlias(): void {
    if (this.word(0, KW_AS)) {
      this.pos += 1;
      const t = this.peek();
      if (t !== undefined && (t.kind === Kind.Word || t.kind === Kind.Quoted)) this.pos += 1;
      return;
    }
    const t = this.peek();
    if (t !== undefined && (t.kind === Kind.Quoted || (t.kind === Kind.Word && !NOT_AN_ALIAS.has(upper(t.text))))) this.pos += 1;
  }

  skipStatement(): void {
    while (this.pos < this.toks.length && !this.punct(0, ';')) this.pos += 1;
  }

  /** Adds a part while the summary stays within {@link MAX_SUMMARY} code points; the first that does not fit completes it. */
  emit(part: string): void {
    if (part === '' || this.full) return;
    const n = codePoints(part) + (this.parts.length > 0 ? 1 : 0);
    if (this.size + n > MAX_SUMMARY) {
      this.full = true;
      return;
    }
    this.parts.push(part);
    this.size += n;
  }

  atQueryStart(stmtStart: boolean): boolean {
    if (stmtStart || this.punct(-2, '(') || this.word(-2, SET_OPS)) return true;
    return this.word(-2, SET_QUANTS) && this.word(-3, SET_OPS);
  }

  /** Whether the DML word just read is an operation, not a function or identifier spelled like one. */
  isOperation(kw: string, d: Dialect, stmtStart: boolean): boolean {
    if (this.atQueryStart(stmtStart)) return true;
    if ((kw === 'REPLACE' || (kw === 'INSERT' && d === Dialect.MySql)) && this.punct(0, '(')) return false;
    const prev = this.peek(-2);
    if (prev?.kind === Kind.Word && NOT_OP_AFTER.has(upper(prev.text))) return false;
    if (prev?.kind === Kind.Punct && prev.text !== ')') return false;
    const next = this.peek();
    if (next?.kind === Kind.Punct && (next.text === ',' || next.text === ')' || next.text === '=' || next.text === ';')) return false;
    if (next?.kind === Kind.Word && NOT_OP_BEFORE.has(upper(next.text))) return false;
    return true;
  }

  ddl(): void {
    let op = this.peek()?.text ?? '';
    const kw = upper(op);
    let typ = '';
    this.pos += 1;
    if (kw === 'TRUNCATE') {
      if (this.word(0, KW_TABLE)) {
        op += ` ${this.peek()?.text ?? ''}`;
        this.pos += 1;
      }
    } else {
      this.skipWords(DDL_MODS);
      const t = this.peek();
      if (t?.kind === Kind.Word) {
        op += ` ${t.text}`;
        typ = upper(t.text);
        this.pos += 1;
        if (typ === 'MATERIALIZED') {
          const n = this.peek();
          if (n?.kind === Kind.Word) {
            op += ` ${n.text}`;
            this.pos += 1;
          }
        }
      }
    }
    this.emit(op);
    this.skipWords(DDL_SKIP);
    if (PRINCIPALS.has(typ)) return; // CREATE USER alice: a principal's name can be personal data, never a target
    this.emit(this.name());
  }
}

/** The helper's `db.query.summary` of a SQL text ('' when it finds none); `system` is `db.system.name`. */
export function querySummary(text: unknown, system: unknown): string {
  if (typeof text !== 'string') return '';
  const d = dialectOf(system);
  const s = new Summarizer(lex(capText(text), d));
  const parens: boolean[] = []; // one per open parenthesis: true when it opens a query
  let start = true;
  for (let t = s.peek(); t !== undefined && !s.full; t = s.peek()) {
    if (t.kind === Kind.Punct) {
      if (t.text === ';') {
        start = true;
        parens.length = 0;
      } else {
        if (t.text === '(') parens.push(s.word(1, QUERY_STARTS) || (s.word(1, CTE_BODIES) && s.word(-1, KW_AS)));
        else if (t.text === ')' && parens.length > 0) parens.pop();
        start = false;
      }
      s.pos += 1;
      continue;
    }
    if (t.kind !== Kind.Word) {
      start = false;
      s.pos += 1;
      continue;
    }
    const kw = upper(t.text);
    const stmtStart = start;
    if (start) {
      start = false;
      if (DDL.has(kw)) {
        s.ddl();
        s.skipStatement();
        continue;
      }
      if (ROUTINES.has(kw) || kw === 'TABLE') {
        s.pos += 1;
        s.emit(t.text);
        s.emit(s.name());
        s.skipStatement();
        continue;
      }
      if (COMMANDS.has(kw)) {
        s.emit(t.text);
        s.skipStatement();
        continue;
      }
      if (kw !== 'WITH' && !DML.has(kw)) {
        s.skipStatement();
        continue;
      }
    }
    s.pos += 1;
    if (parens.length > 0 && !parens[parens.length - 1]) continue;
    if (DML.has(kw)) {
      if (!s.isOperation(kw, d, stmtStart)) continue;
      s.emit(t.text);
      if (kw === 'INSERT' || kw === 'REPLACE') {
        s.skipWords(INSERT_SKIP);
        s.emit(s.name());
      } else if (kw === 'UPDATE') {
        s.skipWords(UPDATE_SKIP);
        s.emit(s.parenthesizedName());
      } else if (kw === 'DELETE') {
        s.skipWords(DELETE_SKIP);
        s.emit(s.name());
      } else if (kw === 'MERGE') {
        s.skipWords(KW_INTO);
        s.emit(s.name());
      }
    } else if (kw === 'FROM') {
      for (;;) {
        s.skipWords(FROM_SKIP);
        const target = s.tableName();
        if (target === '') break;
        s.emit(target);
        s.skipAlias();
        if (!s.punct(0, ',')) break;
        s.pos += 1;
      }
    } else if (kw === 'JOIN' || kw === 'USING') {
      s.skipWords(FROM_SKIP);
      const target = s.tableName();
      if (target !== '') {
        s.emit(target);
        s.skipAlias();
      }
    }
  }
  return s.parts.join(' ');
}

function text(value: unknown): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return '';
}

/**
 * The span name of a SQL query span without a summary: the target
 * (`db.collection.name`, `db.stored_procedure.name`, `db.namespace` unless the
 * system is `sqlite`, then `server.address` with `:server.port` when known),
 * else `db.system.name`. `db.operation.name` is never read.
 */
export function querySpanName(attributes: Readonly<Record<string, unknown>> | undefined): string {
  const a = attributes ?? {};
  for (const key of ['db.collection.name', 'db.stored_procedure.name']) {
    const v = text(a[key]);
    if (v !== '') return v;
  }
  const namespace = text(a['db.namespace']);
  if (namespace !== '' && text(a['db.system.name']) !== 'sqlite') return namespace;
  const address = text(a['server.address']);
  if (address !== '') {
    const port = text(a['server.port']);
    return port === '' ? address : `${address}:${port}`;
  }
  return text(a['db.system.name']);
}
