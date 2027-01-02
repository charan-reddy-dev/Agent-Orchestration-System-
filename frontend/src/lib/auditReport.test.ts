import { describe, expect, it } from "vitest";

import type { DocumentAnalysis, StyleRewrite } from "../api/types";
import { auditFromDocument, auditFromRewrite, buildAuditHtml, buildAuditMarkdown } from "./auditReport";

const sampleDoc: DocumentAnalysis = {
  upload_id: "u1",
  filename: "<script>alert(1)</script>.pdf",
  title: "Capstone <b>Paper</b>",
  pages: 4,
  text_chars: 1200,
  words_analyzed: 180,
  prose_sentences: 10,
  non_prose_lines_skipped: 2,
  analyzed_at: "2027-01-02T12:00:00Z",
  disclaimer: "Decision-support signal only, not proof of authorship.",
  originality: {
    originality_score_pct: 94.0,
    human_style_score_pct: 91.5,
    ai_target_pct: 10.0,
    meets_ai_target: true,
    overlap_target_pct: 8.0,
    meets_overlap_target: true,
    methodology: "Calibrated 3-model ensemble + 5-gram exact & TF-IDF cosine similarity",
    stylometry: {
      uniformity_risk_pct: 8.5,
      word_count: 180,
      confident: true,
      model_name: "Soft-Voting Ensemble",
      contributions: [],
      ai_flagged_pct: 0,
      prose_sentences: 10,
      non_prose_lines_skipped: 2,
      ensemble_models: [
        {
          model_id: "ensemble",
          label: "Soft-Voting <Ensemble>",
          probability_pct: 8.5,
          cv_accuracy: 98.6,
          cv_f1: 98.6,
          cv_roc_auc: 0.9992,
          cv_brier: 0.012,
        },
      ],
      sentence_scores: [
        {
          index: 0,
          text: "Injected <img src=x onerror=alert(1)> sentence.",
          words: 6,
          ai_score_pct: 62.0,
          ai_flagged: true,
          plagiarized: true,
          matched_source: "src<1>.pdf",
          reasons: ["stock phrase"],
        },
      ],
    },
    overlap: {
      overlap_pct: 6.0,
      self_repetition_pct: 1.5,
      shingle_size: 5,
      unquoted_words: 170,
      matched_words: 10,
      longest_match_words: 6,
      sources_compared: 3,
      matched_phrases: ["exact phrase match"],
      flagged_sentences: [0],
      tfidf_similarity_pct: 18.2,
      max_trigram_jaccard_pct: 9.4,
      source_matches: [
        {
          source_label: "src<1>.pdf",
          source_kind: "upload",
          exact_overlap_pct: 6.0,
          tfidf_cosine_pct: 18.2,
          trigram_jaccard_pct: 9.4,
          longest_match_words: 6,
          matched_phrases: ["exact phrase match"],
        },
      ],
    },
  },
};

describe("auditReport", () => {
  it("escapes untrusted text in HTML audit reports and renders /100 scores and CV metrics", () => {
    const html = buildAuditHtml(auditFromDocument(sampleDoc));
    expect(html).not.toContain("<script>alert(1)</script>");
    expect(html).not.toContain("<img src=x onerror=alert(1)>");
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;.pdf");
    expect(html).toContain("94.0 / 100");
    expect(html).toContain("91.5 / 100");
    expect(html).toContain("0.9992");
    expect(html).toContain("src&lt;1&gt;.pdf");
  });

  it("includes optimization trace and before/after scores for Style Studio rewrites", () => {
    const rewrite = {
      source: "draft.md",
      persona: "journalist",
      original: "before",
      rewritten: "after",
      before: { sentences: 10, words: 180, rhythm_cv: 0.4, mattr_50: 0.7, stock_per_1k: 25, passive_rate: 0.2, score: 50 },
      after: { sentences: 10, words: 180, rhythm_cv: 0.8, mattr_50: 0.85, stock_per_1k: 0, passive_rate: 0.05, score: 92 },
      fact_lock: { total: 5, preserved: 5, missing: [] },
      engine: { mode: "model", note: "rewritten by gemini-4-helium" },
      changes: [],
      originality_before: sampleDoc.originality,
      originality_after: sampleDoc.originality,
      optimization_trace: [
        { round: 0, ai_risk_pct: 64.2, human_style_pct: 35.8, overlap_pct: 12.1, cliches: 4, accepted: true, note: "baseline" },
        { round: 1, ai_risk_pct: 8.5, human_style_pct: 91.5, overlap_pct: 6.0, cliches: 0, accepted: true, note: "new best" },
      ],
    } as unknown as StyleRewrite;

    const audit = auditFromRewrite(rewrite);
    expect(audit).not.toBeNull();
    const md = buildAuditMarkdown(audit!);
    expect(md).toContain("ML-Guided Optimization Trace");
    expect(md).toContain("gemini-4-helium");
    expect(md).toContain("94.0/100");
    expect(md).toContain("91.5/100");
    expect(md).toContain("64.2%");
    expect(md).toContain("8.5%");
  });
});
