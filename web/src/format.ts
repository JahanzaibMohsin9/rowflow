// One BRL formatter for the whole app. Integer cents in, exact BigInt
// arithmetic out — values above the JS safe-integer range (arriving as
// strings) are never converted back to Number.

import type { Cents } from "./types";

export const centsBig = (v: Cents | null | undefined): bigint | null => {
  if (v === null || v === undefined) return null;
  if (typeof v === "number") return BigInt(Math.trunc(v));
  return BigInt(v);
};

const group = (digits: string): string =>
  digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");

export function formatCents(cents: bigint): string {
  const negative = cents < 0n;
  const abs = negative ? -cents : cents;
  const reais = abs / 100n;
  const frac = (abs % 100n).toString().padStart(2, "0");
  return `${negative ? "-" : ""}R$ ${group(reais.toString())}.${frac}`;
}

export const fmt = (v: Cents | null | undefined): string => {
  const n = centsBig(v);
  return n === null ? "Missing" : formatCents(n);
};

export const fmtSigned = (v: Cents | null | undefined): string => {
  const n = centsBig(v);
  if (n === null) return "—";
  const text = formatCents(n);
  return n > 0n ? "+" + text : text;
};

export const fmtInt = (n: number): string => new Intl.NumberFormat("en-US").format(n);
