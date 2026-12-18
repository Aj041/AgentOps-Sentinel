import { describe, expect, it } from "vitest";
import { applyConfigDelta, computeConfigDiff } from "./configDiff";

describe("configDiff utilities", () => {
  it("detects added, changed, removed, nested objects, arrays, and unchanged keys", () => {
    const before = {
      version: 1,
      cache: { enabled: false, mode: "exact", ttl_s: 60 },
      tags: ["a", "b"],
      legacy_flag: true,
    };
    const after = {
      version: 1,
      cache: { enabled: true, mode: "exact", ttl_s: 120 },
      tags: ["a", "c"],
      extra_limit: 5,
    };

    const diff = computeConfigDiff(before, after);
    const byPath = Object.fromEntries(diff.map((row) => [row.path, row]));

    expect(byPath["version"].kind).toBe("unchanged");
    expect(byPath["cache.enabled"]).toMatchObject({
      kind: "changed",
      before: false,
      after: true,
    });
    expect(byPath["cache.mode"].kind).toBe("unchanged");
    expect(byPath["cache.ttl_s"]).toMatchObject({
      kind: "changed",
      before: 60,
      after: 120,
    });
    expect(byPath["tags"]).toMatchObject({
      kind: "changed",
      before: ["a", "b"],
      after: ["a", "c"],
    });
    expect(byPath["legacy_flag"]).toMatchObject({
      kind: "removed",
      before: true,
      after: undefined,
    });
    expect(byPath["extra_limit"]).toMatchObject({
      kind: "added",
      before: undefined,
      after: 5,
    });
  });

  it("deep-merges config_delta onto active config without mutating original", () => {
    const active = {
      cache: { enabled: false, mode: "exact", ttl_s: 60 },
      agent: { max_iterations: 8, token_budget: 2048 },
    };
    const proposed = applyConfigDelta(active, {
      cache: { enabled: true, ttl_s: 120 },
    });

    expect(active.cache.enabled).toBe(false);
    expect(proposed.cache).toEqual({ enabled: true, mode: "exact", ttl_s: 120 });
    expect(proposed.agent).toEqual({ max_iterations: 8, token_budget: 2048 });
  });
});
