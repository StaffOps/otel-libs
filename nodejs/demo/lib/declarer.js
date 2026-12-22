// One declaration loop per broker and process (specs/messaging-instrumentation
// MQ-D25 item 2): the topology is declared at start, again after a reconnect or an
// unknown-topic error (`invalidate()`), with backoff; "already exists" is the
// declare function's success. Readiness is latched: once one declaration
// succeeded, a later outage does not make the process unready.
'use strict';

const { BACKOFF_INITIAL_MS, nextBackoff, sleep } = require('./bounds');
const { errorTypeOf } = require('./failure');

/**
 * @param {object} deps
 *   `{ system, declare() -> Promise, log, pause = sleep, initialMs = BACKOFF_INITIAL_MS, isStopping = () => false }`
 * @returns `{ ensure(), invalidate(), declared(), ready() }`: `ensure()` resolves once the topology is
 *   declared (at once when it is), shared by concurrent callers, false when stopping; `invalidate()`
 *   makes the next `ensure()` declare again; `ready()` is the latch.
 */
function createDeclarer(deps) {
  const { system, declare, log, pause = sleep, initialMs = BACKOFF_INITIAL_MS, isStopping = () => false } = deps;
  let current = false; // declared since the last invalidate()
  let latched = false;
  let loop;

  async function run() {
    let delay = initialMs;
    for (let attempt = 1; !isStopping(); attempt += 1) {
      try {
        await declare();
        current = true;
        if (!latched) log.info({ 'messaging.system.name': system, attempt }, 'messaging topology declared');
        latched = true;
        return true;
      } catch (err) {
        if (attempt === 1 || attempt % 10 === 0) {
          log.warn({ 'messaging.system.name': system, attempt, 'error.type': errorTypeOf(err) }, 'messaging topology not declared, retrying');
        }
        await pause(delay);
        delay = nextBackoff(delay);
      }
    }
    return false;
  }

  function ensure() {
    if (current) return Promise.resolve(true);
    if (loop === undefined) loop = run().finally(() => { loop = undefined; });
    return loop;
  }

  return {
    ensure,
    invalidate: () => { current = false; },
    declared: () => current,
    ready: () => latched,
  };
}

module.exports = { createDeclarer };
