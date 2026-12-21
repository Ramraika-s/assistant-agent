import { Fragment, useCallback, useEffect, useState } from "react";

import { PolicyBadge } from "@assistant-agent/ui";
import { SettingsBanner } from "../components/settings/SettingsBanner";
import { SettingsGroup } from "../components/settings/SettingsGroup";
import { SettingsLayout, type SettingsTabItem } from "../components/settings/SettingsLayout";
import { DaemonApiClient } from "../lib/api";
import { useAppStore } from "../store/useAppStore";
import type {
  ActivityEntry,
  ActivityListResponse,
  ActivityScope,
  ActivitySessionOption,
  ActivitySortBy,
  ActivitySortDir,
} from "../types";

export interface ActivityPageProps {
  client: DaemonApiClient;
  onOpenSession: (sessionId: string) => void;
}

type ActivityMainTab = "ledger" | "approvals" | "runs";

const PAGE_LIMIT = 50;

const ACTION_META: Array<{
  key: string;
  label: string;
  pillClass: string;
}> = [
  { key: "read", label: "Read", pillClass: "activity-pill-read" },
  { key: "local_write", label: "Write", pillClass: "activity-pill-write" },
  { key: "external_send", label: "Send", pillClass: "activity-pill-send" },
  { key: "privileged", label: "Privileged", pillClass: "activity-pill-privileged" },
  { key: "system", label: "System", pillClass: "activity-pill-system" },
];

function actionBadgeLabel(actionType: string): { label: string; className: string } {
  const found = ACTION_META.find((a) => a.key === actionType);
  if (found) {
    return { label: found.label, className: `pill ${found.pillClass}` };
  }
  return { label: actionType || "unknown", className: "pill pill-neutral" };
}

function statusBadgeClass(status: string): string {
  if (status === "completed" || status === "approved" || status === "auto_allowed") {
    return "pill pill-ok";
  }
  if (status === "pending" || status === "awaiting_approval" || status === "running") {
    return "pill pill-amber";
  }
  if (status === "error" || status === "denied") {
    return "pill pill-err";
  }
  return "pill pill-neutral";
}

function formatTimestamp(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) {
    return iso;
  }
  return dt.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

export function ActivityPage({ client, onOpenSession }: ActivityPageProps) {
  const pendingApprovals = useAppStore((s) => s.pendingApprovals);
  const activeRuns = useAppStore((s) => s.activeRuns);

  const [mainTab, setMainTab] = useState<ActivityMainTab>("ledger");
  const [scope, setScope] = useState<ActivityScope>("agent_chat");
  const [actionType, setActionType] = useState<string>("");
  const [sessionId, setSessionId] = useState<string>("");
  const [searchText, setSearchText] = useState<string>("");
  const [fromDate, setFromDate] = useState<string>("");
  const [toDate, setToDate] = useState<string>("");
  const [sortBy, setSortBy] = useState<ActivitySortBy>("created_at");
  const [sortDir, setSortDir] = useState<ActivitySortDir>("desc");
  const [offset, setOffset] = useState<number>(0);

  const [data, setData] = useState<ActivityListResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [exporting, setExporting] = useState<"json" | "csv" | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [feedbackMsg, setFeedbackMsg] = useState<string | null>(null);

  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  // Bulk deletion controls
  const [delFromDate, setDelFromDate] = useState<string>("");
  const [delToDate, setDelToDate] = useState<string>("");
  const [delRangeScope, setDelRangeScope] = useState<ActivityScope>("all");
  const [confirmDeleteRange, setConfirmDeleteRange] = useState<boolean>(false);
  const [deletingRange, setDeletingRange] = useState<boolean>(false);

  const [delDays, setDelDays] = useState<string>("30");
  const [delDaysScope, setDelDaysScope] = useState<ActivityScope>("all");
  const [confirmPruneDays, setConfirmPruneDays] = useState<boolean>(false);
  const [pruningDays, setPruningDays] = useState<boolean>(false);

  const loadActivity = useCallback(async () => {
    if (fromDate && toDate && fromDate > toDate) {
      setErrorMsg("From Date must not be after To Date.");
      return;
    }
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await client.getActivity({
        scope,
        action_type: actionType || undefined,
        session_id: sessionId || undefined,
        q: searchText.trim() || undefined,
        from_date: fromDate || undefined,
        to_date: toDate || undefined,
        sort_by: sortBy,
        sort_dir: sortDir,
        limit: PAGE_LIMIT,
        offset,
      });
      setData(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [
    actionType,
    client,
    fromDate,
    offset,
    scope,
    searchText,
    sessionId,
    sortBy,
    sortDir,
    toDate,
  ]);

  useEffect(() => {
    void loadActivity();
  }, [loadActivity]);

  const handleScopeChange = (nextScope: ActivityScope) => {
    setScope(nextScope);
    setOffset(0);
    setExpandedId(null);
    setConfirmDeleteId(null);
  };

  const handleResetFilters = () => {
    setActionType("");
    setSessionId("");
    setSearchText("");
    setFromDate("");
    setToDate("");
    setSortBy("created_at");
    setSortDir("desc");
    setOffset(0);
    setErrorMsg(null);
  };

  const handleHeaderSort = (col: ActivitySortBy) => {
    if (sortBy === col) {
      setSortDir((prev) => (prev === "desc" ? "asc" : "desc"));
    } else {
      setSortBy(col);
      setSortDir(col === "created_at" || col === "duration_ms" ? "desc" : "asc");
    }
    setOffset(0);
  };

  const handleExport = async (format: "json" | "csv") => {
    if (fromDate && toDate && fromDate > toDate) {
      setErrorMsg("From Date must not be after To Date.");
      return;
    }
    setExporting(format);
    setErrorMsg(null);
    try {
      const { blob, filename } = await client.exportActivity(format, {
        scope,
        action_type: actionType || undefined,
        session_id: sessionId || undefined,
        q: searchText.trim() || undefined,
        from_date: fromDate || undefined,
        to_date: toDate || undefined,
        sort_by: sortBy,
        sort_dir: sortDir,
      });
      triggerBlobDownload(blob, filename);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setExporting(null);
    }
  };

  const handleConfirmSingleDelete = async (entryId: string) => {
    setDeletingId(entryId);
    setErrorMsg(null);
    try {
      await client.deleteActivityEntry(entryId);
      setConfirmDeleteId(null);
      if (expandedId === entryId) {
        setExpandedId(null);
      }
      setFeedbackMsg("Deleted 1 activity entry.");
      await loadActivity();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setDeletingId(null);
    }
  };

  const handleConfirmRangeDelete = async () => {
    if (!delFromDate && !delToDate) {
      setErrorMsg("Select at least one date (From or To) before deleting a range.");
      setConfirmDeleteRange(false);
      return;
    }
    if (delFromDate && delToDate && delFromDate > delToDate) {
      setErrorMsg("Delete range From Date must not be after To Date.");
      setConfirmDeleteRange(false);
      return;
    }
    setDeletingRange(true);
    setErrorMsg(null);
    try {
      const res = await client.deleteActivityRange({
        from_date: delFromDate || undefined,
        to_date: delToDate || undefined,
        scope: delRangeScope,
      });
      setConfirmDeleteRange(false);
      setOffset(0);
      setFeedbackMsg(
        `Deleted ${res.deleted_count} activity ${res.deleted_count === 1 ? "entry" : "entries"} in date range.`,
      );
      await loadActivity();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setDeletingRange(false);
    }
  };

  const handleConfirmPruneDays = async () => {
    const parsed = Number.parseInt(delDays, 10);
    if (!Number.isFinite(parsed) || parsed < 1) {
      setErrorMsg("Retention days must be an integer >= 1.");
      setConfirmPruneDays(false);
      return;
    }
    setPruningDays(true);
    setErrorMsg(null);
    try {
      const res = await client.deleteActivityOlderThan({
        older_than_days: parsed,
        scope: delDaysScope,
      });
      setConfirmPruneDays(false);
      setOffset(0);
      setFeedbackMsg(
        `Pruned ${res.deleted_count} ${res.deleted_count === 1 ? "entry" : "entries"} older than ${parsed} day${parsed === 1 ? "" : "s"}.`,
      );
      await loadActivity();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setPruningDays(false);
    }
  };

  const items: ActivityEntry[] = data?.items ?? [];
  const total = data?.total ?? 0;
  const countsByScope = data?.counts_by_scope ?? { agent_chat: 0, system_ops: 0 };
  const countsByAction = data?.counts_by_action ?? {};
  const sessionOptions: ActivitySessionOption[] = data?.sessions ?? [];
  const totalAllScopes = (countsByScope.agent_chat ?? 0) + (countsByScope.system_ops ?? 0);

  const rangeStart = total === 0 ? 0 : offset + 1;
  const rangeEnd = Math.min(total, offset + items.length);

  const sortIndicator = (col: ActivitySortBy) => {
    if (sortBy !== col) return "";
    return sortDir === "desc" ? " ↓" : " ↑";
  };

  const runningRuns = activeRuns.filter((r) => r.status === "running");

  const mainTabs: Array<SettingsTabItem<ActivityMainTab>> = [
    { id: "ledger", label: "Activity Ledger", count: totalAllScopes > 0 ? totalAllScopes : undefined },
    {
      id: "approvals",
      label: "Pending Approvals",
      count: pendingApprovals.length > 0 ? pendingApprovals.length : undefined,
    },
    {
      id: "runs",
      label: "Active Runs",
      count: runningRuns.length > 0 ? runningRuns.length : undefined,
    },
  ];

  return (
    <SettingsLayout
      title="Activity"
      subtitle="Tool calls, policy decisions, approvals, active runs, and exportable audit history."
      wide
      showBack={false}
      tabs={mainTabs}
      activeTab={mainTab}
      onTabChange={setMainTab}
      tabsAriaLabel="Activity sections"
      actions={
        <>
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadActivity()}
            disabled={loading}
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void handleExport("json")}
            disabled={exporting !== null}
          >
            {exporting === "json" ? "Exporting..." : "Export JSON"}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => void handleExport("csv")}
            disabled={exporting !== null}
          >
            {exporting === "csv" ? "Exporting..." : "Export CSV"}
          </button>
        </>
      }
    >
      {errorMsg && <SettingsBanner tone="err">{errorMsg}</SettingsBanner>}

      {feedbackMsg && (
        <div className="settings-banner ok activity-feedback-banner" role="status">
          <span>{feedbackMsg}</span>
          <button type="button" className="btn-ghost btn-xs" onClick={() => setFeedbackMsg(null)}>
            Dismiss
          </button>
        </div>
      )}

      {mainTab === "ledger" && (
        <>
          <div className="activity-scope-bar">
            <div className="settings-tabs-bar" role="tablist" aria-label="Activity scope">
              <button
                type="button"
                role="tab"
                aria-selected={scope === "agent_chat"}
                className={
                  scope === "agent_chat"
                    ? "settings-underline-tab active"
                    : "settings-underline-tab"
                }
                onClick={() => handleScopeChange("agent_chat")}
              >
                Agent Chat Actions ({countsByScope.agent_chat ?? 0})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={scope === "system_ops"}
                className={
                  scope === "system_ops"
                    ? "settings-underline-tab active"
                    : "settings-underline-tab"
                }
                onClick={() => handleScopeChange("system_ops")}
              >
                System &amp; Ops ({countsByScope.system_ops ?? 0})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={scope === "all"}
                className={
                  scope === "all" ? "settings-underline-tab active" : "settings-underline-tab"
                }
                onClick={() => handleScopeChange("all")}
              >
                All Events ({totalAllScopes})
              </button>
            </div>

            <div className="settings-chip-row" aria-label="Action type counts">
              {ACTION_META.map((meta) => {
                const count = countsByAction[meta.key] ?? 0;
                const isSelected = actionType === meta.key;
                return (
                  <button
                    key={meta.key}
                    type="button"
                    aria-pressed={isSelected}
                    className={`pill activity-action-pill ${meta.pillClass}${isSelected ? " is-selected" : ""}`}
                    onClick={() => {
                      setActionType(isSelected ? "" : meta.key);
                      setOffset(0);
                    }}
                  >
                    {meta.label}: {count}
                  </button>
                );
              })}
            </div>
          </div>

          <SettingsGroup title="Filters" ariaLabel="Activity filters">
            <div className="activity-filter-grid">
              <div className="activity-filter-field">
                <label className="field-label" htmlFor="activity-session-filter">
                  Chat Session
                </label>
                <select
                  id="activity-session-filter"
                  name="activity_session"
                  className="select-input"
                  value={sessionId}
                  onChange={(e) => {
                    setSessionId(e.target.value);
                    setOffset(0);
                  }}
                >
                  <option value="">All Sessions</option>
                  {sessionOptions.map((sess) => (
                    <option key={sess.id} value={sess.id}>
                      {sess.title}
                    </option>
                  ))}
                </select>
              </div>

              <div className="activity-filter-field">
                <label className="field-label" htmlFor="activity-action-filter">
                  Action Type
                </label>
                <select
                  id="activity-action-filter"
                  name="activity_action"
                  className="select-input"
                  value={actionType}
                  onChange={(e) => {
                    setActionType(e.target.value);
                    setOffset(0);
                  }}
                >
                  <option value="">All Actions</option>
                  <option value="read">Read</option>
                  <option value="local_write">Write (Local)</option>
                  <option value="external_send">Send (External)</option>
                  <option value="privileged">Privileged</option>
                  <option value="system">System</option>
                </select>
              </div>

              <div className="activity-filter-field activity-filter-search">
                <label className="field-label" htmlFor="activity-search-input">
                  Search
                </label>
                <input
                  id="activity-search-input"
                  name="activity_search"
                  type="search"
                  className="text-input"
                  placeholder="Search tool, target, details..."
                  value={searchText}
                  onChange={(e) => {
                    setSearchText(e.target.value);
                    setOffset(0);
                  }}
                />
              </div>

              <div className="activity-filter-field">
                <label className="field-label" htmlFor="activity-from-date">
                  From Date
                </label>
                <input
                  id="activity-from-date"
                  name="activity_from_date"
                  type="date"
                  className="select-input"
                  value={fromDate}
                  onChange={(e) => {
                    setFromDate(e.target.value);
                    setOffset(0);
                  }}
                />
              </div>

              <div className="activity-filter-field">
                <label className="field-label" htmlFor="activity-to-date">
                  To Date
                </label>
                <input
                  id="activity-to-date"
                  name="activity_to_date"
                  type="date"
                  className="select-input"
                  value={toDate}
                  onChange={(e) => {
                    setToDate(e.target.value);
                    setOffset(0);
                  }}
                />
              </div>

              <div className="activity-filter-field">
                <label className="field-label" htmlFor="activity-sort-by">
                  Sort By
                </label>
                <select
                  id="activity-sort-by"
                  name="activity_sort_by"
                  className="select-input"
                  value={sortBy}
                  onChange={(e) => {
                    setSortBy(e.target.value as ActivitySortBy);
                    setOffset(0);
                  }}
                >
                  <option value="created_at">Time</option>
                  <option value="action_type">Action</option>
                  <option value="tool_name">Tool</option>
                  <option value="session_title">Chat</option>
                  <option value="status">Status</option>
                  <option value="duration_ms">Duration</option>
                </select>
              </div>

              <div className="activity-filter-field">
                <label className="field-label" htmlFor="activity-sort-dir">
                  Direction
                </label>
                <select
                  id="activity-sort-dir"
                  name="activity_sort_dir"
                  className="select-input"
                  value={sortDir}
                  onChange={(e) => {
                    setSortDir(e.target.value as ActivitySortDir);
                    setOffset(0);
                  }}
                >
                  <option value="desc">Newest / Desc</option>
                  <option value="asc">Oldest / Asc</option>
                </select>
              </div>

              <div className="activity-filter-reset">
                <button type="button" className="btn-ghost" onClick={handleResetFilters}>
                  Reset Filters
                </button>
              </div>
            </div>
          </SettingsGroup>

          <div className="settings-table-wrap">
            <table className="audit-table">
              <thead>
                <tr>
                  <th>
                    <button
                      type="button"
                      className="table-sort-btn"
                      onClick={() => handleHeaderSort("created_at")}
                    >
                      Time{sortIndicator("created_at")}
                    </button>
                  </th>
                  <th className="activity-chat-col">
                    <button
                      type="button"
                      className="table-sort-btn"
                      onClick={() => handleHeaderSort("session_title")}
                    >
                      Chat{sortIndicator("session_title")}
                    </button>
                  </th>
                  <th>
                    <button
                      type="button"
                      className="table-sort-btn"
                      onClick={() => handleHeaderSort("action_type")}
                    >
                      Action{sortIndicator("action_type")}
                    </button>
                  </th>
                  <th>
                    <button
                      type="button"
                      className="table-sort-btn"
                      onClick={() => handleHeaderSort("tool_name")}
                    >
                      Tool / Event{sortIndicator("tool_name")}
                    </button>
                  </th>
                  <th>Target Resource</th>
                  <th>
                    <button
                      type="button"
                      className="table-sort-btn"
                      onClick={() => handleHeaderSort("status")}
                    >
                      Status{sortIndicator("status")}
                    </button>
                  </th>
                  <th>
                    <button
                      type="button"
                      className="table-sort-btn"
                      onClick={() => handleHeaderSort("duration_ms")}
                    >
                      Duration{sortIndicator("duration_ms")}
                    </button>
                  </th>
                  <th>Model</th>
                  <th className="activity-controls-col">Controls</th>
                </tr>
              </thead>
              <tbody>
                {items.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="empty-cell">
                      {loading ? "Loading activity entries..." : "No matching activity entries."}
                    </td>
                  </tr>
                ) : (
                  items.map((entry) => {
                    const isExpanded = expandedId === entry.id;
                    const isConfirmingDel = confirmDeleteId === entry.id;
                    const isDeleting = deletingId === entry.id;
                    const actMeta = actionBadgeLabel(entry.action_type);

                    return (
                      <Fragment key={entry.id}>
                        <tr className="audit-row">
                          <td className="mono-cell" title={entry.created_at}>
                            {formatTimestamp(entry.created_at)}
                          </td>
                          <td className="activity-chat-col">
                            {entry.session_id ? (
                              <button
                                type="button"
                                className="activity-session-link"
                                onClick={() => onOpenSession(entry.session_id!)}
                              >
                                {entry.session_title || "(Deleted session)"}
                              </button>
                            ) : (
                              <span className="muted-note">—</span>
                            )}
                          </td>
                          <td>
                            <span className={actMeta.className}>{actMeta.label}</span>
                          </td>
                          <td>
                            <code className="tool-name">{entry.tool_name}</code>
                          </td>
                          <td
                            className="mono-cell activity-target-cell"
                            title={entry.target_resource}
                          >
                            {entry.target_resource || "—"}
                          </td>
                          <td>
                            <span className={statusBadgeClass(entry.status)}>{entry.status}</span>
                          </td>
                          <td className="mono-cell">
                            {entry.duration_ms !== null ? `${entry.duration_ms} ms` : "—"}
                          </td>
                          <td className="mono-cell">{entry.model_profile || "—"}</td>
                          <td className="activity-controls-col">
                            <div className="activity-row-controls">
                              <button
                                type="button"
                                className="btn-ghost btn-xs"
                                aria-expanded={isExpanded}
                                onClick={() => setExpandedId(isExpanded ? null : entry.id)}
                              >
                                {isExpanded ? "Hide" : "Inspect"}
                              </button>
                              {isConfirmingDel ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn-deny btn-xs"
                                    disabled={isDeleting}
                                    onClick={() => void handleConfirmSingleDelete(entry.id)}
                                  >
                                    {isDeleting ? "..." : "Confirm"}
                                  </button>
                                  <button
                                    type="button"
                                    className="btn-ghost btn-xs"
                                    disabled={isDeleting}
                                    onClick={() => setConfirmDeleteId(null)}
                                  >
                                    Cancel
                                  </button>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  className="btn-deny btn-xs"
                                  aria-label={`Delete entry ${entry.tool_name}`}
                                  onClick={() => setConfirmDeleteId(entry.id)}
                                >
                                  Delete
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                        {isExpanded && (
                          <tr className="audit-detail-row">
                            <td colSpan={9}>
                              <div className="audit-detail-grid">
                                <div className="activity-detail-meta">
                                  <PolicyBadge tier={entry.policy_tier} decision={entry.decision} />
                                  <span className="pill pill-neutral">
                                    Scope: {entry.event_scope}
                                  </span>
                                  {entry.approval_status && (
                                    <span className="pill pill-neutral">
                                      Approval: {entry.approval_status}
                                    </span>
                                  )}
                                  {entry.approved_by && (
                                    <span className="pill pill-neutral">
                                      By: {entry.approved_by}
                                    </span>
                                  )}
                                </div>
                                <div>
                                  <div className="preview-label">Arguments JSON</div>
                                  <pre className="mono-preview">{entry.arguments_json}</pre>
                                </div>
                                {entry.dry_run_preview && (
                                  <div>
                                    <div className="preview-label">Dry-Run Preview</div>
                                    <pre className="mono-preview">{entry.dry_run_preview}</pre>
                                  </div>
                                )}
                                {entry.result_summary && (
                                  <div>
                                    <div className="preview-label">Result Summary</div>
                                    <pre className="mono-preview">{entry.result_summary}</pre>
                                  </div>
                                )}
                                {entry.error_text && (
                                  <div>
                                    <div className="preview-label">Error</div>
                                    <pre className="mono-preview">{entry.error_text}</pre>
                                  </div>
                                )}
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          <div className="activity-pagination-bar">
            <span className="muted-note">
              Showing {rangeStart}–{rangeEnd} of {total}
            </span>
            {total > PAGE_LIMIT && (
              <div className="activity-pagination-actions">
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  disabled={offset === 0 || loading}
                  onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_LIMIT))}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  disabled={offset + items.length >= total || loading}
                  onClick={() => setOffset((prev) => prev + PAGE_LIMIT)}
                >
                  Next
                </button>
              </div>
            )}
          </div>

          <SettingsGroup
            title="Retention & Safe Bulk Deletion"
            ariaLabel="Safe Activity Retention & Bulk Deletion"
          >
            <div className="activity-bulk-grid">
              <div className="activity-bulk-box">
                <div className="activity-bulk-title">Delete by Date Range</div>
                <div className="activity-bulk-controls">
                  <div className="activity-filter-field">
                    <label className="field-label" htmlFor="activity-del-from">
                      Range From
                    </label>
                    <input
                      id="activity-del-from"
                      name="activity_del_from"
                      type="date"
                      className="select-input"
                      value={delFromDate}
                      onChange={(e) => {
                        setDelFromDate(e.target.value);
                        setConfirmDeleteRange(false);
                      }}
                    />
                  </div>
                  <div className="activity-filter-field">
                    <label className="field-label" htmlFor="activity-del-to">
                      Range To
                    </label>
                    <input
                      id="activity-del-to"
                      name="activity_del_to"
                      type="date"
                      className="select-input"
                      value={delToDate}
                      onChange={(e) => {
                        setDelToDate(e.target.value);
                        setConfirmDeleteRange(false);
                      }}
                    />
                  </div>
                  <div className="activity-filter-field">
                    <label className="field-label" htmlFor="activity-del-range-scope">
                      Range Scope
                    </label>
                    <select
                      id="activity-del-range-scope"
                      name="activity_del_range_scope"
                      className="select-input"
                      value={delRangeScope}
                      onChange={(e) => setDelRangeScope(e.target.value as ActivityScope)}
                    >
                      <option value="all">All Scopes</option>
                      <option value="agent_chat">Agent Chat Actions</option>
                      <option value="system_ops">System &amp; Ops</option>
                    </select>
                  </div>
                  <div className="activity-bulk-actions">
                    {confirmDeleteRange ? (
                      <>
                        <button
                          type="button"
                          className="btn-deny"
                          disabled={deletingRange}
                          onClick={() => void handleConfirmRangeDelete()}
                        >
                          {deletingRange ? "Deleting..." : "Confirm Delete Range"}
                        </button>
                        <button
                          type="button"
                          className="btn-ghost"
                          disabled={deletingRange}
                          onClick={() => setConfirmDeleteRange(false)}
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="btn-deny"
                        disabled={!delFromDate && !delToDate}
                        onClick={() => setConfirmDeleteRange(true)}
                      >
                        Delete Range
                      </button>
                    )}
                  </div>
                </div>
              </div>

              <div className="activity-bulk-box">
                <div className="activity-bulk-title">Prune Older Than X Days</div>
                <div className="activity-bulk-controls">
                  <div className="activity-filter-field">
                    <label className="field-label" htmlFor="activity-del-days">
                      Older Than (Days)
                    </label>
                    <input
                      id="activity-del-days"
                      name="activity_del_days"
                      type="number"
                      min={1}
                      className="select-input"
                      value={delDays}
                      onChange={(e) => {
                        setDelDays(e.target.value);
                        setConfirmPruneDays(false);
                      }}
                    />
                  </div>
                  <div className="activity-filter-field">
                    <label className="field-label" htmlFor="activity-del-days-scope">
                      Prune Scope
                    </label>
                    <select
                      id="activity-del-days-scope"
                      name="activity_del_days_scope"
                      className="select-input"
                      value={delDaysScope}
                      onChange={(e) => setDelDaysScope(e.target.value as ActivityScope)}
                    >
                      <option value="all">All Scopes</option>
                      <option value="agent_chat">Agent Chat Actions</option>
                      <option value="system_ops">System &amp; Ops</option>
                    </select>
                  </div>
                  <div className="activity-bulk-actions">
                    {confirmPruneDays ? (
                      <>
                        <button
                          type="button"
                          className="btn-deny"
                          disabled={pruningDays}
                          onClick={() => void handleConfirmPruneDays()}
                        >
                          {pruningDays ? "Pruning..." : "Confirm Prune"}
                        </button>
                        <button
                          type="button"
                          className="btn-ghost"
                          disabled={pruningDays}
                          onClick={() => setConfirmPruneDays(false)}
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="btn-deny"
                        onClick={() => setConfirmPruneDays(true)}
                      >
                        Prune Older Entries
                      </button>
                    )}
                  </div>
                </div>
              </div>
            </div>
          </SettingsGroup>
        </>
      )}

      {mainTab === "approvals" && (
        <SettingsGroup
          title={`Pending Approvals (${pendingApprovals.length})`}
          description="Open the owning chat session to inspect diffs and approve or deny actions."
        >
          {pendingApprovals.length === 0 ? (
            <p className="settings-empty-note">No pending approvals right now.</p>
          ) : (
            <ul className="settings-rule-list">
              {pendingApprovals.map((ap) => (
                <li key={ap.id} className="settings-rule-row">
                  <div className="settings-row-info">
                    <div className="settings-chip-row">
                      <code className="tool-name">{ap.tool_name}</code>
                      <PolicyBadge tier={ap.policy_tier} decision="require_approval" />
                    </div>
                    <span className="settings-row-desc">{ap.dry_run_preview}</span>
                  </div>
                  <div className="settings-row-control">
                    {ap.session_id && (
                      <button
                        type="button"
                        className="btn-primary btn-xs"
                        onClick={() => onOpenSession(ap.session_id!)}
                      >
                        Open Session
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </SettingsGroup>
      )}

      {mainTab === "runs" && (
        <SettingsGroup
          title={`Active Runs (${runningRuns.length})`}
          description="Live background generation runs currently executing on the daemon."
        >
          {runningRuns.length === 0 ? (
            <p className="settings-empty-note">No active background runs right now.</p>
          ) : (
            <ul className="settings-rule-list">
              {runningRuns.map((run) => (
                <li key={run.run_id} className="settings-rule-row">
                  <div className="settings-row-info">
                    <div className="settings-chip-row">
                      <code className="tool-name">{run.run_id}</code>
                      <span className="pill pill-amber">{run.status}</span>
                      <span className="pill pill-neutral">{run.resource_pool || "local_gpu"}</span>
                    </div>
                    <span className="settings-row-desc">
                      Started: {formatTimestamp(run.started_at)}
                    </span>
                  </div>
                  <div className="settings-row-control">
                    <button
                      type="button"
                      className="btn-primary btn-xs"
                      onClick={() => onOpenSession(run.session_id)}
                    >
                      Open Session
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </SettingsGroup>
      )}
    </SettingsLayout>
  );
}
