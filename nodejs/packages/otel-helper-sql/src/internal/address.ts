/**
 * `server.address` and `server.port` of a Unix socket, on spans and points: the
 * path of the socket and no port, as Python writes them (specs/semconv-v1.45
 * SV-D8 r10 item 5). Upstream writes `localhost` and 3306 for mysql2, and the
 * directory and the port for pg.
 */
import type { Attributes, SpanOptions } from '@opentelemetry/api';
import type { Library } from './libraries';

const ADDRESS = 'server.address';
const PORT = 'server.port';

/** The mysql2 connection whose `query` or `execute` is running (upstream's span attributes do not say it is a socket). */
let connection: unknown;

type Wrapper = (original: unknown) => unknown;
type Wrap = (target: unknown, name: string, wrapper: Wrapper) => unknown;

/**
 * Keeps the connection while upstream's `query` / `execute` runs. Only
 * `InstrumentationBase._wrap`, which installs them, is overridden; the functions
 * are upstream's.
 */
export function watchMysql2Connections(instance: object): void {
  const target = instance as { _wrap: Wrap };
  const wrap = target._wrap;
  target._wrap = (object, name, wrapper) => {
    if (name !== 'query' && name !== 'execute') return wrap(object, name, wrapper);
    return wrap(object, name, (original) => {
      const patched = wrapper(original) as (...args: unknown[]) => unknown;
      return function watched(this: unknown, ...args: unknown[]): unknown {
        return during(this, () => patched.apply(this, args));
      };
    });
  };
}

function during(current: unknown, run: () => unknown): unknown {
  const previous = connection;
  connection = current;
  try {
    return run();
  } finally {
    connection = previous;
  }
}

function socketPath(library: Library, attributes: Attributes): string | undefined {
  if (library === 'mysql2') {
    const config = (connection as { readonly config?: { readonly socketPath?: unknown } } | undefined)?.config;
    return typeof config?.socketPath === 'string' && config.socketPath !== '' ? config.socketPath : undefined;
  }
  const host = attributes[ADDRESS];
  const port = attributes[PORT];
  // libpq's rule, also pg's: a host that is a path is the directory of `.s.PGSQL.<port>`.
  return typeof host === 'string' && host.startsWith('/') && typeof port === 'number' ? `${host.replace(/\/+$/, '')}/.s.PGSQL.${String(port)}` : undefined;
}

/** `options` with the socket's path and no port when the connection is a Unix socket. */
export function withSocketAddress(library: Library, options: SpanOptions | undefined): SpanOptions | undefined {
  if (options?.attributes === undefined) return options;
  const path = socketPath(library, options.attributes);
  if (path === undefined) return options;
  const attributes: Attributes = { ...options.attributes, [ADDRESS]: path };
  // eslint-disable-next-line @typescript-eslint/no-dynamic-delete -- a constant key
  delete attributes[PORT];
  return { ...options, attributes };
}
