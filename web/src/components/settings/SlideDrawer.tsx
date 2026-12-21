import { useEffect, useId, type ReactNode } from "react";
import { X } from "lucide-react";

export interface SlideDrawerProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  subtitle?: ReactNode;
  ariaLabel?: string;
  width?: "md" | "lg" | "xl";
  headerActions?: ReactNode;
  footer?: ReactNode;
  children: ReactNode;
}

export function SlideDrawer({
  open,
  onClose,
  title,
  subtitle,
  ariaLabel,
  width = "lg",
  headerActions,
  footer,
  children,
}: SlideDrawerProps) {
  const titleId = useId();

  useEffect(() => {
    if (!open) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open, onClose]);

  if (!open) {
    return null;
  }

  return (
    <div
      className="slide-drawer-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        className={`slide-drawer-panel slide-drawer-${width}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={ariaLabel ? undefined : titleId}
        aria-label={ariaLabel}
      >
        <div className="slide-drawer-header">
          <div className="slide-drawer-heading">
            <h2 id={titleId} className="slide-drawer-title">
              {title}
            </h2>
            {subtitle && <p className="slide-drawer-subtitle">{subtitle}</p>}
          </div>
          <div className="slide-drawer-header-actions">
            {headerActions}
            <button
              type="button"
              className="slide-drawer-close-btn"
              onClick={onClose}
              aria-label="Close drawer"
            >
              <X size={16} aria-hidden="true" />
            </button>
          </div>
        </div>

        <div className="slide-drawer-body">{children}</div>

        {footer && <div className="slide-drawer-footer">{footer}</div>}
      </div>
    </div>
  );
}
