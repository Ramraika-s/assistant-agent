export * from "./types";

export { useSpeechRecognition } from "./hooks/useSpeechRecognition";
export type {
  BrowserSpeechRecognitionConstructor,
  BrowserSpeechRecognitionInstance,
  UseSpeechRecognitionOptions,
  UseSpeechRecognitionResult,
} from "./hooks/useSpeechRecognition";

export { ApprovalDeck } from "./components/ApprovalDeck";
export type { ResolveApprovalOptions } from "./components/ApprovalDeck";
export {
  ComposerAutocomplete,
  detectActiveTrigger,
  extractInlineFileConnectors,
} from "./components/ComposerAutocomplete";
export type { ActiveTrigger, AutocompleteOption } from "./components/ComposerAutocomplete";
export { DraftApprovalPreview, isDraftPreviewTool } from "./components/DraftApprovalPreview";
export { MarkdownContent, sanitizeHref } from "./components/MarkdownContent";
export type { MarkdownContentProps } from "./components/MarkdownContent";
export {
  AssistantMessageActions,
  StoppedBadge,
  UserMessageActions,
  UserMessageEditor,
} from "./components/MessageActions";
export type {
  AssistantMessageActionsProps,
  UserMessageActionsProps,
} from "./components/MessageActions";
export { PendingChangesCard } from "./components/PendingChangesCard";
export { PolicyBadge } from "./components/PolicyBadge";
export {
  normalizeLiveSubagentBatches,
  SubagentBatchPanel,
} from "./components/SubagentBatchPanel";
export { ThinkingDropdown } from "./components/ThinkingDropdown";
export { ToolCallsDropdown } from "./components/ToolCallsDropdown";
export {
  AgentsMdPill,
  deduplicateWorkspaceWarnings,
  getWorkspaceWarningsFingerprint,
  SkillSourceBadge,
  WorkspaceWarningsBanner,
} from "./components/WorkspaceContextBadges";
export type {
  AgentsMdPillProps,
  SkillSourceBadgeProps,
  WorkspaceWarningsBannerProps,
} from "./components/WorkspaceContextBadges";

export { ApprovalCard } from "./components/chat/ApprovalCard";
export type { ApprovalCardProps } from "./components/chat/ApprovalCard";
export { ChatComposer } from "./components/chat/ChatComposer";
export type { ChatComposerProps, ExtraSlashCommand } from "./components/chat/ChatComposer";
export {
  findConcurrentWorkspaceRun,
  LocalLaneBusyBanner,
  normalizeWorkspacePath,
  SameWorkspaceWarningBanner,
} from "./components/chat/ConcurrencyNotices";
export type {
  LocalLaneBusyBannerProps,
  SameWorkspaceWarningBannerProps,
} from "./components/chat/ConcurrencyNotices";
export {
  appendReasoningDelta,
  buildTimelineEntries,
  detectWebLlmMention,
  extractConsultProviderBadge,
  formatSizeShort,
  formatTokenShort,
  getModelThinkingOptions,
  getThinkingOptions,
  getWebLlmAlertFingerprint,
  mergeBatchLists,
  normalizeSessionReasoningEffort,
  normalizeToolName,
  parseJsonSafe,
  readBlobAsBase64,
  REASONING_EFFORT_PILL_LABELS,
  reconcileThinkingLevel,
  THINKING_OPTION_LABELS,
  WEB_LLM_AUTOCOMPLETE_CONNECTORS,
} from "./components/chat/chatUtils";
export type { ConsultProviderBadge, TimelineEntry } from "./components/chat/chatUtils";
export {
  getPermissionMeta,
  LocalPermissionsPopover,
} from "./components/chat/LocalPermissionsPopover";
export type { LocalPermissionsPopoverProps } from "./components/chat/LocalPermissionsPopover";
export { CompactionDivider, MessageItem } from "./components/chat/MessageItem";
export type { MessageItemProps } from "./components/chat/MessageItem";
export { MessageList } from "./components/chat/MessageList";
export type { MessageListProps } from "./components/chat/MessageList";
export { ModelPickerPopover } from "./components/chat/ModelPickerPopover";
export type { ModelPickerPopoverProps } from "./components/chat/ModelPickerPopover";
export { ToolStepGroup } from "./components/chat/ToolStepGroup";
export type { ToolStepGroupProps } from "./components/chat/ToolStepGroup";
export { TurnCheckpointBar } from "./components/chat/TurnCheckpointBar";
export type {
  CheckpointRestoreResult,
  TurnCheckpointBarProps,
} from "./components/chat/TurnCheckpointBar";
export { ChangedFilesTray } from "./components/chat/ChangedFilesTray";
export type { ChangedFilesTrayProps, TrayFileItem } from "./components/chat/ChangedFilesTray";
export { FileDiffDrawer } from "./components/chat/FileDiffDrawer";
export type {
  FileDiffDrawerFileRef,
  FileDiffDrawerProps,
} from "./components/chat/FileDiffDrawer";
export { TurnChangesSummary } from "./components/chat/TurnChangesSummary";
export type { TurnChangesSummaryProps } from "./components/chat/TurnChangesSummary";
export { formatTurnDuration, TurnDurationBadge } from "./components/chat/TurnDurationBadge";
export type { TurnDurationBadgeProps } from "./components/chat/TurnDurationBadge";
export { WelcomeHero } from "./components/chat/WelcomeHero";
export type { WelcomeHeroProps } from "./components/chat/WelcomeHero";
