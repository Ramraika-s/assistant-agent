import { useEffect, useState } from "react";
import { Check, ChevronDown, ChevronUp, FileCode2, Undo2 } from "lucide-react";

import type { CodingStagedChange, FileChangeStatus, UnreviewedFileChange } from "../../types";

export interface ChangedFilesTrayProps {
  mode: "unreviewed" | "staged";
  unreviewedFiles?: UnreviewedFileChange[];
  stagedChanges?: CodingStagedChange[];
  busy?: boolean;
  onOpenFile?: (item: TrayFileItem) => void;
  onUndoFile?: (item: TrayFileItem) => Promise<void> | void;
  onKeepFile?: (item: TrayFileItem) => Promise<void> | void;
  onUndoAll?: () => Promise<void> | void;
  onKeepAll?: () => Promise<void> | void;
  onRejectFile?: (changeId: string) => Promise<void> | void;
  onAcceptFile?: (changeId: string) => Promise<void> | void;
  onRejectAll?: () => Promise<void> | void;
  onAcceptAll?: () => Promise<void> | void;
}

export interface TrayFileItem {
  key: string;
  path: string;
  rel_path: string;
  status: FileChangeStatus;
  additions: number;
  deletions: number;
  source: "unreviewed" | "staged";
  change_id?: string;
}

function splitFilePath(relOrAbs: string): { name: string; dir: string } {
  const norm = relOrAbs.replace(/\\/g, "/");
  const idx = norm.lastIndexOf("/");
  if (idx === -1) {
    return { name: norm, dir: "" };
  }
  return { name: norm.slice(idx + 1), dir: norm.slice(0, idx) };
}

function stagedOpToStatus(op: CodingStagedChange["operation"], existed: boolean): FileChangeStatus {
  if (op === "create" || !existed) {
    return "created";
  }
  return "modified";
}

function countDiffFallback(diff: string): { additions: number; deletions: number } {
  if (!diff) {
    return { additions: 0, deletions: 0 };
  }
  let additions = 0;
  let deletions = 0;
  for (const line of diff.split(/\r?\n/)) {
    if (line.startsWith("+++") || line.startsWith("---")) {
      continue;
    }
    if (line.startsWith("+")) {
      additions += 1;
    } else if (line.startsWith("-")) {
      deletions += 1;
    }
  }
  return { additions, deletions };
}

export function ChangedFilesTray({
  mode,
  unreviewedFiles = [],
  stagedChanges = [],
  busy = false,
  onOpenFile,
  onUndoFile,
  onKeepFile,
  onUndoAll,
  onKeepAll,
  onRejectFile,
  onAcceptFile,
  onRejectAll,
  onAcceptAll,
}: ChangedFilesTrayProps) {
  const [expanded, setExpanded] = useState(true);

  const items: TrayFileItem[] =
    mode === "staged"
      ? stagedChanges.map((sc) => {
          const fallback =
            typeof sc.additions === "number" && typeof sc.deletions === "number"
              ? { additions: sc.additions, deletions: sc.deletions }
              : countDiffFallback(sc.unified_diff);
          const rel = sc.rel_path && sc.rel_path.trim() ? sc.rel_path : sc.path;
          return {
            key: `staged:${sc.change_id}`,
            path: sc.path,
            rel_path: rel,
            status: stagedOpToStatus(sc.operation, sc.existed_before),
            additions: fallback.additions,
            deletions: fallback.deletions,
            source: "staged",
            change_id: sc.change_id,
          };
        })
      : unreviewedFiles.map((uf) => ({
          key: `unrev:${uf.canonical_path}`,
          path: uf.canonical_path,
          rel_path: uf.rel_path || uf.canonical_path,
          status: uf.status,
          additions: uf.additions,
          deletions: uf.deletions,
          source: "unreviewed",
        }));

  const count = items.length;
  useEffect(() => {
    if (count > 0) {
      setExpanded(true);
    }
  }, [count]);

  if (count === 0) {
    return null;
  }

  const headerLabel = count === 1 ? "1 File With Changes" : `${count} Files With Changes`;
  const isStaged = mode === "staged";
  const secondaryAllLabel = isStaged ? "Reject all" : "Undo all";
  const primaryAllLabel = isStaged ? "Accept all" : "Keep all";

  return (
    <section
      className="changed-files-tray"
      role="region"
      aria-label={headerLabel}
    >
      {expanded && (
        <div className="changed-files-tray-list" role="list">
          {items.map((item) => {
            const { name, dir } = splitFilePath(item.rel_path);
            return (
              <div
                key={item.key}
                className="changed-files-tray-row"
                role="listitem"
              >
                <button
                  type="button"
                  className="changed-files-row-main"
                  title={item.rel_path}
                  onClick={() => onOpenFile?.(item)}
                >
                  <span
                    className={`changed-file-dot is-${item.status}`}
                    aria-hidden="true"
                  />
                  <span className="diff-stat-add">+{item.additions}</span>
                  <span className="diff-stat-del">-{item.deletions}</span>
                  <span className="changed-file-name">{name}</span>
                  {dir && <span className="changed-file-dir">{dir}</span>}
                </button>

                <div className="changed-files-row-actions">
                  <button
                    type="button"
                    className="changed-files-icon-btn"
                    disabled={busy}
                    aria-label={`${isStaged ? "Reject" : "Undo"} ${name}`}
                    title={isStaged ? `Reject ${name}` : `Undo ${name}`}
                    onClick={() => {
                      if (isStaged && item.change_id) {
                        void onRejectFile?.(item.change_id);
                      } else {
                        void onUndoFile?.(item);
                      }
                    }}
                  >
                    <Undo2 size={13} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    className="changed-files-icon-btn is-keep"
                    disabled={busy}
                    aria-label={`${isStaged ? "Accept" : "Keep"} ${name}`}
                    title={isStaged ? `Accept ${name}` : `Keep ${name}`}
                    onClick={() => {
                      if (isStaged && item.change_id) {
                        void onAcceptFile?.(item.change_id);
                      } else {
                        void onKeepFile?.(item);
                      }
                    }}
                  >
                    <Check size={13} aria-hidden="true" />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <div className="changed-files-tray-footer">
        <button
          type="button"
          className="changed-files-tray-title"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          <FileCode2 size={13} aria-hidden="true" />
          <span>{headerLabel}</span>
          {expanded ? (
            <ChevronUp size={13} aria-hidden="true" />
          ) : (
            <ChevronDown size={13} aria-hidden="true" />
          )}
        </button>

        <div className="changed-files-tray-actions">
          <button
            type="button"
            className="changed-files-btn-ghost"
            disabled={busy}
            onClick={() => void (isStaged ? onRejectAll?.() : onUndoAll?.())}
          >
            {secondaryAllLabel}
          </button>
          <button
            type="button"
            className="changed-files-btn-primary"
            disabled={busy}
            onClick={() => void (isStaged ? onAcceptAll?.() : onKeepAll?.())}
          >
            {primaryAllLabel}
          </button>
        </div>
      </div>
    </section>
  );
}
