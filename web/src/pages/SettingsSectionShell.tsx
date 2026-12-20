import { useEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";

import { ApisView } from "../components/ApisView";
import { BrowserView } from "../components/BrowserView";
import { McpsView } from "../components/McpsView";
import { OperationsView } from "../components/OperationsView";
import { ProfileView } from "../components/ProfileView";
import { SettingsView } from "../components/SettingsView";
import { SkillsView } from "../components/SkillsView";
import { SystemView } from "../components/SystemView";
import { WorkspaceView } from "../components/WorkspaceView";
import type { DaemonApiClient } from "../lib/api";
import { useAppStore } from "../store/useAppStore";
import type {
  CodingPolicyResponse,
  UserProfileResponse,
  WebLlmStatusResponse,
} from "../types";

export type SettingsSectionKey = "models" | "workspace" | "connectors" | "browser" | "general";

const SECTION_META: Record<SettingsSectionKey, { title: string; subtitle: string }> = {
  models: {
    title: "Models & Providers",
    subtitle: "Manage local llama-swap profiles, cloud API keys, and discovered model catalogs.",
  },
  workspace: {
    title: "Workspace & Sandbox",
    subtitle:
      "Configure active workspace boundaries, bwrap isolation rules, protected paths, and Coding Doctor.",
  },
  connectors: {
    title: "Connectors & MCPs",
    subtitle: "Manage built-in MCP servers, Google & GitHub accounts, and custom stdio MCPs.",
  },
  browser: {
    title: "Browser Governance",
    subtitle:
      "Manage agent-browser profiles, domain allow/blocklists, Web-LLM sessions, and sensitive-action guardrails.",
  },
  general: {
    title: "General & Data",
    subtitle: "System prompts, memory, local skills, data vault, backups, and diagnostics.",
  },
};

type ModelsTab = "providers" | "catalog";
type GeneralTab = "prompts" | "profile" | "skills" | "operations" | "system";

export interface SettingsSectionShellProps {
  client: DaemonApiClient;
  activeSessionId: string | null;
  onRefreshGlobals: () => void;
  onRefreshModels: () => void;
  onRefreshComposerCatalog: () => void;
  onRefreshWebLlmStatus: () => void;
  onApplyWebLlmStatus: (status: WebLlmStatusResponse) => void;
  onCodingPolicyChanged: (next: CodingPolicyResponse) => void;
  onOrchestratorSettingsChanged: (next: {
    default_execution_mode: "individual" | "orchestrator";
  }) => void;
  onSettingsProfileUpdated: (updated: UserProfileResponse) => void;
}

export function SettingsSectionShell({
  client,
  activeSessionId,
  onRefreshGlobals,
  onRefreshModels,
  onRefreshComposerCatalog,
  onRefreshWebLlmStatus,
  onApplyWebLlmStatus,
  onCodingPolicyChanged,
  onOrchestratorSettingsChanged,
  onSettingsProfileUpdated,
}: SettingsSectionShellProps) {
  const { section } = useParams<{ section?: string }>();
  const navigate = useNavigate();

  const health = useAppStore((s) => s.health);
  const models = useAppStore((s) => s.models);
  const userProfile = useAppStore((s) => s.userProfile);
  const webLlmStatus = useAppStore((s) => s.webLlmStatus);
  const setUserProfile = useAppStore((s) => s.setUserProfile);

  const [modelsTab, setModelsTab] = useState<ModelsTab>("providers");
  const [generalTab, setGeneralTab] = useState<GeneralTab>("prompts");

  useEffect(() => {
    setModelsTab("providers");
    setGeneralTab("prompts");
  }, [section]);

  if (
    section !== "models" &&
    section !== "workspace" &&
    section !== "connectors" &&
    section !== "browser" &&
    section !== "general"
  ) {
    return <Navigate to="/settings" replace />;
  }

  const meta = SECTION_META[section];

  return (
    <div className="page-scroll">
      <div className="page-container page-container-wide">
        <Link to="/settings" className="page-breadcrumb">
          <ArrowLeft size={15} aria-hidden="true" />
          <span>Settings</span>
        </Link>

        <header className="page-header">
          <h1 className="page-title">{meta.title}</h1>
          <p className="page-subtitle">{meta.subtitle}</p>
        </header>

        {section === "models" && (
          <>
            <div className="settings-section-tabs" role="tablist" aria-label="Models sections">
              <button
                type="button"
                role="tab"
                aria-selected={modelsTab === "providers"}
                className={
                  modelsTab === "providers" ? "settings-tab-btn active" : "settings-tab-btn"
                }
                onClick={() => setModelsTab("providers")}
              >
                Cloud APIs &amp; Keys
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={modelsTab === "catalog"}
                className={modelsTab === "catalog" ? "settings-tab-btn active" : "settings-tab-btn"}
                onClick={() => setModelsTab("catalog")}
              >
                Local &amp; Catalog
              </button>
            </div>
            <div className="adapted-view-surface">
              {modelsTab === "providers" ? (
                <ApisView
                  client={client}
                  onCloudChanged={onRefreshModels}
                  onOpenBrowser={() => navigate("/settings/browser")}
                />
              ) : (
                <SystemView
                  client={client}
                  models={models}
                  health={health}
                  onOpenMcps={() => navigate("/settings/connectors")}
                  onRefreshHealth={onRefreshGlobals}
                />
              )}
            </div>
          </>
        )}

        {section === "workspace" && (
          <div className="adapted-view-surface">
            <WorkspaceView
              client={client}
              models={models}
              onCodingPolicyChanged={onCodingPolicyChanged}
              onOrchestratorSettingsChanged={onOrchestratorSettingsChanged}
            />
          </div>
        )}

        {section === "connectors" && (
          <div className="adapted-view-surface">
            <McpsView
              client={client}
              health={health}
              onMcpsChanged={() => {
                onRefreshComposerCatalog();
                onRefreshGlobals();
              }}
            />
          </div>
        )}

        {section === "browser" && (
          <div className="adapted-view-surface">
            <BrowserView
              client={client}
              webLlmStatus={webLlmStatus}
              onWebLlmChanged={onApplyWebLlmStatus}
            />
          </div>
        )}

        {section === "general" && (
          <>
            <div className="settings-section-tabs" role="tablist" aria-label="General sections">
              <button
                type="button"
                role="tab"
                aria-selected={generalTab === "prompts"}
                className={
                  generalTab === "prompts" ? "settings-tab-btn active" : "settings-tab-btn"
                }
                onClick={() => setGeneralTab("prompts")}
              >
                Prompts &amp; Defaults
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={generalTab === "profile"}
                className={
                  generalTab === "profile" ? "settings-tab-btn active" : "settings-tab-btn"
                }
                onClick={() => setGeneralTab("profile")}
              >
                Profile &amp; Memory
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={generalTab === "skills"}
                className={generalTab === "skills" ? "settings-tab-btn active" : "settings-tab-btn"}
                onClick={() => setGeneralTab("skills")}
              >
                Skills
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={generalTab === "operations"}
                className={
                  generalTab === "operations" ? "settings-tab-btn active" : "settings-tab-btn"
                }
                onClick={() => setGeneralTab("operations")}
              >
                Operations &amp; Data
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={generalTab === "system"}
                className={generalTab === "system" ? "settings-tab-btn active" : "settings-tab-btn"}
                onClick={() => setGeneralTab("system")}
              >
                System &amp; Tools
              </button>
            </div>
            <div className="adapted-view-surface">
              {generalTab === "prompts" && (
                <SettingsView
                  client={client}
                  models={models}
                  userProfile={userProfile}
                  onProfileUpdated={onSettingsProfileUpdated}
                />
              )}
              {generalTab === "profile" && (
                <ProfileView
                  client={client}
                  userProfile={userProfile}
                  activeSessionId={activeSessionId}
                  onProfileUpdated={(updated) => setUserProfile(updated)}
                  onOpenSettings={() => setGeneralTab("prompts")}
                  onWebLlmReset={onRefreshWebLlmStatus}
                />
              )}
              {generalTab === "skills" && <SkillsView client={client} />}
              {generalTab === "operations" && <OperationsView client={client} />}
              {generalTab === "system" && (
                <SystemView
                  client={client}
                  models={models}
                  health={health}
                  onOpenMcps={() => navigate("/settings/connectors")}
                  onRefreshHealth={onRefreshGlobals}
                />
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
