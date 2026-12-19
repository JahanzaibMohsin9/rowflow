// The active run's currency, provided once by the run/sample view and read
// by every component that shows money. Defaults to BRL.

import { createContext, useContext } from "react";
import type { Cents } from "./types";
import { fmt, fmtSigned, formatCents } from "./format";

export const CurrencyContext = createContext<string>("BRL");

export function useMoney() {
  const currency = useContext(CurrencyContext);
  return {
    currency,
    fmt: (v: Cents | null | undefined) => fmt(v, currency),
    fmtSigned: (v: Cents | null | undefined) => fmtSigned(v, currency),
    formatCents: (n: bigint) => formatCents(n, currency),
  };
}
