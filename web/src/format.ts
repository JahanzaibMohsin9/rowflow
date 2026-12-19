// One money formatter for the whole app. Integer cents in, exact BigInt
// arithmetic out — values above the JS safe-integer range (arriving as
// strings) are never converted back to Number. The currency only changes
// the symbol; every supported currency has two minor-unit digits. BRL is
// the default, so the sample and existing runs format exactly as before.

import type { Cents } from "./types";

export const CURRENCIES = ["BRL", "USD", "EUR", "GBP"] as const;
export type Currency = (typeof CURRENCIES)[number];

const SYMBOLS: Record<string, string> = { BRL: "R$ ", USD: "$", EUR: "€", GBP: "£" };
export const currencySymbol = (code: string): string =>
  (SYMBOLS[code] ?? code + " ").trim();

export const centsBig = (v: Cents | null | undefined): bigint | null => {
  if (v === null || v === undefined) return null;
  if (typeof v === "number") return BigInt(Math.trunc(v));
  return BigInt(v);
};

const group = (digits: string): string =>
  digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");

export function formatCents(cents: bigint, currency: string = "BRL"): string {
  const negative = cents < 0n;
  const abs = negative ? -cents : cents;
  const units = abs / 100n;
  const frac = (abs % 100n).toString().padStart(2, "0");
  const symbol = SYMBOLS[currency] ?? currency + " ";
  return `${negative ? "-" : ""}${symbol}${group(units.toString())}.${frac}`;
}

export const fmt = (v: Cents | null | undefined, currency: string = "BRL"): string => {
  const n = centsBig(v);
  return n === null ? "Missing" : formatCents(n, currency);
};

export const fmtSigned = (v: Cents | null | undefined, currency: string = "BRL"): string => {
  const n = centsBig(v);
  if (n === null) return "—";
  const text = formatCents(n, currency);
  return n > 0n ? "+" + text : text;
};

export const fmtInt = (n: number): string => new Intl.NumberFormat("en-US").format(n);
