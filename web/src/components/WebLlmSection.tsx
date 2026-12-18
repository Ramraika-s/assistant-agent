import { useState } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  WebLlmDiagnosticCheckStatus,
  WebLlmDiagnosticsResponse,
  WebLlmProviderStatus,
  WebLlmSiteHealthStatus,
  WebLlmSiteId,
  WebLlmStatusResponse,
} from "../types";

const SITE_ORDER: WebLlmSiteId[] = ["gemini", "chatgpt"];

const IDLE_CLOSE_PRESETS: Array<{ seconds: number; label: string }> = [
  { seconds: 60, label: "1 min (60s)" },
  { seconds: 180, label: "3 min (180s)" },
  { seconds: 300, label: "5 min (300s)" },
  { seconds: 600, label: "10 min (600s)" },
  { seconds: 900, label: "15 min (900s)" },
  { seconds: 1800, label: "30 min (1800s)" },
];

export function getNeedsHumanLoginProviders(
  status: WebLlmStatusResponse | null | undefined,
): WebLlmProviderStatus[] {
  if (!status || !status.providers) {
    return [];
  }
  const out: WebLlmProviderStatus[] = [];
  for (const site of SITE_ORDER) {
    const prov = status.providers[site];
    if (prov && prov.enabled && prov.status === "needs_human_login") {
      out.push(prov);
    }
  }
  for (const [key, prov] of Object.entries(status.providers)) {
    if (!SITE_ORDER.includes(key as WebLlmSiteId) && prov && prov.enabled && prov.status === "needs_human_login") {
      out.push(prov);
    }
  }
  return out;
}

function healthPillMeta(health: WebLlmSiteHealthStatus): { label: string; className: string } {
  switch (health) {
    case "healthy":
      return { label: "Healthy", className: "pill pill-ok" };
    case "needs_human_login":
      return { label: "Needs Human Login", className: "pill pill-amber" };
    case "cooling_down":
      return { label: "Cooling Down", className: "pill pill-amber" };
    case "disabled":
    default:
      return { label: "Disabled", className: "pill pill-neutral" };
  }
}

function diagnosticStatusMeta(status: WebLlmDiagnosticCheckStatus): {
  label: string;
  className: string;
} {
  switch (status) {
    case "pass":
      return { label: "Pass", className: "pill pill-ok" };
    case "failover_pass":
      return { label: "Failover", className: "pill pill-amber" };
    case "fail":
      return { label: "Fail", className: "pill pill-err" };
    case "skipped":
    default:
      return { label: "Skipped", className: "pill pill-neutral" };
  }
}

function formatDurationMs(durationMs: number): string {
  if (durationMs >= 1000) {
    return `${(durationMs / 1000).toFixed(1)}s`;
  }
  return `${durationMs} ms`;
}

interface WebLlmLoginAlertBannerProps {
  status: WebLlmStatusResponse;
  compact?: boolean;
  busyAction?: string | null;
  onFocus: () => Promise<void> | void;
  onResume: (site: WebLlmSiteId) => Promise<void> | void;
  onOpenApis?: () => void;
}

export function WebLlmLoginAlertBanner({
  status,
  compact = false,
  busyAction = null,
  onFocus,
  onResume,
  onOpenApis,
}: WebLlmLoginAlertBannerProps) {
  const blockedProviders = getNeedsHumanLoginProviders(status);
  if (blockedProviders.length === 0) {
    return null;
  }

  const siteNames = blockedProviders.map((p) => p.label).join(" & ");
  const isBusy = Boolean(busyAction);

  return (
    <div
      className={compact ? "web-llm-alert-banner is-compact" : "web-llm-alert-banner"}
      role="alert"
    >
      <div className="web-llm-alert-text">
        <strong>Action Needed: Solve CAPTCHA / Sign in</strong>
        <span>
          {" "}
          ({siteNames}) — complete login or verification in the Chrome window, then click Resume.
        </span>
      </div>
      <div className="web-llm-alert-actions">
        <button
          type="button"
          className="btn-ghost btn-xs"
          disabled={isBusy}
          onClick={() => void onFocus()}
        >
          {busyAction === "focus" ? "Focusing..." : "Bring Window to Front"}
        </button>
        {blockedProviders.map((prov) => (
          <button
            key={prov.id}
            type="button"
            className="btn-primary btn-xs"
            disabled={isBusy}
            onClick={() => void onResume(prov.id)}
          >
            {busyAction === `resume:${prov.id}`
              ? "Resuming..."
              : blockedProviders.length === 1
                ? "Resume / Mark Ready"
                : `Resume / Mark Ready (${prov.label})`}
          </button>
        ))}
        {onOpenApis && (
          <button type="button" className="btn-ghost btn-xs" onClick={onOpenApis}>
            APIs
          </button>
        )}
      </div>
    </div>
  );
}

interface WebLlmSectionProps {
  client: DaemonApiClient;
  status: WebLlmStatusResponse | null;
  loading?: boolean;
  onStatusChange: (next: WebLlmStatusResponse) => void;
}

export function WebLlmSection({
  client,
  status,
  loading = false,
  onStatusChange,
}: WebLlmSectionProps) {
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [diagResult, setDiagResult] = useState<WebLlmDiagnosticsResponse | null>(null);

  const runAction = async (
    actionKey: string,
    fn: () => Promise<void>,
  ) => {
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

  const handleToggleEnabled = (enabled: boolean) =>
    runAction("toggle_enabled", async () => {
      const next = await client.updateWebLlmSettings({ enabled });
      onStatusChange(next);
      setNotice(enabled ? "Web-LLM Browser Fallback enabled." : "Web-LLM Browser Fallback disabled.");
    });

  const handleDefaultProviderChange = (default_provider: WebLlmSiteId) =>
    runAction("default_provider", async () => {
      const next = await client.updateWebLlmSettings({ default_provider });
      onStatusChange(next);
      setNotice(
        `Default Web-LLM provider set to ${default_provider === "gemini" ? "Google Gemini" : "ChatGPT"}.`,
      );
    });

  const handleToggleRedactPii = (redact_pii: boolean) =>
    runAction("redact_pii", async () => {
      const next = await client.updateWebLlmSettings({ redact_pii });
      onStatusChange(next);
      setNotice(redact_pii ? "Web-LLM PII redaction enabled." : "Web-LLM PII redaction disabled.");
    });

  const handleIdleCloseChange = (idle_close_seconds: number) =>
    runAction("idle_close", async () => {
      const next = await client.updateWebLlmSettings({ idle_close_seconds });
      onStatusChange(next);
      setNotice(`Web-LLM idle auto-close updated to ${idle_close_seconds}s.`);
    });

  const handleToggleSiteEnabled = (site: WebLlmSiteId, enabled: boolean) =>
    runAction(`site:${site}`, async () => {
      const next = await client.updateWebLlmSettings({
        providers: { [site]: { enabled } },
      });
      onStatusChange(next);
      const label = next.providers[site]?.label ?? site;
      setNotice(`${label} ${enabled ? "enabled" : "disabled"} for Web-LLM.`);
    });

  const handleInstallChrome = () =>
    runAction("install_chrome", async () => {
      const res = await client.installWebLlmChrome();
      onStatusChange(res.status);
      setNotice(res.message || "Google Chrome installed.");
    });

  const handleOpenInit = () =>
    runAction("open_init", async () => {
      const res = await client.openWebLlmChromeInit();
      onStatusChange(res.status);
      setNotice(res.message || "Opened visible Chrome setup window.");
    });

  const handleCompleteInit = () =>
    runAction("complete_init", async () => {
      const res = await client.completeWebLlmChromeInit();
      onStatusChange(res.status);
      setNotice(res.message || "Chrome setup marked complete.");
    });

  const handleFocusWindow = () =>
    runAction("focus", async () => {
      const res = await client.focusWebLlmBrowser();
      onStatusChange(res.status);
      setNotice(
        res.focused
          ? "Brought Web-LLM Chrome window to front."
          : "No open Web-LLM Chrome window to focus.",
      );
    });

  const handleResumeProvider = (site: WebLlmSiteId) =>
    runAction(`resume:${site}`, async () => {
      const res = await client.resumeWebLlmProvider(site);
      onStatusChange(res.status);
      setNotice(`${res.provider.label} marked ready.`);
    });

  const handleCloseBrowser = () =>
    runAction("close_browser", async () => {
      const res = await client.closeWebLlmBrowser();
      onStatusChange(res.status);
      setNotice(
        res.closed
          ? "Closed Web-LLM Chrome window."
          : "Web-LLM Chrome window was already closed.",
      );
    });

  const handleRunDiagnostics = () =>
    runAction("diagnostics", async () => {
      const res = await client.runWebLlmDiagnostics();
      onStatusChange(res.status);
      setDiagResult(res);
      const passedCount = res.passed + res.failover_passed;
      if (res.error) {
        setErrorMsg(res.error);
      } else if (res.ok) {
        setNotice(
          `Live Chrome diagnostics finished: ${passedCount}/${res.checks.length} passed.`,
        );
      } else {
        setErrorMsg(
          `Live Chrome diagnostics completed with ${res.failed} failed check(s).`,
        );
      }
    });

  const canRunDiagnostics = Boolean(
    status &&
      status.enabled &&
      status.chrome_installed &&
      status.chrome_initialized &&
      !status.needs_chrome_init,
  );

  const idlePresets = status
    ? IDLE_CLOSE_PRESETS.some((p) => p.seconds === status.idle_close_seconds)
      ? IDLE_CLOSE_PRESETS
      : [
          ...IDLE_CLOSE_PRESETS,
          { seconds: status.idle_close_seconds, label: `${status.idle_close_seconds}s` },
        ].sort((a, b) => a.seconds - b.seconds)
    : IDLE_CLOSE_PRESETS;

  const isBusy = Boolean(busyAction);

  return (
    <section className="panel-card web-llm-section" aria-label="Web-LLM Browser Fallback (Tier 3)">
      <div className="panel-header-row">
        <div>
          <h2 className="panel-title">Web-LLM Browser Fallback (Tier 3)</h2>
          <p className="page-subtitle">
            Runs in a visible Google Chrome window (auto-closes tabs after each answer and closes
            Chrome after idle timeout) with mandatory secret DLP + PII redaction. Activates as an
            automatic fallback when cloud APIs are exhausted, or prioritized via{" "}
            <code>@web_llm</code>.
          </p>
        </div>

        {status && (
          <label className="cloud-inline-toggle" htmlFor="web-llm-enabled">
            <input
              id="web-llm-enabled"
              name="web_llm_enabled"
              type="checkbox"
              checked={status.enabled}
              disabled={isBusy}
              onChange={(e) => void handleToggleEnabled(e.target.checked)}
            />
            <span>Enabled</span>
          </label>
        )}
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

      {!status ? (
        <p className="muted-note">
          {loading
            ? "Loading Web-LLM browser fallback status..."
            : "Web-LLM status unavailable."}
        </p>
      ) : (
        <>
          <div className="overview-strip" aria-label="Web-LLM runtime status">
            <span
              className={status.chrome_installed ? "pill pill-ok" : "pill pill-err"}
              title={status.chrome_path ?? "Google Chrome executable not found"}
            >
              {status.chrome_installed ? "Chrome Detected" : "Chrome Missing"}
            </span>
            {status.chrome_path && (
              <code className="tool-name web-llm-path-code" title={status.chrome_path}>
                {status.chrome_path}
              </code>
            )}
            <span
              className={
                status.chrome_initialized && !status.needs_chrome_init
                  ? "pill pill-ok"
                  : "pill pill-amber"
              }
            >
              {status.chrome_initialized && !status.needs_chrome_init
                ? "Initialized"
                : "Setup Needed"}
            </span>
            <span className={status.browser_open ? "pill pill-mcp" : "pill pill-neutral"}>
              {status.browser_open ? "Browser Open" : "Closed"}
            </span>
            <span className="pill pill-neutral">
              Active Tabs: {status.active_tabs} / {status.max_concurrent_tabs}
            </span>
          </div>

          <WebLlmLoginAlertBanner
            status={status}
            busyAction={busyAction}
            onFocus={handleFocusWindow}
            onResume={handleResumeProvider}
          />

          {!status.chrome_installed && (
            <div className="web-llm-setup-banner" role="region" aria-label="Chrome installation">
              <div className="web-llm-setup-text">
                <strong>Google Chrome is not installed or detected.</strong>{" "}
                <span className="muted-note">
                  Install a userspace Google Chrome binary under <code>bin/chrome/</code> for
                  Web-LLM browser fallback.
                </span>
              </div>
              <button
                type="button"
                className="btn-primary btn-xs"
                disabled={isBusy}
                onClick={() => void handleInstallChrome()}
              >
                {busyAction === "install_chrome"
                  ? "Installing Chrome..."
                  : "Install Google Chrome"}
              </button>
            </div>
          )}

          {status.chrome_installed && (!status.chrome_initialized || status.needs_chrome_init) && (
            <div
              className="web-llm-setup-banner"
              role="region"
              aria-label="Chrome first-run setup"
            >
              <div className="web-llm-setup-text">
                <strong>First-run Chrome setup required:</strong>{" "}
                <span>
                  Open the isolated Chrome window, accept Chrome&apos;s first-run privacy prompt
                  (and optionally sign in to Google Gemini / ChatGPT), then click{" "}
                  <strong>Done</strong>.
                </span>
              </div>
              <div className="web-llm-setup-actions">
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  disabled={isBusy}
                  onClick={() => void handleOpenInit()}
                >
                  {busyAction === "open_init"
                    ? "Opening..."
                    : "Open Chrome Setup / Sign In"}
                </button>
                <button
                  type="button"
                  className="btn-primary btn-xs"
                  disabled={isBusy}
                  onClick={() => void handleCompleteInit()}
                >
                  {busyAction === "complete_init" ? "Completing..." : "Done"}
                </button>
              </div>
            </div>
          )}

          <div className="cloud-provider-settings-bar" aria-label="Web-LLM global settings">
            <div className="cloud-limit-group">
              <label className="field-label" htmlFor="web-llm-default-provider">
                Default Provider
              </label>
              <select
                id="web-llm-default-provider"
                name="web_llm_default_provider"
                className="select-input select-compact"
                value={status.default_provider}
                disabled={isBusy}
                onChange={(e) =>
                  void handleDefaultProviderChange(e.target.value as WebLlmSiteId)
                }
              >
                <option value="gemini">Google Gemini</option>
                <option value="chatgpt">ChatGPT</option>
              </select>
            </div>

            <div className="cloud-limit-group">
              <label className="field-label" htmlFor="web-llm-idle-close">
                Idle Auto-Close
              </label>
              <select
                id="web-llm-idle-close"
                name="web_llm_idle_close"
                className="select-input select-compact"
                value={String(status.idle_close_seconds)}
                disabled={isBusy}
                onChange={(e) =>
                  void handleIdleCloseChange(Number.parseInt(e.target.value, 10))
                }
              >
                {idlePresets.map((opt) => (
                  <option key={opt.seconds} value={String(opt.seconds)}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <label className="cloud-inline-toggle" htmlFor="web-llm-redact-pii">
              <input
                id="web-llm-redact-pii"
                name="web_llm_redact_pii"
                type="checkbox"
                checked={status.redact_pii}
                disabled={isBusy}
                onChange={(e) => void handleToggleRedactPii(e.target.checked)}
              />
              <span>PII Redaction</span>
            </label>

            {status.chrome_installed &&
              status.chrome_initialized &&
              !status.needs_chrome_init && (
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  disabled={isBusy}
                  onClick={() => void handleOpenInit()}
                >
                  {busyAction === "open_init" ? "Opening..." : "Open Sign-In Window"}
                </button>
              )}

            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={isBusy || !canRunDiagnostics}
              onClick={() => void handleRunDiagnostics()}
            >
              {busyAction === "diagnostics"
                ? "Running live Chrome diagnostics (5 checks)..."
                : "Run Live Diagnostics"}
            </button>

            {status.browser_open && (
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

          {diagResult && (
            <div className="ops-backup-card" role="region" aria-label="Live Diagnostics Results">
              <div className="ops-backup-top">
                <div className="web-llm-site-title-line">
                  <strong>Live Diagnostics Results</strong>
                  <span className={diagResult.ok ? "pill pill-ok" : "pill pill-err"}>
                    {diagResult.passed + diagResult.failover_passed}/{diagResult.checks.length}{" "}
                    passed
                  </span>
                  {diagResult.failover_passed > 0 && (
                    <span className="pill pill-amber">
                      {diagResult.failover_passed} failover
                    </span>
                  )}
                  <span className="pill pill-neutral">
                    {formatDurationMs(diagResult.duration_ms)}
                  </span>
                </div>
              </div>

              {diagResult.error && diagResult.checks.length === 0 ? (
                <p className="tool-error-text">{diagResult.error}</p>
              ) : (
                <div className="audit-table-wrap">
                  <table className="audit-table">
                    <thead>
                      <tr>
                        <th>Check</th>
                        <th>Status</th>
                        <th>Site</th>
                        <th>Latency</th>
                        <th>Output / Details</th>
                      </tr>
                    </thead>
                    <tbody>
                      {diagResult.checks.map((chk) => {
                        const meta = diagnosticStatusMeta(chk.status);
                        return (
                          <tr key={chk.id}>
                            <td>
                              <strong>{chk.label}</strong>
                              <div className="mono-cell">{chk.id}</div>
                            </td>
                            <td>
                              <span className={meta.className}>{meta.label}</span>
                            </td>
                            <td>
                              <code className="tool-name">
                                {chk.actual_site ?? chk.target_site}
                              </code>
                              {chk.actual_site && chk.actual_site !== chk.target_site && (
                                <div className="muted-note">target: {chk.target_site}</div>
                              )}
                            </td>
                            <td className="mono-cell">{chk.latency_ms} ms</td>
                            <td>
                              {chk.snippet && <div>{chk.snippet}</div>}
                              {chk.error && <div className="tool-error-text">{chk.error}</div>}
                              {chk.failover_attempts.length > 0 && (
                                <div className="muted-note">
                                  Failover: {chk.failover_attempts.join("; ")}
                                </div>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          <div className="web-llm-sites-list" aria-label="Web-LLM sites">
            {SITE_ORDER.map((siteId) => {
              const prov = status.providers[siteId];
              if (!prov) {
                return null;
              }
              const pill = healthPillMeta(prov.status);
              const isDefault = status.default_provider === prov.id;
              return (
                <div key={prov.id} className="web-llm-site-row">
                  <div className="web-llm-site-info">
                    <div className="web-llm-site-title-line">
                      <strong>{prov.label}</strong>
                      {isDefault && <span className="pill pill-mcp">Default</span>}
                      <span className={pill.className}>{pill.label}</span>
                    </div>
                    <div className="web-llm-site-meta">
                      <code className="tool-name">{prov.url}</code>
                      {prov.last_error && (
                        <span className="tool-error-text">{prov.last_error}</span>
                      )}
                    </div>
                  </div>
                  <div className="web-llm-site-actions">
                    <label
                      className="cloud-inline-toggle"
                      htmlFor={`web-llm-provider-enabled-${prov.id}`}
                    >
                      <input
                        id={`web-llm-provider-enabled-${prov.id}`}
                        name={`web_llm_provider_enabled_${prov.id}`}
                        type="checkbox"
                        checked={prov.enabled}
                        disabled={isBusy}
                        onChange={(e) =>
                          void handleToggleSiteEnabled(prov.id, e.target.checked)
                        }
                      />
                      <span>Enabled</span>
                    </label>
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}
    </section>
  );
}
