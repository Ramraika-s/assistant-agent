import { useState } from "react";

import { OperationsView } from "../../components/OperationsView";
import { ProfileView } from "../../components/ProfileView";
import { SettingsLayout, type SettingsTabItem } from "../../components/settings/SettingsLayout";
import { SettingsView } from "../../components/SettingsView";
import { SkillsView } from "../../components/SkillsView";
import { SystemView } from "../../components/SystemView";
import { DaemonApiClient } from "../../lib/api";
import type {
  HealthResponse,
  ModelProfileSummary,
  UserProfileResponse,
} from "../../types";

export type GeneralSettingsTab = "defaults" | "profile" | "skills" | "operations" | "system";

export interface GeneralSettingsPageProps {
  client: DaemonApiClient;
  models: ModelProfileSummary[];
  health: HealthResponse | null;
  userProfile: UserProfileResponse | null;
  activeSessionId: string | null;
  workspacePath?: string | null;
  workspaceTrusted?: boolean;
  initialTab?: GeneralSettingsTab;
  onProfileUpdated: (updated: UserProfileResponse) => void;
  onLocalProfileUpdated?: (updated: UserProfileResponse) => void;
  onWebLlmReset?: () => void;
  onOpenConnectors?: () => void;
  onOpenPrompts?: () => void;
  onRefreshHealth?: () => void;
}

const GENERAL_TABS: Array<SettingsTabItem<GeneralSettingsTab>> = [
  { id: "defaults", label: "Defaults" },
  { id: "profile", label: "Profile & Memory" },
  { id: "skills", label: "Skills" },
  { id: "operations", label: "Operations & Data" },
  { id: "system", label: "System & Tools" },
];

export function GeneralSettingsPage({
  client,
  models,
  health,
  userProfile,
  activeSessionId,
  workspacePath = null,
  workspaceTrusted,
  initialTab = "defaults",
  onProfileUpdated,
  onLocalProfileUpdated,
  onWebLlmReset,
  onOpenConnectors,
  onOpenPrompts,
  onRefreshHealth,
}: GeneralSettingsPageProps) {
  const [activeTab, setActiveTab] = useState<GeneralSettingsTab>(initialTab);

  return (
    <SettingsLayout
      title="General & Data"
      subtitle="Defaults, Send PIN, memory, local skills, data vault, backups, and diagnostics."
      tabs={GENERAL_TABS}
      activeTab={activeTab}
      onTabChange={setActiveTab}
      tabsAriaLabel="General sections"
    >
      {activeTab === "defaults" && (
        <SettingsView
          client={client}
          models={models}
          userProfile={userProfile}
          onProfileUpdated={onProfileUpdated}
          onOpenPrompts={onOpenPrompts}
        />
      )}
      {activeTab === "profile" && (
        <ProfileView
          client={client}
          userProfile={userProfile}
          activeSessionId={activeSessionId}
          onProfileUpdated={(updated) => (onLocalProfileUpdated ?? onProfileUpdated)(updated)}
          onOpenSettings={() => setActiveTab("defaults")}
          onWebLlmReset={onWebLlmReset}
        />
      )}
      {activeTab === "skills" && (
        <SkillsView
          client={client}
          workspacePath={workspacePath}
          workspaceTrusted={workspaceTrusted}
        />
      )}
      {activeTab === "operations" && <OperationsView client={client} />}
      {activeTab === "system" && (
        <SystemView
          client={client}
          models={models}
          health={health}
          onOpenMcps={onOpenConnectors}
          onRefreshHealth={onRefreshHealth}
        />
      )}
    </SettingsLayout>
  );
}
