import { useEffect, useMemo, useState } from "react";
import { Navigate, Route, Routes, useNavigate } from "react-router-dom";

import { AppShell } from "./components/layout/AppShell";
import { CommandPalette } from "./components/layout/CommandPalette";
import { useChatSession } from "./hooks/useChatSession";
import { DaemonApiClient } from "./lib/api";
import { ActivityPage } from "./pages/ActivityPage";
import { ChatPage } from "./pages/ChatPage";
import { BrowserSettingsPage } from "./pages/settings/BrowserSettingsPage";
import { ConnectorsSettingsPage } from "./pages/settings/ConnectorsSettingsPage";
import { GeneralSettingsPage } from "./pages/settings/GeneralSettingsPage";
import { ModelsSettingsPage } from "./pages/settings/ModelsSettingsPage";
import { PromptsSettingsPage } from "./pages/settings/PromptsSettingsPage";
import { TelegramSettingsPage } from "./pages/settings/TelegramSettingsPage";
import { WorkspaceSettingsPage } from "./pages/settings/WorkspaceSettingsPage";
import { SettingsShell } from "./components/settings/SettingsShell";

interface AppProps {
  client?: DaemonApiClient;
}

export function App({ client: injectedClient }: AppProps) {
  const client = useMemo(() => injectedClient ?? new DaemonApiClient(), [injectedClient]);
  const navigate = useNavigate();
  const chat = useChatSession(client);
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false);

  // Global Ctrl+K / Cmd+K shortcut for the Command Palette.
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setCommandPaletteOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const chatPageElement = (
    <ChatPage
      onSyncRouteSessionId={chat.handleSyncRouteSessionId}
      activeSessionId={chat.activeSessionId}
      activeSessionTitle={chat.activeSession?.title ?? null}
      activeSessionClientSource={chat.activeSession?.client_source}
      onRenameSession={chat.handleRenameSession}
      unavailableModelId={chat.unavailableModelId}
      sessionMode={chat.activeSessionMode}
      updatingMode={chat.updatingMode}
      onChangeSessionMode={chat.handleChangeSessionMode}
      codingMode={chat.activeCodingMode}
      updatingCodingMode={chat.updatingCodingMode}
      onChangeCodingMode={chat.handleChangeCodingMode}
      permissionMode={chat.activePermissionMode}
      updatingPermissionMode={chat.updatingPermissionMode}
      onChangePermissionMode={chat.handleChangePermissionMode}
      autoApplyEdits={chat.activeAutoApplyEdits}
      onChangeAutoApplyEdits={chat.handleChangeAutoApplyEdits}
      workspacePath={chat.activeWorkspacePath}
      workspaceExists={chat.activeSession?.workspace_exists ?? null}
      agentsMd={chat.agentsMd}
      workspaceWarnings={chat.workspaceSkillWarnings}
      onAttachFolder={() => void chat.handleAttachWorkspaceFolder()}
      onClearWorkspaceFolder={() => void chat.handleClearWorkspaceFolder()}
      onNewChat={chat.handleNewChat}
      checkpoints={chat.checkpoints}
      onRestoreCheckpoint={chat.handleRestoreCheckpoint}
      activeWorkspace={chat.activeWorkspacePath}
      onOpenWorkspace={() => navigate("/settings/workspace")}
      webLlmMainActive={chat.webLlmMainActive}
      onSelectWebLlmMain={chat.setWebLlmMainActive}
      pendingChanges={chat.pendingChanges}
      unreviewedFiles={chat.unreviewedFiles}
      sessionStagedChanges={chat.sessionStagedChanges}
      turnDiffSummaries={chat.turnDiffSummaries}
      changesBusy={chat.changesBusy}
      liveRunStartedAtMs={chat.liveRunStartedAtMs}
      onKeepChanges={chat.handleKeepChanges}
      onUndoChanges={chat.handleUndoChanges}
      onFetchChangeDiff={chat.handleFetchChangeDiff}
      onAcceptChange={chat.handleAcceptChange}
      onRevertChange={chat.handleRevertChange}
      onAcceptAllChanges={chat.handleAcceptAllChanges}
      onRevertAllChanges={chat.handleRevertAllChanges}
      messages={chat.messages}
      toolEvents={chat.toolEvents}
      pendingApprovals={chat.sessionPendingApprovals}
      models={chat.models}
      selectedProfile={chat.selectedProfile}
      onSelectProfile={chat.handleSelectProfile}
      reasoningEffort={chat.reasoningEffort}
      onChangeReasoningEffort={chat.handleChangeReasoningEffort}
      sending={chat.isCurrentSessionRunning}
      stopping={chat.stoppingRun}
      onStopRun={chat.handleStopRun}
      wsState={chat.wsState}
      liveStatusLabel={chat.liveStatusLabel}
      pauseHint={chat.pauseHint}
      onDismissPauseHint={() => chat.setPauseHint(null)}
      composerFocusNonce={chat.composerFocusNonce}
      localGpuBusyNotice={chat.localGpuBusyNotice}
      onDismissLocalBusyNotice={chat.dismissLocalBusyNotice}
      sameWorkspaceWarning={chat.sameWorkspaceWarning}
      onDismissSameWorkspaceWarning={chat.dismissSameWorkspaceWarning}
      restoredDraft={chat.restoredDraft}
      onJumpToSession={chat.handleJumpToSession}
      onFetchEditImpact={chat.handleFetchEditImpact}
      onEditMessage={chat.handleEditMessage}
      onRegenerateMessage={chat.handleRegenerateMessage}
      onBranchMessage={chat.handleBranchMessage}
      compacting={chat.compacting}
      contextUsage={chat.contextUsage}
      compactions={chat.compactions}
      compactionNotice={chat.compactionNotice}
      onDismissCompactionNotice={() => chat.setCompactionNotice(null)}
      onCompactSession={chat.handleCompactSession}
      liveContent={chat.liveContent}
      liveBrowserRun={chat.liveBrowserRun}
      browserRunBusy={chat.browserRunBusy}
      onContinueBrowserRun={chat.handleContinueBrowserRun}
      onTakeoverBrowserRun={chat.handleTakeoverBrowserRun}
      onDismissBrowserRun={() => chat.setLiveBrowserRun(null)}
      liveReasoning={chat.liveReasoning}
      liveToolTrace={chat.liveToolTrace}
      liveSubagentBatches={chat.liveSubagentBatches}
      persistedSubagentBatches={chat.persistedSubagentBatches}
      diagnosticError={chat.diagnosticError}
      onSendMessage={chat.handleSendMessage}
      onResolveApproval={chat.handleResolveApproval}
      onInspectVision={chat.handleInspectVision}
      onUploadImage={chat.handleUploadImage}
      onFetchAttachmentPreview={chat.handleFetchAttachmentPreview}
      workspaceAttachments={chat.workspaceAttachments}
      workspaceRepos={chat.workspaceRepos}
      onUploadWorkspaceFile={chat.handleUploadWorkspaceFile}
      onDeleteWorkspaceAttachment={chat.handleDeleteWorkspaceAttachment}
      onCloneWorkspaceRepo={chat.handleCloneWorkspaceRepo}
      onUnshallowWorkspaceRepo={chat.handleUnshallowWorkspaceRepo}
      onDetachWorkspaceRepo={chat.handleDetachWorkspaceRepo}
      onDeleteWorkspaceRepo={chat.handleDeleteWorkspaceRepo}
      availableSkills={chat.availableSkills}
      connectors={chat.connectors}
      slashCommands={chat.slashCommands}
      pinnedSkills={chat.activeSessionPinnedSkills}
      onUpdatePinnedSkills={chat.handleUpdatePinnedSkills}
      connectorWarnings={chat.connectorWarnings}
      onDismissConnectorWarnings={() => chat.setConnectorWarnings([])}
      webLlmStatus={chat.webLlmStatus}
      dismissedWebLlmAlerts={chat.dismissedWebLlmAlerts}
      onDismissWebLlmAlerts={chat.handleDismissWebLlmAlerts}
      onFocusWebLlm={chat.handleFocusWebLlm}
      onResumeWebLlm={chat.handleResumeWebLlm}
      onOpenBrowser={() => navigate("/settings/browser")}
    />
  );

  return (
    <>
      <Routes>
        <Route path="/" element={<Navigate to="/chat" replace />} />
        <Route
          element={
            <AppShell
              onNewChat={chat.handleNewChat}
              onSelectSession={chat.handleSelectSession}
              onRenameSession={chat.handleRenameSession}
              onDeleteSession={chat.handleDeleteSession}
              onRefresh={() => void chat.refreshGlobals()}
              onOpenCommandPalette={() => setCommandPaletteOpen(true)}
              activeRunSessionIds={chat.activeRunSessionIds}
            />
          }
        >
          <Route path="/chat" element={chatPageElement} />
          <Route path="/chat/:sessionId" element={chatPageElement} />
          <Route
            path="/activity"
            element={
              <ActivityPage
                client={client}
                onOpenSession={(sid) => chat.handleJumpToSession(sid)}
              />
            }
          />
          <Route path="/settings" element={<SettingsShell />}>
            <Route index element={<Navigate to="/settings/models" replace />} />
            <Route
              path="models"
              element={
                <ModelsSettingsPage
                  client={client}
                  models={chat.models}
                  health={chat.health}
                  userProfile={chat.userProfile}
                  webLlmStatus={chat.webLlmStatus}
                  onCloudChanged={() => void chat.refreshModels()}
                  onOpenBrowser={() => navigate("/settings/browser")}
                  onRefreshHealth={() => void chat.refreshGlobals()}
                  onWebLlmChanged={chat.applyWebLlmStatus}
                  onProfileUpdated={chat.applyProfileUpdated}
                  onOrchestratorSettingsChanged={chat.handleOrchestratorSettingsChanged}
                />
              }
            />
            <Route
              path="prompts"
              element={<PromptsSettingsPage client={client} />}
            />
            <Route
              path="workspace"
              element={
                <WorkspaceSettingsPage
                  client={client}
                  models={chat.models}
                  onCodingPolicyChanged={chat.handleCodingPolicyChanged}
                  onOpenModels={() => navigate("/settings/models")}
                />
              }
            />
            <Route
              path="connectors"
              element={
                <ConnectorsSettingsPage
                  client={client}
                  health={chat.health}
                  onMcpsChanged={() => {
                    void chat.refreshComposerCatalog();
                    void chat.refreshGlobals();
                  }}
                />
              }
            />
            <Route
              path="browser"
              element={
                <BrowserSettingsPage
                  client={client}
                  webLlmStatus={chat.webLlmStatus}
                  onWebLlmChanged={chat.applyWebLlmStatus}
                  onOpenModels={() => navigate("/settings/models")}
                />
              }
            />
            <Route
              path="telegram"
              element={
                <TelegramSettingsPage
                  client={client}
                  models={chat.models}
                  webLlmStatus={chat.webLlmStatus}
                />
              }
            />
            <Route
              path="general"
              element={
                <GeneralSettingsPage
                  client={client}
                  models={chat.models}
                  health={chat.health}
                  userProfile={chat.userProfile}
                  activeSessionId={chat.activeSessionId}
                  workspacePath={chat.activeWorkspacePath}
                  workspaceTrusted={chat.activeWorkspaceTrusted}
                  onProfileUpdated={chat.applyProfileUpdated}
                  onLocalProfileUpdated={(updated) => chat.setUserProfile(updated)}
                  onWebLlmReset={() => void chat.refreshWebLlmStatus()}
                  onOpenConnectors={() => navigate("/settings/connectors")}
                  onOpenPrompts={() => navigate("/settings/prompts")}
                  onRefreshHealth={() => void chat.refreshGlobals()}
                />
              }
            />
            <Route path="*" element={<Navigate to="/settings/models" replace />} />
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/chat" replace />} />
      </Routes>

      <CommandPalette
        open={commandPaletteOpen}
        onClose={() => setCommandPaletteOpen(false)}
        onNewChat={chat.handleNewChat}
        onSelectSession={chat.handleSelectSession}
        activeSessionId={chat.activeSessionId}
        selectedProfile={chat.selectedProfile}
        onSelectProfile={chat.handleSelectProfile}
        codingMode={chat.activeCodingMode}
        onChangeCodingMode={chat.handleChangeCodingMode}
        permissionMode={chat.activePermissionMode}
        onChangePermissionMode={chat.handleChangePermissionMode}
        autoApplyEdits={chat.activeAutoApplyEdits}
        onChangeAutoApplyEdits={chat.handleChangeAutoApplyEdits}
        onCompactSession={chat.handleCompactSession}
        onAttachFolder={chat.handleAttachWorkspaceFolder}
        chatBusy={chat.isCurrentSessionRunning}
      />
    </>
  );
}
