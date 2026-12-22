import {
  Cpu,
  FileText,
  FolderGit2,
  Globe,
  Plug,
  Send,
  SlidersHorizontal,
  type LucideIcon,
} from "lucide-react";
import { NavLink, Outlet } from "react-router-dom";

interface SettingsNavItem {
  id: string;
  to: string;
  label: string;
  icon: LucideIcon;
}

const SETTINGS_NAV_ITEMS: ReadonlyArray<SettingsNavItem> = [
  { id: "models", to: "/settings/models", label: "Models & Providers", icon: Cpu },
  { id: "prompts", to: "/settings/prompts", label: "System Prompts", icon: FileText },
  { id: "workspace", to: "/settings/workspace", label: "Workspace & Sandbox", icon: FolderGit2 },
  { id: "connectors", to: "/settings/connectors", label: "Connectors & MCPs", icon: Plug },
  { id: "browser", to: "/settings/browser", label: "Browser Governance", icon: Globe },
  { id: "telegram", to: "/settings/telegram", label: "Telegram Remote", icon: Send },
  { id: "general", to: "/settings/general", label: "General & Data", icon: SlidersHorizontal },
];

export function SettingsShell() {
  return (
    <div className="settings-split-shell">
      <aside className="settings-split-rail" aria-label="Settings categories">
        <div className="settings-split-rail-heading">Settings</div>
        <nav className="settings-split-nav" aria-label="Settings sections navigation">
          {SETTINGS_NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.id}
                to={item.to}
                data-testid={`settings-nav-${item.id}`}
                className={({ isActive }) =>
                  isActive ? "settings-split-link active" : "settings-split-link"
                }
              >
                <Icon size={16} strokeWidth={1.85} aria-hidden="true" className="settings-split-icon" />
                <span className="settings-split-label">{item.label}</span>
              </NavLink>
            );
          })}
        </nav>
      </aside>

      <div className="settings-split-content">
        <Outlet />
      </div>
    </div>
  );
}
