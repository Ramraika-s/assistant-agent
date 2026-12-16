import { useCallback, useEffect, useMemo, useState } from "react";

import { DaemonApiClient } from "../lib/api";
import type { ModelProfileSummary, SystemToolsResponse } from "../types";
import { CustomMcpManagerCard } from "./CustomMcpManagerCard";
import { PolicyBadge } from "./PolicyBadge";

interface SystemViewProps {
  client: DaemonApiClient;
  models: ModelProfileSummary[];
  onMcpsChanged?: () => void;
}

export function SystemView({ client, models, onMcpsChanged }: SystemViewProps) {
  const [catalog, setCatalog] = useState<SystemToolsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [searchText, setSearchText] = useState("");
  const [tierFilter, setTierFilter] = useState("all");
  const [serverFilter, setServerFilter] = useState("all");

  const loadTools = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const data = await client.getSystemTools();
      setCatalog(data);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    void loadTools();
  }, [loadTools]);

  const filteredServers = useMemo(() => {
    if (!catalog) {
      return [];
    }
    const query = searchText.trim().toLowerCase();
    return catalog.servers
      .filter((group) => serverFilter === "all" || group.server === serverFilter)
      .map((group) => {
        const tools = group.tools.filter((tool) => {
          if (tierFilter !== "all" && tool.tier !== tierFilter) {
            return false;
          }
          if (!query) {
            return true;
          }
          return (
            tool.canonical_name.toLowerCase().includes(query) ||
            tool.description.toLowerCase().includes(query) ||
            tool.category.toLowerCase().includes(query)
          );
        });
        return { ...group, tools };
      })
      .filter((group) => group.tools.length > 0);
  }, [catalog, searchText, serverFilter, tierFilter]);

  const serverNames = useMemo(
    () => (catalog ? catalog.servers.map((s) => s.server) : []),
    [catalog],
  );

  return (
    <main className="page-view">
      <div className="page-header">
        <div>
          <h1 className="page-title">System Capabilities, Tools &amp; Models</h1>
          <p className="page-subtitle">
            Inspect active local models, MCP tool servers, and deterministic policy tiers.
          </p>
        </div>
        <button type="button" className="btn-ghost" onClick={() => void loadTools()}>
          Refresh Tools
        </button>
      </div>

      {catalog && (
        <section className="overview-strip" aria-label="System overview counts">
          <span className="pill pill-mcp">Total Tools: {catalog.total_tools}</span>
          <span className="pill pill-neutral">Groups: {catalog.servers.length}</span>
          <span className="pill pill-ok">
            Tier 0 Read-Only: {catalog.tier_counts.tier_0_read_only ?? 0}
          </span>
          <span className="pill pill-amber">
            Tier 1 Local Write: {catalog.tier_counts.tier_1_local_write ?? 0}
          </span>
          <span className="pill pill-err">
            Tier 2 Privileged: {catalog.tier_counts.tier_2_privileged ?? 0}
          </span>
          {(catalog.tier_counts.unregistered ?? 0) > 0 && (
            <span className="pill pill-neutral">
              Denied / Unregistered: {catalog.tier_counts.unregistered}
            </span>
          )}
        </section>
      )}

      <section className="panel-card" aria-label="Local Model Profiles">
        <h2 className="panel-title">Local Model Profiles</h2>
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

      <CustomMcpManagerCard
        client={client}
        onMcpsChanged={() => {
          void loadTools();
          onMcpsChanged?.();
        }}
      />

      <section className="panel-card" aria-label="Categorized Tools Explorer">
        <div className="panel-header-row">
          <h2 className="panel-title">Registered Tools &amp; Policy Tiers</h2>
        </div>

        <div className="system-filters">
          <div className="form-field grow">
            <label className="sr-only" htmlFor="system-tools-search">
              Search tools
            </label>
            <input
              id="system-tools-search"
              name="system_tools_search"
              type="search"
              className="text-input"
              placeholder="Search tools by name, description, or category..."
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
            />
          </div>
          <div className="form-field">
            <label className="sr-only" htmlFor="system-tools-tier-filter">
              Filter by tier
            </label>
            <select
              id="system-tools-tier-filter"
              name="system_tools_tier_filter"
              className="select-input"
              value={tierFilter}
              onChange={(e) => setTierFilter(e.target.value)}
            >
              <option value="all">All tiers</option>
              <option value="tier_0_read_only">Tier 0 Read-Only</option>
              <option value="tier_1_local_write">Tier 1 Local Write</option>
              <option value="tier_2_privileged">Tier 2 Privileged</option>
              <option value="unregistered">Denied / Unregistered</option>
            </select>
          </div>
          <div className="form-field">
            <label className="sr-only" htmlFor="system-tools-server-filter">
              Filter by server
            </label>
            <select
              id="system-tools-server-filter"
              name="system_tools_server_filter"
              className="select-input"
              value={serverFilter}
              onChange={(e) => setServerFilter(e.target.value)}
            >
              <option value="all">All servers</option>
              {serverNames.map((srv) => (
                <option key={srv} value={srv}>
                  {srv}
                </option>
              ))}
            </select>
          </div>
        </div>

        {errorMsg && (
          <div className="status-banner status-err" role="alert">
            {errorMsg}
          </div>
        )}

        {loading && !catalog ? (
          <p className="muted-note">Loading tools catalog...</p>
        ) : filteredServers.length === 0 ? (
          <p className="muted-note">No tools match the current filters.</p>
        ) : (
          <div className="server-groups-list">
            {filteredServers.map((group) => (
              <div key={group.server} className="server-group-card">
                <div className="server-group-header">
                  <strong>{group.server}</strong>
                  <span className="pill pill-mcp">{group.tools.length} tools</span>
                </div>
                <div className="server-tools-list">
                  {group.tools.map((tool) => (
                    <div key={tool.canonical_name} className="system-tool-row">
                      <div className="system-tool-top">
                        <code className="tool-name">{tool.canonical_name}</code>
                        <div className="system-tool-badges">
                          <PolicyBadge tier={tool.tier} decision={tool.decision} />
                          <span className="pill pill-neutral">{tool.category}</span>
                          {tool.requires_dry_run && (
                            <span className="pill pill-amber">dry-run</span>
                          )}
                        </div>
                      </div>
                      <div className="system-tool-desc">{tool.description}</div>
                      <div className="system-tool-params">
                        Params: <code>{tool.parameters_summary}</code>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </main>
  );
}
