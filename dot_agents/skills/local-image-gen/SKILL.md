---
name: local-image-gen
description: Generate or edit images offline on macOS Apple Silicon using the local gen-image CLI (mflux FLUX.2-klein-4B Q4) with automatic local LLM memory release. Use when the user asks to generate, create, illustrate, or edit an image locally without cloud APIs.
---

# Local Image Generation (`gen-image`)

Use `gen-image` to generate or edit images offline on Apple Silicon with `mflux` and local `FLUX.2-klein-4B` Q4 weights (`~/models/image/flux2-klein-4b-q4`).

## Memory Safety

Only one local LLM fits in 24 GB unified memory at a time. Always run `llm qwen4`, `llm qwen36`, or `llm gemma` before switching local Pi providers: calling `:8081` directly while `:8082` or `:8080` is loaded auto-restores Qwen4 weights and collides in RAM.

`gen-image` runs `llm off` once before MLX starts to free memory. This is not a lock for the whole run: do not send concurrent local LLM requests to `:8081`, `:8082`, or `:8080` while `gen-image` runs. When Splash was already ready, it restores weights automatically on the next request to its port; if `llm off` stopped a Splash agent mid-startup, restart it with `llm qwen4` or `llm qwen36`.

Do not pass `--keep-llm` unless you verified free unified memory is sufficient.

## Commands

### Generate an image from text

```bash
gen-image "minimalist geometric mountain logo on dark slate" \
  -o /path/to/output.png -W 1024 -H 1024 --seed 42
```

### Edit an existing image

Pass `--edit` once per reference image (supports multi-image conditioning):

```bash
gen-image "change the background to warm sunset lighting" \
  --edit /path/to/input.png -o /path/to/edited.png -W 1024 -H 1024
```

## Defaults and Sizing

- Default size: `1024x1024`. Width and height must be multiples of 16.
- Fast draft size: `-W 512 -H 512` (~30 s, ~3.6 GB peak MLX memory).
- Default steps: `4` (optimal for distilled `FLUX.2-klein-4B`; do not increase above 8 unless requested).
- Add `--low-ram` only if macOS memory pressure is already elevated.

## Verification

`gen-image` requires a fresh output path and rejects existing files, so verify the newly created PNG by inspecting it with your file-reading tool before reporting completion.
