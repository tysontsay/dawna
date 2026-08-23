# Codebase map

Where everything lives, and how one dictation flows through the code. This file is
meant to stay in sync with the code — whenever a phase adds/removes/renames a
module, this file gets updated in the same change.

> Looking for what phase we're on? That's [dawna-roadmap.md](dawna-roadmap.md)
> and the phase checklist in [CLAUDE.md](../CLAUDE.md). Looking for a specific bug's full story?
> That's [BUGS.md](BUGS.md). This file is only the map of the code as it exists today.

## Directory layout

```
dawna/
├── main.py                     # Entry point. Acquires a named-mutex single-instance
│                                # lock, loads config, pins the GPU, constructs the
│                                # Tk root + overlay, wires hotkey → recorder →
│                                # transcriber → LLM loop → overlay + console print.
├── requirements.txt            # Python deps (faster-whisper, sounddevice, keyboard,
│                                # ollama, CUDA DLL wheels, google-api-python-client,
│                                # python-dateutil, tzdata)
├── credentials.json            # NOT COMMITTED (gitignored). The Google OAuth client
│                                # for the Calendar API. Identifies the app.
├── token.json                  # NOT COMMITTED (gitignored). The live read-only grant
│                                # to the real Google account - enough on its own to
│                                # read the calendar. Written by
│                                # scripts/google_calendar_auth.py.
├── config/
│   ├── default_config.json     # Every setting, with defaults. Committed. GPU UUID,
│   │                            # whisper model, hotkey, LLM model, and the
│   │                            # open_app allowlist / search_files root all live here.
│   └── settings.json           # NOT created yet. Your local overrides only, if you
│                                # ever want to change a default without editing the
│                                # committed file. Gitignored.
├── docs/
│   ├── CODEBASE.md             # This file.
│   ├── BUGS.md                 # Full story behind every bug found and fixed.
│   └── dawna-roadmap.md         # Original phase-by-phase plan and estimates.
├── scripts/
│   ├── check_tool_calling.py   # Phase 0 smoke test: does the Ollama model reliably
│   │                            # emit structured tool calls? (fake get_weather tool)
│   ├── check_voice_confirm.py  # Spoken yes/no classification table. No GPU, no
│   │                            # Ollama, no network - pure string work, so it's
│   │                            # cheap to re-run after editing the word lists.
│   ├── check_memory.py         # ConversationMemory eviction/ordering/idle-expiry
│   │                            # checks. Same no-GPU/no-Ollama/no-network shape.
│   ├── check_file_management.py # The file-management containment rules: what
│   │                            # _resolve_managed_path allows and refuses,
│   │                            # incl. '..' escapes. Runs in a temp dir.
│   ├── check_confirm_queue.py  # Queued confirmations ("2 of 5") and the
│   │                            # multi-round tool loop, against a scripted
│   │                            # fake Ollama client.
│   ├── check_headless_models.py # Guard: no headless tool may reach Opus. Builds
│   │                            # each command with subprocess.run stubbed and
│   │                            # asserts --model is present and not Opus.
│   ├── check_calendar_cache.py # The prefetch cache: which questions may be
│   │                            # served from a cached day, entry expiry, and
│   │                            # the rollover past midnight.
│   ├── check_calendar_dates.py # Python date resolution ("next Sunday" -> a real
│   │                            # date) at two fixed "todays", event formatting,
│   │                            # and that the Calendar query is bounded and
│   │                            # fully paginated (against a fake service).
│   ├── check_vault_routing.py  # Vault intent routing and note chunking.
│   ├── measure_vault_retrieval.py # NEEDS OLLAMA. Scores a labelled query set to
│   │                            # re-tune min_similarity.
│   └── google_calendar_auth.py # NOT a test. The one-time, interactive Google
│                                # sign-in that writes token.json. Run by hand.
├── src/assistant/
│   ├── config.py                # Loads default_config.json, overlays settings.json
│   ├── gpu.py                   # CUDA_VISIBLE_DEVICES pinning + nvidia pip-wheel DLL paths
│   ├── audio.py                 # Recorder: mic capture via sounddevice (start/stop)
│   ├── hotkeys.py                # Global hold-to-talk hotkey (keyboard lib)
│   ├── transcriber.py            # faster-whisper wrapper + hallucination filtering
│   ├── voice_confirm.py          # classify(text) -> True/False/None: reads a spoken
│   │                              # "confirm"/"cancel" as an answer to the confirm
│   │                              # gate. Fixed word lists, no LLM. See "Answering
│   │                              # the confirm gate by voice" below.
│   ├── memory.py                 # ConversationMemory: a rolling window of recent
│   │                              # (user, assistant) text turns, so follow-ups
│   │                              # like "what about tomorrow" have context. See
│   │                              # "Short-term conversation memory" below.
│   ├── vault.py                  # Persistent, cross-session memory: embedding
│   │                              # retrieval over a folder of markdown notes
│   │                              # (an Obsidian vault). sync_index/retrieve/
│   │                              # add_note/write_self_knowledge. See
│   │                              # "Persistent memory vault" below.
│   ├── calendar_dates.py         # "next Sunday" -> a real date, in PYTHON. No
│   │                              # imports from this project, no clock (today
│   │                              # is injected), so every phrase is testable.
│   │                              # See "Date resolution moved into Python".
│   ├── google_calendar.py        # Direct, READ-ONLY Google Calendar REST access
│   │                              # (calendar.readonly). Replaced the headless
│   │                              # Claude subprocess for calendar lookups. Loads
│   │                              # token.json; never runs the browser flow.
│   ├── calendar_cache.py         # Background prefetch of today/tomorrow. Takes
│   │                              # an injected fetch_day, which is what let the
│   │                              # fetcher underneath it be swapped whole.
│   ├── ollama_client.py          # One shared, reused ollama.Client per
│   │                              # (host, timeout). Constructing one measured
│   │                              # 0.254s - pure overhead that was being paid
│   │                              # on every turn. See docs/BUGS.md.
│   ├── tools.py                  # The tools themselves: one function + its JSON
│   │                              # schema side by side. get_current_time,
│   │                              # search_files, open_file, rename_file,
│   │                              # move_file, delete_file (see "File
│   │                              # management" below), open_app, web_search,
│   │                              # calendar_events, create_calendar_event,
│   │                              # delete_calendar_event, gmail_search,
│   │                              # notion_search (these shell out to a headless
│   │                              # Claude CLI call via the shared
│   │                              # _run_headless_claude() helper - see
│   │                              # "web_search" and "Calendar / Gmail /
│   │                              # Notion connector tools" below; calendar_events
│   │                              # now only does so as a FALLBACK, reading the
│   │                              # Calendar API directly first), add_vault_note
│   │                              # (confirm-gated write to the memory vault) and
│   │                              # reset_memory (clears ConversationMemory only)
│   ├── llm.py                    # The tool-calling loop: Ollama chat → execute any
│   │                              # requested tool → feed result back → final answer
│   └── ui/                       # The overlay - a floating card shown while
│       ├── theme.py               # dictating/answering/confirming. Built on
│       ├── bridge.py               # Qt (PySide6); modelled on echo-type's
│       ├── overlay.py              # overlay but restyled, and extended with
│       └── response_window.py      # response text + a confirm gate that
│                                    # project never needed. See "Overlay UI
│                                    # (Phase 4b)" below.
└── CLAUDE.md                    # Project context/instructions for Claude Code (must
                                   # stay at repo root - Claude Code auto-loads it from
                                   # here every session; docs/ files need to be pointed to)
```

STT was ported from an earlier project, `echo-type` (`C:\GitHub\echo-type`), which
does the same job as part of a full dictation tool. The overlay UI (`src/assistant/ui/`)
was later ported from the same project's `src/echotype/ui/` - window mechanics and
animation-loop shape carried over near-verbatim, restyled with this project's own
palette. Not carried over: echo-type's tray icon, clipboard injection, Ollama
cleanup pass, or History/Settings window - none of those apply here.

## Data flow of one utterance (Phase 2-4b — STT + tool-calling + overlay)

```
 hold Right Ctrl                                    release Right Ctrl
       │                                                    │
       ▼                                                    ▼
 hotkeys.py ──► main.on_start()                     main.on_stop()
                     │                                      │
                     ▼                                      ▼
              Recorder.start()                    Recorder.stop() → numpy
              (audio.py, mic                       float32 audio @ 16kHz
               starts filling         ui.post(overlay.show_processing)
               a buffer)                                    │
              ui.post(overlay.               spawns a worker thread so the
                show_recording)              keyboard listener stays free ──┐
                                                                            ▼
                                                              transcriber.py
                                                              faster-whisper on
                                                              the pinned GPU
                                                              • vad_filter trims
                                                                internal silence
                                                              • drops hallucinated/
                                                                low-confidence segments
                                                                            │
                                                                       raw text
                                                                            ▼
                                                     llm.run(text, cfg, confirm=ui.confirm)
                                                                            │
                                    ┌───────────────────────────────────────┤
                          model asks for a tool                    no tool needed
                                    │                                       │
                                    ▼                                       │
                    tools.py — dispatch by name                             │
                      • get_current_time()                                  │
                      • search_files(query)   [read-only, scoped]           │
                      • open_app(name)        [allowlist only, no shell]    │
                      • web_search(query)     [shells out to headless       │
                        (+ 6 more connector     Claude CLI - see below]      │
                         tools, same pattern)                                │
                      • create_calendar_event/delete_calendar_event         │
                        [call confirm(message) first - blocks THIS thread   │
                         until UiBridge.confirm() gets an answer: a click,  │
                         or a spoken "confirm"/"cancel" from a second       │
                         hotkey hold - see below]                          │
                                    │                                       │
                          result appended as a                              │
                          {"role": "tool"} message                          │
                                    │                                       │
                                    ▼                                       │
                       second Ollama call, now with                         │
                       the tool result in context                           │
                                    │                                       │
                                    └───────────────┬───────────────────────┘
                                                    ▼
                              print(f"assistant: {answer}")
                              ui.post(overlay.show_response, answer)
```

That's the whole path — the final answer is printed to the console *and* shown in
the overlay pill, and that is where it stops. Speaking the answer aloud was on the
roadmap and was **dropped** (2026-08-17); so was the wake word, which is why the
only entry point in this diagram is a hotkey hold. See CLAUDE.md's "Explicitly not
doing" before adding either.

## The two-call pattern, and why

`llm.run()` calls Ollama up to **twice** per utterance. The first call sends your
text plus every tool schema; the model either answers directly (done — one call)
or replies with a `tool_calls` list instead of prose. In that second case we run
the tool locally, append its output as a `{"role": "tool"}` message, and call
Ollama *again* so the model can turn the raw result into a sentence.

That second call is what separates `"Sunday, August 16, 2026 at 01:02 AM"` from
"It's just after 1am on Sunday" — without it we'd only have the tool's raw return
value and no natural-language answer. It also means a tool's return value should be
plain readable text, since the model reads it as context.

**The system prompt is load-bearing, not boilerplate.** `llm._SYSTEM_PROMPT`
tells the model its tools are real and already executed, and that a tool result
is accomplished fact. Without it, that second call is where things fall apart:
`qwen2.5:7b-instruct` reverts to a generic chat-assistant persona and *denies
its own tool results* — it opened Claude, then replied "Claude is not a tool or
application that I can open. I am Qwen…", and did the same to Spotify 2 times
in 3. Attaching `tool_name` to the tool message didn't help; a more assertive
tool-result string didn't help; the system prompt took both cases to 3/3. See
docs/BUGS.md for the full comparison. It also asks for short, conversational
answers, since these get read aloud eventually (and shown in a small pill now).

## Threading model

| Where | What runs there | Why |
|---|---|---|
| Main thread | blocks on `app.exec()` (Qt) | Qt's event loop *must* run on one specific thread and own every widget - since Phase 4b this thread doubles as "keep the process alive" |
| `keyboard` listener thread | hotkey press/release callbacks | provided by the `keyboard` library; callbacks are kept tiny (start/stop the recorder, `ui.post()` an overlay state change) |
| Worker thread (one per utterance) | `transcriber.transcribe()` → `llm.run()` → tool execution | transcription and the LLM round-trips take real time — running them on the hotkey thread would make the *next* key press feel laggy. Also where `create_calendar_event`/`delete_calendar_event` block on `ui.confirm()` waiting for a click - see "Overlay UI" below |

Nothing outside `src/assistant/ui/` may touch a widget directly except via
`UiBridge.post()`/`UiBridge.confirm()` - touching one from the wrong thread is
undefined behaviour in Qt (and corrupts tkinter outright, which is why
echo-type has the same bridge).

## Single-instance guard

`main()` calls `_acquire_single_instance()` before doing anything else. It opens
a named Windows mutex (`Dawna_SingleInstance`) via
`kernel32.CreateMutexW`; if `GetLastError() == ERROR_ALREADY_EXISTS` (183), a
second instance was already running and this one logs a warning and exits
immediately instead of starting up.

This exists because the `keyboard` library's global hotkey hook is
per-process, not per-hotkey — Windows lets multiple processes register the
same key. Two copies of this app were once left running by accident during
testing, so a single hold-to-talk triggered *both*, running two concurrent GPU
transcriptions and two concurrent `web_search` calls competing for CPU and
network. Ported from `echo-type`'s `_acquire_single_instance()`
(`C:\GitHub\echo-type\src\echotype\app.py`); unlike echo-type (a tray app with
no console), this one just prints and exits rather than popping a
`MessageBoxW`, since there's always a console attached here.

**Dev note:** if `main.py` is killed via Git Bash's `kill` (as opposed to
`Stop-Process` in PowerShell, or Ctrl+C in the console it's actually running
in), the OS-level process sometimes survives the signal on this Windows
setup - the mutex then stays held, and the *next* launch correctly reports
"already running" even though nothing looks alive. Check `Get-Process
python` in PowerShell before assuming the guard itself is broken.

## GPU pinning — the one invariant to preserve

This machine has two GPUs. `gpu.apply_gpu_pinning()` sets `CUDA_VISIBLE_DEVICES`
to the **RTX 3060 (12GB)** — the card with no display attached — before any CUDA
code runs. The **RTX 3060 Ti (8GB)** drives the monitors and is never touched.
After pinning, the 3060 becomes CUDA device 0 *inside this process only*, which
is why `transcriber.py` passes `device_index=0` — that's intentional, not a bug.

If the GPU setup ever changes, update `gpu.cuda_visible_devices` in
`config/default_config.json` (get UUIDs from `nvidia-smi -L`).

**Known gap:** this pinning only covers *this Python process*. Ollama runs as a
separate process started outside the app, so it never sees our
`CUDA_VISIBLE_DEVICES` and picks its own GPU. In practice it favors the card with
the most free VRAM — the 3060 — so it lands correctly today, but that's Ollama's
heuristic, not our guarantee. `echo-type` solved this with an `ollama_boot.py`
that launches its own pinned server; porting that is deferred to a polish phase.
Verify with `nvidia-smi` if it ever matters.

## search_files

Read-only, and scoped to the folders in `config/default_config.json` →
`tools.search_files.roots`. Two things about this machine specifically:

- **`C:\Users\tyson\Documents` is an empty stub** — OneDrive redirected the real
  Desktop and Documents into `C:\Users\tyson\OneDrive`. Pointing the search there
  is why it found nothing at first. The configured roots are OneDrive and
  Downloads.
- **Matching is per-word, not one literal substring.** Every word in the query has
  to appear somewhere in the file name, in any order. Spoken queries are naturally
  multi-word ("my tyson resume") while real file names glue words together with
  underscores and dates (`Tyson_Tsay_Resume_SpaceX.pdf`), so a single-substring
  match missed almost everything.

It matches **file names only, never file contents** — the schema description says
so explicitly, because an earlier vaguer wording let the model tell the user it had
searched "files containing the word budget", which was not what happened.

## File management — `open_file` / `rename_file` / `move_file` / `delete_file`

The first tools in this project that **modify the user's filesystem**, so the
safety model matters more than the feature set. Three layers, in descending
order of how much they can be trusted:

1. **`_resolve_managed_path()` — the hard guarantee, in Python.** Every path
   the model supplies is `resolve()`d and then checked with `is_relative_to()`
   against `config` → `tools.manage_files.roots`. Nothing in this section
   touches a path that didn't come through it.
2. **The confirm gate** — a human sees the exact resolved path, size, and
   last-modified date before any write. Reuses the Phase 4b overlay gate, so
   it's clickable *or* spoken. The date is there because "delete my *old*
   draft" is a recency claim, and a date is how a wrong pick gets caught at a
   glance.
3. **Nothing is ever deleted** — "delete" means "move to the review folder",
   which the user empties by hand. So even a confirmed mistake is a move, and
   the bytes are still there afterwards.

Only layer 1 actually binds. The `open_app` bug (docs/BUGS.md) is the standing
proof that schema wording merely *pressures* the model — so "the model asked
for it" is never sufficient reason to touch a file, especially when the path
was chosen from `search_files` output the model may have mis-copied, from a
request that may have been mis-transcribed.

**Order matters in the containment check:** `resolve()` first, `is_relative_to()`
second. `resolve()` collapses `..`, symlinks, and Windows junctions into a real
location, so `OneDrive\..\..\Windows\System32\...` is compared as what it
points at rather than as the string it was written as. A string-prefix check
would pass that happily. Covered by `scripts/check_file_management.py`.

**`manage_files.roots` is deliberately a separate config list from
`search_files.roots`**, even though they currently hold the same paths:
widening what you can *search* should never silently widen what can be
*deleted*.

**`open_file` refuses executables** (`_UNSAFE_OPEN_SUFFIXES`: `.exe`, `.bat`,
`.ps1`, `.lnk`, …). Opening a file hands it to whatever Windows registered for
that extension, which for those means "run this code" — and Downloads is a
managed root. `run_shell_command` was dropped in Phase 3 precisely to remove
arbitrary code execution from this project; `open_file` on a freshly
downloaded installer would quietly put it back. Refused outright rather than
gated, because "open setup.exe?" is a confirmation that looks entirely
reasonable and tells the user nothing about what they're agreeing to.

**`delete_file` does not delete. There is no delete anywhere in this project.**
It moves the file to the review folder (`config` → `tools.quarantine.folder`),
and emptying that folder is a manual job the user does in Explorer.

Tyson's call, replacing a Recycle Bin implementation that had shipped an hour
earlier — *"instead of having a delete thing at all, we just have a separate
folder... that I can look over and delete later."* It is the better shape, for
a reason worth keeping in mind when adding any future write tool: **containment
cannot catch the realistic failure here.** The dangerous mistake isn't reaching
outside the roots (layer 1 handles that) — it's the model picking the *wrong
file inside* them, from a misheard request or a mis-copied path. Both roots are
full of the user's real files, so no static rule distinguishes right from
wrong, and the confirm gate only helps if the path actually gets read.
Quarantine makes that failure cost approximately nothing.

It also removed two caveats the Recycle Bin version couldn't fix: Windows
bypasses the bin entirely for oversized files or drives where it's disabled,
and the bin is a poor surface for reviewing "what has this thing been
touching?". And it dropped a dependency (`send2trash`) rather than adding one.

Three details that make the folder trustworthy:

- **Files keep their original location as a subpath** —
  `Assistant Review\OneDrive\Documents\resume.pdf`. Same-named files from
  different folders don't collide, and the folder *is* the record of where
  everything came from, so restoring is dragging it back up the same path. A
  flat folder would need a manifest, and a manifest is one more thing to fall
  out of sync with reality.
- **Quarantining the same path twice keeps both** (`doomed (2).txt`) — never
  overwrite, since overwriting destroys exactly what the folder exists to
  preserve.
- **The destination is never model-supplied.** It comes from config and is
  derived from the source. The model chooses only *what* to quarantine.

**Quarantined files are excluded from `search_files`.** They're the ones
already marked for disposal, so surfacing them next to the real copy would
invite precisely the wrong-file mistake quarantine exists to make cheap. (The
shipped config puts the folder outside the search roots anyway; the exclusion
matters if you move it inside one, e.g. into OneDrive.)

**The tool is still *named* `delete_file`.** Deliberate: the schema name is the
strongest signal the model has when matching "delete this file" to a tool, and
this project has two logged bugs about the model failing to call the right tool
(`open_app` substituting, `drive_search` never firing). A truthful-but-obscure
`quarantine_file` would trade a real reliability risk for a naming nicety. The
schema *description* carries the honesty — it states plainly that nothing is
deleted and tells the model to say so, which is what the user hears back.

**Other refusals worth knowing:** `rename_file` rejects any new name
containing a path separator (that would be a covert *move*, potentially out of
the managed roots, under a confirmation that said "rename"); both rename and
move refuse to overwrite an existing file; and a managed root itself can never
be renamed or deleted.

## Queued confirmations and multi-round tool calling

Two changes in `llm.py` that file management forced, both useful beyond it.

**`MAX_TOOL_ROUNDS` (5) — the loop is no longer single-round.** The original
two-call pattern gave the model exactly one shot at tools and then a final
call with none, which cannot express "delete my old drafts": that needs
`search_files` first, then `delete_file` on what it found. `run()` now loops —
model asks for tools, we run them, model sees results, repeat — returning as
soon as it answers in prose. The cap exists because nothing stops a model
asking for the same search forever; on hitting it, one final call with **no
tools** forces a text answer, which is exactly what the old version did
unconditionally, kept as the backstop.

**`_positional_confirm()` — a queue of gates is legible.** When one utterance
triggers several writes, each gate on its own looks identical to the last, and
a queue is indistinguishable from a stuck UI. Gates are now prefixed
`(2 of 5)`. A lone gate is left unwrapped, since `(1 of 1)` is noise.
`tools.CONFIRM_REQUIRED` is the single source of truth for which tools gate,
and `llm.py` counts against it.

The count is **per round, not per utterance**: a later round's calls don't
exist yet, so any total spanning them would be a guess, and a confirmation
that misstates how many are coming is worse than one that doesn't mention it.

**Declining one gate does not cancel the others** — each is asked
independently. Predictable, but it does mean a model that queues five
unwanted deletions costs five refusals. If that turns out to be annoying in
real use, a "cancel the rest" action on the overlay is the fix.

Both behaviours are covered by `scripts/check_confirm_queue.py`, which scripts
a fake Ollama client so the tool calls are exactly the ones being tested — no
GPU, model, or network needed.

## The open_app allowlist

`open_app()` can only launch something listed in `config/default_config.json` →
`tools.open_app`. It never builds a path itself and never touches a shell, so the
worst case for a misheard or hallucinated app name is "Unknown app", not a
surprise process. Each value is one of two shapes:

| Shape | Use when | Example |
|---|---|---|
| A string | The app is a normal `.exe` you can point at | `"chrome": "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"` |
| A list (command + args) | Launching needs arguments | `"echotype": ["C:\\GitHub\\echo-type\\.venv\\Scripts\\pythonw.exe", "C:\\GitHub\\echo-type\\main.py"]` |

**Microsoft Store apps (Claude, Spotify) are the case that forces the list shape.**
They have no stable `.exe` path — their `WindowsApps` folder is permission-locked
and the version number is baked into the path, so it breaks on every update.
Launch them by app ID instead: `["explorer.exe", "shell:AppsFolder\\<AppID>"]`.
Get the ID from PowerShell with `Get-StartApps`.

Two conveniences worth knowing, both in `tools.open_app()`:

- **Names are matched case-insensitively**, and if there's no exact match it falls
  back to an *unambiguous* prefix match — so "open GitHub" finds the `github
  desktop` entry, while a vague `"c"` is refused rather than picking blindly
  between calculator/chrome/claude.
- **The schema is built from the config** (`build_open_app_schema()`), so the app
  list the model is told about can't drift from the list it's actually allowed to
  open. Adding a line to the config is genuinely all it takes.

### Schema wording is behaviour, not decoration

The `open_app` parameter description first read *"The app to open. Must be one
of: &lt;list&gt;"*. That reads as sensible and is actively harmful: the model treated
it as "always pick something from this list", so **"Open Discord" launched VS Code
or Claude instead — 9 times out of 15 measured attempts.** Rewriting it to tell the
model to pass the requested name through verbatim and never substitute took that
to **0 of 15**, with installed apps still recognised 9/9.

Two takeaways for future tools:

1. A parameter description is an *instruction the model follows*, not a comment.
   Wording that implies "always choose from these" invites confident wrong answers
   when nothing matches. Leave the model a way to express "what you asked for
   isn't here."
2. An `enum` is not a safety mechanism here — Ollama doesn't enforce it, so it only
   applies the same "pick from this list" pressure without any guarantee. The real
   guarantee is `open_app()` only running commands already written in the config.

Both failure modes were caught by looping the same prompt several times rather
than trying it once. Tool-calling behaviour is non-deterministic, so a single
successful test proves very little — this is the schema-tuning cost the roadmap's
risk section warned about.

## split_screen — Win32 window positioning, no confirmation gate

`split_screen(left, right, cfg)` snaps two apps to the left/right halves of the
primary monitor's work area, launching either one first (via the same allowlist
`open_app` uses) if it isn't already running. Added 2026-08-18, at Tyson's
request. Unlike the write tools, it does **not** go through the `confirm(...)`
gate — Tyson's call: moving/resizing a window is fully reversible (drag it
back, run `split_screen`/`open_app` again) and touches nothing outside the
current session, closer in kind to `open_app` than to `delete_file` or a
calendar write. It's in `tools.ACTION_TOOLS` though, same reasoning as
`open_app`: "I split your screen" is a one-off event, not a fact that stays
true, so it must never be replayed from conversation memory.

App-name resolution is shared with `open_app` via `_resolve_app_entry()` (exact
match, then unambiguous prefix match, against `tools.open_app` in config) - two
separate copies of that logic would have been one more thing to keep in sync.

**All window work is ctypes calls into `user32`/`dwmapi`, not pywin32** - no new
dependency, and (per CLAUDE.md's Safety Rules) no shelling out to a command,
which is exactly the surface `run_shell_command` was dropped to remove.
Unlike `_process_running()`'s existing ctypes use, every user32/dwmapi call
here gets an explicit `argtypes`/`restype` - ctypes' default type-guessing for
pointer-sized (`HWND`) arguments isn't reliable on 64-bit Windows, and a wrong
guess doesn't raise, it corrupts the call silently.

Finding "the app's window" turned out to be the hard part, and every guard
below was added because a live test against a real app broke it, not
speculatively:

- **A process name isn't a window.** `_find_main_window()` enumerates every
  top-level window and picks the largest visible, titled one owned by the
  target PID(s) - "largest" so a multi-window app's real UI wins over some
  small utility window.
- **`_hosts_pid()` looks one level into child windows too.** Confirmed live
  with Calculator: its visible window belongs to a shared host process,
  `ApplicationFrameHost.exe`, not `CalculatorApp.exe` (the process
  `split_screen` actually launches/watches) - the app's own process owns only
  a child window inside that host frame. This is a legacy-UWP hosting
  pattern, not unique to Calculator.
- **`_EXCLUDED_WINDOW_CLASSES` blocks the desktop shell.** Found live testing
  against `explorer.exe`: that process also owns the desktop icon layer
  ("Program Manager", class `Progman`) and the taskbar (`Shell_TrayWnd`), and
  Progman is visible, titled, and full-screen — it out-sized every real
  candidate and got picked as "explorer's window". `SetWindowPos` on it was
  silently ignored by Windows in testing (nothing visibly moved), but nothing
  guarantees that on every Windows build, and the failure mode if it didn't -
  the desktop icon layer resized to a quarter of the screen - is exactly what
  the Safety Rules exist to prevent. Excluding by class is what actually fixes
  it; PID, title, and size all looked like a legitimate match.
- **`_is_window_cloaked()` skips DWM-cloaked windows** - visible per
  `IsWindowVisible` but not actually on any monitor (e.g. a UWP app parked on
  another virtual desktop). Not yet caught live the way the two guards above
  were; included because it's the same class of "technically matches, isn't
  really the window" failure and is cheap to check.
- The calculator/vscode `open_app` config entries needed `"process"` spelled
  out explicitly to make any of this possible at all - see "The open_app
  allowlist" above and the config's own `_comment`.

**Two more bugs found via real spoken use (Tyson, 2026-08-18), both fixed:**

- **`split_screen` only ever opened the LEFT app.** Asked for "Spotify on the
  left, Chrome on the right", it opened Spotify and never touched Chrome at
  all - not just mispositioned, never launched. Root cause: the original loop
  processed left fully (launch, wait for process, find window) before even
  looking at right, and returned immediately the moment left's window search
  came back empty. Store/MSIX apps like Spotify route through
  `explorer.exe`'s AppsFolder activation - an extra hop before the real
  window renders - so the *process* can exist well before `_find_main_window`
  can see anything, and that gap was enough to abort the whole call. Fixed by
  splitting `split_screen()` into two full passes over both sides - launch
  everything first, *then* look for windows - plus `_wait_for_window()`,
  which polls `_find_main_window()` for up to `WINDOW_WAIT_SECONDS` (6s)
  instead of checking once. Now a slow-to-render window on one side can never
  prevent the other side from being launched.
- **Discord landed full-screen instead of on its half.** Read back after a
  real run: `GetWindowRect` reported `(-8,-8)-(1928,1048)` against a
  1920x1080 screen - not close to the requested right half. `GetWindowPlacement`
  told the real story: `rcNormalPosition` held the *exact* correct rect the
  whole time, but `showCmd` was back to `SW_SHOWMAXIMIZED` - `SetWindowPos`
  had genuinely succeeded, and Discord (Electron, custom titlebar, its own
  window-state handling) re-maximized itself right afterward. `GetWindowRect`
  alone can't distinguish this from a window that was simply never touched -
  only `GetWindowPlacement`'s `showCmd` catches it. Fixed by making
  `_snap_window()` verify and retry: restore + reposition, wait
  `SNAP_SETTLE_SECONDS` (0.2s), check `showCmd` again, and repeat up to
  `SNAP_MAX_ATTEMPTS` (3) if the window re-maximized itself. Verified live
  against the exact broken Discord window: `showCmd` 3→1 and the final rect
  landed exactly on the right half.

**Verified live** (not just unit-level): calculator+explorer, chrome+vscode,
chrome+discord, and calculator+chrome, with window rects **and** `showCmd`
read back independently via a second ctypes script after each run to confirm
they land exactly on the work-area halves in the *normal* (not maximized)
state - not just that `split_screen()` claimed success. **Not yet verified**:
through the real `llm.run()` tool-calling path with a spoken request, or with
genuine multi-window apps (every test app so far only had one window). The
Spotify test also surfaced its process exiting cleanly and untraced shortly
after a successful launch+position - no crash event logged - which looks
like an artifact of running Spotify inside this non-interactive automated
test session rather than anything in `split_screen`; unconfirmed either way,
worth another real spoken test against Spotify specifically.

## web_search — the first tool that leaves the machine

`web_search(query)` shells out to the **Claude Code CLI in headless mode**
(`claude -p "<query>" --allowedTools "WebSearch"`) rather than a search API.
"Headless" means no interactive session — one prompt in, one text answer out,
no chat, no UI. That's what makes it usable from a Python function call at all.

Chosen over a search API for two reasons: Claude *synthesises an answer*
("Seattle is currently about 74°F...") instead of returning a list of links,
which is what you actually want read back to you; and it reuses the existing
Claude subscription instead of a new API key. The tradeoff is speed — roughly
13-19s per call versus ~1s for a local-only answer, so the schema explicitly
tells the model to prefer answering directly when it already knows the answer.

Several details worth knowing, all in `tools.web_search()`:

- **`cwd=tempfile.gettempdir()`.** Claude Code reads a `CLAUDE.md` from its
  working directory the same way this session does. Without redirecting it,
  a spawned call inside this repo picks up *this project's* instructions -
  it genuinely answered a test query with "Hi Tyson" before this was added.
- **`encoding="utf-8", errors="replace"`.** Without this, Windows decodes the
  subprocess's output using the legacy system codepage, and anything outside
  plain ASCII gets mangled - a temperature came back as `74?F` instead of
  `74°F` before this was added.
- **List-form `subprocess.run()`, never `shell=True`.** Same principle as
  `open_app`: the spoken query is passed as one argv element, so a misheard
  phrase full of quotes or symbols is just text to the CLI, never something a
  shell could interpret as a command.
- **`allowed_tools` is `"WebSearch,WebFetch"`, not `WebSearch` alone.**
  `WebSearch` returns cached search-engine snippets, which for time-sensitive
  facts (weather especially) can be stale by hours or reflect the wrong time
  of day - a real test asked for New York's weather at ~5am and got back an
  83°F snippet that was actually a stale afternoon reading. Granting
  `WebFetch` lets it read a live, timestamped page to verify - but only when
  something also tells it to. It defaults to the cheaper search-only path
  otherwise.
- **`_FRESHNESS_INSTRUCTION` is appended to every query, as a single line.**
  This is what actually makes it use `WebFetch` for time-sensitive questions
  instead of just being allowed to. It **must** be one line - joining it onto
  the query with `"\n\n"` silently broke `--allowedTools` entirely (the CLI
  started claiming it had no search permission at all), specifically when
  the multi-line argument passes through `claude.CMD` - an npm batch-script
  wrapper - via Python's `subprocess.run()`. The identical text worked fine
  typed directly into a shell; this is a Windows argument-passing quirk
  between Python's subprocess and a `.CMD` wrapper, not a Claude Code bug.
  Cost: verified answers now take ~30-60s rather than ~15-20s, since it's
  genuinely cross-checking sources instead of trusting the first snippet.

**This tool runs without a confirmation step**, by the project owner's explicit
choice, even though it's the first thing in this project that sends anything
off the machine - every search transmits the spoken query text to Anthropic.
`--allowedTools "WebSearch"` is still doing real safety work independent of
that choice: in headless mode there's no human to approve a tool call, so
whatever isn't named there simply cannot run, no matter what the query says.

This same "headless Claude CLI, one `--allowedTools` value" pattern is what
Phase 4's calendar/Gmail connector tools reuse - see below.

## _run_headless_claude — the shared helper behind 6 tools

`web_search`, `calendar_events`, `create_calendar_event`,
`delete_calendar_event`, `gmail_search`, and `notion_search` all shell out to
the Claude Code CLI the same way, so the subprocess plumbing (resolve the CLI
on PATH, build a
list-form command so the spoken text is never shell-interpreted,
`encoding="utf-8"`/`errors="replace"`, `cwd=tempfile.gettempdir()`,
timeout/OSError handling) lives once in `tools._run_headless_claude(label,
prompt, settings)`. `label` (e.g. `"Web search"`, `"Calendar lookup"`) names
the caller in any error string, since the model only ever sees this function's
return value. Each tool builds its own prompt and passes its own
`cfg["tools"][...]` block straight through - the helper reads `cli`,
`allowed_tools`, `timeout_seconds` and the optional `model` off it. It used to
take those as five positional arguments; it takes the dict now so a new knob
(like `model`) costs one line instead of a signature change at six call sites.

### `model` — the per-tool latency lever, and the no-Opus guarantee (2026-08-20)

**`--model` is always passed, never omitted.** The helper reads
`settings["model"]` and falls back to `tools.DEFAULT_HEADLESS_MODEL`
(`"sonnet"`) if a config block doesn't name one. That fallback is the point:
omitting the flag makes the CLI use the signed-in account's default, which here
is **Opus 5**, and Tyson's standing instruction is to never use it. The
guarantee lives in Python rather than in the config file for the same reason as
`open_app`'s allowlist and `_resolve_managed_path()` - **config keys are easy to
forget, and a forgotten one used to mean silently running Opus.** That is not
hypothetical: the first pass of this fix set `model` on two tools and left four
(`web_search`, `gmail_search`, `create_calendar_event`, `delete_calendar_event`)
falling through to Opus.

`scripts/check_headless_models.py` is the regression guard. It stubs out
`subprocess.run` and inspects the **command line each tool actually builds** -
not the config file - asserting every tool passes `--model`, that none resolves
to Opus, and that a config block with `model` deleted still lands on a safe
default. Offline, no GPU/Ollama/network, about a second.

Current assignment (benchmarked 3 trials per config, `docs/BUGS.md` has the
numbers):

| tool | model | why |
|---|---|---|
| `calendar_events` | `haiku` | measured correct 3/3 and fastest |
| `notion_search` | `sonnet` | haiku **refused 2/3**; sonnet correct 3/3 |
| `web_search` | `sonnet` | correct 3/3; timeout raised 90s → 120s to cover a measured 94.2s tail |
| `gmail_search` | `sonnet` | safe floor, same shape as calendar |
| `create_calendar_event` | `sonnet` | write tool - not put on haiku without live tests |
| `delete_calendar_event` | `sonnet` | write tool - as above |

Benchmarked latency, for reference:

| tool | model | median | turns | correct |
|---|---|---|---|---|
| `notion_search` | account default (Opus 5) | 69.7s | 13 | 3/3 |
| `notion_search` | **`sonnet`** + `_NOTION_LOOKUP_INSTRUCTION` | **18.3s** | 3 | 3/3 |
| `calendar_events` | account default (Opus 5) | ~25s | 6 | 3/3 |
| `calendar_events` | **`haiku`** | **20.8s** | 3 | 3/3 |
| `notion_search` | `haiku` | 33.7s | 5 | **1/3 - REJECTED** |

**The model is per-tool, deliberately, and it is not a "smaller is better"
dial.** Haiku halved the Notion lookup and answered *"I don't have access to
your Notion workspace"* in 2 of 3 trials - fast and wrong. The same model was
correct 3/3 on the calendar lookup. So a model change here is a correctness
change, and has to be measured over several trials like any other tool-calling
change (CLAUDE.md's standing lesson). `web_search` was measured and
deliberately left on the account default - see BUGS.md. `_ONE_SHOT_INSTRUCTION` is appended to most of the newer tools'
prompts (not `web_search`'s, which has its own `_FRESHNESS_INSTRUCTION`, and
not `delete_calendar_event`'s - see below for why): headless mode means Claude
can never ask a clarifying follow-up, so this pushes it to make its best
interpretation of anything ambiguous and say what it assumed, instead of
hedging.

## Calendar prefetch cache (2026-08-20)

`src/assistant/calendar_cache.py`. Most calendar questions are about *today* or
*tomorrow*, two days that can be fetched **before** they're asked for. A daemon
thread (started in `main.py`, same reasoning as `_warm_up`) refreshes both;
`calendar_events()` checks the cache first and falls through to the live lookup
for anything else.

> **Superseded in scale, not in design (2026-08-23).** This was built when a
> live lookup cost ~19s through a headless-Claude subprocess, so the cache was
> saving 19 seconds. The live path is now a direct Calendar API call well under
> a second, and the cache saves a fraction of one. It stays because it costs
> almost nothing — and the swap underneath it was a **one-line change in
> `main.py` and nothing at all in this module**, which is exactly what the
> injected `fetch_day` was for. See "Direct Google Calendar API" below.

**Measured end-to-end through `llm.run()`: 1.6–3.3s, was ~21s.** 9/9 correct.

Three decisions carry this design:

**It caches EVENT DATA, never a finished sentence.** The obvious version —
cache the answer to "what's on my calendar tomorrow" and replay it — is wrong,
because that prose was written for one specific question. `calendar_day_listing`
asks instead for `HH:MM-HH:MM Title` lines (or `NONE`), and the local model
phrases them, which is what it already does for every other tool result. That
this matters is demonstrable: **"Am I free tomorrow?" is answered correctly
from the same cached listing** — a prose cache would have replayed a schedule
readout at a yes/no question. It also means the payload shape survives the
planned move to a direct Calendar API; only the fetcher underneath changes.

**Staleness is disclosed, never hidden.** Every cached answer ends with which
date it is and when it was checked (*"This is tomorrow's schedule, 2026-08-21,
checked 12 minutes ago."*). This project has a logged stale-calendar bug and
`tools.VOLATILE_TOOLS` exists to stop old calendar text being silently reused —
a cache deliberately reintroduces that risk, so it says so out loud in the tool's
**return value**, the one channel that only appears when the cache really served.

**`day_for_query()` refuses whenever it isn't certain.** A miss just means a
live lookup (harmless); a wrong hit serves the wrong day's events confidently. So
any other weekday, date, month, range or open-ended word disqualifies the query
outright — *"What's on today and Friday?"* goes live. It's pure Python with no
clock or network, and `scripts/check_calendar_cache.py` tests it exhaustively
(34 cases, ~1s, offline), including entry expiry, a **rollover past midnight**
where "today" no longer means the fetched date, and a failing fetcher poisoning
nothing.

**Cost note, now historical.** The refresh runs whether or not you ask anything.
While each one was 2 real Claude calls, a 10-minute interval cost ~$3.84 per
8-hour day just to leave the app open, so the shipped interval was **30 minutes**
(~$1.28/day). With `google_api` enabled a refresh is 2 free HTTP requests, and
the interval dropped to **5 minutes**. If you ever set `google_api.enabled` to
false, put `refresh_seconds`/`max_age_seconds` back to 1800/2700 or it quietly
starts spending money again.

## Direct Google Calendar API (2026-08-23)

`src/assistant/google_calendar.py` + `src/assistant/calendar_dates.py`.
Calendar **reads** no longer shell out to a headless Claude subprocess. They
call the Google Calendar REST API directly.

The subprocess worked, but it was an *agent* wrapped around what is really one
bounded HTTP request: ~19s per lookup, ~90% of it the agent rather than the
calendar, money per lookup, and the question left the machine. None of that is
what this project is for.

`calendar_events()` now has three paths, cheapest first:

| Path | Cost | When |
|---|---|---|
| Prefetch cache | instant | question is entirely about today or tomorrow |
| **Direct Calendar API** | well under 1s | `google_api.enabled`, any question |
| Headless Claude | ~19s | API off, or a transient API failure |

### Read-only is enforced by Google, not by this repo

`SCOPES` is `calendar.readonly` and nothing else. The token in `token.json` is
therefore *incapable* of writing — the API rejects a write regardless of what
the code asks for. That is a harder guarantee than any check here could be, and
it's the same instinct as `open_app`'s allowlist and `_resolve_managed_path()`:
**Python binds, wording only pressures** — here, Google binds.

`create_calendar_event` and `delete_calendar_event` deliberately **stay on the
headless-Claude path**, so this token never needs a scope that can modify a
calendar. That is a decision, not an oversight.

### The OAuth flow never runs inside the assistant

Authorising opens a browser and blocks until a human clicks something — inside
the voice loop that is indistinguishable from a hang. So `google_calendar.py`
only ever *loads* a token, refreshing it silently when the hour-long access
token has expired. Getting the first one is a separate, deliberate act:
`scripts/google_calendar_auth.py`. With no usable token the tool returns a
sentence telling you to run that script, rather than blocking or pretending the
day is empty.

Setup is one-time and manual (Google Cloud project → enable Calendar API →
consent screen → **publish the app** → Desktop-app OAuth client →
`credentials.json` in the repo root). Publishing matters: while the app sits in
"Testing", Google expires the refresh token after **7 days**, so Dawna would
silently stop reading the calendar every week. The `RefreshError` message says
exactly this, because that failure would otherwise be baffling.

### Every selected calendar is read, not just `primary`

`calendars: "selected"` reads every calendar ticked in the Google Calendar UI —
what you'd see if you checked by hand. Reading only `primary` is a ready-made
instance of this project's most-repeated failure: **confidently reporting an
empty day when the events were somewhere the query never looked.**

### The query is bounded and fully paginated — in code now

The worst calendar bug logged here (docs/BUGS.md, Phase 4) was an unbounded,
unpaginated query reporting a busy day as free because its events sat on page
two. The old fix was `_CALENDAR_LOOKUP_INSTRUCTION`, a paragraph *asking* the
model to bound and paginate. Now `events_in_range()` does both structurally:
`timeMin`/`timeMax` from the resolved date range, `singleEvents=True` so
recurring events expand into real occurrences, and a `nextPageToken` loop run to
exhaustion. `scripts/check_calendar_dates.py` asserts all three against a fake
service, offline.

Duplicate detection moved the same way. `_duplicate_keys()` flags events sharing
a title and exact times — **flagged, never merged**, since silent merging is how
"two events were created as four" stayed invisible.

### Other things the listing discloses rather than hides

- A declined event is shown with `(you declined)`. Dropping it is how a listing
  ends up quietly disagreeing with the app.
- An event crossing midnight says `(ends Tuesday)`, and appears on the following
  day marked `(continues)` — otherwise `20:00-02:00` reads as a six-hour event
  that ended that morning.
- In a multi-day span, **every day gets a heading, including empty ones**. An
  omitted day reads as "I didn't check that day"; `No events` is an answer.

### The output shape is unchanged on purpose

The tool still returns `HH:MM-HH:MM Title` / `All day Title` lines — exactly
what `_CALENDAR_LISTING_INSTRUCTION` used to ask Claude to produce. That is what
lets `calendar_cache` store the same payload it always did, and it keeps the
division of labour intact: **the tool returns data, `llm.py` phrases it.** Which
is also why "am I free tomorrow?" and "what's on tomorrow?" both work from one
fetch.

## Date resolution moved into Python (2026-08-23)

`src/assistant/calendar_dates.py`. `resolve(query, today) -> DateRange | None`.

Every date phrase used to be resolved by a *model*. That is the root of two
logged bug classes: the paginated empty day, and the stale follow-up where a
second question was answered from the first one's text after the date had moved.
A model deciding what "next Sunday" means is also **untestable** — the only way
to check was to ask and look.

Now the date is a value. `today` is injected rather than read from the clock, so
every phrase this project has ever got wrong is pinned to a literal date at a
fixed "today", forever — `scripts/check_calendar_dates.py`, ~60 cases, offline,
about a second.

**Two conventions are chosen here, because English does not settle them:**

- A week runs **Monday to Sunday** (ISO). `next week` is that whole block.
- **`next Friday` means the Friday of next week**; a bare `Friday` or
  `this Friday` means the next Friday to come, today included.

These differ by seven days and speakers genuinely disagree. What makes picking
one safe is that **the resolved date is always disclosed in the answer**
(*"Schedule for next Sunday (Sunday 30 August 2026):"*). If that disclosure ever
stops appearing, the convention silently becomes a guess.

Sunday gets one deliberate exception: by the Monday-to-Sunday rule, "this week"
asked on a Sunday would be a single day and would almost certainly report an
empty one. It runs through the *following* Sunday instead — erring toward
showing too much, never toward a confident "nothing scheduled".

**Anything it isn't confident about returns `None`**, which the caller reads as
"use the default horizon" (`default_horizon_days`, 7) — never as "empty". Same
instinct as `calendar_cache.day_for_query()`: a miss is cheap, a confident wrong
day is the real bug. This is also why only **full** weekday names are matched:
"sat", "sun", "wed" and "mon" are ordinary English words.

`calendar_dates` imports nothing else from this project, on purpose. It's the
one piece here with no clock, no network, and no model.

## Calendar / Gmail / Notion connector tools (Phase 4)

`calendar_events`, `gmail_search`, and `notion_search` are read-only lookups,
same shape as `web_search`: build a prompt from the spoken query, call
`_run_headless_claude` with that tool's `allowed_tools`. No confirmation step -
nothing they can do writes anywhere.

**`_CALENDAR_LOOKUP_INSTRUCTION` - why the calendar tools tell Claude *how* to
query, not just what.** `calendar_events` once reported a day with a real work
shift on it as empty. The cause was not the connector, the CLI, or date
parsing: the Calendar MCP's `list_events` description tells callers **"Time
constraints should not be specified unless requested by the user"** and
recommends **`pageSize: 10`**, so Claude read an unbounded 10-event first page.
A run of daily events filled that page, the day being asked about landed on
page 2, and nothing fetched page 2 - so Claude truthfully reported what it had
seen. Correctness therefore depended on how crowded the days *before* the one
asked about happened to be, which is why it worked for weeks and then broke
silently.

So `calendar_events` and `delete_calendar_event` both append an instruction to
bound every lookup with explicit `startTime`/`endTime` for the period asked
about, follow `nextPageToken` until that period is covered, and **only report a
day as free after a query bounded to that specific day came back empty**.
`delete_calendar_event` gets it because it searches the same paginated
`list_events` to find its target - there truncation fails safe (it refuses
rather than deleting the wrong event) but still produces "I couldn't find it"
about an event that exists.

Two things to carry forward: an MCP tool's own description is written for a
general interactive session and can be **actively wrong** for a one-shot
headless call about a specific day; and a tool reporting that *nothing* exists
is the case where truncation and emptiness are indistinguishable, so it
deserves the most suspicion. Full story in docs/BUGS.md.

**`drive_search` was built, tested, and dropped.** Live end-to-end testing
(feeding real prompts through `llm.run()`, the same function `main.py` calls -
not just calling the Python function directly) found Ollama would not reliably
call it: "what is the most recent file in my drive" and "...in my Google
Drive" both failed to trigger the tool twice in a row, with the model instead
answering "I don't have access" - even though the tool was registered and
worked fine on its own. "search my drive for my resume" *did* trigger it
correctly. Same class of non-determinism the Phase 2 notes already warned
about (`open_app` substitution bug), and on top of that Tyson judged Drive
search wasn't useful enough day-to-day to be worth tuning the schema wording
to fix - the same call made about `search_files` in Phase 2. Removed from
`tools.py`, `llm.py`'s dispatch table, and `config/default_config.json`.

`create_calendar_event` is different: it's the first tool in this project with
a real, irreversible side effect, so CLAUDE.md's safety rules require an
explicit confirmation before it runs. `tools._confirm_yes_no(message)` prints
the pending action and blocks on a typed `y`/`n` at the console (`input()`).
That was the *only* confirmation surface when this was written; Phase 4b's
overlay now supplies the real one (`UiBridge.confirm`, injected by `main.py`),
and `_confirm_yes_no` survives as `tools.DEFAULT_CONFIRM` — the fallback used
when `tools.py` is exercised without a GUI. The overlay gate now takes a
spoken answer as well as a click — see "Answering the confirm gate by voice".
Anything but an
explicit `y`/`yes` - including a closed stdin (`EOFError`) - is treated as "no."
`create_calendar_event` runs on the per-utterance worker thread (see
"Threading model" above), not the main thread, so blocking on `input()` there
is safe (stdin is only ever read from one place at a time) but does mean the
console window needs to be focused for Tyson to type the answer.

**Bug found live and fixed: duplicate events.** A real test - "work from 5 to 9
on Wednesday and Thursday" - created **four** events instead of two. The log
showed only one `Tool call: create_calendar_event(...)` and one confirmation
prompt, so the duplication wasn't this project's dispatch loop calling the
tool twice; it was the headless Claude session itself invoking the Calendar
MCP's `create_event` twice per day within that single `-p` call. Fixed the
same way `web_search`'s freshness problem was fixed: an explicit instruction
appended to the prompt (`_NO_DUPLICATE_INSTRUCTION`) telling it to create each
distinct event exactly once and never retry/re-create within one request -
granting a capability doesn't constrain how many times Claude decides to use
it, only telling it does. Combined with `_ONE_SHOT_INSTRUCTION` on the same
line (never joined with `\n`/`\n\n` - see `web_search`'s Windows
`--allowedTools` note above for why that specifically breaks). **Not yet
re-verified live** - the fix hasn't been tested with a real write since it
would create more events; verify with a real spoken test before trusting it,
and clean up the 2 duplicate "Work" events already created on Aug 19/20 if
that hasn't been done.

`delete_calendar_event` is the same shape as `create_calendar_event` -
confirmation-gated, request text echoed back, not the resolved event - but
grants `search_events`/`list_events`/`list_calendars` in addition to
`delete_event`, since Claude has to find the event before it can delete it.
It deliberately does **not** get `_ONE_SHOT_INSTRUCTION` - that instruction
pushes toward guessing on ambiguity, which is the wrong bias for a delete.
Instead it gets `_DELETE_SAFETY_INSTRUCTION`: refuse and report the ambiguity
rather than deleting anything if a description could match more than one
event, and respect recurring-series boundaries (delete the one occurrence
described, not the whole series, unless asked to). Deleting the wrong event is
much harder to undo than creating an unwanted one, so this tool is biased
toward doing nothing when unsure rather than making a best guess.
**Untested live** - only exercised through the confirmation-decline path so
far; verify against a disposable test event, not something real, before
trusting it.

**Why this isn't a spoken "yes"/"no" instead:** that was considered and
deliberately deferred, not overlooked. Answering the confirmation by voice
means holding the hotkey again, transcribing the reply, and connecting it back
to *this specific pending action* - which requires the assistant to hold
conversational state across two separate utterances. That's Phase 7's
"short-term conversation memory" item, not a small tweak to this tool. Revisit
this once that phase lands.

**Known limitation, not hidden:** the confirmation echoes back the *request
text* Tyson spoke ("Create this event: 'meeting with Bob tomorrow at 3pm'"),
not the *resolved* event (actual date, time, attendees) that Claude will work
out via the Calendar MCP tool - we don't have those fields locally until after
the write already happened. A "dry run" preview-then-commit flow (ask Claude to
resolve and describe the event first, confirm that, then make a second call
that actually creates it) would be more correct but doubles latency to
~60-120s and adds real complexity. Revisit if a wrong-guess event actually
gets created in practice; not built now.

**On the `allowed_tools` MCP names in config:** written while the Calendar/
Gmail/Drive connectors were mid-outage (`claude mcp list` briefly showed all
three, plus Notion, as `Needs authentication` - later confirmed to be a
transient account-wide issue, unrelated to this project). The chosen names
(`mcp__claude_ai_Google_Calendar__list_events` and similar) were a best guess
based on this same naming pattern seen elsewhere, **then verified live** once
the outage cleared: `calendar_events` and `gmail_search` were each tested -
both by calling the Python function directly and by feeding real prompts
through the full `llm.run()` tool-calling loop - and worked correctly on the
first try. `create_calendar_event`'s tool name (`create_event`) is also
confirmed working - it did create real events - but the duplicate-event fix
on top of it (`_NO_DUPLICATE_INSTRUCTION`) has not been re-verified live; see
the bug note above. `delete_calendar_event`'s `allowed_tools`
(`search_events`, `list_events`, `list_calendars`, `delete_event`) is
**entirely unverified** - written by the same naming pattern but never tested
against a real call. Verify it deliberately, against a disposable test event,
before trusting it on anything real.

**`notion_search`** (added after Phase 4's other connector tools, once the
Notion connector's own outage - see the note above - had cleared) is the same
read-only shape as `calendar_events`/`gmail_search`: search, fetch, list
recent pages, and query databases, nothing else. One thing that's genuinely
different from the Google connector tools: the Notion MCP's tool names use
**hyphens inside the tool name** - `mcp__claude_ai_Notion__notion-search`, not
an all-underscore name like `mcp__claude_ai_Google_Calendar__list_events`.
That naming was read directly off the currently-loaded MCP tool list rather
than guessed by analogy, so unlike the Google connector names above it isn't
a "best guess, unverified" situation.

**Verified live** the same two-way way as `calendar_events`/`gmail_search`:
called directly and through the real `llm.run()` loop. Direct call and 2 of 3
`llm.run()` prompts answered correctly (including a genuinely detailed "what
did I edit in Notion recently" summary); 2 of 4 total calls came back with
Claude itself reporting an internal Notion search timeout rather than an
answer - not a bug in this project's code (the subprocess always exited 0
well inside `timeout_seconds`), but a real, observed flakiness in the Notion
MCP's search under this project's default config. See docs/BUGS.md for the
full writeup and possible mitigations (longer timeout, one-shot retry
instruction) if it keeps happening.

## Overlay UI (Phase 4b) — `src/assistant/ui/`

Before this, every answer went to a console window, and
`create_calendar_event`/`delete_calendar_event`'s confirmation was a blocking
`input()` there too - meaning writing to a real calendar required finding
and focusing a terminal. This replaces that with a floating overlay pill,
ported from `echo-type`'s mic overlay (`C:\GitHub\echo-type\src\echotype\ui\`)
and extended with two things that project never needed: answer text shown
in place, and a clickable confirm gate.

**States:** `recording` → `processing` → `working` → `response` or `confirm`
(→ `confirm_listening` while you speak your answer) → (`done` / `error`).
Deliberately **no `idle` state** - the window doesn't
exist on screen until the hotkey goes down, at which point it appears already
in `recording`, bars already reacting. This was Tyson's call after reviewing
an earlier mockup: a blank pop-in was worse than not having an idle state
drawn at all.

**`processing` vs `working` are deliberately separate states**, at Tyson's
request after using it. `processing` is the short transcribe-and-decide blip
(~1-2s) and stays compact. `working` means a tool is actually executing -
which for the connector tools means 30-60s in a headless Claude call - so it
expands the card and *names the activity* ("Creating the event…"). Both use
the LAMP_PROC lamp, since both mean "busy"; the layout and the text do the
distinguishing, which is more useful than a colour difference because it
tells you *what* is taking the time rather than just that something is.
`llm.run()` takes an `on_tool` callback for this; `main.py` maps tool names
to the phrasing via `_TOOL_ACTIVITY` (presentation text belongs at the wiring
layer, not in `tools.py`). The overlay remembers the activity so the confirm
gate can hand back to the right `working` panel after you answer it, rather
than dropping to a bare shimmer.

**Built on Qt (PySide6), not tkinter.** The first version was tkinter, since
that ships with Python and echo-type's overlay uses it. It worked, but two
rounds of visual fixes still left it looking cheap next to the approved
design, because the gap was a framework ceiling rather than a tuning problem:
tkinter has no drop shadows, no true rounded window corners, no
letter-spacing, no hover transitions, and noticeably cruder text rendering.
Everything the design leaned on visually was in the set tkinter can't do.
PySide6 costs ~100MB installed; see docs/BUGS.md for the full story.

**`theme.py`** - the palette ("Amethyst": deep violet chassis, lavender-white
text, five "lamp" colors - amethyst/orchid/sodium/mint/rose for
recording/processing/confirm/done/error), the card geometry constants, and
`STYLESHEET`, a Qt stylesheet holding everything visual that isn't
hand-painted. The palette is deliberately NOT echo-type's blue-black/indigo,
so the two overlays are never confused if both are on screen at once.
Recolored from an earlier warm-carbon/bone palette on 2026-08-17 to match a
new design mockup; only `CHASSIS_HI` (surface) and `BONE` (text) are the
mockup's actual anchors, with the rest of the chassis/text ramp derived from
those two via `theme.mix()` so the brightness ordering carries over exactly.
The mockup had no confirm-state swatch, so `LAMP_GATE` (sodium) was kept
unchanged from the old palette; every other lamp maps to a new swatch,
including `LAMP_ERR`, a color the old palette didn't have - error used to
just reuse the recording color, and now has its own.

**`overlay.py`** - the `Overlay` class, a frameless `QWidget`. Never taking
focus is the hard requirement, and Qt covers most of it declaratively:
`Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
Qt.WindowDoesNotAcceptFocus`, plus `WA_ShowWithoutActivating` and
`WA_TranslucentBackground` (the latter is what makes the rounded corners
genuinely round rather than approximated). `_apply_no_activate()` also sets
`WS_EX_NOACTIVATE` via ctypes - redundant with Qt's flag, kept as the same
belt-and-braces guarantee echo-type relies on.

Structure: a translucent top-level window with a generous margin (so the drop
shadow has room to render), containing a single `#card` `QFrame` that carries
the background, border, and `border-radius`, with a `QGraphicsDropShadowEffect`
applied. Inside the card: a fixed-height `_Row` widget, then a `body` widget
that's hidden unless there's something to say.

`_Row` is the **only** hand-painted part - the mic glyph, the reactive ring,
the waveform, the processing shimmer, and the done/error marks, all drawn in
`paintEvent` with an antialiased `QPainter`. Everything else (label, wrapped
answer text, buttons) is a real styled widget, which is what fixed the "grey
1990s dialog" look the tkinter version had. The animation `QTimer` only calls
`self.row.update()`; the styled widgets repaint themselves when their content
changes.

The card resizes itself as content changes via
`setSizeConstraint(QLayout.SetFixedSize)` on the outer layout - no manual
height arithmetic like the tkinter version needed. **That constraint is
load-bearing, not tidiness:** without it Qt keeps the window at its tallest
size, and since the background is translucent the vacated area never gets
repainted, leaving the previous panel's pixels on screen under the new
content (this produced a visible double-mic artifact - see docs/BUGS.md).
`_place()` calls `layout().activate()` before reading `height()`, then
re-centres bottom-anchored so the card grows upward rather than down through
the taskbar.

Sizes live in `theme.py` (`WIDTH`/`ROW_H`/`RADIUS`/`MARGIN`) - deliberately
compact, since this floats over whatever you're actually doing. `MARGIN` is
empty space the drop shadow renders into, so it isn't wasted padding.

**The confirm round-trip - the one genuinely new mechanism here.**
echo-type's overlay calls are all fire-and-forget; nothing there ever needed
the *calling* thread to wait for a result. A tool with a real side effect
does. The sequence:

1. `tools.create_calendar_event()` (running on the per-utterance worker
   thread) calls `confirm(message)` - which main.py wired to
   `UiBridge.confirm()`.
2. `UiBridge.confirm()` creates a `threading.Event()`, posts a request onto
   the GUI thread via `post()`, then calls
   `event.wait(CONFIRM_TIMEOUT_SECONDS)` - **blocking the worker thread**,
   not the GUI thread.
3. On the GUI thread, `Overlay.show_confirm()` shows the Confirm/Cancel
   buttons. A click emits Qt's `clicked` signal on the GUI thread, which
   calls `on_answer(True/False)`, setting a shared result dict and calling
   `event.set()`.
4. The worker thread's `event.wait()` unblocks, `UiBridge.confirm()` returns
   the answer, and `create_calendar_event()` proceeds exactly as it did with
   the console version - the safety rule (no yes, no call) hasn't changed,
   only where the yes gets given.

`Overlay._answer()` also switches straight to `show_processing()` after
answering, because the worker thread then spends 30-60s in a headless Claude
call. Without that the confirm panel sat there looking frozen and you
couldn't tell your click had registered (see docs/BUGS.md).

An unanswered confirmation times out after `CONFIRM_TIMEOUT_SECONDS` (180s)
and defaults to `False` - same fail-safe philosophy as the console version's
`EOFError` handling: a tool with real side effects should never fire just
because nobody was there to answer.

**Verified** with a real `app.exec()` on the main thread and a real
background thread blocking on `ui.confirm()`: Confirm → `True`, Cancel →
`False`, the loading state appearing immediately after answering and
persisting for the tool call, and (with the timeout shortened for the test)
an unanswered confirm → `False`. **Not yet verified:** that the window never
steals focus from whatever app was focused before the hotkey - needs Tyson
to test live.

**`bridge.py`** - `UiBridge`, a `QObject` whose `post()` emits a signal
connected with `Qt.QueuedConnection`. Emitting a signal is thread-safe from
any thread, and a queued connection runs the slot on the GUI thread - the Qt
equivalent of the tkinter version's `root.after(0, ...)`. Plus the
`confirm()` method above.

**Gotcha:** `QTimer.singleShot()` from a worker thread silently never fires -
that thread has no event loop. Anything cross-thread must go through
`UiBridge.post()`. (This bit the test harness, not the app.)

**`response_window.py`** - a **separate subprocess** for reading a long
answer in full, not another window of the main app. Same reasoning as
echo-type's `popup.py` fallback: the GUI event loop lives on one thread, and
a separate process keeps this window's lifecycle fully independent of the
overlay's. Unlike the overlay it's an ordinary focusable window - you're
there to read, scroll, and select text. `Overlay._open_window()` spawns it
via `subprocess.Popen([sys.executable, "response_window.py"], stdin=PIPE, ...)`
and pipes the full text over stdin (not argv, to avoid Windows command-line
length/escaping limits on a multi-paragraph answer). Verified: the
subprocess starts and stays running.

**Truncation heuristic:** `TRUNCATE_CHARS = 240` in `overlay.py`. Real
text-wrap measurement needs a rendered widget; a character count is a
good-enough proxy for "does this need its own window." Tune it if it
under/over-triggers in practice. Clicking **Open in window** spawns the
separate window *and* hides the pill - leaving both up would just be two
copies of the same text competing for attention.

**Response auto-hide:** short answers (untruncated) auto-hide after
`RESPONSE_HIDE_MS` (8s); long/truncated answers don't auto-hide at all,
since a multi-paragraph answer vanishing mid-read would be hostile. Hovering
the card cancels any pending auto-hide (`enterEvent`/`leaveEvent`), and
leaving re-arms it if one was scheduled. `confirm` and `done`/`error` have
their own separate timing (`confirm` never auto-hides; `done`/`error`
auto-hide after `DONE_HIDE_MS`, 1.2s).

**`Recorder.level`** (`src/assistant/audio.py`) is new too - echo-type's
overlay reacts to a live mic level the old `Recorder` had no equivalent of.
Computed in `_on_audio()` (written on the sounddevice callback thread, read
by the overlay's animation loop polling once per frame - a plain float
attribute, not lock-protected, since an animation doesn't need the same
consistency guarantee the actual audio buffer does) from the RMS of the
most recent audio block, converted to dBFS and rescaled between
`SILENCE_DBFS` (-55, room tone) and `LOUD_DBFS` (-14, a normal speaking
voice) before clamping to 0..1. **Log, not linear** - RMS is a linear
amplitude but loudness reads as roughly logarithmic, so a linear 0..1 scale
spent most of its range on inaudibly quiet signal and left ordinary speech
barely lifting the bars. Tune the two dBFS constants if the waveform sits
pegged or barely moves on a given mic. The waveform bars in `_Row._wave()`
read this value and are sized to nearly the full row height so the reaction
is visible at a glance - the processing shimmer stays smaller on purpose,
since that state means "wait," not "I can hear you."

**Dismiss (X) button** - `_Close` in `overlay.py`, top-right corner of the
card in every state. Added because the response auto-hide (`RESPONSE_HIDE_MS`,
8s) and the `done`/`error` auto-hide (`DONE_HIDE_MS`, 1.2s) weren't always
fast enough for Tyson's taste, and a truncated/long answer and the `confirm`
gate don't auto-hide at all. Hand-painted like the mic, for the same
reason - a text "×" glyph never lines up as cleanly as a drawn one at 18px.
Positioned by direct `move()` on the card rather than added to any layout,
because a layout-managed widget would be re-laid-out (and could drift
vertically) every time `SetFixedSize` resizes the window between states;
pinning it by absolute coordinate keeps it anchored to the corner
regardless. `_Row`'s waveform/shimmer drawing is clipped short of it
(`CLOSE_KEEPOUT`) so bars never render underneath.

Clicking it calls `Overlay._dismiss()`, which is `hide_overlay()` plus one
special case: if the state is either of `CONFIRM_STATES`, a worker thread is
blocked inside `UiBridge.confirm()`'s `event.wait()`, and hiding the window
without answering would strand that thread until the 180s timeout.
`_dismiss()` answers `False` first (same fail-safe default the timeout itself
uses) and *then* hides - `_answer()` normally re-shows the card in a
`working`/`processing` state, so the ordering matters.

**Deliberately out of scope for this pass:** keyboard-driven Y/N for the
confirm gate (mouse-click-only was Tyson's explicit choice - see the git
history/conversation for the reasoning: mouse clicks reach a `NOACTIVATE`
window, keystrokes don't, and adding a temporary key hook is a real second
mechanism, not a small addition) and cursor-relative positioning (ships
bottom-center like echo-type). Answering the gate by *voice* was listed here
too and has since been **built** - see the next section. Speaking answers
*aloud* (TTS) isn't out of scope for a pass, it's out of scope permanently -
see CLAUDE.md's "Explicitly not doing".

## Answering the confirm gate by voice

`create_calendar_event`/`delete_calendar_event` can be confirmed two ways, and
**both are live** - voice was added *alongside* clicking, not instead of it.
Tyson was explicit about that: "I don't want to lose the click ability, I just
also want to be able to talk as well." Every button, the X, and the timeout
behave exactly as they did before.

**The gesture:** with the gate on screen, hold the same dictate key (Right
Ctrl) and say "confirm", "go ahead", "cancel", "never mind", etc. There is
deliberately **no auto-listening** - the mic does not open by itself when the
gate appears. That was a direct choice when the wake word was dropped: the
mic is only ever open while the key is held, and a gate appearing on screen
isn't allowed to be an exception.

**Why this needed almost no new state.** The Phase 4 notes deferred this on
the grounds that it needs the assistant to remember a pending action across
two utterances (Phase 5's conversation memory). That turned out to be wrong
about *this* feature: the pending action is already held, not as conversation
state but as **a blocked thread**. `UiBridge.confirm()` is parked on a
`threading.Event` with a live `on_answer` callback sitting in the overlay, so
"what am I confirming" never has to be recalled - it was never forgotten. The
only thing missing was a way to route an utterance to that callback.

**How the routing works** (`main.py`):

1. `UiBridge._pending_confirm` is True from the moment `confirm()` is called
   until it's answered. It lives on the bridge rather than being read off
   `Overlay.state` because `main.py` checks it from the **keyboard-hook
   thread**, and `Overlay` is GUI-thread-only (a bare bool read on the bridge
   is safe; touching the widget wouldn't be). Exposed as
   `ui.is_confirm_pending()`.
2. `on_start()` (hotkey down) checks it. If a gate is open it calls
   `overlay.confirm_listening(True)` instead of `show_recording()` - the card
   keeps showing the message and both buttons, and only the painted mic row
   goes live. `show_recording()` would have called `_compact()`, tearing down
   the body and forgetting `_activity`, so you'd lose sight of what you were
   agreeing to *and* the "Creating the event…" text the gate hands back to.
3. `on_stop()` (hotkey up) captures `answering = ui.is_confirm_pending()` on
   the hook thread - so the decision reflects the hold that just ended - and
   passes it to the worker thread.
4. The worker transcribes as normal, then `_answer_pending_confirm()`
   re-checks the flag (it may have been clicked or timed out mid-transcription,
   in which case the utterance is logged and dropped - "confirm" on its own is
   not a request worth sending to the model), classifies the text, and posts
   either `overlay.answer_confirm(bool)` or `overlay.confirm_unclear()`.
   `llm.run()` is never reached on this path.

`answer_confirm()` goes through the same `Overlay._answer()` the buttons use,
so it inherits the double-answer guard and the hand-back to the `working`
panel for free.

**The classifier** (`src/assistant/voice_confirm.py`) is fixed word lists, not
an LLM call. Deliberate: this gates writes to a real calendar, so adding a
1-2s Ollama round trip *and* a second source of non-determinism to the one
decision that must not be guessed at is a bad trade - Phase 2's standing
lesson is that model behaviour is non-deterministic. Details that matter:

- Matching is on **whole tokens**, never substrings. A substring check finds
  "no" inside "Notion" and "yes" inside "yesterday", which on this gate is not
  a theoretical worry - `notion_search` is a real tool.
- `classify()` returns `True` / `False` / **`None`**, and `None` means "say it
  again". An unrecognised reply must never read as consent.
- **Both cues present → `None`.** This handles negation ("don't confirm that",
  "no, cancel it") without parsing grammar: both a yes cue and a no cue match,
  so neither wins.
- Utterances longer than `_MAX_ANSWER_WORDS` (8) → `None`, on the grounds that
  "yes and also open Chrome and search the web" is a new request the user
  didn't realise would be read as an answer.
- Uncertainty ("I don't know") resolves to **cancel**, not `None` - the
  fail-safe direction, matching `CONFIRM_TIMEOUT_SECONDS` defaulting to no and
  `tools._confirm_yes_no` treating closed stdin as no.

`scripts/check_voice_confirm.py` is the table of cases above as a runnable
check. No GPU, Ollama, or network needed, so run it after any edit to the word
lists.

**One STT caveat:** a one-word "confirm" is a ~0.5s clip. It clears
`min_audio_seconds` (0.3) comfortably, but `Transcriber`'s hallucination filter
(`no_speech_prob` high AND `avg_logprob` low) can in principle drop a very
short utterance. If that happens the transcript is empty, which classifies as
`None`, so the gate stays open with the hint shown and the buttons still
there - the failure mode is "ask again", never a wrong answer.

**Verified** (`app.exec()` running, worker threads really blocking): spoken
"Confirm." → `True`, "Never mind." → `False`, an unclear reply leaving the gate
open with the hint rendered and the worker still blocked, a **mouse click while
`state == "confirm_listening"`** still answering correctly, and the X while
listening answering `False` without stranding the worker. **Not yet verified
live with real speech** - that needs Tyson holding the key and talking.

## Short-term conversation memory

`src/assistant/memory.py`'s `ConversationMemory` gives the assistant a rolling
window of the last few exchanges, so a follow-up utterance like "what about
tomorrow" (after asking about the calendar) or "open that again" has
something to resolve against. One instance lives for the whole run of the
app, constructed in `main.py::main()` alongside `recorder`/`transcriber` and
threaded into `_handle_utterance()`.

**What's stored, and why not more:** only the plain `(user_text,
assistant_text)` pair per turn - never the tool-call/tool-result messages
`llm.py`'s loop produces internally. Those can be paragraphs long
(`web_search`, calendar summaries) and are often stale a turn later; storing
only the short final answer means a follow-up that actually needs fresh data
still makes the model call the tool again instead of reasoning over an old
result.

**Two independent limits**, both in `config/default_config.json`'s `memory`
block:
- `max_turns` (30) - a hard cap on how many turns are replayed, evicted
  oldest-first in `add_turn()`. Raised from 12 on 2026-08-17 after measuring
  the real cost on this rig - see docs/BUGS.md.
- `idle_timeout_seconds` (600 = 10 minutes) - `as_messages()` checks how long
  it's been since the last turn and clears the whole buffer if it's been too
  long, so a request after a break doesn't get quietly resolved against a
  much earlier, unrelated conversation.

Expiry is checked lazily on read (`as_messages()`), not with a background
timer - the buffer is only ever read right before a new `llm.run()` call, so
there's no benefit to a timer thread that a lazy check doesn't already give.

**Wiring:** `llm.run()` takes an optional `history` parameter (a list of
message dicts from `as_messages()`), inserted between the system prompt and
the new user message. `_handle_utterance()` in `main.py` passes
`conversation.as_messages()` in and calls `conversation.add_turn(text,
answer)` after a successful, non-tool-error answer.

**Does not touch the confirm gate.** `_answer_pending_confirm()` (the
voice-confirm path above) never calls `llm.run()` and never touches
`conversation` - a spoken "confirm"/"cancel" is not a memory turn.

### Two kinds of memory, and why the distinction is enforced in code

`main.py::_handle_utterance` sorts every finished turn into one of three
buckets, and the sorting is the whole reliability story:

| the turn used... | what gets stored | why |
|---|---|---|
| an **`ACTION_TOOLS`** tool (`open_app`, `delete_file`, ...) | **nothing** | "I opened Claude" is over the moment it's said. Replaying it taught the model the action was already handled - `open_app` then fired 0/6. |
| a **`VOLATILE_TOOLS`** tool (`calendar_events`, `gmail_search`, `notion_search`, `web_search`, `search_files`) | the question + a **timestamped marker**, never the answer | The answer is a snapshot, true only for the moment and the day it was fetched. Stored verbatim, the model reuses it: asked about tomorrow then Sunday, it called no tool at all on 2 of 3 reproductions and once invented a Sunday date that was a Saturday. |
| anything else | the full question and answer | Durable, so replaying it is safe and makes follow-ups work. |

The marker looks like `[Looked this up at 6:02 PM using calendar_events. The
answer is not kept because it goes out of date - call the tool again...]`. It
deliberately keeps the *topic* while dropping the *content*: nothing stale
exists to reuse, so the tool must be called again, but the conversation still
knows what was being discussed.

**Why this is in code and not in the system prompt:** every prompt wording
tried against this failure measured 0/5. The same is true of the other two
rows. This project's consistent result is that reliability comes from making
the wrong thing impossible, not from instructing the model more firmly - see
docs/BUGS.md.

**Memory size is not a latency concern.** Measured 0.63s / 0.65s / 0.64s /
0.66s at 0 / 5 / 15 / 30 turns of replayed history. What costs time is a tool
call (a calendar lookup is ~25s), so a follow-up that has to re-query is
paying for freshness, not for memory.

`scripts/check_memory.py` covers eviction, message ordering, and idle expiry
(via a monkeypatched clock, not a real sleep) with no GPU/Ollama/network
needed - re-run it after any edit to `memory.py`.

## Persistent memory vault — `src/assistant/vault.py` (2026-08-17)

A second, *durable* memory alongside `ConversationMemory` above: a folder of
markdown notes (an Obsidian vault, `memory.vault.folder` in config, default
`C:\Users\tyson\Dawna Memory Vault`) that Dawna reads from on every turn and
writes to only when explicitly asked. Where `ConversationMemory` resets on
restart and expires after 10 minutes idle, the vault persists indefinitely
and is meant to be curated - by Tyson by hand in Obsidian, and by Dawna via
the confirm-gated `add_vault_note` tool.

**Retrieval is embedding-based, not a model-driven "read this file" tool
call** - chosen after live-testing a "roadmap + fetch" alternative (model
sees an index, calls a tool to fetch a note) that measured 4-5x slower and,
on the first live test, caused the model to call the wrong tool entirely
(`notion_search` instead of the intended fetch tool) - the same
tool-misrouting class as the `open_app`/`drive_search` history elsewhere in
this file. See docs/BUGS.md for the numbers.

**How it works:**
- `vault._chunks(rel, text)` splits a note at its `##` headings, one chunk per
  section, with the note's `#` title prepended to each ("Tyson - Hobbies", so a
  bare heading isn't ambiguous). A note with no `##` stays a single chunk.
  **This is load-bearing, not tidiness.** An embedding is one point
  representing the *average* meaning of its input, so a note spanning identity,
  hardware, projects, family and hobbies lands near none of them: "who is
  Vivian" scored **0.389** against a note containing the sentence "Vivian -
  Tyson's stepmom and the clinic manager", i.e. below threshold with the answer
  sitting in the text. Chunked, the same query scores **0.520** against the
  People section. See docs/BUGS.md.
- `vault.sync_index(cfg)` scans `**/*.md`, hashes each note, and re-embeds only
  notes that are new or changed - embedding every *section* of a changed note
  through `nomic-embed-text` (pulled separately via
  `ollama pull nomic-embed-text`). The index is persisted as
  `.dawna_index.json` inside the vault folder and carries an `INDEX_VERSION`;
  an index written by an older version (or an unreadable one) is discarded and
  rebuilt rather than misread. Shape is `{version, notes: {rel: hash},
  chunks: {rel#section: {note, text, vector}}}`. Called once at startup
  (`main.py::main()`) and again right after any vault write. **Not a live
  file-watcher** - a note hand-edited in Obsidian while Dawna is running isn't
  picked up until the next sync.
- `vault.route(query)` runs **before any similarity is computed** and is where
  the correctness now lives. Similarity answers "how alike is this wording?",
  but retrieval needs "should this memory be used?" - different questions, and
  using the first to decide the second fails in both directions at once:
  *"who am I"* scored 0.439 (correctly - it resembles nothing specific) and was
  skipped, while *"what did I edit in Notion?"* scored 0.504 against a Projects
  section that genuinely discusses Notion. **The false positive outscored the
  true positive and both scores were right**, so no threshold separates them.
  So `route()` handles the two cases similarity can't: recognised self-questions
  → the profile note (`memory.vault.profile_note`), capability questions → the
  generated capabilities note, and any question naming a tool domain (calendar,
  email, Notion, files, apps, weather) → `None`, skipping memory entirely
  because a tool's live answer beats any note. Same shape as
  `calendar_cache.day_for_query()`: cheap deterministic matching that refuses
  rather than guesses, and dependency-free so it can be tested exhaustively
  (`scripts/check_vault_routing.py`, 44 cases, offline).
- `vault.retrieve(query, cfg)` routes first, and only otherwise embeds the live
  query and ranks it against the precomputed **section** vectors by cosine
  similarity, returning that section's text (not the whole note) if it clears
  `memory.vault.min_similarity`. Returning the section keeps the injection to a
  few hundred characters instead of several thousand on every turn.
  `dawna/capabilities.md` is **excluded from the similarity pool entirely** - it
  names every tool, so it drifted toward every tool query and was the single
  worst false positive measured (0.540); it's served by intent instead.
  Retrieval stays fast regardless of vault size: the expensive part happened in
  `sync_index`, so a turn pays one small embedding call plus arithmetic.
- **`min_similarity` must be re-measured, not guessed**, as notes accumulate.
  `scripts/measure_vault_retrieval.py` (needs Ollama) scores a labelled query
  set and prints the separable range. As of 2026-08-20 it has **not** been run
  against the chunked distribution, so the shipped 0.44 is stale.
- `llm.run()` calls `vault.retrieve()` right after building the base message
  list (before `history`, after the system prompt) and, if it gets a note
  back, inserts it as one more system message **before the tool-calling loop
  starts** - present on the model's first call, no extra round trip. This is
  the whole point of choosing embedding retrieval over "roadmap + fetch."
- `tools.add_vault_note(note, fact, cfg, confirm)` is the only write path -
  confirm-gated (`tools.CONFIRM_REQUIRED`) because a wrong or garbled fact
  becoming trusted memory later is the real risk, not the write mechanics.
  The actual file write (`vault.add_note()`) is **append-only** - creates the
  note if it doesn't exist, otherwise adds one bullet - so a bad write can
  never destroy existing content, and is contained to the vault folder via
  the same `resolve()`-then-`is_relative_to()` pattern `tools._resolve_managed_path`
  uses for file management.

**`min_similarity` was tuned against real scores, not guessed** - see
docs/BUGS.md for the actual numbers; it has already been re-tuned once (0.42 →
0.44) because adding a second note shifted the whole distribution. Expect to
re-measure it as more notes accumulate - the current margin between the worst
false positive and the lowest true positive is only ~0.02.

**Self-knowledge: `dawna/capabilities.md` is generated, not written.**
`vault.write_self_knowledge(schemas, cfg)` rebuilds it from the real tool
registry at every startup (called from `main.py` immediately before
`sync_index()`, so it's embedded in the same pass). It exists because "what
are your capabilities?" was previously answered by improvising, and retrieved
the note about *Tyson* to answer a question about *Dawna*. Two things to know:
- It takes `schemas` as an **argument** rather than importing `tools` -
  `tools.py` already imports `vault.py`, so the reverse would be a circular
  import. `main.py` has both and passes them in.
- It is the **only** vault file ever overwritten rather than appended to (it's
  derived data and must mirror the registry exactly). The path is hardcoded to
  `vault.SELF_KNOWLEDGE_NOTE` so it can never clobber a note Tyson wrote, and
  the generated file says "do not hand-edit" at the top. To change what it
  says, add or remove a tool in `tools.py`.

**Note matching on write:** `add_vault_note("tyson", ...)` finds an existing
`tyson.md` *anywhere* in the vault (case-insensitive stem match) rather than
creating a competing one at the root. It used to do the latter, and the
duplicate then won retrieval and produced wrong answers about the user - see
docs/BUGS.md. A name containing a folder (`people/tyson`) is used as given.

**`reset_memory`** (a spoken "forget this conversation" / "clear your
memory") lives in this section only by association - it clears the
*short-term* `ConversationMemory`, never the vault. It's the one tool with no
paired implementation in `tools.py`: it needs the running
`ConversationMemory` instance, which only `main.py` holds, so it's wired
straight from `llm.run()`'s injected `reset_memory` callable (same pattern as
`confirm`) - see `llm._build_dispatch_table`'s docstring.

## Tools that were built and dropped

Worth recording, because "why isn't there a tool for X?" otherwise gets
rediscovered and rebuilt. Each of these existed and was removed on purpose.

- **`run_shell_command`** — dropped in Phase 3 as not needed. It was also the
  riskiest surface in the project (the Safety Rules still carry an allowlist
  requirement for it, should it ever come back). Note Phase 5's file
  management deliberately added a destructive surface back, which is why
  `_resolve_managed_path()` and the quarantine folder exist.
- **Volume control** — built with `pycaw` and working, then cut as unwanted.
  `pycaw` is no longer a dependency.
- **`send_text_request`** — dropped in Phase 3, never built out.
- **`drive_search`** — built and tested, then dropped in Phase 4 because
  `llm.run()` testing showed Ollama wouldn't reliably *call* it. The tool
  worked; tool selection was the failure. Same class as the `open_app`
  misrouting bug — see docs/BUGS.md.
- **`search_files` was deprioritized in Phase 2, then un-deprioritized on
  2026-08-17** and expanded into full file management. The diagnosis of why
  it went cold is the useful part: it was a *dead end*, returning raw paths
  you still had to go open by hand. Adding `open_file` is what made it worth
  having. Its secondary weaknesses are **still open**: filename-only
  matching, no recency ranking, and an unbounded recursive walk.

## Adding a new tool

Three edits, all small — this is the pattern to copy:

1. In `tools.py`, write the function **and** its schema right next to each other.
   Give it type hints, and make the schema's `description` genuinely describe what
   it does — that text is the *only* thing the model sees when deciding whether to
   call it. Return plain readable text, since the model reads the result back.
   If it delegates to the Claude CLI, reuse `_run_headless_claude()` rather than
   writing a new subprocess block.
2. Add the schema to `build_tool_schemas()` at the bottom of `tools.py`.
3. Add a line to `_build_dispatch_table()` in `llm.py` mapping the tool's name to
   a callable. If it needs config (paths, allowlists), bind `cfg` there via the
   lambda, the way `open_app` and `search_files` do.

Anything with real side effects additionally needs a confirmation step before it
executes — see CLAUDE.md's non-negotiable safety rules, and `create_calendar_event`/
`delete_calendar_event` (above) for the pattern: `tools._confirm_yes_no(message)`.
`open_app` only launches allowlisted apps, `search_files`/`calendar_events`/
`gmail_search`/`notion_search` are read-only, `split_screen` only
moves/resizes windows of allowlisted apps (fully reversible, see "split_screen"
above), and `web_search` was a deliberate exception (see above) — those are
the only tools so far that skip it.

Before trusting a new tool, test it through `llm.run()` (the real Ollama
tool-calling loop), not just by calling the Python function directly — that's
what caught `drive_search` never getting called for some perfectly reasonable
phrasings (see above). Calling the function directly only proves the function
works, not that Ollama will ever choose to call it.

### How many tools is too many?

Measured, so it doesn't have to be guessed at: **toolset size is nearly free
for latency** (+0.12s going from 4 to 64 tools) and conversation memory size
is nearly free too (0.63s at 0 turns vs 0.66s at 30).

What *does* degrade is **tool-choice accuracy, once tools become confusable** —
100% correct selection up to 32 tools, dropping to 83% at 48+ when
near-synonym tools were added (`get_current_time` lost to a fake `system_clock`
3 times out of 3).

So the constraint on growing the toolset is **distinctness, not size or
brevity**. A 60th clearly-distinct tool costs almost nothing; a 10th tool that
overlaps an existing one costs correctness. This project already has three
logged bugs about the model calling the wrong tool (`open_app`,
`drive_search`, `notion_search`-instead-of-fetch), so treat any new tool that
sounds like an existing one as the risk, not the tool count.

## Where to change what

| I want to... | Touch |
|---|---|
| Change the hotkey | `config/default_config.json` → `hotkeys.dictate` |
| Change the whisper model size/accuracy tradeoff | `config/default_config.json` → `whisper.model` (`tiny`/`base`/`small`/`medium`/...) |
| Let the assistant open a new app | `config/default_config.json` → `tools.open_app` (see "The open_app allowlist" below; no code change needed) |
| Change where file search looks | `config/default_config.json` → `tools.search_files.roots` (a list; add or remove folders) |
| Change the LLM or point at a different Ollama | `config/default_config.json` → `llm.model` / `llm.ollama_url` |
| Change the web search CLI/timeout | `config/default_config.json` → `tools.web_search` |
| Change a connector tool's allowed MCP tools/timeout | `config/default_config.json` → `tools.calendar_events` / `create_calendar_event` / `delete_calendar_event` / `gmail_search` / `notion_search` |
| Turn the direct Calendar API on/off, or point it at specific calendars | `config/default_config.json` → `tools.calendar_events.google_api` (`enabled`, `calendars`, `default_horizon_days`). Turning it off falls straight back to the headless-Claude path — but put `cache.refresh_seconds`/`max_age_seconds` back to 1800/2700 too, or the prefetch starts costing money again |
| Re-authorise Google Calendar (or authorise it the first time) | Run `.venv\Scripts\python.exe scripts/google_calendar_auth.py` by hand. Never happens from inside the assistant — the browser flow would look like a hang |
| Change what a date phrase means ("next Sunday", "this week") | `src/assistant/calendar_dates.py` → the `_rule_*` functions, then re-run `scripts/check_calendar_dates.py`. Both ambiguous conventions are documented in that module's docstring; changing one is a behaviour change, so add the case to the check script |
| Add a brand-new tool | See "Adding a new tool" above — `tools.py` + `llm.py` |
| Tune hallucination filtering | `src/assistant/transcriber.py` → `_KNOWN_HALLUCINATIONS` + the threshold values in config |
| Change what happens after transcription | `main.py` → `_handle_utterance()` |
| Change the mic/recording behavior | `src/assistant/audio.py` |
| Change the overlay's colors/fonts | `src/assistant/ui/theme.py` (palette + `STYLESHEET`) |
| Change the overlay's size | `src/assistant/ui/theme.py` → `WIDTH`/`ROW_H`/`RADIUS`/`MARGIN`; the hand-painted mic/waveform sizes are in `overlay.py`'s `_Row` |
| Change what the overlay says while a tool runs | `main.py` → `_TOOL_ACTIVITY` |
| Change overlay timing (auto-hide, confirm timeout, truncation length) | `src/assistant/ui/overlay.py` (`RESPONSE_HIDE_MS`/`DONE_HIDE_MS`/`TRUNCATE_CHARS`) or `src/assistant/ui/bridge.py` (`CONFIRM_TIMEOUT_SECONDS`) |
| Change the overlay's position on screen | `src/assistant/ui/overlay.py` → `Overlay._place()` |
| Add a confirm-gated (write) tool | `tools.py`: add a `confirm=DEFAULT_CONFIRM` parameter, call `confirm(message)` before the side effect - see `create_calendar_event`/`delete_calendar_event` |
| Add/change the words that answer the confirm gate by voice | `src/assistant/voice_confirm.py` → `_YES_WORDS`/`_NO_WORDS`/`_YES_PHRASES`/`_NO_PHRASES`, then re-run `scripts/check_voice_confirm.py` |
| Change how a spoken utterance is routed (gate vs. new request) | `main.py` → `on_start()`/`on_stop()` (`ui.is_confirm_pending()`) and `_answer_pending_confirm()` |
| Change the "didn't catch that" wording | `src/assistant/ui/overlay.py` → `UNCLEAR_HINT` |
| Change how many turns of conversation memory are kept, or how long idle before it resets | `config/default_config.json` → `memory.max_turns` / `memory.idle_timeout_seconds` (no code change needed). Memory size costs almost nothing in latency — measured 0.63s at 0 turns vs 0.66s at 30 — so keep it generous |
| Let Dawna recognise another spoken name for an app | `config/default_config.json` → `tools.open_app_aliases` (no code change). Spacing/case/hyphens are already handled; an alias is only needed when the spoken name shares no prefix with the key ("google chrome" → chrome) |
| Change which tools' answers are treated as going stale | `src/assistant/tools.py` → `VOLATILE_TOOLS`. Those turns are stored as a timestamped marker instead of their answer, so a follow-up must re-call the tool — see "Two kinds of memory" below |
| Change how large a context window the model gets | `config/default_config.json` → `llm.num_ctx` |
| Make Dawna respond faster / stop reloading models | `config/default_config.json` → `llm.keep_alive` (how long models stay pinned in VRAM). This is the biggest latency lever — warm ~0.3s vs ~6.5s cold. See "Runtime optimization" in docs/BUGS.md |
| Change what gets pre-loaded at startup | `main.py` → `_warm_up()` |
| Stop Ollama from using the display GPU | **Not in this repo** — Windows user env vars `CUDA_VISIBLE_DEVICES` (compute card UUID) *and* `OLLAMA_VULKAN=0`. Both are needed; Vulkan ignores the first. See docs/BUGS.md |
| Restart Ollama without leaking VRAM | Unload models (`keep_alive: 0`) → wait for `/api/ps` to empty → then stop. Killing `ollama.exe` orphans VRAM-holding children |
| Change where the memory vault lives, which embedding model it uses, or the retrieval threshold | `config/default_config.json` → `memory.vault.folder` / `.embedding_model` / `.min_similarity` (no code change needed) |
| Add/edit what Dawna durably remembers | Edit `.md` files directly in the vault folder (Obsidian or any editor), or ask Dawna to add something (confirm-gated `add_vault_note`) |
| Clear Dawna's short-term memory without restarting | Say "forget this conversation" / "clear your memory" (`reset_memory` tool) - does not touch the vault |
