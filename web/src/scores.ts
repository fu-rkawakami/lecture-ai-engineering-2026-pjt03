export type Matrix = { tp: number; tn: number; fp: number; fn: number };

export function scores(m: Matrix): {
  count: number;
  agreement: string;
  recall: string;
  falsePositive: string;
  missed: string;
} {
  const { tp, tn, fp, fn } = m;
  const count = tp + tn + fp + fn;
  const pct = (num: number, den: number): string =>
    den === 0 ? "未測定" : `${((num / den) * 100).toFixed(1)}%`;

  return {
    count,
    agreement: pct(tp + tn, count),
    recall: pct(tp, tp + fn),
    falsePositive: pct(fp, fp + tn),
    missed: pct(fn, tp + fn),
  };
}
