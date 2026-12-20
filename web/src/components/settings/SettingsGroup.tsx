import type { ReactNode } from "react";

export interface SettingsGroupProps {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  ariaLabel?: string;
  children: ReactNode;
}

export function SettingsGroup({
  title,
  description,
  actions,
  ariaLabel,
  children,
}: SettingsGroupProps) {
  return (
    <section
      className="settings-group"
      aria-label={ariaLabel ?? (typeof title === "string" ? title : undefined)}
    >
      <div className="settings-group-header">
        <div className="settings-group-heading">
          <h2 className="settings-group-title">{title}</h2>
          {description && <p className="settings-group-desc">{description}</p>}
        </div>
        {actions && <div className="settings-group-actions">{actions}</div>}
      </div>
      <div className="settings-group-body">{children}</div>
    </section>
  );
}
