import { Outlet } from "react-router-dom";

import { LeftRail, type LeftRailProps } from "./LeftRail";

export function AppShell(props: LeftRailProps) {
  return (
    <div className="obs-shell">
      <LeftRail {...props} />
      <main className="obs-main">
        <Outlet />
      </main>
    </div>
  );
}
