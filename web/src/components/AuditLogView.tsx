import { Fragment, useMemo, useState } from "react";

import {
  formatAuditCsv,
  formatAuditJson,
  makeAuditExportFilename,
  triggerFileDownload,
} from "../lib/exportAudit";
import type { AuditEventResponse } from "../types";
import { PolicyBadge } from "./PolicyBadge";

interface AuditLogViewProps {
  events: AuditEventResponse[];
  onRefresh: () => void;
}

export function AuditLogView({ events, onRefresh }: AuditLogViewProps) {
  const [search, setSearch] = useState("");
  const [tierFilter, setTierFilter] = useState("all");
  const [decisionFilter, setDecisionFilter] = useState("all");
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    return events.filter((ev) => {
      if (tierFilter !== "all" && ev.policy_tier !== tierFilter) {
        return false;
      }
      if (decisionFilter !== "all" && ev.decision !== decisionFilter) {
        return false;
      }
      if (!query) {
        return true;
      }
      const haystack = [
        ev.tool_name,
        ev.arguments_json,
        ev.result_summary ?? "",
        ev.error_text ?? "",
        ev.approval_status ?? "",
      ]
        .join(" ")
        .toLowerCase();
      return haystack.includes(query);
    });
  }, [events, search, tierFilter, decisionFilter]);

  return (
    <main className="audit-main">
      <div className="audit-toolbar">
        <input
          id="audit-search-input"
          name="audit_search"
          type="search"
          className="text-input"
          placeholder="Search tool name, arguments, output..."
          aria-label="Search audit log"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />

        <select
          id="audit-tier-filter"
          name="audit_tier"
          className="select-input select-compact"
          aria-label="Filter by policy tier"
          value={tierFilter}
          onChange={(e) => setTierFilter(e.target.value)}
        >
          <option value="all">All Tiers</option>
          <option value="tier_0_read_only">Tier 0 Read-Only</option>
          <option value="tier_1_local_write">Tier 1 Local Write</option>
          <option value="tier_2_privileged">Tier 2 Privileged</option>
        </select>

        <select
          id="audit-decision-filter"
          name="audit_decision"
          className="select-input select-compact"
          aria-label="Filter by decision"
          value={decisionFilter}
          onChange={(e) => setDecisionFilter(e.target.value)}
        >
          <option value="all">All Decisions</option>
          <option value="auto_allow">Auto Allow</option>
          <option value="require_approval">Require Approval</option>
          <option value="require_approval_and_pkexec">Approval + pkexec</option>
          <option value="deny">Deny</option>
        </select>

        <button type="button" className="btn-ghost" onClick={onRefresh}>
          Reload
        </button>

        <div className="audit-export-group">
          <button
            type="button"
            className="btn-ghost"
            onClick={() =>
              triggerFileDownload(
                formatAuditJson(filtered),
                makeAuditExportFilename("json"),
                "application/json",
              )
            }
          >
            Export JSON
          </button>
          <button
            type="button"
            className="btn-ghost"
            onClick={() =>
              triggerFileDownload(
                formatAuditCsv(filtered),
                makeAuditExportFilename("csv"),
                "text/csv;charset=utf-8",
              )
            }
          >
            Export CSV
          </button>
        </div>
      </div>

      <div className="audit-table-wrap">
        <table className="audit-table">
          <thead>
            <tr>
              <th>Tool</th>
              <th>Policy Tier</th>
              <th>Status</th>
              <th>Duration</th>
              <th>Timestamp</th>
              <th aria-label="Details" />
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 ? (
              <tr>
                <td colSpan={6} className="empty-cell">
                  No matching audit events.
                </td>
              </tr>
            ) : (
              filtered.map((ev) => {
                const isExpanded = expandedId === ev.id;
                return (
                  <Fragment key={ev.id}>
                    <tr className="audit-row">
                      <td>
                        <code>{ev.tool_name}</code>
                      </td>
                      <td>
                        <PolicyBadge tier={ev.policy_tier} decision={ev.decision} />
                      </td>
                      <td>{ev.approval_status ?? ev.decision}</td>
                      <td>{ev.duration_ms !== null ? `${ev.duration_ms} ms` : "—"}</td>
                      <td className="mono-cell">{ev.created_at}</td>
                      <td>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setExpandedId(isExpanded ? null : ev.id)}
                        >
                          {isExpanded ? "Hide" : "Inspect"}
                        </button>
                      </td>
                    </tr>
                    {isExpanded && (
                      <tr className="audit-detail-row">
                        <td colSpan={6}>
                          <div className="audit-detail-grid">
                            <div>
                              <div className="preview-label">Arguments JSON</div>
                              <pre className="mono-preview">{ev.arguments_json}</pre>
                            </div>
                            {ev.dry_run_preview && (
                              <div>
                                <div className="preview-label">Dry-Run Preview</div>
                                <pre className="mono-preview">{ev.dry_run_preview}</pre>
                              </div>
                            )}
                            {ev.result_summary && (
                              <div>
                                <div className="preview-label">Result Summary</div>
                                <pre className="mono-preview">{ev.result_summary}</pre>
                              </div>
                            )}
                            {ev.error_text && (
                              <div>
                                <div className="preview-label">Error</div>
                                <pre className="mono-preview">{ev.error_text}</pre>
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
    </main>
  );
}
