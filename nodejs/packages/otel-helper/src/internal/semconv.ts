/**
 * `OTEL_SEMCONV_STABILITY_OPT_IN` for the categories the helper applies itself
 * (`rpc`, `messaging`; specs/semconv-v1.45 SV-D3): one parser for the core and
 * the opt-in packages, the same rule as Go, Python and .NET.
 *
 * @internal
 */
import { asciiLower, trimWS } from './env';

/**
 * The semantic-conventions schema the helper's resource and the instruments it owns declare: the semconv
 * version the helper targets, the same literal in every language (contract
 * design D1 row "telemetry.sdk.* and the resource schema URL", 2026-10-29).
 * Bumping it is a contract change.
 */
export const SCHEMA_URL = 'https://opentelemetry.io/schemas/1.45.0';

export const ENV_SEMCONV_OPT_IN = 'OTEL_SEMCONV_STABILITY_OPT_IN';

/**
 * What the variable asks for one category: `default` (no token: the v1.45 keys
 * next to the older ones), `current` (the v1.45 keys only) or `both`
 * (`<category>/dup`, which wins over `<category>`).
 */
export type OptInMode = 'default' | 'current' | 'both';

/** The mode of `category` in `value`: a comma list, tokens trimmed with the contract set and ASCII-folded. */
export function optInMode(category: 'rpc' | 'messaging', value: string | undefined = process.env[ENV_SEMCONV_OPT_IN]): OptInMode {
  const tokens = new Set((value ?? '').split(',').map((t) => asciiLower(trimWS(t))));
  if (tokens.has(`${category}/dup`)) return 'both';
  return tokens.has(category) ? 'current' : 'default';
}
