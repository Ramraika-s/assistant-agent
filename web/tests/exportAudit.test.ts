import { describe, expect, it } from "vitest";

import {
  escapeCsvField,
  formatAuditCsv,
  formatAuditJson,
  makeAuditExportFilename,
} from "../src/lib/exportAudit";
import type { AuditEventResponse } from "../src/types";

describe("exportAudit helpers", () => {
  it("neutralizes spreadsheet formula prefixes and quotes RFC 4180 fields", () => {
    expect(escapeCsvField("=CMD('calc')")).toBe("'=CMD('calc')");
    expect(escapeCsvField("+1+2")).toBe("'+1+2");
    expect(escapeCsvField("-10")).toBe("'-10");
    expect(escapeCsvField("@SUM(A1:A2)")).toBe("'@SUM(A1:A2)");
    expect(escapeCsvField("\tindented")).toBe("'\tindented");
    expect(escapeCsvField("\rcarriage")).toBe('"\'\rcarriage"');
    expect(escapeCsvField('hello, "world"\nline2')).toBe('"hello, ""world""\nline2"');
    expect(escapeCsvField(null)).toBe("");
  });

  it("formats audit rows as JSON and RFC 4180 CSV", () => {
    const rows: AuditEventResponse[] = [
      {
        id: "aud-1",
        session_id: null,
        tool_name: "fedora_sys.disk_usage",
        arguments_json: '{"path":"/"}',
        policy_tier: "tier_0_read_only",
        decision: "auto_allow",
        dry_run_preview: null,
        approval_status: "auto_allowed",
        approved_by: null,
        result_summary: '=HYPERLINK("http://evil")',
        error_text: null,
        duration_ms: 12,
        created_at: "2026-12-16T07:00:00Z",
      },
    ];

    const jsonText = formatAuditJson(rows);
    expect(JSON.parse(jsonText)).toEqual(rows);

    const csvText = formatAuditCsv(rows);
    const lines = csvText.trimEnd().split("\r\n");
    expect(lines).toHaveLength(2);
    expect(lines[0]).toContain("id,session_id,tool_name");
    expect(lines[1]).toContain('"\'=HYPERLINK(""http://evil"")"');

    const filename = makeAuditExportFilename("csv", new Date(2026, 11, 16, 13, 5, 9));
    expect(filename).toBe("assistant-agent-audit-20261216-130509.csv");
  });
});
