import { useEffect, useState } from "react";
import {
  ArrowRight,
  Cpu,
  FolderGit2,
  Globe,
  Plug,
  Send,
  SlidersHorizontal,
  type LucideIcon,
} from "lucide-react";
import { Link } from "react-router-dom";

import type { DaemonApiClient } from "../lib/api";
import { useAppStore } from "../store/useAppStore";
import type { TelegramStatusResponse } from "../types";

interface SettingsCardDef {
  id: "models" | "workspace" | "connectors" | "browser" | "telegram" | "general";
  to: string;
  title: string;
  description: string;
  icon: LucideIcon;
  pillText?: string;
  pillTone?: "ok" | "warn" | "neutral";
}

function getWorkspaceBasename(path: string | null | undefined): string | null {
  if (!path || !path.trim()) return null;
  const parts = path.trim().replace(/\/+$/, "").split("/");
  return parts[parts.length - 1] || path.trim();
}

function getTelegramSummary(status: TelegramStatusResponse | null): {
  text: string;
  tone: "ok" | "warn" | "neutral";
} {
  if (!status) {
    return { text: "Unconfigured", tone: "neutral" };
  }
  if (status.running) {
    return {
      text: status.bot_username ? `Running · @${status.bot_username}` : "Running",
      tone: "ok",
    };
  }
  if (status.state === "error") {
    return { text: "Error", tone: "warn" };
  }
  if (status.configured || status.enabled) {
    return { text: "Disabled", tone: "neutral" };
  }
  return { text: "Unconfigured", tone: "neutral" };
}

export interface SettingsHubPageProps {
  client?: DaemonApiClient;
}

export function SettingsHubPage({ client }: SettingsHubPageProps) {
  const health = useAppStore((s) => s.health);
  const models = useAppStore((s) => s.models);
  const codingPolicy = useAppStore((s) => s.codingPolicy);
  const webLlmStatus = useAppStore((s) => s.webLlmStatus);
  const pendingChanges = useAppStore((s) => s.pendingChanges);
  const [telegramStatus, setTelegramStatus] = useState<TelegramStatusResponse | null>(null);

  useEffect(() => {
    if (!client) {
      return;
    }
    let cancelled = false;
    client
      .getTelegramStatus()
      .then((res) => {
        if (!cancelled) {
          setTelegramStatus(res);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setTelegramStatus(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [client]);

  const visibleModelsCount = models.filter((m) => !m.hidden_in_selector).length;
  const mcpServerCount = health?.mcp_servers ? Object.keys(health.mcp_servers).length : null;
  const workspaceName = getWorkspaceBasename(codingPolicy?.active_workspace);
  const webLlmEnabled = webLlmStatus?.enabled === true;
  const telegramSummary = getTelegramSummary(telegramStatus);

  const cards: SettingsCardDef[] = [
    {
      id: "models",
      to: "/settings/models",
      title: "Models & Providers",
      description:
        "Local llama-swap profiles, Cloud APIs, @web_llm, and Orchestrator sub-agent models.",
      icon: Cpu,
      pillText:
        visibleModelsCount > 0
          ? `${visibleModelsCount} model${visibleModelsCount === 1 ? "" : "s"}`
          : health?.llm_reachable
            ? "Router online"
            : "Check router",
      pillTone: health?.llm_reachable ? "ok" : "warn",
    },
    {
      id: "workspace",
      to: "/settings/workspace",
      title: "Workspace & Sandbox",
      description:
        "Active workspace, bwrap isolation, command rules, protected paths, and Coding Doctor.",
      icon: FolderGit2,
      pillText:
        pendingChanges.length > 0
          ? `${pendingChanges.length} staged`
          : workspaceName
            ? workspaceName
            : codingPolicy
              ? `Mode: ${codingPolicy.default_coding_mode}`
              : "Sandbox",
      pillTone: pendingChanges.length > 0 ? "warn" : "neutral",
    },
    {
      id: "connectors",
      to: "/settings/connectors",
      title: "Connectors & MCPs",
      description: "Built-in MCP servers, Google, GitHub, and Custom MCPs.",
      icon: Plug,
      pillText:
        mcpServerCount !== null
          ? `${mcpServerCount} server${mcpServerCount === 1 ? "" : "s"}`
          : "MCP Hub",
      pillTone: mcpServerCount && mcpServerCount > 0 ? "ok" : "neutral",
    },
    {
      id: "browser",
      to: "/settings/browser",
      title: "Browser Governance",
      description:
        "agent-browser profile, domain allow/blocklists, and sensitive-action guardrails.",
      icon: Globe,
      pillText: webLlmStatus
        ? webLlmEnabled
          ? "Web-LLM enabled"
          : "Web-LLM off"
        : "Domain policy",
      pillTone: webLlmEnabled ? "ok" : "neutral",
    },
    {
      id: "telegram",
      to: "/settings/telegram",
      title: "Telegram Remote",
      description:
        "Outbound long-polling bot, numeric whitelist, two-way threads, and inline approvals.",
      icon: Send,
      pillText: telegramSummary.text,
      pillTone: telegramSummary.tone,
    },
    {
      id: "general",
      to: "/settings/general",
      title: "General & Data",
      description: "System prompts, Memory, Skills, Data Vault, and system diagnostics.",
      icon: SlidersHorizontal,
      pillText: health ? "Diagnostics ready" : "Preferences",
      pillTone: "neutral",
    },
  ];

  return (
    <div className="page-scroll">
      <div className="page-container">
        <header className="page-header">
          <h1 className="page-title">Settings</h1>
          <p className="page-subtitle">
            Configure local and cloud models, coding sandbox rules, connected MCP servers, browser
            governance, and operator preferences.
          </p>
        </header>

        <section className="settings-hub-grid" aria-label="Settings categories">
          {cards.map((card) => {
            const Icon = card.icon;
            return (
              <Link
                key={card.id}
                to={card.to}
                className="settings-hub-card"
                data-testid={`settings-card-${card.id}`}
              >
                <div className="settings-hub-card-top">
                  <span className="settings-hub-icon" aria-hidden="true">
                    <Icon size={20} strokeWidth={1.9} />
                  </span>
                  {card.pillText && (
                    <span
                      className={`settings-hub-pill ${card.pillTone === "ok" ? "ok" : card.pillTone === "warn" ? "warn" : ""}`}
                    >
                      {card.pillText}
                    </span>
                  )}
                </div>
                <div className="settings-hub-card-body">
                  <h2 className="settings-hub-card-title">{card.title}</h2>
                  <p className="settings-hub-card-desc">{card.description}</p>
                </div>
                <div className="settings-hub-card-footer">
                  <span>Open section</span>
                  <ArrowRight size={15} aria-hidden="true" />
                </div>
              </Link>
            );
          })}
        </section>
      </div>
    </div>
  );
}
