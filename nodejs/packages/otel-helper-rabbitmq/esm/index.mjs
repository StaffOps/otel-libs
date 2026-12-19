// ESM entry: re-exports the CommonJS implementation (design D-JS10). Keep the
// names in sync with src/index.ts; test/esm.test.mjs fails on drift.
import cjs from '../dist/index.js';

export const {
  VERSION, rabbitmqInstrumentation, registerQueueDepth, storeContext, withOutbox, withProcessSpan, withSendLinks, withSendTemplate,
} = cjs;
