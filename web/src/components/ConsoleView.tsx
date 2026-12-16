import { useState, type KeyboardEvent } from "react";

import type {
  ApprovalResponse,
  MessageResponse,
  ModelProfileSummary,
  ToolEventResponse,
  VisionInspectResponse,
} from "../types";
import { ApprovalCard } from "./ApprovalCard";
import { PolicyBadge } from "./PolicyBadge";
import { VisionInspectPanel } from "./VisionInspectPanel";

interface ConsoleViewProps {
  activeSessionId: string | null;
  messages: MessageResponse[];
  toolEvents: ToolEventResponse[];
  pendingApprovals: ApprovalResponse[];
  models: ModelProfileSummary[];
  selectedProfile: string;
  onSelectProfile: (profile: string) => void;
  sending: boolean;
  diagnosticError: string | null;
  onSendMessage: (content: string) => Promise<void>;
  onResolveApproval: (approvalId: string, decision: "approved" | "denied") => Promise<void>;
  onInspectVision: (path: string, prompt?: string) => Promise<VisionInspectResponse>;
}

export function ConsoleView({
  activeSessionId,
  messages,
  toolEvents,
  pendingApprovals,
  models,
  selectedProfile,
  onSelectProfile,
  sending,
  diagnosticError,
  onSendMessage,
  onResolveApproval,
  onInspectVision,
}: ConsoleViewProps) {
  const [draft, setDraft] = useState("");
  const [visionOpen, setVisionOpen] = useState(false);

  const submitDraft = async () => {
    const trimmed = draft.trim();
    if (!trimmed || sending) {
      return;
    }
    setDraft("");
    await onSendMessage(trimmed);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submitDraft();
    }
  };

  return (
    <main className="console-main">
      {diagnosticError && (
        <div className="diagnostic-banner" role="alert">
          <strong>Local Inference / Daemon Diagnostic:</strong> {diagnosticError}
        </div>
      )}

      <div className="timeline" aria-label="Conversation timeline">
        {!activeSessionId && messages.length === 0 ? (
          <div className="empty-state">
            <h2>Local-First Fedora Operator Console</h2>
            <p>
              Start a session or send a message below. Tier 0 read-only checks auto-run; Tier 1
              local writes and Tier 2 <code>pkexec</code> actions pause for explicit approval.
            </p>
          </div>
        ) : (
          messages.map((msg) => {
            if (msg.role === "tool") {
              return (
                <article key={msg.id} className="msg-card msg-tool">
                  <div className="msg-header">
                    <span className="msg-role">Tool Output</span>
                  </div>
                  <pre className="mono-preview">{msg.content}</pre>
                </article>
              );
            }

            return (
              <article
                key={msg.id}
                className={`msg-card ${msg.role === "user" ? "msg-user" : "msg-assistant"}`}
              >
                <div className="msg-header">
                  <span className="msg-role">
                    {msg.role === "user" ? "Operator" : "Assistant"}
                  </span>
                </div>
                {msg.reasoning_content && (
                  <details className="reasoning-trace">
                    <summary>Reasoning trace</summary>
                    <pre className="mono-preview">{msg.reasoning_content}</pre>
                  </details>
                )}
                {msg.content && <div className="msg-body">{msg.content}</div>}
                {msg.tool_calls_json && msg.role === "assistant" && (
                  <details className="tool-calls-raw">
                    <summary>Requested tool calls</summary>
                    <pre className="mono-preview">{msg.tool_calls_json}</pre>
                  </details>
                )}
              </article>
            );
          })
        )}

        {toolEvents.length > 0 && (
          <section className="tool-events-section" aria-label="Tool executions">
            <div className="section-heading">Policy & Tool Execution Trace</div>
            {toolEvents.map((ev) => (
              <div key={ev.audit_id} className="tool-event-card">
                <div className="tool-event-top">
                  <code className="tool-name">{ev.tool_name}</code>
                  <div className="tool-event-badges">
                    <PolicyBadge tier={ev.policy_tier} decision={ev.decision} />
                    {ev.duration_ms !== null && (
                      <span className="duration-tag">{ev.duration_ms} ms</span>
                    )}
                  </div>
                </div>
                {ev.result_summary && <pre className="mono-preview">{ev.result_summary}</pre>}
                {ev.error_text && (
                  <div className="tool-error-text" role="status">
                    {ev.error_text}
                  </div>
                )}
              </div>
            ))}
          </section>
        )}

        {pendingApprovals.map((approval) => (
          <ApprovalCard
            key={approval.id}
            approval={approval}
            onResolve={onResolveApproval}
          />
        ))}
      </div>

      {visionOpen && (
        <VisionInspectPanel
          onInspectVision={onInspectVision}
          onPrefillComposer={(text) => setDraft(text)}
          onClose={() => setVisionOpen(false)}
        />
      )}

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          void submitDraft();
        }}
      >
        <label className="sr-only" htmlFor="chat-composer-input">
          Message
        </label>
        <textarea
          id="chat-composer-input"
          name="chat_message"
          className="composer-input"
          rows={2}
          placeholder="Ask about systemd, journald, dnf5, disk usage, git, or rootless Podman... (Enter to send, Shift+Enter for newline)"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={sending}
        />
        <div className="composer-bar">
          <div className="composer-left">
            <label className="sr-only" htmlFor="composer-profile-select">
              Active model profile
            </label>
            <select
              id="composer-profile-select"
              name="composer_model_profile"
              className="select-input select-compact"
              value={selectedProfile}
              onChange={(e) => onSelectProfile(e.target.value)}
              disabled={sending}
            >
              {models.length === 0 ? (
                <option value={selectedProfile}>{selectedProfile}</option>
              ) : (
                models.map((m) => (
                  <option key={m.name} value={m.name}>
                    {m.name}
                  </option>
                ))
              )}
            </select>
            <button
              type="button"
              className={visionOpen ? "btn-ghost btn-xs active-toggle" : "btn-ghost btn-xs"}
              aria-expanded={visionOpen}
              onClick={() => setVisionOpen((prev) => !prev)}
            >
              Inspect Image
            </button>
            {sending && <span className="streaming-note">Running local turn...</span>}
          </div>
          <button type="submit" className="btn-primary" disabled={sending || !draft.trim()}>
            {sending ? "Running..." : "Send"}
          </button>
        </div>
      </form>
    </main>
  );
}
