export type DiffRow =
  | { kind: "same"; left: string; right: string }
  | { kind: "removed"; left: string; right: null }
  | { kind: "added"; left: null; right: string }
  | { kind: "changed"; left: string; right: string };

/** Above this many line pairs the quadratic DP table is replaced by Patience anchors / Myers / paired fallback. */
const MAX_CELLS = 400_000;
const MAX_SNAKE_D = 512;

/** Exact DP LCS on a bounded slice, returning raw same/removed/added rows. */
function diffSliceDp(before: string[], bStart: number, n: number, after: string[], aStart: number, m: number): DiffRow[] {
  const lcs: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    const bLine = before[bStart + i]!;
    const row = lcs[i]!;
    const nextRow = lcs[i + 1]!;
    for (let j = m - 1; j >= 0; j--) {
      row[j] = bLine === after[aStart + j]! ? nextRow[j + 1]! + 1 : Math.max(nextRow[j]!, row[j + 1]!);
    }
  }
  const raw: DiffRow[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (before[bStart + i] === after[aStart + j]) {
      raw.push({ kind: "same", left: before[bStart + i]!, right: after[aStart + j]! });
      i++;
      j++;
    } else if (lcs[i + 1]![j]! >= lcs[i]![j + 1]!) {
      raw.push({ kind: "removed", left: before[bStart + i++]!, right: null });
    } else {
      raw.push({ kind: "added", left: null, right: after[aStart + j++]! });
    }
  }
  while (i < n) raw.push({ kind: "removed", left: before[bStart + i++]!, right: null });
  while (j < m) raw.push({ kind: "added", left: null, right: after[aStart + j++]! });
  return raw;
}

type Snake = { x: number; y: number; u: number; v: number };

/** Bounded linear-space Myers middle-snake search; returns null if edit distance exceeds 2 * MAX_SNAKE_D. */
function findMiddleSnake(
  a: string[],
  a0: number,
  n: number,
  b: string[],
  b0: number,
  m: number,
): Snake | null {
  const delta = n - m;
  const odd = (delta & 1) !== 0;
  const maxD = Math.min(Math.ceil((n + m) / 2), MAX_SNAKE_D);
  const offset = maxD + 1;
  const vf = new Int32Array(2 * maxD + 3);
  const vb = new Int32Array(2 * maxD + 3);
  vf[offset + 1] = 0;
  vb[offset - 1] = n;

  for (let d = 0; d <= maxD; d++) {
    for (let k = -d; k <= d; k += 2) {
      let x =
        k === -d || (k !== d && vf[offset + k - 1]! < vf[offset + k + 1]!)
          ? vf[offset + k + 1]!
          : vf[offset + k - 1]! + 1;
      let y = x - k;
      const xStart = x;
      const yStart = y;
      while (x < n && y < m && a[a0 + x] === b[b0 + y]) {
        x++;
        y++;
      }
      vf[offset + k] = x;
      if (odd && k >= delta - (d - 1) && k <= delta + (d - 1)) {
        const c = k - delta;
        if (x >= vb[offset + c]!) {
          return { x: xStart, y: yStart, u: x, v: y };
        }
      }
    }

    for (let c = -d; c <= d; c += 2) {
      let x =
        c === d || (c !== -d && vb[offset + c - 1]! < vb[offset + c + 1]!)
          ? vb[offset + c - 1]!
          : vb[offset + c + 1]! - 1;
      let y = x - (c + delta);
      const u = x;
      const v = y;
      while (x > 0 && y > 0 && a[a0 + x - 1] === b[b0 + y - 1]) {
        x--;
        y--;
      }
      vb[offset + c] = x;
      if (!odd) {
        const k = c + delta;
        if (k >= -d && k <= d && vf[offset + k]! >= x && (u > 0 || v > 0)) {
          return { x, y, u, v };
        }
      }
    }
  }
  return null;
}

interface Anchor {
  ai: number;
  bj: number;
}

/** Find the Longest Increasing Subsequence of unique lines present exactly once in both slices.
 *  Runs in O(N + M + U log U) where U is the count of common unique lines. */
function findPatienceAnchors(
  a: string[],
  aStart: number,
  aEnd: number,
  b: string[],
  bStart: number,
  bEnd: number,
): { anchors: Anchor[]; anyCommon: boolean } {
  const uniqueA = new Map<string, number>();
  for (let i = aStart; i < aEnd; i++) {
    const line = a[i]!;
    uniqueA.set(line, uniqueA.has(line) ? -1 : i);
  }
  let anyCommon = false;
  const uniqueB = new Map<string, number>();
  for (let j = bStart; j < bEnd; j++) {
    const line = b[j]!;
    const ai = uniqueA.get(line);
    if (ai === undefined) continue;
    anyCommon = true;
    if (ai < 0) continue;
    uniqueB.set(line, uniqueB.has(line) ? -1 : j);
  }
  if (!anyCommon) return { anchors: [], anyCommon: false };

  // Insertion order of uniqueB is strictly ascending `bj`.
  const seq: Anchor[] = [];
  for (const [line, bj] of uniqueB.entries()) {
    if (bj < 0) continue;
    seq.push({ ai: uniqueA.get(line)!, bj });
  }
  const u = seq.length;
  if (u === 0) return { anchors: [], anyCommon: true };

  // Standard patience-sorting LIS on `ai` in O(U log U).
  const tailIdx: number[] = [];
  const prev = new Int32Array(u).fill(-1);
  for (let p = 0; p < u; p++) {
    const curAi = seq[p]!.ai;
    let lo = 0;
    let hi = tailIdx.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (seq[tailIdx[mid]!]!.ai < curAi) lo = mid + 1;
      else hi = mid;
    }
    if (lo > 0) prev[p] = tailIdx[lo - 1]!;
    tailIdx[lo] = p;
  }

  const anchors: Anchor[] = new Array(tailIdx.length);
  let k = tailIdx[tailIdx.length - 1]!;
  for (let idx = tailIdx.length - 1; idx >= 0; idx--) {
    anchors[idx] = seq[k]!;
    k = prev[k]!;
  }
  return { anchors, anyCommon: true };
}

/** Linear O(N + M) paired fallback when a huge slice shares no usable anchors. */
function emitPairedFallback(
  a: string[],
  aStart: number,
  aEnd: number,
  b: string[],
  bStart: number,
  bEnd: number,
  out: DiffRow[],
): void {
  const n = aEnd - aStart;
  const m = bEnd - bStart;
  const common = Math.min(n, m);
  for (let k = 0; k < common; k++) {
    out.push({ kind: "removed", left: a[aStart + k]!, right: null });
    out.push({ kind: "added", left: null, right: b[bStart + k]! });
  }
  for (let i = aStart + common; i < aEnd; i++) out.push({ kind: "removed", left: a[i]!, right: null });
  for (let j = bStart + common; j < bEnd; j++) out.push({ kind: "added", left: null, right: b[j]! });
}

function diffLarge(
  a: string[],
  aStart: number,
  aEnd: number,
  b: string[],
  bStart: number,
  bEnd: number,
  out: DiffRow[],
): void {
  let prefix = 0;
  let n = aEnd - aStart;
  let m = bEnd - bStart;
  while (prefix < n && prefix < m && a[aStart + prefix] === b[bStart + prefix]) {
    out.push({ kind: "same", left: a[aStart + prefix]!, right: b[bStart + prefix]! });
    prefix++;
  }
  aStart += prefix;
  bStart += prefix;
  n -= prefix;
  m -= prefix;

  let suffix = 0;
  while (suffix < n && suffix < m && a[aEnd - 1 - suffix] === b[bEnd - 1 - suffix]) {
    suffix++;
  }
  aEnd -= suffix;
  bEnd -= suffix;
  n -= suffix;
  m -= suffix;

  if (n === 0) {
    for (let j = bStart; j < bEnd; j++) out.push({ kind: "added", left: null, right: b[j]! });
  } else if (m === 0) {
    for (let i = aStart; i < aEnd; i++) out.push({ kind: "removed", left: a[i]!, right: null });
  } else if (n * m <= MAX_CELLS) {
    for (const row of diffSliceDp(a, aStart, n, b, bStart, m)) out.push(row);
  } else {
    const { anchors, anyCommon } = findPatienceAnchors(a, aStart, aEnd, b, bStart, bEnd);
    if (anchors.length > 0) {
      let curA = aStart;
      let curB = bStart;
      for (const anchor of anchors) {
        if (anchor.ai > curA || anchor.bj > curB) {
          diffLarge(a, curA, anchor.ai, b, curB, anchor.bj, out);
        }
        const line = a[anchor.ai]!;
        out.push({ kind: "same", left: line, right: line });
        curA = anchor.ai + 1;
        curB = anchor.bj + 1;
      }
      if (curA < aEnd || curB < bEnd) {
        diffLarge(a, curA, aEnd, b, curB, bEnd, out);
      }
    } else if (!anyCommon) {
      emitPairedFallback(a, aStart, aEnd, b, bStart, bEnd, out);
    } else {
      const snake = findMiddleSnake(a, aStart, n, b, bStart, m);
      if (snake && !((snake.x === n && snake.y === m) || (snake.u === 0 && snake.v === 0))) {
        diffLarge(a, aStart, aStart + snake.x, b, bStart, bStart + snake.y, out);
        for (let k = 0; k < snake.u - snake.x; k++) {
          const line = a[aStart + snake.x + k]!;
          out.push({ kind: "same", left: line, right: line });
        }
        diffLarge(a, aStart + snake.u, aEnd, b, bStart + snake.v, bEnd, out);
      } else {
        emitPairedFallback(a, aStart, aEnd, b, bStart, bEnd, out);
      }
    }
  }

  for (let s = 0; s < suffix; s++) {
    const line = a[aEnd + s]!;
    out.push({ kind: "same", left: line, right: line });
  }
}

function pairChangedRows(raw: DiffRow[]): DiffRow[] {
  const rows: DiffRow[] = [];
  for (let k = 0; k < raw.length; k++) {
    const row = raw[k]!;
    const next = raw[k + 1];
    if (row.kind === "removed" && next?.kind === "added") {
      rows.push({ kind: "changed", left: row.left, right: next.right });
      k++;
    } else {
      rows.push(row);
    }
  }
  return rows;
}

/** Line diff by longest common subsequence, as side-by-side rows. Common prefix/suffix lines
 *  are trimmed first in O(N), and large changed middles use Patience unique-line anchors
 *  (with linear-space Myers / paired fallback when no unique anchors exist) so early insertions
 *  never corrupt shifted unchanged lines. */
export function diffLines(before: string[], after: string[]): DiffRow[] {
  const n = before.length;
  const m = after.length;
  let prefix = 0;
  while (prefix < n && prefix < m && before[prefix] === after[prefix]) prefix++;

  let suffix = 0;
  while (suffix < n - prefix && suffix < m - prefix && before[n - 1 - suffix] === after[m - 1 - suffix]) {
    suffix++;
  }

  const midN = n - prefix - suffix;
  const midM = m - prefix - suffix;

  const raw: DiffRow[] = [];
  for (let i = 0; i < prefix; i++) {
    const line = before[i]!;
    raw.push({ kind: "same", left: line, right: line });
  }

  if (midN === 0) {
    for (let j = prefix; j < prefix + midM; j++) raw.push({ kind: "added", left: null, right: after[j]! });
  } else if (midM === 0) {
    for (let i = prefix; i < prefix + midN; i++) raw.push({ kind: "removed", left: before[i]!, right: null });
  } else if (midN * midM <= MAX_CELLS) {
    for (const row of diffSliceDp(before, prefix, midN, after, prefix, midM)) raw.push(row);
  } else {
    diffLarge(before, prefix, prefix + midN, after, prefix, prefix + midM, raw);
  }

  for (let s = 0; s < suffix; s++) {
    const line = before[n - suffix + s]!;
    raw.push({ kind: "same", left: line, right: line });
  }

  return pairChangedRows(raw);
}
