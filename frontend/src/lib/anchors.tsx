import type { ReactNode } from "react";

/** Factual anchors: figures, percentages, amounts, years and dates. These are what the fact
 *  lock and the reviewer's figure check compare exactly, so the verifier highlights them. */
const ANCHOR =
  /\b(?:\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.? \d{1,2},? \d{4})\b|[$€£₹]?\d[\d,]*(?:\.\d+)?(?:%|\s?(?:ms|s|GB|MB|KB|TB|x|M|K|k|RPS|QPS)\b)?(?!\w|[.,]\d)/g;

export function anchorsIn(text: string): string[] {
  const found = text.match(ANCHOR) ?? [];
  return [...new Set(found.map((a) => a.trim()).filter((a) => /\d/.test(a)))];
}

/** Text with each anchor wrapped in a <mark>; `found` marks anchors also present elsewhere
 *  (the cited passage) differently from those missing there. */
export function markAnchors(text: string, found?: Set<string>): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  for (const match of text.matchAll(ANCHOR)) {
    const value = match[0].trim();
    const start = match.index ?? 0;
    if (!/\d/.test(value)) continue;
    if (start > last) out.push(text.slice(last, start));
    const state = found === undefined ? "" : found.has(value) ? " anchor-found" : " anchor-missing";
    out.push(
      <mark key={`${start}-${value}`} className={`anchor${state}`}>
        {match[0]}
      </mark>,
    );
    last = start + match[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/** Which of the claim's anchors appear verbatim in the passage (whitespace-insensitive, and
 *  not as part of a longer number: "3" is not found in "13"). */
export function anchorsFound(claim: string, passage: string): { all: string[]; found: Set<string> } {
  const all = anchorsIn(claim);
  const flat = passage.replace(/\s+/g, " ");
  const present = (a: string) =>
    new RegExp(`(?<![\\d.,])${a.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![\\d])`).test(flat);
  return { all, found: new Set(all.filter(present)) };
}
