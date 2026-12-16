import { useState, type FormEvent } from "react";

import { DaemonApiError } from "../lib/api";
import type { VisionInspectResponse } from "../types";

export const DEFAULT_VISION_PROMPT = "Describe what is visible in this image concisely.";
export const CAPTURE_AND_INSPECT_PROMPT =
  "Take an active window screenshot and inspect it with the local vision model.";

interface VisionInspectPanelProps {
  onInspectVision: (path: string, prompt?: string) => Promise<VisionInspectResponse>;
  onPrefillComposer: (text: string) => void;
  onClose: () => void;
}

export function VisionInspectPanel({
  onInspectVision,
  onPrefillComposer,
  onClose,
}: VisionInspectPanelProps) {
  const [imagePath, setImagePath] = useState("");
  const [prompt, setPrompt] = useState("");
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<VisionInspectResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    const cleanPath = imagePath.trim();
    if (!cleanPath || running) {
      return;
    }
    setRunning(true);
    setErrorMsg(null);
    setResult(null);
    try {
      const resp = await onInspectVision(cleanPath, prompt.trim() || DEFAULT_VISION_PROMPT);
      setResult(resp);
    } catch (err) {
      if (err instanceof DaemonApiError) {
        if (err.isLlmUnavailable) {
          setErrorMsg(`Local LLM unavailable (HTTP 503): ${err.detail}`);
        } else if (err.status === 403) {
          setErrorMsg(`Policy denied (HTTP 403): ${err.detail}`);
        } else {
          setErrorMsg(`HTTP ${err.status}: ${err.detail}`);
        }
      } else {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setRunning(false);
    }
  };

  return (
    <section className="vision-panel" aria-label="Local Vision Inspector">
      <div className="vision-panel-header">
        <span className="section-heading">Local Vision Inspect (Qwen3.5-9B)</span>
        <div className="vision-header-actions">
          <button
            type="button"
            className="btn-ghost btn-xs"
            onClick={() => onPrefillComposer(CAPTURE_AND_INSPECT_PROMPT)}
          >
            Capture &amp; Inspect Screen
          </button>
          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-label="Close Vision Inspector"
            onClick={onClose}
          >
            Close
          </button>
        </div>
      </div>

      <form className="vision-form" onSubmit={(e) => void handleSubmit(e)}>
        <div className="vision-field">
          <label className="field-label" htmlFor="vision-image-path">
            Local Image Path
          </label>
          <input
            id="vision-image-path"
            name="vision_image_path"
            type="text"
            className="text-input"
            placeholder="runtime/screenshots/shot.png or ~/Desktop/image.png"
            value={imagePath}
            onChange={(e) => setImagePath(e.target.value)}
            disabled={running}
          />
        </div>

        <div className="vision-field">
          <label className="field-label" htmlFor="vision-prompt-input">
            Prompt (optional)
          </label>
          <input
            id="vision-prompt-input"
            name="vision_prompt"
            type="text"
            className="text-input"
            placeholder={DEFAULT_VISION_PROMPT}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            disabled={running}
          />
        </div>

        <div className="vision-submit-row">
          <button
            type="submit"
            className="btn-primary"
            disabled={running || !imagePath.trim()}
          >
            {running ? "Inspecting..." : "Run Local Vision"}
          </button>
        </div>
      </form>

      {errorMsg && (
        <div className="vision-notice vision-error" role="status">
          {errorMsg}
        </div>
      )}

      {result && result.status === "approval_required" && (
        <div className="vision-notice vision-approval" role="status">
          <strong>Approval Required ({result.policy_tier}):</strong>{" "}
          {result.message ?? `Elevated path ${result.path} requires approval.`} (
          {result.mime_type}, {result.size_bytes} bytes)
        </div>
      )}

      {result && result.status !== "approval_required" && (
        <div className="vision-result" role="status">
          <div className="vision-meta">
            <span>Profile: {result.model_profile ?? "vision"}</span>
            <span>
              {result.mime_type} · {result.size_bytes} bytes
            </span>
          </div>
          {result.analysis && <div className="msg-body">{result.analysis}</div>}
          {result.message && !result.analysis && <div className="msg-body">{result.message}</div>}
        </div>
      )}
    </section>
  );
}
