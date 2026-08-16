"""Phase 2: mic capture -> transcription -> Ollama tool-calling loop -> console print.

Run from the repo root:

    .venv\\Scripts\\python.exe main.py

Hold Right Ctrl, speak, release. Ctrl+C to quit.
"""

import logging
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from assistant import gpu, llm  # noqa: E402
from assistant.audio import Recorder  # noqa: E402
from assistant.config import load_config  # noqa: E402
from assistant.hotkeys import HotkeyManager  # noqa: E402
from assistant.transcriber import Transcriber  # noqa: E402

log = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")

    cfg = load_config()
    gpu.apply_gpu_pinning(cfg)  # must happen before any CUDA init
    log.info("GPUs visible to the system:\n%s", gpu.list_gpus())
    log.info("Pinned to CUDA_VISIBLE_DEVICES=%s", cfg["gpu"]["cuda_visible_devices"])

    recorder = Recorder(
        sample_rate=cfg["audio"]["sample_rate"],
        input_device=cfg["audio"]["input_device"],
    )
    transcriber = Transcriber(cfg)

    def on_start() -> None:
        recorder.start()
        print("Listening...")

    def on_stop() -> None:
        if not recorder.is_recording:
            return
        audio = recorder.stop()
        print("Transcribing...")
        # Off the keyboard-hook thread so a slow transcription/tool call
        # never delays the next key press being recognized.
        threading.Thread(
            target=_handle_utterance, args=(transcriber, audio, cfg), daemon=True
        ).start()

    hotkeys = HotkeyManager(cfg, on_start=on_start, on_stop=on_stop)
    hotkeys.start()

    print(f"Ready. Hold [{cfg['hotkeys']['dictate']}] to talk, Ctrl+C to quit.")
    try:
        threading.Event().wait()  # block forever
    except KeyboardInterrupt:
        pass
    finally:
        hotkeys.stop()
        if recorder.is_recording:
            recorder.stop()


def _handle_utterance(transcriber: Transcriber, audio, cfg: dict) -> None:
    try:
        text = transcriber.transcribe(audio)
        if not text:
            print("(nothing transcribed — too short, silence, or filtered)")
            return
        print(f"> {text}")
        answer = llm.run(text, cfg)
        print(f"assistant: {answer}")
    except Exception:
        log.exception("Pipeline failed")


if __name__ == "__main__":
    main()
