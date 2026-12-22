/**
 * Adds a patch of the helper to the module definitions of a contrib
 * instrumentation: it runs after the contrib's own, for CommonJS and ES
 * modules, and is undone with it.
 */

type Exports = Record<string, unknown>;
export interface Definition {
  readonly name: string;
  readonly files?: readonly Definition[];
  patch?: (exports: Exports, version?: string) => Exports;
  unpatch?: (exports?: Exports, version?: string) => void;
}

type Method = (this: never, ...args: never[]) => unknown;

/** `holder[name]` replaced by `wrap` of it, once; returns what puts it back, or undefined without such a method. */
export function wrapMethod<F extends Method>(holder: object | undefined, name: string, wrap: (original: F) => F): (() => void) | undefined {
  const target = holder as Record<string, unknown> | undefined;
  const original = target?.[name];
  if (target === undefined || typeof original !== 'function') return undefined;
  const wrapped = wrap(original as F);
  target[name] = wrapped;
  return () => {
    if (target[name] === wrapped) target[name] = original;
  };
}

/**
 * Runs `patch` on the exports of the definition whose name matches; it returns
 * its undo functions. Neither it nor the contrib's own patch runs for a version
 * `applies` rejects. False: no such definition.
 */
export function extendDefinition(
  definitions: readonly Definition[],
  matches: (name: string) => boolean,
  patch: (exports: Exports, version: string | undefined) => readonly ((() => void) | undefined)[],
  applies: (version: string | undefined) => boolean = () => true,
): boolean {
  let found = false;
  for (const definition of definitions.flatMap((d) => [d, ...(d.files ?? [])])) {
    if (!matches(definition.name)) continue;
    found = true;
    const { patch: original, unpatch } = definition;
    const undo = new Map<unknown, readonly ((() => void) | undefined)[]>();
    const restore = (key: unknown): void => {
      for (const f of undo.get(key) ?? []) f?.();
      undo.delete(key);
    };
    definition.patch = (exports, version) => {
      if (!applies(version)) return exports;
      const result = original === undefined ? exports : original(exports, version);
      restore(exports);
      undo.set(exports, patch(result, version));
      return result;
    };
    definition.unpatch = (exports, version) => {
      restore(exports);
      unpatch?.(exports, version);
    };
  }
  return found;
}
