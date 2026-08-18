"""Standalone window for reading a long answer in full.

Run as a subprocess (see Overlay._open_window) rather than as another window
of the main app. Qt, like tkinter, wants its widgets on the thread that owns
the event loop, and a separate process keeps this window's lifecycle fully
independent of the overlay's - the same reasoning behind echo-type's
fallback transcript popup (src/echotype/popup.py), which is also a
subprocess.

Unlike the overlay, this window is ordinary and focusable: you're here to
read, scroll, and select text, so it should behave like a normal window.

Text arrives via stdin, not argv - a multi-paragraph answer would risk
hitting Windows' command-line length limit or needing escaping.
"""

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

# Duplicated from theme.py rather than imported - this file runs as a
# standalone subprocess (see the module docstring) and stays self-contained.
# Keep these in sync with theme.CHASSIS / CHASSIS_HI / CHASSIS_EDGE / BONE /
# BONE_2 by hand if that palette changes again.
CHASSIS = "#110C18"
CHASSIS_HI = "#17101F"
CHASSIS_EDGE = "#3C3642"
BONE = "#EDE6F3"
BONE_2 = "#9D96A4"

STYLE = f"""
QWidget {{ background-color: {CHASSIS}; }}
QTextEdit {{
    background-color: {CHASSIS_HI};
    border: 1px solid {CHASSIS_EDGE};
    border-radius: 12px;
    padding: 16px;
    color: {BONE};
    font-family: "Segoe UI";
    font-size: 15px;
    selection-background-color: {BONE_2};
    selection-color: {CHASSIS};
}}
QPushButton {{
    font-family: "Segoe UI";
    font-size: 12px;
    font-weight: 600;
    padding: 8px 20px;
    border-radius: 8px;
    border: 1px solid {CHASSIS_EDGE};
    background-color: {CHASSIS_HI};
    color: {BONE_2};
}}
QPushButton:hover {{ color: {BONE}; border-color: {BONE_2}; }}
"""


def main() -> None:
    text = sys.stdin.read()

    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)

    win = QWidget()
    win.setWindowTitle("Dawna response")
    win.resize(560, 400)

    layout = QVBoxLayout(win)
    layout.setContentsMargins(16, 16, 16, 16)
    layout.setSpacing(12)

    box = QTextEdit()
    box.setPlainText(text)
    box.setReadOnly(True)
    layout.addWidget(box)

    row = QHBoxLayout()
    row.addStretch(1)
    close = QPushButton("Close")
    close.setCursor(Qt.PointingHandCursor)
    close.clicked.connect(win.close)
    row.addWidget(close)
    layout.addLayout(row)

    win.show()
    win.raise_()
    win.activateWindow()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
