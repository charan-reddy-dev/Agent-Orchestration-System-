export type DiffRow =
  | { kind: "same"; left: string; right: string }
  | { kind: "removed"; left: string; right: null }
  | { kind: "added"; left: null; right: string }
  | { kind: "changed"; left: string; right: string };

/** Above this many line pairs the table would cost too much memory; fall back to pairing lines. */
const MAX_CELLS = 400_000;

/** Line diff by longest common subsequence, as side-by-side rows. A removal directly followed
 *  by an addition is shown as one changed row, so an edited claim lines up with its old text. */
export function diffLines(before: string[], after: string[]): DiffRow[] {
  const n = before.length;
  const m = after.length;
  if (n * m > MAX_CELLS) {
    return Array.from({ length: Math.max(n, m) }, (_, i): DiffRow => {
      const left = before[i];
      const right = after[i];
      if (left === undefined) return { kind: "added", left: null, right: right ?? "" };
      if (right === undefined) return { kind: "removed", left, right: null };
      return left === right ? { kind: "same", left, right } : { kind: "changed", left, right };
    });
  }
  const lcs: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      lcs[i]![j] = before[i] === after[j] ? lcs[i + 1]![j + 1]! + 1 : Math.max(lcs[i + 1]![j]!, lcs[i]![j + 1]!);
    }
  }
  const raw: DiffRow[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (before[i] === after[j]) {
      raw.push({ kind: "same", left: before[i]!, right: after[j]! });
      i++;
      j++;
    } else if (lcs[i + 1]![j]! >= lcs[i]![j + 1]!) {
      raw.push({ kind: "removed", left: before[i++]!, right: null });
    } else {
      raw.push({ kind: "added", left: null, right: after[j++]! });
    }
  }
  while (i < n) raw.push({ kind: "removed", left: before[i++]!, right: null });
  while (j < m) raw.push({ kind: "added", left: null, right: after[j++]! });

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
