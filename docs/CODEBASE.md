# Codebase map

Where everything lives, and how one dictation flows through the code. This file is
meant to stay in sync with the code — whenever a phase adds/removes/renames a
module, this file gets updated in the same change.

> Looking for what phase we're on? That's [local-voice-assistant-roadmap.md](../local-voice-assistant-roadmap.md)
> and the phase checklist in [CLAUDE.md](../CLAUDE.md). This file is only the map of the code as it exists today.

## Directory layout

```
local-voice-assistant/
├── main.py                     # Entry point. Loads config, pins the GPU, wires
│                                # hotkey → recorder → transcriber → LLM loop → print.
├── requirements.txt            # Python deps (faster-whisper, sounddevice, keyboard,
│                                # ollama, CUDA DLL wheels)
├── config/
│   ├── default_config.json     # Every setting, with defaults. Committed. GPU UUID,
│   │                            # whisper model, hotkey, LLM model, and the
│   │                            # open_app allowlist / search_files root all live here.
│   └── settings.json           # NOT created yet. Your local overrides only, if you
│                                # ever want to change a default without editing the
│                                # committed file. Gitignored.
├── docs/
│   └── CODEBASE.md             # This file.
├── scripts/
│   └── check_tool_calling.py   # Phase 0 smoke test: does the Ollama model reliably
│                                # emit structured tool calls? (fake get_weather tool)
├── src/assistant/
│   ├── config.py                # Loads default_config.json, overlays settings.json
│   ├── gpu.py                   # CUDA_VISIBLE_DEVICES pinning + nvidia pip-wheel DLL paths
│   ├── audio.py                 # Recorder: mic capture via sounddevice (start/stop)
│   ├── hotkeys.py                # Global hold-to-talk hotkey (keyboard lib)
│   ├── transcriber.py            # faster-whisper wrapper + hallucination filtering
│   ├── tools.py                  # The tools themselves: one function + its JSON
│   │                              # schema side by side. get_current_time,
│   │                              # search_files, open_app, web_search (the
│   │                              # last shells out to a headless Claude CLI
│   │                              # call - see "web_search" below)
│   └── llm.py                    # The tool-calling loop: Ollama chat → execute any
│                                  # requested tool → feed result back → final answer
├── CLAUDE.md                    # Project context/instructions for Claude Code
└── local-voice-assistant-roadmap.md  # High-level phase-by-phase roadmap
```

Ported from an earlier project, `echo-type` (`C:\GitHub\echo-type`), which does
the same STT job as part of a full dictation tool. Only the pieces this project
needs so far were carried over — no tray icon, no UI overlay, no clipboard
injection, no Ollama cleanup pass. Those either don't apply here or belong to a
later phase.

## Data flow of one utterance (Phase 2/3 — STT + tool-calling, no TTS yet)

```
 hold Right Ctrl                                    release Right Ctrl
       │                                                    │
       ▼                                                    ▼
 hotkeys.py ──► main.on_start()                     main.on_stop()
                     │                                      │
                     ▼                                      ▼
              Recorder.start()                    Recorder.stop() → numpy
              (audio.py, mic                       float32 audio @ 16kHz
               starts filling                              │
               a buffer)                    spawns a worker thread so the
                                             keyboard listener stays free ──┐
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
                                                                  llm.run(text, cfg)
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
                                                Claude CLI - see below]      │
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
```

TTS (speaking the answer aloud) is Phase 4 — for now the final answer is printed.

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

## Threading model

| Where | What runs there | Why |
|---|---|---|
| Main thread | blocks on `threading.Event().wait()` | keeps the process alive; Ctrl+C to quit |
| `keyboard` listener thread | hotkey press/release callbacks | provided by the `keyboard` library; callbacks are kept tiny (just start/stop the recorder) |
| Worker thread (one per utterance) | `transcriber.transcribe()` → `llm.run()` → tool execution | transcription and the LLM round-trips take real time — running them on the hotkey thread would make the *next* key press feel laggy |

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
Phase 4's calendar/Gmail/Drive connector tools will reuse - `claude mcp list`
confirmed those connectors are already authorized at the Claude *account*
level, not per-app. Unlike `web_search`, those write to real external state, so
they'll need the confirmation step this tool intentionally skips.

## Adding a new tool

Three edits, all small — this is the pattern to copy for Phase 3's tools:

1. In `tools.py`, write the function **and** its schema right next to each other.
   Give it type hints, and make the schema's `description` genuinely describe what
   it does — that text is the *only* thing the model sees when deciding whether to
   call it. Return plain readable text, since the model reads the result back.
2. Add the schema to `TOOL_SCHEMAS` at the bottom of `tools.py`.
3. Add a line to `_build_dispatch_table()` in `llm.py` mapping the tool's name to
   a callable. If it needs config (paths, allowlists), bind `cfg` there via the
   lambda, the way `open_app` and `search_files` do.

Anything with real side effects (Phase 4's calendar/Gmail/Drive connector writes)
additionally needs a confirmation step before it executes — see CLAUDE.md's
non-negotiable safety rules. Nothing built so far needs it yet: `open_app` only
launches allowlisted apps, `search_files` is read-only, and `web_search` was a
deliberate exception (see above).

## Where to change what

| I want to... | Touch |
|---|---|
| Change the hotkey | `config/default_config.json` → `hotkeys.dictate` |
| Change the whisper model size/accuracy tradeoff | `config/default_config.json` → `whisper.model` (`tiny`/`base`/`small`/`medium`/...) |
| Let the assistant open a new app | `config/default_config.json` → `tools.open_app` (see "The open_app allowlist" below; no code change needed) |
| Change where file search looks | `config/default_config.json` → `tools.search_files.roots` (a list; add or remove folders) |
| Change the LLM or point at a different Ollama | `config/default_config.json` → `llm.model` / `llm.ollama_url` |
| Change the web search CLI/timeout | `config/default_config.json` → `tools.web_search` |
| Add a brand-new tool | See "Adding a new tool" above — `tools.py` + `llm.py` |
| Tune hallucination filtering | `src/assistant/transcriber.py` → `_KNOWN_HALLUCINATIONS` + the threshold values in config |
| Change what happens after transcription | `main.py` → `_handle_utterance()` |
| Change the mic/recording behavior | `src/assistant/audio.py` |
