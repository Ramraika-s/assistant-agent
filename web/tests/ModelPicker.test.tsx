import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ModelPicker } from "../src/components/ModelPicker";
import type { ModelProfileSummary } from "../src/types";

const BASE_DEFAULTS = {
  temperature: 0.7,
  top_p: 0.9,
  top_k: 40,
  min_p: 0.0,
  repeat_penalty: 1.0,
  presence_penalty: 0.0,
  reasoning_effort: null,
  enable_thinking: null,
};

const TEST_MODELS: ModelProfileSummary[] = [
  {
    ...BASE_DEFAULTS,
    name: "primary",
    model: "gpt-oss-20b",
    display_name: "GPT-OSS",
    parameter_size: "20B",
    short_label: "GPT-OSS (20B)",
    supports_vision: false,
    is_cloud: false,
    hidden_in_selector: false,
  },
  {
    ...BASE_DEFAULTS,
    name: "primary_deep",
    model: "gpt-oss-20b",
    display_name: "GPT-OSS Deep",
    parameter_size: "20B",
    short_label: "GPT-OSS Deep",
    supports_vision: false,
    is_cloud: false,
    hidden_in_selector: true,
  },
  {
    ...BASE_DEFAULTS,
    name: "vision",
    model: "qwen3.5-9b",
    display_name: "Qwen 3.5",
    parameter_size: "9B",
    short_label: "Qwen 3.5 (9B)",
    supports_vision: true,
    is_cloud: false,
    hidden_in_selector: false,
  },
  {
    ...BASE_DEFAULTS,
    name: "cloud:openrouter:free-router",
    model: "openrouter/free",
    display_name: "OpenRouter Free Auto",
    short_label: "OpenRouter Free Auto",
    is_cloud: true,
    provider_id: "openrouter",
    pool: "free",
    health_status: "healthy",
    capability: "text",
    quality_score: 99,
    is_meta_router: true,
    provider_may_log: false,
    deprecated: false,
  },
  {
    ...BASE_DEFAULTS,
    name: "cloud:openrouter:mid-free",
    model: "mistralai/mistral-small:free",
    display_name: "Mistral Small Free",
    short_label: "Mistral Small Free",
    is_cloud: true,
    provider_id: "openrouter",
    pool: "free",
    health_status: "healthy",
    capability: "text",
    quality_score: 74,
    is_meta_router: false,
    provider_may_log: true,
    deprecated: false,
  },
  {
    ...BASE_DEFAULTS,
    name: "cloud:nvidia_nim:llama-70b",
    model: "meta/llama-3.3-70b-instruct",
    display_name: "Llama 3.3 70B",
    short_label: "Llama 3.3 70B",
    is_cloud: true,
    provider_id: "nvidia_nim",
    pool: "free",
    health_status: "rate_limited",
    capability: "text",
    quality_score: 91,
    effective_quality_score: 88,
    supports_reasoning: true,
    is_meta_router: false,
    provider_may_log: false,
    deprecated: false,
  },
  {
    ...BASE_DEFAULTS,
    name: "cloud:openrouter:qwen-vl",
    model: "qwen/qwen2.5-vl-32b:free",
    display_name: "Qwen 2.5 VL 32B",
    short_label: "Qwen 2.5 VL 32B",
    is_cloud: true,
    provider_id: "openrouter",
    pool: "free",
    health_status: "healthy",
    supports_vision: true,
    capability: "text+vision",
    quality_score: 85,
    is_meta_router: false,
    provider_may_log: true,
    deprecated: false,
  },
  {
    ...BASE_DEFAULTS,
    name: "cloud:openrouter:deprecated-old",
    model: "legacy/old-model:free",
    display_name: "Deprecated Old Model",
    short_label: "Deprecated Old Model",
    is_cloud: true,
    provider_id: "openrouter",
    pool: "free",
    health_status: "healthy",
    capability: "text",
    quality_score: 60,
    deprecated: true,
  },
  {
    ...BASE_DEFAULTS,
    name: "cloud:anthropic:claude-sonnet",
    model: "claude-sonnet-4-5",
    display_name: "Claude Sonnet 4.5",
    short_label: "Claude Sonnet 4.5",
    is_cloud: true,
    provider_id: "anthropic",
    pool: "paid",
    health_status: "healthy",
    supports_vision: true,
    capability: "text+vision",
    quality_score: 96,
    is_meta_router: false,
    provider_may_log: false,
    deprecated: false,
  },
];

describe("ModelPicker — Searchable Grouped Local/Cloud Picker", () => {
  it("groups Local, Cloud Free (sorted by quality with meta-routers at bottom), and Cloud Paid while excluding deprecated & hidden", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();

    render(
      <ModelPicker
        models={TEST_MODELS}
        selectedProfile="primary"
        onSelectProfile={onSelect}
      />,
    );

    const trigger = screen.getByRole("button", { name: "Active model selector" });
    expect(trigger).toHaveTextContent("GPT-OSS (20B)");
    expect(trigger).toHaveTextContent("Local");

    await user.click(trigger);

    const search = screen.getByPlaceholderText(/Search models/i);
    expect(search).toHaveAttribute("id", "console-model-picker-search");
    expect(search).toHaveAttribute("name", "console_model_picker_search");
    expect(search).toHaveFocus();

    const listbox = screen.getByRole("listbox", { name: "Available models" });
    expect(within(listbox).queryByText("GPT-OSS Deep")).not.toBeInTheDocument();
    expect(within(listbox).queryByText("Deprecated Old Model")).not.toBeInTheDocument();

    const localGroup = within(listbox).getByRole("group", { name: "Local Models" });
    expect(within(localGroup).getAllByRole("option").map((o) => o.dataset.modelName)).toEqual([
      "primary",
      "vision",
    ]);

    const freeGroup = within(listbox).getByRole("group", { name: "Cloud Models — Free" });
    // Sorted: Llama (Q91) -> Qwen VL (Q85) -> Mistral (Q74) -> OpenRouter Auto meta-router (bottom despite Q99)
    expect(within(freeGroup).getAllByRole("option").map((o) => o.dataset.modelName)).toEqual([
      "cloud:nvidia_nim:llama-70b",
      "cloud:openrouter:qwen-vl",
      "cloud:openrouter:mid-free",
      "cloud:openrouter:free-router",
    ]);

    // Check badges
    expect(within(freeGroup).getAllByText("May Log")).toHaveLength(2);
    expect(within(freeGroup).getByText("Q88")).toBeInTheDocument();
    expect(within(freeGroup).getByText("Reasoning")).toBeInTheDocument();
    expect(within(freeGroup).getByText("Meta-Router")).toBeInTheDocument();
    expect(within(freeGroup).getByText("Vision")).toBeInTheDocument();

    const paidGroup = within(listbox).getByRole("group", { name: "Cloud Models — Paid" });
    expect(within(paidGroup).getAllByRole("option").map((o) => o.dataset.modelName)).toEqual([
      "cloud:anthropic:claude-sonnet",
    ]);
  });

  it("filters instantly by query across name, provider, capability, and pool", async () => {
    const user = userEvent.setup();
    render(
      <ModelPicker
        models={TEST_MODELS}
        selectedProfile="primary"
        onSelectProfile={vi.fn()}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Active model selector" }));
    const search = screen.getByPlaceholderText(/Search models/i);

    await user.type(search, "vision");
    const options = screen.getAllByRole("option");
    expect(options.map((o) => o.dataset.modelName)).toEqual([
      "vision",
      "cloud:openrouter:qwen-vl",
      "cloud:anthropic:claude-sonnet",
    ]);

    await user.clear(search);
    await user.type(search, "nvidia_nim");
    expect(screen.getAllByRole("option").map((o) => o.dataset.modelName)).toEqual([
      "cloud:nvidia_nim:llama-70b",
    ]);

    await user.clear(search);
    await user.type(search, "paid");
    expect(screen.getAllByRole("option").map((o) => o.dataset.modelName)).toEqual([
      "cloud:anthropic:claude-sonnet",
    ]);
  });

  it("supports keyboard navigation (ArrowDown, Enter, Escape) and click-outside close", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();

    render(
      <div>
        <button type="button">Outside</button>
        <ModelPicker
          models={TEST_MODELS}
          selectedProfile="primary"
          onSelectProfile={onSelect}
        />
      </div>,
    );

    const trigger = screen.getByRole("button", { name: "Active model selector" });
    await user.click(trigger);

    // Highlight starts at "primary" (index 0); ArrowDown moves to "vision" (index 1); Enter selects
    await user.keyboard("{ArrowDown}{Enter}");
    expect(onSelect).toHaveBeenCalledWith("vision");
    expect(screen.queryByRole("listbox", { name: "Available models" })).not.toBeInTheDocument();

    // Re-open, type query, and press Escape -> closes and clears search query
    await user.click(trigger);
    expect(screen.getByRole("listbox", { name: "Available models" })).toBeInTheDocument();
    await user.type(screen.getByPlaceholderText(/Search models/i), "claude");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("listbox", { name: "Available models" })).not.toBeInTheDocument();

    // Re-open -> search query was reset and all options are visible again
    await user.click(trigger);
    expect(screen.getByPlaceholderText(/Search models/i)).toHaveValue("");
    expect(screen.getByRole("listbox", { name: "Available models" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Outside" }));
    expect(screen.queryByRole("listbox", { name: "Available models" })).not.toBeInTheDocument();
  });
});
