import { Code2, Globe, Sparkles, Terminal } from "lucide-react";

export interface WelcomeHeroProps {
  onSelectPrompt?: (prompt: string) => void;
  disabled?: boolean;
  title?: string;
  subtitle?: string;
  compact?: boolean;
}

const QUICK_PROMPTS = [
  {
    id: "workspace",
    label: "Review workspace changes",
    prompt: "Check git status and summarize recent changes in the active workspace.",
    icon: Code2,
  },
  {
    id: "research",
    label: "Research a topic",
    prompt: "Summarize the best practices for rootless Podman volume permissions on Fedora with SELinux.",
    icon: Globe,
  },
  {
    id: "system",
    label: "System health check",
    prompt: "Check disk usage and systemd user service status on this Fedora workstation.",
    icon: Terminal,
  },
];

export function WelcomeHero({
  onSelectPrompt,
  disabled = false,
  title = "What should we work on?",
  subtitle = "Local-first coding, research, and Fedora operator assistance. Read-only checks run automatically; writes and privileged actions pause for your approval.",
  compact = false,
}: WelcomeHeroProps) {
  return (
    <section
      className={`chat-welcome-hero ${compact ? "is-compact" : ""}`}
      aria-label="New chat welcome"
    >
      <span className="chat-welcome-mark" aria-hidden="true">
        <Sparkles size={compact ? 18 : 22} strokeWidth={1.9} />
      </span>
      <h1 className="chat-welcome-title">{title}</h1>
      {subtitle && <p className="chat-welcome-subtitle">{subtitle}</p>}
      {onSelectPrompt && (
        <div className="chat-welcome-chips" role="group" aria-label="Quick-start prompts">
          {QUICK_PROMPTS.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.id}
                type="button"
                className="chat-welcome-chip"
                disabled={disabled}
                onClick={() => onSelectPrompt(item.prompt)}
              >
                <Icon size={15} aria-hidden="true" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </div>
      )}
    </section>
  );
}
