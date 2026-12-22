/**
 * Reads of driver values the package does not type (the driver is the
 * application's dependency, never this package's): every read is guarded, so
 * a value of another shape (a later driver, a Proxy, a throwing getter) gives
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

/** The first own enumerable key of a plain document (a command), else undefined. */
export function firstKey(document: unknown): string | undefined {
  if (typeof document !== 'object' || document === null || Array.isArray(document)) return undefined;
  try {
    for (const key in document) {
      if (Object.hasOwn(document, key)) return key;
    }
  } catch {
    return undefined;
  }
  return undefined;
}

const OBJECT_TO_STRING: unknown = Reflect.get(Object.prototype, 'toString');

/**
 * A 64-bit id (a cursor id, a `txnNumber`) as its decimal text: a safe
 * integer, a bigint or a BSON `Long` (its `toString()`); undefined for
 * anything else.
 */
export function idText(value: unknown): string | undefined {
  if (typeof value === 'number') return Number.isSafeInteger(value) ? String(value) : undefined;
  if (typeof value === 'bigint') return value.toString();
  if (typeof value !== 'object' || value === null) return undefined;
  const toString = read(value, 'toString');
  if (typeof toString !== 'function' || toString === OBJECT_TO_STRING) return undefined;
  try {
    const text: unknown = (toString as (this: unknown) => unknown).call(value);
    return typeof text === 'string' && /^-?\d+$/.test(text) ? text : undefined;
  } catch {
    return undefined;
  }
}

/** A non-zero cursor id as an attribute value (a number; ids above 2^53 lose precision, recorded) and its exact text. */
export function cursorIdOf(value: unknown): { readonly text: string; readonly value: number } | undefined {
  const text = idText(value);
  if (text === undefined || /^-?0+$/.test(text)) return undefined;
  return { text, value: Number(text) };
}
