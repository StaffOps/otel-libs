/**
 * The length rule of every helper failure text (contract design D15,
 * amendment of 2026-12-09, task A71). One rule in Go, Python, Node.js and
 * .NET: mask first, with the masking that already applies to the text (none
 * for the application's own text, ADR-014); a rule that scans reads at most
 * {@link MAX_SCAN} characters; then cut to {@link MAX_TEXT} characters (UTF-16
 * code units) with {@link CUT_MARKER}, never inside a surrogate pair or a
 * percent escape. The cut gives its own output back.
 *
 * @internal
 */

/** Characters of a failure text that are kept: a record's body and `exception.message`. */
export const MAX_TEXT = 4096;
/** Characters a masking rule reads: the cut to {@link MAX_TEXT} is after the masking. */
export const MAX_SCAN = 4 * MAX_TEXT;
/** Ends a cut text (the A52 marker). */
export const CUT_MARKER = '... (cut by otel-helper)';

/** Where a cut of `text` to `limit` characters ends: never inside a surrogate pair or a percent escape. */
export function cutEnd(text: string, limit: number): number {
  let end = Math.min(limit, text.length);
  if (end >= text.length) return end;
  const last = text.charCodeAt(end - 1);
  if (end >= 1 && last >= 0xd800 && last <= 0xdbff) end -= 1;
  // Until no `%` is among the last two code units kept (`%%` leaves none; review L5).
  while (end >= 1 && (text[end - 1] === '%' || (end >= 2 && text[end - 2] === '%'))) end -= text[end - 1] === '%' ? 1 : 2;
  return end;
}

/**
 * `text` with at most `limit` characters, then {@link CUT_MARKER} when it was
 * longer (or `cut`: it already is the start of a longer one). A text that
 * already is the output of this rule (the marker after at most `limit`
 * characters) is kept, so a second pass changes nothing. Reads at most
 * `limit` + a few characters. Not a string: returned as it is.
 */
export function cutText(text: string, limit: number = MAX_TEXT, cut = false): string {
  if (typeof text !== 'string') return text;
  if (text.length <= limit) return cut && !text.endsWith(CUT_MARKER) ? text + CUT_MARKER : text;
  if (text.length <= limit + CUT_MARKER.length && text.endsWith(CUT_MARKER)) return text;
  return text.slice(0, cutEnd(text, limit)) + CUT_MARKER;
}

/** A frame of a V8 stack; a line of the message can only look like one. */
const FRAME = /^\s+at .*(?::\d+:\d+\)?|<anonymous>\)?|native\)?|\(index \d+\))$/;
/** Longest frames of `cleanedExceptionRecord` (failure.ts) (characters); with the text it stays near the 12 KiB of Go and Python. */
export const MAX_FRAMES = 8 << 10;
/** The line that stands for frames left out. */
export const ELIDED = '    ...frames elided by otel-helper...';

/** The frames of `stack`, without its message (looked for as {@link findMessage} does). */
export function framesOf(stack: string, message: string): string[] {
  const at = message === '' ? -1 : findMessage(stack, message);
  const lines = (at < 0 ? stack : stack.slice(at + message.length)).split('\n').slice(1);
  const first = lines.findLastIndex((line) => !FRAME.test(line) && line.trim() !== '') + 1;
  return lines.slice(first).filter((line) => line.trim() !== '');
}

/** Longest stack kept as written (characters): the 12 KiB of Go and Python (task A71). */
export const MAX_STACK = 12 << 10;
/** Characters of the message's start looked for, in the first `4 × PROBE` of the stack. */
const PROBE = 256;

/**
 * Where `message` starts in `stack`, looked for near the start only (V8 writes
 * `name: message` first) and compared once: linear work on any input (review L4).
 */
function findMessage(stack: string, message: string): number {
  const at = stack.slice(0, 4 * PROBE).indexOf(message.slice(0, PROBE));
  return at >= 0 && stack.startsWith(message, at) ? at : -1;
}

/**
 * `stack` when it has at most {@link MAX_STACK} characters; else its header
 * (what comes before the message, and the message, each cut by
 * {@link cutText}) and its frames, at most {@link MAX_FRAMES} long, then one
 * elided line (design D15, amendment 2026-12-09, task A71). The work is linear.
 */
export function boundStack(stack: string, message: string): string {
  if (stack.length <= MAX_STACK) return stack;
  const at = message === '' ? -1 : findMessage(stack, message);
  const header = at < 0 ? cutText(stack.split('\n', 1)[0] ?? '') : cutText(stack.slice(0, at)) + cutText(message);
  const kept = [header];
  let size = 0;
  for (const frame of framesOf(stack, at < 0 ? '' : message)) {
    size += frame.length + 1;
    if (size > MAX_FRAMES) {
      kept.push(ELIDED);
      break;
    }
    kept.push(frame);
  }
  return kept.join('\n');
}
