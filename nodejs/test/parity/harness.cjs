'use strict';
// Parity harness for Node.js (design D-JS12): fixture schema and
// well-formedness rules, placeholders, child execution and the matcher.
// Port of python/tests/test_parity.py, mirroring go/parity_match_test.go;
// format and semantics: parity/README.md. The tests live in runner.test.cjs.

const { spawn } = require('node:child_process');
const dns = require('node:dns');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { isDeepStrictEqual } = require('node:util');

const DRIVER = path.join(__dirname, 'driver.cjs');
const CASES_PATH = process.env.PARITY_CASES || path.resolve(__dirname, '..', '..', '..', 'parity', 'cases.json');
const CHILD_TIMEOUT_MS = 120_000; // export cases may wait up to 75 s for a long-timeout export
const DRAIN_MS = 2_000; // after the child exits, wait at most this long for its pipes to close
const LANGS = ['go', 'python', 'dotnet', 'nodejs'];
// D-JS14 statuses that are not waiting for a task (a recorded Node difference).
// scope-filter SF-D8 (SFT3, 2026-12-10): the .NET-only and Python-only cases.
const PERMANENT_SKIPS = new Set(['skip:no-upstream-rpc-metrics', 'skip:no-upstream-resource-proto-key', 'skip:no-upstream-node-http-opt-in-metrics', 'skip:no-upstream-node-bin-padding', 'skip:no-upstream-node-exemplar-filter', 'skip:case-sensitive-languages', 'skip:python-only-variable',
  // MG-D8 (MT3, 2026-12-10): the .NET-only span-scope case; Node.js records no exemplars (the SDK has no exemplar support).
  'skip:mongo-helper-span-scope', 'skip:no-upstream-node-exemplars',
  // MX14 owner ruling 2026-12-14: kafkajs returns no record metadata under acks: 0, so the partition is unknown.
  'skip:kafkajs-acks0-no-partition']);

// ── schema (mirrors python/tests/test_parity.py and go/parity_match_test.go) ──
const COMMON_EXPECT = new Set(['error', 'warning', 'warning_count', 'log', 'diagnostics', 'helper_log', 'console']);
const CASE_KEYS = new Set(['id', 'kind', 'requirement', 'note', 'env', 'code', 'input', 'expect', 'status']);
const REQUIRED_KEYS = ['id', 'kind', 'env', 'code', 'expect', 'status'];
const OVERRIDE_RE = /^python@sdk>=[\d.]+$/;
const SCHEMA = {
  resolve: ['resource', 'metric_exporters', 'metric_export_interval_ms', 'log_level', 'prometheus_metrics_port', 'prometheus_metrics_host', 'http_opt_in_metrics', 'exemplar_filter'],
  export: ['received'],
  sampler: ['sampled', 'attributes'],
  propagation: ['headers', 'traceparent', 'tracestate'],
  http_server: ['server_spans', 'server_continues_inbound', 'response_statuses', 'requests_counted', 'handler_child_spans', 'scrape', 'server_span_error_type', 'server_span_attrs', 'resource_schema_url'],
  grpc_server: ['server_spans', 'rpcs_counted', 'call_ok', 'server_span_status', 'server_span_name', 'client_span_name', 'server_span_error_type', 'client_span_error_type', 'server_span_attrs', 'client_span_attrs'],
  logging: [],
  metrics_scrape: ['scrape', 'scrape_status'],
  metrics_listener: ['listener_statuses'],
  fork: ['instance_ids', 'instance_ids_distinct'],
  // scope_filter: design SF-D8 of specs/scope-filter (SFT3, 2026-12-10).
  scope_filter: ['span_names', 'child_parent', 'injected_parent', 'metric_names'],
  // mongo_command: design MG-D8 of specs/mongodb-instrumentation (MT3, 2026-12-10).
  mongo_command: ['span_names', 'spans', 'app_span_attribute_keys', 'records', 'record_count', 'metric', 'operation_names'],
  // kafka_message / amqp_message: design MQ-D21 of specs/messaging-instrumentation (MX4, 2026-12-12).
  kafka_message: ['span_names', 'spans', 'records', 'record_count', 'metrics', 'message_headers', 'handler_baggage', 'dump'],
  amqp_message: ['span_names', 'spans', 'records', 'record_count', 'metrics', 'message_headers', 'handler_baggage', 'dump'],
};
// Input keys of both messaging kinds; each kind adds its own below (MQ-D21).
const MQ_INPUT = ['scenario', 'parent', 'process_parent', 'link_only', 'extra_links', 'template', 'error_type', 'handler_error', 'stored_context', 'preset_traceparent', 'sentinels'];
const INPUT_SCHEMA = {
  sampler: ['scenario'],
  propagation: ['traceparent', 'tracestate'],
  http_server: ['requests', 'traceparent', 'child_span', 'allow_server_error', 'response_status'],
  grpc_server: ['method'],
  metrics_listener: ['requests', 'connect_host'],
  logging: ['attributes', 'in_span'],
  scope_filter: ['scope', 'obtain', 'parent', 'explicit_context', 'subscribe', 'library_meter'],
  mongo_command: ['scenario', 'failpoint', 'client_timeout_ms', 'retry_reads', 'metric_target', 'parent'],
  kafka_message: [...MQ_INPUT, 'duplicate_traceparent', 'message_key', 'key_option', 'oversize', 'no_ack', 'tombstone'],
  amqp_message: [...MQ_INPUT, 'queue', 'exchange', 'settlement', 'requeue', 'missing_queue'],
};
// scope_filter value sets (SF-D8). An expectation outside them, or an unsorted list, could never match the
// sorted snapshot and would satisfy an xfail silently, so it is a fixture error (same rules in the four runners).
const SF_SPAN_NAMES = ['parity-child', 'parity-library', 'parity-parent'];
const SF_CHILD_PARENT = ['library', 'parent', 'remote', 'root', 'other', 'not_recorded'];
const SF_INJECTED = ['library', 'parent', 'remote', 'root', 'other'];
const SF_INPUT_ENUMS = { obtain: ['before_setup', 'after_setup'], parent: ['local', 'remote', 'none'] };
// mongo_command value sets (MG-D8, parity/README.md). Same rules in the four runners: a shape no snapshot can
// have would fail every run and so satisfy an xfail silently, so it is a fixture error.
const MG_SCENARIOS = ['find', 'find_one', 'find_one_cancelled', 'cursor_batches', 'insert_many_ordered_duplicate',
  'insert_many_unordered_duplicate', 'bulk_write_mixed_ordered_duplicate', 'bulk_write_unordered_duplicate_update',
  'insert_many_two_batches', 'bulk_names_and_size', 'client_bulk_write', 'client_bulk_write_errors', 'change_stream_resume',
  'count_names', 'cleanup_commands', 'sensitive_command', 'operation_name_table'];
const MG_SPAN_FIELDS = new Set(['name', 'kind', 'scope', 'status', 'status_description', 'server_address', 'status_code_consistent',
  'attributes', 'event_names', 'events', 'links', 'parent', 'duration_s']);
const MG_EVENT_FIELDS = new Set(['name', 'attributes']);
const MG_RECORD_FIELDS = new Set(['scope', 'severity', 'body', 'attributes', 'context']);
const MG_METRIC_FIELDS = new Set(['scope', 'unit', 'count', 'series']);
const MG_SERIES_FIELDS = new Set(['attributes', 'count', 'exemplar', 'server_address']);
const MG_ENUMS = { status: ['UNSET', 'ERROR', 'OK'], kind: ['CLIENT', 'INTERNAL', 'SERVER', 'PRODUCER', 'CONSUMER'], server_address: ['configured', 'other', 'absent'] };
const MG_REFS = { parent: ['app', 'root', 'other'], links: ['app', 'other'], context: ['app', 'other', 'none'], exemplar: ['app', 'other', 'none'] }; // plus "span:<index>"
const MG_INDEX_RE = /^(0|[1-9][0-9]*)$/;
const MG_SPAN_REF_RE = /^span:(0|[1-9][0-9]*)$/;
// failCommand data keys the fixture may set (appName is the driver's): integers, flags, the rest any JSON.
const MG_FP_INTS = ['errorCode', 'blockTimeMS'];
const MG_FP_FLAGS = ['closeConnection', 'blockConnection', 'failInternalCommands'];
const MG_FP_KEYS = new Set(['failCommands', 'errorLabels', 'writeConcernError', 'errorExtraInfo', ...MG_FP_INTS, ...MG_FP_FLAGS]);
// kafka_message / amqp_message value sets (MQ-D21, parity/README.md). Same rules in the four runners, for the reason
// of the mongo_command ones.
const MQ_SCENARIOS = {
  kafka_message: ['send_then_process', 'send_fire_and_forget', 'outbox_relay', 'handler_failure', 'broker_failure'],
  amqp_message: ['send_then_process', 'outbox_relay', 'handler_failure', 'broker_failure', 'nack', 'queue_depth', 'closed_channel',
    'returned_message'],
};
const MQ_INPUT_ENUMS = {
  parent: ['app', 'none'], process_parent: ['none', 'consumer'], handler_error: ['exception', 'cancelled'],
  stored_context: ['valid', 'missing_traceparent', 'malformed_traceparent'], queue: ['named', 'anonymous', 'temporary'],
  exchange: ['named', 'default'], settlement: ['nack', 'reject'],
};
const MQ_INPUT_BOOLS = ['link_only', 'preset_traceparent', 'sentinels', 'duplicate_traceparent', 'key_option', 'oversize', 'requeue', 'missing_queue', 'no_ack', 'tombstone'];
const MQ_INPUT_STRINGS = ['template', 'error_type', 'message_key']; // non-empty
// Keys that mean something only in some scenarios; anywhere else they would be ignored, so they are fixture errors.
const MQ_SCENARIO_KEYS = {
  error_type: ['handler_failure'], handler_error: ['handler_failure'], stored_context: ['outbox_relay'],
  duplicate_traceparent: ['send_then_process'], oversize: ['send_fire_and_forget'], missing_queue: ['queue_depth'],
  no_ack: ['send_fire_and_forget'], tombstone: ['send_then_process'],
  settlement: ['nack', 'handler_failure'],
};
const MQ_SPAN_FIELDS = new Set(['name', 'kind', 'scope', 'schema_url', 'status', 'status_description', 'server_address', 'attributes', 'event_names', 'links', 'parent']);
const MQ_RECORD_FIELDS = new Set(['severity', 'body', 'attributes', 'context']);
const MQ_METRIC_FIELDS = new Set(['scope', 'schema_url', 'unit', 'count', 'series']);
const MQ_SERIES_FIELDS = new Set(['attributes', 'count', 'value', 'exemplar', 'server_address']);
const MQ_METRICS = ['messaging.client.operation.duration', 'messaging.client.sent.messages', 'messaging.client.consumed.messages', 'messaging.process.duration'];
const MQ_METRIC_NAMES = { kafka_message: MQ_METRICS, amqp_message: [...MQ_METRICS, 'otelhelper.rabbitmq.queue.messages'] };
const MQ_REFS = {
  parent: ['app', 'consumer', 'stored', 'root', 'other'], links: ['app', 'consumer', 'stored', 'other'],
  context: ['app', 'consumer', 'other', 'none'], exemplar: ['app', 'consumer', 'other', 'none'],
}; // plus "span:<index>"; links also "extra:<index>"
const MQ_EXTRA_REF_RE = /^extra:(0|[1-9][0-9]*)$/;
// MQ-D21 broker gates, per kind: the variable with the broker's address, and the variable (set in CI) that makes a
// missing address a failure instead of a skip.
const BROKER_GATES = {
  kafka_message: { address: 'PARITY_KAFKA_BOOTSTRAP', require: 'PARITY_REQUIRE_KAFKA' },
  amqp_message: { address: 'PARITY_RABBITMQ_URI', require: 'PARITY_REQUIRE_RABBITMQ' },
};
const SIGNALS = new Set(['traces', 'metrics', 'logs']);
const RECORD_FIELDS = new Set(['proto', 'tls', 'port', 'path', 'raw_path', 'encoding', 'headers', 'timeout_ms', 'absent']);
const MATCHER_KEYS = new Set(['prefix', 'regex', 'absent', 'not_contains', 'all', 'lte', 'gte']);
const STATUS_RE = /^(pass|xfail:[A-Za-z0-9.-]+|skip:[A-Za-z0-9._-]+)$/;

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const isNumber = (v) => typeof v === 'number';
const has = (obj, k) => Object.prototype.hasOwnProperty.call(obj, k);

// Keys whose numbers must be integer literals as written: response_status (D16, 2026-11-18) and the
// mongo_command integers (MG-D8, MT3 review fix 2026-12-10: failpoint mode.times and data.errorCode /
// blockTimeMS, client_timeout_ms, record_count).
// The messaging kinds add extra_links (MQ-D21, MX4, 2026-12-12; record_count is shared).
const INTEGER_LITERAL_KEYS = new Set(['response_status', 'times', 'client_timeout_ms', 'record_count', 'errorCode', 'blockTimeMS', 'extra_links']);

/**
 * Parses fixture text. The numbers of INTEGER_LITERAL_KEYS must be integer literals as written (500.0
 * and 5e2 are rejected, as in the Go, Python and .NET runners): another number literal is kept as its
 * source text, which the schema then rejects. Needs the reviver `source` (Node 21+).
 */
function parseFixture(text) {
  return JSON.parse(text, (key, val, ctx) => {
    if (INTEGER_LITERAL_KEYS.has(key) && typeof val === 'number' && ctx !== undefined && !/^-?[0-9]+$/.test(ctx.source)) {
      return `<non-integer-literal:${ctx.source}>`;
    }
    return val;
  });
}

function loadCases(file = CASES_PATH) {
  return parseFixture(fs.readFileSync(file, 'utf8')).cases;
}

/** The nodejs status (no per-version override exists for Node). */
function nodeStatus(c) {
  return String(c.status?.nodejs ?? '');
}

/** nodejs statuses that must not ship: every xfail and every skip that is not a recorded difference (same rule as Go and Python). */
function pendingAtRelease(cases) {
  return cases
    .filter((c) => nodeStatus(c).startsWith('xfail:') || (nodeStatus(c).startsWith('skip:') && !PERMANENT_SKIPS.has(nodeStatus(c))))
    .map((c) => `${c.id}: ${nodeStatus(c)}`);
}

/** Objects that contain a matcher op may contain only matcher ops. */
function checkMatchers(p, v) {
  const errs = [];
  if (isObject(v)) {
    if (Object.keys(v).some((k) => MATCHER_KEYS.has(k))) {
      for (const k of Object.keys(v)) if (!MATCHER_KEYS.has(k)) errs.push(`${p}: ${JSON.stringify(k)} is not a matcher op`);
      if (has(v, 'all')) {
        if (!Array.isArray(v.all)) errs.push(`${p}.all must be a list`);
        else v.all.forEach((sub, i) => errs.push(...checkMatchers(`${p}.all[${i}]`, sub)));
      }
      for (const op of ['lte', 'gte']) if (has(v, op) && !isNumber(v[op])) errs.push(`${p}.${op} must be a number`);
      return errs;
    }
    for (const [k, x] of Object.entries(v)) errs.push(...checkMatchers(`${p}.${k}`, x));
  } else if (Array.isArray(v)) {
    v.forEach((x, i) => errs.push(...checkMatchers(`${p}[${i}]`, x)));
  }
  return errs;
}

function walkRegexes(v, fn) {
  if (isObject(v)) {
    for (const [k, x] of Object.entries(v)) {
      if (k === 'regex' && typeof x === 'string') fn(x);
      else walkRegexes(x, fn);
    }
  } else if (Array.isArray(v)) {
    for (const x of v) walkRegexes(x, fn);
  }
}

const isStringList = (v) => Array.isArray(v) && v.every((x) => typeof x === 'string');
/** A list of strings in strictly ascending order (code-unit order, as the drivers sort), each in `allowed`. */
const sortedStrings = (v, allowed) => isStringList(v) && v.every((x, i) => i === 0 || v[i - 1] < x) && (allowed === undefined || v.every((x) => allowed.includes(x)));

/** The scope_filter input and expect values, and the code key disabled_tracers in any kind. */
function validateScopeFilter(c, input, expect) {
  const errs = [];
  if (isObject(c.code) && has(c.code, 'disabled_tracers') && !isStringList(c.code.disabled_tracers)) errs.push('code.disabled_tracers must be a list of strings');
  if (c.kind !== 'scope_filter') return errs;
  for (const [key, val] of Object.entries(input)) {
    if (key === 'scope' && !(typeof val === 'string' && val !== '')) errs.push('input.scope must be a non-empty string');
    else if (has(SF_INPUT_ENUMS, key) && !SF_INPUT_ENUMS[key].includes(val)) errs.push(`input.${key} must be one of ${JSON.stringify(SF_INPUT_ENUMS[key])}`);
    else if (['explicit_context', 'subscribe', 'library_meter'].includes(key) && typeof val !== 'boolean') errs.push(`input.${key} must be a boolean`);
  }
  if (has(expect, 'span_names') && !sortedStrings(expect.span_names, SF_SPAN_NAMES)) errs.push(`expect.span_names must be a sorted list of ${JSON.stringify(SF_SPAN_NAMES)}`);
  if (has(expect, 'metric_names')) {
    if (!sortedStrings(expect.metric_names) || expect.metric_names.length === 0) errs.push('expect.metric_names must be a non-empty sorted list of strings');
    if (input.library_meter !== true) errs.push('expect.metric_names needs input.library_meter true');
  }
  for (const [key, allowed] of [['child_parent', SF_CHILD_PARENT], ['injected_parent', SF_INJECTED]]) {
    if (has(expect, key) && !(typeof expect[key] === 'string' && allowed.includes(expect[key]))) errs.push(`expect.${key} must be one of ${JSON.stringify(allowed)}`);
  }
  return errs;
}

const isInt = (v) => Number.isInteger(v);
const isMatcherObject = (v) => isObject(v) && Object.keys(v).length > 0 && Object.keys(v).every((k) => MATCHER_KEYS.has(k));
const mgLeaf = (p, v) => (Array.isArray(v) || (isObject(v) && !isMatcherObject(v)) ? [`${p} must be a value or a matcher object`] : []);
const mgAttrs = (p, v) => (isObject(v) && Object.keys(v).length > 0 && !Object.keys(v).some((k) => MATCHER_KEYS.has(k)) ? [] : [`${p} must map attribute names to values or matchers`]);
const mgRef = (p, v, field) => (typeof v === 'string' && (MG_REFS[field].includes(v) || MG_SPAN_REF_RE.test(v)) ? [] : [`${p} must be one of ${JSON.stringify(MG_REFS[field])} or span:<index>`]);

/** An object of known fields (not a matcher); each field is checked by mgField. */
function mgObject(p, v, fields) {
  if (!isObject(v) || Object.keys(v).length === 0 || Object.keys(v).some((k) => MATCHER_KEYS.has(k))) return [`${p} must be an object of ${JSON.stringify([...fields].sort())}`];
  const errs = [];
  for (const [k, x] of Object.entries(v)) {
    if (!fields.has(k)) errs.push(`${p}.${k} is not a field (${JSON.stringify([...fields].sort())})`);
    else errs.push(...mgField(k, x, `${p}.${k}`));
  }
  return errs;
}

/** A non-empty object keyed by decimal indexes ("0", "1", ...), each an object of known fields. */
function mgIndexed(p, v, fields) {
  if (!isObject(v) || Object.keys(v).length === 0 || !Object.keys(v).every((k) => MG_INDEX_RE.test(k))) return [`${p} must be a non-empty object keyed by decimal indexes`];
  return Object.entries(v).flatMap(([k, x]) => mgObject(`${p}.${k}`, x, fields));
}

/** One field of a span, event, record, metric or series. */
function mgField(k, x, p) {
  if (has(MG_ENUMS, k)) return MG_ENUMS[k].includes(x) ? [] : [`${p} must be one of ${JSON.stringify(MG_ENUMS[k])}`];
  if (k === 'parent' || k === 'context' || k === 'exemplar') return mgRef(p, x, k);
  if (k === 'links') return Array.isArray(x) ? x.flatMap((r, i) => mgRef(`${p}[${i}]`, r, 'links')) : [`${p} must be a list`];
  if (k === 'attributes') return mgAttrs(p, x);
  if (k === 'event_names') return isStringList(x) ? [] : [`${p} must be a list of strings`];
  if (k === 'status_code_consistent') return typeof x === 'boolean' ? [] : [`${p} must be a boolean`];
  if (k === 'events') return mgIndexed(p, x, MG_EVENT_FIELDS);
  if (k === 'series') return mgIndexed(p, x, MG_SERIES_FIELDS);
  return mgLeaf(p, x);
}

/** The mongo_command input and expect values (design MG-D8; the same rules in the four runners). */
function validateMongo(c, input, expect) {
  if (c.kind !== 'mongo_command') return [];
  const errs = [];
  if (!MG_SCENARIOS.includes(input.scenario)) errs.push(`input.scenario must be one of ${JSON.stringify(MG_SCENARIOS)}`);
  if (has(input, 'failpoint')) {
    const fp = input.failpoint;
    const mode = isObject(fp) ? fp.mode : undefined;
    const data = isObject(fp) ? fp.data : undefined;
    if (!(isObject(fp) && Object.keys(fp).length === 2 && has(fp, 'mode') && has(fp, 'data'))) errs.push('input.failpoint must be an object with exactly mode and data');
    if (!(mode === 'alwaysOn' || (isObject(mode) && Object.keys(mode).length === 1 && isInt(mode.times) && mode.times >= 1))) errs.push('input.failpoint.mode must be "alwaysOn" or {"times": <positive integer>}');
    const commands = isObject(data) ? data.failCommands : undefined;
    if (!(isStringList(commands) && commands.length > 0 && commands.every((x) => x !== ''))) errs.push('input.failpoint.data must be an object with a non-empty failCommands list of strings');
    if (isObject(data) && has(data, 'appName')) errs.push('input.failpoint.data.appName is set by the driver (the case\'s client), not by the fixture');
    else if (isObject(data)) {
      for (const k of Object.keys(data).sort()) if (!MG_FP_KEYS.has(k)) errs.push(`input.failpoint.data.${k} is not a failCommand key`);
      for (const k of MG_FP_INTS) if (has(data, k) && !(isInt(data[k]) && data[k] >= 0)) errs.push(`input.failpoint.data.${k} must be an integer >= 0`);
      for (const k of MG_FP_FLAGS) if (has(data, k) && typeof data[k] !== 'boolean') errs.push(`input.failpoint.data.${k} must be a boolean`);
    }
  }
  if (has(input, 'client_timeout_ms') && !(isInt(input.client_timeout_ms) && input.client_timeout_ms >= 1)) errs.push('input.client_timeout_ms must be a positive integer');
  for (const key of ['retry_reads', 'metric_target']) if (has(input, key) && typeof input[key] !== 'boolean') errs.push(`input.${key} must be a boolean`);
  if (has(input, 'parent') && !['app', 'none'].includes(input.parent)) errs.push('input.parent must be "app" or "none"');
  if (has(expect, 'span_names') && !isStringList(expect.span_names)) errs.push('expect.span_names must be a list of strings');
  if (has(expect, 'app_span_attribute_keys') && !sortedStrings(expect.app_span_attribute_keys)) errs.push('expect.app_span_attribute_keys must be a sorted list of strings');
  if (has(expect, 'record_count') && !(isInt(expect.record_count) && expect.record_count >= 0)) errs.push('expect.record_count must be a non-negative integer');
  if (has(expect, 'operation_names')) {
    const names = expect.operation_names;
    if (!(isObject(names) && Object.keys(names).length > 0 && !Object.keys(names).some((k) => MATCHER_KEYS.has(k)) && Object.values(names).every((x) => typeof x === 'string'))) errs.push('expect.operation_names must be a non-empty object of strings');
    if (input.scenario !== 'operation_name_table') errs.push('expect.operation_names needs input.scenario operation_name_table');
  }
  if (has(expect, 'spans')) errs.push(...mgIndexed('expect.spans', expect.spans, MG_SPAN_FIELDS));
  if (has(expect, 'records')) errs.push(...mgIndexed('expect.records', expect.records, MG_RECORD_FIELDS));
  if (has(expect, 'metric')) errs.push(...mgObject('expect.metric', expect.metric, MG_METRIC_FIELDS));
  return errs;
}

function mqRef(p, v, field) {
  if (typeof v === 'string' && (MQ_REFS[field].includes(v) || MG_SPAN_REF_RE.test(v) || (field === 'links' && MQ_EXTRA_REF_RE.test(v)))) return [];
  return [`${p} must be one of ${JSON.stringify(MQ_REFS[field])}, span:<index>${field === 'links' ? ', extra:<index>' : ''}`];
}

/** An object of known fields (not a matcher); each field is checked by mqField. */
function mqObject(p, v, fields) {
  if (!isObject(v) || Object.keys(v).length === 0 || Object.keys(v).some((k) => MATCHER_KEYS.has(k))) return [`${p} must be an object of ${JSON.stringify([...fields].sort())}`];
  const errs = [];
  for (const [k, x] of Object.entries(v)) {
    if (!fields.has(k)) errs.push(`${p}.${k} is not a field (${JSON.stringify([...fields].sort())})`);
    else errs.push(...mqField(k, x, `${p}.${k}`));
  }
  return errs;
}

/** A non-empty object keyed by decimal indexes, each an object of known fields. */
function mqIndexed(p, v, fields) {
  if (!isObject(v) || Object.keys(v).length === 0 || !Object.keys(v).every((k) => MG_INDEX_RE.test(k))) return [`${p} must be a non-empty object keyed by decimal indexes`];
  return Object.entries(v).flatMap(([k, x]) => mqObject(`${p}.${k}`, x, fields));
}

/** One field of a messaging span, record, metric or series. */
function mqField(k, x, p) {
  if (has(MG_ENUMS, k)) return MG_ENUMS[k].includes(x) ? [] : [`${p} must be one of ${JSON.stringify(MG_ENUMS[k])}`];
  if (k === 'parent' || k === 'context' || k === 'exemplar') return mqRef(p, x, k);
  if (k === 'links') return Array.isArray(x) ? x.flatMap((r, i) => mqRef(`${p}[${i}]`, r, 'links')) : [`${p} must be a list`];
  if (k === 'attributes') return mgAttrs(p, x);
  if (k === 'event_names') return isStringList(x) ? [] : [`${p} must be a list of strings`];
  if (k === 'series') return mqIndexed(p, x, MQ_SERIES_FIELDS);
  return mgLeaf(p, x);
}

/** The kafka_message / amqp_message input and expect values (design MQ-D21; the same rules in the four runners). */
function validateMessaging(c, input, expect) {
  if (!has(MQ_SCENARIOS, c.kind)) return [];
  const errs = [];
  const scenario = input.scenario;
  if (!MQ_SCENARIOS[c.kind].includes(scenario)) errs.push(`input.scenario must be one of ${JSON.stringify(MQ_SCENARIOS[c.kind])}`);
  for (const key of Object.keys(input).sort()) {
    const val = input[key];
    if (has(MQ_INPUT_ENUMS, key)) {
      if (!MQ_INPUT_ENUMS[key].includes(val)) errs.push(`input.${key} must be one of ${JSON.stringify(MQ_INPUT_ENUMS[key])}`);
    } else if (MQ_INPUT_BOOLS.includes(key)) {
      if (typeof val !== 'boolean') errs.push(`input.${key} must be a boolean`);
    } else if (MQ_INPUT_STRINGS.includes(key)) {
      if (typeof val !== 'string' || val === '') errs.push(`input.${key} must be a non-empty string`);
    } else if (key === 'extra_links' && !(isInt(val) && val >= 0)) {
      errs.push('input.extra_links must be a non-negative integer');
    }
    if (has(MQ_SCENARIO_KEYS, key) && !MQ_SCENARIO_KEYS[key].includes(scenario)) errs.push(`input.${key} needs input.scenario in ${JSON.stringify(MQ_SCENARIO_KEYS[key])}`);
  }
  if (has(input, 'requeue') && !has(input, 'settlement')) errs.push('input.requeue needs input.settlement');
  if (has(expect, 'span_names') && !isStringList(expect.span_names)) errs.push('expect.span_names must be a list of strings');
  if (has(expect, 'record_count') && !(isInt(expect.record_count) && expect.record_count >= 0)) errs.push('expect.record_count must be a non-negative integer');
  if (has(expect, 'spans')) errs.push(...mqIndexed('expect.spans', expect.spans, MQ_SPAN_FIELDS));
  if (has(expect, 'records')) errs.push(...mqIndexed('expect.records', expect.records, MQ_RECORD_FIELDS));
  if (has(expect, 'metrics')) {
    const metrics = expect.metrics;
    const names = MQ_METRIC_NAMES[c.kind];
    if (!(isObject(metrics) && Object.keys(metrics).length > 0 && Object.keys(metrics).every((n) => names.includes(n)))) {
      errs.push(`expect.metrics must be a non-empty object keyed by ${JSON.stringify(names)}`);
    } else {
      for (const [name, m] of Object.entries(metrics)) errs.push(...mqObject(`expect.metrics.${name}`, m, MQ_METRIC_FIELDS));
    }
  }
  // Sorted, repeats kept: a header sent twice is listed twice.
  if (has(expect, 'message_headers') && !(isStringList(expect.message_headers) && expect.message_headers.every((x, i, l) => i === 0 || l[i - 1] <= x))) {
    errs.push('expect.message_headers must be a sorted list of strings (repeats kept)');
  }
  if (has(expect, 'handler_baggage')) errs.push(...mgLeaf('expect.handler_baggage', expect.handler_baggage));
  if (has(expect, 'dump') && !isMatcherObject(expect.dump)) errs.push('expect.dump must be a matcher object');
  return errs;
}

/** Fixture-format errors (not behavior mismatches); type-checks every asserted shape. */
function validateCase(c) {
  const errs = REQUIRED_KEYS.filter((k) => !has(c, k)).sort().map((k) => `missing key ${JSON.stringify(k)}`);
  errs.push(...Object.keys(c).filter((k) => !CASE_KEYS.has(k)).sort().map((k) => `unknown top-level key ${JSON.stringify(k)}`));
  const allowed = SCHEMA[c.kind];
  if (allowed === undefined || !has(SCHEMA, c.kind)) return [...errs, `unknown kind ${JSON.stringify(c.kind)}`];
  const expect = c.expect;
  if (!isObject(expect)) return [...errs, 'expect must be an object'];
  for (const key of Object.keys(expect)) {
    if (!allowed.includes(key) && !COMMON_EXPECT.has(key)) errs.push(`expect key ${JSON.stringify(key)} is not in the ${c.kind} snapshot schema`);
  }
  for (const [key, val] of Object.entries(c.input ?? {})) {
    if (!(INPUT_SCHEMA[c.kind] ?? []).includes(key)) errs.push(`input key ${JSON.stringify(key)} is not valid for kind ${c.kind}`);
    else if (key === 'requests' && !(Array.isArray(val) && val.every((x) => typeof x === 'string'))) errs.push('input.requests must be a list of strings');
    else if (['method', 'scenario', 'traceparent', 'tracestate'].includes(key) && typeof val !== 'string') errs.push(`input.${key} must be a string`);
    else if ((key === 'child_span' || key === 'allow_server_error' || key === 'in_span') && typeof val !== 'boolean') errs.push(`input.${key} must be a boolean`);
    else if (key === 'response_status' && !(Number.isInteger(val) && val >= 200 && val <= 599)) errs.push('input.response_status must be an integer literal from 200 to 599');
    else if (key === 'connect_host' && val !== '127.0.0.1' && val !== 'localhost') errs.push('input.connect_host must be "127.0.0.1" or "localhost"');
    else if (key === 'attributes' && !(isObject(val) && Object.values(val).every((x) => typeof x === 'string'))) errs.push('input.attributes must be an object of strings');
  }
  if (c.kind === 'metrics_listener') {
    const reqs = c.input?.requests;
    if (!Array.isArray(reqs) || reqs.length === 0 || !reqs.every((r) => typeof r === 'string' && /^[A-Z]+ \/\S*$/.test(r))) {
      errs.push('metrics_listener needs a non-empty input.requests of "METHOD /path" strings');
    }
  }
  if (has(expect, 'warning_count') && !(isObject(expect.warning_count) && Object.values(expect.warning_count).every(isNumber))) {
    errs.push('warning_count must map substrings to numbers');
  }
  if (has(expect, 'warning')) {
    const w = expect.warning;
    if (!(typeof w === 'string' || (Array.isArray(w) && w.every((x) => typeof x === 'string')))) errs.push('warning must be a string or list of strings');
  }
  if (has(expect, 'received')) {
    const rec = expect.received;
    if (!isObject(rec)) {
      errs.push('expect.received must be an object');
    } else {
      for (const [sig, want] of Object.entries(rec)) {
        if (!SIGNALS.has(sig)) errs.push(`received signal ${JSON.stringify(sig)} unknown`);
        if (!isObject(want)) {
          errs.push(`received.${sig} must be an object`);
          continue;
        }
        for (const f of Object.keys(want)) if (!RECORD_FIELDS.has(f)) errs.push(`received.${sig} field ${JSON.stringify(f)} unknown`);
      }
    }
  }
  for (const key of ['server_span_attrs', 'client_span_attrs']) {
    if (!has(expect, key)) continue;
    const names = isObject(expect[key]) ? Object.keys(expect[key]) : [];
    // Not a matcher on the whole object: the runners disagree on its text form.
    if (names.length === 0 || names.some((k) => MATCHER_KEYS.has(k))) errs.push(`${key} must map attribute names to values or matchers`);
  }
  errs.push(...validateScopeFilter(c, isObject(c.input) ? c.input : {}, expect));
  errs.push(...validateMongo(c, isObject(c.input) ? c.input : {}, expect));
  errs.push(...validateMessaging(c, isObject(c.input) ? c.input : {}, expect));
  errs.push(...checkMatchers('expect', expect));
  const status = isObject(c.status) ? c.status : {};
  for (const lang of LANGS) if (!STATUS_RE.test(String(status[lang] ?? ''))) errs.push(`status.${lang} invalid`);
  for (const [key, val] of Object.entries(status)) {
    if (!LANGS.includes(key) && !(OVERRIDE_RE.test(key) && STATUS_RE.test(String(val)))) {
      errs.push(`status override ${JSON.stringify(key)}: ${JSON.stringify(val)} invalid`);
    }
  }
  walkRegexes(expect, (re) => {
    try {
      new RegExp(re, 'u');
    } catch (err) {
      errs.push(`regex ${JSON.stringify(re)} does not compile: ${err.message}`);
    }
  });
  return errs;
}

// ── receiver / environment ──────────────────────────────────────────────

class NeedsReceiver extends Error {}

const PLACEHOLDER_ENV = { '{receiver_ipv6}': 'FAKEOTLP_HOST_IPV6', '{receiver_tls}': 'FAKEOTLP_HOST_TLS' };

function receiver(env = process.env) {
  if (!env.FAKEOTLP_HOST) return null;
  // Specific placeholders before "{receiver}" (insertion order is the replacement order).
  return {
    '{receiver_ipv6}': env.FAKEOTLP_HOST_IPV6 ?? '',
    '{receiver_tls}': env.FAKEOTLP_HOST_TLS ?? '',
    '{receiver_ca}': env.FAKEOTLP_CA ?? '',
    '{receiver}': env.FAKEOTLP_HOST,
  };
}

function expand(value, recv) {
  if (typeof value === 'string') {
    if (!value.includes('{receiver')) return value;
    if (recv === null) throw new NeedsReceiver('FAKEOTLP_HOST');
    for (const [placeholder, variable] of Object.entries(PLACEHOLDER_ENV)) {
      if (value.includes(placeholder) && !recv[placeholder]) throw new NeedsReceiver(variable);
    }
    for (const [placeholder, real] of Object.entries(recv)) value = value.split(placeholder).join(real);
    return value;
  }
  if (Array.isArray(value)) return value.map((v) => expand(v, recv));
  if (isObject(value)) return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, expand(v, recv)]));
  return value;
}

/** Receiver addresses; records sent to other local addresses are ignored. */
async function destIps(recv) {
  const ips = new Set();
  for (const key of ['{receiver}', '{receiver_tls}', '{receiver_ipv6}']) {
    const host = recv[key].replace(/^\[|\]$/g, '');
    if (!host) continue;
    for (const { address } of await dns.promises.lookup(host, { all: true })) ips.add(address);
  }
  return [...ips].sort().join(',');
}

async function childEnv(c, recv) {
  const env = {};
  for (const [k, v] of Object.entries(process.env)) {
    if (!(k.startsWith('OTEL_') || k === 'SERVICE_NAME' || k === 'ENVIRONMENT')) env[k] = v;
  }
  env.OTEL_HELPER_METRICS_PORT = '0'; // never bind :9464 in tests; cases may override
  Object.assign(env, expand(c.env ?? {}, recv));
  if (c.kind === 'export') {
    if (recv === null) throw new NeedsReceiver('FAKEOTLP_HOST');
    env.FAKEOTLP_DEST_IPS = await destIps(recv);
  }
  return env;
}

// ── execution ───────────────────────────────────────────────────────────

function spawnDriver(caseFile, outFile, env) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [DRIVER, caseFile, outFile], { env, stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '';
    let stderr = '';
    child.stdout.setEncoding('utf8').on('data', (d) => {
      stdout += d;
    });
    child.stderr.setEncoding('utf8').on('data', (d) => {
      stderr += d;
    });
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      child.kill('SIGKILL');
    }, CHILD_TIMEOUT_MS);
    child.on('error', (err) => {
      clearTimeout(timer);
      resolve({ code: null, stdout, stderr: `${stderr}\nspawn failed: ${err.message}`, timedOut });
    });
    // Resolve on 'exit', then give the pipes a short drain: a grandchild (a
    // cluster worker, a leaked exporter process) holding them open must not
    // delay the result until 'close'.
    let done = false;
    const finish = (code, signal) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      resolve({ code: code ?? signal, stdout, stderr, timedOut });
    };
    child.on('exit', (code, signal) => {
      const drain = setTimeout(() => finish(code, signal), DRAIN_MS);
      child.on('close', () => {
        clearTimeout(drain);
        finish(code, signal);
      });
    });
  });
}

/**
 * Runs one case in a child; returns the snapshot or {_needs}/{_crash}. A
 * harness error (unexpected exception) is reported as `_crash`, not thrown.
 */
async function runCase(c, opts = {}) {
  try {
    return await runCaseUnchecked(c, opts);
  } catch (err) {
    return { _crash: `harness error: ${err?.stack ?? String(err)}` };
  }
}

async function runCaseUnchecked(c, { env = process.env } = {}) {
  // MG-D8 gate: without a MongoDB URI the case skips (fails under PARITY_REQUIRE_MONGO); the URI reaches the driver through the env.
  if (c.kind === 'mongo_command' && !env.PARITY_MONGO_URI) return { _needs_mongo: 'PARITY_MONGO_URI' };
  // MQ-D21 gate, the same rule for the messaging kinds; the address reaches the driver through the env.
  if (has(BROKER_GATES, c.kind) && !env[BROKER_GATES[c.kind].address]) return { _needs_broker: c.kind };
  const recv = receiver(env);
  let childEnvironment;
  let prepared;
  try {
    childEnvironment = await childEnv(c, recv);
    prepared = { ...c, code: expand(c.code ?? {}, recv) };
  } catch (err) {
    if (err instanceof NeedsReceiver) return { _needs: err.message };
    throw err;
  }
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'parity-'));
  try {
    const caseFile = path.join(tmp, 'case.json');
    const outFile = path.join(tmp, 'out.json');
    fs.writeFileSync(caseFile, JSON.stringify(prepared));
    const proc = await spawnDriver(caseFile, outFile, childEnvironment);
    if (!fs.existsSync(outFile)) {
      const why = proc.timedOut ? `timed out after ${CHILD_TIMEOUT_MS / 1000} s` : `rc=${proc.code}`;
      return { _crash: `driver crashed (${why}):\n${proc.stderr.slice(-3000)}` };
    }
    const snap = JSON.parse(fs.readFileSync(outFile, 'utf8'));
    const consoleText = proc.stdout + proc.stderr;
    snap.console = consoleText;
    snap.log = [snap.diagnostics ?? '', consoleText].filter(Boolean).join('\n');
    return snap;
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

// ── matching (mirrors go/parity_match_test.go and python/tests/test_parity.py) ──

const repr = (v) => (v === undefined ? '<absent>' : JSON.stringify(v));
// Text matchers apply to strings only: a present non-string value is a
// mismatch (no language-specific stringification; parity/README.md).
const TEXT_OPS = new Set(['prefix', 'regex', 'not_contains']);

function matchValue(p, want, got, present) {
  if (!isObject(want)) {
    if (!present) return [`${p}: want ${repr(want)}, got <absent>`];
    return isDeepStrictEqual(want, got) ? [] : [`${p}: want ${repr(want)}, got ${repr(got)}`];
  }
  if (!Object.keys(want).some((k) => MATCHER_KEYS.has(k))) {
    const gd = isObject(got) ? got : {};
    return Object.keys(want).sort().flatMap((k) => matchValue(`${p}.${k}`, want[k], gd[k], has(gd, k)));
  }
  const out = [];
  const s = typeof got === 'string' ? got : '';
  for (const op of Object.keys(want).sort()) {
    const arg = want[op];
    if (TEXT_OPS.has(op) && present && typeof got !== 'string') {
      out.push(`${p}: ${op} applies to strings, got ${repr(got)}`);
    } else if (op === 'absent') {
      if (arg === true && present) out.push(`${p}: want absent, got ${repr(got)}`);
      if (arg === false && !present) out.push(`${p}: want present`);
    } else if (op === 'prefix') {
      if (!present || !s.startsWith(arg)) out.push(`${p}: want prefix ${repr(arg)}, got ${repr(got)}`);
    } else if (op === 'regex') {
      let re;
      try {
        re = new RegExp(arg, 'u');
      } catch (err) {
        out.push(`${p}: bad regex ${repr(arg)}: ${err.message}`);
        continue;
      }
      if (!present || !re.test(s)) out.push(`${p}: want /${arg}/, got ${repr(s.slice(0, 300))}`);
    } else if (op === 'not_contains') {
      if (present && s.includes(arg)) out.push(`${p}: must not contain ${repr(arg)}`);
    } else if (op === 'lte' || op === 'gte') {
      if (!present || !isNumber(got) || (op === 'lte' && got > arg) || (op === 'gte' && got < arg)) {
        out.push(`${p}: want ${op} ${arg}, got ${repr(got)}`);
      }
    } else if (op === 'all') {
      for (const sub of arg) out.push(...matchValue(p, sub, got, present));
    }
  }
  return out;
}

function matchReceived(want, received) {
  const recv = isObject(received) ? received : {};
  const out = [];
  for (const sig of Object.keys(want).sort()) {
    const w = want[sig];
    const recs = Array.isArray(recv[sig]) ? recv[sig] : [];
    if (w.absent === true) {
      if (recs.length) out.push(`received.${sig}: want none, got ${JSON.stringify(recs)}`);
      continue;
    }
    if (!recs.length) {
      out.push(`received.${sig}: nothing received (all: ${JSON.stringify(recv)})`);
      continue;
    }
    recs.forEach((rec, i) => {
      for (const field of Object.keys(w).sort()) out.push(...matchValue(`received.${sig}[${i}].${field}`, w[field], rec[field], has(rec, field)));
    });
  }
  return out;
}

/** Behavior mismatches of a snapshot against a case's `expect`. */
function matchExpect(expect, snap) {
  const out = [];
  if (!has(expect, 'error') && has(snap, 'error')) out.push(`unexpected error: ${snap.error}`);
  for (const key of Object.keys(expect).sort()) {
    const want = expect[key];
    if (key === 'error') {
      if (typeof want === 'string') {
        if (!has(snap, 'error') || !String(snap.error).includes(want)) out.push(`error: want substring ${repr(want)}, got ${repr(snap.error)}`);
      } else {
        out.push(...matchValue('error', want, snap.error, has(snap, 'error')));
      }
    } else if (key === 'warning') {
      const log = snap.log ?? '';
      for (const sub of typeof want === 'string' ? [want] : want) {
        if (!log.includes(sub)) out.push(`warning: no diagnostic contains ${repr(sub)} (log: ${repr(log.slice(0, 300))})`);
      }
    } else if (key === 'warning_count') {
      const lines = (snap.diagnostics ?? '').split('\n');
      for (const sub of Object.keys(want).sort()) {
        const got = lines.filter((line) => line.includes(sub)).length;
        if (got !== want[sub]) out.push(`warning_count[${repr(sub)}]: want ${want[sub]}, got ${got}`);
      }
    } else if (key === 'received') {
      out.push(...matchReceived(want, snap.received));
    } else {
      out.push(...matchValue(key, want, snap[key], has(snap, key)));
    }
  }
  return out;
}

/**
 * Verdict of one case under its status: {ok, reason}. Fixture and adapter
 * problems fail whatever the status; only a behavior mismatch satisfies an
 * xfail; an xfail that passes fails (strict).
 */
function verdict(c, snap, { requireReceiver = Boolean(process.env.PARITY_REQUIRE_FAKEOTLP), requireMongo = Boolean(process.env.PARITY_REQUIRE_MONGO), env = process.env } = {}) {
  const errs = validateCase(c);
  if (errs.length) return { ok: false, reason: `fixture error (fails regardless of status): ${errs.join('; ')}` };
  if (has(snap, '_crash')) return { ok: false, reason: snap._crash };
  if (has(snap, '_needs')) {
    if (requireReceiver) return { ok: false, reason: `PARITY_REQUIRE_FAKEOTLP is set but ${snap._needs} is not: export cases must run` };
    return { ok: true, skip: `case needs the fake OTLP receiver (${snap._needs} unset; see testing/README.md)` };
  }
  if (has(snap, '_needs_mongo')) {
    if (requireMongo) return { ok: false, reason: `PARITY_REQUIRE_MONGO is set but ${snap._needs_mongo} is not: mongo_command cases must run` };
    return { ok: true, skip: `case needs a MongoDB replica set (${snap._needs_mongo} unset; see parity/README.md)` };
  }
  if (has(snap, '_needs_broker')) {
    const gate = BROKER_GATES[snap._needs_broker];
    if (env[gate.require]) return { ok: false, reason: `${gate.require} is set but ${gate.address} is not: ${snap._needs_broker} cases must run` };
    return { ok: true, skip: `case needs a broker (${gate.address} unset; see parity/README.md)` };
  }
  if (has(snap, 'adapter_error')) return { ok: false, reason: `adapter error (fails regardless of status): ${snap.adapter_error}` };
  if (has(snap, 'adapter_pending')) return { ok: false, reason: `adapter pending (fails unless the case is skipped): ${snap.adapter_pending}` };
  const mismatches = matchExpect(c.expect, snap);
  const status = nodeStatus(c);
  if (status.startsWith('xfail:')) {
    if (!mismatches.length) return { ok: false, reason: `unexpected pass: ${c.id} is ${status}; flip it to pass` };
    return { ok: true, xfail: mismatches.join('; ') };
  }
  if (mismatches.length) return { ok: false, reason: [`parity case ${c.id} failed:`, ...mismatches].join('\n  ') };
  return { ok: true };
}

module.exports = {
  CASES_PATH, CHILD_TIMEOUT_MS, PERMANENT_SKIPS, SCHEMA, BROKER_GATES, NeedsReceiver,
  loadCases, parseFixture, nodeStatus, pendingAtRelease, validateCase, receiver, expand, destIps, childEnv, runCase, matchExpect, verdict,
};
