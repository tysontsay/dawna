# CLAUDE.md — Dawna (Digital Assistant for Web and Native Applications)

Context for Claude Code on this project. Read this before making changes.

**This file is instructions, not history.** What was built, why, and what broke
lives in [docs/CODEBASE.md](docs/CODEBASE.md) and [docs/BUGS.md](docs/BUGS.md).
Keep it that way — if you're about to add a paragraph here describing work you
just did, it belongs in one of those two files instead.

## Project Overview

A local, privacy-preserving voice assistant that:
1. Transcribes speech to text locally (reusing an existing Wispr Flow clone pipeline)
2. Sends the transcribed text to a local LLM (via Ollama) with a defined set of tools
3. Lets the model decide whether to respond in plain text or call a tool
4. Executes the requested tool in Python, asking for confirmation on actions with real side effects
5. Shows the answer in the overlay card (and prints it to the console)

**It is a push-to-talk, read-the-answer assistant — not a talking one.** No spoken
output and no wake word: see "Explicitly not doing" before proposing either.

Everything runs locally — no cloud APIs for the core loop. This is a learning project
as well as a portfolio piece, so code should be clean and well-commented, not just
functional.

## Communication Style

- Begin every response to me with "Hi Tyson" — no exceptions.
- Never add a `Co-Authored-By: Claude ...` trailer to commit messages on this project.
  GitHub reads that trailer and lists Claude as a co-author on the repo, which showed up
  publicly next to Tyson's name — removed on 2026-08-19 by rewriting and force-pushing
  history to strip it from every commit. This is Tyson's project alone.

## Developer Context

I'm a junior developer building this to learn agentic tool-calling patterns, not just to
ship it fast. When implementing features:
- Explain *why* a design choice was made, not just what the code does, in comments or commit messages.
- Prefer straightforward, readable code over clever abstractions.
- If a library or pattern is non-obvious, add a short comment explaining what it does.
- Flag anywhere I'll need to install a new dependency or system tool before running something.

## Safety Rules (non-negotiable)

- Never execute a tool call that has side effects (shell commands, sending messages,
  deleting files, modifying calendar/system state) without an explicit confirmation step
  in the code path.
- `run_shell_command` must use an allowlist of permitted commands — never pass raw
  arbitrary strings straight to a shell. (The tool is currently dropped; this stands if
  it ever returns.)
- Don't add cloud API calls to the core assistant loop without asking me first — the
  point of this project is local-first.
- **The Google Calendar token is read-only, and stays that way.** `SCOPES` in
  `google_calendar.py` is `calendar.readonly`, so Google itself refuses a write —
  a harder guarantee than any check in this repo. Calendar *writes* stay on the
  headless-Claude path. Widening that scope is a security decision, not a
  convenience one; ask first. `credentials.json` and `token.json` are gitignored
  and must never be committed.
- **No headless tool may ever run on Opus.** `--model` is always passed, defaulting to
  `tools.DEFAULT_HEADLESS_MODEL`. Omitting it silently falls through to the account
  default, which is Opus — that's how four tools ended up on it by accident.
  `scripts/check_headless_models.py` guards this.

## Standing Rules (learned the hard way — don't relitigate)

Each of these cost real debugging time. Full stories in docs/BUGS.md.

- **Tool-calling is non-deterministic. One passing test proves very little.** Measure
  over several trials, and check *what happened*, not just how long it took.
- **Python binds; schema and prompt wording only pressure.** The `open_app` allowlist
  and `_resolve_managed_path()` are hard boundaries because they're enforced in code.
  Never rely on a tool description to constrain the model.
- **A tool reporting that *nothing exists* deserves extra suspicion** — an empty
  calendar day, no search results, no matching file. That's been a real bug twice.
- **There is no delete in this project.** `delete_file` moves to the quarantine folder,
  which Tyson empties by hand. Keep the tool *named* delete — that's the model's
  strongest matching signal.
- **`model` is per-tool and is NOT a "smaller is better" dial.** Haiku was fastest on
  Notion *and* refused 2 of 3 times. Changing a tool's model is a correctness change.
- **`num_ctx` is not a latency lever** — measured flat across 4096/8192/16384. Don't
  shrink it hoping for speed. `OLLAMA_FLASH_ATTENTION` isn't one either (tested, no
  gain, worse variance, reverted).
- **nomic-embed-text's `search_query:`/`search_document:` prefixes make retrieval
  worse here**, not better — they lift false positives too. Tested and rejected.
- **The constraint on growing the toolset is distinctness, not size.** Tool-choice
  accuracy drops once two tools sound alike; latency barely moves with tool count.
- **Similarity is not relevance.** Vault retrieval routes by intent *before* it ranks
  by score — see `vault.route()`. Don't try to fix a routing problem with a threshold.
- **Dates are resolved in Python, never by a model.** `calendar_dates.resolve()`
  turns "next Sunday" into a real date before any request is made. Where English
  is ambiguous ("next Friday"), a convention is *chosen and documented* — and the
  resolved date is disclosed in the answer, which is what makes choosing safe.
  Don't move date handling back into a prompt.
- **Don't jump ahead to a later phase's functionality unless explicitly asked.**

## Hardware / Environment

- Windows machine, dual-GPU: RTX 3060 (12GB VRAM, UUID `GPU-3c8507f4-5815-784c-0060-0e03133b2ed8`),
  dedicated to AI/compute workloads (whisper, Ollama) + RTX 3060 Ti (8GB VRAM, UUID
  `GPU-2154c0cc-effb-e8bd-512c-7c3bb00b8d07`) driving the display, never touched by this
  app. Pinning is via `CUDA_VISIBLE_DEVICES` set to the compute card's UUID (see
  `config/default_config.json`), immune to index reordering.
- **Ollama is pinned separately, and NOT by anything in this repo.** It needs two
  **Windows user-level environment variables**, which live outside version control — a
  new machine/user needs them set again and nothing in the code will warn you:
  - `CUDA_VISIBLE_DEVICES=GPU-3c8507f4-5815-784c-0060-0e03133b2ed8`
  - `OLLAMA_VULKAN=0` — **required**: Ollama's Vulkan backend ignores
    `CUDA_VISIBLE_DEVICES`, and setting only the first one actually pushed a model *onto
    the display card*. See docs/BUGS.md.

  Verify via Ollama's server log: exactly one `inference compute` device (the 3060) and
  `OLLAMA_VULKAN:false`.
- **Restarting Ollama:** unload models first
  (`curl .../api/generate -d '{"model":"...","keep_alive":0}'`), wait for `/api/ps` to
  empty, *then* stop it. Killing `ollama.exe` directly orphans its `llama-server.exe`
  children, which keep holding VRAM invisibly — this is how ~4.5GB went missing for a
  day. See docs/BUGS.md.
- Ollama installed and running locally (`http://localhost:11434`)
- Python is the primary language for this project

## Tech Stack

| Layer | Tool | Notes |
|---|---|---|
| STT (speech-to-text) | faster-whisper (`small`, float16, GPU) | Ported from the `echo-type` Wispr Flow clone project (`C:\GitHub\echo-type`) |
| LLM + tool-calling | Ollama, model: `qwen3:8b` | Requires `think=False` on every `ollama.chat()` call — qwen3's default "thinking" mode measured 10-20x slower for no accuracy gain. |
| Overlay UI | PySide6 (Qt) | Frameless never-takes-focus card. Was tkinter first; swapped because tkinter can't do rounded corners, shadows, or decent text rendering. |
| Calendar reads | Google Calendar REST API, direct | Scope `calendar.readonly` — Google itself refuses a write. Needs `credentials.json` + a one-time `scripts/google_calendar_auth.py`. |
| Connector tools | Claude Code CLI, headless (`claude -p`) | Gmail/Notion/web, calendar *writes*, and a calendar-read fallback. Never Opus — see Safety Rules. |
| Embeddings (memory vault) | `nomic-embed-text` | ~274MB, via Ollama |
| Language | Python | |

There is deliberately no TTS row and no wake-word row — see "Explicitly not doing".

## Code Conventions

- One tool = one function, with a matching JSON schema block (name, description,
  parameters) kept next to its function definition, not in a separate file, so they
  can't drift out of sync.
- **A tool description says what the tool DOES — never how to word an answer.**
  Descriptions are always-on context shared by *every* request, so a phrasing
  instruction in one leaks into unrelated answers. This caused a real bug (asked to
  delete a *calendar* event, the assistant said it had moved it to the *file* review
  folder). Response shaping goes in `llm.py`'s `_SYSTEM_PROMPT`; what actually happened
  goes in the tool's **return value**, the only channel that appears exclusively when
  that tool really ran.
- Keep the STT, LLM/tool-loop, and UI layers in separate modules so each can be tested
  independently. `tools.py` never imports anything UI-related — a write tool takes an
  injected `confirm` callable instead, so it stays testable without a GUI.
- Use type hints on all tool functions — this also keeps the JSON schema and the actual
  function signature in sync.

## Docs

- [docs/CODEBASE.md](docs/CODEBASE.md) — the map of the code as it exists today:
  directory layout, data flow, threading model, every mechanism, "where to change what."
  **Keep it up to date**: any change that adds, removes, renames, or rewires a module
  updates this file in the same change.
- [docs/BUGS.md](docs/BUGS.md) — every bug: symptom, root cause, fix, and whether it's
  actually been verified live. Also the home for measurements worth not re-deriving.
- [docs/BENCHMARKS.md](docs/BENCHMARKS.md) — how long every tool actually takes, with
  trial counts and a correctness column. **Generated** by `scripts/benchmark_tools.py` —
  re-run it rather than editing the file. Paid and side-effecting tools are opt-in tiers.
- [docs/dawna-roadmap.md](docs/dawna-roadmap.md) — the original phase-by-phase plan.

## Build Phases

Built incrementally. Detail for every phase lives in docs/CODEBASE.md (mechanisms) and
docs/BUGS.md (what broke) — this is status only.

- [x] **Phase 0** — Model & tool-calling proof of concept
- [x] **Phase 1** — STT pipeline (hold-to-talk → faster-whisper → console)
- [x] **Phase 2** — Basic tool-calling loop (`llm.py` + `tools.py`)
- [x] **Phase 3** — Expand toolset (`web_search`, more `open_app` entries)
- [ ] **Phase 4** — Claude connector tools (calendar, Gmail, Notion; create/delete events)
- [ ] **Phase 4b** — Overlay UI (`src/assistant/ui/`, PySide6, confirm gate)
- [ ] **Phase 5** — Polish & memory (file management, conversation memory, memory vault,
      `split_screen`, voice confirm, runtime optimization). Remaining: config-driven tool
      registration, packaging as a background service.

## Open / Not Yet Verified

The running list of what's built but unproven, and what needs cleaning up. **Check
things off here as they're verified live.**

**`search_files` is slow end-to-end for a reason worth fixing (2026-08-23):**
the tool itself takes 0.038s, but a spoken "find my pdf files" takes **10.6s**
— the local model spends ~10.5s *writing out* 20 full Windows paths. Compare
`calendar_events` at 1.19s. The fix is in what the tool RETURNS (filenames plus
parent folder, capped, rather than 20 absolute paths), not in the search. Not
done — flagged by `scripts/benchmark_tools.py --end-to-end`.

**Needs a real spoken test through the hotkey/UI path:**
- File management tools — no real spoken file operation yet, and Ollama's willingness to
  *call* them is unproven (`drive_search` was dropped for exactly that reason).
- Voice confirm (`voice_confirm.py`) — verified except for real speech.
- Conversation memory's "are you sure" fix — only measured directly against Ollama.
- Memory vault — a clean, successful live-voice round-trip (the first attempt hung).
- `split_screen` via `llm.run()` with a spoken request, and against a genuine
  multi-window app. Also worth re-testing Spotify specifically.
- Overlay: that the window never steals focus from whatever app was focused before.
- Overlay: the "Amethyst" recolor hasn't been re-verified live since the palette change.

**Untested / partially tested tools:**
- `delete_calendar_event` — only exercised through the confirmation-*decline* path.
  Verify against a disposable test event before trusting it on anything real.
- `create_calendar_event` — its no-duplicate fix has not been re-verified live.
- Both are set to `sonnet` but have never been exercised at that model.

**Vault — measured 2026-08-21, no longer open:**
- `min_similarity` 0.44 is **confirmed correct**: 17/17 on the labelled query set,
  HIT min 0.454 vs MISS max 0.427, so anything in 0.427–0.454 works. Re-run
  `scripts/measure_vault_retrieval.py` (needs Ollama) whenever notes are added.
- Index rebuilt. Note `INDEX_VERSION` is now 3 — index keys are POSIX paths, after
  a bug where Windows backslash keys never matched `SELF_KNOWLEDGE_NOTE`, so the
  capabilities note kept competing on similarity despite being excluded.

**Manual cleanup owed in Google Calendar:**
- 2 duplicate "Work" events on Aug 19/20.
- A duplicate "Chris" event. `delete_calendar_event` will refuse to pick between two
  identical matches, by design — so this is a by-hand job.

**Direct Google Calendar API — verified live 2026-08-23.**
Calendar *reads* call the API directly (`src/assistant/google_calendar.py`), with
dates resolved in Python (`src/assistant/calendar_dates.py`). Writes stay on the
headless-Claude path so the token never needs a scope that can modify a calendar.
**~19s → 0.13s median** (5 trials, 5/5 correct); 1.24s on the first call after
startup, which builds the client. See docs/BENCHMARKS.md.

Confirmed live through the hotkey/UI path by Tyson on 2026-08-23 — noticeably
~15s faster in real use. End-to-end through `llm.run()`: **1.19s median** (5
trials, 5/5 correct tool).

Still unproven: a silent token refresh after the first hour.

**`gmail_search` / `notion_search` still pay ~2s of MCP startup per call.**
`web_search` got `--strict-mcp-config` (measured 4.48s -> 2.53s of pure startup;
see docs/BUGS.md), but these two can't simply have it — their own MCP server is
the only tool they have. The fix is `--strict-mcp-config --mcp-config <just
their server>`; **not done**, needs each server's config JSON.

**Next planned work:**
- Config-driven tool registration, and packaging as a background service
  (the remaining Phase 5 items).

## Explicitly not doing

Both were on the roadmap and were **cut by Tyson on 2026-08-17**, after using the
assistant through Phase 4b. Don't re-add either, or propose work that assumes them,
without asking first.

- ~~**TTS / spoken output** (Piper)~~ — not wanted. The overlay card already shows the
  answer. This is why `web_search` synthesising prose instead of returning links is
  about *readability*, not about having something to speak.
- ~~**Wake word / always-on listening** (openWakeWord)~~ — not wanted. Push-to-talk
  (hold Right Ctrl) is the intended and only trigger: "I seriously just want to be able
  to click a button and talk." The mic is never passively open, which is a privacy win
  worth keeping.

## Test Scripts

All offline (no GPU, Ollama, network, or Claude CLI) unless noted:

| Script | Covers |
|---|---|
| `scripts/check_headless_models.py` | No headless tool can reach Opus |
| `scripts/check_calendar_cache.py` | Calendar prefetch: day matching, expiry, midnight rollover |
| `scripts/check_calendar_dates.py` | Date phrases → literal dates, event formatting, bounded+paginated API query |
| `scripts/check_vault_routing.py` | Vault intent routing and note chunking |
| `scripts/check_file_management.py` | Path containment and refusal cases |
| `scripts/check_memory.py` | Conversation memory eviction, ordering, idle expiry |
| `scripts/check_confirm_queue.py` | Queued confirmations, multi-round tool loop |
| `scripts/check_tool_calling.py` | **Needs Ollama.** Model tool-calling proof of concept |
| `scripts/measure_vault_retrieval.py` | **Needs Ollama.** Re-tunes `min_similarity` |
| `scripts/benchmark_tools.py` | **Not a check.** Times every tool; writes docs/BENCHMARKS.md |

`scripts/google_calendar_auth.py` is **not** a check script — it is the one-time,
interactive Google sign-in, run by hand. The assistant never runs it: the OAuth
browser flow would look exactly like a hang inside the voice loop.

## Repository

- Repo name: `dawna`
- Full project roadmap with detailed phase breakdown lives in Notion (linked in README).
