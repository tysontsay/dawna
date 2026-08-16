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
│                                # hotkey → recorder → transcriber → console print.
├── requirements.txt            # Python deps (faster-whisper, sounddevice, keyboard,
│                                # CUDA DLL wheels)
├── config/
│   ├── default_config.json     # Every setting, with defaults. Committed.
│   │                            # GPU UUID, whisper model, hotkey all live here.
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
│   └── transcriber.py            # faster-whisper wrapper + hallucination filtering
├── CLAUDE.md                    # Project context/instructions for Claude Code
└── local-voice-assistant-roadmap.md  # High-level phase-by-phase roadmap
```

Ported from an earlier project, `echo-type` (`C:\GitHub\echo-type`), which does
the same STT job as part of a full dictation tool. Only the pieces this project
needs so far were carried over — no tray icon, no UI overlay, no clipboard
injection, no Ollama cleanup pass. Those either don't apply here or belong to a
later phase.

## Data flow of one dictation (Phase 1 — no LLM yet)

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
                                                              print(f"> {text}")
```

There's no LLM, no tool-calling, and no TTS in this flow yet — that's Phase 2+.
Right now the only job is: prove speech reliably becomes accurate text.

## Threading model

| Where | What runs there | Why |
|---|---|---|
| Main thread | blocks on `threading.Event().wait()` | keeps the process alive; Ctrl+C to quit |
| `keyboard` listener thread | hotkey press/release callbacks | provided by the `keyboard` library; callbacks are kept tiny (just start/stop the recorder) |
| Worker thread (one per utterance) | `transcriber.transcribe()` | transcription takes real time (GPU work) — running it on the hotkey thread would make the *next* key press feel laggy |

## GPU pinning — the one invariant to preserve

This machine has two GPUs. `gpu.apply_gpu_pinning()` sets `CUDA_VISIBLE_DEVICES`
to the **RTX 3060 (12GB)** — the card with no display attached — before any CUDA
code runs. The **RTX 3060 Ti (8GB)** drives the monitors and is never touched.
After pinning, the 3060 becomes CUDA device 0 *inside this process only*, which
is why `transcriber.py` passes `device_index=0` — that's intentional, not a bug.

If the GPU setup ever changes, update `gpu.cuda_visible_devices` in
`config/default_config.json` (get UUIDs from `nvidia-smi -L`).

## Where to change what

| I want to... | Touch |
|---|---|
| Change the hotkey | `config/default_config.json` → `hotkeys.dictate` |
| Change the whisper model size/accuracy tradeoff | `config/default_config.json` → `whisper.model` (`tiny`/`base`/`small`/`medium`/...) |
| Tune hallucination filtering | `src/assistant/transcriber.py` → `_KNOWN_HALLUCINATIONS` + the threshold values in config |
| Change what happens after transcription | `main.py` → `_transcribe_and_print()` (this is where Phase 2 will plug in the LLM instead of just printing) |
| Change the mic/recording behavior | `src/assistant/audio.py` |
