import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "@web/styles.css";
import "@web/styles/tokens.css";
import "@web/styles/chat.css";
import "./webview.css";

import { AgentPanelApp } from "./AgentPanelApp";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AgentPanelApp />
  </StrictMode>,
);
