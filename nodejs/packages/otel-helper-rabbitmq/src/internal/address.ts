/**
 * The configured broker of a connection (design MQ-D6): the host and port of
 * the first argument of amqplib's `connect(url, ...)`, read the way amqplib
 * reads it (`lib/connect.js`): a URL string (`amqp://` 5672, `amqps://` 5671
 * when it has no port; IPv6 brackets dropped) or an object (`hostname`,
 * `port`, `protocol`). Never the user, password, virtual host or query, and
 * never the URL text (MQ18). The resolved peer is not used.
 */
import type { Address } from './state';
import { read } from './read';

const DEFAULT_URL = 'amqp://localhost';

function defaultPort(protocol: string): number | undefined {
  if (protocol === 'amqp:') return 5672;
  if (protocol === 'amqps:') return 5671;
  return undefined;
}

function portOf(value: unknown): number | undefined {
  const port = typeof value === 'number' ? value : typeof value === 'string' && /^\d+$/.test(value) ? Number(value) : Number.NaN;
  return Number.isInteger(port) && port > 0 && port <= 65535 ? port : undefined;
}

/** The address amqplib connects to for `url` (the `connect()` argument), or undefined when it has no host. */
export function addressOf(url: unknown): Address | undefined {
  if (typeof url === 'object' && url !== null) {
    const hostname = read(url, 'hostname');
    if (typeof hostname !== 'string' || hostname === '') return undefined;
    const protocolValue = read(url, 'protocol');
    const protocol = `${typeof protocolValue === 'string' && protocolValue !== '' ? protocolValue : 'amqp'}:`;
    const port = portOf(read(url, 'port')) ?? (protocol === 'amqp:' ? 5672 : 5671);
    return { host: hostname, port };
  }
  const text = typeof url === 'string' && url !== '' ? url : url === undefined || url === null || url === false ? DEFAULT_URL : undefined;
  if (text === undefined) return undefined;
  let parsed: URL;
  try {
    parsed = new URL(text);
  } catch {
    return undefined;
  }
  const host = parsed.hostname.replace(/^\[|\]$/g, '');
  const fallback = defaultPort(parsed.protocol);
  if (host === '' || fallback === undefined) return undefined;
  return { host, port: portOf(parsed.port) ?? fallback };
}
