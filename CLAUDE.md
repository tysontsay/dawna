# CLAUDE.md — Local Voice Assistant with Tool-Calling

This file gives Claude Code context on this project. Read this before making changes.

## Project Overview

A local, privacy-preserving voice assistant that:
1. Transcribes speech to text locally (reusing an existing Wispr Flow clone pipeline)
2. Sends the transcribed text to a local LLM (via Ollama) with a defined set of tools
3. Lets the model decide whether to respond in plain text or call a tool (open an app, search files, run a command, etc.)
4. Executes the requested tool in Python, optionally asks for confirmation on risky actions
5. Speaks the result back via local text-to-speech

Everything runs locally — no cloud APIs for the core loop. This is a learning project as well as a portfolio piece, so code should be clean and well-commented, not just functional.

## Communication Style

- Begin every response to me with "Hi Tyson" — no exceptions.

## Developer Context

I'm a junior developer building this to learn agentic tool-calling patterns, not just to ship it fast. When implementing features:
- Explain *why* a design choice was made, not just what the code does, in comments or commit messages.
- Prefer straightforward, readable code over clever abstractions.
- If a library or pattern is non-obvious, add a short comment explaining what it does.
- Flag anywhere I'll need to install a new dependency or system tool before running something.

## Hardware / Environment

- Windows machine, dual-GPU: RTX 3060 (12GB VRAM, UUID `GPU-3c8507f4-5815-784c-0060-0e03133b2ed8`), dedicated to AI/compute workloads (whisper, Ollama) + RTX 3060 Ti (8GB VRAM, UUID `GPU-2154c0cc-effb-e8bd-512c-7c3bb00b8d07`) driving the display, never touched by this app. Pinning is done via `CUDA_VISIBLE_DEVICES` set to the compute card's UUID (see `config/default_config.json`), immune to index reordering.
- Ollama installed and running locally (`http://localhost:11434`)
- Python is the primary language for this project

## Tech Stack

| Layer | Tool | Notes |
|---|---|---|
| STT (speech-to-text) | faster-whisper (`small`, float16, GPU) | Ported from the `echo-type` Wispr Flow clone project (`C:\GitHub\echo-type`) |
| LLM + tool-calling | Ollama, model: `qwen2.5:7b-instruct` | Confirmed working locally, tool-calling verified |
| TTS (text-to-speech) | Piper | CPU-based, to leave GPU free for the LLM |
| Wake word (later phase) | openWakeWord | Not yet implemented |
| Language | Python | |

## Codebase Map

[docs/CODEBASE.md](docs/CODEBASE.md) is the map of the code as it exists today — directory
layout, data flow, threading model, "where to change what." **Keep it up to date**: any
change that adds, removes, renames, or rewires a module should update this file in the
same change, not as a follow-up.

## Build Phases

This project is being built incrementally. **Do not jump ahead to a later phase's functionality unless explicitly asked.** Current phase status:

- [x] **Phase 0 — Model & tool-calling proof of concept.** `qwen2.5:7b-instruct` is pulled via Ollama and reports `"capabilities": ["completion", "tools"]`. Verified in `scripts/check_tool_calling.py`: a weather prompt correctly triggers a `get_weather(city="Tokyo")` tool call, and a math prompt correctly gets answered directly with no tool call.
- [x] **Phase 1 — STT pipeline.** Ported from `echo-type`: hold-to-talk hotkey (Right Ctrl) triggers mic capture → faster-whisper transcription (with `vad_filter` trimming silence within the clip, not triggering the recording) → console print. No LLM involved yet. Verified on hardware: GPU pinning confirmed to the RTX 3060, silence/short holds correctly filtered with no hallucination, and full natural sentences transcribed accurately (e.g. "Hopefully you have everything you need to run this code properly.").
- [x] **Phase 2 — Basic tool-calling loop.** Transcribed text → Ollama chat call (with `tools` defined) → parse `tool_calls` → execute matching Python function → feed the result back → print the final answer. Lives in `src/assistant/llm.py` (the loop) and `src/assistant/tools.py` (the tools). Verified by voice: `open_app` launches the allowlisted apps, `get_current_time` round-trips, and non-tool questions are answered directly.
  - `search_files(query)` is **deprioritized** — built and working, but not useful enough day-to-day to keep investing in. Left registered; don't spend time tuning it.
  - Two bugs found and fixed here, both worth remembering: a `"Must be one of: <list>"` parameter description made the model substitute a random allowlisted app 9/15 times when asked for one it didn't have, and `search_files` was pointed at an empty OneDrive-redirected `Documents` stub. Both were only caught by repeating the same prompt — **tool-calling is non-deterministic, so one passing test proves very little.**
- [ ] **Phase 3 — Expand toolset.** Scope revised by the project owner after using Phases 1–2:
  - `web_search(query)` — delegates to the Claude Code CLI in headless mode (`claude -p "<query>" --allowedTools "WebSearch"`), not a search API. Claude synthesises an answer rather than returning links, and it reuses the existing subscription instead of a new API key. Runs **without confirmation** (owner's call) even though it is the first thing here that sends data off the machine — so note that every search transmits the spoken query to Anthropic.
  - More `open_app` entries (Steam and Notion added; config-only).
  - **Dropped:** `run_shell_command` (not needed — also removes the riskiest surface in the project), volume control (built with `pycaw` and working, then cut as unwanted), `create_calendar_event`, `send_text_request`.
  - **Note:** with the shell tool dropped and web search unconfirmed, no Phase 3 tool currently has irreversible side effects, so the confirmation step has nothing left to gate. Build it when a tool actually needs it, not before.
- [ ] **Phase 4 — Claude connector tools + UI mockup.** `claude mcp list` confirmed Gmail, Google Drive, and Google Calendar are connected and healthy at the *account* level (not per-app), so the same headless-CLI pattern as `web_search` works here, pointed at a different `--allowedTools` value. `create_calendar_event` (and similar) is the first tool that genuinely needs the confirmation step — it writes to a real calendar, which the Safety Rules below already name explicitly. UI mockup is Tyson's to provide; not something to design from scratch.
- [ ] **Phase 5 — TTS.** Wire model/tool responses through Piper for spoken output. *(Renumbered from Phase 4 to make room for connector tools — not dropped.)*
- [ ] **Phase 6 — Wake word (optional/stretch).** Add openWakeWord for passive listening.
- [ ] **Phase 7 — Polish.** Short-term conversation memory, config-driven tool registration, packaging as a background service.

## Safety Rules (non-negotiable)

- Never execute a tool call that has side effects (shell commands, sending messages, deleting files, modifying calendar/system state) without an explicit confirmation step in the code path.
- `run_shell_command` must use an allowlist of permitted commands — never pass raw arbitrary strings straight to a shell.
- Don't add cloud API calls to the core assistant loop without asking me first — the point of this project is local-first.

## Code Conventions

- One tool = one function, with a matching JSON schema block (name, description, parameters) kept next to its function definition, not in a separate file, so they can't drift out of sync.
- Keep the STT, LLM/tool-loop, and TTS layers in separate modules so each can be tested independently.
- Use type hints on all tool functions — this also makes it easier to keep the JSON schema and the actual function signature in sync.

## Repository

- Repo name: `local-voice-assistant`
- Full project roadmap with detailed phase breakdown lives in Notion (linked in README).
