/**
 * Pure JSON diff and delta application utilities for active vs. proposed configs.
 */

export type DiffKind = "added" | "changed" | "removed" | "unchanged";

export interface ConfigDiffRow {
  path: string;
  kind: DiffKind;
  before: unknown;
  after: unknown;
}

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

/** Deep-merge a config_delta / changes patch onto an active config without mutation. */
export function applyConfigDelta(
  active: Record<string, unknown>,
  delta: Record<string, unknown> | null | undefined
): Record<string, unknown> {
  if (!delta) {
    return structuredClone(active);
  }
  const result: Record<string, unknown> = structuredClone(active);
  for (const [key, value] of Object.entries(delta)) {
    if (isPlainObject(value) && isPlainObject(result[key])) {
      result[key] = applyConfigDelta(
        result[key] as Record<string, unknown>,
        value
      );
    } else {
      result[key] = structuredClone(value);
    }
  }
  return result;
}

function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    if (a.length !== b.length) return false;
    return a.every((item, idx) => deepEqual(item, b[idx]));
  }
  if (isPlainObject(a) && isPlainObject(b)) {
    const keysA = Object.keys(a);
    const keysB = Object.keys(b);
    if (keysA.length !== keysB.length) return false;
    return keysA.every((k) => Object.prototype.hasOwnProperty.call(b, k) && deepEqual(a[k], b[k]));
  }
  return false;
}

/** Compute a flat sorted list of leaf diff rows across nested objects and arrays. */
export function computeConfigDiff(
  before: Record<string, unknown>,
  after: Record<string, unknown>,
  prefix = ""
): ConfigDiffRow[] {
  const keys = Array.from(
    new Set([...Object.keys(before), ...Object.keys(after)])
  ).sort();
  const rows: ConfigDiffRow[] = [];

  for (const key of keys) {
    const path = prefix ? `${prefix}.${key}` : key;
    const inBefore = Object.prototype.hasOwnProperty.call(before, key);
    const inAfter = Object.prototype.hasOwnProperty.call(after, key);

    if (!inBefore && inAfter) {
      rows.push({ path, kind: "added", before: undefined, after: after[key] });
      continue;
    }
    if (inBefore && !inAfter) {
      rows.push({ path, kind: "removed", before: before[key], after: undefined });
      continue;
    }

    const bVal = before[key];
    const aVal = after[key];

    if (isPlainObject(bVal) && isPlainObject(aVal)) {
      rows.push(...computeConfigDiff(bVal, aVal, path));
      continue;
    }

    rows.push({
      path,
      kind: deepEqual(bVal, aVal) ? "unchanged" : "changed",
      before: bVal,
      after: aVal,
    });
  }

  return rows;
}
