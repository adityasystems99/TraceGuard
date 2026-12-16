import type { ReactNode } from "react";
import type { Stat } from "../types";

export function Card({ title, children, note }: { title?: string; children: ReactNode; note?: ReactNode }) {
  return (
    <section className="card">
      {title && <h3>{title}</h3>}
      {children}
      {note && <p className="note">{note}</p>}
    </section>
  );
}

export function StatTile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="tile">
      <div className="tile-value">{value}</div>
      <div className="tile-label">{label}</div>
      {sub && <div className="tile-sub">{sub}</div>}
    </div>
  );
}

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

/** Tiny markdown renderer for the interview notes (headings, lists, bold, code, paragraphs). */
export function Markdown({ text }: { text: string }) {
  const inline = (s: string) =>
    s
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*]+)\*/g, "<em>$1</em>");
  const html: string[] = [];
  let list = false;
  let para: string[] = [];
  const flush = () => {
    if (para.length) html.push(`<p>${inline(para.join(" "))}</p>`);
    para = [];
  };
  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    const li = line.match(/^\s*[-*] (.*)/);
    const cont = line.match(/^\s{2,}(\S.*)/); // continuation of a wrapped list item
    if (list && cont && !li) {
      html[html.length - 1] = html[html.length - 1].replace("</li>", ` ${inline(cont[1])}</li>`);
      continue;
    }
    if (!li && list) {
      html.push("</ul>");
      list = false;
    }
    if (/^#{1,4} /.test(line)) {
      flush();
      const level = line.match(/^#+/)![0].length;
      html.push(`<h${level + 1}>${inline(line.replace(/^#+ /, ""))}</h${level + 1}>`);
    } else if (li) {
      flush();
      if (!list) {
        html.push("<ul>");
        list = true;
      }
      html.push(`<li>${inline(li[1])}</li>`);
    } else if (line === "---") {
      flush();
      html.push("<hr/>");
    } else if (line) {
      para.push(line);
    } else {
      flush();
    }
  }
  flush();
  if (list) html.push("</ul>");
  return <div className="markdown" dangerouslySetInnerHTML={{ __html: html.join("\n") }} />;
}

/** Recharts tooltip formatter: numbers with fixed digits and an optional unit. */
export const numFmt = (digits = 3, unit = "") => (v: unknown) =>
  typeof v === "number" ? `${v.toFixed(digits)}${unit}` : String(v ?? "–");

/** Legend formatter: series identity comes from the swatch; text stays in the text colour. */
export const legendText = (value: unknown) => <span style={{ color: "#191919" }}>{String(value)}</span>;
