import { useCallback, useEffect, useState } from "react";

import { DaemonApiClient } from "../lib/api";
import type { HealthResponse, ModelProfileSummary, OpsStatusResponse } from "../types";

interface SystemViewProps {
  client: DaemonApiClient;
  models: ModelProfileSummary[];
  health?: HealthResponse | null;
  onOpenMcps?: () => void;
  onRefreshHealth?: () => void;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KiB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

export function SystemView({
  client,
  models,
  health = null,
  onOpenMcps,
  onRefreshHealth,
}: SystemViewProps) {
  const [liveHealth, setLiveHealth] = useState<HealthResponse | null>(health);
  const [opsStatus, setOpsStatus] = useState<OpsStatusResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (health) {
      setLiveHealth(health);
    }
  }, [health]);

  const loadTelemetry = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [h, ops] = await Promise.all([
        client.getHealth().catch(() => null),
        client.getOpsStatus().catch(() => null),
      ]);
      if (h) {
        setLiveHealth(h);
      }
      if (ops) {
        setOpsStatus(ops);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    void loadTelemetry();
  }, [loadTelemetry]);

  const activeServers = Object.entries(liveHealth?.mcp_servers ?? {});
  const totalConnectedTools = activeServers.reduce((sum, [, count]) => sum + count, 0);
  const dbEntries = Object.entries(opsStatus?.databases ?? {});

  return (
    <div className="settings-stack">
      <div className="settings-section-subhead">
        <div>
          <h2 className="settings-section-subhead-title">System Models, Hardware &amp; Service Health</h2>
          <p className="page-subtitle">
            Inspect active local model profiles, VRAM/RAM discipline, and local service health.
          </p>
        </div>
        <div className="page-header-actions">
          {onOpenMcps && (
            <button type="button" className="btn-ghost" onClick={onOpenMcps}>
              Manage MCPs &amp; Tools
            </button>
          )}
          <button
            type="button"
            className="btn-ghost"
            onClick={() => {
              onRefreshHealth?.();
              void loadTelemetry();
            }}
            disabled={loading}
          >
            {loading ? "Refreshing..." : "Refresh System"}
          </button>
        </div>
      </div>

      {errorMsg && (
        <div className="status-banner status-err" role="alert">
          {errorMsg}
        </div>
      )}

      <section className="overview-strip" aria-label="System overview counts">
        <span className={`pill ${liveHealth ? "pill-ok" : "pill-warn"}`}>
          Daemon:{" "}
          {liveHealth ? `${liveHealth.daemon_host}:${liveHealth.daemon_port}` : "checking"}
        </span>
        <span className={`pill ${liveHealth?.llm_reachable ? "pill-ok" : "pill-err"}`}>
          LLM Router: {liveHealth?.llm_reachable ? "Reachable" : "Unreachable"}
        </span>
        <span className="pill pill-neutral">Model Profiles: {models.length}</span>
        <span className="pill pill-mcp">Connected MCPs: {activeServers.length}</span>
        <span className="pill pill-neutral">Active MCP Tools: {totalConnectedTools}</span>
      </section>

      <section className="panel-card" aria-label="Local Model Profiles">
        <div className="panel-header-row">
          <h2 className="panel-title">Local Model Profiles</h2>
          <span className="muted-note">
            On-demand via llama-swap (127.0.0.1) · ~10–12 GiB active budget
          </span>
        </div>
        <div className="models-grid">
          {models.map((m) => (
            <article key={m.name} className="model-info-card">
              <div className="model-info-top">
                <strong>{m.short_label || m.display_name || m.name}</strong>
                <code className="tool-name">{m.name}</code>
              </div>
              <div className="model-capabilities">
                {m.parameter_size && (
                  <span className="pill pill-neutral">{m.parameter_size}</span>
                )}
                {m.context_window && (
                  <span className="pill pill-neutral">
                    {Math.round(m.context_window / 1024)}K ctx
                  </span>
                )}
                {m.supports_tools && <span className="pill pill-ok">Tools</span>}
                {(m.thinking_mode === "effort" || m.supports_reasoning_effort) && (
                  <span className="pill pill-mcp">Thinking (Low / Med / High)</span>
                )}
                {m.thinking_mode === "toggle" && (
                  <span className="pill pill-mcp">Thinking (Off / On)</span>
                )}
                {m.supports_vision && <span className="pill pill-amber">Vision</span>}
                {m.hidden_in_selector && <span className="pill pill-neutral">Alias</span>}
              </div>
            </article>
          ))}
        </div>
      </section>

      <section className="panel-card" aria-label="Service Health & Hardware Telemetry">
        <div className="panel-header-row">
          <h2 className="panel-title">Service Health &amp; Hardware Telemetry</h2>
          {onOpenMcps && (
            <button type="button" className="btn-ghost btn-xs" onClick={onOpenMcps}>
              Open MCPs Hub →
            </button>
          )}
        </div>

        <div className="system-telemetry-grid">
          <article className="model-info-card">
            <div className="model-info-top">
              <strong>Inference &amp; Host</strong>
              <span className={`pill ${liveHealth?.llm_reachable ? "pill-ok" : "pill-warn"}`}>
                {liveHealth?.llm_reachable ? "Vulkan + Zen 4 Online" : "LLM Offline"}
              </span>
            </div>
            <div className="system-telemetry-lines">
              <div>
                <span className="muted-note">Router URL:</span>{" "}
                <code className="tool-name">{liveHealth?.llm_base_url ?? "http://127.0.0.1:8080/v1"}</code>
              </div>
              <div>
                <span className="muted-note">Daemon Bind:</span>{" "}
                <code className="tool-name">
                  {liveHealth ? `${liveHealth.daemon_host}:${liveHealth.daemon_port}` : "127.0.0.1:8787"}
                </code>
              </div>
              <div>
                <span className="muted-note">Hardware Target:</span>{" "}
                <span>Ryzen 7 8840HS · Radeon 780M (gfx1103) · 32 GiB Unified RAM</span>
              </div>
              <div>
                <span className="muted-note">OS / Desktop:</span>{" "}
                <span>Fedora 45 · KDE Plasma Wayland · SELinux Enforcing</span>
              </div>
            </div>
          </article>

          <article className="model-info-card">
            <div className="model-info-top">
              <strong>Runtime Storage &amp; Security</strong>
              <span className={`pill ${opsStatus?.daemon_token?.exists ? "pill-ok" : "pill-neutral"}`}>
                {opsStatus?.daemon_token?.exists
                  ? `Token ${opsStatus.daemon_token.mode ?? "0600"}`
                  : "Local Runtime"}
              </span>
            </div>
            <div className="system-telemetry-lines">
              <div>
                <span className="muted-note">Database Path:</span>{" "}
                <code className="tool-name">{liveHealth?.db_path ?? "runtime/assistant_agent.db"}</code>
              </div>
              {dbEntries.length > 0 && (
                <div>
                  <span className="muted-note">SQLite Footprints:</span>{" "}
                  <span>
                    {dbEntries
                      .map(([name, stat]) => `${name} (${formatBytes(stat.total_bytes)})`)
                      .join(" · ")}
                  </span>
                </div>
              )}
              <div>
                <span className="muted-note">Backups:</span>{" "}
                <span>
                  {opsStatus
                    ? `${opsStatus.backups_summary.count} snapshot(s)`
                    : "Managed in Operations"}
                </span>
              </div>
              <div>
                <span className="muted-note">Active MCP Servers:</span>{" "}
                <span>
                  {activeServers.length > 0
                    ? activeServers.map(([srv, count]) => `${srv} (${count})`).join(", ")
                    : "None connected"}
                </span>
              </div>
            </div>
          </article>
        </div>
      </section>
    </div>
  );
}
