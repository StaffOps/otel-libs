/**
 * Credentials in the text of a failure record (contract design D16, amendment
 * of 2026-12-08, tasks A52 and A53). An AWS error text can hold a signature, a
 * session token, a presigned URL or a response body, and so can a Redis one
 * when a credentials provider fails inside the call. The same rules and test
 * vectors in Go (`ext/otelredis` `recordtext.go`) and Python (`_record_text.py`).
 *
 * @internal
 */

/** Characters of a record's text that are kept. */
export const MAX_TEXT = 4096;
/** Characters the rules read: the cut to {@link MAX_TEXT} is after the masking. */
export const MAX_SCAN = 4 * MAX_TEXT;
export const CUT_MARKER = '... (cut by otel-helper)';

/** The query parameters of the contract's URL redaction (A28), which match after percent-decoding. */
const QUERY_NAMES: ReadonlySet<string> = new Set([
  'sig', 'Signature', 'AWSAccessKeyId', 'X-Goog-Signature', 'X-Amz-Signature', 'X-Amz-Credential', 'X-Amz-Security-Token', 'access_token',
  'X-Goog-Credential', 'GoogleAccessId',
]);
/** The name is bounded: without it a text of `?` takes quadratic time. */
const QUERY_PARAM = /(?<=[?&])(amp;)?([^=&?\s'"#)]{1,128})=[^&\s'"#)]*/g;

const NAMES = [
  ...[...QUERY_NAMES].filter((name) => name !== 'sig'), 'Credential', '(?:aws[_ -]?)?secret[_ -]?access[_ -]?key', '(?:aws[_ -]?)?session[_ -]?token',
  'security[_ -]?token',
].sort((a, b) => b.length - a.length).join('|');
/** Around a JSON name and value, escaped any number of times or as HTML: `"`, `\"`, `\\\"`, `&quot;`. */
const QUOTE = String.raw`(?:\\*["']|&quot;|&#34;)?`;

const RULES: readonly (readonly [RegExp, string])[] = [
  // A response body the SDK quotes, to the end.
  [/(Further retries may succeed:|Deserialization error for body:|Unable to parse datetime value:).*/s, '$1 (not shown)'],
  // An Authorization header, to the end of its line or quote.
  [new RegExp(String.raw`(authorization${QUOTE}\s*[:=]\s*${QUOTE})[^"'\\\r\n]+`, 'gi'), '$1REDACTED'],
  // name=value, name: value (a canonical request), JSON and escaped JSON.
  [new RegExp(String.raw`(?<![A-Za-z0-9])(${NAMES})(${QUOTE}\s*[:=]\s*${QUOTE})[^\s"'&,;<>()\\]+`, 'gi'), '$1$2REDACTED'],
  // XML.
  [new RegExp(String.raw`(<(?:[A-Za-z0-9_]+:)?(?:${NAMES})(?:\s[^<>]*)?>)[^<]+`, 'gi'), '$1REDACTED'],
  // An access key id.
  [/(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{8,}/g, 'REDACTED'],
  // The user and password of a URL: to the last @ of its authority.
  [/(:\/\/)[^/\s"']*@/g, '$1REDACTED@'],
];
/** A URL the scan limit cut inside its authority. */
const CUT_AUTHORITY = /(:\/\/)[^/\s"']*$/;

function decoded(name: string): string {
  try {
    return decodeURIComponent(name);
  } catch {
    return name;
  }
}

/**
 * At most {@link MAX_TEXT} characters of `text` without credentials,
 * signatures, session tokens, signed URL parameters and quoted response bodies,
 * after `clean` (the rules of a package), with {@link CUT_MARKER} when it was longer.
 */
export function safeText(text: string, clean: (masked: string, cut: boolean) => string = (masked, cut) => (cut ? masked + CUT_MARKER : masked)): string {
  const cut = text.length > MAX_SCAN;
  let out = text.slice(0, MAX_SCAN).replace(QUERY_PARAM, (match, amp: string | undefined, name: string) => (QUERY_NAMES.has(decoded(name)) ? `${amp ?? ''}${name}=REDACTED` : match));
  const first = out.indexOf('"');
  const last = out.lastIndexOf('" is not valid JSON');
  if (first < last) out = `${out.slice(0, first)}"?${out.slice(last)}`; // a body V8 quotes, which may hold quotes
  for (const [pattern, replacement] of RULES) out = out.replace(pattern, replacement);
  if (cut) out = out.replace(CUT_AUTHORITY, '$1REDACTED');
  return clean(out.slice(0, MAX_TEXT), cut || out.length > MAX_TEXT);
}
