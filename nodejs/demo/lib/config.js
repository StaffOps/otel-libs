// Environment parsing shared by the three demo apps (specs/demo-environment
// DE-D2, DE-D13). Every setting comes from the environment; passwords come
// from files (DEMO_PG_PASSWORD_FILE, DEMO_REDIS_PASSWORD_FILE) and are never
// logged or put in an error message.
'use strict';

const fs = require('node:fs');

/** Language label of this demo set: services demo-node-*, database demo_node, keys demo:node:*. */
const LANG = 'node';

/** Run id when the environment carries none (local runs). */
const DEFAULT_RUN = 'local';

/**
 * The run id: `otel_libs.run` from OTEL_RESOURCE_ATTRIBUTES (the one place the
 * demo manifests set it, DE-D2), else "local" (no separate variable, DE-D7
 * r3.4). The error messages of the scenarios carry it as run tokens (rej-, dup-, unh-<run>, DE-D8).
 */
function runId(env = process.env) {
  for (const entry of (env.OTEL_RESOURCE_ATTRIBUTES ?? '').split(',')) {
    const eq = entry.indexOf('=');
    if (eq < 0) continue;
    if (safeDecode(entry.slice(0, eq).trim()) !== 'otel_libs.run') continue;
    const value = safeDecode(entry.slice(eq + 1).trim());
    if (value !== '') return value;
  }
  return DEFAULT_RUN;
}

/** Percent-decoding as the W3C Baggage octets of OTEL_RESOURCE_ATTRIBUTES; malformed input stays as is. */
function safeDecode(text) {
  try {
    return decodeURIComponent(text);
  } catch {
    return text;
  }
}

/** The variable's trimmed value, else `fallback` (the defaults the four languages share, DE-D13). */
function envOr(env, name, fallback) {
  const value = (env[name] ?? '').trim();
  return value === '' ? fallback : value;
}

/** A required, non-empty variable; the error names the variable only. */
function requireEnv(env, name) {
  const value = (env[name] ?? '').trim();
  if (value === '') throw new Error(`${name} is not set`);
  return value;
}

/**
 * Cap of every seconds variable (DE-D7 amendment 2026-12-01): the largest
 * whole-second delay setInterval takes (2^31 - 1 ms); the four languages share it.
 */
const MAX_SECONDS = 2_147_483;
const MIN_SECONDS = 0.001;
// Plain decimal only: no sign, Infinity, NaN, hex or underscores (Number() takes several).
const DECIMAL = /^([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$/;
const DIGITS = /^[0-9]+$/;

// What the number rules trim: ASCII whitespace only, the same set in the four
// languages (String.prototype.trim would also drop U+FEFF, U+00A0, U+0085...).
const ASCII_SPACE = /^[ \t\n\v\f\r]+|[ \t\n\v\f\r]+$/g;

function asciiTrim(text) {
  return (text ?? '').replace(ASCII_SPACE, '');
}

const warned = new Set();

/** One line on standard error per variable: the name and the value used, never the value typed. */
function stderrWarn(line) {
  process.stderr.write(`demo-config: ${line}\n`);
}

function warnOnce(name, line, warn) {
  if (warned.has(name)) return;
  warned.add(name);
  warn(line);
}

/**
 * Seconds from `env[name]` (DE-D7 amendment 2026-12-01): unset or blank gives
 * `fallback`; a plain decimal of at least 0.001 is used, capped at
 * MAX_SECONDS with one warning; anything else gives `fallback` with one warning.
 */
function secondsEnv(env, name, fallback, warn = stderrWarn) {
  const raw = asciiTrim(env[name]);
  if (raw === '') return fallback;
  if (DECIMAL.test(raw)) {
    const value = Number(raw); // a well-formed overflow is Infinity: the cap takes it
    if (value > MAX_SECONDS) {
      warnOnce(name, `${name} is above the maximum of ${MAX_SECONDS} s, using ${MAX_SECONDS}`, warn);
      return MAX_SECONDS;
    }
    if (value >= MIN_SECONDS) return value;
  }
  warnOnce(name, `invalid value for ${name}, using the default ${fallback}`, warn);
  return fallback;
}

/** A TCP port (1-65535, digits only) from `env[name]`: unset or blank gives `fallback`, else `fallback` with one warning. */
function portEnv(env, name, fallback, warn = stderrWarn) {
  const raw = asciiTrim(env[name]);
  if (raw === '') return fallback;
  if (DIGITS.test(raw)) {
    const value = Number(raw);
    if (value >= 1 && value <= 65535) return value;
  }
  warnOnce(name, `invalid value for ${name}, using the default ${fallback}`, warn);
  return fallback;
}

/** Forgets the variables already warned about (tests only). */
function resetWarnings() {
  warned.clear();
}

/** `host:port` (or `[v6]:port`) split into its parts; a missing or invalid port is `defaultPort`. */
function parseHostPort(value, defaultPort, name = 'address') {
  const text = value.trim();
  let host = text;
  let portText = '';
  if (text.startsWith('[')) {
    const close = text.indexOf(']');
    if (close < 0) throw new Error(`${name} has an unclosed IPv6 bracket`);
    host = text.slice(1, close);
    const rest = text.slice(close + 1);
    if (rest !== '') {
      if (!rest.startsWith(':')) throw new Error(`${name} must be host[:port]`);
      portText = rest.slice(1);
    }
  } else {
    const colon = text.lastIndexOf(':');
    if (colon >= 0) {
      host = text.slice(0, colon);
      portText = text.slice(colon + 1);
    }
  }
  if (host === '') throw new Error(`${name} has no host`);
  // A port that is not 1-65535 digits gives the default port, as in Go and .NET (DE18).
  const port = Number(portText);
  if (!DIGITS.test(portText) || port < 1 || port > 65535) return { host, port: defaultPort };
  return { host, port };
}

/**
 * The secret in the file named by `env[name]`, read once at start-up, without
 * its trailing line break. Errors name the variable, never the content.
 */
function readSecretFile(env, name, readFile = fs.readFileSync) {
  const file = requireEnv(env, name);
  let text;
  try {
    text = readFile(file, 'utf8');
  } catch (err) {
    // The cause names the path and the errno, never the content.
    throw new Error(`${name}: cannot read the file (${err && err.code ? err.code : 'error'})`, { cause: err });
  }
  const secret = text.replace(/\r?\n$/, '');
  if (secret === '') throw new Error(`${name}: the file is empty`);
  return secret;
}

module.exports = {
  DEFAULT_RUN, LANG, MAX_SECONDS, envOr, parseHostPort, portEnv, readSecretFile, requireEnv, resetWarnings, runId, secondsEnv,
};
