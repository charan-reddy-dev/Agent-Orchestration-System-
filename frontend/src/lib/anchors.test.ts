import { describe, expect, it } from "vitest";

import { anchorsFound, anchorsIn } from "./anchors";

describe("anchors", () => {
  it("finds figures, amounts, percentages and dates", () => {
    expect(anchorsIn("Latency fell 42% to 180 ms at 10,000 RPS on 2026-11-13, costing $1.50.")).toEqual([
      "42%",
      "180 ms",
      "10,000 RPS",
      "2026-11-13",
      "$1.50",
    ]);
    expect(anchorsIn("Raft elects a leader.")).toEqual([]);
  });

  it("checks which anchors the cited passage contains", () => {
    const { all, found } = anchorsFound("Raft needs 3 or 5 servers.", "A typical Raft cluster has five servers, or 3.");
    expect(all).toEqual(["3", "5"]);
    expect([...found]).toEqual(["3"]);
    expect([...anchorsFound("Version 3 shipped.", "Released on 2026-11-13.").found]).toEqual([]);
  });
});
