# Local Voice Assistant with Tool-Calling — Project Roadmap

**Goal:** Extend your Wispr Flow clone into a voice assistant that doesn't just transcribe — it understands intent and *acts* (opens apps, runs local scripts, hits APIs, searches files) using an Ollama model with function-calling.

**Hardware:** RTX 3060 Ti (8GB VRAM) — comfortably runs 7B–8B models at 4-bit quantization, which is enough for tool-calling with models like `qwen2.5:7b-instruct` or `llama3.1:8b`.

---

## Phase 0 — Prep & Model Selection (0.5–1 day)
- Confirm Ollama is pulling a tool-calling-capable model. Not all models support function calling — `qwen2.5`, `llama3.1`, and `mistral-nemo` do; smaller/older ones often don't.
- Pull 1–2 candidates: `ollama pull qwen2.5:7b-instruct` and `ollama pull llama3.1:8b`
- Test raw tool-calling support with a trivial function (e.g. a fake `get_weather(city)`) via Ollama's `/api/chat` with the `tools` param, to confirm the model reliably emits structured calls before building anything on top.

## Phase 1 — Reuse Your Wispr Flow Pipeline (1–2 days)
- Repurpose your existing speech-to-text pipeline (whisper.cpp or faster-whisper) as the input layer.
- Strip it down to: mic capture → VAD (voice activity detection, so it only transcribes when you're speaking) → transcribed text string.
- At this stage, the output should just print the transcribed text to console — no LLM involved yet. Get this rock solid before adding intelligence on top.

## Phase 2 — Basic Tool-Calling Loop (2–3 days)
- Define 2–3 simple local tools to start (small surface area, easy to debug):
  - `open_app(name)` — launches an application
  - `get_current_time()` — trivial, good for testing the loop end-to-end
  - ~~`search_files(query)` — searches a folder on your machine~~ — **deprioritized.**
    Built and working (name-based search over OneDrive + Downloads), but not
    useful enough day-to-day to be worth further investment. Left registered and
    usable; just no longer a deliverable or something to keep tuning.
- Wire transcribed text → Ollama chat call with `tools` defined → parse tool_call response → execute the matching Python function → (optionally) speak/print the result.
- This is the core "agent loop": transcribe → model decides tool or plain answer → execute → respond.

## Phase 3 — Expand the Toolset (3–5 days)

**Revised** after actually using Phases 1–2. The original list was written before
the assistant existed; these are the tools that turned out to be worth having.

- `web_search(query)` — delegates to the Claude Code CLI in *headless* mode
  (`claude -p "<query>" --allowedTools "WebSearch"`) rather than a search API.
  Claude *synthesises an answer* instead of returning links, which matters for
  speaking results aloud in Phase 4, and it reuses the existing Claude
  subscription instead of a new API key. Costs ~13s per call vs ~2s for the local
  model. It is the first thing in this project that leaves the machine — it runs
  without confirmation by choice, so every search sends the spoken query to
  Anthropic.
- More apps in the `open_app` allowlist (Steam and Notion added — config-only, no code).

**Dropped from the original plan:**
- ~~`run_shell_command(cmd)`~~ — not needed. Also removes the riskiest surface in
  the project, so the shell-allowlist safety rule in CLAUDE.md now has nothing to
  apply to.
- ~~Volume control~~ — built with `pycaw` and verified working, then cut as not
  wanted after all. Removed rather than left registered, since an unused tool
  still costs context on every call and is one more thing to pick wrongly.
- ~~`create_calendar_event`~~ and ~~`send_text_request`~~ — deferred; no current use.

## Phase 4 — Claude Connector Tools + UI Mockup

**Inserted** after discovering that `claude mcp list` shows Gmail, Google Drive, and
Google Calendar already connected and healthy at the *account* level — not tied to
a specific app, so the same headless-CLI pattern `web_search` uses in Phase 3 works
here too, just pointed at a different `--allowedTools` value per connector.

- `create_calendar_event(title, time)` (and similar, as needed) via
  `claude -p "<instruction>" --allowedTools "mcp__claude_ai_Google_Calendar__create_event"`
  — same headless pattern as `web_search`, but this one **requires the
  confirmation step** ("create event X at time Y — go ahead? y/n") before it
  fires. Unlike `web_search`, this writes to your real calendar and is the kind
  of side effect CLAUDE.md's safety rules explicitly call out — the first tool
  in this project genuinely needing that gate.
- Possibly Gmail/Drive tools too, same pattern, scoped as need comes up rather
  than building all of it speculatively.
- UI mockup — visual design for what the assistant's interface could look like.
  Tyson is providing this directly; not something to design from scratch here.

## Phase 5 — Voice Output (Text-to-Speech) (1–2 days)
- Add local TTS so it talks back — Piper is lightweight and runs fine on CPU, freeing your GPU for the LLM.
- Wire: tool result / model response → TTS → audio playback.
- This is what makes it feel like an "assistant" rather than a CLI tool.
- *(Moved from Phase 4 to make room for Phase 4's connector tools + UI mockup — not dropped, just later.)*

## Phase 6 — Wake Word & Always-On Mode (2–3 days, optional)
- Add a wake word engine (e.g. openWakeWord or Porcupine) so it's listening passively and only engages after "Hey [assistant name]."
- This turns it from a manually-triggered script into something that feels ambient, like Wispr Flow's always-on dictation.

## Phase 7 — Polish & Memory (ongoing)
- Add short-term conversation memory (last N turns) so follow-up commands work ("open that again").
- Add a simple config file for defining new tools without touching core code — this is what makes the project extensible long-term.
- Optional: package it as a background service/tray app so it's not just a terminal script.

---

## Suggested Stack
| Layer | Tool |
|---|---|
| STT | whisper.cpp or faster-whisper (reuse from Wispr Flow clone) |
| LLM + tool-calling | Ollama (`qwen2.5:7b-instruct` or `llama3.1:8b`) |
| TTS | Piper (local, CPU-friendly) |
| Wake word (optional) | openWakeWord |
| Language | Python (fastest path given your existing familiarity) |

## Risk / Watch-outs
- Tool-calling reliability varies by model — expect to spend real time on prompt/tool-schema tuning. (Confirmed in Phase 2/3: a poorly-worded `open_app` parameter description made the model substitute the wrong app 9/15 times — see CLAUDE.md.)
- 8GB VRAM is enough for the LLM alone, but running STT + LLM + TTS simultaneously may need you to stagger GPU usage or run STT/TTS on CPU.
- Phase 4's calendar/connector writes are the biggest safety risk now that `run_shell_command` is dropped — confirm before executing anything that touches a real account.

## Milestone Estimate
Roughly **2–3 weeks** part-time to reach a working assistant with several tools, voice in/out, and confirmation flows (Phases 0–5). Wake word and polish (Phases 6–7) are stretch goals after that.
