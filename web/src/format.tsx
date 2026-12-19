import type { Stat } from "./types";

export function isStat(v: unknown): v is Stat {
  return typeof v === "object" && v !== null && "mean" in v;
}

export function fmtStat(v: unknown, kind: "num" | "pct" | "int" = "num", digits = 3): string {
  if (!isStat(v)) return "–";
  const sd = v.n > 1 ? v.std : null;
  if (kind === "pct") return `${(v.mean * 100).toFixed(0)}%${sd !== null ? ` ± ${(sd * 100).toFixed(0)}` : ""}`;
  if (kind === "int") return `${v.mean.toFixed(0)}${sd !== null ? ` ± ${sd.toFixed(0)}` : ""}`;
  return `${v.mean.toFixed(digits)}${sd !== null ? ` ± ${sd.toFixed(digits)}` : ""}`;
}

/** Recharts tooltip formatter: numbers with fixed digits and an optional unit. */
export const numFmt = (digits = 3, unit = "") => (v: unknown) =>
  typeof v === "number" ? `${v.toFixed(digits)}${unit}` : String(v ?? "–");

/** Legend formatter: series identity comes from the swatch; text stays in the text colour. */
export const legendText = (value: unknown) => <span style={{ color: "#191919" }}>{String(value)}</span>;

/** Probability as a percentage with two significant digits (raw model scores can be tiny). */
export const fmtProb = (p: number | null | undefined) =>
  p == null ? "–" : `${Number((p * 100).toPrecision(2)).toLocaleString("en-US", { maximumSignificantDigits: 2 })}%`;
