/**
 * The query of the URL attributes on HTTP spans: which values are redacted
 * (contract D1 "URL query redaction", tasks A28 and A30) and how long it may be
 * (design D1, amendment of 2026-12-09, task A69).
 *
 * A client chooses the query and a proxy forwards it, and recording it makes it
 * longer: `URLSearchParams` percent-encodes it again. `URLSearchParams` also
 * takes quadratic time for names without `=` on Node.js 24 and 26 (1 MB of `a&`:
 * seconds), and instrumentation-http runs it on every query.
 *
 * @internal
 */
import type { Attributes, Tracer, TracerProvider } from '@opentelemetry/api';
import { reportContained } from './diagnostics';
import { forwardingProxy } from './exception-detail';

/**
 * Query parameters whose values are written as `REDACTED`:
 * instrumentation-http's default (`internal-types.cjs`
 * DEFAULT_QUERY_STRINGS_TO_REDACT, 0.300: the first seven) plus, since A30
 * (2026-11-05), the OAuth 2.0 bearer token in a query (`access_token`, RFC
 * 6750 section 2.3) and the Google Cloud Storage signed-URL credential
 * (`X-Goog-Credential`, V4; `GoogleAccessId`, V2) — the same list in Go and
 * Python. Passed to instrumentation-http as `redactedQueryParams` (clients)
 * and `redactedQueryParamsServer` (`url.query` of server spans), and used by
 * the undici hook and for a long query.
 */
export const REDACTED_QUERY_PARAMS: readonly string[] = Object.freeze([
  'sig',
  'Signature',
  'AWSAccessKeyId',
  'X-Goog-Signature',
  'X-Amz-Signature',
  'X-Amz-Credential',
  'X-Amz-Security-Token',
  'access_token',
  'X-Goog-Credential',
  'GoogleAccessId',
]);
export const REDACTED = 'REDACTED';
const LISTED: ReadonlySet<string> = new Set(REDACTED_QUERY_PARAMS);
/** Longer than any listed name with every character percent-encoded. */
const MAX_LISTED = 64;

/** Bytes (UTF-8) of a recorded query, without its `?`; the same in every language. */
export const MAX_QUERY = 2048;

/** One part as `URLSearchParams` reads it: a leading `?` is dropped only from the first part of a query. */
function parsed(part: string, first: boolean): URLSearchParams {
  return new URLSearchParams(first ? part : `&${part}`);
}

/** The listed name of `part`, else undefined. */
function listedName(part: string, first: boolean): string | undefined {
  const eq = part.indexOf('=');
  const key = eq < 0 ? part : part.slice(0, eq);
  if (key.length > MAX_LISTED) return undefined;
  const name = /[%+?]/.test(key) ? parsed(key, first).keys().next().value : key;
  return name !== undefined && LISTED.has(name) ? name : undefined;
}

/**
 * `query` with at most {@link MAX_QUERY} bytes. With `serialize`, as
 * `URLSearchParams` writes it after `set(name, 'REDACTED')` for each listed
 * name: a repeated one is written once, an empty part not at all. Without it
 * every part stays as written, and the result is undefined when one has a
 * listed name.
 *
 * One last `REDACTED` stands for the parts that do not fit, which are not read,
 * so the cut is never inside a parameter. At most `MAX_QUERY + 1` parts are read,
 * also when they give no output.
 */
function bounded(query: string, serialize: boolean): string | undefined {
  const out: string[] = [];
  const seen = new Set<string>();
  let size = -1; // bytes of out.join('&')
  let kept = 0; // how many parts leave room for the closing one
  let start = 0;
  for (let read = 0; start >= 0; read++) {
    const end = query.indexOf('&', start);
    const part = end < 0 ? query.slice(start) : query.slice(start, end);
    start = end < 0 ? -1 : end + 1;
    const name = listedName(part, read === 0);
    let text = part;
    if (name !== undefined) {
      if (!serialize) return undefined;
      text = seen.has(name) ? '' : `${name}=${REDACTED}`;
      seen.add(name);
    } else if (serialize && part.length <= 3 * MAX_QUERY) {
      text = parsed(part, read === 0).toString(); // at least a third as long: a longer part never fits
    }
    if (text !== '' || !serialize) {
      out.push(text);
      size += 1 + Buffer.byteLength(text);
    }
    if (size > MAX_QUERY || (read >= MAX_QUERY && start >= 0)) {
      out.splice(kept, out.length, REDACTED);
      break;
    }
    if (size + 1 + REDACTED.length <= MAX_QUERY) kept = out.length;
  }
  return out.join('&');
}

/**
 * A query (no leading `?`) with the {@link REDACTED_QUERY_PARAMS} values
 * replaced, as instrumentation-http does, and bounded. As written unless one of
 * the names is present: re-serializing would rewrite it (`flag` → `flag=`,
 * `%20` → `+`). A name behind the cut of the query as written is not looked for.
 */
export function redactQuery(query: string): string {
  return bounded(query, false) ?? bounded(query, true) ?? REDACTED;
}

const URL_SCHEME = /^[A-Za-z][A-Za-z0-9+.-]*:\/\//;

/**
 * What a URL records when its redaction failed (coordinator decision
 * 2026-12-09, task A70): nothing of its query. Scheme, host, port and path
 * (no userinfo, no fragment), then `?REDACTED` when it had a query. Anything this cannot take apart is
 * {@link REDACTED} as a whole. Uses none of the redaction functions, which
 * are what failed. Never throws.
 */
export function closedUrl(url: unknown): string {
  try {
    if (typeof url !== 'string') return REDACTED;
    const q = url.indexOf('?');
    const h = url.indexOf('#');
    const cut = q < 0 ? h : h < 0 ? q : Math.min(q, h);
    const before = cut < 0 ? url : url.slice(0, cut);
    const suffix = q >= 0 && (h < 0 || q < h) ? `?${REDACTED}` : '';
    const scheme = URL_SCHEME.exec(before);
    if (scheme === null) return REDACTED;
    const after = before.slice(scheme[0].length);
    const slash = after.indexOf('/');
    const authority = slash < 0 ? after : after.slice(0, slash);
    const host = authority.slice(authority.lastIndexOf('@') + 1);
    return `${scheme[0]}${host}${slash < 0 ? '' : after.slice(slash)}${suffix}`;
  } catch {
    return REDACTED;
  }
}

/**
 * Start attributes after a failed redaction: `url.full` through
 * {@link closedUrl}, `url.query` {@link REDACTED}; every other key as given.
 * Each key is read on its own: a URL key that cannot be read is
 * {@link REDACTED}, another key that cannot be read is left out. Never throws.
 */
export function closedAttributes(attributes: Attributes): Attributes {
  const out: Attributes = {};
  let keys: string[];
  try {
    keys = Object.keys(attributes);
  } catch {
    return { 'url.full': REDACTED };
  }
  for (const key of keys) {
    let value: Attributes[string];
    try {
      value = attributes[key];
    } catch {
      if (key === 'url.full' || key === 'url.query') out[key] = REDACTED;
      continue;
    }
    if (key === 'url.full') out[key] = closedUrl(value);
    else if (key === 'url.query') out[key] = value === undefined ? undefined : REDACTED;
    else out[key] = value;
  }
  return out;
}

/** A long query taken from what instrumentation-http reads, until its span starts. */
let taken: { readonly query: string; readonly restore: () => void } | undefined;

/**
 * instrumentation-http's `startIncomingSpanHook` (`request.url`) and
 * `startOutgoingSpanHook` (`path` of its own copy of the options), which run just
 * before it collects the attributes: takes a query above {@link MAX_QUERY} off the URL, so
 * the instrumentation does not parse it. {@link boundTracerProvider} puts it back
 * in the same synchronous step, when the span starts, before anything else runs.
 */
export function takeLongQuery<K extends string>(holder: Partial<Record<K, string | null | undefined>>, key: K): void {
  // Left over only if the instrumentation failed before it started the span.
  taken?.restore();
  taken = undefined;
  const url = holder[key];
  if (typeof url !== 'string' || url.length <= MAX_QUERY) return;
  const at = url.indexOf('?');
  const hash = url.indexOf('#');
  if (at < 0) return;
  const raw = hash < 0 ? url.slice(at + 1) : url.slice(at + 1, hash); // empty for a "?" in the fragment
  if (raw.length <= MAX_QUERY) return;
  const query = bounded(raw, true) ?? REDACTED;
  holder[key] = url.slice(0, at + 1);
  taken = {
    query,
    restore: () => {
      holder[key] = url;
    },
  };
}

/** The start attributes of an instrumentation-http span with a bounded query, after {@link takeLongQuery} is undone. */
function boundAttributes(attributes: Attributes | undefined): Attributes | undefined {
  const long = taken;
  taken = undefined;
  long?.restore();
  if (attributes === undefined) return undefined;
  const out: Attributes = { ...attributes };
  const { 'url.full': full, 'url.query': query } = attributes;
  if (typeof full === 'string') {
    const at = full.indexOf('?');
    if (at >= 0) out['url.full'] = full.slice(0, at + 1) + (long?.query ?? redactQuery(full.slice(at + 1)));
  } else if (long !== undefined) {
    out['url.query'] = long.query;
  } else if (typeof query === 'string') {
    out['url.query'] = redactQuery(query);
  }
  return out;
}

/** `provider` for instrumentation-http: its spans start with {@link boundAttributes}. */
export function boundTracerProvider(provider: TracerProvider): TracerProvider {
  const options = <T>(value: T): T => {
    // Always called, also without options: it puts a taken query back, first. It runs inside the server's
    // 'request' emit: a failure here leaves the options as they are and is reported, never thrown.
    try {
      const given = value as { attributes?: Attributes } | undefined;
      const attributes = boundAttributes(given?.attributes);
      return attributes === undefined ? value : { ...value, attributes };
    } catch (err) {
      try {
        taken?.restore();
      } catch {
        // the URL is put back by boundAttributes before anything else; nothing more to do
      }
      taken = undefined;
      // Fail closed (coordinator decision 2026-12-09, task A70): no part of the query is recorded.
      reportContained('url-query:bound', err, 'the query of an HTTP span could not be bounded; it is recorded as REDACTED');
      try {
        const given = value as { attributes?: Attributes } | undefined;
        const attributes = given?.attributes;
        return attributes === undefined ? value : { ...value, attributes: closedAttributes(attributes) };
      } catch {
        // Options that cannot even be copied: none of theirs is passed on, only a closed url.full.
        return { attributes: { 'url.full': REDACTED } } as T;
      }
    }
  };
  const getTracer = (...args: Parameters<TracerProvider['getTracer']>): Tracer => {
    const tracer = provider.getTracer(...args);
    const startSpan: Tracer['startSpan'] = (name, value, ctx) => tracer.startSpan(name, options(value), ctx);
    const startActiveSpan = (name: string, ...rest: unknown[]): unknown => {
      // (name, fn) | (name, options, fn) | (name, options, context, fn).
      const first = options(rest.length > 1 ? rest[0] : undefined);
      const next = rest.length > 1 ? [first, ...rest.slice(1)] : rest;
      return (tracer as unknown as { startActiveSpan(...a: unknown[]): unknown }).startActiveSpan(name, ...next);
    };
    return forwardingProxy(tracer, { startSpan, startActiveSpan });
  };
  return forwardingProxy(provider, { getTracer });
}
