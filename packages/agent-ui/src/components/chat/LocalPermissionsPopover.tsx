import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Lock, Shield, ShieldAlert } from "lucide-react";

import type { PermissionMode } from "../../types";
import { usePopoverClamp } from "../../hooks/usePopoverClamp";

export interface LocalPermissionsPopoverProps {
  permissionMode: PermissionMode;
  onChangePermissionMode?: (mode: PermissionMode) => Promise<void> | void;
  autoApplyEdits: boolean;
  onChangeAutoApplyEdits?: (enabled: boolean) => Promise<void> | void;
  restrictAutoApply?: boolean;
  disabled?: boolean;
  updating?: boolean;
}

interface PermissionOptionMeta {
  mode: PermissionMode;
  label: string;
  description: string;
  Icon: typeof Lock;
}

const PERMISSION_OPTIONS: PermissionOptionMeta[] = [
  {
    mode: "request_review",
    label: "Request Review",
    description:
      "Run commands in sandbox; ask before file edits & sensitive operations.",
    Icon: Lock,
  },
  {
    mode: "auto",
    label: "Auto",
    description:
      "Automatically run safe commands and scoped folder edits in sandbox.",
    Icon: Shield,
  },
  {
    mode: "turbo",
    label: "Turbo",
    description:
      "Auto-approve commands & edits in scope (bwrap, Protected Blocklist & Tier 2/3 still enforced).",
    Icon: ShieldAlert,
  },
];

export function getPermissionMeta(mode: PermissionMode): PermissionOptionMeta {
  return (
    PERMISSION_OPTIONS.find((opt) => opt.mode === mode) ?? PERMISSION_OPTIONS[0]
  );
}

export function LocalPermissionsPopover({
  permissionMode,
  onChangePermissionMode,
  autoApplyEdits,
  onChangeAutoApplyEdits,
  restrictAutoApply = false,
  disabled = false,
  updating = false,
}: LocalPermissionsPopoverProps) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  const activeMeta = getPermissionMeta(permissionMode);
  const ActiveIcon = activeMeta.Icon;
  const isTurboLocked = permissionMode === "turbo" && !restrictAutoApply;
  const effectiveAutoApply = restrictAutoApply ? false : isTurboLocked ? true : autoApplyEdits;
  const isSwitchDisabled = updating || disabled || restrictAutoApply || isTurboLocked;

  usePopoverClamp(popoverRef, open, [permissionMode]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onDocMouseDown = (event: MouseEvent) => {
      if (
        containerRef.current &&
        !containerRef.current.contains(event.target as Node)
      ) {
        setOpen(false);
      }
    };
    const onDocKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDocMouseDown);
    document.addEventListener("keydown", onDocKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocMouseDown);
      document.removeEventListener("keydown", onDocKeyDown);
    };
  }, [open]);

  const handleSelectMode = (mode: PermissionMode) => {
    if (updating || disabled) {
      return;
    }
    void onChangePermissionMode?.(mode);
  };

  return (
    <div className="agent-perms-wrap" ref={containerRef}>
      <button
        ref={triggerRef}
        id="agent-local-permissions-trigger"
        type="button"
        className={`agent-perms-trigger is-${permissionMode}`}
        aria-label={`Local Permissions: ${activeMeta.label}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        disabled={disabled || updating}
        onClick={() => setOpen((prev) => !prev)}
      >
        <ActiveIcon size={13} aria-hidden="true" />
        <span className="agent-perms-trigger-label">{activeMeta.label}</span>
        <ChevronDown size={12} aria-hidden="true" />
      </button>

      {open && (
        <div
          ref={popoverRef}
          className="agent-perms-popover agent-popover-clamped"
          role="dialog"
          aria-label="Local Permissions"
        >
          <div className="agent-perms-header">Local Permissions</div>
          <div className="agent-perms-options" role="radiogroup" aria-label="Permission mode">
            {PERMISSION_OPTIONS.map((opt) => {
              const Icon = opt.Icon;
              const isSelected = opt.mode === permissionMode;
              return (
                <button
                  key={opt.mode}
                  type="button"
                  role="radio"
                  aria-checked={isSelected}
                  data-permission-mode={opt.mode}
                  className={`agent-perms-option ${isSelected ? "is-selected" : ""} is-${opt.mode}`}
                  disabled={updating}
                  onClick={() => handleSelectMode(opt.mode)}
                >
                  <span className="agent-perms-option-icon" aria-hidden="true">
                    <Icon size={15} />
                  </span>
                  <span className="agent-perms-option-text">
                    <span className="agent-perms-option-title">{opt.label}</span>
                    <span className="agent-perms-option-desc">
                      {opt.description}
                    </span>
                  </span>
                  {isSelected && (
                    <span className="agent-perms-check" aria-hidden="true">
                      <Check size={14} />
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          <div className="agent-perms-divider" role="separator" />

          <div className="agent-perms-toggle-row">
            <div className="agent-perms-toggle-text">
              <span className="agent-perms-toggle-title">
                Auto-apply file edits
              </span>
              <span className="agent-perms-toggle-desc">
                {restrictAutoApply
                  ? "Trust this workspace to enable auto-applied edits"
                  : isTurboLocked
                    ? "Always on in Turbo · 1-click Turn Checkpoints"
                    : "Write edits directly with 1-click Turn Undo checkpoint"}
              </span>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={effectiveAutoApply}
              aria-label="Auto-apply file edits"
              className={`agent-switch ${effectiveAutoApply ? "is-on" : ""} ${isTurboLocked ? "is-locked" : ""}`}
              disabled={isSwitchDisabled}
              onClick={() => {
                if (restrictAutoApply || isTurboLocked) {
                  return;
                }
                void onChangeAutoApplyEdits?.(!autoApplyEdits);
              }}
            >
              <span className="agent-switch-thumb" aria-hidden="true" />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
