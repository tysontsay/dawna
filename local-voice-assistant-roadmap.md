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
- Add higher-value tools based on your own workflow, e.g.:
  - `create_calendar_event(title, time)` — via a local calendar API or file
  - `run_shell_command(cmd)` — with a strict allowlist/sandboxing, since this is the riskiest tool
  - `web_search(query)` — if you want it to answer questions beyond local scope
  - `send_text_request(contact, message)` — ties into your existing Text Request exploration for Ageless MD
- Add a routing/confirmation step for any destructive or irreversible tool call (e.g. it should ask "you want me to send that text?" before firing).

## Phase 4 — Voice Output (Text-to-Speech) (1–2 days)
- Add local TTS so it talks back — Piper is lightweight and runs fine on CPU, freeing your GPU for the LLM.
- Wire: tool result / model response → TTS → audio playback.
- This is what makes it feel like an "assistant" rather than a CLI tool.

## Phase 5 — Wake Word & Always-On Mode (2–3 days, optional)
- Add a wake word engine (e.g. openWakeWord or Porcupine) so it's listening passively and only engages after "Hey [assistant name]."
- This turns it from a manually-triggered script into something that feels ambient, like Wispr Flow's always-on dictation.

## Phase 6 — Polish & Memory (ongoing)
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
- Tool-calling reliability varies by model — expect to spend real time on prompt/tool-schema tuning in Phase 2.
- 8GB VRAM is enough for the LLM alone, but running STT + LLM + TTS simultaneously may need you to stagger GPU usage or run STT/TTS on CPU.
- Shell/system-level tools (Phase 3) are the biggest safety risk — sandbox and confirm before executing anything destructive.

## Milestone Estimate
Roughly **2–3 weeks** part-time to reach a working assistant with 5+ tools, voice in/out, and confirmation flows (Phases 0–4). Wake word and polish (Phases 5–6) are stretch goals after that.
