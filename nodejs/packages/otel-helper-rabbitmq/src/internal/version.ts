/**
 * The amqplib versions this package patches (specs/messaging-instrumentation
 * MX10): from 2.2.1 to the newest patch of 2.4, inclusive. The patch points
 * (`lib/connect.js` `connect`, `lib/connection.js` `Connection.prototype.open`
 * / `toClosed`, `lib/channel.js` `Channel.prototype.accept` / `toClosed`, and
 * in `lib/channel_model.js` and `lib/callback_model.js` the `Channel` methods
 * `publish`, `consume`, `get`, `nack`, `nackAll`, `reject`, `assertQueue` and
 * `ConfirmChannel.prototype.publish`) have the same shape in 2.0.1 and 2.4.4
 * (read 2026-12-12 from the npm tarballs), but the floor is **2.2.1**, not 2.0
 * (corrected 2026-12-12, MX10 review H2): the package always gives a confirm
 * channel its own publish callback, and before 2.2.1 amqplib's
 * `waitForConfirms()` resolved as a success after a close when every
 * outstanding message had a callback (2.0.1 `lib/channel.js`; amqplib
 * CHANGELOG v2.2.1), so the package would turn the application's lost
 * confirms into successes. 2.x is amqplib's current line (latest 2.4.4,
 * 2026-12-11); the 0.10.x and 1.x lines are not instrumented.
 */

/** Lowest supported `[major, minor, patch]`, inclusive. */
export const FLOOR: readonly [number, number, number] = [2, 2, 1];
/** Highest supported `[major, minor]`, inclusive (any patch of it). */
export const CEILING: readonly [number, number] = [2, 4];

/** The range in the words of the diagnostics line and the README. */
export const SUPPORTED_TEXT = '2.2.1 to 2.4';

/**
 * Whether `version` (a `package.json` version) is a release from {@link FLOOR}
 * to {@link CEILING}. A pre-release is not: its patch points were never read.
 */
export function supportedVersion(version: unknown): boolean {
  if (typeof version !== 'string') return false;
  const match = /^(\d+)\.(\d+)\.(\d+)$/.exec(version);
  if (match === null) return false;
  const major = Number(match[1]);
  const minor = Number(match[2]);
  const patch = Number(match[3]);
  const [lowMajor, lowMinor, lowPatch] = FLOOR;
  const [highMajor, highMinor] = CEILING;
  const atLeast = major !== lowMajor ? major > lowMajor : minor !== lowMinor ? minor > lowMinor : patch >= lowPatch;
  const atMost = major !== highMajor ? major < highMajor : minor <= highMinor;
  return atLeast && atMost;
}
