import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Outlet } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { Me } from "../api/types";
import { mockFetch, renderRoutes } from "../test/utils";
import { UploadsPage } from "./UploadsPage";

const WS = "11111111-1111-1111-1111-111111111111";
const me: Me = {
  user_id: "u1", email: "a@example.test", display_name: "Ana", csrf_token: "csrf",
  memberships: [{ workspace_id: WS, workspace_name: "Team", role: "analyst" }],
  deployment: { environment: "test", agent_mode: "fake" },
  is_platform_admin: false, can_create_workspace: true,
};

const doc = {
  id: "d1", filename: "whitepaper.pdf", title: "Whitepaper", media_type: "application/pdf", size_bytes: 2048,
  sha256: "a".repeat(64), pages: 2, text_chars: 60, chunks: 2, uploaded_by: "Ana", uploaded_by_id: "u1",
  created_at: "2026-10-15T10:00:00Z",
};

const sampleAnalysis = {
  upload_id: "d1",
  filename: "whitepaper.pdf",
  title: "Whitepaper",
  pages: 2,
  text_chars: 60,
  words_analyzed: 42,
  prose_sentences: 3,
  non_prose_lines_skipped: 1,
  analyzed_at: "2027-01-02T10:00:00Z",
  disclaimer: "Stylometric ML estimates are decision-support signals, not proof of authorship.",
  originality: {
    stylometry: {
      uniformity_risk_pct: 62.4,
      word_count: 42,
      confident: true,
      model_name: "Calibrated 3-Model Ensemble (LR + Gaussian NB + Bigram MNB)",
      contributions: [],
      ai_flagged_pct: 58.2,
      prose_sentences: 3,
      non_prose_lines_skipped: 1,
      ensemble_models: [
        { model_id: "ensemble", label: "Soft-Voting Ensemble", probability_pct: 62.4, cv_accuracy: 98.6, cv_f1: 98.6, cv_roc_auc: 0.9992, cv_brier: 0.012 },
      ],
      sentence_scores: [
        { index: 0, text: "This study presents a scalable platform designed to optimize workflows.", words: 10, ai_score_pct: 74.1, ai_flagged: true, plagiarized: true, matched_source: "prior.pdf", reasons: ["passive/hedge: is designed to"] },
      ],
    },
    overlap: {
      overlap_pct: 12.5,
      self_repetition_pct: 2.0,
      shingle_size: 5,
      unquoted_words: 40,
      matched_words: 5,
      longest_match_words: 5,
      sources_compared: 1,
      matched_phrases: ["scalable platform designed to optimize"],
      flagged_sentences: [0],
      tfidf_similarity_pct: 31.4,
      max_trigram_jaccard_pct: 14.2,
      source_matches: [
        { source_label: "prior.pdf", source_kind: "upload", exact_overlap_pct: 12.5, tfidf_cosine_pct: 31.4, trigram_jaccard_pct: 14.2, longest_match_words: 5, matched_phrases: ["scalable platform designed to optimize"] },
      ],
    },
    overlap_target_pct: 8.0,
    meets_overlap_target: false,
    methodology: "Calibrated 3-model ensemble + 5-gram exact & TF-IDF cosine similarity",
  },
};

describe("UploadsPage", () => {
  it("uploads a file as multipart with the CSRF token and auto-opens its AI & plagiarism report", async () => {
    const requests: { method: string; url: string; body: unknown; headers: Record<string, string> }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      requests.push({ method: init?.method ?? "GET", url: u, body: init?.body, headers: init?.headers as Record<string, string> });
      if (u.endsWith("/uploads/d1/analysis")) return new Response(JSON.stringify(sampleAnalysis), { status: 200 });
      if (init?.method === "POST") {
        const uploadedName = (init.body as FormData).get("file") as File | null;
        if (uploadedName?.name === "secret.pdf") {
          return new Response(JSON.stringify({ error: { code: "unreadable_document", message: "Document rejected: encrypted pdf" } }), { status: 422 });
        }
        return new Response(JSON.stringify(doc), { status: 201 });
      }
      const list = requests.some((r) => r.method === "POST" && r.body instanceof FormData && ((r.body.get("file") as File | null)?.name === "whitepaper.pdf")) ? [doc] : [];
      return new Response(JSON.stringify(list), { status: 200 });
    }));
    const { setCsrfToken } = await import("../api/client");
    setCsrfToken("csrf");

    renderRoutes([{ element: <Outlet context={me} />, children: [{ path: "w/:workspaceId/documents", element: <UploadsPage /> }] }],
                 `/w/${WS}/documents`);
    const user = userEvent.setup();
    expect(await screen.findByText("No documents yet")).toBeInTheDocument();

    const file = new File(["%PDF-1.4 ..."], "secret.pdf", { type: "application/pdf" });
    await user.upload(screen.getByLabelText("Document file"), file);
    await user.click(screen.getByRole("button", { name: "Upload" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Document rejected: encrypted pdf");

    await user.upload(screen.getByLabelText("Document file"), new File(["%PDF-1.4"], "whitepaper.pdf"));
    await user.click(screen.getByRole("button", { name: "Upload" }));
    expect(await screen.findByText("Whitepaper")).toBeInTheDocument();
    expect(await screen.findByTestId("document-analysis-panel")).toBeInTheDocument();
    expect(screen.getByTestId("analysis-overlap-pct")).toHaveTextContent("12.5%");
    expect(screen.getByTestId("analysis-ai-pct")).toHaveTextContent("62.4%");
    expect(screen.getByTestId("analysis-tfidf-pct")).toHaveTextContent("31.4%");
    expect(screen.getByRole("button", { name: "Delete whitepaper.pdf" })).toBeInTheDocument();

    const post = requests.find((r) => r.method === "POST");
    expect(post?.body).toBeInstanceOf(FormData);
    expect(post?.headers["X-CSRF-Token"]).toBe("csrf");
    expect(post?.headers["Content-Type"]).toBeUndefined();
    setCsrfToken(null);
  });

  it("lets users analyze an existing uploaded document in one click", async () => {
    mockFetch([
      { path: `/api/v1/workspaces/${WS}/uploads`, body: [doc] },
      { path: `/api/v1/workspaces/${WS}/uploads/d1/analysis`, body: sampleAnalysis },
    ]);
    renderRoutes([{ element: <Outlet context={me} />, children: [{ path: "w/:workspaceId/documents", element: <UploadsPage /> }] }],
                 `/w/${WS}/documents`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Analyze whitepaper.pdf for AI and plagiarism" }));
    expect(await screen.findByTestId("document-analysis-panel")).toBeInTheDocument();
    expect(screen.getAllByText(/prior\.pdf/).length).toBeGreaterThanOrEqual(2);
    await user.click(screen.getByRole("button", { name: /Plagiarism \(1\)/ }));
    expect(screen.getAllByText(/scalable platform designed to optimize/).length).toBeGreaterThanOrEqual(2);
  });

  it("re-indexes the workspace's documents and reports the result", async () => {
    const calls = mockFetch([
      { path: `/api/v1/workspaces/${WS}/uploads`, body: [doc] },
      { method: "POST", path: `/api/v1/workspaces/${WS}/uploads/reindex`, body: { documents: 1, passages_before: 9, passages_after: 4 } },
    ]);
    renderRoutes([{ element: <Outlet context={me} />, children: [{ path: "w/:workspaceId/documents", element: <UploadsPage /> }] }],
                 `/w/${WS}/documents`);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Re-index documents" }));
    expect(await screen.findByTestId("reindex-status")).toHaveTextContent(
      "Re-indexed 1 document(s): 9 passages became 4, each ending on a sentence or line.",
    );
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/uploads/reindex"))).toBe(true);
  });
});
