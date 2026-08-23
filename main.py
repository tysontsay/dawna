"""Mic capture -> transcription -> Ollama tool-calling loop -> overlay + console.

Run from the repo root:

    .venv\\Scripts\\python.exe main.py

    
Hold Right Ctrl, speak, release. Ctrl+C to quit.
"""

import ctypes
import datetime
import logging
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from assistant import calendar_cache, gpu, llm, memory, ollama_client, tools, vault, voice_confirm  # noqa: E402
from assistant.audio import Recorder  # noqa: E402
from assistant.config import load_config  # noqa: E402
from assistant.hotkeys import HotkeyManager  # noqa: E402
from assistant.transcriber import Transcriber  # noqa: E402
from assistant.ui import Overlay, UiBridge  # noqa: E402

log = logging.getLogger(__name__)

_instance_mutex = None  # module-level: releasing this would drop the lock

# What the overlay says while each tool runs. Presentation text, so it lives
# here at the wiring layer rather than in tools.py, which stays UI-agnostic.
# The connector tools are the slow ones (30-60s via the headless Claude CLI),
# which is the whole reason for naming the activity at all.
_TOOL_ACTIVITY = {
    "get_current_time": "Checking the time",
    "search_files": "Searching your files",
    "open_file": "Opening the file",
    "delete_file": "Deleting the file",
    "rename_file": "Renaming the file",
    "move_file": "Moving the file",
    "open_app": "Opening the app",
    "split_screen": "Splitting the screen",
    "web_search": "Searching the web",
    "calendar_events": "Checking your calendar",
    "create_calendar_event": "Creating the event",
    "delete_calendar_event": "Deleting the event",
    "gmail_search": "Searching your email",
    "notion_search": "Searching Notion",
    "add_vault_note": "Saving to memory",
    "reset_memory": "Clearing memory",
}


def _warm_up(transcriber: Transcriber, cfg: dict) -> None:
    """Pay the model-loading costs at startup instead of on the first thing
    Tyson actually says.

    Both models load lazily, and both loads are slow enough to feel: whisper
    measured 2.52s on its first transcription then 0.01s after, and a cold
    Ollama chat call measured ~6.5s vs ~0.3s warm. Left alone, that entire
    ~9s lands on the first utterance of every session - the worst possible
    moment, because it's the one where you're standing there waiting.

    Runs on a daemon thread so startup isn't blocked: the hotkey is live
    immediately, and if you somehow speak before this finishes, the lazy
    loads still happen exactly as they did before - this only moves *when*
    the cost is paid, never adds a new failure mode. Errors are logged and
    swallowed for the same reason: a warm-up that fails must never stop the
    app from starting, since the real path re-tries the load anyway.
    """
    try:
        transcriber.load()
        log.info("Warm-up: whisper model loaded")
    except Exception:
        log.exception("Warm-up: whisper load failed (will retry on first use)")

    try:
        # A trivial prompt with no tools - the point is only to get the
        # weights resident, and llm.run()'s keep_alive then holds them there.
        # Shared client (see ollama_client.py) - this also primes the cache,
        # so the first real utterance doesn't pay the ~0.25s construction.
        client = ollama_client.get_client(cfg)
        client.chat(
            model=cfg["llm"]["model"],
            messages=[{"role": "user", "content": "hi"}],
            think=False,
            options={"num_ctx": cfg["llm"]["num_ctx"]},
            keep_alive=cfg["llm"]["keep_alive"],
        )
        log.info("Warm-up: LLM resident")
    except Exception:
        log.exception("Warm-up: LLM warm-up failed (will load on first use)")


def _acquire_single_instance() -> bool:
    """False if another copy of this assistant is already running.

    Windows' keyboard hook lets multiple processes register the same hotkey,
    so two instances would both react to one hold -- concurrent GPU
    transcriptions and concurrent web_search calls competing for CPU/network.
    Caught live during testing; see docs/CODEBASE.md.

    Loaded with use_last_error=True and read back via ctypes.get_last_error(),
    NOT a plain kernel32.GetLastError() call on the following line: any other
    Win32 call on this thread between CreateMutexW returning and that later
    call -- even one the Python/Qt runtime makes internally, not anything in
    this file -- can silently overwrite the real error code before it's read.
    use_last_error=True makes ctypes snapshot GetLastError() itself the
    instant CreateMutexW returns, closing that race.
    """
    global _instance_mutex
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _instance_mutex = kernel32.CreateMutexW(None, False, "Dawna_SingleInstance")
    ERROR_ALREADY_EXISTS = 183
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    # print() to a redirected/piped stdout is fully block-buffered, not
    # line-buffered - the transcribed text and final answer (both printed,
    # not logged) can sit in that buffer and vanish if the process is ever
    # killed rather than exited cleanly. Found live: a redirected debug run
    # was force-killed and every print() line was gone, leaving only the
    # logging module's output (which flushes per record) to reconstruct what
    # happened. Forcing line buffering costs nothing in a normal console.
    sys.stdout.reconfigure(line_buffering=True)

    if not _acquire_single_instance():
        log.warning("Another instance of this assistant is already running -- exiting")
        print("Another instance is already running. Exiting.")
        return

    cfg = load_config()
    gpu.apply_gpu_pinning(cfg)  # must happen before any CUDA init
    log.info("GPUs visible to the system:\n%s", gpu.list_gpus())
    log.info("Pinned to CUDA_VISIBLE_DEVICES=%s", cfg["gpu"]["cuda_visible_devices"])

    recorder = Recorder(
        sample_rate=cfg["audio"]["sample_rate"],
        input_device=cfg["audio"]["input_device"],
    )
    transcriber = Transcriber(cfg)
    conversation = memory.ConversationMemory(cfg)
    # Regenerate Dawna's own capabilities note from the real tool registry,
    # BEFORE sync_index below, so the rewritten note gets embedded in the same
    # pass. Keeps "what can you do?" grounded in the tools that actually
    # exist instead of improvised - see vault.write_self_knowledge().
    vault.write_self_knowledge(tools.build_tool_schemas(cfg), cfg)
    # One-time per startup: (re)embeds any vault note that's new or changed
    # since the last sync (checked by content hash, so an unchanged vault
    # costs a handful of hash comparisons, not a re-embed). See
    # vault.sync_index()'s docstring for why this isn't a live file-watcher.
    vault.sync_index(cfg)
    threading.Thread(target=_warm_up, args=(transcriber, cfg), daemon=True).start()

    # Keep today's and tomorrow's calendar warm in the background, so the most
    # common calendar question is already answered before it is asked. Same
    # daemon-thread reasoning as the warm-up above: it must never hold up
    # startup, and if it fails, calendar_events simply goes live. The fetcher
    # is injected, which is what let the ~19s headless-Claude round trip be
    # swapped for a direct Calendar API call without touching the cache at
    # all - see calendar_cache.py and google_calendar.py.
    cache = calendar_cache.CalendarCache(
        cfg, fetch_day=lambda day: tools.calendar_day_listing(day, cfg)
    )
    calendar_cache.install(cache)
    cache.start()

    # From here on, anything touching the overlay from another thread MUST go
    # through ui.post()/ui.confirm(), never call an Overlay method directly -
    # see src/assistant/ui/bridge.py.
    app = QApplication(sys.argv)
    # Closing the response window (a separate process) or hiding the overlay
    # must not end the app - it lives until Ctrl+C.
    app.setQuitOnLastWindowClosed(False)
    ui = UiBridge()
    overlay = Overlay(level_source=lambda: recorder.level)
    ui.overlay = overlay

    def on_start() -> None:
        recorder.start()
        # A hold that starts while a confirmation is on screen means "I'm about
        # to answer it out loud", so the gate stays up and only its mic row
        # goes live. Using show_recording() here would replace the card with
        # the compact recording row and you'd lose sight of what you're
        # agreeing to mid-sentence.
        if ui.is_confirm_pending():
            ui.post(overlay.confirm_listening, True)
        else:
            ui.post(overlay.show_recording)
        print("Listening...")

    def on_stop() -> None:
        if not recorder.is_recording:
            return
        audio = recorder.stop()
        # Decided here, on the hook thread, so it reflects the state as the
        # hold ended rather than whenever the worker gets around to running.
        # The worker re-checks before it acts on it.
        answering = ui.is_confirm_pending()
        if answering:
            ui.post(overlay.confirm_listening, False)
        else:
            ui.post(overlay.show_processing)
        print("Transcribing...")
        # Off the keyboard-hook thread so a slow transcription/tool call
        # never delays the next key press being recognized.
        threading.Thread(
            target=_handle_utterance,
            args=(transcriber, audio, cfg, ui, conversation, answering),
            daemon=True,
        ).start()

    hotkeys = HotkeyManager(cfg, on_start=on_start, on_stop=on_stop)
    hotkeys.start()

    print(f"Ready. Hold [{cfg['hotkeys']['dictate']}] to talk, Ctrl+C to quit.")

    # KeyboardInterrupt doesn't reach Python while Qt's event loop is blocked
    # in its own native wait, so Ctrl+C would otherwise be ignored entirely.
    # A repeating no-op timer hands control back to the interpreter ~5x/sec,
    # which is enough for the signal to be delivered. Same trick the tkinter
    # version needed; Qt just spells it QTimer instead of root.after.
    interrupt_timer = QTimer()
    interrupt_timer.timeout.connect(lambda: None)
    interrupt_timer.start(200)

    try:
        app.exec()
    except KeyboardInterrupt:
        pass
    finally:
        hotkeys.stop()
        if recorder.is_recording:
            recorder.stop()
        ui.shutdown()
        overlay.destroy()


def _answer_pending_confirm(text: str, ui: UiBridge) -> None:
    """Route one utterance to the confirmation gate that is waiting for it.

    Only ever reached when a gate was open as the hotkey was released, so this
    utterance is an *answer*, not a new request - it never goes near llm.run().
    """
    if not ui.is_confirm_pending():
        # Clicked (or timed out) while we were still transcribing. There's
        # nothing left to answer, and "confirm" on its own is not a request
        # worth sending to the model, so this utterance is simply dropped.
        log.info("Spoken answer %r arrived after the gate closed — ignoring", text)
        return

    verdict = voice_confirm.classify(text)
    if verdict is None:
        # Left open on purpose: an unrecognised reply is not consent. The
        # buttons are still right there, and another hold still works.
        print(f"> {text or '(nothing transcribed)'} — not a clear yes/no, gate left open")
        ui.post(ui.overlay.confirm_unclear)
        return

    print(f"> {text} — answering the confirmation: {'CONFIRM' if verdict else 'CANCEL'}")
    ui.post(ui.overlay.answer_confirm, verdict)


def _handle_utterance(
    transcriber: Transcriber,
    audio,
    cfg: dict,
    ui: UiBridge,
    conversation: memory.ConversationMemory,
    answering: bool = False,
) -> None:
    try:
        text = transcriber.transcribe(audio)
        if answering:
            _answer_pending_confirm(text, ui)
            return
        if not text:
            print("(nothing transcribed — too short, silence, or filtered)")
            ui.post(ui.overlay.hide_overlay)
            return
        print(f"> {text}")
        ui.post(ui.overlay.show_transcript, text)

        tools_used: list[str] = []

        def on_tool(name: str) -> None:
            tools_used.append(name)
            activity = _TOOL_ACTIVITY.get(name, "Working on it")
            ui.post(ui.overlay.show_working, activity)

        history = conversation.as_messages()
        answer = llm.run(
            text, cfg, confirm=ui.confirm, on_tool=on_tool, history=history,
            reset_memory=conversation.clear,
        )

        # An exchange that DID something never enters conversation memory.
        # "I've opened Claude for you" is true only at the moment it's said,
        # and replaying it later taught the model that opening was already
        # handled: with one such turn in history it stopped calling open_app
        # entirely (0/6) and just asserted success - so the first app of a
        # session opened and every one after it was a fabrication. A stronger
        # system prompt only recovered 2/6, so this is enforced here instead.
        # Informational turns are still kept, which is what makes a follow-up
        # like "what about tomorrow" work. See docs/BUGS.md.
        used = set(tools_used)
        if used & tools.ACTION_TOOLS:
            log.info(
                "Not remembering this turn: used action tool(s) %s",
                sorted(used & tools.ACTION_TOOLS),
            )
        elif used & tools.VOLATILE_TOOLS:
            # The answer is a snapshot, true only for the moment it was
            # fetched - so the TEXT is dropped and only the fact that the
            # topic came up is kept, stamped with when. Two things this buys:
            # nothing stale exists for the model to reuse (it has to call the
            # tool again, which is the whole point), and the conversation
            # still knows what was being discussed, so this isn't the same as
            # having no memory at all.
            #
            # Found live: "calendar tomorrow?" then "calendar Sunday?" called
            # no tool at all on 2 of 3 reproductions and reused the first
            # answer, once inventing a Sunday date that was really a Saturday.
            # Prompt wording had already failed this case 0/5. See BUGS.md.
            stamp = datetime.datetime.now().strftime("%I:%M %p").lstrip("0")
            marker = (
                f"[Looked this up at {stamp} using {', '.join(sorted(used & tools.VOLATILE_TOOLS))}. "
                f"The answer is not kept because it goes out of date - "
                f"call the tool again to answer any follow-up about this.]"
            )
            log.info(
                "Remembering this turn WITHOUT its answer: volatile tool(s) %s",
                sorted(used & tools.VOLATILE_TOOLS),
            )
            conversation.add_turn(text, marker)
        else:
            conversation.add_turn(text, answer)
        print(f"assistant: {answer}")
        ui.post(ui.overlay.show_response, answer)
    except Exception:
        log.exception("Pipeline failed")
        # Don't flash-and-hide over an open gate: hiding the card without
        # answering strands the thread blocked in UiBridge.confirm() until its
        # 180s timeout. Leaving the gate up keeps both answers reachable.
        if not ui.is_confirm_pending():
            ui.post(ui.overlay.flash_done, False)


if __name__ == "__main__":
    main()
