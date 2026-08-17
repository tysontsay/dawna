"""The overlay UI: a floating pill shown while dictating, answering, or
waiting on a confirmation. See overlay.py for the drawing/animation
mechanism, bridge.py for how other threads talk to it safely."""

from .bridge import UiBridge
from .overlay import Overlay

__all__ = ["UiBridge", "Overlay"]
