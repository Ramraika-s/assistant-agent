interface PolicyBadgeProps {
  tier: string;
  decision?: string | null;
}

export function PolicyBadge({ tier, decision }: PolicyBadgeProps) {
  if (decision === "deny" || decision === "denied") {
    return <span className="badge badge-denied">Denied</span>;
  }
  switch (tier) {
    case "tier_0_read_only":
      return <span className="badge badge-tier0">Tier 0 Read-Only</span>;
    case "tier_1_local_write":
      return <span className="badge badge-tier1">Tier 1 Local Write</span>;
    case "tier_1_network":
      return <span className="badge badge-tier1">Tier 1 · Network</span>;
    case "tier_2_privileged":
      return <span className="badge badge-tier2">Tier 2 Privileged / pkexec</span>;
    default:
      return <span className="badge badge-neutral">{tier || "Unknown"}</span>;
  }
}
