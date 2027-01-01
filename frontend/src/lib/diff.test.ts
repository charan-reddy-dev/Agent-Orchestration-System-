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

  it("preserves unchanged lines on early and mid insertions in 1,500-line reports", () => {
    const before = Array.from({ length: 1500 }, (_, i) => `claim ${i}: verified metric ${i * 3}`);
    const after = [
      ...before.slice(0, 8),
      "inserted header line A",
      "inserted header line B",
      ...before.slice(8, 750),
      "inserted mid-report line C",
      ...before.slice(750, 1495),
      "edited final line",
      ...before.slice(1496),
    ];
    const rows = diffLines(before, after);
    const sameCount = rows.filter((r) => r.kind === "same").length;
    expect(sameCount).toBe(1499);
    expect(rows.filter((r) => r.kind === "added")).toHaveLength(3);
    expect(rows.filter((r) => r.kind === "changed")).toHaveLength(1);
    expect(rows.filter((r) => r.kind === "removed")).toHaveLength(0);
  });

  it("stays bounded and accurate when >1,000 lines change in a 5,000-line document", () => {
    const before = Array.from({ length: 5000 }, (_, i) => (i % 4 === 0 ? `old-${i}` : `shared-${i}`));
    const after = [
      "top-insert",
      ...before.map((line, i) => (i % 4 === 0 ? `new-${i}` : line)),
    ];
    const rows = diffLines(before, after);
    expect(rows.filter((r) => r.kind === "same").length).toBeGreaterThanOrEqual(3700);
  });
});
