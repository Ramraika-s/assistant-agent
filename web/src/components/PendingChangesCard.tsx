import { useState } from "react";

import type {
  CodingChangeActionResponse,
  CodingStagedChange,
  CodingZedOpenResponse,
} from "../types";

interface PendingChangesCardProps {
  changes: CodingStagedChange[];
  onAccept: (changeId: string) => Promise<CodingChangeActionResponse>;
  onRevert: (
    changeId: string,
    opts?: { force?: boolean },
  ) => Promise<CodingChangeActionResponse>;
  onAcceptAll: () => Promise<CodingChangeActionResponse>;
  onRevertAll: (opts?: { force?: boolean }) => Promise<CodingChangeActionResponse>;
  onOpenInZed: (opts: {
    path?: string;
    diff_change_ids?: string[];
  }) => Promise<CodingZedOpenResponse>;
}

function shortenPath(fullPath: string): string {
  const parts = fullPath.split("/").filter(Boolean);
  if (parts.length <= 3) {
    return fullPath;
  }
  return `…/${parts.slice(-3).join("/")}`;
}

export function PendingChangesCard({
  changes,
  onAccept,
  onRevert,
  onAcceptAll,
  onRevertAll,
  onOpenInZed,
}: PendingChangesCardProps) {
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());
  const [conflictsById, setConflictsById] = useState<Record<string, string>>({});
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [zedFallbackMsg, setZedFallbackMsg] = useState<string | null>(null);

  if (changes.length === 0) {
    return null;
  }

  const toggleExpand = (id: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const clearConflict = (id: string) => {
    setConflictsById((prev) => {
      if (!(id in prev)) {
        return prev;
      }
      const next = { ...prev };
      delete next[id];
      return next;
    });
  };

  const handleAccept = async (change: CodingStagedChange) => {
    setBusyKey(`accept:${change.change_id}`);
    setErrorMsg(null);
    setNotice(null);
    try {
      const res = await onAccept(change.change_id);
      if (res.ok) {
        clearConflict(change.change_id);
        setNotice(`Accepted ${shortenPath(change.path)}.`);
      } else {
        setErrorMsg(res.error ?? res.reason ?? "Failed to accept change.");
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleRevert = async (change: CodingStagedChange, force = false) => {
    setBusyKey(`${force ? "force_revert" : "revert"}:${change.change_id}`);
    setErrorMsg(null);
    setNotice(null);
    try {
      const res = await onRevert(change.change_id, { force });
      if (res.conflict) {
        setConflictsById((prev) => ({
          ...prev,
          [change.change_id]:
            res.reason || "File was modified externally since the agent edit.",
        }));
        return;
      }
      if (res.ok) {
        clearConflict(change.change_id);
        setNotice(
          force
            ? `Force-reverted ${shortenPath(change.path)}.`
            : `Reverted ${shortenPath(change.path)}.`,
        );
      } else {
        setErrorMsg(res.error ?? res.reason ?? "Failed to revert change.");
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleKeepManualEdit = async (change: CodingStagedChange) => {
    // Accepting discards the backup while preserving the user's manual edit on disk.
    await handleAccept(change);
  };

  const handleAcceptAll = async () => {
    setBusyKey("accept_all");
    setErrorMsg(null);
    setNotice(null);
    try {
      const res = await onAcceptAll();
      setConflictsById({});
      setNotice(`Accepted ${res.accepted ?? changes.length} pending change(s).`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleRevertAll = async () => {
    setBusyKey("revert_all");
    setErrorMsg(null);
    setNotice(null);
    try {
      const res = await onRevertAll({ force: false });
      const conflicts = res.conflicts ?? [];
      if (conflicts.length > 0) {
        const nextConflicts: Record<string, string> = {};
        for (const c of conflicts) {
          if (c.change_id) {
            nextConflicts[c.change_id] =
              c.reason || "File was modified externally since the agent edit.";
          }
        }
        setConflictsById((prev) => ({ ...prev, ...nextConflicts }));
        setErrorMsg(
          `Reverted ${res.reverted ?? 0}; ${conflicts.length} file(s) had external edits and need conflict resolution.`,
        );
      } else {
        setConflictsById({});
        setNotice(`Reverted ${res.reverted ?? changes.length} pending change(s).`);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleOpenFileInZed = async (change: CodingStagedChange) => {
    setBusyKey(`zed:${change.change_id}`);
    setErrorMsg(null);
    setZedFallbackMsg(null);
    try {
      const res = await onOpenInZed({ path: change.path });
      if (!res.zed_available) {
        setZedFallbackMsg(
          res.message || "Local Zed binaries are unavailable; use the inline diff viewer below.",
        );
        setExpandedIds((prev) => new Set(prev).add(change.change_id));
      } else if (res.launched) {
        setNotice(`Opened ${shortenPath(change.path)} in Zed.`);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleReviewAllInZed = async () => {
    setBusyKey("zed_all");
    setErrorMsg(null);
    setZedFallbackMsg(null);
    try {
      const res = await onOpenInZed({
        diff_change_ids: changes.map((c) => c.change_id),
      });
      if (!res.zed_available) {
        setZedFallbackMsg(
          res.message || "Local Zed binaries are unavailable; showing inline diffs below.",
        );
        setExpandedIds(new Set(changes.map((c) => c.change_id)));
      } else if (res.launched) {
        setNotice(`Opened ${changes.length} diff(s) in Zed.`);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const isBusy = Boolean(busyKey);

  return (
    <section
      className="pending-changes-card"
      role="region"
      aria-label="Pending Coding Changes"
    >
      <div className="pending-changes-header">
        <div className="pending-changes-title-row">
          <strong>Pending Changes</strong>
          <span className="pill pill-amber">{changes.length}</span>
        </div>
        <div className="pending-changes-bulk-actions">
          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={isBusy}
            onClick={() => void handleReviewAllInZed()}
          >
            {busyKey === "zed_all" ? "Opening..." : "Review All Diffs in Zed"}
          </button>
          <button
            type="button"
            className="btn-approve btn-xs"
            disabled={isBusy}
            onClick={() => void handleAcceptAll()}
          >
            {busyKey === "accept_all" ? "Accepting..." : "Accept All"}
          </button>
          <button
            type="button"
            className="btn-deny btn-xs"
            disabled={isBusy}
            onClick={() => void handleRevertAll()}
          >
            {busyKey === "revert_all" ? "Reverting..." : "Revert All"}
          </button>
        </div>
      </div>

      {notice && (
        <div className="status-banner status-ok" role="status">
          {notice}
        </div>
      )}
      {zedFallbackMsg && (
        <div className="status-banner status-warn" role="status">
          {zedFallbackMsg}
        </div>
      )}
      {errorMsg && (
        <div className="status-banner status-err" role="alert">
          {errorMsg}
        </div>
      )}

      <ul className="pending-changes-list">
        {changes.map((change) => {
          const isExpanded = expandedIds.has(change.change_id);
          const conflictReason = conflictsById[change.change_id];
          return (
            <li key={change.change_id} className="pending-change-item">
              <div className="pending-change-row">
                <button
                  type="button"
                  className="pending-change-toggle"
                  aria-expanded={isExpanded}
                  onClick={() => toggleExpand(change.change_id)}
                >
                  <span aria-hidden="true">{isExpanded ? "▾" : "▸"}</span>
                  <span
                    className={`pill ${
                      change.operation === "create" ? "pill-ok" : "pill-mcp"
                    }`}
                  >
                    {change.operation}
                  </span>
                  <code className="tool-name" title={change.path}>
                    {shortenPath(change.path)}
                  </code>
                </button>
                <div className="pending-change-actions">
                  <button
                    type="button"
                    className="btn-ghost btn-xs"
                    disabled={isBusy}
                    onClick={() => void handleOpenFileInZed(change)}
                  >
                    Open in Zed
                  </button>
                  <button
                    type="button"
                    className="btn-approve btn-xs"
                    disabled={isBusy}
                    onClick={() => void handleAccept(change)}
                  >
                    Accept
                  </button>
                  <button
                    type="button"
                    className="btn-deny btn-xs"
                    disabled={isBusy}
                    onClick={() => void handleRevert(change, false)}
                  >
                    Revert
                  </button>
                </div>
              </div>

              {conflictReason && (
                <div className="pending-change-conflict" role="alert">
                  <span className="pending-change-conflict-text">
                    <strong>External edit conflict:</strong> {conflictReason}
                  </span>
                  <div className="pending-change-actions">
                    <button
                      type="button"
                      className="btn-deny btn-xs"
                      disabled={isBusy}
                      onClick={() => void handleRevert(change, true)}
                    >
                      Force Revert
                    </button>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      disabled={isBusy}
                      onClick={() => void handleKeepManualEdit(change)}
                    >
                      Keep Manual Edit
                    </button>
                  </div>
                </div>
              )}

              {isExpanded && (
                <pre className="mono-preview pending-change-diff">
                  {change.unified_diff || "(no diff text recorded)"}
                </pre>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
