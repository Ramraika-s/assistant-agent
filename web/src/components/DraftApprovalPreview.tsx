import { useState } from "react";

import type { ApprovalResponse, PayloadPreview } from "../types";
import { MarkdownContent } from "./MarkdownContent";

const DRAFT_TOOL_BADGES: Record<string, string> = {
  "google.gmail_send": "Gmail Send",
  "google.gmail_create_draft": "Gmail Draft",
  "google.gmail_reply": "Gmail Reply",
  "google.gmail_send_draft": "Gmail Send Draft",
  "google.calendar_create_event": "New Calendar Event",
  "google.calendar_update_event": "Update Calendar Event",
  "github.create_issue": "New Issue",
  "github.create_pr": "Pull Request",
  "github.create_comment": "Comment",
  "github.merge_pr": "Merge PR",
};

export function isDraftPreviewTool(toolName: string): boolean {
  return Object.prototype.hasOwnProperty.call(DRAFT_TOOL_BADGES, toolName);
}

function asPlainObject(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  return value as Record<string, unknown>;
}

function tryParseJsonObject(raw: string | null | undefined): Record<string, unknown> | null {
  if (!raw || !raw.trim()) {
    return null;
  }
  try {
    return asPlainObject(JSON.parse(raw));
  } catch {
    return null;
  }
}

function asNonEmptyString(value: unknown): string {
  if (typeof value === "string") {
    return value.trim();
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return "";
}

function formatCalendarTime(value: unknown): string {
  if (typeof value === "string") {
    return value.trim();
  }
  const obj = asPlainObject(value);
  if (obj) {
    return asNonEmptyString(obj.dateTime ?? obj.date ?? "");
  }
  return "";
}

function normalizeStringList(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value
      .map((item) => {
        if (typeof item === "string") {
          return item.trim();
        }
        const obj = asPlainObject(item);
        if (obj) {
          return asNonEmptyString(obj.email ?? obj.name ?? obj.login ?? "");
        }
        return "";
      })
      .filter(Boolean);
  }
  if (typeof value === "string" && value.trim()) {
    return value
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean);
  }
  return [];
}

export function extractBoundApprovalFields(approval: ApprovalResponse): {
  fields: Record<string, unknown>;
  fullSha256: string;
  shortFingerprint: string;
  rawPayloadText: string;
} {
  const argsObj = tryParseJsonObject(approval.arguments_json) ?? {};
  const dryRunObj = tryParseJsonObject(approval.dry_run_preview) ?? {};
  const dryRunNestedPreview = asPlainObject(dryRunObj.preview) ?? {};
  const dryRunNestedArgs = asPlainObject(dryRunObj.arguments) ?? {};

  const preview = approval.payload_preview as
    | Partial<PayloadPreview>
    | Record<string, unknown>
    | null
    | undefined;
  let summaryFields: Record<string, unknown> = {};
  let fullSha256 = approval.payload_sha256 ?? "";
  let shortFingerprint = "";

  if (preview && typeof preview === "object") {
    if ("payload_sha256" in preview && typeof preview.payload_sha256 === "string" && !fullSha256) {
      fullSha256 = preview.payload_sha256;
    }
    if ("short_fingerprint" in preview && typeof preview.short_fingerprint === "string") {
      shortFingerprint = preview.short_fingerprint;
    }
    if (
      "summary_fields" in preview &&
      preview.summary_fields &&
      typeof preview.summary_fields === "object" &&
      !Array.isArray(preview.summary_fields)
    ) {
      summaryFields = preview.summary_fields as Record<string, unknown>;
    } else {
      const ignored = new Set(["tool_name", "payload_sha256", "short_fingerprint"]);
      for (const [key, val] of Object.entries(preview)) {
        if (!ignored.has(key)) {
          summaryFields[key] = val;
        }
      }
    }
  }

  if (!shortFingerprint && fullSha256) {
    shortFingerprint = fullSha256.slice(0, 12);
  }

  // Merge exact bound arguments on top of preview summaries so exact arguments
  // (such as full untruncated body/description) take precedence when present.
  const merged: Record<string, unknown> = {
    ...dryRunNestedPreview,
    ...dryRunNestedArgs,
    ...summaryFields,
  };

  for (const tagKey of ["account", "account_name", "account_email", "account_username"]) {
    if (dryRunObj[tagKey] !== undefined && merged[tagKey] === undefined) {
      merged[tagKey] = dryRunObj[tagKey];
    }
  }

  for (const [key, val] of Object.entries(argsObj)) {
    if (val !== undefined && val !== null && val !== "") {
      merged[key] = val;
    }
  }

  let rawPayloadText = approval.dry_run_preview?.trim() ?? "";
  const hasRealArgs = Object.keys(argsObj).length > 0;
  if (!rawPayloadText) {
    rawPayloadText = hasRealArgs
      ? JSON.stringify(argsObj, null, 2)
      : approval.arguments_json || "{}";
  }

  return { fields: merged, fullSha256, shortFingerprint, rawPayloadText };
}

function resolveGoogleAccountLabel(fields: Record<string, unknown>): string {
  const fromVal = asNonEmptyString(fields.from);
  if (fromVal) {
    return fromVal;
  }
  const acctName = asNonEmptyString(fields.account_name);
  const acctEmail = asNonEmptyString(fields.account_email);
  if (acctName && acctEmail) {
    return `${acctName} <${acctEmail}>`;
  }
  if (acctEmail) {
    return acctEmail;
  }
  return asNonEmptyString(fields.account);
}

function resolveGitHubAccountLabel(fields: Record<string, unknown>): string {
  const acctName = asNonEmptyString(fields.account_name);
  const acctUser = asNonEmptyString(fields.account_username).replace(/^@/, "");
  if (acctName && acctUser) {
    return `${acctName} (@${acctUser})`;
  }
  if (acctUser) {
    return `@${acctUser}`;
  }
  return asNonEmptyString(fields.account);
}

interface DraftApprovalPreviewProps {
  approval: ApprovalResponse;
  showRawDrawer?: boolean;
}

export function DraftApprovalPreview({
  approval,
  showRawDrawer = true,
}: DraftApprovalPreviewProps) {
  const [rawOpen, setRawOpen] = useState(false);
  const { fields, fullSha256, rawPayloadText } = extractBoundApprovalFields(approval);
  const badge = DRAFT_TOOL_BADGES[approval.tool_name] ?? "Draft Preview";
  const tool = approval.tool_name;

  const renderCardBody = () => {
    if (
      tool === "google.gmail_send" ||
      tool === "google.gmail_create_draft" ||
      tool === "google.gmail_reply" ||
      tool === "google.gmail_send_draft"
    ) {
      const from = resolveGoogleAccountLabel(fields);
      const to = asNonEmptyString(
        fields.to ?? fields.recipient ?? normalizeStringList(fields.recipients).join(", "),
      );
      const cc = asNonEmptyString(fields.cc);
      const bcc = asNonEmptyString(fields.bcc);
      const subject = asNonEmptyString(fields.subject);
      const draftId = asNonEmptyString(fields.draft_id);
      const threadId = asNonEmptyString(fields.thread_id);
      const body = asNonEmptyString(
        fields.body ?? fields.body_preview ?? fields.content ?? fields.message,
      );

      return (
        <div className="draft-card draft-card-gmail">
          <div className="draft-card-top">
            <span className="draft-kind-badge draft-badge-gmail">{badge}</span>
            {draftId && <code className="draft-meta-code">draft:{draftId}</code>}
            {threadId && <code className="draft-meta-code">thread:{threadId}</code>}
          </div>

          <dl className="draft-headers-grid">
            {from && (
              <div className="draft-header-row">
                <dt>From</dt>
                <dd>{from}</dd>
              </div>
            )}
            {to && (
              <div className="draft-header-row">
                <dt>To</dt>
                <dd>{to}</dd>
              </div>
            )}
            {cc && (
              <div className="draft-header-row">
                <dt>CC</dt>
                <dd>{cc}</dd>
              </div>
            )}
            {bcc && (
              <div className="draft-header-row">
                <dt>BCC</dt>
                <dd>{bcc}</dd>
              </div>
            )}
            {subject && (
              <div className="draft-header-row">
                <dt>Subject</dt>
                <dd className="draft-subject-value">{subject}</dd>
              </div>
            )}
          </dl>

          {body && (
            <>
              <div className="draft-divider" />
              <div className="draft-email-body">{body}</div>
            </>
          )}
        </div>
      );
    }

    if (
      tool === "google.calendar_create_event" ||
      tool === "google.calendar_update_event"
    ) {
      const updates = asPlainObject(fields.updates) ?? {};
      const account = resolveGoogleAccountLabel(fields);
      const summary = asNonEmptyString(fields.summary ?? fields.title ?? updates.summary);
      const startVal = formatCalendarTime(
        fields.start_iso ?? fields.start ?? updates.start,
      );
      const endVal = formatCalendarTime(fields.end_iso ?? fields.end ?? updates.end);
      const location = asNonEmptyString(fields.location ?? updates.location);
      const calendarId = asNonEmptyString(fields.calendar_id);
      const eventId = asNonEmptyString(fields.event_id);
      const attendees = normalizeStringList(fields.attendees);
      const description = asNonEmptyString(
        fields.description ?? fields.description_preview ?? updates.description,
      );

      return (
        <div className="draft-card draft-card-calendar">
          <div className="draft-card-top">
            <span className="draft-kind-badge draft-badge-calendar">{badge}</span>
            {calendarId && calendarId !== "primary" && (
              <span className="draft-meta-pill">Calendar: {calendarId}</span>
            )}
            {eventId && <code className="draft-meta-code">event:{eventId}</code>}
          </div>

          {summary && <div className="draft-event-title">{summary}</div>}

          <dl className="draft-headers-grid">
            {account && (
              <div className="draft-header-row">
                <dt>Account</dt>
                <dd>{account}</dd>
              </div>
            )}
            {(startVal || endVal) && (
              <div className="draft-header-row">
                <dt>When</dt>
                <dd className="draft-time-range">
                  <span>{startVal || "—"}</span>
                  <span aria-hidden="true">→</span>
                  <span>{endVal || "—"}</span>
                </dd>
              </div>
            )}
            {location && (
              <div className="draft-header-row">
                <dt>Location</dt>
                <dd>{location}</dd>
              </div>
            )}
            {attendees.length > 0 && (
              <div className="draft-header-row">
                <dt>Attendees</dt>
                <dd className="draft-chips-wrap">
                  {attendees.map((att) => (
                    <span key={att} className="draft-chip">
                      {att}
                    </span>
                  ))}
                </dd>
              </div>
            )}
          </dl>

          {description && (
            <>
              <div className="draft-divider" />
              <div className="draft-email-body">{description}</div>
            </>
          )}
        </div>
      );
    }

    // GitHub: create_issue, create_pr, create_comment, merge_pr
    const account = resolveGitHubAccountLabel(fields);
    const owner = asNonEmptyString(fields.owner);
    const rawRepo = asNonEmptyString(fields.repo);
    const repoDisplay =
      owner && rawRepo && !rawRepo.includes("/") ? `${owner}/${rawRepo}` : rawRepo || owner;
    const itemNum = asNonEmptyString(
      fields.pr_number ?? fields.pull_number ?? fields.issue_number,
    );
    const title = asNonEmptyString(fields.title ?? fields.commit_title);
    const base = asNonEmptyString(fields.base);
    const head = asNonEmptyString(fields.head);
    const isDraftPr = fields.draft === true;
    const mergeMethod = asNonEmptyString(fields.merge_method);
    const labels = normalizeStringList(fields.labels);
    const body = asNonEmptyString(
      fields.body ?? fields.body_preview ?? fields.content ?? fields.message,
    );

    return (
      <div className="draft-card draft-card-github">
        <div className="draft-card-top">
          <span className="draft-kind-badge draft-badge-github">{badge}</span>
          {repoDisplay && (
            <code className="draft-repo-badge">
              {repoDisplay}
              {itemNum ? `#${itemNum}` : ""}
            </code>
          )}
          {isDraftPr && <span className="draft-chip">Draft PR</span>}
          {mergeMethod && <span className="draft-chip">Method: {mergeMethod}</span>}
        </div>

        {title && <div className="draft-event-title">{title}</div>}

        <dl className="draft-headers-grid">
          {account && (
            <div className="draft-header-row">
              <dt>Account</dt>
              <dd>{account}</dd>
            </div>
          )}
          {(base || head) && (
            <div className="draft-header-row">
              <dt>Branches</dt>
              <dd className="draft-branch-flow">
                <code>{base || "main"}</code>
                <span aria-hidden="true">←</span>
                <code>{head || "head"}</code>
              </dd>
            </div>
          )}
          {labels.length > 0 && (
            <div className="draft-header-row">
              <dt>Labels</dt>
              <dd className="draft-chips-wrap">
                {labels.map((lbl) => (
                  <span key={lbl} className="draft-chip draft-chip-label">
                    {lbl}
                  </span>
                ))}
              </dd>
            </div>
          )}
        </dl>

        {body && (
          <>
            <div className="draft-divider" />
            <div className="draft-markdown-body">
              <MarkdownContent content={body} />
            </div>
          </>
        )}
      </div>
    );
  };

  return (
    <div className="draft-preview-wrap">
      {renderCardBody()}

      {showRawDrawer && (
        <details className="draft-raw-drawer" open={rawOpen}>
          <summary
            onClick={(e) => {
              e.preventDefault();
              setRawOpen((prev) => !prev);
            }}
          >
            Raw Payload &amp; SHA-256
          </summary>
          {rawOpen && (
            <>
              {fullSha256 && (
                <div className="draft-raw-sha-row">
                  <span className="draft-raw-label">SHA-256</span>
                  <code className="draft-raw-sha">{fullSha256}</code>
                </div>
              )}
              <pre className="mono-preview">{rawPayloadText}</pre>
            </>
          )}
        </details>
      )}
    </div>
  );
}
