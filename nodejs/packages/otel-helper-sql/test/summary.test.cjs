'use strict';
// A57 (2026-12-01): SQL query span names per semconv v1.43 (contract design D16
// amendment): querySummary / querySpanName against the shared vectors
// (parity/sql-query-summary.json, read by every language's tests); only the
// JavaScript-specific inputs (non-string values, typed ports) are tested here.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { querySummary, querySpanName, MAX_SUMMARY, MAX_QUERY_CHARS } = require('../dist/internal/summary.js');

function vectors() {
  // node-tests copies nodejs/ out of the repository: PARITY_CASES names the fixture directory.
  const dir = process.env.PARITY_CASES ? path.dirname(process.env.PARITY_CASES) : path.join(__dirname, '..', '..', '..', '..', 'parity');
  const data = JSON.parse(fs.readFileSync(path.join(dir, 'sql-query-summary.json'), 'utf8'));
  assert.ok(data.summaries.length > 0 && data.names.length > 0);
  return data;
}

const data = vectors();

test('A57: querySummary shared vectors (every failure listed at once)', () => {
  assert.equal(MAX_SUMMARY, 255);
  assert.equal(MAX_QUERY_CHARS, 65536);
  const failures = [];
  for (const c of data.summaries) {
    const query = c.repeat ? c.repeat.map(([t, n]) => t.repeat(n)).join('') : c.query;
    const got = querySummary(query, c.system);
    if (got !== (c.summary ?? '')) failures.push(`${c.id}: got ${JSON.stringify(got)}, want ${JSON.stringify(c.summary ?? '')}`);
  }
  assert.deepEqual(failures, []);
});

test('A57: querySpanName shared vectors (every failure listed at once)', () => {
  const failures = data.names.filter((c) => querySpanName(c.attributes) !== c.name).map((c) => `${c.id}: got ${JSON.stringify(querySpanName(c.attributes))}`);
  assert.deepEqual(failures, []);
});

test('A57: JavaScript-specific inputs: non-string texts, typed ports', () => {
  assert.equal(querySummary(undefined, 'postgresql'), '');
  assert.equal(querySummary(42, 'postgresql'), '');
  assert.equal(querySpanName(undefined), '');
  assert.equal(querySpanName({ 'db.system.name': 'postgresql', 'server.address': 'db', 'server.port': 5432 }), 'db:5432');
  assert.equal(querySpanName({ 'db.system.name': 'postgresql', 'server.address': 'db', 'server.port': Number.NaN }), 'db');
  assert.equal(querySpanName({ 'db.system.name': 'postgresql', 'server.address': 'db', 'server.port': true }), 'db');
});
