import { useEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";

import { BrowserView } from "../components/BrowserView";
import { OperationsView } from "../components/OperationsView";
import { ProfileView } from "../components/ProfileView";
import { SettingsView } from "../components/SettingsView";
import { SkillsView } from "../components/SkillsView";
import { SystemView } from "../components/SystemView";
import type { DaemonApiClient } from "../lib/api";
import { useAppStore } from "../store/useAppStore";
import type {
  CodingPolicyResponse,
  UserProfileResponse,
  WebLlmStatusResponse,
} from "../types";
import { ConnectorsSettingsPage } from "./settings/ConnectorsSettingsPage";
import { ModelsSettingsPage } from "./settings/ModelsSettingsPage";
import { WorkspaceSettingsPage } from "./settings/WorkspaceSettingsPage";

export type SettingsSectionKey = "models" | "workspace" | "connectors" | "browser" | "general";

const SECTION_META: Record<Extract<SettingsSectionKey, "browser" | "general">, { title: string; subtitle: string }> = {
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

  const [generalTab, setGeneralTab] = useState<GeneralTab>("prompts");

  useEffect(() => {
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

  if (section === "models") {
    return (
      <ModelsSettingsPage
        client={client}
        models={models}
        health={health}
        userProfile={userProfile}
        webLlmStatus={webLlmStatus}
        onCloudChanged={onRefreshModels}
        onOpenBrowser={() => navigate("/settings/browser")}
        onRefreshHealth={onRefreshGlobals}
        onWebLlmChanged={onApplyWebLlmStatus}
        onProfileUpdated={onSettingsProfileUpdated}
        onOrchestratorSettingsChanged={onOrchestratorSettingsChanged}
      />
    );
  }

  if (section === "workspace") {
    return (
      <WorkspaceSettingsPage
        client={client}
        models={models}
        onCodingPolicyChanged={onCodingPolicyChanged}
        onOpenModels={() => navigate("/settings/models")}
      />
    );
  }

  if (section === "connectors") {
    return (
      <ConnectorsSettingsPage
        client={client}
        health={health}
        onMcpsChanged={() => {
          onRefreshComposerCatalog();
          onRefreshGlobals();
        }}
      />
    );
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
