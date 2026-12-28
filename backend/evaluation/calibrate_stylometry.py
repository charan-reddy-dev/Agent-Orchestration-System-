"""Fit and validate the L2-regularized Logistic Regression stylometric uniformity classifier.

Run from backend/:
    python -m evaluation.calibrate_stylometry

Produces z-score standardization statistics, learned Logistic Regression weights, and
held-out / 5-fold cross-validation metrics (accuracy, ROC-AUC, Brier score) using pure Python
so the runtime service requires zero heavy ML dependencies under tight memory budgets.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass

from app.services.originality import FEATURE_NAMES
from app.services.originality import extract_stylometric_features as extract_features

# Curated multi-domain calibration corpus contrasting:
# - label 1: formulaic boilerplate / uniform AI-template prose
# - label 0: varied natural technical, journalistic, academic, and executive prose
_TEMPLATE_SAMPLES: tuple[str, ...] = (
    (
        "In today's rapidly evolving landscape, organizations leverage artificial intelligence to "
        "unlock the potential of operational data. Moreover, it is important to note that scalable "
        "pipelines play a crucial role in modern enterprises. Furthermore, teams delve into key "
        "metrics to bolster efficiency and streamline workflows. In conclusion, robust solutions "
        "stand as a testament to transformative innovation across every sector."
    ),
    (
        "It is worth noting that cloud computing has revolutionized software delivery across teams. "
        "Additionally, microservice architectures play a vital role in maintaining system uptime. "
        "Consequently, engineers utilize automated observability to navigate the complexities of "
        "distributed workloads. All in all, seamless orchestration underscores the paramount value "
        "of reliability in today's digital age."
    ),
    (
        "In an era of rapid technological change, companies face a myriad of strategic challenges. "
        "First and foremost, leadership teams must harness the power of real-time analytics tools. "
        "Not only does this streamline reporting, but it also fosters better decision making across "
        "business units. Ultimately, adopting comprehensive governance serves as a game-changer for "
        "long-term organizational growth."
    ),
    (
        "The deployment of automated testing frameworks enhances code quality across engineering teams. "
        "The integration of continuous pipelines ensures consistent verification before every release. "
        "The utilization of strict contracts guarantees reliable interfaces between backend services. "
        "The optimization of query execution reduces latency for end users during peak traffic."
    ),
    (
        "In summary, distributed systems require careful coordination to handle node failures cleanly. "
        "It should be noted that consensus algorithms play a pivotal role in preserving state safety. "
        "Furthermore, replication mechanisms offer a wide range of benefits for fault tolerance. "
        "Last but not least, observability stands as a cornerstone of modern platform engineering."
    ),
    (
        "When it comes to customer analytics, businesses leverage data warehouses for deep insights. "
        "Moreover, teams delve deep into behavioral metrics to unlock the power of personalization. "
        "Additionally, robust governance plays a key role in protecting sensitive user records. "
        "In conclusion, ethical data practices underpin a vibrant ecosystem of digital trust."
    ),
    (
        "Needless to say, cybersecurity plays a crucial role in safeguarding enterprise workloads. "
        "It is crucial to note that zero-trust policies navigate the complexities of remote access. "
        "Furthermore, encryption underpins data integrity throughout every stage of transmission. "
        "To sum up, proactive monitoring stands as a testament to disciplined security operations."
    ),
    (
        "In today's fast-paced world, autonomous research agents transform how analysts gather facts. "
        "Moreover, structured orchestration harnesses the power of language models for clear briefs. "
        "Additionally, human review plays a vital role in verifying every numerical claim accurately. "
        "Overall, holistic quality gates deliver groundbreaking accountability in automated research."
    ),
    (
        "Key pillars driving modern platform reliability include automated rollbacks and clear tracing. "
        "It is essential to recognize that observability tools delve into latency bottlenecks rapidly. "
        "Consequently, SRE teams utilize structured alerts to bolster incident response under load. "
        "In closing, disciplined engineering practices shape a resilient trajectory for production apps."
    ),
    (
        "As enterprises delve into generative workflows, governance becomes paramount for compliance. "
        "Not only do approval gates prevent unauthorized changes, but they also ensure full auditing. "
        "Furthermore, meticulous logging underpins transparent reviews across cross-functional squads. "
        "Each and every pipeline stage plays a key role in delivering trustworthy outcomes consistently."
    ),
    (
        "In today's world, scalable databases leverage connection pooling to support heavy concurrency. "
        "It is important to note that serverless instances optimize resource usage during idle windows. "
        "Moreover, meticulous indexing plays a pivotal role in accelerating full-text queries cleanly. "
        "In conclusion, modern Postgres architectures provide a plethora of benefits for web apps."
    ),
    (
        "At the end of the day, clean interfaces play a vital role in user adoption and retention. "
        "Additionally, responsive design harnesses the power of grid layouts across desktop and mobile. "
        "Furthermore, accessible contrast ratios foster inclusive experiences for every single visitor. "
        "All in all, thoughtful engineering serves as a testament to meticulous product craft."
    ),
    (
        "The north squad reviewed monthly figures cleanly, and analysts drafted a brief summary note. "
        "The south squad audited latency numbers calmly, and engineers posted an accurate short memo. "
        "The east squad checked customer counts carefully, and reviewers shared a concise team update. "
        "The west squad tested failover switches evenly, and operators logged a clear status report."
    ),
    (
        "System reliability depends on strict contracts across every microservice boundary today. "
        "Database pooling relies on careful limits during high-traffic deployment rollouts today. "
        "Worker fencing guarantees single-writer safety inside distributed background queues today. "
        "Human approval binds every exported report to an exact cryptographic digest today."
    ),
)

_NATURAL_SAMPLES: tuple[str, ...] = (
    (
        "PostgreSQL 17 handles 100 connections per small instance cleanly. Why did our staging deploy "
        "stall yesterday? Two processes raced on the migration lock during rollout, so we capped the "
        "API pool at five connections and moved schema upgrades into a pre-deploy step. Latency fell "
        "to 14 ms by 18:00 UTC."
    ),
    (
        'The CEO told analysts on Tuesday that "uptime hit 99.94% across three regions," even though '
        "a router fault dropped Sydney traffic for six minutes in April. Short answer: keep the retry "
        "queue bounded. Engineers already shipped the patch, and error counts returned to baseline "
        "before market open."
    ),
    (
        "Cut the query budget in half first. Then watch what breaks under load. We ran 20 concurrent "
        "readers against a cold cache on a 4-core laptop; median response stayed under 45 ms, while "
        "the 95th percentile touched 158 ms. Nobody needed a neural index when plain tsvector "
        "cover-density ranking answered 98% of uploads accurately."
    ),
    (
        "Two scorers read twenty blind reports over a quiet Friday afternoon in November. Did they "
        "agree on unsupported claims? Mostly, yes—Cohen's kappa reached 0.74—but edge cases popped "
        "up whenever an author quoted a press release verbatim without checking the underlying table."
    ),
    (
        "Wait for the lease to expire before taking over a stalled job, or two workers will write "
        "over each other's checkpoints in the `lg` schema. Adding a monotonic fencing token fixed the "
        "split-brain race inside a single transaction. Crash recovery now resumes finished tasks in "
        "under one second."
    ),
    (
        "Academic peer review rarely catches swapped percentages unless someone checks every footnote "
        "side by side. Look at row four of the appendix: revenue rose 12.4%, yet the summary claimed "
        "14.2%. Simple deterministic set-difference caught that typo in milliseconds—no LLM required."
    ),
    (
        "Neon separates stateless compute from cloud object storage, which lets a test branch fork "
        "without copying terabytes on disk. Still, there is a catch with connection poolers. PgBouncer "
        "rejects server-side prepared statements in transaction mode unless `prepare_threshold=0` is "
        "explicitly passed by psycopg 3."
    ),
    (
        "Keep emails verified before honoring any workspace invite. Why? Because an attacker could "
        "claim an unverified address that matches a pending admin invitation and inherit full access "
        "by mistake. Requiring an explicit confirmation step closes that gap completely."
    ),
    (
        "Short sentences hit harder. Longer explanations carry nuance when trade-offs depend on "
        "hardware limits, regional routing hops, or cold-start budgets that stretch past 45 seconds "
        "on free hosting tiers. Mix both deliberately, and readers stay awake through page ten."
    ),
    (
        "Our first backup drill failed because nobody had tested restoring schema `lg` alongside "
        "`public`. Once we scripted a clean dump into an isolated local instance, restore completed "
        "in 3.2 seconds and all 398 integration assertions passed."
    ),
    (
        "Don't chase black-box AI detector scores that drift every month. Measure what can actually "
        "be audited: unquoted 5-gram overlap against cited passages, burstiness across sentence gaps, "
        "and whether a quoted string survived an automated edit byte-for-byte."
    ),
    (
        "When the free Render database expired after thirty days, `/healthz` kept serving cleanly "
        "with HTTP 200 while `/api/v1/status` reported `dns_unresolved`. Operators spotted the exact "
        "fix immediately, pointed `AOS_DATABASE_URL` at Neon Singapore, and watched migrations self-heal."
    ),
    (
        "Writing clearly for an executive does not mean stripping technical facts. Lead with the "
        "decision and cost ceiling—say, $10 per pilot—then back it with three concrete numbers and a "
        "single-line risk note at the end."
    ),
    (
        "Browser tests caught a subtle overlap on 1280px screens: the live model badge floated right "
        "over the last navigation tab whenever workspace names grew past twenty characters. Adding "
        "`min-width: 0` and clean flex shrinkage solved it without hiding any link."
    ),
)


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


@dataclass(frozen=True)
class FittedModel:
    means: list[float]
    stds: list[float]
    weights: list[float]
    bias: float


def fit_logistic_regression(
    x_rows: list[list[float]], y: list[int], *, l2: float = 0.25, lr: float = 0.2, epochs: int = 800
) -> FittedModel:
    n = len(x_rows)
    d = len(x_rows[0])
    means = [sum(row[j] for row in x_rows) / n for j in range(d)]
    stds = [max(1e-6, math.sqrt(sum((row[j] - means[j]) ** 2 for row in x_rows) / n)) for j in range(d)]
    z_rows = [[(row[j] - means[j]) / stds[j] for j in range(d)] for row in x_rows]
    weights = [0.0] * d
    bias = 0.0
    for _ in range(epochs):
        grad_w = [0.0] * d
        grad_b = 0.0
        for row, label in zip(z_rows, y, strict=True):
            pred = _sigmoid(bias + sum(weights[j] * row[j] for j in range(d)))
            err = pred - label
            grad_b += err
            for j in range(d):
                grad_w[j] += err * row[j]
        for j in range(d):
            weights[j] -= lr * (grad_w[j] / n + l2 * weights[j] / n)
        bias -= lr * (grad_b / n)
    return FittedModel(means=means, stds=stds, weights=weights, bias=bias)


def predict_proba(model: FittedModel, row: list[float]) -> float:
    z = [(row[j] - model.means[j]) / model.stds[j] for j in range(len(row))]
    return _sigmoid(model.bias + sum(model.weights[j] * z[j] for j in range(len(z))))


def roc_auc(probs: list[float], labels: list[int]) -> float:
    pos = [p for p, y in zip(probs, labels, strict=True) if y == 1]
    neg = [p for p, y in zip(probs, labels, strict=True) if y == 0]
    if not pos or not neg:
        return 1.0
    wins = 0.0
    for p in pos:
        for q in neg:
            wins += 1.0 if p > q else (0.5 if p == q else 0.0)
    return wins / (len(pos) * len(neg))


def evaluate() -> dict[str, object]:
    # Strict out-of-fold CV on the 28 independent base documents (zero shared text across folds).
    base_samples: list[tuple[str, int]] = [(t, 1) for t in _TEMPLATE_SAMPLES] + [
        (t, 0) for t in _NATURAL_SAMPLES
    ]
    rng = random.Random(42)
    pos_idx = [i for i, (_, y) in enumerate(base_samples) if y == 1]
    neg_idx = [i for i, (_, y) in enumerate(base_samples) if y == 0]
    rng.shuffle(pos_idx)
    rng.shuffle(neg_idx)

    cv_probs: list[float] = []
    cv_labels: list[int] = []
    for fold in range(5):
        val_set = {idx for k, idx in enumerate(pos_idx) if k % 5 == fold} | {
            idx for k, idx in enumerate(neg_idx) if k % 5 == fold
        }
        train = [base_samples[i] for i in range(len(base_samples)) if i not in val_set]
        val = [base_samples[i] for i in range(len(base_samples)) if i in val_set]
        x_tr = [[extract_features(t)[f] for f in FEATURE_NAMES] for t, _ in train]
        y_tr = [y for _, y in train]
        model = fit_logistic_regression(x_tr, y_tr)
        for text, label in val:
            row = [extract_features(text)[f] for f in FEATURE_NAMES]
            cv_probs.append(predict_proba(model, row))
            cv_labels.append(label)

    acc = sum((p >= 0.5) == bool(y) for p, y in zip(cv_probs, cv_labels, strict=True)) / len(cv_labels)
    brier = sum((p - y) ** 2 for p, y in zip(cv_probs, cv_labels, strict=True)) / len(cv_labels)
    auc = roc_auc(cv_probs, cv_labels)

    full_x = [[extract_features(t)[f] for f in FEATURE_NAMES] for t, _ in base_samples]
    full_y = [y for _, y in base_samples]
    final_model = fit_logistic_regression(full_x, full_y)
    return {
        "n_samples": len(base_samples),
        "cv_folds": 5,
        "cv_accuracy": round(acc, 4),
        "cv_roc_auc": round(auc, 4),
        "cv_brier": round(brier, 4),
        "features": list(FEATURE_NAMES),
        "means": [round(v, 6) for v in final_model.means],
        "stds": [round(v, 6) for v in final_model.stds],
        "weights": [round(v, 6) for v in final_model.weights],
        "bias": round(final_model.bias, 6),
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
