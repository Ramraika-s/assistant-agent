import type { ReactNode } from "react";

export interface SettingsBannerProps {
  tone: "ok" | "warn" | "err" | "neutral";
  role?: "status" | "alert";
  children: ReactNode;
}

export function SettingsBanner({ tone, role, children }: SettingsBannerProps) {
  const effectiveRole = role ?? (tone === "err" ? "alert" : "status");
  const cls = tone === "neutral" ? "settings-banner" : `settings-banner ${tone}`;
  return (
    <div className={cls} role={effectiveRole}>
      {children}
    </div>
  );
}
