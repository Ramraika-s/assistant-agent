import type { AuditEventResponse } from "../types";

const FORMULA_PREFIX_RE = /^[=+\-@\t\r]/;

const CSV_COLUMNS: ReadonlyArray<keyof AuditEventResponse> = [
  "id",
  "session_id",
  "tool_name",
  "policy_tier",
  "decision",
  "approval_status",
  "approved_by",
  "duration_ms",
  "created_at",
  "arguments_json",
  "dry_run_preview",
  "result_summary",
  "error_text",
];

export function formatAuditJson(rows: readonly AuditEventResponse[]): string {
  return `${JSON.stringify(rows, null, 2)}\n`;
}

export function escapeCsvField(value: unknown): string {
  if (value === null || value === undefined) {
    return "";
  }
  let str = String(value);
  if (FORMULA_PREFIX_RE.test(str)) {
    str = `'${str}`;
  }
  if (str.includes('"') || str.includes(",") || str.includes("\n") || str.includes("\r")) {
    return `"${str.replaceAll('"', '""')}"`;
  }
  return str;
}

export function formatAuditCsv(rows: readonly AuditEventResponse[]): string {
  const header = CSV_COLUMNS.join(",");
  const lines = rows.map((row) => CSV_COLUMNS.map((col) => escapeCsvField(row[col])).join(","));
  return `${[header, ...lines].join("\r\n")}\r\n`;
}

export function makeAuditExportFilename(ext: "json" | "csv", now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  const stamp = [
    now.getFullYear(),
    pad(now.getMonth() + 1),
    pad(now.getDate()),
    "-",
    pad(now.getHours()),
    pad(now.getMinutes()),
    pad(now.getSeconds()),
  ].join("");
  return `assistant-agent-audit-${stamp}.${ext}`;
}

export function triggerFileDownload(content: string, filename: string, mimeType: string): void {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  try {
    anchor.click();
  } finally {
    anchor.remove();
    URL.revokeObjectURL(url);
  }
}
