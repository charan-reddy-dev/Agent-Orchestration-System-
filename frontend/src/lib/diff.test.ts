import { describe, expect, it } from "vitest";

import { diffLines } from "./diff";

describe("diffLines", () => {
  it("keeps unchanged lines aligned and pairs an edit with its old text", () => {
    const rows = diffLines(["## A", "[c1] ran 37 times", "[c2] tested"], ["## A", "[c1] ran often", "[c2] tested"]);
    expect(rows.map((r) => r.kind)).toEqual(["same", "changed", "same"]);
    expect(rows[1]).toEqual({ kind: "changed", left: "[c1] ran 37 times", right: "[c1] ran often" });
  });

  it("reports pure additions and removals", () => {
    expect(diffLines(["a", "b"], ["a", "b", "c"]).map((r) => r.kind)).toEqual(["same", "same", "added"]);
    expect(diffLines(["a", "x", "b"], ["a", "b"]).map((r) => r.kind)).toEqual(["same", "removed", "same"]);
  });

  it("handles empty inputs", () => {
    expect(diffLines([], [])).toEqual([]);
    expect(diffLines([], ["a"])).toEqual([{ kind: "added", left: null, right: "a" }]);
  });

  it("stays bounded on very large inputs", () => {
    const big = Array.from({ length: 1000 }, (_, i) => `line ${i}`);
    const rows = diffLines(big, [...big.slice(0, 999), "changed"]);
    expect(rows).toHaveLength(1000);
    expect(rows.at(-1)?.kind).toBe("changed");
  });
});
