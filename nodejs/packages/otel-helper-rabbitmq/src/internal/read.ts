/**
 * Reads of amqplib values the package does not type (amqplib is the
 * application's dependency, never this package's): every read is guarded, so
 * a value of another shape (a later release, a Proxy, a throwing getter) gives
 * `undefined` and never an error in the instrumented call.
 */

/** `value[key]` when `value` is an object or a function, else undefined; a throwing getter gives undefined. */
export function read(value: unknown, key: PropertyKey): unknown {
  if ((typeof value !== 'object' && typeof value !== 'function') || value === null) return undefined;
  try {
    return (value as Record<PropertyKey, unknown>)[key];
  } catch {
    return undefined;
  }
}

/** `read(value, key)` when it is a non-empty string, else undefined. */
export function readText(value: unknown, key: PropertyKey): string | undefined {
  const text = read(value, key);
  return typeof text === 'string' && text !== '' ? text : undefined;
}

/** `read(value, key)` when it is a string (empty included), else `''`. */
export function readString(value: unknown, key: PropertyKey): string {
  const text = read(value, key);
  return typeof text === 'string' ? text : '';
}

/** Whether `value` is an object (or a function) that can key a WeakMap. */
export function isKey(value: unknown): value is object {
  return (typeof value === 'object' && value !== null) || typeof value === 'function';
}

/** Whether `value` is a thenable (a promise the call returned). */
export function isThenable(value: unknown): value is PromiseLike<unknown> {
  return isKey(value) && typeof read(value, 'then') === 'function';
}
