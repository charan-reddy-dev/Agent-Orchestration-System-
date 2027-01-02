"""Fit and rigorously compare 4 stylometric ML models + majority baseline (pure Python).

Run from backend/:
    python -m evaluation.calibrate_stylometry

Strict leakage-free ML protocol:
- 72 independent multi-domain base documents (36 AI-drafted/boilerplate/academic-LLM vs
  36 varied human technical/journalistic/peer-review/engineering prose).
- Identical 5-fold stratified CV splits shared across ALL models.
- All feature scalers, Gaussian moments, and Multinomial Naive Bayes vocabularies/IDF tables
  are fit strictly on each training fold BEFORE transforming the validation fold.
- Reports Accuracy, Precision, Recall, F1, ROC-AUC, PR-AUC, Brier Score, Confusion Matrix,
  95% bootstrap confidence intervals (1,000 resamples), and per-domain slice error analysis.

Note: zero heavy ML runtime dependencies (numpy/scikit-learn/torch) so Render's 512 MB RAM
stays lean while serving reproducible, auditable probabilities in <5 ms.
"""

from __future__ import annotations

import json
import math
import random
import re
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from app.services import style

FEATURE_NAMES: tuple[str, ...] = (
    "sentence_length_cv",
    "vocabulary_mattr",
    "normalized_entropy",
    "hapax_ratio",
    "stock_phrases_per_1000_words",
    "opener_repetition_rate",
    "transition_density_per_1000",
    "passive_hedge_per_1000",
    "function_word_ratio",
    "punctuation_variety_per_sent",
)

_TOK = re.compile(r"[a-z0-9']+")

TRANSITION_MARKERS: tuple[str, ...] = (
    "moreover",
    "furthermore",
    "additionally",
    "consequently",
    "therefore",
    "thus",
    "overall",
    "ultimately",
    "specifically",
    "notably",
    "importantly",
    "significantly",
    "meanwhile",
    "subsequently",
    "hence",
    "accordingly",
    "similarly",
    "likewise",
    "nonetheless",
    "nevertheless",
)

PASSIVE_HEDGE_PATTERNS: tuple[str, ...] = (
    "is designed to",
    "are designed to",
    "was designed to",
    "is utilized",
    "are utilized",
    "can be used",
    "has been shown",
    "have been shown",
    "plays a",
    "play a",
    "was implemented",
    "were implemented",
    "was evaluated",
    "were evaluated",
    "demonstrated a",
    "provides a",
    "enables",
    "ensures",
    "facilitates",
    "leverages",
    "enhances",
    "optimizes",
    "supports",
    "fosters",
    "streamlines",
    "showcases",
    "underscores",
    "serves as",
    "stands as",
    "aims to",
)

FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "if",
        "then",
        "else",
        "when",
        "while",
        "as",
        "at",
        "by",
        "for",
        "with",
        "about",
        "against",
        "between",
        "into",
        "through",
        "during",
        "before",
        "after",
        "above",
        "below",
        "to",
        "from",
        "up",
        "down",
        "in",
        "out",
        "on",
        "off",
        "over",
        "under",
        "again",
        "further",
        "once",
        "here",
        "there",
        "all",
        "any",
        "both",
        "each",
        "few",
        "more",
        "most",
        "other",
        "some",
        "such",
        "no",
        "nor",
        "not",
        "only",
        "own",
        "same",
        "so",
        "than",
        "too",
        "very",
        "can",
        "will",
        "just",
        "should",
        "now",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "of",
        "that",
        "this",
        "these",
        "those",
        "it",
        "its",
        "which",
        "who",
    }
)

# Each tuple: (text, label, slice_name). Label 1 = AI-style/boilerplate/LLM-academic prose,
# Label 0 = varied human engineering/journalistic/academic/incident prose.
_CORPUS: tuple[tuple[str, int, str], ...] = (
    # --- boilerplate_ai (14) ---
    (
        "In today's rapidly evolving landscape, organizations leverage artificial intelligence to "
        "unlock the potential of operational data. Moreover, it is important to note that scalable "
        "pipelines play a crucial role in modern enterprises. Furthermore, teams delve into key "
        "metrics to bolster efficiency and streamline workflows. In conclusion, robust solutions "
        "stand as a testament to transformative innovation across every sector.",
        1,
        "boilerplate_ai",
    ),
    (
        "It is worth noting that cloud computing has revolutionized software delivery across teams. "
        "Additionally, microservice architectures play a vital role in maintaining system uptime. "
        "Consequently, engineers utilize automated observability to navigate the complexities of "
        "distributed workloads. All in all, seamless orchestration underscores the paramount value "
        "of reliability in today's digital age.",
        1,
        "boilerplate_ai",
    ),
    (
        "In an era of rapid technological change, companies face a myriad of strategic challenges. "
        "First and foremost, leadership teams must harness the power of real-time analytics tools. "
        "Not only does this streamline reporting, but it also fosters better decision making across "
        "business units. Ultimately, adopting comprehensive governance serves as a game-changer for "
        "long-term organizational growth.",
        1,
        "boilerplate_ai",
    ),
    (
        "The deployment of automated testing frameworks enhances code quality across engineering teams. "
        "The integration of continuous pipelines ensures consistent verification before every release. "
        "The utilization of strict contracts guarantees reliable interfaces between backend services. "
        "The optimization of query execution reduces latency for end users during peak traffic.",
        1,
        "boilerplate_ai",
    ),
    (
        "In summary, distributed systems require careful coordination to handle node failures cleanly. "
        "It should be noted that consensus algorithms play a pivotal role in preserving state safety. "
        "Furthermore, replication mechanisms offer a wide range of benefits for fault tolerance. "
        "Last but not least, observability stands as a cornerstone of modern platform engineering.",
        1,
        "boilerplate_ai",
    ),
    (
        "When it comes to customer analytics, businesses leverage data warehouses for deep insights. "
        "Moreover, teams delve deep into behavioral metrics to unlock the power of personalization. "
        "Additionally, robust governance plays a key role in protecting sensitive user records. "
        "In conclusion, ethical data practices underpin a vibrant ecosystem of digital trust.",
        1,
        "boilerplate_ai",
    ),
    (
        "Needless to say, cybersecurity plays a crucial role in safeguarding enterprise workloads. "
        "It is crucial to note that zero-trust policies navigate the complexities of remote access. "
        "Furthermore, encryption underpins data integrity throughout every stage of transmission. "
        "To sum up, proactive monitoring stands as a testament to disciplined security operations.",
        1,
        "boilerplate_ai",
    ),
    (
        "In today's fast-paced world, autonomous research agents transform how analysts gather facts. "
        "Moreover, structured orchestration harnesses the power of language models for clear briefs. "
        "Additionally, human review plays a vital role in verifying every numerical claim accurately. "
        "Overall, holistic quality gates deliver groundbreaking accountability in automated research.",
        1,
        "boilerplate_ai",
    ),
    (
        "Key pillars driving modern platform reliability include automated rollbacks and clear tracing. "
        "It is essential to recognize that observability tools delve into latency bottlenecks rapidly. "
        "Consequently, SRE teams utilize structured alerts to bolster incident response under load. "
        "In closing, disciplined engineering practices shape a resilient trajectory for production apps.",
        1,
        "boilerplate_ai",
    ),
    (
        "As enterprises delve into generative workflows, governance becomes paramount for compliance. "
        "Not only do approval gates prevent unauthorized changes, but they also ensure full auditing. "
        "Furthermore, meticulous logging underpins transparent reviews across cross-functional squads. "
        "Each and every pipeline stage plays a key role in delivering trustworthy outcomes consistently.",
        1,
        "boilerplate_ai",
    ),
    (
        "In today's world, scalable databases leverage connection pooling to support heavy concurrency. "
        "It is important to note that serverless instances optimize resource usage during idle windows. "
        "Moreover, meticulous indexing plays a pivotal role in accelerating full-text queries cleanly. "
        "In conclusion, modern Postgres architectures provide a plethora of benefits for web apps.",
        1,
        "boilerplate_ai",
    ),
    (
        "At the end of the day, clean interfaces play a vital role in user adoption and retention. "
        "Additionally, responsive design harnesses the power of grid layouts across desktop and mobile. "
        "Furthermore, accessible contrast ratios foster inclusive experiences for every single visitor. "
        "All in all, thoughtful engineering serves as a testament to meticulous product craft.",
        1,
        "boilerplate_ai",
    ),
    (
        "The north squad reviewed monthly figures cleanly, and analysts drafted a brief summary note. "
        "The south squad audited latency numbers calmly, and engineers posted an accurate short memo. "
        "The east squad checked customer counts carefully, and reviewers shared a concise team update. "
        "The west squad tested failover switches evenly, and operators logged a clear status report.",
        1,
        "boilerplate_ai",
    ),
    (
        "System reliability depends on strict contracts across every microservice boundary today. "
        "Database pooling relies on careful limits during high-traffic deployment rollouts today. "
        "Worker fencing guarantees single-writer safety inside distributed background queues today. "
        "Human approval binds every exported report to an exact cryptographic digest today.",
        1,
        "boilerplate_ai",
    ),
    # --- academic_ai (12): realistic IEEE/capstone LLM-drafted academic prose ---
    (
        "This study presents an adaptive fitness platform designed to deliver personalized workout "
        "experiences through real-time biomechanical analysis. The system uses computer vision and "
        "machine learning to monitor exercise form and provide instant feedback directly within the "
        "browser. Furthermore, the proposed framework integrates hybrid recommendation strategies to "
        "enhance user engagement and ensure accessible digital coaching. Experimental results "
        "demonstrated a significant improvement in accuracy and overall system performance.",
        1,
        "academic_ai",
    ),
    (
        "The proposed architecture leverages deep neural networks to automate medical image "
        "classification across multiple clinical departments. Specifically, transfer learning is "
        "designed to improve diagnostic precision while reducing computational overhead during "
        "training. Moreover, the platform ensures robust data privacy through federated learning "
        "protocols. Overall, these findings underscore the transformative potential of intelligent "
        "healthcare solutions in modern diagnostic environments.",
        1,
        "academic_ai",
    ),
    (
        "In this paper, we introduce a scalable framework designed to optimize smart grid energy "
        "distribution under dynamic demand conditions. The methodology utilizes reinforcement "
        "learning algorithms to balance renewable supply with real-time consumption profiles. "
        "Additionally, predictive analytics facilitates proactive load shedding and minimizes peak "
        "outages. Experimental evaluation demonstrated a notable enhancement in operational "
        "efficiency and grid stability across diverse scenarios.",
        1,
        "academic_ai",
    ),
    (
        "This work investigates a novel recommendation engine designed to personalize educational "
        "content for university students. The system leverages collaborative filtering alongside "
        "semantic embeddings to identify optimal learning pathways. Furthermore, continuous "
        "assessment modules ensure timely intervention and enhanced retention rates. Consequently, "
        "the proposed solution provides a comprehensive ecosystem for adaptive digital learning.",
        1,
        "academic_ai",
    ),
    (
        "Our research presents a unified cybersecurity platform designed to detect anomalous network "
        "traffic in real-time enterprise deployments. The architecture combines supervised gradient "
        "boosting with unsupervised clustering to identify emerging threats efficiently. Moreover, "
        "automated alert triage streamlines incident investigation and reduces analyst fatigue. "
        "Ultimately, the evaluation demonstrated high detection fidelity across benchmark datasets.",
        1,
        "academic_ai",
    ),
    (
        "The developed system integrates Internet of Things sensors with cloud-based analytics to "
        "support precision agriculture workflows. Specifically, real-time moisture monitoring enables "
        "automated irrigation scheduling and optimizes water utilization across large fields. "
        "Additionally, predictive modeling enhances crop yield forecasting under variable climate "
        "conditions. Therefore, this framework serves as a scalable foundation for sustainable "
        "agricultural modernization.",
        1,
        "academic_ai",
    ),
    (
        "This project proposes an intelligent traffic management framework designed to mitigate urban "
        "congestion using edge computer vision. The pipeline processes multi-camera video streams to "
        "estimate vehicle density and dynamically adjust signal timings. Furthermore, decentralized "
        "coordination enhances intersection throughput and lowers average commuting delays. In "
        "summary, the results highlight the practical viability of smart mobility infrastructure.",
        1,
        "academic_ai",
    ),
    (
        "We present a comprehensive natural language processing pipeline designed to summarize legal "
        "documents accurately for compliance teams. The architecture leverages transformer encoders "
        "with domain-specific fine-tuning to extract salient clauses efficiently. Additionally, "
        "citation grounding ensures traceability and minimizes hallucinated assertions. Overall, the "
        "system provides a reliable platform that supports rapid regulatory review.",
        1,
        "academic_ai",
    ),
    (
        "The proposed framework addresses supply chain visibility challenges through blockchain-backed "
        "provenance tracking and predictive demand modeling. Specifically, immutable ledger entries "
        "ensure data integrity across distributed vendor networks. Moreover, machine learning "
        "forecasts optimize inventory allocation and reduce fulfillment bottlenecks. Consequently, "
        "organizations gain an accessible and transparent platform for logistics coordination.",
        1,
        "academic_ai",
    ),
    (
        "This paper explores an automated code review assistant designed to improve software quality "
        "in collaborative repositories. The solution integrates static analysis metrics with neural "
        "language representations to identify subtle maintainability risks. Furthermore, structured "
        "feedback facilitates faster onboarding and ensures adherence to architectural guidelines. "
        "Experimental analysis demonstrated a measurable reduction in post-release defects.",
        1,
        "academic_ai",
    ),
    (
        "Our hybrid recommendation system incorporates multiple data sources to deliver tailored "
        "content efficiently. Content-based filtering captures user preferences and historical "
        "interactions seamlessly. Collaborative filtering leverages community patterns to improve "
        "discovery accuracy across diverse cohorts. Context-aware ranking ensures timely delivery "
        "that enhances overall engagement and long-term platform satisfaction.",
        1,
        "academic_ai",
    ),
    (
        "The experimental setup was implemented using modern web frameworks alongside scalable cloud "
        "services. The frontend ensures responsive usability across desktop and mobile devices. The "
        "backend provides a modular RESTful architecture with caching to optimize throughput. The "
        "evaluation was evaluated across multiple latency metrics and demonstrated consistent "
        "reliability under simulated workloads.",
        1,
        "academic_ai",
    ),
    # --- corporate_ai (10) ---
    (
        "Our new customer portal streamlines onboarding workflows across global sales teams. "
        "Furthermore, unified dashboards enable stakeholders to track performance indicators in real "
        "time. Additionally, automated notifications ensure seamless handoffs between departments "
        "throughout every stage of the engagement lifecycle. Ultimately, this initiative fosters "
        "stronger collaboration and drives measurable business outcomes.",
        1,
        "corporate_ai",
    ),
    (
        "To achieve sustainable scalability, engineering leadership must align technical investments "
        "with strategic priorities. Consequently, standardized deployment templates optimize delivery "
        "velocity while maintaining strict reliability targets. Moreover, cross-functional visibility "
        "facilitates proactive risk management and enhances operational resilience across all "
        "regional business units.",
        1,
        "corporate_ai",
    ),
    (
        "Effective stakeholder communication underpins successful digital transformation initiatives. "
        "Specifically, structured reporting cadences ensure alignment across product, design, and "
        "operations teams. Additionally, transparent roadmap tracking fosters accountability and "
        "supports timely decision making. Overall, disciplined execution enables organizations to "
        "maximize return on investment.",
        1,
        "corporate_ai",
    ),
    (
        "Modern financial platforms leverage automated reconciliation engines to eliminate manual "
        "processing delays. Moreover, real-time anomaly detection enhances compliance oversight and "
        "protects transactional integrity. Furthermore, intuitive self-service reporting empowers "
        "finance leaders to optimize liquidity planning and accelerate monthly close cycles.",
        1,
        "corporate_ai",
    ),
    (
        "Our product ecosystem integrates seamlessly with enterprise identity providers to ensure "
        "robust access governance. Additionally, role-based permissions streamline administrative "
        "management across growing distributed teams. Consequently, organizations benefit from "
        "enhanced security posture without sacrificing everyday user productivity or convenience.",
        1,
        "corporate_ai",
    ),
    (
        "Implementing a centralized knowledge repository enhances organizational agility and reduces "
        "redundant effort. Specifically, semantic search capabilities enable employees to locate "
        "relevant documentation rapidly. Furthermore, structured taxonomy management ensures content "
        "accuracy over time. Therefore, teams remain well-equipped to respond to evolving market "
        "requirements.",
        1,
        "corporate_ai",
    ),
    (
        "Our sustainability strategy focuses on optimizing cloud compute utilization across global "
        "regions. Moreover, workload consolidation reduces unnecessary energy expenditure while "
        "maintaining predictable service levels. Additionally, transparent carbon reporting supports "
        "regulatory alignment and underscores our ongoing commitment to responsible innovation.",
        1,
        "corporate_ai",
    ),
    (
        "Continuous feedback loops are essential for delivering exceptional customer experiences at "
        "scale. Specifically, automated sentiment analysis identifies emerging friction points before "
        "they impact retention metrics. Furthermore, prioritized backlog triage ensures engineering "
        "resources focus on high-value enhancements that drive sustained adoption.",
        1,
        "corporate_ai",
    ),
    (
        "Deploying a modern developer experience platform streamlines local environment setup across "
        "new hires. Additionally, standardized observability templates ensure rapid debugging during "
        "production incidents. Consequently, software delivery teams achieve higher deployment "
        "frequency alongside significantly reduced mean time to recovery.",
        1,
        "corporate_ai",
    ),
    (
        "Strategic vendor consolidation simplifies procurement governance and optimizes annual "
        "software spend. Moreover, unified contract analytics provides actionable visibility into "
        "renewal timelines and seat utilization. Overall, this structured approach enhances budget "
        "predictability and fosters stronger long-term supplier partnerships.",
        1,
        "corporate_ai",
    ),
    # --- human_tech (14) ---
    (
        "PostgreSQL 17 handles 100 connections per small instance cleanly. Why did our staging deploy "
        "stall yesterday? Two processes raced on the migration lock during rollout, so we capped the "
        "API pool at five connections and moved schema upgrades into a pre-deploy step. Latency fell "
        "to 14 ms by 18:00 UTC.",
        0,
        "human_tech",
    ),
    (
        "Cut the query budget in half first. Then watch what breaks under load. We ran 20 concurrent "
        "readers against a cold cache on a 4-core laptop; median response stayed under 45 ms, while "
        "the 95th percentile touched 158 ms. Nobody needed a neural index when plain tsvector "
        "cover-density ranking answered 98% of uploads accurately.",
        0,
        "human_tech",
    ),
    (
        "Wait for the lease to expire before taking over a stalled job, or two workers will write "
        "over each other's checkpoints in the lg schema. Adding a monotonic fencing token fixed the "
        "split-brain race inside a single transaction. Crash recovery now resumes finished tasks in "
        "under one second.",
        0,
        "human_tech",
    ),
    (
        "Neon separates stateless compute from cloud object storage, which lets a test branch fork "
        "without copying terabytes on disk. Still, there is a catch with connection poolers. PgBouncer "
        "rejects server-side prepared statements in transaction mode unless prepare_threshold=0 is "
        "explicitly passed by psycopg 3.",
        0,
        "human_tech",
    ),
    (
        "Keep emails verified before honoring any workspace invite. Why? Because an attacker could "
        "claim an unverified address that matches a pending admin invitation and inherit full access "
        "by mistake. Requiring an explicit confirmation step closes that gap completely.",
        0,
        "human_tech",
    ),
    (
        "Our first backup drill failed because nobody had tested restoring schema lg alongside "
        "public. Once we scripted a clean dump into an isolated local instance, restore completed "
        "in 3.2 seconds and all 398 integration assertions passed.",
        0,
        "human_tech",
    ),
    (
        "When the free Render database expired after thirty days, /healthz kept serving cleanly "
        "with HTTP 200 while /api/v1/status reported dns_unresolved. Operators spotted the exact "
        "fix immediately, pointed AOS_DATABASE_URL at Neon Singapore, and watched migrations self-heal.",
        0,
        "human_tech",
    ),
    (
        "Browser tests caught a subtle overlap on 1280px screens: the live model badge floated right "
        "over the last navigation tab whenever workspace names grew past twenty characters. Adding "
        "min-width: 0 and clean flex shrinkage solved it without hiding any link.",
        0,
        "human_tech",
    ),
    (
        "Look at why the regex froze the tab. On an unclosed bracket string, every retry scanned "
        "straight to EOF—classic quadratic backtracking. Replacing it with a single-pass index "
        "scanner dropped worst-case runtime from 1,772 ms down to 0.30 ms on a 50 KB paste.",
        0,
        "human_tech",
    ),
    (
        "Don't hold a Postgres connection open while awaiting a 10 MB file upload! Under a tiny "
        "connection pool, two slow mobile clients can starve the entire API for 30 seconds. Read "
        "the bytes first, parse the PDF outside the lock, then open a short write transaction.",
        0,
        "human_tech",
    ),
    (
        "We thought our SSE leak was Python memory. It wasn't. tracemalloc only saw 3.4 KB per "
        "client, yet OS RSS jumped 15.2 MB across 20 runs—OpenSSL CA stores living inside C heap "
        "outside Python's allocator. Caching one SSLContext stopped the bleed instantly.",
        0,
        "human_tech",
    ),
    (
        "Five concurrent tasks sharing a 3-second arXiv sleep lock stalled for 9.5 seconds even "
        "with a 100 ms mock server! Moving time.sleep() outside the mutex (reserving only the "
        "timestamp slot under lock) kept the exact polite rate limit without blocking peers.",
        0,
        "human_tech",
    ),
    (
        "That diff bug hurt. Shifting 100 lines down broke Myers' 512-step cap, and greedy resync "
        "reported only 7 matching lines out of 3,333—a 99.8% false diff. Switching to Patience "
        "unique-line anchors fixed alignment and ran 15x faster.",
        0,
        "human_tech",
    ),
    (
        "Never trust a single benchmark run on Windows after sleep. One test spiked to 167 seconds "
        "purely because the VM throttled mid-run! We always take medians of five warm runs, log "
        "cold and hot separately, and keep the exact script committed for reviewers.",
        0,
        "human_tech",
    ),
    # --- human_journalistic (12) ---
    (
        'The CEO told analysts on Tuesday that "uptime hit 99.94% across three regions," even though '
        "a router fault dropped Sydney traffic for six minutes in April. Short answer: keep the retry "
        "queue bounded. Engineers already shipped the patch, and error counts returned to baseline "
        "before market open.",
        0,
        "human_journalistic",
    ),
    (
        "Short sentences hit harder. Longer explanations carry nuance when trade-offs depend on "
        "hardware limits, regional routing hops, or cold-start budgets that stretch past 45 seconds "
        "on free hosting tiers. Mix both deliberately, and readers stay awake through page ten.",
        0,
        "human_journalistic",
    ),
    (
        "Don't chase black-box AI detector scores that drift every month. Measure what can actually "
        "be audited: unquoted 5-gram overlap against cited passages, burstiness across sentence gaps, "
        "and whether a quoted string survived an automated edit byte-for-byte.",
        0,
        "human_journalistic",
    ),
    (
        "Writing clearly for an executive does not mean stripping technical facts. Lead with the "
        "decision and cost ceiling—say, $10 per pilot—then back it with three concrete numbers and a "
        "single-line risk note at the end.",
        0,
        "human_journalistic",
    ),
    (
        "Why did the startup kill its own chat sidebar? Support tickets spiked after users stopped "
        "reading error banners hidden behind floating widgets. Once the team ripped it out, setup "
        "time fell from eleven minutes to four—and NPS climbed nine points.",
        0,
        "human_journalistic",
    ),
    (
        "Cities love announcing flashy sensor pilots. Maintaining them three winters later is another "
        "story. Salt ruins curb housings by February, battery swaps miss budget cycles, and half the "
        "dashboards quietly freeze before the ribbon-cutting press release fades.",
        0,
        "human_journalistic",
    ),
    (
        "Ask five engineers what 'done' means and you'll hear six answers. Ship the smallest slice "
        "you can test on Friday morning, watch real logs instead of dashboards, and delete code "
        "that nobody calls—even if it took two weeks to write.",
        0,
        "human_journalistic",
    ),
    (
        "The lab's power bill doubled in July, not because training jobs grew bigger, but because "
        "four dev boxes sat idle spinning busy-wait loops all weekend. Nobody noticed until finance "
        "flagged a single weird line item on Monday afternoon.",
        0,
        "human_journalistic",
    ),
    (
        "Prices dropped fast once two regional foundries cleared yield targets. Still, buyers aren't "
        "rushing long-term contracts. Memories of 2022 shortages linger, and CFOs now ask for exit "
        "clauses before signing anything longer than twelve months.",
        0,
        "human_journalistic",
    ),
    (
        "Good documentation reads like a field guide written by someone who got paged at 3 a.m. "
        "Skip the grand vision statement. Put the failing error code first, show the exact command "
        "that unblocks it, and explain what not to delete.",
        0,
        "human_journalistic",
    ),
    (
        "She didn't rewrite the whole app. Just one hot loop. Profiling showed 84% of CPU time "
        "burning inside repeated JSON dumps for 100 identical viewers watching the same live log. "
        "Pre-serializing each frame once made the cluster yawn.",
        0,
        "human_journalistic",
    ),
    (
        "Margins got squeezed when free-tier users quadrupled overnight. Could caching save the "
        "month? Barely—write-heavy bursts bypassed Redis anyway. What worked was batching 300 "
        "tiny status updates into six SQL statements.",
        0,
        "human_journalistic",
    ),
    # --- human_academic (10) ---
    (
        "Two scorers read twenty blind reports over a quiet Friday afternoon in November. Did they "
        "agree on unsupported claims? Mostly, yes—Cohen's kappa reached 0.74—but edge cases popped "
        "up whenever an author quoted a press release verbatim without checking the underlying table.",
        0,
        "human_academic",
    ),
    (
        "Academic peer review rarely catches swapped percentages unless someone checks every footnote "
        "side by side. Look at row four of the appendix: revenue rose 12.4%, yet the summary claimed "
        "14.2%. Simple deterministic set-difference caught that typo in milliseconds—no LLM required.",
        0,
        "human_academic",
    ),
    (
        "Our baseline missed short two-sentence notes badly. Why? With fewer than 35 words, sample "
        "variance overwhelms any burstiness ratio, so a single 25-word clause flips the verdict. We "
        "report low-confidence warnings rather than pretending the estimator knows better.",
        0,
        "human_academic",
    ),
    (
        "We kept the validation split strictly document-level so no paragraph appeared in both train "
        "and test folds. Earlier drafts leaked duplicate sentences and inflated AUC to 0.99; fixing "
        "the split dropped accuracy by seven points—painful, but honest.",
        0,
        "human_academic",
    ),
    (
        "Table 3 exposes a quirk most papers bury: F1 peaked at threshold 0.42, yet false alarms on "
        "concise lab memos tripled. Choosing 0.55 sacrificed four points of recall to spare reviewers "
        "useless noise during grading week.",
        0,
        "human_academic",
    ),
    (
        "Notice how hyphenated PDF line breaks wreck naive word tokenizers. When 'analy - sis' splits "
        "into two stray tokens, both hapax ratio and entropy drift upward. Cleaning layout artifacts "
        "before feature extraction cut variance across scanned IEEE reprints almost in half.",
        0,
        "human_academic",
    ),
    (
        "Replication failed on Ubuntu 22.04 with an older OpenBLAS wheel, producing drift in the "
        "fourth decimal place of SVD singular values. Pinning random seeds and reporting bootstrap "
        "intervals kept every hypothesis test conclusion unchanged.",
        0,
        "human_academic",
    ),
    (
        "Is a 3-gram overlap of 6% plagiarism? Usually not—standard phrases like 'Department of "
        "Computer Science' or 'statistically significant difference' repeat everywhere. Excluding "
        "quotes, citations, and boilerplate headings prevents embarrassing false accusations.",
        0,
        "human_academic",
    ),
    (
        "Qualitative interviews contradicted the survey numbers sharply. Students claimed they trusted "
        "automated citations, yet screen recordings showed 11 of 14 immediately clicked the raw PDF "
        "to double-check numbers before pasting a sentence.",
        0,
        "human_academic",
    ),
    (
        "We tested dropping the smallest feature set first—punctuation variety—expecting little "
        "harm. Surprise: Brier score degraded by 0.031, mainly because technical writers rely on "
        "em-dashes, colons, and parentheticals far more often than templated drafts.",
        0,
        "human_academic",
    ),
)


def _opener_repetition_rate(sentence_texts: list[str]) -> float:
    if len(sentence_texts) < 2:
        return 0.0
    openers: list[str] = []
    for sent in sentence_texts:
        tokens = [w.lower() for w in style.words(sent)]
        openers.append(" ".join(tokens[:2]) if len(tokens) >= 2 else (tokens[0] if tokens else ""))
    repeated_bi = sum(1 for a, b in pairwise(openers) if a and a == b)
    firsts = [o.split()[0] if o else "" for o in openers]
    repeated_uni = sum(1 for a, b in pairwise(firsts) if a and a == b)
    return min(1.0, (0.7 * repeated_bi + 0.3 * repeated_uni) / (len(openers) - 1))


def extract_features_v2(text: str, *, report: style.StyleReport | None = None) -> dict[str, float]:
    """Extract 10 scale-invariant stylometric features (CV winsorized to [0, 0.85])."""
    rep = report if report is not None else style.analyze(text)
    toks = [w.lower() for w in style.words(text)]
    n_tok = len(toks)
    lower = text.lower()
    if n_tok:
        counts = Counter(toks)
        hapax = sum(1 for c in counts.values() if c == 1) / n_tok
        denom = math.log2(n_tok) if n_tok > 1 else 1.0
        norm_ent = min(1.0, rep.word_entropy_bits / denom) if denom > 0 else 0.0
        fn_ratio = sum(1 for t in toks if t in FUNCTION_WORDS) / n_tok
        trans_hits = sum(counts.get(m, 0) for m in TRANSITION_MARKERS)
        trans_per_1k = 1000.0 * trans_hits / n_tok
        hedge_hits = sum(lower.count(p) for p in PASSIVE_HEDGE_PATTERNS)
        hedge_per_1k = 1000.0 * hedge_hits / n_tok
    else:
        hapax = norm_ent = fn_ratio = trans_per_1k = hedge_per_1k = 0.0
    sent_texts = [s.text for s in rep.sentence_list]
    n_sents = max(1, len(sent_texts))
    punct_hits = sum(text.count(ch) for ch in ("?", "!", ";", ":", "—", "--", "(", ")"))
    punct_hits += len(re.findall(r"\b[a-z]+'[a-z]+\b", lower))
    punct_per_sent = min(3.0, punct_hits / n_sents)
    return {
        "sentence_length_cv": round(min(0.85, max(0.0, rep.sentence_length_cv)), 4),
        "vocabulary_mattr": round(rep.vocabulary_mattr, 4),
        "normalized_entropy": round(norm_ent, 4),
        "hapax_ratio": round(hapax, 4),
        "stock_phrases_per_1000_words": round(min(180.0, rep.stock_phrases_per_1000_words), 4),
        "opener_repetition_rate": round(_opener_repetition_rate(sent_texts), 4),
        "transition_density_per_1000": round(min(120.0, trans_per_1k), 4),
        "passive_hedge_per_1000": round(min(160.0, hedge_per_1k), 4),
        "function_word_ratio": round(fn_ratio, 4),
        "punctuation_variety_per_sent": round(punct_per_sent, 4),
    }


def lexical_ngrams(text: str) -> list[str]:
    """Unigrams + bigrams for Multinomial Naive Bayes (punctuation-stripped lowercase)."""
    toks = _TOK.findall(text.lower())
    grams = list(toks)
    grams.extend(f"{toks[i]}_{toks[i + 1]}" for i in range(len(toks) - 1))
    return grams


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


@dataclass(frozen=True)
class FittedLR:
    means: list[float]
    stds: list[float]
    weights: list[float]
    bias: float


@dataclass(frozen=True)
class FittedGNB:
    pos_means: list[float]
    pos_vars: list[float]
    neg_means: list[float]
    neg_vars: list[float]
    log_prior_odds: float


@dataclass(frozen=True)
class FittedMNB:
    vocab_llrs: dict[str, float]  # log P(tok|pos) - log P(tok|neg)
    log_prior_odds: float
    default_llr: float


def fit_logistic_regression(
    x_rows: list[list[float]], y: list[int], *, l2: float = 0.4, lr: float = 0.18, epochs: int = 900
) -> FittedLR:
    n, d = len(x_rows), len(x_rows[0])
    means = [sum(r[j] for r in x_rows) / n for j in range(d)]
    stds = [max(1e-6, math.sqrt(sum((r[j] - means[j]) ** 2 for r in x_rows) / n)) for j in range(d)]
    z_rows = [[max(-3.0, min(3.0, (r[j] - means[j]) / stds[j])) for j in range(d)] for r in x_rows]
    weights = [0.0] * d
    bias = 0.0
    for _ in range(epochs):
        gw = [0.0] * d
        gb = 0.0
        for row, label in zip(z_rows, y, strict=True):
            err = _sigmoid(bias + sum(weights[j] * row[j] for j in range(d))) - label
            gb += err
            for j in range(d):
                gw[j] += err * row[j]
        for j in range(d):
            weights[j] -= lr * (gw[j] / n + l2 * weights[j] / n)
        bias -= lr * (gb / n)
    return FittedLR(means=means, stds=stds, weights=weights, bias=bias)


def predict_lr(model: FittedLR, row: list[float]) -> float:
    z = [max(-3.0, min(3.0, (row[j] - model.means[j]) / model.stds[j])) for j in range(len(row))]
    return _sigmoid(model.bias + sum(model.weights[j] * z[j] for j in range(len(z))))


def fit_gaussian_nb(x_rows: list[list[float]], y: list[int], *, var_smooth: float = 0.15) -> FittedGNB:
    d = len(x_rows[0])
    pos = [r for r, label in zip(x_rows, y, strict=True) if label == 1]
    neg = [r for r, label in zip(x_rows, y, strict=True) if label == 0]
    global_vars = [
        max(1e-6, sum((r[j] - sum(x[j] for x in x_rows) / len(x_rows)) ** 2 for r in x_rows) / len(x_rows))
        for j in range(d)
    ]
    pos_means = [sum(r[j] for r in pos) / len(pos) for j in range(d)]
    neg_means = [sum(r[j] for r in neg) / len(neg) for j in range(d)]
    pos_vars = [
        sum((r[j] - pos_means[j]) ** 2 for r in pos) / len(pos) + var_smooth * global_vars[j]
        for j in range(d)
    ]
    neg_vars = [
        sum((r[j] - neg_means[j]) ** 2 for r in neg) / len(neg) + var_smooth * global_vars[j]
        for j in range(d)
    ]
    return FittedGNB(
        pos_means=pos_means,
        pos_vars=pos_vars,
        neg_means=neg_means,
        neg_vars=neg_vars,
        log_prior_odds=math.log(len(pos) / len(neg)),
    )


def predict_gnb(model: FittedGNB, row: list[float], *, temperature: float = 0.45) -> float:
    llr = model.log_prior_odds
    for j, val in enumerate(row):
        lp = -0.5 * math.log(model.pos_vars[j]) - ((val - model.pos_means[j]) ** 2) / (
            2.0 * model.pos_vars[j]
        )
        ln = -0.5 * math.log(model.neg_vars[j]) - ((val - model.neg_means[j]) ** 2) / (
            2.0 * model.neg_vars[j]
        )
        llr += max(-4.0, min(4.0, lp - ln))
    return _sigmoid(llr * temperature)


def fit_multinomial_nb(texts: list[str], y: list[int], *, alpha: float = 1.0, top_k: int = 180) -> FittedMNB:
    pos_counts: Counter[str] = Counter()
    neg_counts: Counter[str] = Counter()
    doc_freq: Counter[str] = Counter()
    for text, label in zip(texts, y, strict=True):
        grams = lexical_ngrams(text)
        doc_freq.update(set(grams))
        if label == 1:
            pos_counts.update(grams)
        else:
            neg_counts.update(grams)
    # Keep tokens seen in >= 2 training docs (prevents overfitting rare topic nouns).
    vocab = [tok for tok, df in doc_freq.items() if df >= 2]
    v_size = max(1, len(vocab))
    pos_total = sum(pos_counts[t] for t in vocab) + alpha * v_size
    neg_total = sum(neg_counts[t] for t in vocab) + alpha * v_size
    raw_llrs = {
        tok: math.log((pos_counts[tok] + alpha) / pos_total) - math.log((neg_counts[tok] + alpha) / neg_total)
        for tok in vocab
    }
    selected = dict(sorted(raw_llrs.items(), key=lambda kv: abs(kv[1]), reverse=True)[:top_k])
    pos_n = max(1, sum(y))
    neg_n = max(1, len(y) - pos_n)
    return FittedMNB(
        vocab_llrs=selected,
        log_prior_odds=math.log(pos_n / neg_n),
        default_llr=0.0,
    )


def predict_mnb(model: FittedMNB, text: str, *, temperature: float = 0.28) -> float:
    # Sublinear log(1 + tf) weighting prevents one repeated word from dominating long PDFs.
    counts = Counter(lexical_ngrams(text))
    llr = model.log_prior_odds
    for tok, tf in counts.items():
        if tok in model.vocab_llrs:
            llr += (1.0 + math.log(tf)) * model.vocab_llrs[tok]
    return _sigmoid(llr * temperature)


def roc_auc(probs: list[float], labels: list[int]) -> float:
    pos = [p for p, y in zip(probs, labels, strict=True) if y == 1]
    neg = [p for p, y in zip(probs, labels, strict=True) if y == 0]
    if not pos or not neg:
        return 1.0
    wins = sum(1.0 if p > q else (0.5 if p == q else 0.0) for p in pos for q in neg)
    return wins / (len(pos) * len(neg))


def pr_auc(probs: list[float], labels: list[int]) -> float:
    total_pos = sum(labels)
    if total_pos == 0:
        return 1.0
    # Group equal-score ties so a constant baseline (e.g. majority class) gets pos_rate = 0.50
    # instead of an order-dependent 1.0.
    buckets: dict[float, list[int]] = {}
    for p, y in zip(probs, labels, strict=True):
        buckets.setdefault(p, []).append(y)
    seen = 0
    tp = 0
    prev_recall = 0.0
    area = 0.0
    for score in sorted(buckets, reverse=True):
        ys = buckets[score]
        seen += len(ys)
        tp += sum(ys)
        recall = tp / total_pos
        precision = tp / seen
        area += (recall - prev_recall) * precision
        prev_recall = recall
    return area


def metrics_for(probs: list[float], labels: list[int], *, threshold: float = 0.5) -> dict[str, object]:
    tp = sum(1 for p, y in zip(probs, labels, strict=True) if p >= threshold and y == 1)
    fp = sum(1 for p, y in zip(probs, labels, strict=True) if p >= threshold and y == 0)
    tn = sum(1 for p, y in zip(probs, labels, strict=True) if p < threshold and y == 0)
    fn = sum(1 for p, y in zip(probs, labels, strict=True) if p < threshold and y == 1)
    n = len(labels)
    acc = (tp + tn) / n
    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = 2 * prec * rec / max(1e-9, prec + rec)
    brier = sum((p - y) ** 2 for p, y in zip(probs, labels, strict=True)) / n
    auc = roc_auc(probs, labels)
    # 1,000-resample bootstrap 95% CI on ROC-AUC and Accuracy (fixed seed).
    rng = random.Random(1337)
    boot_aucs: list[float] = []
    boot_accs: list[float] = []
    for _ in range(1000):
        idxs = [rng.randrange(n) for _ in range(n)]
        bp = [probs[i] for i in idxs]
        by = [labels[i] for i in idxs]
        boot_accs.append(sum((p >= threshold) == bool(y) for p, y in zip(bp, by, strict=True)) / n)
        if 0 < sum(by) < n:
            boot_aucs.append(roc_auc(bp, by))
    boot_accs.sort()
    boot_aucs.sort()
    return {
        "accuracy": round(acc, 4),
        "accuracy_ci95": [round(boot_accs[25], 4), round(boot_accs[974], 4)],
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "roc_auc": round(auc, 4),
        "roc_auc_ci95": (
            [
                round(boot_aucs[int(0.025 * len(boot_aucs))], 4),
                round(boot_aucs[int(0.975 * len(boot_aucs))], 4),
            ]
            if boot_aucs
            else [round(auc, 4), round(auc, 4)]
        ),
        "pr_auc": round(pr_auc(probs, labels), 4),
        "brier": round(brier, 4),
        "confusion": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
    }


def evaluate() -> dict[str, object]:
    n = len(_CORPUS)
    texts = [t for t, _, _ in _CORPUS]
    labels = [y for _, y, _ in _CORPUS]
    slices = [s for _, _, s in _CORPUS]
    feat_rows = [[extract_features_v2(t)[f] for f in FEATURE_NAMES] for t in texts]

    rng = random.Random(42)
    pos_idx = [i for i, y in enumerate(labels) if y == 1]
    neg_idx = [i for i, y in enumerate(labels) if y == 0]
    rng.shuffle(pos_idx)
    rng.shuffle(neg_idx)

    preds: dict[str, list[float]] = {
        "majority_baseline": [0.0] * n,
        "logistic_regression": [0.0] * n,
        "gaussian_nb": [0.0] * n,
        "multinomial_nb": [0.0] * n,
        "ensemble": [0.0] * n,
    }
    for fold in range(5):
        val_set = {idx for k, idx in enumerate(pos_idx) if k % 5 == fold} | {
            idx for k, idx in enumerate(neg_idx) if k % 5 == fold
        }
        tr_idx = [i for i in range(n) if i not in val_set]
        va_idx = sorted(val_set)
        x_tr, y_tr, t_tr = (
            [feat_rows[i] for i in tr_idx],
            [labels[i] for i in tr_idx],
            [texts[i] for i in tr_idx],
        )
        maj = sum(y_tr) / len(y_tr)
        lr = fit_logistic_regression(x_tr, y_tr)
        gnb = fit_gaussian_nb(x_tr, y_tr)
        mnb = fit_multinomial_nb(t_tr, y_tr)
        for i in va_idx:
            p_lr = predict_lr(lr, feat_rows[i])
            p_gnb = predict_gnb(gnb, feat_rows[i])
            p_mnb = predict_mnb(mnb, texts[i])
            preds["majority_baseline"][i] = maj
            preds["logistic_regression"][i] = p_lr
            preds["gaussian_nb"][i] = p_gnb
            preds["multinomial_nb"][i] = p_mnb
            preds["ensemble"][i] = 0.45 * p_lr + 0.25 * p_gnb + 0.30 * p_mnb

    slice_report: dict[str, dict[str, object]] = {}
    for slice_name in sorted(set(slices)):
        idxs = [i for i, s in enumerate(slices) if s == slice_name]
        correct = sum((preds["ensemble"][i] >= 0.5) == bool(labels[i]) for i in idxs)
        mean_p = sum(preds["ensemble"][i] for i in idxs) / len(idxs)
        slice_report[slice_name] = {
            "count": len(idxs),
            "label": labels[idxs[0]],
            "accuracy": round(correct / len(idxs), 4),
            "mean_prob": round(mean_p, 4),
        }

    # Final deployment models fit on the full 72-document balanced corpus.
    final_lr = fit_logistic_regression(feat_rows, labels)
    final_gnb = fit_gaussian_nb(feat_rows, labels)
    final_mnb = fit_multinomial_nb(texts, labels)

    return {
        "n_samples": n,
        "cv_folds": 5,
        "features": list(FEATURE_NAMES),
        "weights_ensemble": {"logistic_regression": 0.45, "gaussian_nb": 0.25, "multinomial_nb": 0.30},
        "cv_metrics": {name: metrics_for(ps, labels) for name, ps in preds.items()},
        "slice_analysis": slice_report,
        "lr": {
            "means": [round(v, 6) for v in final_lr.means],
            "stds": [round(v, 6) for v in final_lr.stds],
            "weights": [round(v, 6) for v in final_lr.weights],
            "bias": round(final_lr.bias, 6),
        },
        "gnb": {
            "pos_means": [round(v, 6) for v in final_gnb.pos_means],
            "pos_vars": [round(v, 6) for v in final_gnb.pos_vars],
            "neg_means": [round(v, 6) for v in final_gnb.neg_means],
            "neg_vars": [round(v, 6) for v in final_gnb.neg_vars],
            "log_prior_odds": round(final_gnb.log_prior_odds, 6),
        },
        "mnb": {
            "log_prior_odds": round(final_mnb.log_prior_odds, 6),
            "vocab_llrs": {k: round(v, 6) for k, v in sorted(final_mnb.vocab_llrs.items())},
        },
    }


if __name__ == "__main__":
    artifact = evaluate()
    out_path = Path(__file__).with_name("stylometry_benchmark.json")
    out_path.write_text(json.dumps(artifact, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {k: artifact[k] for k in ("n_samples", "cv_folds", "cv_metrics", "slice_analysis")}, indent=2
        )
    )
