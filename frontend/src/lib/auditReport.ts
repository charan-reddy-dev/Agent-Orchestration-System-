import { saveBlob } from "../api/client";
import type { DocumentAnalysis, OptimizationStep, OriginalityAssessment, StyleRewrite } from "../api/types";

function escapeHtml(raw: string): string {
  return raw
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeFileSlug(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 48) || "document";
}

function metricsSnapshot(a: OriginalityAssessment) {
  const overlap = a.overlap.overlap_pct;
  const aiRisk = a.stylometry.uniformity_risk_pct;
  return {
    originalityScore: a.originality_score_pct ?? Math.max(0, Number((100 - overlap).toFixed(1))),
    overlapPct: overlap,
    tfidfPct: a.overlap.tfidf_similarity_pct ?? 0,
    selfRepeatPct: a.overlap.self_repetition_pct,
    aiRiskPct: aiRisk,
    humanStyleScore: a.human_style_score_pct ?? Math.max(0, Number((100 - aiRisk).toFixed(1))),
    aiFlaggedWordsPct: a.stylometry.ai_flagged_pct ?? 0,
    meetsOverlap: a.meets_overlap_target,
    meetsAi: a.meets_ai_target ?? aiRisk < (a.ai_target_pct ?? 10),
  };
}

export type AuditInput = {
  title: string;
  filename: string;
  analyzedAt: string;
  wordsAnalyzed: number;
  proseSentences: number;
  nonProseSkipped: number;
  originalityBefore?: OriginalityAssessment;
  originalityAfter: OriginalityAssessment;
  factLock?: { total: number; preserved: number; missing: string[] };
  engineNote?: string;
  trace?: OptimizationStep[];
  disclaimer: string;
};

export function auditFromDocument(analysis: DocumentAnalysis): AuditInput {
  return {
    title: analysis.title ?? analysis.filename,
    filename: analysis.filename,
    analyzedAt: analysis.analyzed_at,
    wordsAnalyzed: analysis.words_analyzed,
    proseSentences: analysis.prose_sentences,
    nonProseSkipped: analysis.non_prose_lines_skipped,
    originalityAfter: analysis.originality,
    disclaimer: analysis.disclaimer,
  };
}

export function auditFromRewrite(result: StyleRewrite): AuditInput | null {
  if (!result.originality_after) return null;
  return {
    title: `${result.source} (${result.persona} rewrite)`,
    filename: result.source,
    analyzedAt: new Date().toISOString(),
    wordsAnalyzed: result.originality_after.stylometry.word_count,
    proseSentences: result.originality_after.stylometry.prose_sentences ?? result.after.sentences,
    nonProseSkipped: result.originality_after.stylometry.non_prose_lines_skipped ?? 0,
    originalityBefore: result.originality_before,
    originalityAfter: result.originality_after,
    factLock: result.fact_lock,
    engineNote: result.engine.note,
    trace: result.optimization_trace,
    disclaimer:
      "Stylometric ML outputs estimate statistical similarity to AI-drafted templates and " +
      "external text overlap; they are auditable decision-support signals, not proof of authorship.",
  };
}

export function buildAuditMarkdown(input: AuditInput): string {
  const after = metricsSnapshot(input.originalityAfter);
  const before = input.originalityBefore ? metricsSnapshot(input.originalityBefore) : null;
  const models = input.originalityAfter.stylometry.ensemble_models ?? [];
  const matches = input.originalityAfter.overlap.source_matches ?? [];
  const sents = input.originalityAfter.stylometry.sentence_scores ?? [];
  const lines: string[] = [
    `# AI & Plagiarism Audit Report — ${input.title}`,
    "",
    `- **Document:** ${input.filename}`,
    `- **Generated:** ${input.analyzedAt}`,
    `- **Analyzed prose:** ${input.wordsAnalyzed} words, ${input.proseSentences} sentences (${input.nonProseSkipped} code/header/index lines excluded)`,
  ];
  if (input.engineNote) lines.push(`- **Rewrite engine:** ${input.engineNote}`);
  if (input.factLock) lines.push(`- **Fact lock:** ${input.factLock.preserved} / ${input.factLock.total} preserved`);
  lines.push(
    "",
    "## Summary Scores (out of 100)",
    "",
    "| Metric | " + (before ? "Before | After |" : "Score |"),
    "|---|" + (before ? "---:|---:|" : "---:|"),
    `| Originality Score (100 − exact overlap) | ${before ? `${before.originalityScore.toFixed(1)}/100 | ` : ""}${after.originalityScore.toFixed(1)}/100 |`,
    `| External Plagiarism (5-gram exact) | ${before ? `${before.overlapPct.toFixed(1)}% | ` : ""}${after.overlapPct.toFixed(1)}% |`,
    `| Paraphrase Similarity (TF-IDF cosine) | ${before ? `${before.tfidfPct.toFixed(1)}% | ` : ""}${after.tfidfPct.toFixed(1)}% |`,
    `| Self-Repetition (4-gram internal) | ${before ? `${before.selfRepeatPct.toFixed(1)}% | ` : ""}${after.selfRepeatPct.toFixed(1)}% |`,
    `| AI-Like Prose Signal (ML Ensemble) | ${before ? `${before.aiRiskPct.toFixed(1)}% | ` : ""}${after.aiRiskPct.toFixed(1)}% |`,
    `| Human-Like Style Score (100 − AI signal) | ${before ? `${before.humanStyleScore.toFixed(1)}/100 | ` : ""}${after.humanStyleScore.toFixed(1)}/100 |`,
    `| Prose Words Flagged (sentence ≥ 55%) | ${before ? `${before.aiFlaggedWordsPct.toFixed(1)}% | ` : ""}${after.aiFlaggedWordsPct.toFixed(1)}% |`,
  );
  if (input.trace && input.trace.length > 0) {
    lines.push(
      "",
      "## ML-Guided Optimization Trace",
      "",
      "| Round | AI-like % | Human-like % | Overlap % | Clichés | Status |",
      "|---:|---:|---:|---:|---:|---|",
      ...input.trace.map(
        (t) =>
          `| ${t.round === 0 ? "Base" : t.round} | ${t.ai_risk_pct.toFixed(1)}% | ${t.human_style_pct.toFixed(1)}% | ${t.overlap_pct.toFixed(1)}% | ${t.cliches} | ${t.note} |`,
      ),
    );
  }
  if (models.length > 0) {
    lines.push(
      "",
      "## Multi-Model ML Comparison (5-Fold Stratified CV)",
      "",
      "| Model | Doc Signal | CV Acc | CV F1 | ROC-AUC | Brier |",
      "|---|---:|---:|---:|---:|---:|",
      ...models.map(
        (m) =>
          `| ${m.label} | ${m.probability_pct.toFixed(1)}% | ${m.cv_accuracy.toFixed(1)}% | ${m.cv_f1.toFixed(1)}% | ${m.cv_roc_auc.toFixed(4)} | ${m.cv_brier.toFixed(4)} |`,
      ),
    );
  }
  if (matches.length > 0) {
    lines.push(
      "",
      "## Matched Sources",
      "",
      "| Source | Kind | 5-gram exact | TF-IDF cosine | Longest run |",
      "|---|---|---:|---:|---:|",
      ...matches.map(
        (m) =>
          `| ${m.source_label} | ${m.source_kind} | ${m.exact_overlap_pct.toFixed(1)}% | ${m.tfidf_cosine_pct.toFixed(1)}% | ${m.longest_match_words} words |`,
      ),
    );
  }
  const flagged = sents.filter((s) => s.ai_flagged || s.plagiarized).slice(0, 40);
  if (flagged.length > 0) {
    lines.push(
      "",
      "## Flagged Sentences",
      "",
      ...flagged.map(
        (s) =>
          `- **[AI ${s.ai_score_pct.toFixed(0)}%${s.plagiarized ? ` · Overlap: ${s.matched_source ?? "source"}` : ""}]** ${s.text} _(${s.reasons.join("; ")})_`,
      ),
    );
  }
  lines.push("", "## Methodology & Limitations", "", input.originalityAfter.methodology, "", input.disclaimer, "");
  return lines.join("\n");
}

export function buildAuditHtml(input: AuditInput): string {
  const after = metricsSnapshot(input.originalityAfter);
  const before = input.originalityBefore ? metricsSnapshot(input.originalityBefore) : null;
  const models = input.originalityAfter.stylometry.ensemble_models ?? [];
  const matches = input.originalityAfter.overlap.source_matches ?? [];
  const flagged = (input.originalityAfter.stylometry.sentence_scores ?? [])
    .filter((s) => s.ai_flagged || s.plagiarized)
    .slice(0, 50);

  const modelRows = models
    .map(
      (m) =>
        `<tr><td>${escapeHtml(m.label)}</td><td>${m.probability_pct.toFixed(1)}%</td><td>${m.cv_accuracy.toFixed(1)}%</td><td>${m.cv_f1.toFixed(1)}%</td><td>${m.cv_roc_auc.toFixed(4)}</td><td>${m.cv_brier.toFixed(4)}</td></tr>`,
    )
    .join("");
  const traceRows = (input.trace ?? [])
    .map(
      (t) =>
        `<tr><td>${t.round === 0 ? "Base" : `Round ${t.round}`}</td><td>${t.ai_risk_pct.toFixed(1)}%</td><td>${t.human_style_pct.toFixed(1)}%</td><td>${t.overlap_pct.toFixed(1)}%</td><td>${t.cliches}</td><td>${escapeHtml(t.note)}</td></tr>`,
    )
    .join("");
  const matchRows = matches
    .map(
      (m) =>
        `<tr><td>${escapeHtml(m.source_label)}</td><td>${escapeHtml(m.source_kind)}</td><td>${m.exact_overlap_pct.toFixed(1)}%</td><td>${m.tfidf_cosine_pct.toFixed(1)}%</td><td>${m.longest_match_words} words</td></tr>`,
    )
    .join("");
  const sentRows = flagged
    .map(
      (s) =>
        `<li class="${s.plagiarized ? "plag" : "ai"}"><strong>AI ${s.ai_score_pct.toFixed(0)}%${s.plagiarized ? ` · Overlap: ${escapeHtml(s.matched_source ?? "source")}` : ""}</strong> — ${escapeHtml(s.text)} <span class="muted">(${escapeHtml(s.reasons.join("; "))})</span></li>`,
    )
    .join("");

  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Audit Report — ${escapeHtml(input.title)}</title>
<style>
  body { font-family: system-ui, -apple-system, Segoe UI, sans-serif; color: #0f172a; max-width: 900px; margin: 2rem auto; padding: 0 1.25rem; line-height: 1.5; }
  h1 { margin-bottom: 0.2rem; font-size: 1.6rem; }
  h2 { margin-top: 1.6rem; font-size: 1.15rem; border-bottom: 1px solid #cbd5e1; padding-bottom: 0.25rem; }
  .muted { color: #475569; font-size: 0.9rem; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 0.75rem; margin: 1rem 0; }
  .kpi { border: 1px solid #cbd5e1; border-radius: 10px; padding: 0.85rem; }
  .kpi strong { display: block; font-size: 1.65rem; }
  table { width: 100%; border-collapse: collapse; margin-top: 0.5rem; font-size: 0.9rem; }
  th, td { text-align: left; padding: 0.45rem 0.6rem; border-bottom: 1px solid #e2e8f0; }
  th { background: #f1f5f9; }
  ul { padding-left: 1.2rem; }
  li { margin: 0.45rem 0; }
  li.plag { border-left: 4px solid #b91c1c; padding-left: 0.6rem; list-style: none; }
  li.ai { border-left: 4px solid #b45309; padding-left: 0.6rem; list-style: none; }
  .note { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 0.75rem; margin-top: 1.5rem; font-size: 0.88rem; }
  @media print { body { margin: 0.5rem; } }
</style>
</head>
<body>
  <h1>AI &amp; Plagiarism Verification Audit Report</h1>
  <p class="muted">${escapeHtml(input.filename)} · Generated ${escapeHtml(input.analyzedAt)} · ${input.wordsAnalyzed} prose words, ${input.proseSentences} sentences (${input.nonProseSkipped} code/header/index lines excluded)${input.engineNote ? ` · ${escapeHtml(input.engineNote)}` : ""}${input.factLock ? ` · Fact lock ${input.factLock.preserved}/${input.factLock.total}` : ""}</p>
  <div class="grid">
    <div class="kpi"><span class="muted">Originality Score</span><strong>${after.originalityScore.toFixed(1)} / 100</strong><span class="muted">${before ? `Was ${before.originalityScore.toFixed(1)} · ` : ""}Plagiarism ${after.overlapPct.toFixed(1)}%</span></div>
    <div class="kpi"><span class="muted">Human-Like Style</span><strong>${after.humanStyleScore.toFixed(1)} / 100</strong><span class="muted">${before ? `Was ${before.humanStyleScore.toFixed(1)} · ` : ""}AI signal ${after.aiRiskPct.toFixed(1)}%</span></div>
    <div class="kpi"><span class="muted">Paraphrase Similarity</span><strong>${after.tfidfPct.toFixed(1)}%</strong><span class="muted">TF-IDF cosine · Self-repeat ${after.selfRepeatPct.toFixed(1)}%</span></div>
    <div class="kpi"><span class="muted">Prose Words Flagged</span><strong>${after.aiFlaggedWordsPct.toFixed(1)}%</strong><span class="muted">Sentences scoring &ge; 55% AI-like</span></div>
  </div>
  ${traceRows ? `<h2>ML-Guided Optimization Trace</h2><table><thead><tr><th>Round</th><th>AI-like %</th><th>Human-like %</th><th>Overlap %</th><th>Clichés</th><th>Status</th></tr></thead><tbody>${traceRows}</tbody></table>` : ""}
  ${modelRows ? `<h2>Multi-Model ML Comparison (5-Fold Stratified CV)</h2><table><thead><tr><th>Model</th><th>Doc Signal</th><th>CV Acc</th><th>CV F1</th><th>ROC-AUC</th><th>Brier</th></tr></thead><tbody>${modelRows}</tbody></table>` : ""}
  ${matchRows ? `<h2>Matched Sources</h2><table><thead><tr><th>Source</th><th>Kind</th><th>5-gram Exact</th><th>TF-IDF Cosine</th><th>Longest Run</th></tr></thead><tbody>${matchRows}</tbody></table>` : ""}
  ${sentRows ? `<h2>Flagged Sentences (${flagged.length})</h2><ul>${sentRows}</ul>` : ""}
  <div class="note"><strong>Methodology &amp; Scientific Limitations:</strong> ${escapeHtml(input.originalityAfter.methodology)}. ${escapeHtml(input.disclaimer)}</div>
</body>
</html>`;
}

export function downloadAudit(input: AuditInput, format: "html" | "md" | "json"): void {
  const slug = safeFileSlug(input.filename);
  if (format === "html") {
    saveBlob(new Blob([buildAuditHtml(input)], { type: "text/html;charset=utf-8" }), `${slug}-audit-report.html`);
  } else if (format === "md") {
    saveBlob(new Blob([buildAuditMarkdown(input)], { type: "text/markdown;charset=utf-8" }), `${slug}-audit-report.md`);
  } else {
    saveBlob(new Blob([JSON.stringify(input, null, 2)], { type: "application/json" }), `${slug}-audit-report.json`);
  }
}
