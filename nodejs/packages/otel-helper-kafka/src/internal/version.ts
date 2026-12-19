/**
 * The kafkajs versions this package patches (specs/messaging-instrumentation
 * MQ-D2, task MX9): the `Kafka` class of the entry, `Kafka.prototype.producer`
 * / `consumer`, the producer's `send` / `sendBatch` / `transaction` and the
 * consumer's `run({ eachMessage })` have the same shape in kafkajs 2.0.0,
 * 2.1.0 and 2.2.4 (read 2026-12-12 from the npm tarballs; 2.2.4 is the last
 * release, 2023-02-27). A pre-release (`2.3.0-beta.3`) is not supported: its
 * patch points were never read.
 */

/** Lowest and highest supported `[major, minor]`, inclusive. */
export const SUPPORTED: readonly [readonly [number, number], readonly [number, number]] = [[2, 0], [2, 2]];

/** The range in the words of the diagnostics line and the README. */
export const SUPPORTED_TEXT = '2.0 to 2.2';

/** Whether `version` (a `package.json` version) is a release in {@link SUPPORTED}. */
export function supportedVersion(version: unknown): boolean {
  if (typeof version !== 'string') return false;
  const match = /^(\d+)\.(\d+)\.\d+$/.exec(version);
  if (match === null) return false;
  const key = Number(match[1]) * 1000 + Number(match[2]);
  const [low, high] = SUPPORTED;
  return key >= low[0] * 1000 + low[1] && key <= high[0] * 1000 + high[1];
}
