import { useMemo, useState } from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";

import type {
  CheckpointDriftConflict,
  CheckpointRecord,
  CheckpointRestoreResponse,
} from "../../types";

export type CheckpointRestoreResult =
  | CheckpointRestoreResponse
  | { conflict: true; detail: CheckpointDriftConflict };

export interface TurnCheckpointBarProps {
  checkpoints: CheckpointRecord[];
  onRestoreCheckpoint: (
    turnId: string,
    opts?: { force?: boolean },
  ) => Promise<CheckpointRestoreResult | void>;
  onViewDiff?: (filePath: string) => void;
  disabled?: boolean;
}

function shortenPath(fullPath: string): string {
  const parts = fullPath.split(/[\\/]/).filter(Boolean);
  if (parts.length <= 3) {
    return fullPath;
  }
  return `…/${parts.slice(-3).join("/")}`;
}

function extractDriftConflict(err: unknown): CheckpointDriftConflict | null {
  if (!err || typeof err !== "object") {
    return null;
  }
  const obj = err as Record<string, unknown>;
  if (obj.status === 409) {
    const detail =
      obj.detail && typeof obj.detail === "object"
        ? (obj.detail as Record<string, unknown>)
        : obj;
    const drifted = Array.isArray(detail.drifted_files)
      ? detail.drifted_files.filter((f): f is string => typeof f === "string")
      : Array.isArray(obj.drifted_files)
        ? obj.drifted_files.filter((f): f is string => typeof f === "string")
        : [];
    const message =
      typeof detail.message === "string"
        ? detail.message
        : typeof obj.message === "string"
          ? obj.message
          : "One or more files changed since this checkpoint.";
    return { message, drifted_files: drifted };
  }
  return null;
}

export function TurnCheckpointBar({
  checkpoints,
  onRestoreCheckpoint,
  onViewDiff,
  disabled = false,
}: TurnCheckpointBarProps) {
  const [busyTurnId, setBusyTurnId] = useState<string | null>(null);
  const [driftState, setDriftState] = useState<{
    turnId: string;
    conflict: CheckpointDriftConflict;
  } | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);

  const latestActive = useMemo(() => {
    const active = checkpoints.filter((cp) => !cp.restored_at && cp.files.length > 0);
    if (active.length === 0) {
      return null;
    }
    return active[active.length - 1];
  }, [checkpoints]);

  if (!latestActive && !driftState && !notice) {
    return null;
  }

  const handleRestore = async (turnId: string, force: boolean) => {
    setBusyTurnId(turnId);
    setErrorMsg(null);
    setNotice(null);
    try {
      const res = await onRestoreCheckpoint(turnId, { force });
      if (res && "conflict" in res && res.conflict) {
        setDriftState({ turnId, conflict: res.detail });
        return;
      }
      setDriftState(null);
      if (res && "restored_files" in res) {
        const count =
          res.restored_files.length + res.removed_files.length;
        setNotice(`Restored checkpoint (${count} file${count === 1 ? "" : "s"}).`);
      } else {
        setNotice("Turn checkpoint restored.");
      }
    } catch (err) {
      const conflict = extractDriftConflict(err);
      if (conflict) {
        setDriftState({ turnId, conflict });
        return;
      }
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyTurnId(null);
    }
  };

  const fileCount = latestActive?.files.length ?? 0;

  return (
    <section
      className="agent-checkpoint-bar"
      role="region"
      aria-label="Turn checkpoint undo"
    >
      {latestActive && (
        <div className="agent-checkpoint-row">
          <button
            type="button"
            className="agent-checkpoint-summary"
            aria-expanded={expanded}
            onClick={() => setExpanded((prev) => !prev)}
          >
            <RotateCcw size={13} aria-hidden="true" />
            <span>
              Auto-applied <strong>{fileCount}</strong>{" "}
              {fileCount === 1 ? "file" : "files"} in turn
            </span>
          </button>

          <button
            type="button"
            className="agent-checkpoint-undo-btn"
            disabled={disabled || busyTurnId === latestActive.turn_id}
            onClick={() => void handleRestore(latestActive.turn_id, false)}
          >
            {busyTurnId === latestActive.turn_id ? "Undoing..." : "Undo Turn"}
          </button>
        </div>
      )}

      {expanded && latestActive && (
        <ul className="agent-checkpoint-files">
          {latestActive.files.map((file) => (
            <li key={file.path} className="agent-checkpoint-file-item">
              <code title={file.path}>{shortenPath(file.path)}</code>
              <span className="pill pill-neutral">
                {file.existed ? "edited" : "created"}
              </span>
              {onViewDiff && (
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  onClick={() => onViewDiff(file.path)}
                >
                  View Diff
                </button>
              )}
            </li>
          ))}
        </ul>
      )}

      {driftState && (
        <div className="agent-checkpoint-drift" role="alert">
          <div className="agent-checkpoint-drift-head">
            <AlertTriangle size={14} aria-hidden="true" />
            <span>{driftState.conflict.message}</span>
          </div>
          {driftState.conflict.drifted_files.length > 0 && (
            <ul className="agent-checkpoint-drift-list">
              {driftState.conflict.drifted_files.map((filePath) => (
                <li key={filePath} className="agent-checkpoint-file-item">
                  <code title={filePath}>{shortenPath(filePath)}</code>
                  {onViewDiff && (
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      onClick={() => onViewDiff(filePath)}
                    >
                      View Diff
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          <div className="agent-checkpoint-drift-actions">
            <button
              type="button"
              className="obs-btn obs-btn-deny"
              disabled={busyTurnId === driftState.turnId}
              onClick={() => void handleRestore(driftState.turnId, true)}
            >
              Overwrite with Checkpoint
            </button>
            <button
              type="button"
              className="obs-btn"
              disabled={busyTurnId === driftState.turnId}
              onClick={() => setDriftState(null)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {notice && (
        <div className="agent-checkpoint-notice" role="status">
          <span>{notice}</span>
          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-label="Dismiss checkpoint notice"
            onClick={() => setNotice(null)}
          >
            ×
          </button>
        </div>
      )}

      {errorMsg && (
        <div className="agent-checkpoint-error" role="alert">
          <span>{errorMsg}</span>
          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-label="Dismiss checkpoint error"
            onClick={() => setErrorMsg(null)}
          >
            ×
          </button>
        </div>
      )}
    </section>
  );
}
