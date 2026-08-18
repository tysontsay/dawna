# Dawna (Digital Assistant for Web and Native Applications) — Project Roadmap

**Goal:** Extend your Wispr Flow clone into a voice assistant that doesn't just transcribe — it understands intent and *acts* (opens apps, runs local scripts, hits APIs, searches files) using an Ollama model with function-calling.

**Hardware:** RTX 3060 Ti (8GB VRAM) — comfortably runs 7B–8B models at 4-bit quantization, which is enough for tool-calling with models like `qwen2.5:7b-instruct` or `llama3.1:8b`.

**Current status (2026-08-17):** Polishing Phase 4 (live re-verifications of the
calendar write tools — see the checklist in CLAUDE.md) while starting Phase 5
(short-term conversation memory), in parallel rather than strictly sequentially.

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
- Wire transcribed text → Ollama chat call with `tools` defined → parse tool_call response → execute the matching Python function → print the result. (Originally "speak/print"; speaking is dropped — see Phase 5.)
- This is the core "agent loop": transcribe → model decides tool or plain answer → execute → respond.

## Phase 3 — Expand the Toolset (3–5 days)

**Revised** after actually using Phases 1–2. The original list was written before
the assistant existed; these are the tools that turned out to be worth having.

- `web_search(query)` — delegates to the Claude Code CLI in *headless* mode
  (`claude -p "<query>" --allowedTools "WebSearch,WebFetch"`) rather than a
  search API. Claude *synthesises an answer* instead of returning links, which
  reads far better in the overlay card than a list of URLs would (this originally
  said it mattered for speaking results aloud — still the right call, different
  reason, now that TTS is dropped), and it reuses the existing Claude
  subscription instead of a new API key. Costs ~30-60s per call vs ~2s for the
  local model. It is the first thing in this project that leaves the machine —
  it runs without confirmation by choice, so every search sends the spoken
  query to Anthropic. Two bugs found and fixed during development (stale
  weather data, a Windows newline quirk breaking `--allowedTools`) — see
  `docs/BUGS.md`.
- More apps in the `open_app` allowlist (Steam and Notion added — config-only, no code).

**Gap found live, fixed:** `main.py` had no single-instance guard — see
`docs/BUGS.md`.

**Dropped from the original plan:**
- ~~`run_shell_command(cmd)`~~ — not needed. Also removes the riskiest surface in
  the project, so the shell-allowlist safety rule in CLAUDE.md now has nothing to
  apply to.
- ~~Volume control~~ — built with `pycaw` and verified working, then cut as not
  wanted after all. Removed rather than left registered, since an unused tool
  still costs context on every call and is one more thing to pick wrongly.
- ~~`send_text_request`~~ — deferred; no current use. (`create_calendar_event`
  was also deferred here originally, but got built after all in Phase 4 below.)

## Phase 4 — Claude Connector Tools + UI Mockup

**Inserted** after discovering that `claude mcp list` shows Gmail, Google Drive, and
Google Calendar already connected and healthy at the *account* level — not tied to
a specific app, so the same headless-CLI pattern `web_search` uses in Phase 3 works
here too, just pointed at a different `--allowedTools` value per connector.

- `calendar_events(query)` and `gmail_search(query)` — read-only lookups, same
  headless-CLI shape as `web_search`. Both verified live, including through the
  real Ollama tool-calling loop (not just calling the Python function
  directly).
- `create_calendar_event(details)` via
  `claude -p "<instruction>" --allowedTools "mcp__claude_ai_Google_Calendar__create_event"`
  — same headless pattern, but **requires the confirmation step** ("create
  this event — go ahead? y/n") before it fires. Unlike `web_search`, this
  writes to your real calendar and is the kind of side effect CLAUDE.md's
  safety rules explicitly call out — the first tool in this project genuinely
  needing that gate. First real write test created duplicate events; fixed but
  not yet re-verified live — see `docs/BUGS.md`.
- `delete_calendar_event(details)` — same confirmation-gated shape as
  `create_calendar_event`, added after Tyson asked whether deleting was
  possible at all (it wasn't, until this). Also grants search/list tools so it
  can find the event to delete, and is deliberately biased to refuse rather
  than guess when a description could match more than one event. Untested
  live so far.
- `drive_search(query)` was also built, but Ollama wouldn't reliably call it
  and it wasn't useful enough to be worth tuning — removed. See `docs/BUGS.md`.

## Phase 4b — Real overlay UI

**Inserted** after a visual-only mockup (an interactive Claude Artifact,
modeled on `echo-type`'s mic overlay) went through two rounds of feedback
and Tyson asked to build it for real. New `src/assistant/ui/` package -
window mechanics ported from `echo-type`, restyled with a new palette where
color means state (four fixed "lamp" colors, nothing else in the chrome
gets to use them), and extended with answer text shown in place plus a
clickable confirm gate for `create_calendar_event`/`delete_calendar_event`.
No idle state (window doesn't exist until the hotkey is held) and
mouse-click-only confirmation (vs. keyboard) were both deliberate,
explicit calls, not oversights — see `docs/CODEBASE.md` for the reasoning.
Long answers get an "Open in window" button, mirroring `echo-type`'s own
fallback popup pattern (a real separate process, not a widget of the
overlay's window).

## ~~Phase 5 — Voice Output (Text-to-Speech)~~ — **DROPPED**

~~Add local TTS (Piper) so it talks back; wire tool result / model response → TTS → audio playback.~~

**Cut 2026-08-17, after using the assistant through Phase 4b.** Tyson doesn't want
spoken output at all. The Phase 4b overlay already puts the answer on screen (with
"Open in window" for long ones), which turned out to be the thing he actually wanted
— reading a calendar summary beats waiting for it to be read aloud. Nothing was
built for this, so nothing had to be removed; it just never starts.

Knock-on effect: the Phase 3 note claiming `web_search`'s synthesised prose "matters
for speaking results aloud" is now wrong about the *reason*. Synthesised prose is
still the right call, but for readability in the overlay.

## ~~Phase 6 — Wake Word & Always-On Mode~~ — **DROPPED**

~~Add a wake word engine (openWakeWord or Porcupine) for passive listening, engaging after "Hey [assistant name]."~~

**Cut 2026-08-17, same conversation.** Push-to-talk is the intended interaction, not a
fallback on the way to something ambient: *"I seriously just want to be able to click a
button and talk."* Holding Right Ctrl is already a deliberate, zero-false-positive
trigger, and dropping this keeps the mic closed except while the key is held — a real
privacy property for a project whose whole premise is local-first.

Knock-on effect: anything needing a *second* utterance (see the voice-confirm item in
Phase 5 below) has to get it from another hotkey hold. There is no ambient listening to
lean on, and that constraint is now permanent rather than "until the wake word lands."

## Phase 5 — Polish & Memory (ongoing) *(renumbered from Phase 7)*
- Add short-term conversation memory (last N turns) so follow-up commands work ("open that again").
- **Spoken confirm answers.** Replace/supplement the click on the Phase 4b confirm gate
  with a spoken "confirm"/"cancel". Deferred out of Phase 4 for a specific reason: it needs
  the assistant to hold a *pending action* across two utterances, which is the memory item
  above — so it lands here, not as a UI tweak. Per the wake-word note, the second utterance
  comes from another hotkey hold.
- Add a simple config file for defining new tools without touching core code — this is what makes the project extensible long-term.
- Optional: package it as a background service/tray app so it's not just a terminal script.

---

## Suggested Stack
| Layer | Tool |
|---|---|
| STT | whisper.cpp or faster-whisper (reuse from Wispr Flow clone) |
| LLM + tool-calling | Ollama (`qwen2.5:7b-instruct` or `llama3.1:8b`) |
| Overlay UI | PySide6 (Qt) — added in Phase 4b, not in the original plan |
| Language | Python (fastest path given your existing familiarity) |

~~TTS (Piper)~~ and ~~wake word (openWakeWord)~~ were in this table and are dropped — see Phases 5 and 6 above.

## Risk / Watch-outs
- Tool-calling reliability varies by model — expect to spend real time on prompt/tool-schema tuning. Confirmed repeatedly in Phases 2-4 (`open_app`, `drive_search`, `create_calendar_event`'s duplicate-event bug) — see `docs/BUGS.md` for the full list.
- ~~8GB VRAM is enough for the LLM alone, but running STT + LLM + TTS simultaneously may need you to stagger GPU usage or run STT/TTS on CPU.~~ Moot twice over: TTS is dropped, and the machine turned out to have a second card (a 12GB RTX 3060) that STT and Ollama are pinned to, leaving the display GPU untouched.
- Phase 4's calendar/connector writes are the biggest safety risk now that `run_shell_command` is dropped — confirm before executing anything that touches a real account.

## Milestone Estimate
Originally: roughly **2–3 weeks** part-time to reach a working assistant with several
tools, voice in/out, and confirmation flows. With voice *output* and the wake word cut,
the target is voice **in**, tools, connectors, and the overlay — Phases 0–4b, which are
built (4/4b pending a few live re-verifications). Phase 5 polish is ongoing after that.
