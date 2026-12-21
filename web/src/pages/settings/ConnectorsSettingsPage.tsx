import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronRight } from "lucide-react";

import { PolicyBadge } from "@assistant-agent/ui";
import { CustomMcpManagerCard } from "../../components/CustomMcpManagerCard";
import { GitHubAccountsCard } from "../../components/GitHubAccountsCard";
import { GoogleAccountsCard } from "../../components/GoogleAccountsCard";
import { McpRunbooksCard } from "../../components/McpRunbooksCard";
import { SettingsBanner } from "../../components/settings/SettingsBanner";
import { SettingsGroup } from "../../components/settings/SettingsGroup";
import { SettingsLayout } from "../../components/settings/SettingsLayout";
import { SlideDrawer } from "../../components/settings/SlideDrawer";
import { DaemonApiClient } from "../../lib/api";
import type {
  CustomMcpServerItem,
  GitHubMcpStatusResponse,
  GoogleMcpStatusResponse,
  HealthResponse,
  SystemToolsResponse,
} from "../../types";

export interface ConnectorsSettingsPageProps {
  client: DaemonApiClient;
  health?: HealthResponse | null;
  onMcpsChanged?: () => void;
}

const CORE_BUILTIN_MCPS: Array<{ id: string; label: string; description: string }> = [
  { id: "fedora_sys", label: "Fedora System", description: "systemd, journalctl, dnf5, disk, net" },
  { id: "dev_ops", label: "Dev Ops", description: "git & rootless Podman" },
  { id: "web_search", label: "Web Search", description: "Local SearXNG metasearch" },
  { id: "files_rag", label: "Files RAG", description: "Allowlisted files & FTS5/vec" },
  { id: "coding", label: "Coding Sandbox", description: "Rootless bwrap workspace edits & checks" },
  { id: "kde_wayland", label: "KDE Wayland", description: "D-Bus KWin, Klipper, notifications" },
  { id: "browser", label: "Browser", description: "Isolated agent-browser Chrome automation" },
];

export function ConnectorsSettingsPage({
  client,
  health = null,
  onMcpsChanged,
}: ConnectorsSettingsPageProps) {
  const [catalog, setCatalog] = useState<SystemToolsResponse | null>(null);
  const [loadingTools, setLoadingTools] = useState(false);
  const [toolsError, setToolsError] = useState<string | null>(null);

  const [googleStatus, setGoogleStatus] = useState<GoogleMcpStatusResponse | null>(null);
  const [githubStatus, setGithubStatus] = useState<GitHubMcpStatusResponse | null>(null);
  const [customServers, setCustomServers] = useState<CustomMcpServerItem[]>([]);

  const [toolsDrawerOpen, setToolsDrawerOpen] = useState(false);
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

  const openToolsDrawer = (serverId = "all") => {
    setServerFilter(serverId);
    setSearchText("");
    setTierFilter("all");
    setToolsDrawerOpen(true);
  };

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
  const connectedMcpServerCount = Object.keys(serverCounts).length;
  const connectedMcpToolCount = Object.values(serverCounts).reduce((sum, count) => sum + count, 0);
  const connectedCustomCount = customServers.filter((srv) => srv.connected).length;

  return (
    <SettingsLayout
      title="Connectors & MCPs"
      subtitle="Manage built-in MCP servers, Google & GitHub accounts, and custom stdio MCPs."
      actions={
        <>
          <button
            type="button"
            className="btn-primary"
            onClick={() => openToolsDrawer("all")}
          >
            View Registered Tools{catalog ? ` (${catalog.total_tools})` : ""}
          </button>
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadTools()}
            disabled={loadingTools}
          >
            {loadingTools ? "Refreshing..." : "Refresh Tools"}
          </button>
        </>
      }
    >
      {/* 1. Built-in MCP Servers (Compact Hairline List) */}
      <SettingsGroup
        title={`Built-in MCP Servers (${CORE_BUILTIN_MCPS.length})`}
        description="Click any server row to inspect its registered tools and policy tiers."
        ariaLabel="Built-in MCP Servers"
        actions={
          <div className="settings-chip-row">
            <span className={`pill ${googleStatus?.connected ? "pill-ok" : "pill-neutral"}`}>
              @google: {googleStatus?.accounts.length ?? 0} account(s)
            </span>
            <span className={`pill ${githubStatus?.connected ? "pill-ok" : "pill-neutral"}`}>
              @github: {githubStatus?.accounts.length ?? 0} account(s)
            </span>
            <span className="pill pill-neutral">
              Custom: {connectedCustomCount}/{customServers.length}
            </span>
          </div>
        }
      >
        <div className="settings-rows-list settings-mcp-rows" role="list">
          {CORE_BUILTIN_MCPS.map((srv) => {
            const count = serverCounts[srv.id];
            const isConnected = typeof count === "number";
            return (
              <button
                key={srv.id}
                type="button"
                role="listitem"
                className="settings-mcp-hairline-row"
                onClick={() => openToolsDrawer(srv.id)}
              >
                <div className="settings-mcp-hairline-left">
                  <span
                    className={`status-dot ${isConnected ? "ok" : "warn"}`}
                    aria-hidden="true"
                  />
                  <div className="settings-row-info">
                    <div className="settings-row-label">
                      <code className="tool-name">@{srv.id}</code>
                      <span>{srv.label}</span>
                    </div>
                    <span className="settings-row-desc">{srv.description}</span>
                  </div>
                </div>
                <div className="settings-mcp-hairline-right">
                  <span className={`pill ${isConnected ? "pill-ok" : "pill-neutral"}`}>
                    {isConnected ? `${count} tools` : "Offline"}
                  </span>
                  <ChevronRight size={15} aria-hidden="true" className="settings-row-chevron" />
                </div>
              </button>
            );
          })}
        </div>
      </SettingsGroup>

      {/* 2. Google Workspace Multi-Account Card */}
      <GoogleAccountsCard
        client={client}
        onMcpsChanged={handleChildMcpsChanged}
        onStatusLoaded={setGoogleStatus}
      />

      {/* 3. GitHub Multi-Account Card */}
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

      {/* 5. Collapsible Setup & Troubleshooting Runbooks */}
      <details className="settings-disclosure">
        <summary className="settings-disclosure-summary">
          <span>Setup &amp; Troubleshooting Runbooks</span>
          <span className="settings-row-desc">Google OAuth, GitHub PAT scopes &amp; fixes</span>
        </summary>
        <div className="settings-disclosure-body">
          <McpRunbooksCard />
        </div>
      </details>

      {/* Slide-Over Registered Tools Explorer Drawer */}
      <SlideDrawer
        open={toolsDrawerOpen}
        onClose={() => setToolsDrawerOpen(false)}
        title="Registered Tools & Policy Tiers"
        subtitle={
          catalog
            ? connectedMcpServerCount > 0
              ? `${catalog.total_tools} total registered tools across ${catalog.servers.length} groups (${connectedMcpServerCount} connected MCP servers · ${connectedMcpToolCount} MCP tools, plus built-in daemon groups).`
              : `${catalog.total_tools} total registered tools across ${catalog.servers.length} groups (MCP servers + built-in daemon groups).`
            : "Inspect registered MCP tools, built-in daemon groups, parameters, and deterministic policy tiers."
        }
        ariaLabel="Registered Tools Explorer"
        width="xl"
        headerActions={
          <button
            type="button"
            className="btn-ghost btn-xs"
            onClick={() => void loadTools()}
            disabled={loadingTools}
          >
            {loadingTools ? "Refreshing..." : "Refresh Catalog"}
          </button>
        }
      >
        {catalog && (
          <div className="settings-chip-row">
            <span className="pill pill-mcp">Total Tools: {catalog.total_tools}</span>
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

        {toolsError && <SettingsBanner tone="err">{toolsError}</SettingsBanner>}

        {loadingTools && !catalog ? (
          <p className="settings-empty-note">Loading tools catalog...</p>
        ) : filteredServers.length === 0 ? (
          <p className="settings-empty-note">No tools match the current filters.</p>
        ) : (
          <div className="server-groups-list">
            {filteredServers.map((group) => (
              <div key={group.server} className="server-group-card">
                <div className="server-group-header">
                  <strong>@{group.server}</strong>
                  <span className="pill pill-neutral">{group.tools.length} tools</span>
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
      </SlideDrawer>
    </SettingsLayout>
  );
}
