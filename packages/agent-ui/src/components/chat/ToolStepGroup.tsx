import type { ToolTraceItem } from "../../types";
import { ToolCallsDropdown } from "../ToolCallsDropdown";
import { extractConsultProviderBadge } from "./chatUtils";

export interface ToolStepGroupProps {
  toolTrace: ToolTraceItem[];
}

export function ToolStepGroup({ toolTrace }: ToolStepGroupProps) {
  if (toolTrace.length === 0) {
    return null;
  }

  const consultBadge = extractConsultProviderBadge(toolTrace);
  if (!consultBadge) {
    return (
      <div className="tool-step-group">
        <ToolCallsDropdown toolTrace={toolTrace} />
      </div>
    );
  }

  return (
    <div
      className="tool-calls-row"
      style={{
        display: "flex",
        alignItems: "flex-start",
        gap: "8px",
        flexWrap: "wrap",
      }}
    >
      <div style={{ flex: "0 1 auto", minWidth: 0, maxWidth: "100%" }}>
        <ToolCallsDropdown toolTrace={toolTrace} />
      </div>
      <span
        className={consultBadge.hasFailover ? "pill pill-amber" : "pill pill-mcp"}
        title={consultBadge.tooltip}
        style={{
          marginTop: "3px",
          fontSize: "11px",
          padding: "2px 8px",
          whiteSpace: "nowrap",
        }}
      >
        {consultBadge.hasFailover ? `${consultBadge.label} · failover` : consultBadge.label}
      </span>
    </div>
  );
}
