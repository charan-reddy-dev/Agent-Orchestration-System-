import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { AgentFlow } from "./AgentFlow";
import { renderRoutes } from "../test/utils";

describe("AgentFlow", () => {
  it("numbers all six stages sequentially and highlights human approval gates and loops", () => {
    renderRoutes([{ path: "/", element: <AgentFlow label="Pipeline steps" /> }], "/");
    const list = screen.getByRole("list", { name: "Pipeline steps" });
    const indices = Array.from(list.querySelectorAll(".flow-index")).map((el) => el.textContent);
    expect(indices).toEqual(["1", "2", "3", "4", "5", "6"]);

    const gates = Array.from(list.querySelectorAll(".flow-gate")).map((el) => el.textContent);
    expect(gates).toEqual(["Gate", "Gate"]);

    const loops = screen.getByLabelText("Revision and rejection feedback loops");
    expect(within(loops).getByText(/Plan rejection or revision returns to Planner/)).toBeInTheDocument();
    expect(within(loops).getByText(/Reviewer edits send report back to Writer/)).toBeInTheDocument();
  });
});
