import type { ReactNode } from "react";
import { ArrowLeft } from "lucide-react";
import { Link } from "react-router-dom";

export interface SettingsTabItem<T extends string = string> {
  id: T;
  label: string;
  count?: number;
}

export interface SettingsLayoutProps<T extends string = string> {
  title: string;
  subtitle: string;
  backTo?: string;
  backLabel?: string;
  actions?: ReactNode;
  tabs?: Array<SettingsTabItem<T>>;
  activeTab?: T;
  onTabChange?: (tab: T) => void;
  tabsAriaLabel?: string;
  wide?: boolean;
  showBack?: boolean;
  children: ReactNode;
}

export function SettingsLayout<T extends string = string>({
  title,
  subtitle,
  backTo = "/settings/models",
  backLabel = "Settings",
  actions,
  tabs,
  activeTab,
  onTabChange,
  tabsAriaLabel = "Settings sections",
  wide = false,
  showBack = false,
  children,
}: SettingsLayoutProps<T>) {
  return (
    <div className={wide ? "settings-page-scroll settings-page-scroll-wide" : "settings-page-scroll"}>
      <div className={wide ? "settings-page-container settings-page-wide" : "settings-page-container"}>
        {showBack && (
          <Link to={backTo} className="page-breadcrumb">
            <ArrowLeft size={15} aria-hidden="true" />
            <span>{backLabel}</span>
          </Link>
        )}

        <header className="settings-page-header">
          <div className="settings-page-header-top">
            <div className="settings-page-title-block">
              <h1 className="settings-page-title">{title}</h1>
              <p className="settings-page-subtitle">{subtitle}</p>
            </div>
            {actions && <div className="settings-page-actions">{actions}</div>}
          </div>
        </header>

        {tabs && tabs.length > 0 && onTabChange && (
          <div className="settings-tabs-bar" role="tablist" aria-label={tabsAriaLabel}>
            {tabs.map((tab) => {
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  className={isActive ? "settings-underline-tab active" : "settings-underline-tab"}
                  onClick={() => onTabChange(tab.id)}
                >
                  <span>{tab.label}</span>
                  {typeof tab.count === "number" && (
                    <span className="settings-tab-count">{tab.count}</span>
                  )}
                </button>
              );
            })}
          </div>
        )}

        <div className="settings-stack">{children}</div>
      </div>
    </div>
  );
}
