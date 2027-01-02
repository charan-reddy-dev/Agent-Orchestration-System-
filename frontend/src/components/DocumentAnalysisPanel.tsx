import { useState } from "react";
import { Link } from "react-router";

import type { DocumentAnalysis, SentenceScore } from "../api/types";
import { auditFromDocument, downloadAudit } from "../lib/auditReport";
import { Ring } from "./Ring";
import { Card } from "./ui";

type FilterMode = "all" | "ai" | "plagiarism" | "clean";

function toneForRisk(pct: number): "success" | "warning" | "danger" {
  if (pct <= 25) return "success";
  if (pct >= 60) return "danger";
  return "warning";
}

function toneForOverlap(pct: number, target: number): "success" | "warning" | "danger" {
  if (pct < target) return "success";
  if (pct < target * 2.5) return "warning";
  return "danger";
}

function sentenceClass(s: SentenceScore): string {
  if (s.ai_flagged && s.plagiarized) return "sent-row sent-both";
  if (s.plagiarized) return "sent-row sent-plag";
  if (s.ai_flagged) return "sent-row sent-ai";
  return "sent-row sent-clean";
}

export function DocumentAnalysisPanel({
  analysis,
  workspaceId,
  onClose,
}: {
  analysis: DocumentAnalysis;
  workspaceId: string;
  onClose?: () => void;
}) {
  const [filter, setFilter] = useState<FilterMode>("all");
  const orig = analysis.originality;
  const st = orig.stylometry;
  const ov = orig.overlap;
  const models = st.ensemble_models ?? [];
  const matches = ov.source_matches ?? [];
  const sentences = st.sentence_scores ?? [];
  const flaggedCount = sentences.filter((s) => s.ai_flagged).length;
  const plagCount = sentences.filter((s) => s.plagiarized).length;
  const cleanCount = sentences.filter((s) => !s.ai_flagged && !s.plagiarized).length;
  const visible = sentences.filter((s) => {
    if (filter === "ai") return s.ai_flagged;
    if (filter === "plagiarism") return s.plagiarized;
    if (filter === "clean") return !s.ai_flagged && !s.plagiarized;
    return true;
  });

  const aiFlaggedPct = st.ai_flagged_pct ?? 0;
  const tfidfPct = ov.tfidf_similarity_pct ?? 0;
  const originalityScore = orig.originality_score_pct ?? Math.max(0, Number((100 - ov.overlap_pct).toFixed(1)));
  const humanStyleScore =
    orig.human_style_score_pct ?? Math.max(0, Number((100 - st.uniformity_risk_pct).toFixed(1)));
  const auditInput = auditFromDocument(analysis);

  return (
    <Card
      title={`AI & plagiarism report — ${analysis.title ?? analysis.filename}`}
      className="analysis-panel"
      actions={
        <div className="row wrap">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => downloadAudit(auditInput, "html")}
            aria-label="Download printable HTML audit report"
          >
            Audit .html
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => downloadAudit(auditInput, "md")}
            aria-label="Download Markdown audit report"
          >
            Audit .md
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => downloadAudit(auditInput, "json")}
            aria-label="Download JSON audit report"
          >
            Audit .json
          </button>
          <Link
            className="btn btn-primary"
            to={`/w/${workspaceId}/style?upload=${analysis.upload_id}`}
          >
            Rewrite in Style Studio
          </Link>
          {onClose && (
            <button type="button" className="btn btn-ghost" onClick={onClose}>
              Close report
            </button>
          )}
        </div>
      }
    >
      <div className="stack" data-testid="document-analysis-panel">
        <p className="small muted" style={{ margin: 0 }}>
          {analysis.filename}
          {analysis.pages ? ` · ${analysis.pages} page(s)` : ""} · {analysis.words_analyzed} prose words ·{" "}
          {analysis.prose_sentences} prose sentence(s)
          {analysis.non_prose_lines_skipped > 0
            ? ` · ${analysis.non_prose_lines_skipped} code/header/index line(s) excluded`
            : ""}
        </p>

        <div className="analysis-kpis">
          <div className="orig-box">
            <div className="orig-box-head">
              <h3 style={{ margin: 0 }}>External plagiarism</h3>
              <span className={`badge ${orig.meets_overlap_target ? "badge-success" : "badge-warning"}`}>
                {orig.meets_overlap_target
                  ? `< ${orig.overlap_target_pct}% target met`
                  : `>= ${orig.overlap_target_pct}% overlap`}
              </span>
            </div>
            <div className="metric-ring">
              <Ring
                value={ov.overlap_pct / 100}
                tone={toneForOverlap(ov.overlap_pct, orig.overlap_target_pct)}
                center={`${ov.overlap_pct.toFixed(1)}%`}
                label={`Exact 5-gram external plagiarism ${ov.overlap_pct.toFixed(1)} percent`}
                size={96}
              />
              <div>
                <p className="orig-stat" data-testid="analysis-overlap-pct">
                  {ov.overlap_pct.toFixed(1)}%
                </p>
                <p className="small muted" style={{ margin: 0 }}>
                  Originality score: <strong>{originalityScore.toFixed(1)} / 100</strong> · {ov.sources_compared}{" "}
                  source(s) checked · longest match {ov.longest_match_words} words
                </p>
              </div>
            </div>
          </div>

          <div className="orig-box">
            <div className="orig-box-head">
              <h3 style={{ margin: 0 }}>Paraphrase similarity</h3>
              <span className="badge badge-info">TF-IDF cosine</span>
            </div>
            <div className="metric-ring">
              <Ring
                value={tfidfPct / 100}
                tone={toneForOverlap(tfidfPct, 20)}
                center={`${tfidfPct.toFixed(1)}%`}
                label={`TF-IDF cosine paraphrase similarity ${tfidfPct.toFixed(1)} percent`}
                size={96}
              />
              <div>
                <p className="orig-stat" data-testid="analysis-tfidf-pct">
                  {tfidfPct.toFixed(1)}%
                </p>
                <p className="small muted" style={{ margin: 0 }}>
                  3-gram Jaccard max {(ov.max_trigram_jaccard_pct ?? 0).toFixed(1)}% · self-repeat{" "}
                  {ov.self_repetition_pct.toFixed(1)}%
                </p>
              </div>
            </div>
          </div>

          <div className="orig-box">
            <div className="orig-box-head">
              <h3 style={{ margin: 0 }}>AI-like prose signal</h3>
              <span
                className={`badge ${
                  !st.confident
                    ? "badge-neutral"
                    : st.uniformity_risk_pct <= 25
                      ? "badge-success"
                      : st.uniformity_risk_pct >= 60
                        ? "badge-danger"
                        : "badge-warning"
                }`}
              >
                {!st.confident
                  ? "Short sample"
                  : st.uniformity_risk_pct <= 25
                    ? "Low signal"
                    : st.uniformity_risk_pct >= 60
                      ? "High AI-like signal"
                      : "Mixed signal"}
              </span>
            </div>
            <div className="metric-ring">
              <Ring
                value={st.uniformity_risk_pct / 100}
                tone={toneForRisk(st.uniformity_risk_pct)}
                center={`${st.uniformity_risk_pct.toFixed(1)}%`}
                label={`ML ensemble AI-like prose signal ${st.uniformity_risk_pct.toFixed(1)} percent`}
                size={96}
              />
              <div>
                <p className="orig-stat" data-testid="analysis-ai-pct">
                  {st.uniformity_risk_pct.toFixed(1)}%
                </p>
                <p className="small muted" style={{ margin: 0 }}>
                  Human-like style: <strong>{humanStyleScore.toFixed(1)} / 100</strong> ·{" "}
                  {aiFlaggedPct.toFixed(1)}% of prose words flagged across {flaggedCount} sentence(s)
                </p>
              </div>
            </div>
          </div>
        </div>

        {models.length > 0 && (
          <div className="orig-box">
            <h3 style={{ margin: 0 }}>Multi-model ML comparison (live score &amp; 5-fold CV benchmark)</h3>
            <div className="table-wrap">
              <table className="table compact" aria-label="Stylometric ML model comparison">
                <thead>
                  <tr>
                    <th scope="col">Model</th>
                    <th scope="col">Doc signal</th>
                    <th scope="col" className="hide-narrow">CV Acc</th>
                    <th scope="col" className="hide-narrow">CV F1</th>
                    <th scope="col" className="hide-narrow">ROC-AUC</th>
                    <th scope="col" className="hide-narrow">Brier</th>
                  </tr>
                </thead>
                <tbody>
                  {models.map((m) => (
                    <tr key={m.model_id}>
                      <td>
                        <strong>{m.label}</strong>
                      </td>
                      <td>
                        <span
                          className={`badge ${
                            m.probability_pct <= 25
                              ? "badge-success"
                              : m.probability_pct >= 60
                                ? "badge-danger"
                                : "badge-warning"
                          }`}
                        >
                          {m.probability_pct.toFixed(1)}%
                        </span>
                      </td>
                      <td className="hide-narrow">{m.cv_accuracy.toFixed(1)}%</td>
                      <td className="hide-narrow">{m.cv_f1.toFixed(1)}%</td>
                      <td className="hide-narrow">{m.cv_roc_auc.toFixed(4)}</td>
                      <td className="hide-narrow">{m.cv_brier.toFixed(4)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {matches.length > 0 && (
          <div className="orig-box">
            <h3 style={{ margin: 0 }}>Matched workspace / run sources</h3>
            <div className="table-wrap">
              <table className="table compact" aria-label="Matched plagiarism sources">
                <thead>
                  <tr>
                    <th scope="col">Source</th>
                    <th scope="col">5-gram exact</th>
                    <th scope="col" className="hide-narrow">TF-IDF cosine</th>
                    <th scope="col" className="hide-narrow">Longest run</th>
                    <th scope="col" className="hide-narrow">Sample matched phrase</th>
                  </tr>
                </thead>
                <tbody>
                  {matches.map((m) => (
                    <tr key={`${m.source_kind}-${m.source_label}`}>
                      <td>
                        <strong>{m.source_label}</strong>
                        <div className="small muted">{m.source_kind}</div>
                      </td>
                      <td>{m.exact_overlap_pct.toFixed(1)}%</td>
                      <td className="hide-narrow">{m.tfidf_cosine_pct.toFixed(1)}%</td>
                      <td className="hide-narrow">{m.longest_match_words} words</td>
                      <td className="hide-narrow">
                        {m.matched_phrases[0] ? (
                          <span className="orig-span">"{m.matched_phrases[0]}"</span>
                        ) : (
                          <span className="muted">Paraphrase similarity</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {sentences.length > 0 && (
          <div className="orig-box">
            <div className="orig-box-head">
              <h3 style={{ margin: 0 }}>Sentence-by-sentence AI &amp; plagiarism heatmap</h3>
              <div className="seg" role="group" aria-label="Filter analyzed sentences">
                {(
                  [
                    ["all", `All (${sentences.length})`],
                    ["ai", `AI signal (${flaggedCount})`],
                    ["plagiarism", `Plagiarism (${plagCount})`],
                    ["clean", `Clean (${cleanCount})`],
                  ] as const
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={`seg-btn ${filter === key ? "active" : ""}`}
                    onClick={() => setFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <ol className="sent-heatmap" aria-label="Analyzed prose sentences">
              {visible.slice(0, 60).map((s) => (
                <li key={s.index} className={sentenceClass(s)}>
                  <div className="sent-meta">
                    <span className={`badge ${s.ai_flagged ? "badge-warning" : "badge-neutral"}`}>
                      AI {s.ai_score_pct.toFixed(0)}%
                    </span>
                    {s.plagiarized && (
                      <span className="badge badge-danger">
                        Overlap · {s.matched_source ?? "source"}
                      </span>
                    )}
                    <span className="small muted">{s.reasons.join(" · ")}</span>
                  </div>
                  <p className="sent-text">{s.text}</p>
                </li>
              ))}
              {visible.length === 0 && (
                <li className="muted small">No sentences match this filter.</li>
              )}
            </ol>
          </div>
        )}

        <p className="small muted" style={{ margin: 0 }}>
          {orig.methodology}. {analysis.disclaimer}
        </p>
      </div>
    </Card>
  );
}
