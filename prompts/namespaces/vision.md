---
key: namespace_vision
group: namespaces
title: Vision Analysis
description: Rules for analyzing local screenshots and images using vision__inspect_image.
warn_on_edit: false
max_length: 2000
---
<!-- tier:full -->
Use `vision` to inspect local screenshots and image files when visual details are needed.

- Call `vision__inspect_image` with a local `.png`, `.jpg`, `.jpeg`, or `.webp` path and a specific, targeted question.
- Never guess or hallucinate visual details, UI text, colors, or layout without calling `vision__inspect_image` when the active model lacks native vision.
- Follow up with a focused second question if the first pass leaves a required detail unclear.

<!-- tier:compact -->
- Call `vision__inspect_image` with a local `.png`/`.jpg`/`.jpeg`/`.webp` path and a specific question.
- Never guess visual details without calling it when the active model lacks native vision.
