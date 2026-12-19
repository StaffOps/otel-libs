'use strict';
// Credentials in the text of a Redis or AWS failure record (contract design
// D16, amendment of 2026-12-08). The vectors of Go (ext/otelredis/a52_test.go)
// and Python (test_a53_aws.py).
const test = require('node:test');
const assert = require('node:assert/strict');
const { CUT_MARKER, MAX_SCAN, MAX_TEXT, safeText } = require('@staffops/otel-helper/internal/db');

const same = (text) => [text, text];
const VECTORS = [
  same('The specified key does not exist.'),
  same('The security token included in the request is invalid.'),
  same('Signature expired: 20261208T000000Z is now earlier than 20261208T001500Z'),
  same('token: "98765", near: "= 98765"'),
  ['Could not connect to "https://b.example.com/k?X-Amz-Credential=s3&X-Amz-Signature=s3&x=1"', 'Could not connect to "https://b.example.com/k?X-Amz-Credential=REDACTED&X-Amz-Signature=REDACTED&x=1"'],
  ['https://b.example.com/k?X%2DAmz%2DSignature=s3&x=1', 'https://b.example.com/k?X%2DAmz%2DSignature=REDACTED&x=1'],
  ['x-amz-date:1\nx-amz-security-token:s3/s3+s3==\nhost', 'x-amz-date:1\nx-amz-security-token:REDACTED\nhost'],
  ['x-amz-security-token:s3==\\nhost', 'x-amz-security-token:REDACTED\\nhost'],
  ['Authorization=AWS4-HMAC-SHA256 Credential=s3/x, SignedHeaders=host, Signature=s3', 'Authorization=REDACTED'],
  ["header 'AWS4-HMAC-SHA256 Credential=s3/x, Signature=s3'", "header 'AWS4-HMAC-SHA256 Credential=REDACTED, Signature=REDACTED'"],
  ['{"SecretAccessKey": "s3", "SessionToken":"s3"}', '{"SecretAccessKey": "REDACTED", "SessionToken":"REDACTED"}'],
  [String.raw`{\"SecretAccessKey\": \"s3\", \"SessionToken\":\"s3\"}`, String.raw`{\"SecretAccessKey\": \"REDACTED\", \"SessionToken\":\"REDACTED\"}`],
  [String.raw`{\\\"SecretAccessKey\\\":\\\"s3\\\"}`, String.raw`{\\\"SecretAccessKey\\\":\\\"REDACTED\\\"}`],
  ['<SecretAccessKey>s3</SecretAccessKey><ns:SessionToken a="1">s3 s3', '<SecretAccessKey>REDACTED</SecretAccessKey><ns:SessionToken a="1">REDACTED'],
  ["invalid XML received. Further retries may succeed:\nb'<a>s3</a>'", 'invalid XML received. Further retries may succeed: (not shown)'],
  ['Unexpected token \'s\', "s3 "s3"" is not valid JSON', 'Unexpected token \'s\', "?" is not valid JSON'],
  ['proxy http://user:s3@s3@proxy.example.com:3128', 'proxy http://REDACTED@proxy.example.com:3128'],
  ['https://example.com/?a?X-Amz-Signature=s3', 'https://example.com/?a?X-Amz-Signature=REDACTED'],
  ['aws-secret-access-key=s3 aws-session-token: s3', 'aws-secret-access-key=REDACTED aws-session-token: REDACTED'],
  ['the secret access key: s3, the session token = s3', 'the secret access key: REDACTED, the session token = REDACTED'],
  ['{&quot;SecretAccessKey&quot;:&quot;s3&quot;,&#34;SessionToken&#34;: &#34;s3&#34;}', '{&quot;SecretAccessKey&quot;:&quot;REDACTED&quot;,&#34;SessionToken&#34;: &#34;REDACTED&#34;}'],
  ['key ASIAEXAMPLEFAKEKEY02 is not valid', 'key REDACTED is not valid'],
  ['proxy http://user:s3@proxy.example.com:3128', 'proxy http://REDACTED@proxy.example.com:3128'],
  ['x?%zz=1&amp;Signature=s3', 'x?%zz=1&amp;Signature=REDACTED'],
  same(''),
];

test('A52/A53: the text of a record has no credential, signature or signed URL parameter, and is bounded', () => {
  for (const [text, want] of VECTORS) assert.equal(safeText(text), want);
  assert.equal(safeText('x'.repeat(1_000_000)).length, MAX_TEXT + CUT_MARKER.length);
  // A URL across either limit, after a text that gets shorter: no part of its password stays.
  for (const limit of [MAX_TEXT, MAX_SCAN]) {
    for (const filler of ['a'.repeat(limit - 25), `Signature=${'a'.repeat(limit - 35)}`]) assert.ok(!safeText(`${filler} https://user:s3cr3tpassword@example.com/`).includes('s3cr3t'));
  }
  // A quoted body is dropped although the words that tell it are past the limit.
  assert.ok(!safeText(`Unexpected token, "${'s3cr3t '.repeat(MAX_TEXT / 4)}" is not valid JSON`).includes('s3cr3t'));
});

test('A52/A53: the rules take linear time', () => {
  const started = performance.now();
  for (const unit of ['"', '?a', '&a=', '://', '<SessionToken ', 'SessionToken\\', 'authorization ']) safeText(unit.repeat(MAX_SCAN));
  assert.ok(performance.now() - started < 150, `${performance.now() - started} ms`);
});
