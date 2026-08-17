"""Thread marshalling for Qt, plus the confirm() request/response pattern.

Qt, like tkinter before it, requires every widget touch to happen on the
thread that owns the UI. The audio, keyboard-hook, and per-utterance worker
threads all need to drive the overlay, so every cross-thread call goes
through UiBridge.post().

The mechanism is a Qt signal connected with Qt.QueuedConnection: emitting a
signal is thread-safe from any thread, and a queued connection means the slot
runs later on the receiving object's thread (the main/GUI thread) rather than
inline on the caller's. This replaces the tkinter version's
`root.after(0, ...)`, which did the same job.

confirm() is the one piece with no echo-type precedent - that project's
overlay calls are all fire-and-forget, since nothing there ever needed the
calling thread to wait for an answer. A tool with a real side effect does:
the worker thread running tools.create_calendar_event() must not proceed
until a human has actually answered - by clicking Confirm/Cancel, or by
holding the dictate key and saying so (assistant.voice_confirm). Both routes
end at the same Overlay._answer(), so the blocked thread doesn't know or care
which one was used.
"""

import logging
import threading

from PySide6.QtCore import QObject, Qt, Signal

log = logging.getLogger(__name__)

# How long to wait for a confirm click before giving up and answering "no".
# A tool with real side effects should never fire just because nobody was
# around to answer - the same fail-safe philosophy as the console
# implementation's EOFError handling (tools._confirm_yes_no).
CONFIRM_TIMEOUT_SECONDS = 180.0


class UiBridge(QObject):
    # Carries a zero-argument callable to run on the GUI thread.
    _invoke = Signal(object)

    def __init__(self):
        super().__init__()
        self._alive = True
        # Set by main.py once the Overlay exists. A plain attribute rather
        # than a constructor argument because only confirm() needs it.
        self.overlay = None
        # True while a gate is on screen waiting to be answered. main.py reads
        # this from the keyboard-hook thread to decide whether the next hotkey
        # hold is a new request or an answer to the gate, which is why it lives
        # here (thread-safe to read) rather than being inferred from
        # Overlay.state (GUI thread only - see the Overlay docstring).
        self._pending_confirm = False
        self._invoke.connect(self._run, Qt.QueuedConnection)

    def post(self, fn, *args) -> None:
        """Run fn(*args) on the GUI thread. Safe to call from any thread."""
        if not self._alive:
            return
        self._invoke.emit(lambda: fn(*args))

    @staticmethod
    def _run(fn) -> None:
        try:
            fn()
        except Exception:
            log.exception("UI callback failed")

    def is_confirm_pending(self) -> bool:
        """True while a confirmation is on screen unanswered.

        Safe to call from any thread (a bare bool read). main.py uses it to
        route the next utterance: to the pending gate if one is open, to
        llm.run() otherwise.
        """
        return self._pending_confirm

    def confirm(self, message: str) -> bool:
        """Show the confirm panel and block the CALLING thread until the user
        answers - by clicking Confirm/Cancel, or by speaking (see
        assistant.voice_confirm) - or until CONFIRM_TIMEOUT_SECONDS elapses.

        Never call this from the GUI thread - it would deadlock waiting on an
        event that only a GUI-thread callback can set. Returns False (never
        confirmed) if no overlay is wired up at all.
        """
        if self.overlay is None:
            return False

        event = threading.Event()
        result = {"value": False}

        def on_answer(value: bool) -> None:
            # Cleared here rather than only in the finally below so the gate
            # stops accepting spoken answers the instant it's answered. If it
            # waited for this method to resume, a hotkey hold in that window
            # would be routed to a gate that no longer exists and swallowed.
            self._pending_confirm = False
            result["value"] = value
            event.set()

        self._pending_confirm = True
        try:
            self.post(self.overlay.show_confirm, message, on_answer)
            if not event.wait(CONFIRM_TIMEOUT_SECONDS):
                log.warning(
                    "Confirmation timed out after %ss with no answer - defaulting to no",
                    CONFIRM_TIMEOUT_SECONDS,
                )
                self.post(self.overlay.hide_overlay)
        finally:
            # Belt-and-braces: covers the timeout path and any exception,
            # where on_answer never ran.
            self._pending_confirm = False
        return result["value"]

    def shutdown(self) -> None:
        self._alive = False
