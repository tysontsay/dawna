"""Floating overlay - the card that appears while you dictate.

Same idea as echo-type's mic overlay (src/echotype/ui/overlay.py) and the
same hard requirement: this window must NEVER take keyboard focus, so the app
you were typing in stays focused. Qt gives us most of that declaratively
(Qt.Tool | Qt.WindowDoesNotAcceptFocus | WA_ShowWithoutActivating), and the
Windows WS_EX_NOACTIVATE flag is still applied on top via ctypes as a
belt-and-braces guarantee, exactly as echo-type does it.

Built on Qt rather than tkinter. The tkinter version worked, but tkinter
cannot do rounded window corners, drop shadows, real hover states, or
decent text rendering, and it showed - the panels looked like a 1990s dialog
bolted under a styled pill. All of that is native here: the card is a
stylesheet-styled QFrame with a QGraphicsDropShadowEffect, and the only
hand-painted part is the mic + waveform row, drawn with an antialiased
QPainter.

No "idle" state exists. The window is hidden outright until the hotkey goes
down, at which point it appears already in "recording" with the waveform
already moving - never a blank pop-in.
"""

import ctypes
import logging
import math
import subprocess
import sys
from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QPointF, QRectF
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLayout,
    QPushButton, QVBoxLayout, QWidget,
)

from . import theme

log = logging.getLogger(__name__)

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000

BARS = 30
FRAME_MS = 33  # ~30fps
RESPONSE_HIDE_MS = 8000
DONE_HIDE_MS = 1200

# Dismiss button, pinned to the card's top-right corner. Not part of any
# layout - see _Close for why - so the row has to be told to stop short of it.
CLOSE_SIZE = 18
CLOSE_INSET = 9
CLOSE_KEEPOUT = CLOSE_SIZE + CLOSE_INSET + 6

# A real text-height measurement is possible in Qt, but a character count is
# a simpler proxy for "this answer wants its own window" and is easy to
# reason about. Tune if it under/over-triggers in practice.
TRUNCATE_CHARS = 240

# States in which the mic is actually open, so the waveform should be live.
# 'confirm_listening' is the confirm card with the mic hot - you're holding
# the dictate key to speak your answer to the gate instead of clicking it.
LISTENING_STATES = ("recording", "confirm_listening")

# States in which a gate is on screen waiting for an answer. Both accept a
# click and a spoken answer; they differ only in whether the mic is currently
# open, which must not change whether the buttons work.
CONFIRM_STATES = ("confirm", "confirm_listening")

# Shown under the confirm message when a spoken reply couldn't be read as
# either answer. Names both ways out, since the buttons never stopped working.
UNCLEAR_HINT = 'Didn’t catch that — say "confirm" or "cancel", or use the buttons.'


class _Row(QWidget):
    """The mic glyph + waveform strip. The only hand-painted part of the
    overlay - everything else is styled widgets."""

    def __init__(self, overlay):
        super().__init__()
        self.overlay = overlay
        self.setFixedHeight(theme.ROW_H)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        ov = self.overlay
        tint = QColor(ov.lamp())

        cx, cy = 33.0, self.height() / 2
        self._mic(p, cx, cy, tint, ov)

        # Stop short of the dismiss button so the waveform never runs under it.
        x0, x1 = cx + 27, self.width() - CLOSE_KEEPOUT
        if ov.state in ("recording", "confirm_listening"):
            self._wave(p, x0, x1, cy)
        elif ov.state in ("processing", "working"):
            self._shimmer(p, x0, x1, cy)
        elif ov.state in ("done", "error"):
            self._result(p, x0, x1, cy, tint)
        p.end()

    def _mic(self, p, cx, cy, tint, ov) -> None:
        # Ring swells with your voice - only meaningful while the mic is open.
        if ov.state in LISTENING_STATES:
            r = 15.5 + 9 * ov.level
            ring = QColor(tint)
            ring.setAlphaF(0.30 + 0.45 * ov.level)
            p.setPen(QPen(ring, 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), r, r)

        p.setPen(Qt.NoPen)
        p.setBrush(tint)
        body = QRectF(cx - 4.5, cy - 10.5, 9, 16)
        p.drawRoundedRect(body, 4.5, 4.5)

        pen = QPen(tint, 1.7)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        # Cradle arc under the capsule. Qt angles are in 1/16ths of a degree.
        arc = QRectF(cx - 8.5, cy - 7, 17, 17)
        p.drawArc(arc, 200 * 16, 140 * 16)
        p.drawLine(QPointF(cx, cy + 10), QPointF(cx, cy + 13.5))
        p.drawLine(QPointF(cx - 4.5, cy + 13.5), QPointF(cx + 4.5, cy + 13.5))

    def _wave(self, p, x0, x1, cy) -> None:
        bars = self.overlay.bars
        n = len(bars)
        pitch = (x1 - x0) / n
        bw = max(2.0, pitch * 0.44)
        # Nearly the full row height. The waveform is the one thing on this
        # card whose whole job is to be readable at a glance from across the
        # desk, so it gets the space; the processing shimmer stays smaller
        # on purpose, since that one means "wait", not "I can hear you".
        max_h = self.height() / 2 - 9
        p.setPen(Qt.NoPen)
        for i, lvl in enumerate(bars):
            # Taper the oldest samples so the wave dissolves at the left edge
            # instead of ending in a hard vertical cut.
            fade = min(1.0, (i + 1) / (n * 0.28))
            col = QColor(theme.LAMP_REC)
            col.setAlphaF(0.25 + 0.75 * fade)
            p.setBrush(col)
            h = max(2.0, lvl * max_h * fade)
            p.drawRoundedRect(QRectF(x0 + i * pitch, cy - h, bw, h * 2), bw / 2, bw / 2)

    def _shimmer(self, p, x0, x1, cy) -> None:
        pitch = (x1 - x0) / BARS
        bw = max(2.0, pitch * 0.44)
        max_h = self.height() / 2 - 15
        phase = self.overlay.phase
        p.setPen(Qt.NoPen)
        for i in range(BARS):
            # Gaussian pulse sweeping left->right through the bars.
            pos = (phase * 0.9) % (BARS + 12) - 6
            d = (i - pos) / 4.0
            amp = math.exp(-d * d)
            col = QColor(theme.LAMP_PROC)
            col.setAlphaF(0.20 + 0.75 * amp)
            p.setBrush(col)
            h = max(2.0, (0.12 + 0.88 * amp) * max_h * 0.8)
            p.drawRoundedRect(QRectF(x0 + i * pitch, cy - h, bw, h * 2), bw / 2, bw / 2)

    def _result(self, p, x0, x1, cy, tint) -> None:
        mid = (x0 + x1) / 2
        pen = QPen(tint, 2.4)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        if self.overlay.state == "done":
            path = QPainterPath(QPointF(mid - 9, cy))
            path.lineTo(QPointF(mid - 2.5, cy + 6.5))
            path.lineTo(QPointF(mid + 9, cy - 7.5))
            p.drawPath(path)
        else:
            p.drawLine(QPointF(mid - 7.5, cy - 7.5), QPointF(mid + 7.5, cy + 7.5))
            p.drawLine(QPointF(mid + 7.5, cy - 7.5), QPointF(mid - 7.5, cy + 7.5))


class _Close(QWidget):
    """The dismiss (X) button in the card's top-right corner.

    Deliberately NOT in any layout: it's pinned to the card's corner with a
    fixed geometry so it stays put as the card grows and shrinks between
    states. A layout-managed button would have to be added to (and re-laid-out
    by) every panel, and the outer SetFixedSize constraint would then let it
    drift vertically as the body appears and disappears.

    Hand-painted for the same reason the mic is: a QPushButton with a text
    "×" renders as a glyph from whatever font, at whatever baseline, and
    never quite lines up optically with a 18px box.
    """

    def __init__(self, on_click):
        super().__init__()
        self._on_click = on_click
        self._hover = False
        self.setFixedSize(CLOSE_SIZE, CLOSE_SIZE)
        self.setCursor(Qt.PointingHandCursor)
        # Same reasoning as the Confirm/Cancel buttons: this window can't
        # receive keys, so a focus ring would be a lie.
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip("Dismiss")

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._on_click()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect())
        if self._hover:
            # A faint disc only on hover - at rest this should read as a
            # quiet affordance, not a control competing with the state lamp.
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.CHASSIS))
            p.drawEllipse(r)
        pen = QPen(QColor(theme.BONE if self._hover else theme.BONE_3), 1.5)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        m = 5.5  # inset of the stroke ends from the box edge
        p.drawLine(QPointF(m, m), QPointF(r.width() - m, r.height() - m))
        p.drawLine(QPointF(r.width() - m, m), QPointF(m, r.height() - m))
        p.end()


class _Dot(QWidget):
    """The little state lamp beside the ANSWER / CONFIRM label."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(7, 7)
        self._color = theme.LAMP_OK

    def set_color(self, c: str) -> None:
        self._color = c
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self._color))
        p.drawEllipse(self.rect())
        p.end()


class Overlay(QWidget):
    """States: 'recording' | 'processing' | 'working' | 'response' | 'confirm' |
    'confirm_listening' | 'done' | 'error'. No 'idle' - see module docstring.
    Every public method here must only be called on the GUI thread; reach them
    from any other thread via UiBridge.post() / UiBridge.confirm()."""

    def __init__(self, level_source=None):
        super().__init__()
        # Polled once per animation frame rather than pushed from the audio
        # thread: the mic delivers far more blocks per second than the UI
        # redraws, so pushing each one would flood the event queue for no
        # visual gain. Same call echo-type's overlay makes.
        self.level_source = level_source
        self.state = None
        self.level = 0.0
        self.phase = 0.0
        self.bars = deque([0.0] * BARS, maxlen=BARS)
        self._target = 0.0
        self._on_answer = None
        self._answered = False
        self._full_text = None
        # The pending gate's message, kept so confirm_unclear() can re-render
        # it with a hint appended without the caller having to pass it again.
        self._confirm_message = None
        # What tool is currently running, if any - remembered so the confirm
        # gate can hand back to the right "working" panel after you answer it.
        self._activity = None

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool                       # keeps it out of taskbar/Alt-Tab
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground)   # real rounded corners
        self.setAttribute(Qt.WA_ShowWithoutActivating)   # never steal focus
        self.setStyleSheet(theme.STYLESHEET)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(theme.MARGIN, theme.MARGIN, theme.MARGIN, theme.MARGIN)
        # SetFixedSize makes the window track its content EXACTLY - growing
        # when a panel appears and, crucially, shrinking again when it goes.
        # Without this the window kept its tallest size, and because the
        # background is translucent the vacated area was never repainted:
        # the old panel's pixels (mic, text, buttons) stayed on screen
        # underneath the new compact row, so you saw two mics at once.
        # See docs/BUGS.md.
        outer.setSizeConstraint(QLayout.SetFixedSize)

        self.card = QFrame()
        self.card.setObjectName("card")
        self.card.setFixedWidth(theme.WIDTH)
        outer.addWidget(self.card)

        # The thing tkinter could never do.
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 185))
        self.card.setGraphicsEffect(shadow)

        card_l = QVBoxLayout(self.card)
        card_l.setContentsMargins(0, 0, 0, 0)
        card_l.setSpacing(0)

        self.row = _Row(self)
        card_l.addWidget(self.row)

        # Parented to the card and positioned by hand rather than added to
        # card_l - see _Close. The card's width is fixed, and the button is
        # anchored to the top edge, so this geometry never needs recomputing.
        # raise_() puts it above the row in the stacking order (the row is
        # WA_TransparentForMouseEvents anyway, so they can't fight over clicks).
        self.close_btn = _Close(self._dismiss)
        self.close_btn.setParent(self.card)
        self.close_btn.move(theme.WIDTH - CLOSE_SIZE - CLOSE_INSET, CLOSE_INSET)
        self.close_btn.raise_()

        # --- body panel (hidden unless there's something to say) ---
        self.body = QWidget()
        self.body.setVisible(False)
        body_l = QVBoxLayout(self.body)
        body_l.setContentsMargins(18, 0, 18, 15)
        body_l.setSpacing(7)

        label_row = QHBoxLayout()
        label_row.setSpacing(7)
        self.dot = _Dot()
        self.label = QLabel("ANSWER")
        self.label.setObjectName("stateLabel")
        label_row.addWidget(self.dot)
        label_row.addWidget(self.label)
        label_row.addStretch(1)
        body_l.addLayout(label_row)

        self.text = QLabel()
        self.text.setObjectName("answerText")
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        body_l.addWidget(self.text)

        self.buttons = QWidget()
        btn_l = QHBoxLayout(self.buttons)
        btn_l.setContentsMargins(0, 2, 0, 0)
        btn_l.setSpacing(7)
        btn_l.addStretch(1)
        self.btn_secondary = QPushButton()
        self.btn_primary = QPushButton()
        self.btn_primary.setObjectName("primary")
        for b in (self.btn_secondary, self.btn_primary):
            b.setCursor(Qt.PointingHandCursor)
            # Focus would put a keyboard ring on a window that can't receive
            # keys anyway.
            b.setFocusPolicy(Qt.NoFocus)
            btn_l.addWidget(b)
        body_l.addWidget(self.buttons)

        card_l.addWidget(self.body)

        self._anim = QTimer(self)
        self._anim.timeout.connect(self._tick)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide_overlay)
        self._auto_hide_ms = None

        self.btn_secondary.clicked.connect(self._on_secondary)
        self.btn_primary.clicked.connect(self._on_primary)

    # -- appearance helpers --

    def lamp(self) -> str:
        return {
            "recording": theme.LAMP_REC,
            "processing": theme.LAMP_PROC,
            "working": theme.LAMP_PROC,
            "confirm": theme.LAMP_GATE,
            # LAMP_REC, not the gate's sodium: while the key is held the mic
            # is genuinely open, and "the mic is live" is what that colour
            # means everywhere else in this app. The CONFIRM dot below stays
            # sodium, so the card says both things at once - mic hot, gate
            # still pending.
            "confirm_listening": theme.LAMP_REC,
            "response": theme.LAMP_OK,
            "done": theme.LAMP_OK,
            "error": theme.LAMP_ERR,
        }.get(self.state, theme.BONE_2)

    def _place(self) -> None:
        """Bottom-centre of the work area (which already excludes the
        taskbar), 48px up. The card grows upward because the window is
        positioned by its bottom edge."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        # Force the layout to settle first - the window is sized by
        # SetFixedSize, so reading self.height() before activate() can return
        # the *previous* state's height and place the card wrongly.
        self.layout().activate()
        x = area.left() + (area.width() - self.width()) // 2
        y = area.bottom() - self.height() - 48 + theme.MARGIN
        self.move(x, y)

    def _apply_no_activate(self) -> None:
        """Qt's WindowDoesNotAcceptFocus already covers this; setting
        WS_EX_NOACTIVATE directly is the same belt-and-braces guarantee
        echo-type relies on, and costs nothing."""
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            get_l = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_l = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_l.restype = ctypes.c_longlong
            set_l.restype = ctypes.c_longlong
            set_l.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
            set_l(hwnd, GWL_EXSTYLE, get_l(hwnd, GWL_EXSTYLE) | WS_EX_NOACTIVATE)
        except Exception:
            log.exception("Could not apply WS_EX_NOACTIVATE to the overlay")

    def _show(self) -> None:
        self._hide_timer.stop()
        if not self.isVisible():
            self.show()
            self._apply_no_activate()
        self.raise_()
        self._place()
        if not self._anim.isActive():
            self._anim.start(FRAME_MS)

    def _compact(self) -> None:
        self.body.setVisible(False)
        self._full_text = None
        self._activity = None
        self._confirm_message = None

    # -- public API (GUI thread only) --

    def show_recording(self) -> None:
        self._auto_hide_ms = None
        self._compact()
        self.state = "recording"
        self.bars = deque([0.0] * BARS, maxlen=BARS)
        self._show()

    def show_processing(self) -> None:
        self._auto_hide_ms = None
        self._compact()
        self._activity = None
        self.state = "processing"
        self._show()

    def show_transcript(self, text: str) -> None:
        """What the mic actually heard, shown right after transcription and
        before the model ever sees it. Added after a live session where a
        mis-transcription silently drove the wrong tool call and there was no
        way to tell, short of reading the console, whether the words were
        even heard correctly. Still the same "processing" state (a tool may
        run next and replace this with show_working/show_response) - just no
        longer blank while it decides what to do."""
        self.dot.set_color(theme.LAMP_PROC)
        self.label.setText("HEARD")
        self.text.setText(f"“{text}”" if text else "(nothing heard)")
        self.buttons.setVisible(False)
        self.btn_primary.setVisible(False)
        self.btn_secondary.setVisible(False)
        self.body.setVisible(True)
        self._show()

    def show_working(self, activity: str) -> None:
        """A tool is actually running. Distinct from `processing` on purpose:
        processing is the short transcribe-and-decide blip (~1-2s), whereas a
        tool that shells out to the headless Claude CLI can take 30-60s. Same
        LAMP_PROC lamp because both mean "busy", but this one names what it's
        doing and expands the card, so a long wait reads as deliberate work
        rather than a hang."""
        self._auto_hide_ms = None
        self.state = "working"
        self._activity = activity
        self._full_text = None
        self.dot.set_color(theme.LAMP_PROC)
        self.label.setText("WORKING")
        self.text.setText(f"{activity}…")
        self.buttons.setVisible(False)
        self.btn_primary.setVisible(False)
        self.btn_secondary.setVisible(False)
        self.body.setVisible(True)
        self._show()

    def show_response(self, text: str) -> None:
        self.state = "response"
        truncated = len(text) > TRUNCATE_CHARS
        self._full_text = text if truncated else None
        self.dot.set_color(theme.LAMP_OK)
        self.label.setText("ANSWER")
        self.text.setText((text[:TRUNCATE_CHARS].rstrip() + "…") if truncated else text)
        self.btn_primary.setVisible(False)
        self.btn_secondary.setVisible(truncated)
        if truncated:
            self.btn_secondary.setText("Open in window")
        self.buttons.setVisible(truncated)
        self.body.setVisible(True)
        self._show()
        # A long answer must not vanish mid-read - only the short case
        # auto-hides, and even that pauses while the mouse is over the card.
        self._auto_hide_ms = None if truncated else RESPONSE_HIDE_MS
        if self._auto_hide_ms:
            self._hide_timer.start(self._auto_hide_ms)

    def show_confirm(self, message: str, on_answer) -> None:
        self._auto_hide_ms = None
        self.state = "confirm"
        self._on_answer = on_answer
        self._answered = False
        self._full_text = None
        self._confirm_message = message
        self.dot.set_color(theme.LAMP_GATE)
        self.label.setText("CONFIRM")
        self.text.setText(message)
        self.btn_secondary.setText("Cancel")
        self.btn_secondary.setVisible(True)
        self.btn_primary.setText("Confirm")
        self.btn_primary.setVisible(True)
        self.buttons.setVisible(True)
        self.body.setVisible(True)
        self._show()
        # No auto-hide: a safety gate should not disappear on its own.
        # UiBridge.confirm()'s own timeout is what eventually defaults to "no".

    def confirm_listening(self, listening: bool) -> None:
        """Turn the pending gate's mic row on/off while you speak your answer.

        The card keeps saying what it's asking about - the message, both
        buttons, everything - and only the painted row changes, so the mic
        going live is visibly *part of* the gate rather than a new screen that
        replaced it. Deliberately not `show_recording()`: that one calls
        `_compact()`, which would tear down the body and forget `_activity`
        (the "Creating the event…" text `_answer()` hands back to).

        A no-op unless a gate is actually up, so a stray call can't fake one.
        """
        if self.state not in CONFIRM_STATES:
            return
        self.state = "confirm_listening" if listening else "confirm"
        if listening:
            self.bars = deque([0.0] * BARS, maxlen=BARS)
        self._show()

    def confirm_unclear(self) -> None:
        """Re-render the pending gate with "didn't catch that" appended.

        The gate stays open and unanswered - an unrecognised reply must never
        be read as consent (see assistant.voice_confirm). Called instead of
        answer_confirm() when the spoken words didn't clearly mean either yes
        or no.
        """
        if self.state not in CONFIRM_STATES or self._confirm_message is None:
            return
        self.state = "confirm"
        self.text.setText(f"{self._confirm_message}\n\n{UNCLEAR_HINT}")
        self._show()

    def answer_confirm(self, value: bool) -> None:
        """Answer the pending gate from outside the UI - i.e. from a spoken
        "confirm"/"cancel" (see assistant.voice_confirm).

        Goes through the same `_answer()` as the buttons, so it inherits the
        double-answer guard and the hand-back to the "working" panel. State is
        checked here for the same reason `_on_primary` checks it: this must not
        be able to answer a gate that isn't open.
        """
        if self.state in CONFIRM_STATES:
            self._answer(value)

    def flash_done(self, ok: bool = True) -> None:
        self._auto_hide_ms = None
        self._compact()
        self.state = "done" if ok else "error"
        self._show()
        self._hide_timer.start(DONE_HIDE_MS)

    def hide_overlay(self) -> None:
        self._hide_timer.stop()
        self._anim.stop()
        self._compact()
        self.state = None
        self.hide()

    def destroy(self) -> None:
        self._anim.stop()
        self._hide_timer.stop()
        self.close()

    # -- events --

    def enterEvent(self, event) -> None:
        # Don't let an answer disappear out from under a reading cursor.
        self._hide_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._auto_hide_ms:
            self._hide_timer.start(self._auto_hide_ms)
        super().leaveEvent(event)

    def _dismiss(self) -> None:
        """The X. Get the card off screen now, whatever it was showing.

        The one case that isn't just "hide": if a confirmation is pending, a
        worker thread is blocked inside UiBridge.confirm() waiting for an
        answer, and hiding the only way to give one would strand it until the
        180s timeout. Answering "no" first is both the unblocking move and the
        safe one - the same fail-safe default the timeout itself uses.
        """
        if self.state in CONFIRM_STATES:
            self._answer(False)  # note: this re-shows the card...
        self.hide_overlay()      # ...so the hide has to come after it

    def _answer(self, value: bool) -> None:
        if self._answered or self._on_answer is None:
            return
        self._answered = True
        cb, self._on_answer = self._on_answer, None
        cb(value)
        # Answering unblocks the worker thread, which then spends 30-60s in a
        # headless Claude call. Without this the confirm panel just sat there,
        # buttons and all, looking frozen - you couldn't tell the click had
        # registered. Hand back to the "working" panel for the tool that
        # raised this gate, so the wait says what it's waiting on.
        if self._activity:
            self.show_working(self._activity)
        else:
            self.show_processing()

    def _on_primary(self) -> None:
        # CONFIRM_STATES, not just "confirm": the buttons must keep working
        # while the mic is open. Voice was added *alongside* clicking, so
        # starting to speak an answer must not disable the click.
        if self.state in CONFIRM_STATES:
            self._answer(True)

    def _on_secondary(self) -> None:
        if self.state in CONFIRM_STATES:
            self._answer(False)
        elif self._full_text is not None:
            self._open_window(self._full_text)

    def _open_window(self, full_text: str) -> None:
        script = Path(__file__).with_name("response_window.py")
        try:
            proc = subprocess.Popen(
                [sys.executable, str(script)], stdin=subprocess.PIPE,
                text=True, encoding="utf-8",
            )
            proc.stdin.write(full_text)
            proc.stdin.close()
        except OSError:
            log.exception("Could not open the response window")
        # The answer now lives in a window you can actually read and scroll,
        # so the card has nothing left to say - leaving it up would just be
        # two copies of the same text competing for attention.
        self.hide_overlay()

    # -- animation --

    def _tick(self) -> None:
        self.phase += 0.12

        if self.state in LISTENING_STATES and self.level_source is not None:
            self._target = self.level_source()

        # Level smoothing: snap up on attack, glide down on release, so the
        # waveform feels immediate without flickering on every syllable.
        k = 0.55 if self._target > self.level else 0.14
        self.level += (self._target - self.level) * k

        if self.state in LISTENING_STATES:
            # A breathing floor so the row never looks frozen mid-pause.
            floor = 0.06 + 0.03 * math.sin(self.phase * 1.7)
            self.bars.append(max(self.level, floor))
        else:
            self.bars.append(0.0)

        # Only the hand-painted row animates; the styled widgets below it
        # repaint themselves only when their content actually changes.
        self.row.update()
