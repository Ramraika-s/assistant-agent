import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "@assistant-agent/ui/styles/chat-base.css";
import "@assistant-agent/ui/styles/agent-ui.css";
import "./webview.css";

import { AgentPanelApp } from "./AgentPanelApp";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AgentPanelApp />
  </StrictMode>,
);
