import { useCallback, useEffect, useState, type FormEvent } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  ActionGuardrails,
  BrowserDoctorResponse,
  BrowserPolicyResponse,
  BrowserProfileMode,
  BrowserStatusResponse,
  WebLlmStatusResponse,
} from "../types";
import { WebLlmSection } from "./WebLlmSection";

interface BrowserViewProps {
  client: DaemonApiClient;
  webLlmStatus?: WebLlmStatusResponse | null;
  onWebLlmChanged?: (next: WebLlmStatusResponse) => void;
}

export function BrowserView({
  client,
  webLlmStatus: externalWebLlmStatus,
  onWebLlmChanged,
}: BrowserViewProps) {
  const [status, setStatus] = useState<BrowserStatusResponse | null>(null);
  const [policy, setPolicy] = useState<BrowserPolicyResponse | null>(null);
  const [localWebLlmStatus, setLocalWebLlmStatus] = useState<WebLlmStatusResponse | null>(
    externalWebLlmStatus ?? null,
  );
  const [loading, setLoading] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [doctorResult, setDoctorResult] = useState<BrowserDoctorResponse | null>(null);

  const [allowlistDraft, setAllowlistDraft] = useState("");
  const [blocklistDraft, setBlocklistDraft] = useState("");
  const [stepCheckpointDraft, setStepCheckpointDraft] = useState("25");
  const [loopBreakerDraft, setLoopBreakerDraft] = useState("4");
  const [idleCloseDraft, setIdleCloseDraft] = useState("300");

  useEffect(() => {
    if (externalWebLlmStatus !== undefined) {
      setLocalWebLlmStatus(externalWebLlmStatus);
    }
  }, [externalWebLlmStatus]);

  const syncDraftsFromStatus = useCallback((next: BrowserStatusResponse) => {
    setStepCheckpointDraft(String(next.step_checkpoint));
    setLoopBreakerDraft(String(next.max_identical_failures));
    setIdleCloseDraft(String(next.idle_close_seconds));
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [browserStatusRes, browserPolicyRes, webLlmRes] = await Promise.all([
        client.getBrowserStatus(),
        client.getBrowserPolicy(),
        client.getWebLlmStatus().catch(() => null),
      ]);
      setStatus(browserStatusRes);
      syncDraftsFromStatus(browserStatusRes);
      setPolicy(browserPolicyRes);
      if (webLlmRes !== null) {
        setLocalWebLlmStatus(webLlmRes);
        onWebLlmChanged?.(webLlmRes);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client, onWebLlmChanged, syncDraftsFromStatus]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const runAction = async (actionKey: string, fn: () => Promise<void>) => {
    setBusyAction(actionKey);
    setNotice(null);
    setErrorMsg(null);
    try {
      await fn();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  };

  const handleToggleHeadless = (headless: boolean) =>
    runAction("headless", async () => {
      const next = await client.updateBrowserSettings({ headless });
      setStatus(next);
      syncDraftsFromStatus(next);
      setNotice(headless ? "Switched browser to headless mode." : "Switched browser to visible mode.");
    });

  const handleProfileModeChange = (profile_mode: BrowserProfileMode) =>
    runAction("profile_mode", async () => {
      const next = await client.updateBrowserSettings({ profile_mode });
      setStatus(next);
      syncDraftsFromStatus(next);
      setNotice(
        profile_mode === "attach"
          ? "Profile mode set to Attach to My Chrome (--auto-connect)."
          : "Profile mode set to Isolated Agent Profile.",
      );
    });

  const handleRunDoctor = () =>
    runAction("doctor", async () => {
      const res = await client.runBrowserDoctor({ run_live_check: true });
      setDoctorResult(res);
      setStatus(res.status);
      syncDraftsFromStatus(res.status);
      if (res.ok) {
        setNotice("Browser Doctor passed all checks with 0 stray PIDs.");
      } else {
        setErrorMsg("Browser Doctor reported one or more failing checks.");
      }
    });

  const handleCloseBrowser = () =>
    runAction("close_browser", async () => {
      const res = await client.closeBrowser();
      setStatus(res.status);
      syncDraftsFromStatus(res.status);
      setNotice(res.closed ? "Closed active browser session." : "Browser session was already closed.");
    });

  const handleAddAllowlist = async (event: FormEvent) => {
    event.preventDefault();
    const domain = allowlistDraft.trim();
    if (!domain) {
      return;
    }
    await runAction("add_allowlist", async () => {
      const nextPolicy = await client.addBrowserAllowlist(domain);
      setPolicy(nextPolicy);
      setAllowlistDraft("");
      setNotice(`Added ${domain} to browser allowlist.`);
    });
  };

  const handleRemoveAllowlist = (domain: string) =>
    runAction(`remove_allowlist:${domain}`, async () => {
      const nextPolicy = await client.removeBrowserAllowlist(domain);
      setPolicy(nextPolicy);
      setNotice(`Removed ${domain} from browser allowlist.`);
    });

  const handleAddBlocklist = async (event: FormEvent) => {
    event.preventDefault();
    const domain = blocklistDraft.trim();
    if (!domain) {
      return;
    }
    await runAction("add_blocklist", async () => {
      const nextPolicy = await client.addBrowserBlocklist(domain);
      setPolicy(nextPolicy);
      setBlocklistDraft("");
      setNotice(`Added ${domain} to browser blocklist.`);
    });
  };

  const handleRemoveBlocklist = (domain: string) =>
    runAction(`remove_blocklist:${domain}`, async () => {
      const nextPolicy = await client.removeBrowserBlocklist(domain);
      setPolicy(nextPolicy);
      setNotice(`Removed ${domain} from browser blocklist.`);
    });

  const handleAllowFromHistory = (domain: string) =>
    runAction(`history_allow:${domain}`, async () => {
      const nextPolicy = await client.addBrowserAllowlist(domain);
      setPolicy(nextPolicy);
      setNotice(`Allowed ${domain}.`);
    });

  const handleBlockFromHistory = (domain: string) =>
    runAction(`history_block:${domain}`, async () => {
      const nextPolicy = await client.addBrowserBlocklist(domain);
      setPolicy(nextPolicy);
      setNotice(`Blocked ${domain}.`);
    });

  const handleRemoveHistoryEntry = (domain: string) =>
    runAction(`history_delete:${domain}`, async () => {
      await client.deleteBrowserHistoryEntry(domain);
      const nextPolicy = await client.getBrowserPolicy();
      setPolicy(nextPolicy);
      setNotice(`Removed ${domain} from visit history.`);
    });

  const handleClearHistory = () =>
    runAction("history_clear", async () => {
      const res = await client.clearBrowserHistory();
      const nextPolicy = await client.getBrowserPolicy();
      setPolicy(nextPolicy);
      setNotice(`Cleared ${res.deleted_count ?? 0} domain history entry(s).`);
    });

  const handleSaveLoopSettings = async (event: FormEvent) => {
    event.preventDefault();
    const stepCheckpoint = Number.parseInt(stepCheckpointDraft, 10);
    const maxIdenticalFailures = Number.parseInt(loopBreakerDraft, 10);
    const idleCloseSeconds = Number.parseInt(idleCloseDraft, 10);

    if (!Number.isFinite(stepCheckpoint) || stepCheckpoint < 1 || stepCheckpoint > 500) {
      setErrorMsg("Step Checkpoint must be between 1 and 500.");
      return;
    }
    if (
      !Number.isFinite(maxIdenticalFailures) ||
      maxIdenticalFailures < 1 ||
      maxIdenticalFailures > 50
    ) {
      setErrorMsg("Loop Breaker Limit must be between 1 and 50.");
      return;
    }
    if (!Number.isFinite(idleCloseSeconds) || idleCloseSeconds < 0 || idleCloseSeconds > 86400) {
      setErrorMsg("Idle Auto-Close (s) must be between 0 and 86400.");
      return;
    }

    await runAction("save_loop", async () => {
      const next = await client.updateBrowserSettings({
        step_checkpoint: stepCheckpoint,
        max_identical_failures: maxIdenticalFailures,
        idle_close_seconds: idleCloseSeconds,
      });
      setStatus(next);
      syncDraftsFromStatus(next);
      setNotice("Saved agent loop & idle settings.");
    });
  };

  const handleToggleGuardrail = (key: keyof ActionGuardrails, value: boolean) =>
    runAction(`guardrail:${key}`, async () => {
      const next = await client.updateBrowserSettings({
        action_guardrails: { [key]: value },
      });
      setStatus(next);
      setPolicy((prev) =>
        prev ? { ...prev, action_guardrails: next.action_guardrails } : prev,
      );
      setNotice("Updated action guardrail setting.");
    });

  const isBusy = Boolean(busyAction);
  const allowlist = policy?.allowlist ?? [];
  const blocklist = policy?.blocklist ?? [];
  const history = policy?.history ?? [];
  const guardrails = status?.action_guardrails ?? policy?.action_guardrails;
  const strayCount = doctorResult?.live_snapshot_check.stray_pids?.length ?? 0;

  return (
    <main className="page-view">
      <div className="page-header">
        <div>
          <h1 className="page-title">Browser Agent &amp; Domains</h1>
          <p className="page-subtitle">
            Manage the local <code>agent-browser</code> engine, Chrome session mode, domain
            allow/block policies, loop &amp; action guardrails, and Web-LLM browser fallback.
          </p>
        </div>
        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadAll()}
            disabled={loading || isBusy}
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        </div>
      </div>

      {notice && (
        <div className="status-banner status-ok" role="status">
          {notice}
        </div>
      )}
      {errorMsg && (
        <div className="status-banner status-err" role="alert">
          {errorMsg}
        </div>
      )}

      {/* Card 1: Engine & Session Control */}
      <section className="panel-card browser-card" aria-label="Engine and Session Control">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Engine &amp; Session Control</h2>
            <p className="page-subtitle">
              Controls the dedicated Chrome session used by <code>/browser</code>,{" "}
              <code>@browser</code>, and autonomous browser subagent runs.
            </p>
          </div>
          <div className="page-header-actions">
            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={isBusy || !status}
              onClick={() => void handleRunDoctor()}
            >
              {busyAction === "doctor" ? "Running Browser Doctor..." : "Run Browser Doctor"}
            </button>
            {status?.browser_open && (
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={isBusy}
                onClick={() => void handleCloseBrowser()}
              >
                {busyAction === "close_browser" ? "Closing Chrome..." : "Close Chrome"}
              </button>
            )}
          </div>
        </div>

        {!status ? (
          <p className="muted-note">
            {loading ? "Loading browser engine status..." : "Browser status unavailable."}
          </p>
        ) : (
          <>
            <div className="overview-strip" aria-label="Browser engine readiness">
              <span
                className={status.binary_available ? "pill pill-ok" : "pill pill-err"}
                title={status.binary_path ?? "agent-browser binary not found"}
              >
                {status.binary_available ? "agent-browser Ready" : "agent-browser Missing"}
              </span>
              {doctorResult?.binary_check.version && (
                <code className="tool-name">{doctorResult.binary_check.version}</code>
              )}
              <span
                className={status.chrome_installed ? "pill pill-ok" : "pill pill-err"}
                title={status.chrome_path ?? "Google Chrome executable not found"}
              >
                {status.chrome_installed ? "System Chrome Ready" : "System Chrome Missing"}
              </span>
              {status.chrome_path && (
                <code className="tool-name web-llm-path-code">{status.chrome_path}</code>
              )}
              <span className={status.browser_open ? "pill pill-mcp" : "pill pill-neutral"}>
                {status.browser_open ? "Browser Open" : "Browser Closed"}
              </span>
              <span className="pill pill-neutral">
                Active Tabs: {status.active_tabs.length}
              </span>
            </div>

            {status.error && (
              <div className="status-banner status-err" role="alert">
                {status.error}
              </div>
            )}

            <div className="cloud-provider-settings-bar">
              <label className="cloud-inline-toggle" htmlFor="browser-headless-toggle">
                <input
                  id="browser-headless-toggle"
                  name="browser_headless"
                  type="checkbox"
                  checked={status.headless}
                  disabled={isBusy}
                  onChange={(e) => void handleToggleHeadless(e.target.checked)}
                />
                <span>
                  Headless Mode{" "}
                  <span className="muted-note">
                    ({status.headless ? "Hidden" : "Visible Chrome window"})
                  </span>
                </span>
              </label>

              <div className="cloud-limit-group">
                <label className="field-label" htmlFor="browser-profile-mode">
                  Profile Mode
                </label>
                <select
                  id="browser-profile-mode"
                  name="browser_profile_mode"
                  className="select-input select-compact"
                  value={status.profile_mode}
                  disabled={isBusy}
                  onChange={(e) =>
                    void handleProfileModeChange(e.target.value as BrowserProfileMode)
                  }
                >
                  <option value="isolated">Isolated Agent Profile</option>
                  <option value="attach">Attach to My Chrome (--auto-connect)</option>
                </select>
              </div>
            </div>

            {status.profile_mode === "attach" && (
              <div className="web-llm-setup-banner" role="note">
                <span>
                  <strong>Attach Mode:</strong> Enable remote debugging in your running Chrome at{" "}
                  <code>chrome://inspect/#remote-debugging</code> so <code>--auto-connect</code> can
                  attach to your logged-in tabs.
                </span>
              </div>
            )}

            {doctorResult && (
              <div
                className="ops-backup-card browser-doctor-card"
                role="region"
                aria-label="Browser Doctor Results"
              >
                <div className="ops-backup-top">
                  <div className="web-llm-site-title-line">
                    <strong>Browser Doctor</strong>
                    <span className={doctorResult.ok ? "pill pill-ok" : "pill pill-err"}>
                      {doctorResult.ok ? "All Checks Passed" : "Issues Detected"}
                    </span>
                    <span className={strayCount === 0 ? "pill pill-ok" : "pill pill-err"}>
                      {strayCount === 0
                        ? "0 stray PIDs"
                        : `${strayCount} stray PID(s)`}
                    </span>
                  </div>
                </div>

                <div className="browser-doctor-grid">
                  <div className="browser-doctor-check">
                    <div className="browser-doctor-check-head">
                      <strong>Binary</strong>
                      <span
                        className={doctorResult.binary_check.ok ? "pill pill-ok" : "pill pill-err"}
                      >
                        {doctorResult.binary_check.ok ? "Pass" : "Fail"}
                      </span>
                    </div>
                    {doctorResult.binary_check.version && (
                      <code className="tool-name">{doctorResult.binary_check.version}</code>
                    )}
                    {doctorResult.binary_check.error && (
                      <span className="tool-error-text">{doctorResult.binary_check.error}</span>
                    )}
                  </div>

                  <div className="browser-doctor-check">
                    <div className="browser-doctor-check-head">
                      <strong>System Chrome</strong>
                      <span
                        className={doctorResult.chrome_check.ok ? "pill pill-ok" : "pill pill-err"}
                      >
                        {doctorResult.chrome_check.ok ? "Pass" : "Fail"}
                      </span>
                    </div>
                    {doctorResult.chrome_check.version && (
                      <code className="tool-name">{doctorResult.chrome_check.version}</code>
                    )}
                    {doctorResult.chrome_check.error && (
                      <span className="tool-error-text">{doctorResult.chrome_check.error}</span>
                    )}
                  </div>

                  <div className="browser-doctor-check">
                    <div className="browser-doctor-check-head">
                      <strong>Live Snapshot</strong>
                      <span
                        className={
                          doctorResult.live_snapshot_check.ok ? "pill pill-ok" : "pill pill-err"
                        }
                      >
                        {doctorResult.live_snapshot_check.ok ? "Pass" : "Fail"}
                      </span>
                    </div>
                    <span className="muted-note">
                      Refs: {doctorResult.live_snapshot_check.refs_count ?? 0} · Closed:{" "}
                      {doctorResult.live_snapshot_check.closed ? "yes" : "no"} · Stray PIDs:{" "}
                      {strayCount}
                    </span>
                    {doctorResult.live_snapshot_check.error && (
                      <span className="tool-error-text">
                        {doctorResult.live_snapshot_check.error}
                      </span>
                    )}
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </section>

      {/* Card 2: Domain Allowlist, Blocklist & Visit History */}
      <section
        className="panel-card browser-card"
        aria-label="Domain Allowlist, Blocklist and Visit History"
      >
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Domain Allowlist, Blocklist &amp; Visit History</h2>
            <p className="page-subtitle">
              Pre-approved domains execute immediately; unknown domains prompt with Allow Once,
              Always Allow, or Block Domain.
            </p>
          </div>
        </div>

        <div className="browser-policy-columns">
          <div className="browser-policy-box" role="region" aria-label="Domain Allowlist">
            <h3 className="browser-subhead">Allowlist ({allowlist.length})</h3>
            <form className="browser-domain-form" onSubmit={(e) => void handleAddAllowlist(e)}>
              <label className="sr-only" htmlFor="browser-allowlist-input">
                Add domain to allowlist
              </label>
              <input
                id="browser-allowlist-input"
                name="browser_allowlist_domain"
                type="text"
                className="text-input text-input-compact"
                placeholder="e.g. docs.python.org"
                value={allowlistDraft}
                disabled={isBusy}
                onChange={(e) => setAllowlistDraft(e.target.value)}
              />
              <button
                type="submit"
                className="btn-primary btn-xs"
                disabled={isBusy || !allowlistDraft.trim()}
              >
                Add
              </button>
            </form>
            {allowlist.length === 0 ? (
              <p className="muted-note">No allowlisted domains.</p>
            ) : (
              <div className="browser-domain-chips">
                {allowlist.map((domain) => (
                  <span key={domain} className="browser-domain-chip">
                    <code className="tool-name">{domain}</code>
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Remove ${domain} from allowlist`}
                      disabled={isBusy}
                      onClick={() => void handleRemoveAllowlist(domain)}
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="browser-policy-box" role="region" aria-label="Domain Blocklist">
            <h3 className="browser-subhead">Blocklist ({blocklist.length})</h3>
            <form className="browser-domain-form" onSubmit={(e) => void handleAddBlocklist(e)}>
              <label className="sr-only" htmlFor="browser-blocklist-input">
                Add domain to blocklist
              </label>
              <input
                id="browser-blocklist-input"
                name="browser_blocklist_domain"
                type="text"
                className="text-input text-input-compact"
                placeholder="e.g. untrusted.example"
                value={blocklistDraft}
                disabled={isBusy}
                onChange={(e) => setBlocklistDraft(e.target.value)}
              />
              <button
                type="submit"
                className="btn-primary btn-xs"
                disabled={isBusy || !blocklistDraft.trim()}
              >
                Add
              </button>
            </form>
            {blocklist.length === 0 ? (
              <p className="muted-note">No blocklisted domains.</p>
            ) : (
              <div className="browser-domain-chips">
                {blocklist.map((domain) => (
                  <span key={domain} className="browser-domain-chip is-blocked">
                    <code className="tool-name">{domain}</code>
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Remove ${domain} from blocklist`}
                      disabled={isBusy}
                      onClick={() => void handleRemoveBlocklist(domain)}
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="browser-history-box" role="region" aria-label="Visited Domain History">
          <div className="panel-header-row">
            <h3 className="browser-subhead">Visited Domain History ({history.length})</h3>
            {history.length > 0 && (
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={isBusy}
                onClick={() => void handleClearHistory()}
              >
                Clear History
              </button>
            )}
          </div>

          {history.length === 0 ? (
            <p className="muted-note">No visited domains recorded yet.</p>
          ) : (
            <div className="browser-history-list">
              {history.map((item) => (
                <div key={item.domain} className="browser-history-row">
                  <div className="browser-history-info">
                    <div className="web-llm-site-title-line">
                      <code className="tool-name">{item.domain}</code>
                      <span className="pill pill-neutral">{item.visit_count} visit(s)</span>
                      <span className="pill pill-neutral">{item.last_decision}</span>
                    </div>
                    <span className="muted-note">
                      Last visited: {item.last_visited_at} · {item.last_url}
                    </span>
                  </div>
                  <div className="browser-history-actions">
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Allow ${item.domain}`}
                      disabled={isBusy}
                      onClick={() => void handleAllowFromHistory(item.domain)}
                    >
                      Allow
                    </button>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Block ${item.domain}`}
                      disabled={isBusy}
                      onClick={() => void handleBlockFromHistory(item.domain)}
                    >
                      Block
                    </button>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Remove ${item.domain} from history`}
                      disabled={isBusy}
                      onClick={() => void handleRemoveHistoryEntry(item.domain)}
                    >
                      Remove
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* Card 3: Agent Loop & Action Guardrails */}
      <section className="panel-card browser-card" aria-label="Agent Loop and Action Guardrails">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Agent Loop &amp; Action Guardrails</h2>
            <p className="page-subtitle">
              Configure step checkpoints, repeated-failure loop breakers, idle browser auto-close,
              and confirmations for sensitive actions even on allowlisted domains.
            </p>
          </div>
        </div>

        <form className="browser-loop-form" onSubmit={(e) => void handleSaveLoopSettings(e)}>
          <div className="form-grid-3">
            <div className="form-field">
              <label className="field-label" htmlFor="browser-step-checkpoint">
                Step Checkpoint
              </label>
              <input
                id="browser-step-checkpoint"
                name="browser_step_checkpoint"
                type="number"
                min={1}
                max={500}
                className="text-input"
                value={stepCheckpointDraft}
                disabled={isBusy || !status}
                onChange={(e) => setStepCheckpointDraft(e.target.value)}
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="browser-loop-breaker-limit">
                Loop Breaker Limit
              </label>
              <input
                id="browser-loop-breaker-limit"
                name="browser_max_identical_failures"
                type="number"
                min={1}
                max={50}
                className="text-input"
                value={loopBreakerDraft}
                disabled={isBusy || !status}
                onChange={(e) => setLoopBreakerDraft(e.target.value)}
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="browser-idle-close-seconds">
                Idle Auto-Close (s)
              </label>
              <input
                id="browser-idle-close-seconds"
                name="browser_idle_close_seconds"
                type="number"
                min={0}
                max={86400}
                className="text-input"
                value={idleCloseDraft}
                disabled={isBusy || !status}
                onChange={(e) => setIdleCloseDraft(e.target.value)}
              />
            </div>
          </div>

          <div className="form-actions">
            <button type="submit" className="btn-primary btn-xs" disabled={isBusy || !status}>
              {busyAction === "save_loop" ? "Saving..." : "Save Loop Settings"}
            </button>
          </div>
        </form>

        {guardrails && (
          <div className="browser-guardrails-row" role="group" aria-label="Action guardrails">
            <label className="cloud-inline-toggle" htmlFor="browser-guardrail-uploads">
              <input
                id="browser-guardrail-uploads"
                name="browser_confirm_uploads"
                type="checkbox"
                checked={guardrails.confirm_uploads}
                disabled={isBusy}
                onChange={(e) => void handleToggleGuardrail("confirm_uploads", e.target.checked)}
              />
              <span>Confirm File Uploads</span>
            </label>

            <label className="cloud-inline-toggle" htmlFor="browser-guardrail-downloads">
              <input
                id="browser-guardrail-downloads"
                name="browser_confirm_downloads"
                type="checkbox"
                checked={guardrails.confirm_downloads}
                disabled={isBusy}
                onChange={(e) => void handleToggleGuardrail("confirm_downloads", e.target.checked)}
              />
              <span>Confirm Downloads / PDFs</span>
            </label>

            <label className="cloud-inline-toggle" htmlFor="browser-guardrail-auth-checkout">
              <input
                id="browser-guardrail-auth-checkout"
                name="browser_confirm_auth_checkout"
                type="checkbox"
                checked={guardrails.confirm_auth_or_checkout_submits}
                disabled={isBusy}
                onChange={(e) =>
                  void handleToggleGuardrail("confirm_auth_or_checkout_submits", e.target.checked)
                }
              />
              <span>Confirm Login / Checkout Submits</span>
            </label>
          </div>
        )}
      </section>

      {/* Card 4: Web-LLM Browser Fallback (Moved from APIs) */}
      <WebLlmSection
        client={client}
        status={localWebLlmStatus}
        loading={loading}
        onStatusChange={(next) => {
          setLocalWebLlmStatus(next);
          onWebLlmChanged?.(next);
        }}
      />
    </main>
  );
}
