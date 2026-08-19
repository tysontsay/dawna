# CLAUDE.md — Dawna (Digital Assistant for Web and Native Applications)

This file gives Claude Code context on this project. Read this before making changes.

## Project Overview

A local, privacy-preserving voice assistant that:
1. Transcribes speech to text locally (reusing an existing Wispr Flow clone pipeline)
2. Sends the transcribed text to a local LLM (via Ollama) with a defined set of tools
3. Lets the model decide whether to respond in plain text or call a tool (open an app, search files, run a command, etc.)
4. Executes the requested tool in Python, asking for confirmation on actions with real side effects
5. Shows the answer in the overlay card (and prints it to the console)

**It is a push-to-talk, read-the-answer assistant — not a talking one.** No spoken
output and no wake word: see "Explicitly not doing" below before proposing either.

Everything runs locally — no cloud APIs for the core loop. This is a learning project as well as a portfolio piece, so code should be clean and well-commented, not just functional.

## Communication Style

- Begin every response to me with "Hi Tyson" — no exceptions.
- Never add a `Co-Authored-By: Claude ...` trailer to commit messages on this project.
  GitHub reads that trailer and lists Claude as a co-author on the repo, which showed up
  publicly next to Tyson's name — removed on 2026-08-19 by rewriting and force-pushing
  history to strip it from every commit. This is Tyson's project alone.

## Developer Context

I'm a junior developer building this to learn agentic tool-calling patterns, not just to ship it fast. When implementing features:
- Explain *why* a design choice was made, not just what the code does, in comments or commit messages.
- Prefer straightforward, readable code over clever abstractions.
- If a library or pattern is non-obvious, add a short comment explaining what it does.
- Flag anywhere I'll need to install a new dependency or system tool before running something.

## Hardware / Environment

- Windows machine, dual-GPU: RTX 3060 (12GB VRAM, UUID `GPU-3c8507f4-5815-784c-0060-0e03133b2ed8`), dedicated to AI/compute workloads (whisper, Ollama) + RTX 3060 Ti (8GB VRAM, UUID `GPU-2154c0cc-effb-e8bd-512c-7c3bb00b8d07`) driving the display, never touched by this app. Pinning is done via `CUDA_VISIBLE_DEVICES` set to the compute card's UUID (see `config/default_config.json`), immune to index reordering.
- **Ollama is pinned separately, and NOT by anything in this repo.** `config/default_config.json` only pins *this app's* whisper process; Ollama is a separate service with its own environment. It was unpinned until 2026-08-18 (choosing a card by free-VRAM heuristic, i.e. it *could* have used the display card). Fixed with two **Windows user-level environment variables**:
  - `CUDA_VISIBLE_DEVICES=GPU-3c8507f4-5815-784c-0060-0e03133b2ed8`
  - `OLLAMA_VULKAN=0` — **required**: Ollama's Vulkan backend ignores `CUDA_VISIBLE_DEVICES`, and setting only the first one actually pushed a model *onto the display card* via Vulkan. See docs/BUGS.md.
  These live outside version control, so a new machine/user/environment needs them set again and nothing in the code will warn you. Verify with `ollama`'s server log: it should list exactly one `inference compute` device (the 3060) and `OLLAMA_VULKAN:false`.
- **Restarting Ollama:** unload models first (`curl .../api/generate -d '{"model":"...","keep_alive":0}'`), wait for `/api/ps` to empty, *then* stop it. Killing `ollama.exe` directly orphans its `llama-server.exe` children, which keep holding VRAM invisibly — this is how ~4.5GB went missing for a day. See docs/BUGS.md.
- Ollama installed and running locally (`http://localhost:11434`)
- Python is the primary language for this project

## Tech Stack

| Layer | Tool | Notes |
|---|---|---|
| STT (speech-to-text) | faster-whisper (`small`, float16, GPU) | Ported from the `echo-type` Wispr Flow clone project (`C:\GitHub\echo-type`) |
| LLM + tool-calling | Ollama, model: `qwen3:8b` | Upgraded from `qwen2.5:7b-instruct` on 2026-08-17 for better tool-call reliability (see docs/BUGS.md). Requires `think=False` on every `ollama.chat()` call — qwen3's default "thinking" mode measured 10-20x slower for no detected accuracy gain. |
| Overlay UI | PySide6 (Qt) | Frameless never-takes-focus card. Was tkinter first; swapped because tkinter can't do rounded corners, shadows, or decent text rendering — see docs/BUGS.md |
| Language | Python | |

There is deliberately no TTS row and no wake-word row — see "Explicitly not doing".

## Codebase Map, Roadmap, Bug Log

- [docs/CODEBASE.md](docs/CODEBASE.md) is the map of the code as it exists today — directory
  layout, data flow, threading model, "where to change what." **Keep it up to date**: any
  change that adds, removes, renames, or rewires a module should update this file in the
  same change, not as a follow-up.
- [docs/dawna-roadmap.md](docs/dawna-roadmap.md) is the original
  phase-by-phase plan and time estimates. The checklist below is the current status; that file
  is the planning detail behind it.
- [docs/BUGS.md](docs/BUGS.md) has the full story behind every bug referenced below — symptom,
  root cause, fix, and whether it's actually been verified live. This file only keeps one-line
  summaries so the phase checklist stays scannable.

## Build Phases

This project is being built incrementally. **Do not jump ahead to a later phase's functionality unless explicitly asked.** Current phase status:

- [x] **Phase 0 — Model & tool-calling proof of concept.** `qwen2.5:7b-instruct` is pulled via Ollama and reports `"capabilities": ["completion", "tools"]`. Verified in `scripts/check_tool_calling.py`: a weather prompt correctly triggers a `get_weather(city="Tokyo")` tool call, and a math prompt correctly gets answered directly with no tool call.
- [x] **Phase 1 — STT pipeline.** Ported from `echo-type`: hold-to-talk hotkey (Right Ctrl) triggers mic capture → faster-whisper transcription (with `vad_filter` trimming silence within the clip, not triggering the recording) → console print. No LLM involved yet. Verified on hardware: GPU pinning confirmed to the RTX 3060, silence/short holds correctly filtered with no hallucination, and full natural sentences transcribed accurately (e.g. "Hopefully you have everything you need to run this code properly.").
- [x] **Phase 2 — Basic tool-calling loop.** Transcribed text → Ollama chat call (with `tools` defined) → parse `tool_calls` → execute matching Python function → feed the result back → print the final answer. Lives in `src/assistant/llm.py` (the loop) and `src/assistant/tools.py` (the tools). Verified by voice: `open_app` launches the allowlisted apps, `get_current_time` round-trips, and non-tool questions are answered directly.
  - `search_files(query)` was **deprioritized** here — built and working, but not useful enough day-to-day. **Un-deprioritized on 2026-08-17** and expanded into full file management; see Phase 5. The diagnosis of why it went cold: it was a *dead end*, returning raw paths you still had to go open by hand. Secondary issues (still open): filename-only matching, no recency ranking, and an unbounded recursive walk.
  - Two bugs found and fixed here — the `open_app` substitution bug and `search_files`'s empty-folder bug, see docs/BUGS.md. **Lesson that keeps mattering: tool-calling is non-deterministic, so one passing test proves very little.**
- [x] **Phase 3 — Expand toolset.** Scope revised by the project owner after using Phases 1–2:
  - `web_search(query)` — delegates to the Claude Code CLI in headless mode (`claude -p "<query>" --allowedTools "WebSearch,WebFetch"`), not a search API. Claude synthesises an answer rather than returning links, and it reuses the existing subscription instead of a new API key. Runs **without confirmation** (owner's call) even though it is the first thing here that sends data off the machine — so note that every search transmits the spoken query to Anthropic. Two bugs found and fixed during development (stale weather data, a Windows newline quirk breaking `--allowedTools`) — see docs/BUGS.md.
  - More `open_app` entries (Steam and Notion added; config-only).
  - **Dropped:** `run_shell_command` (not needed — also removes the riskiest surface in the project), volume control (built with `pycaw` and working, then cut as unwanted), `send_text_request`.
  - **Note:** with the shell tool dropped and web search unconfirmed, no Phase 3 tool had irreversible side effects yet, so the confirmation step had nothing left to gate at the time. `create_calendar_event` became that tool in Phase 4.
  - **Gap found live and fixed:** `main.py` had no single-instance guard — see docs/BUGS.md.
- [ ] **Phase 4 — Claude connector tools + UI.** Tools built in `src/assistant/tools.py`, reusing the `web_search` headless-CLI pattern via a new shared `_run_headless_claude()` helper (also refactored `web_search` onto it): `calendar_events`, `gmail_search`, `notion_search` (read-only) and `create_calendar_event`/`delete_calendar_event` (write — the tools needing the confirmation step the Safety Rules have required since Phase 0; gated by an injected `confirm` callable, defaulting to `tools.DEFAULT_CONFIRM`, a blocking console `y/n` — Phase 4b below replaces that default with a real clickable button).
  - **Outage found mid-build:** re-running `claude mcp list` while writing these tools showed Gmail/Drive/Calendar (and Notion, Canva, HubSpot, trainual) all `Needs authentication`, matching the desktop app reporting "Claude is temporarily unavailable" — an account-wide outage, not this project's code. Resolved on its own later the same session.
  - **Verified live, first try — including through the real tool-calling loop, not just direct calls:** once the outage cleared, `calendar_events` and `gmail_search` were each tested two ways: calling the Python function directly, and feeding real prompts through `llm.run()` (the actual function `main.py` calls). Both fired correctly and the guessed `--allowedTools` MCP names were right on the first try.
  - **Bug found live and fixed: `calendar_events` called a busy day empty.** "What am I doing next Sunday" answered *"August 23rd is empty"* with a real `Work` shift on it. Not the CLI, the connection, or date parsing — the Calendar MCP tool's own description tells callers *not* to specify time constraints and recommends `pageSize: 10`, so the day asked about fell onto page 2 and was never fetched. Fixed with `_CALENDAR_LOOKUP_INSTRUCTION` (bound the query by date, follow `nextPageToken`, only call a day free after a bounded query for *that day* came back empty), applied to `delete_calendar_event` too. **Re-verified live with the same query.** Full story in docs/BUGS.md — the generalizable lesson is that a tool reporting *nothing exists* deserves extra suspicion.
  - **`drive_search` was built, tested, and dropped** after `llm.run()` testing found Ollama wouldn't reliably call it — see docs/BUGS.md.
  - **Bug found live and fixed, not yet re-verified:** the first real write test created duplicate calendar events. Fixed with an explicit no-duplicate instruction — full story in docs/BUGS.md. Do another real spoken "create an event" test before checking this phase off, and clean up the 2 duplicate "Work" events on Aug 19/20 if that hasn't happened yet.
  - **`delete_calendar_event` added later, untested live.** Same confirmation-gated shape as `create_calendar_event`, plus search/list tools so it can find the event to delete. Biased toward refusing rather than guessing when a description is ambiguous — deleting the wrong event is much harder to undo than creating an unwanted one. Only exercised through the confirmation-decline path so far; verify against a disposable test event before trusting it on anything real. See docs/CODEBASE.md.
  - **`notion_search` added later, verified live (mostly).** Read-only search/fetch/recent-pages/database-query, same shape as `gmail_search`. Tested both directly and through `llm.run()`: correct answers on 3 of 4 calls (including a detailed "what did I edit in Notion recently" summary); the other 2 came back reporting an internal Notion-side search timeout rather than a wrong answer or a crash. Not a bug in this project's code — see docs/BUGS.md for the full writeup. Usable now; revisit the timeout/retry mitigation there if it recurs.
  - **Considered and deferred, then built anyway in Phase 5:** answering the confirmation by voice instead of a click. Turned out **not** to need conversation memory after all — the pending action is held as a blocked worker thread (`UiBridge.confirm()`), not conversation state, so it needed no new state at all. See `src/assistant/voice_confirm.py` and the Phase 5 note below.
- [ ] **Phase 4b — Real overlay UI, built from the mockup above.** Tyson reviewed a visual-only mockup (an interactive Claude Artifact modeled on `echo-type`'s mic overlay) through two rounds of feedback, then asked for the real thing. New `src/assistant/ui/` package (`theme.py`, `overlay.py`, `bridge.py`, `response_window.py`): a frameless never-takes-focus card, styled with a deliberately different palette from `echo-type`'s (warm carbon/bone chassis, four fixed "lamp" colors meaning state — vermilion/pewter/sodium/jade), extended with two things `echo-type` never needed: answer text shown in the card, and a clickable Confirm/Cancel gate replacing the console `y`/`n` for `create_calendar_event`/`delete_calendar_event`. Full mechanism writeup in `docs/CODEBASE.md`'s "Overlay UI (Phase 4b)" section.
  - **Built on PySide6 (Qt), after a tkinter version was built and rejected.** tkinter shipped with Python and echo-type uses it, but two rounds of visual fixes still looked cheap — the gap was a framework ceiling (no shadows, no true rounded corners, no letter-spacing, crude text rendering), not a tuning problem. **New ~100MB dependency**, in `requirements.txt`. Full story in docs/BUGS.md.
  - **No idle state, by Tyson's explicit call.** The window doesn't exist on screen until the hotkey goes down — appears already recording, never a blank pop-in.
  - **Mouse-click-only for the confirm gate, also Tyson's call.** Mouse clicks reach a no-activate window; keystrokes don't. Keyboard-driven Y/N is a real second mechanism (a temporary key hook, installed only while a confirmation is pending) and was deliberately deferred, not blocked by anything built here.
  - **"Open in window" for long answers** — a genuinely separate subprocess (`response_window.py`), mirroring `echo-type`'s own fallback popup pattern; clicking it also dismisses the card. Truncation is a character-count heuristic (`TRUNCATE_CHARS`), not real text measurement.
  - **Three bugs found by Tyson using it, all fixed:** the model denying its own tool results (root cause: `llm.py` had no system prompt at all — never really a UI bug), no loading state after clicking Confirm (panel sat frozen for 30-60s), and two mic glyphs rendering at once because the window wasn't shrinking when a panel hid, leaving stale pixels under a translucent background. All three in docs/BUGS.md.
  - **`processing` and `working` are separate states**, at Tyson's request: `processing` is the ~1-2s transcribe-and-decide blip; `working` means a tool is actually running (30-60s for connector tools) and names what it's doing. `llm.run()` gained an `on_tool` callback for this.
  - **Sized down** after first real use — it takes noticeably less screen now (confirm state went 511×261 → 409×207) with the same visual quality.
  - **Recolored to "Amethyst" on 2026-08-17**, at Tyson's request, from a second design mockup. Same layout — colors only. `theme.py`'s chassis/text ramp is now derived from the mockup's two anchor swatches via `theme.mix()` rather than hand-picked, so the brightness ordering (button < card body < border, text > label > meta) carries over unchanged; `LAMP_GATE` (confirm/sodium) was kept from the old palette since the mockup has no confirm-state swatch to source one from; `LAMP_ERR` is new — error previously just reused the recording color, and the new palette gives it its own. The mockup's "bar tip" swatch (a lighter violet, apparently meant for a base→tip gradient on the waveform bars) went unused — declined for this pass, current bars still taper by alpha, not hue. Not yet re-verified live; the "Verified" line above predates this and needs redoing against the new colors.
  - **Verified:** every state screenshotted and reviewed; confirm round-trip (worker thread blocking on `threading.Event()` while `app.exec()` runs on the main thread) correct for Confirm → `True`, Cancel → `False`, and an unanswered confirm → `False` on timeout; the post-confirm loading state; open-in-window spawning the subprocess and dismissing the card; the response window subprocess; `main.py` starting cleanly with GPU pinned and hotkey registered.
  - **Not yet verified:** that the window never steals focus from whatever app was focused before the hotkey, and the full voice→transcribe→tool→overlay path with real speech. Needs Tyson to test live.
- [ ] **Phase 5 — Polish & memory.** Config-driven tool registration, packaging as a
  background service. *(Renumbered from Phase 6/7 after wake word and TTS were dropped.)*
  - **File management — built, not yet verified live.** `search_files` un-deprioritized at
    Tyson's request (2026-08-17) and extended with `open_file` (not gated — non-destructive)
    plus `rename_file`/`move_file`/`delete_file` (gated). **This deliberately adds back a
    destructive surface Phase 3 removed** when `run_shell_command` was dropped, so the safety
    model is the substance here, not the tools:
    - **`tools._resolve_managed_path()` is the hard guarantee**, enforced in Python against
      `config` → `tools.manage_files.roots` — a *separate* list from `search_files.roots`, so
      widening what you can search never silently widens what can be deleted. `resolve()`
      before `is_relative_to()`, which is what defeats `..`/symlink/junction escapes. Same
      lesson as the `open_app` bug: schema wording only pressures the model, it never binds.
    - **Nothing is ever deleted — there is no delete in this project.** `delete_file` *moves*
      the file to a review folder (`config` → `tools.quarantine.folder`, default
      `C:\Users\tyson\Assistant Review`) which Tyson empties by hand. His call, replacing a
      Recycle Bin version built an hour earlier, and the better shape: **containment can't
      catch the realistic failure**, which is the model picking the wrong file *inside* the
      roots. Quarantine makes that cost nothing. It also dropped a dependency (`send2trash`,
      no longer used — uninstallable) and sidesteps Windows bypassing the Recycle Bin for
      oversized files or drives where it's disabled. Files keep their original location as a
      subpath, so the folder records where each came from; same-name collisions keep both
      copies; quarantined files are hidden from `search_files`. Still **named** `delete_file`
      on purpose — the name is the model's strongest matching signal for "delete this", and
      this project has two logged bugs about the model not calling the right tool.
    - **`open_file` refuses executables** — otherwise it restores the arbitrary-code-execution
      surface `run_shell_command` was dropped to remove, and Downloads is a managed root.
    - **Queued confirmations**, at Tyson's request: five actions produce five gates, each
      labelled `(2 of 5)`. Needed a **multi-round tool loop** (`llm.MAX_TOOL_ROUNDS`) so
      "find X then delete it" can chain — the old single-round loop couldn't express that.
      Declining one gate does *not* cancel the rest; each is asked independently.
    - **Verified:** 19 containment/refusal cases (`scripts/check_file_management.py`) and the
      queue + multi-round behaviour against a scripted fake Ollama client
      (`scripts/check_confirm_queue.py`). **Not verified live** — no real spoken file
      operation yet, and Ollama's willingness to actually *call* these tools is unproven
      (`drive_search` was dropped for exactly that reason). See docs/CODEBASE.md.
  - **Spoken confirm answers — done, verification split.** `src/assistant/voice_confirm.py`
    reads a spoken "confirm"/"cancel" as an answer to the Phase 4b gate. Turned out to need
    no conversation memory at all — see the Phase 4 note above. Verified except for real
    speech (still needs Tyson holding the key and talking) — see docs/CODEBASE.md.
  - **Short-term conversation memory — built, one real bug found and partially fixed.**
    `src/assistant/memory.py`'s `ConversationMemory` keeps a rolling window of the last
    `max_turns` (config default 30, raised from 12 on 2026-08-17 — see below) `(user_text, assistant_text)` pairs — never raw
    tool-call/tool-result messages — and expires the whole buffer after
    `idle_timeout_seconds` (config default 600 = 10 min) of no hotkey use. Wired into
    `llm.run()` via a new `history` param and into `main.py`'s `_handle_utterance()`;
    deliberately does **not** touch the confirm-gate path above. `scripts/check_memory.py`
    covers eviction/ordering/idle-expiry with no GPU/Ollama/network.
    - **Bug found live: memory suppressed tool re-calls, even when directly challenged.**
      A calendar follow-up, and two "are you sure?" challenges, all got answered straight
      from history with **no `Tool call:` log line at all** — see docs/BUGS.md. Fixed with a
      `CRITICAL:` imperative added to `llm.py`'s `_SYSTEM_PROMPT`, and the fix was actually
      **measured against the real local model** (not just asserted): reliably fixes both
      "are you sure" cases (0-2/5 → 5/5), but a **plain rephrase of the same question stayed
      at 0/5 across every wording tried — a known, open gap, not silently assumed fixed.**
      Full investigation and numbers in docs/BUGS.md.
    - **Side finding, also fixed and verified live:** the same log surfaced
      `calendar_events` silently collapsing what turned out to be a duplicate calendar
      event into one mention. `_CALENDAR_LOOKUP_INSTRUCTION` (`tools.py`) now asks it to
      flag same-title/same-time events as likely duplicates instead — confirmed live on
      the first retry, the overlay reported *"There's also another entry with a similar
      title, so it might be a duplicate."* The duplicate Chris event itself still needs
      manual cleanup in Google Calendar (`delete_calendar_event` will refuse to pick
      between two identical matches, by design). See docs/BUGS.md.
    - **Still needs:** a live spoken re-run of the "are you sure" sequence to confirm the
      `_SYSTEM_PROMPT` fix holds through the real hotkey/UI path (only measured directly
      against Ollama so far), and a decision on whether the plain-rephrase gap needs a
      structural fix (not just prompt wording) before this item is checked off.
  - **Context window fix — done, verified.** `llm.py`'s `ollama.chat()` calls never set
    `num_ctx`, so Ollama silently ran the model at its own runtime default of 4096 tokens —
    not the model's real 32k/40k max — confirmed live via `/api/ps`, not assumed. Now
    explicitly set to 16384 (`config` → `llm.num_ctx`), which is what let `max_turns` above
    move from 12 to 30: measured cost of that jump was ~0.2s of extra prefill time (0.16s→
    0.35s, warm), and raising `num_ctx` itself measured as a one-time ~8-12s reload with flat
    per-request speed afterward, not a recurring cost. See docs/BUGS.md.
  - **Persistent memory vault — built and verified live, 2026-08-17.** `src/assistant/vault.py`
    adds a second, durable memory on top of the short-term one above: a folder of markdown
    notes (an Obsidian vault, `memory.vault.folder`, default `C:\Users\tyson\Dawna Memory
    Vault`) that Dawna reads from on every turn and writes to only when explicitly asked.
    Retrieval is embedding-based (`nomic-embed-text`, a new ~274MB dependency) rather than a
    model-driven fetch — chosen after live-testing a "roadmap + fetch" pattern that measured
    4-5x slower and caused the model to call the wrong tool entirely (`notion_search` instead
    of the intended fetch tool), the same tool-misrouting class as `open_app`/`drive_search`.
    See docs/CODEBASE.md for the full mechanism and docs/BUGS.md for both live numbers.
    - Writes go through the new confirm-gated `add_vault_note` tool, and are append-only —
      never an overwrite — so a wrong or garbled write can't destroy existing content.
    - New `reset_memory` tool (spoken "forget this conversation") clears only the short-term
      `ConversationMemory`, never the vault — verified directly, not yet by real voice.
    - **Verified:** index build + real embedding vectors, retrieval correctness against real
      (not synthetic) content, the write path making a new fact retrievable in the same
      session without a restart, and the real `llm.run()` path end-to-end (correct answer,
      latency close to the no-vault baseline). `min_similarity` was tuned against real
      measured scores (0.5 → 0.42), not guessed — see docs/BUGS.md, and expect it to need
      revisiting as more, more varied notes accumulate.
    - **First live voice attempt found a real bug, now fixed:** "what do you know about me"
      hung the real running app for over a minute with no error and no way out. Root cause:
      `ollama.Client()` defaults to no request timeout at all (confirmed in the `ollama`
      package's own source, not assumed), so a stalled Ollama request blocked forever —
      pre-existing since Phase 2's `llm.py`, but `vault.py` doubled the exposure by adding
      an unbounded network call on every turn. Fixed with `config` → `llm.request_timeout_seconds`
      (90s), applied to every `ollama.Client()` call; verified the timeout itself actually
      fires (`httpx.ConnectTimeout` at the configured time, not a hang) and that a normal
      run of the same query succeeds correctly (24.45s). The original stall itself was not
      reproduced on demand, so it's confirmed fixed against *this failure mode*, not proven
      to have been the exact cause that one time. See docs/BUGS.md.
    - **Still not yet verified:** a clean, successful live-voice round-trip through the real
      hotkey/UI path (the first attempt hung, per above); a note hand-edited in Obsidian
      while Dawna is running is not picked up until the next sync (no live file-watcher, by
      design for this pass).

  - **Runtime optimization pass — done, 2026-08-18.** Tyson reported responses taking too
    long. Profiled stage by stage: the slowness was **model loading, not the model** —
    steady-state warm calls measured ~0.3s, but cold loads cost ~6.5s and were happening
    constantly. Three causes: no `keep_alive` (so Ollama unloaded idle models between
    bursts — the biggest lever), whisper lazy-loading on first transcription (2.52s), and
    an **orphaned `qwen2.5:7b-instruct` `llama-server.exe` holding ~4.5GB of VRAM** since
    the model upgrade, invisible to `/api/ps`, keeping GPU 0 at 98% full.
    - Fixed: `llm.keep_alive` ("2h") applied to every Ollama client incl. `vault.py`'s
      embedder, plus `main.py::_warm_up()` (daemon thread) to pay whisper + LLM load at
      startup instead of on the first utterance.
    - **Measured:** "what do you know about me" 24.45s → 1.78s; a cold session's first
      question 12.57s vs 1.90-3.70s warm.
    - **Still open:** the orphaned process needs a manual kill (Ollama's own unload API
      can't reclaim it — confirmed live). Until then GPU 0 stays ~98% and eviction
      pressure remains. Note `echo-type` also loads whisper onto the same card when
      running; its contribution is unmeasured. Full writeup in docs/BUGS.md.
    - **Note for future model changes:** `num_ctx` is *not* a latency lever — load time
      measured flat across 16384/8192/4096. Don't shrink it hoping for speed. Neither is
      `OLLAMA_FLASH_ATTENTION` — tested 2026-08-18 on a long prompt, decode went 55.2 →
      55.5 tok/s (noise) with *worse* wall-time variance, and was reverted.
  - **Memory benchmark + correctness pass — done, 2026-08-18.** Benchmarked every memory
    action (5 trials each) rather than guessing at runtime. Timings were fine; the value
    was that it checked *what happened*, not just how long it took — and found four
    correctness defects, all now fixed and re-verified. Full writeups in docs/BUGS.md.
    - **She contradicted her own memory.** A two-word collision: the vault injection
      called itself the user's *"notes"* while `_SYSTEM_PROMPT` ordered a tool call for
      any question about *"notes"* — so she called `notion_search` and answered *"I don't
      have access to your code style preferences"* with the answer already in context.
      `notion_search` 5/5 → 0/5; 2.10s → 0.71s; the 28s worst case gone.
    - **Asking about the GPU launched File Explorer.** `open_app(name="explorer")` fired
      5/5 on *"what GPU do I use?"* — a real side effect, predating the vault. The
      `open_app` instruction had no upper bound; now scoped to explicit open/launch
      requests. Spurious calls 5/5 → 0/5, real ones still 5/5.
    - **`add_vault_note` created competing duplicates** (root `tyson.md` vs the real
      `people/tyson.md`), and the duplicate *won retrieval* — so this was producing wrong
      answers, not just clutter. Bare names now match an existing note anywhere in the vault.
    - **Self-knowledge was improvised.** `vault.write_self_knowledge()` now regenerates
      `dawna/capabilities.md` from the real tool registry at every startup, so "what can
      you do?" can't drift from what she actually has.
    - **Threshold re-tuned 0.42 → 0.44** on the new distribution; margin is only ~0.02 and
      needs re-measuring as notes accumulate.
    - **Runtime, same pass:** `ollama.Client` was being constructed on every call (0.254s
      of pure overhead, 84% of vault retrieval). Now a shared cached client in
      `src/assistant/ollama_client.py` — retrieval 0.302s → **0.028s**, `llm.run()` 1.16s →
      **0.581s**. End-to-end queries are now 1.2-3.3x faster.
  - **`split_screen` tool — built and verified live (directly, not yet via voice), 2026-08-18.**
    Snaps two apps to the left/right halves of the screen, launching either one first via the
    existing `open_app` allowlist if it isn't already running. No confirmation gate — Tyson's
    call: moving/resizing a window is fully reversible and touches nothing outside the current
    session, closer to `open_app` than to a calendar/file write. All window work is ctypes calls
    into `user32`/`dwmapi` (no new dependency, no shelling out) — see docs/CODEBASE.md's
    "split_screen" section for the full mechanism.
    - **Two real bugs found live while building it, both fixed:** Calculator's visible window
      belongs to a shared host process (`ApplicationFrameHost.exe`), not the app's own process
      (`CalculatorApp.exe`) — a legacy-UWP hosting quirk, fixed by checking one level into child
      windows. And `explorer.exe` also owns the desktop icon layer ("Program Manager") and
      taskbar, which — being visible, titled, and full-screen — nearly got selected and resized
      as "explorer's window"; fixed by excluding known shell window classes. Windows happened to
      silently ignore the resize attempt on Program Manager during testing, but that was never a
      guarantee, so the exclusion is a real fix, not a hardening pass on something already safe.
    - **Also fixed:** the `calculator` and `vscode` entries in `open_app`'s config had no
      explicit `process` field, which is what let the above bugs surface — `calculator`'s
      launcher (`calc.exe`) is itself a transient stub, and `vscode`'s command is a `.cmd`
      script, so neither name could be inferred from the command path. Same fix shape as the
      GitHub Desktop stub bug (docs/BUGS.md): name the real process explicitly.
    - **Verified live:** calculator+explorer and chrome+vscode, with window rects read back
      independently after each run (not just trusting the tool's own return string) to confirm
      they land exactly on the work-area halves.
    - **Not yet verified:** through the real `llm.run()` tool-calling path with a spoken
      request, or against a genuine multi-window app (both test apps only had one window open).

  - **Live test-run bugs — fixed 2026-08-19.** Three reported by Tyson using it for real.
    Full writeups in docs/BUGS.md.
    - **Calendar went blind on the second question.** "What's on my calendar tomorrow" →
      correct; "what about Sunday" → *"no events"*. Diagnosed by scripting the sequence:
      **2 of 3 reproductions called no tool at all**, answering from the previous turn
      (one invented "Sunday, August 22" — a Saturday). This is the "plain rephrase" gap
      that had measured 0/5 against every system-prompt wording. Fixed structurally with
      `tools.VOLATILE_TOOLS`: calendar/email/Notion/web/file-search turns are stored as a
      **timestamped marker instead of their answer**, so nothing stale exists to reuse but
      the topic is still remembered. **4/4 after** (was 1/3).
    - **"VS Code" and "Google Chrome" were refused.** App matching was exact-key with a
      prefix fallback that only helps when you say *less* than the key. Now: exact →
      squashed (case/spaces/hyphens ignored) → config aliases (`tools.open_app_aliases`)
      → unambiguous prefix. **The allowlist stays a hard Python boundary** — every pass
      can only return a key that already exists, so matching got smarter without giving
      the model a new launch target. Also added `MIN_APP_PREFIX` (3) after finding `"g"`
      resolved to `github desktop`.
    - **Saying "google" opened Calendar — probable, not proven.** Both names were being
      refused outright at the time, so nothing in `open_app` opened anything; most likely
      Chrome later launched and restored a Calendar tab. The refusal is fixed; the
      calendar appearance is inference and would need the console log to confirm.
  - **Measured while investigating, worth not re-deriving:** conversation memory size is
    nearly free (0.63s at 0 turns vs 0.66s at 30), and toolset size is nearly free for
    latency too (+0.12s from 4 → 64 tools). What *does* degrade with toolset size is
    tool-choice accuracy once tools become confusable — 100% up to 32 tools, dropping to
    83% at 48+ when near-synonym tools were added (`get_current_time` lost to
    `system_clock` 3/3). So the constraint on growing the toolset is **distinctness, not
    size or brevity**. See docs/BUGS.md.

## Explicitly not doing

Both of these were on the roadmap and were **cut by Tyson on 2026-08-17**, after using
the assistant through Phase 4b. Don't re-add either, or propose work that assumes them,
without asking first.

- ~~**TTS / spoken output** (Piper)~~ — not wanted. The overlay card already shows the
  answer, and having it read aloud isn't the experience Tyson is after. This is why
  `web_search` synthesising prose instead of returning links is now about *readability*,
  not about having something to speak.
- ~~**Wake word / always-on listening** (openWakeWord)~~ — not wanted. Push-to-talk
  (hold Right Ctrl) is the intended and only trigger: "I seriously just want to be able
  to click a button and talk." This also means the mic is never passively open, which is
  a privacy win worth keeping. Practical consequence: the Phase 5 voice-confirm item
  above still gets its second utterance from a hotkey hold, not from ambient listening.

## Safety Rules (non-negotiable)

- Never execute a tool call that has side effects (shell commands, sending messages, deleting files, modifying calendar/system state) without an explicit confirmation step in the code path.
- `run_shell_command` must use an allowlist of permitted commands — never pass raw arbitrary strings straight to a shell.
- Don't add cloud API calls to the core assistant loop without asking me first — the point of this project is local-first.

## Code Conventions

- One tool = one function, with a matching JSON schema block (name, description, parameters) kept next to its function definition, not in a separate file, so they can't drift out of sync.
- **A tool description says what the tool DOES — never how to word an answer.** Descriptions are always-on context, shared by *every* request, so a phrasing instruction in one leaks into unrelated answers. This caused a real bug: asked to delete a *calendar* event, the assistant said it had moved it to the *file* review folder (docs/BUGS.md). Response shaping goes in `llm.py`'s `_SYSTEM_PROMPT`; what actually happened goes in the tool's **return value**, the only channel that appears exclusively when that tool really ran.
- Keep the STT, LLM/tool-loop, and UI layers in separate modules so each can be tested independently. `tools.py` never imports anything UI-related — a write tool takes an injected `confirm` callable instead, so it stays testable without a GUI (see `create_calendar_event`).
- Use type hints on all tool functions — this also makes it easier to keep the JSON schema and the actual function signature in sync.

## Repository

- Repo name: `dawna`
- Full project roadmap with detailed phase breakdown lives in Notion (linked in README).
