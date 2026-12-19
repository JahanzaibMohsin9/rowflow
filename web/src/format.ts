// One BRL formatter for the whole app: integer cents in, tabular digits out.

import type { Cents } from "./types";

const brl = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "BRL",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export const centsValue = (v: Cents | null): number | null =>
  v === null || v === undefined ? null : typeof v === "number" ? v : Number(v);

export const fmt = (v: Cents | null): string => {
  const n = centsValue(v);
  return n === null ? "Missing" : brl.format(n / 100);
};

export const fmtSigned = (v: Cents | null): string => {
  const n = centsValue(v);
  if (n === null) return "—";
  return (n > 0 ? "+" : "") + brl.format(n / 100);
};

export const fmtPlain = (n: number): string => brl.format(n / 100);

export const fmtInt = (n: number): string => new Intl.NumberFormat("en-US").format(n);
