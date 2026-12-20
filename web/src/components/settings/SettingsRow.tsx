import type { ReactNode } from "react";

export interface SettingsRowProps {
  label: ReactNode;
  htmlFor?: string;
  description?: ReactNode;
  children: ReactNode;
}

export function SettingsRow({ label, htmlFor, description, children }: SettingsRowProps) {
  return (
    <div className="settings-row">
      <div className="settings-row-info">
        {htmlFor ? (
          <label className="settings-row-label" htmlFor={htmlFor}>
            {label}
          </label>
        ) : (
          <div className="settings-row-label">{label}</div>
        )}
        {description && <div className="settings-row-desc">{description}</div>}
      </div>
      <div className="settings-row-control">{children}</div>
    </div>
  );
}
