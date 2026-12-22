/**
 * The text of a Redis failure record (contract design D16, amendment of
 * 2026-12-08, task A52). A Redis reply quotes what the client sent: the
 * arguments of an unknown command, an ACL modifier with its password, a key, a
 * consumer group. The record keeps the reply without them. The same rules and
 * test vectors in Go (`ext/otelredis` `recordtext.go`) and Python
 * (`_record_text.py`).
 */
import { CUT_MARKER, safeText } from '@staffops/otel-helper/internal/db';

/** What Redis and its search module write before an argument, and what is left of it. */
const INTROS: readonly (readonly [string, string])[] = [
  ['with args beginning with:', ' ?'], ['Unknown option given: ', '?'], [' near ', '?'], ['Unknown node ', '?'], ['node address specified: ', '?'],
];
const COMMAND_INTRO = 'unknown command ';
/** Not inside a word: `can't`. The b of a bytes literal is no word: `b'value'`. */
const OPENING_QUOTE = /(?:(?<![\p{L}\p{N}])|(?<=(?<![\p{L}\p{N}_])b))['"`]/u;
const COMMAND_NAME = /^[A-Za-z0-9_.|-]{1,64}$/;

/**
 * `text` without credentials (core `safeText`) and without the arguments the
 * server writes in it:
 *
 * - everything after one of {@link INTROS} becomes one `?`;
 * - from an opening quote (`'`, `"` or a backtick, also of a bytes literal) to
 *   the last quote of that kind, or to the end without one, becomes `'?'`: a
 *   value may hold the quote itself;
 * - the only quoted part that stays is a command name: `'get' command`,
 *   `unknown command 'FOO'`.
 */
export function safeRedisText(text: string): string {
  return safeText(text, withoutArguments);
}

function withoutArguments(text: string, cut: boolean): string {
  let rest = text;
  let marker = cut ? CUT_MARKER : '';
  for (const [intro, mark] of INTROS) {
    const at = rest.indexOf(intro);
    if (at < 0) continue;
    rest = `${rest.slice(0, at)}${intro}${mark}`;
    marker = '';
  }
  let out = '';
  for (let opening = OPENING_QUOTE.exec(rest); opening !== null; opening = OPENING_QUOTE.exec(rest)) {
    const quote = opening[0];
    const before = rest.slice(0, opening.index);
    const quoted = rest.slice(opening.index + 1);
    const end = quoted.lastIndexOf(quote);
    const value = end < 0 ? '' : quoted.slice(0, end);
    rest = end < 0 ? '' : quoted.slice(end + 1);
    const isCommand = COMMAND_NAME.test(value) && (before.endsWith(COMMAND_INTRO) || rest.startsWith(' command'));
    out += `${before}${quote}${isCommand ? value : '?'}${quote}`;
  }
  return out + rest + marker;
}
