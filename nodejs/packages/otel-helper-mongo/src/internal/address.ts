/**
 * `server.address` / `server.port` = the configured address of the client
 * (design MG-D2; owner ruling Q2; the MT6 spike): read from the
 * `MongoClient` the patched call runs on, `client.options`, which the driver
 * parses in its constructor, before any connection or DNS lookup.
 *
 * - SRV (`mongodb+srv://host`): `options.srvHost` (the driver later writes the
 *   resolved members into `options.hosts`, so the SRV host is read first).
 * - Otherwise the seed list `options.hosts` (`HostAddress`: `host` lower-cased
 *   by the driver, `port` 27017 when the string had none, or `socketPath`):
 *   one endpoint gives its host, and its port only when it is not 27017; several
 *   give the endpoints sorted and comma-joined, at most five, with their ports
 *   when one of them is not 27017 (IPv6 in brackets), and no `server.port` — Go
 *   `configuredAddress` and Python `address_from_seeds`.
 *
 * Never throws: a client of another shape gives no address.
 */
import { read } from './read';

const DEFAULT_PORT = 27017;
const MAX_ENDPOINTS = 5;

/** The configured address and, for a single endpoint on another port, the port. */
export interface ServerAddress {
  readonly address: string | undefined;
  readonly port: number | undefined;
}

const NONE: ServerAddress = Object.freeze({ address: undefined, port: undefined });

interface Endpoint {
  readonly host: string;
  readonly port: number | undefined;
  readonly socket: boolean;
}

function endpointOf(host: unknown): Endpoint | undefined {
  const socketPath = read(host, 'socketPath');
  if (typeof socketPath === 'string' && socketPath !== '') return { host: socketPath, port: undefined, socket: true };
  const name = read(host, 'host');
  if (typeof name !== 'string' || name === '') return undefined;
  const port = read(host, 'port');
  return { host: name, port: typeof port === 'number' && Number.isInteger(port) ? port : undefined, socket: false };
}

/** The address of a seed list (`HostAddress`-like values). */
export function addressFromHosts(hosts: unknown): ServerAddress {
  if (!Array.isArray(hosts)) return NONE;
  const endpoints: Endpoint[] = [];
  for (const host of hosts as unknown[]) {
    const endpoint = endpointOf(host);
    if (endpoint !== undefined) endpoints.push(endpoint);
  }
  const [only] = endpoints;
  if (only === undefined) return NONE;
  if (endpoints.length === 1) {
    return only.socket || only.port === undefined || only.port === DEFAULT_PORT ? { address: only.host, port: undefined } : { address: only.host, port: only.port };
  }
  const withPorts = endpoints.some((e) => !e.socket && e.port !== undefined && e.port !== DEFAULT_PORT);
  const names = new Set<string>();
  for (const e of endpoints) {
    if (!withPorts || e.socket) names.add(e.host);
    else names.add(e.host.includes(':') ? `[${e.host}]:${String(e.port ?? DEFAULT_PORT)}` : `${e.host}:${String(e.port ?? DEFAULT_PORT)}`);
  }
  return { address: [...names].sort().slice(0, MAX_ENDPOINTS).join(','), port: undefined };
}

/** The configured address of a `MongoClient` (`client.options`). */
export function configuredAddress(client: unknown): ServerAddress {
  const options = read(client, 'options');
  const srvHost = read(options, 'srvHost');
  if (typeof srvHost === 'string' && srvHost !== '') return { address: `mongodb+srv://${srvHost}`, port: undefined };
  return addressFromHosts(read(options, 'hosts'));
}

/** `network.peer.address` / `network.peer.port` from a driver address (`host:port`, `[v6]:port`). */
export function peerOf(address: unknown): Readonly<Record<string, string | number>> {
  if (typeof address !== 'string' || address === '') return {};
  let host = address;
  let port: number | undefined;
  const v6 = /^\[([^\]]+)\](?::(\d+))?$/.exec(address);
  if (v6 !== null) {
    host = v6[1] ?? address;
    port = v6[2] === undefined ? undefined : Number(v6[2]);
  } else {
    const at = address.lastIndexOf(':');
    if (at > 0 && /^\d+$/.test(address.slice(at + 1)) && !address.slice(0, at).includes(':')) {
      host = address.slice(0, at);
      port = Number(address.slice(at + 1));
    }
  }
  return port === undefined ? { 'network.peer.address': host } : { 'network.peer.address': host, 'network.peer.port': port };
}
