/**
 * The instrumentation scope of the opt-in packages (specs/semconv-v1.45 SV11,
 * design SV-D11): every tracer and meter a contrib instrumentation of `-sql`,
 * `-redis` or `-aws` asks for (and the instrumentation of `-mongo`, which creates its own spans) is `StaffOps.OtelHelper.<Package>` with the
 * package version, the same names as Go and Python. The schema URL the contrib
 * asks for is kept on tracers; a package whose meters it rewrites declares the
 * semantic-conventions version it rewrites to (M3).
 *
 * The wrappers sit directly on the provider `setup()` passes (core
 * `contrib.ts`), so every other wrapper of the package still sees the contrib's
 * own request, and the provider (and a scope filter on it) sees the new name.
 * Re-scoping a re-scoped provider gives the same scope.
 *
 * @internal
 */
import type { Meter, MeterOptions, MeterProvider, Tracer, TracerOptions, TracerProvider } from '@opentelemetry/api';

/** @internal */
export const SQL_SCOPE = 'StaffOps.OtelHelper.Sql';
/** @internal */
export const REDIS_SCOPE = 'StaffOps.OtelHelper.Redis';
/** @internal */
export const AWS_SCOPE = 'StaffOps.OtelHelper.AWS';
/** @internal (specs/mongodb-instrumentation MG8, design MG-D9: spans, the duration metric and the records of `-mongo`). */
export const MONGO_SCOPE = 'StaffOps.OtelHelper.Mongo';

/** `target` with `own` members; everything else forwarded, methods bound to `target`. */
function forwarding<T extends object>(target: T, own: Partial<T>): T {
  return new Proxy(target, {
    get(t, prop) {
      if (Object.prototype.hasOwnProperty.call(own, prop)) return own[prop as keyof T];
      const value: unknown = Reflect.get(t, prop, t);
      return typeof value === 'function' ? (value as (...a: unknown[]) => unknown).bind(t) : value;
    },
  });
}

/**
 * `provider` whose tracers are `scope` / `version`, whatever name and version
 * the caller asks for; the caller's options (its schema URL) are kept.
 *
 * @internal
 */
export function rescopedTracerProvider(provider: TracerProvider, scope: string, version: string): TracerProvider {
  const getTracer = (_name: string, _version?: string, options?: TracerOptions): Tracer => provider.getTracer(scope, version, options);
  return forwarding(provider, { getTracer });
}

/**
 * `provider` whose meters are `scope` / `version`; `schemaUrl` replaces the
 * caller's schema URL when given (a package that rewrites the instruments),
 * else the caller's options are kept.
 *
 * @internal
 */
export function rescopedMeterProvider(provider: MeterProvider, scope: string, version: string, schemaUrl?: string): MeterProvider {
  const getMeter = (_name: string, _version?: string, options?: MeterOptions): Meter =>
    provider.getMeter(scope, version, schemaUrl === undefined ? options : { ...options, schemaUrl });
  return forwarding(provider, { getMeter });
}
