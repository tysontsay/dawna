"""Global hold-to-talk hotkey.

Uses the `keyboard` library so the hotkey works system-wide regardless of
which app has focus.

Matching is done on the event *name* via a raw keyboard.hook, NOT via
keyboard.on_press_key: on_press_key matches by scan code, and for extended
keys like right ctrl the scan code Windows delivers is not in the library's
lookup table, so its callbacks silently never fire (verified on this
machine, carried over from the echo-type project this was ported from).

Key auto-repeat fires 'down' repeatedly while held — the _held flag makes
sure only the first press starts a recording.
"""

import logging

import keyboard

log = logging.getLogger(__name__)


class HotkeyManager:
    def __init__(self, cfg: dict, on_start, on_stop):
        self.dictate_key = self._normalize(cfg["hotkeys"]["dictate"])
        self.on_start = on_start
        self.on_stop = on_stop
        self._held = False
        self._hook = None

    @staticmethod
    def _normalize(name: str) -> str:
        try:
            return keyboard.normalize_name(name)
        except Exception:
            return name.lower().strip()

    def start(self) -> None:
        self._hook = keyboard.hook(self._on_event)
        log.info("Hotkey active: hold [%s] to dictate", self.dictate_key)

    def stop(self) -> None:
        keyboard.unhook_all()
        self._hook = None

    def _on_event(self, event) -> None:
        if event.name != self.dictate_key:
            return
        if event.event_type == keyboard.KEY_DOWN:
            if self._held:
                return  # key auto-repeat
            self._held = True
            self.on_start()
        elif event.event_type == keyboard.KEY_UP:
            if not self._held:
                return
            self._held = False
            self.on_stop()
