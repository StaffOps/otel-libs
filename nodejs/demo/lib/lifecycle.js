// Process stop of the three demo apps (specs/demo-environment DE-D7 amendment
// 2026-12-01 (5), task DE19 (d)): SIGTERM and SIGINT both call one idempotent
// stop, which drains the app once and then exits.
'use strict';

const { errorTypeOf } = require('./failure');

/** Reports a failed drain on standard error: the error's type only. */
function reportDrainError(err) {
  process.stderr.write(`telemetry shutdown incomplete: ${errorTypeOf(err)}\n`);
}

/**
 * `stop(exitCode = 0)` runs `drain()` once, reports a rejection through
 * `onError`, then calls `exit(exitCode)`. It returns the completion promise on
 * the first call and `undefined` on later ones (a second signal is ignored).
 */
function createStopper({ drain, exit = (code) => process.exit(code), onError = reportDrainError }) {
  let stopping = false;
  function stop(exitCode = 0) {
    if (stopping) return undefined;
    stopping = true;
    return Promise.resolve()
      .then(() => drain())
      .catch(onError)
      .finally(() => exit(exitCode));
  }
  return { stop, isStopping: () => stopping };
}

/** SIGTERM (Kubernetes) and SIGINT (a terminal) both stop the app, once each. */
function onStopSignals(stop, proc = process) {
  proc.once('SIGTERM', () => stop());
  proc.once('SIGINT', () => stop());
}

module.exports = { createStopper, onStopSignals, reportDrainError };
