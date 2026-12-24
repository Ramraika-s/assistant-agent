import { useEffect, useMemo } from "react";
import { ChevronLeft, ChevronRight, Check, Undo2, X } from "lucide-react";

import type { SessionChangeDiffResponse } from "../../types";

export interface FileDiffDrawerFileRef {
  path: string;
  rel_path: string;
  source?: "unreviewed" | "staged" | "summary";
  change_id?: string;
}

export interface FileDiffDrawerProps {
  open: boolean;
  files: FileDiffDrawerFileRef[];
  activeIndex: number;
  diff: SessionChangeDiffResponse | null;
  loading?: boolean;
  error?: string | null;
  busy?: boolean;
  onSelectIndex: (index: number) => void;
  onClose: () => void;
  onUndo?: (file: FileDiffDrawerFileRef) => Promise<void> | void;
  onKeep?: (file: FileDiffDrawerFileRef) => Promise<void> | void;
}

interface DiffLine {
  kind: "meta" | "hunk" | "add" | "del" | "ctx";
  oldLine: number | null;
  newLine: number | null;
  text: string;
}

function parseUnifiedDiff(unifiedDiff: string): DiffLine[] {
  if (!unifiedDiff) {
    return [];
  }
  const lines: DiffLine[] = [];
  let oldNum = 0;
  let newNum = 0;
  const hunkRe = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

  for (const raw of unifiedDiff.split(/\r?\n/)) {
    if (raw.startsWith("@@")) {
      const m = hunkRe.exec(raw);
      if (m) {
        oldNum = Number(m[1]);
        newNum = Number(m[2]);
      }
      lines.push({ kind: "hunk", oldLine: null, newLine: null, text: raw });
    } else if (raw.startsWith("---") || raw.startsWith("+++") || raw.startsWith("diff ")) {
      lines.push({ kind: "meta", oldLine: null, newLine: null, text: raw });
    } else if (raw.startsWith("+")) {
      lines.push({ kind: "add", oldLine: null, newLine: newNum, text: raw.slice(1) });
      newNum += 1;
    } else if (raw.startsWith("-")) {
      lines.push({ kind: "del", oldLine: oldNum, newLine: null, text: raw.slice(1) });
      oldNum += 1;
    } else if (raw.startsWith(" ")) {
      lines.push({ kind: "ctx", oldLine: oldNum, newLine: newNum, text: raw.slice(1) });
      oldNum += 1;
      newNum += 1;
    } else {
      lines.push({ kind: "ctx", oldLine: null, newLine: null, text: raw });
    }
  }
  return lines;
}

export function FileDiffDrawer({
  open,
  files,
  activeIndex,
  diff,
  loading = false,
  error = null,
  busy = false,
  onSelectIndex,
  onClose,
  onUndo,
  onKeep,
}: FileDiffDrawerProps) {
  useEffect(() => {
    if (!open) {
      return;
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const parsedLines = useMemo(() => parseUnifiedDiff(diff?.unified_diff ?? ""), [diff]);

  if (!open) {
    return null;
  }

  const safeIdx = files.length > 0 ? Math.min(Math.max(0, activeIndex), files.length - 1) : 0;
  const activeFile = files[safeIdx] ?? null;
  const displayPath = diff?.rel_path || activeFile?.rel_path || activeFile?.path || "File";
  const isStaged = (diff?.source || activeFile?.source) === "staged";
  const canAct = Boolean(activeFile && (diff?.source ?? activeFile?.source) !== "summary");

  return (
    <div
      className="file-diff-drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={`Diff viewer: ${displayPath}`}
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="file-diff-drawer-panel">
        <div className="file-diff-drawer-head">
          <div className="file-diff-drawer-title-group">
            <span className="file-diff-drawer-path" title={displayPath}>
              {displayPath}
            </span>
            {diff && (
              <span className="file-diff-drawer-stats">
                <span className="diff-stat-add">+{diff.additions}</span>
                <span className="diff-stat-del">-{diff.deletions}</span>
              </span>
            )}
          </div>

          <div className="file-diff-drawer-controls">
            {files.length > 1 && (
              <div className="file-diff-drawer-switcher">
                <button
                  type="button"
                  className="changed-files-icon-btn"
                  aria-label="Previous file"
                  disabled={safeIdx <= 0}
                  onClick={() => onSelectIndex(safeIdx - 1)}
                >
                  <ChevronLeft size={14} aria-hidden="true" />
                </button>
                <span className="file-diff-drawer-pos">
                  {safeIdx + 1} / {files.length}
                </span>
                <button
                  type="button"
                  className="changed-files-icon-btn"
                  aria-label="Next file"
                  disabled={safeIdx >= files.length - 1}
                  onClick={() => onSelectIndex(safeIdx + 1)}
                >
                  <ChevronRight size={14} aria-hidden="true" />
                </button>
              </div>
            )}

            {canAct && activeFile && (
              <>
                <button
                  type="button"
                  className="changed-files-btn-ghost"
                  disabled={busy}
                  onClick={() => void onUndo?.(activeFile)}
                >
                  <Undo2 size={12} aria-hidden="true" />
                  <span>{isStaged ? "Reject" : "Undo"}</span>
                </button>
                <button
                  type="button"
                  className="changed-files-btn-primary"
                  disabled={busy}
                  onClick={() => void onKeep?.(activeFile)}
                >
                  <Check size={12} aria-hidden="true" />
                  <span>{isStaged ? "Accept" : "Keep"}</span>
                </button>
              </>
            )}

            <button
              type="button"
              className="changed-files-icon-btn"
              aria-label="Close diff viewer"
              onClick={onClose}
            >
              <X size={15} aria-hidden="true" />
            </button>
          </div>
        </div>

        <div className="file-diff-drawer-body">
          {loading && <div className="file-diff-drawer-empty">Loading diff…</div>}
          {!loading && error && (
            <div className="file-diff-drawer-error" role="alert">
              {error}
            </div>
          )}
          {!loading && !error && parsedLines.length === 0 && (
            <div className="file-diff-drawer-empty">No diff lines recorded for this file.</div>
          )}
          {!loading && !error && parsedLines.length > 0 && (
            <div className="file-diff-code-table" role="region" aria-label="Unified diff lines">
              {parsedLines.map((line, idx) => (
                <div key={idx} className={`file-diff-line is-${line.kind}`}>
                  <span className="file-diff-ln">{line.oldLine ?? ""}</span>
                  <span className="file-diff-ln">{line.newLine ?? ""}</span>
                  <span className="file-diff-gutter">
                    {line.kind === "add" ? "+" : line.kind === "del" ? "-" : " "}
                  </span>
                  <span className="file-diff-text">{line.text || " "}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
