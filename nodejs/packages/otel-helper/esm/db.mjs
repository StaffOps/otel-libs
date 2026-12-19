// ESM entry for `@staffops/otel-helper/internal/db` (see esm/index.mjs). Not public API.
import cjs from '../dist/db.js';

export const {
  ATTR_DB_SYSTEM,
  ATTR_DB_SYSTEM_NAME,
  CUT_MARKER,
  ENV_SEMCONV_OPT_IN,
  LEGACY_DB_SYSTEM,
  MAX_SCAN,
  MAX_TEXT,
  SCHEMA_URL,
  dbMeterProvider,
  dbTracerProvider,
  emitScopedFailureRecord,
  errorTypeOf,
  facade,
  framedStack,
  isCancellation,
  isRecording,
  legacyKeysEnabled,
  legacyKeysMode,
  optInMode,
  recordFailureWithoutSpan,
  safeText,
  withLegacyKey,
} = cjs;
