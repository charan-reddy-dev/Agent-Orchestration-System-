import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import { createQueryClient } from "../api/queryClient";
import type { OriginalityAssessment, StyleReport, StyleRewrite } from "../api/types";
import { Toaster } from "../components/toast";
import { mockFetch } from "../test/utils";
import { StylePage } from "./StylePage";

const WS = "w-orig";

function report(stockPhrases: number, cv: number): StyleReport {
  return {
    words: 48,
    sentences: 4,
    paragraphs: 1,
    mean_sentence_words: 12,
    sentence_length_cv: cv,
    paragraph_length_cv: 0.25,
    shortest_sentence: 6,
    longest_sentence: 20,
    vocabulary_mattr: 0.88,
    word_entropy_bits: 5.1,
    stock_phrases: stockPhrases,
    stock_phrases_per_1000_words: stockPhrases * 20,
    flagged: stockPhrases > 0 ? [0] : [],
    sentence_list: [
      { text: "Sample sentence one.", words: 12, phrases: stockPhrases > 0 ? ["delve into"] : [] },
    ],
    blocks: [{ kind: "paragraph", prefix: "", text: "Sample sentence one.", first_sentence: 0, sentence_count: 1 }],
  };
}

function assessment(risk: number, overlapPct: number, matchedPhrases: string[]): OriginalityAssessment {
  return {
    stylometry: {
      uniformity_risk_pct: risk,
      word_count: 48,
      confident: true,
      model_name: "L2 Logistic Regression (6 stylometric features)",
      contributions: [
        { name: "sentence_length_cv", label: "Sentence-length burstiness (CV)", value: 0.42, z_score: 0.7, weight: -1.956, log_odds_impact: -1.37 },
        { name: "vocabulary_mattr", label: "Vocabulary diversity (MATTR-50)", value: 0.88, z_score: -0.9, weight: -0.459, log_odds_impact: 0.41 },
        { name: "normalized_entropy", label: "Normalized word entropy", value: 0.96, z_score: -0.5, weight: -0.756, log_odds_impact: 0.38 },
        { name: "hapax_ratio", label: "Unique-once word ratio (hapax)", value: 0.81, z_score: -0.8, weight: -0.106, log_odds_impact: 0.08 },
        { name: "stock_phrases_per_1000_words", label: "Stock AI-cliché density (/1k words)", value: 0, z_score: -0.78, weight: 2.389, log_odds_impact: -1.86 },
        { name: "opener_repetition_rate", label: "Adjacent sentence opener repetition", value: 0, z_score: -0.27, weight: 0.505, log_odds_impact: -0.14 },
      ],
    },
    overlap: {
      overlap_pct: overlapPct,
      self_repetition_pct: 0,
      shingle_size: 5,
      unquoted_words: 42,
      matched_words: matchedPhrases.length ? 10 : 2,
      longest_match_words: matchedPhrases.length ? 7 : 0,
      sources_compared: 3,
      matched_phrases: matchedPhrases,
      flagged_sentences: matchedPhrases.length ? [0] : [],
    },
    overlap_target_pct: 8.0,
    meets_overlap_target: overlapPct < 8.0,
    methodology: "Standardized L2 Logistic Regression (6 stylometric features, CV ROC-AUC 1.00) + unquoted 5-gram extractive source-overlap containment",
  };
}

const REWRITE_RESPONSE: StyleRewrite = {
  source: "approved report v1",
  persona: "journalist",
  original: "Draft paragraph.",
  rewritten: "Paraphrased paragraph.",
  before: report(2, 0.14),
  after: report(0, 0.48),
  fact_lock: { total: 4, preserved: 4, missing: [] },
  passes: 1,
  changed_sentences: 1,
  rejected_changes: 0,
  changes: [],
  score_before: { total: 58.2, rhythm: 0.3, vocabulary: 0.85, plain: 0.6, facts: 1.0 },
  score_after: { total: 93.4, rhythm: 0.9, vocabulary: 0.88, plain: 1.0, facts: 1.0 },
  originality_before: assessment(84.6, 24.0, ["transaction poolers reject server side prepared statements"]),
  originality_after: assessment(14.3, 4.2, []),
  engine: { kind: "model", note: "rewritten by gemini-4-argon" },
};

describe("StylePage originality and run overlap", () => {
  it("renders Logistic Regression stylometry, 5-gram overlap before/after, and forwards run_id", async () => {
    const calls = mockFetch([
      { path: `/api/v1/workspaces/${WS}/uploads`, body: [] },
      { path: `/api/v1/workspaces/${WS}/ai-config`, body: { source: "demo", live: false, label: "Demo", provider: null, model: null, key_hint: null, problem: null, providers: [] } },
      { method: "POST", path: `/api/v1/workspaces/${WS}/style/rewrite`, body: REWRITE_RESPONSE },
    ]);

    const qc = createQueryClient(() => {});
    qc.setDefaultOptions({ queries: { retry: false } });
    const router = createMemoryRouter(
      [{ path: "w/:workspaceId/style", element: <StylePage /> }],
      {
        initialEntries: [
          {
            pathname: `/w/${WS}/style`,
            state: { text: "Draft paragraph.", source: "approved report v1", runId: "run-42" },
          },
        ],
      },
    );

    render(
      <QueryClientProvider client={qc}>
        <RouterProvider router={router} />
        <Toaster />
      </QueryClientProvider>,
    );

    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Measure and rewrite" }));

    const panel = await screen.findByTestId("originality-panel");
    expect(within(panel).getByTestId("overlap-pct")).toHaveTextContent("24.0% → to 4.2%");
    expect(within(panel).getByTestId("uniformity-risk")).toHaveTextContent("84.6% → to 14.3%");
    expect(within(panel).getByText("< 8% target met")).toBeInTheDocument();
    expect(within(panel).getByText("Varied natural profile")).toBeInTheDocument();
    expect(within(panel).getByText(/3 workspace\/run source\(s\) checked/)).toBeInTheDocument();
    expect(within(panel).getByRole("list", { name: "Logistic Regression feature contributions" })).toHaveTextContent(
      "Sentence-length burstiness (CV)",
    );

    const post = calls.find((c) => c.method === "POST");
    expect(post?.body).toMatchObject({ text: "Draft paragraph.", persona: "journalist", run_id: "run-42" });
  });
});
