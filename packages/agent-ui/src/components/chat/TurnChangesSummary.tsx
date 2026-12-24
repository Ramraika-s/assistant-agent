import { useState } from "react";
import { ChevronRight, FileDiff } from "lucide-react";

import type { TurnDiffFileItem, TurnDiffSummary } from "../../types";

export interface TurnChangesSummaryProps {
  summary: TurnDiffSummary;
  onReview?: (summary: TurnDiffSummary, file?: TurnDiffFileItem) => void;
}

function splitFilePath(relOrAbs: string): { name: string; dir: string } {
  const norm = relOrAbs.replace(/\\/g, "/");
  const idx = norm.lastIndexOf("/");
  if (idx === -1) {
    return { name: norm, dir: "" };
  }
  return { name: norm.slice(idx + 1), dir: norm.slice(0, idx) };
}

export function TurnChangesSummary({ summary, onReview }: TurnChangesSummaryProps) {
  const [expanded, setExpanded] = useState(false);

  if (!summary || summary.total_files <= 0) {
    return null;
  }

  const fileLabel = summary.total_files === 1 ? "1 file changed" : `${summary.total_files} files changed`;

  return (
    <div className="turn-changes-summary" role="region" aria-label={fileLabel}>
      <div className="turn-changes-bar">
        <button
          type="button"
          className="turn-changes-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          <span className="turn-changes-count">{fileLabel}</span>
          <span className="diff-stat-add">+{summary.total_additions}</span>
          <span className="diff-stat-del">-{summary.total_deletions}</span>
          <ChevronRight
            size={14}
            className={`turn-changes-chevron ${expanded ? "is-open" : ""}`}
            aria-hidden="true"
          />
        </button>

        {onReview && (
          <button
            type="button"
            className="turn-changes-review-btn"
            onClick={() => onReview(summary, summary.files[0])}
          >
            <FileDiff size={13} aria-hidden="true" />
            <span>Review</span>
          </button>
        )}
      </div>

      {expanded && summary.files.length > 0 && (
        <ul className="turn-changes-file-list">
          {summary.files.map((file) => {
            const { name, dir } = splitFilePath(file.rel_path || file.path);
            return (
              <li key={file.path || file.rel_path} className="turn-changes-file-row">
                <button
                  type="button"
                  className="turn-changes-file-btn"
                  title={file.rel_path || file.path}
                  onClick={() => onReview?.(summary, file)}
                >
                  <span
                    className={`changed-file-dot is-${file.status}`}
                    aria-hidden="true"
                  />
                  <span className="diff-stat-add">+{file.additions}</span>
                  <span className="diff-stat-del">-{file.deletions}</span>
                  <span className="changed-file-name">{name}</span>
                  {dir && <span className="changed-file-dir">{dir}</span>}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
