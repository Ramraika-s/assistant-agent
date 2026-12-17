import { useCallback, useEffect, useMemo, useState } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  CustomMcpServerItem,
  GitHubMcpStatusResponse,
  GoogleMcpStatusResponse,
  HealthResponse,
  SystemToolsResponse,
} from "../types";
import { CustomMcpManagerCard } from "./CustomMcpManagerCard";
import { GitHubAccountsCard } from "./GitHubAccountsCard";
import { GoogleAccountsCard } from "./GoogleAccountsCard";
import { McpRunbooksCard } from "./McpRunbooksCard";
import { PolicyBadge } from "./PolicyBadge";

interface McpsViewProps {
  client: DaemonApiClient;
  health?: HealthResponse | null;
  onMcpsChanged?: () => void;
}

const CORE_BUILTIN_MCPS: Array<{ id: string; label: string; description: string }> = [
  { id: "fedora_sys", label: "Fedora System", description: "systemd, journalctl, dnf5, disk, net" },
  { id: "dev_ops", label: "Dev Ops", description: "git & rootless Podman" },
  { id: "web_search", label: "Web Search", description: "Local SearXNG metasearch" },
  { id: "files_rag", label: "Files RAG", description: "Allowlisted files & FTS5/vec" },
  { id: "browser", label: "Browser", description: "Isolated Playwright MCP" },
  { id: "kde_wayland", label: "KDE Wayland", description: "D-Bus KWin, Klipper, notifications" },
];

export function McpsView({ client, health = null, onMcpsChanged }: McpsViewProps) {
  const [catalog, setCatalog] = useState<SystemToolsResponse | null>(null);
  const [loadingTools, setLoadingTools] = useState(false);
  const [toolsError, setToolsError] = useState<string | null>(null);

  const [googleStatus, setGoogleStatus] = useState<GoogleMcpStatusResponse | null>(null);
  const [githubStatus, setGithubStatus] = useState<GitHubMcpStatusResponse | null>(null);
  const [customServers, setCustomServers] = useState<CustomMcpServerItem[]>([]);

  const [searchText, setSearchText] = useState("");
  const [tierFilter, setTierFilter] = useState("all");
  const [serverFilter, setServerFilter] = useState("all");

  const loadTools = useCallback(async () => {
    setLoadingTools(true);
    setToolsError(null);
    try {
      const data = await client.getSystemTools();
      setCatalog(data);
    } catch (err) {
      setToolsError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingTools(false);
    }
  }, [client]);

  useEffect(() => {
    void loadTools();
  }, [loadTools]);

  const handleChildMcpsChanged = useCallback(() => {
    void loadTools();
    onMcpsChanged?.();
  }, [loadTools, onMcpsChanged]);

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

  const serverCounts = health?.mcp_servers ?? {};
  const connectedCustomCount = customServers.filter((srv) => srv.connected).length;

  return (
    <main className="page-view">
      <div className="page-header">
        <div>
          <h1 className="page-title">MCP Connectors, Accounts &amp; Tools</h1>
          <p className="page-subtitle">
            Manage core built-in MCPs, multi-account <code>@google</code> &amp; <code>@github</code>{" "}
            connectors, custom stdio servers, registered tools, and setup runbooks.
          </p>
        </div>
        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadTools()}
            disabled={loadingTools}
          >
            {loadingTools ? "Refreshing..." : "Refresh Tools"}
          </button>
        </div>
      </div>

      {/* 1. Core Built-In MCPs (6) Status Strip */}
      <section className="panel-card" aria-label="Core Built-In MCPs">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Core Built-In MCPs (6)</h2>
            <p className="page-subtitle">
              Live connection status and tool counts from the daemon MCP hub.
            </p>
          </div>
          <div className="overview-strip">
            <span className={`pill ${googleStatus?.connected ? "pill-ok" : "pill-neutral"}`}>
              @google: {googleStatus?.accounts.length ?? 0} account(s)
            </span>
            <span className={`pill ${githubStatus?.connected ? "pill-ok" : "pill-neutral"}`}>
              @github: {githubStatus?.accounts.length ?? 0} account(s)
            </span>
            <span className="pill pill-mcp">
              Custom MCPs: {connectedCustomCount}/{customServers.length}
            </span>
          </div>
        </div>

        <div className="core-mcp-strip">
          {CORE_BUILTIN_MCPS.map((srv) => {
            const count = serverCounts[srv.id];
            const isConnected = typeof count === "number";
            return (
              <article key={srv.id} className="core-mcp-tile">
                <div className="core-mcp-tile-top">
                  <code className="tool-name">@{srv.id}</code>
                  <span className={`pill ${isConnected ? "pill-ok" : "pill-neutral"}`}>
                    {isConnected ? `${count} tools` : "Offline"}
                  </span>
                </div>
                <div className="core-mcp-tile-label">{srv.label}</div>
                <div className="muted-note">{srv.description}</div>
              </article>
            );
          })}
        </div>
      </section>

      {/* 2. @google Workspace Multi-Account Card */}
      <GoogleAccountsCard
        client={client}
        onMcpsChanged={handleChildMcpsChanged}
        onStatusLoaded={setGoogleStatus}
      />

      {/* 3. @github Multi-Account Card */}
      <GitHubAccountsCard
        client={client}
        onMcpsChanged={handleChildMcpsChanged}
        onStatusLoaded={setGithubStatus}
      />

      {/* 4. Custom Local Stdio MCPs */}
      <CustomMcpManagerCard
        client={client}
        onMcpsChanged={handleChildMcpsChanged}
        onServersLoaded={setCustomServers}
      />

      {/* 5. Registered Tools & Policy Tiers Explorer */}
      <section className="panel-card" aria-label="Registered Tools Explorer">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Registered Tools &amp; Policy Tiers</h2>
            {catalog && (
              <div className="overview-strip mcps-tools-summary">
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
                {(catalog.tier_counts.tier_3_external_send ?? 0) > 0 && (
                  <span className="pill badge-tier3">
                    Tier 3 External Send: {catalog.tier_counts.tier_3_external_send}
                  </span>
                )}
              </div>
            )}
          </div>
          <button
            type="button"
            className="btn-ghost btn-xs"
            onClick={() => void loadTools()}
            disabled={loadingTools}
          >
            Refresh Catalog
          </button>
        </div>

        <div className="system-filters">
          <div className="form-field grow">
            <label className="sr-only" htmlFor="mcps-tools-search">
              Search tools
            </label>
            <input
              id="mcps-tools-search"
              name="mcps_tools_search"
              type="search"
              className="text-input"
              placeholder="Search tools by name, description, or category..."
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
            />
          </div>
          <div className="form-field">
            <label className="sr-only" htmlFor="mcps-tools-tier-filter">
              Filter by tier
            </label>
            <select
              id="mcps-tools-tier-filter"
              name="mcps_tools_tier_filter"
              className="select-input"
              value={tierFilter}
              onChange={(e) => setTierFilter(e.target.value)}
            >
              <option value="all">All tiers</option>
              <option value="tier_0_read_only">Tier 0 Read-Only</option>
              <option value="tier_1_local_write">Tier 1 Local Write</option>
              <option value="tier_2_privileged">Tier 2 Privileged</option>
              <option value="tier_3_external_send">Tier 3 External Send</option>
              <option value="unregistered">Denied / Unregistered</option>
            </select>
          </div>
          <div className="form-field">
            <label className="sr-only" htmlFor="mcps-tools-server-filter">
              Filter by server
            </label>
            <select
              id="mcps-tools-server-filter"
              name="mcps_tools_server_filter"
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

        {toolsError && (
          <div className="status-banner status-err" role="alert">
            {toolsError}
          </div>
        )}

        {loadingTools && !catalog ? (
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

      {/* 6. 3 Collapsible Setup & Troubleshooting Runbooks */}
      <McpRunbooksCard />
    </main>
  );
}
