"""Design tokens for the overlay: colour, type, and the Qt stylesheet.

Fixed values rather than anything light/dark-aware - this is a desktop
element floating over arbitrary wallpaper, not a themed page, so it always
looks the same. The palette is deliberately NOT echo-type's blue-black/indigo
(see that project's src/echotype/ui/theme.py) so the two overlays are never
confused if both are on screen at once.

The organizing idea, carried over from the published design mockup: colour
means state, and nothing else on this surface gets to use it. The lamp
colours below are the only chroma anywhere in the overlay.
"""


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(c))) for c in rgb)


def mix(a: str, b: str, t: float) -> str:
    """Blend hex colors a->b by t in 0..1."""
    t = max(0.0, min(1.0, t))
    ra, ga, ba = _hex_to_rgb(a)
    rb, gb, bb = _hex_to_rgb(b)
    return _rgb_to_hex((ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t))


# -- palette: "Amethyst" - deep violet chassis + lavender-white text --------
# Swapped in from a design mockup (2026-08-17). Only two colours are the
# mockup's actual anchors - CHASSIS_HI (its "surface" swatch) and BONE (its
# "text" swatch); the rest of the chassis/text ramp is derived from those two
# with mix() so the brightness relationships that made the old warm-carbon
# palette read correctly (button < card body < border, text > label > meta)
# carry over unchanged instead of being hand-picked to accidentally match.

CHASSIS_HI = "#17101F"                      # card body ("surface" swatch)
CHASSIS = mix(CHASSIS_HI, "#000000", 0.22)  # resting buttons - darker than the card
CHASSIS_EDGE = mix(CHASSIS_HI, "#FFFFFF", 0.16)  # borders - lighter than the card
BONE = "#EDE6F3"                            # primary text ("text" swatch)
BONE_2 = mix(BONE, CHASSIS_HI, 0.37)        # state label
BONE_3 = mix(BONE, CHASSIS_HI, 0.60)        # meta text / resting icon strokes

# instrument lamps - each means exactly one state, never decoration
LAMP_REC = "#B672F0"   # recording - amethyst ("record" swatch)
LAMP_PROC = "#E48AD3"  # processing - orchid ("process" swatch)
LAMP_GATE = "#E7A33F"  # confirm - sodium, kept from the old palette: the
                        # mockup has no confirm state to source a colour
                        # from, and sodium reads as "needs input" against
                        # every other lamp here without colliding with any
                        # of them the way a fifth purple/pink tone would.
LAMP_OK = "#7ED9A8"    # response / done - mint ("success" swatch)
LAMP_ERR = "#FF6B8A"   # error - rose ("error" swatch). Previously error
                        # reused LAMP_REC (recording); the mockup gives it
                        # its own swatch so the two are now visually distinct.

FAMILY = "Segoe UI"
FAMILY_MONO = "Cascadia Mono"

# Card geometry (logical px; Qt handles DPI scaling itself, unlike tkinter
# where every dimension had to be multiplied by a scale factor by hand).
# Deliberately compact - this thing sits over whatever you're actually doing,
# so it should read at a glance without claiming much screen.
WIDTH = 370
ROW_H = 60
RADIUS = 16
MARGIN = 20  # empty space around the card, so the drop shadow has room


# -- stylesheet --------------------------------------------------------------
# Everything visual that isn't the hand-painted mic/waveform row lives here.
# This is the whole reason for the move off tkinter: border-radius, real
# padding, hover states, and a drop shadow (applied separately as a
# QGraphicsDropShadowEffect) are simply not expressible in tkinter.

STYLESHEET = f"""
#card {{
    background-color: {CHASSIS_HI};
    border: 1px solid {CHASSIS_EDGE};
    border-radius: {RADIUS}px;
}}

#stateLabel {{
    color: {BONE_2};
    font-family: "{FAMILY}";
    font-size: 9px;
    font-weight: 700;
    letter-spacing: 1.6px;
}}

#answerText {{
    color: {BONE};
    font-family: "{FAMILY}";
    font-size: 12.5px;
    line-height: 18px;
    background: transparent;
}}

#metaText {{
    color: {BONE_3};
    font-family: "{FAMILY_MONO}";
    font-size: 10px;
    background: transparent;
}}

QPushButton {{
    font-family: "{FAMILY}";
    font-size: 11px;
    font-weight: 600;
    padding: 6px 14px;
    border-radius: 7px;
    border: 1px solid {CHASSIS_EDGE};
    background-color: {CHASSIS};
    color: {BONE_2};
}}
QPushButton:hover {{
    background-color: {mix(CHASSIS, '#FFFFFF', 0.10)};
    color: {BONE};
    border-color: {mix(CHASSIS_EDGE, '#FFFFFF', 0.18)};
}}
QPushButton:pressed {{
    background-color: {mix(CHASSIS, '#000000', 0.25)};
}}

QPushButton#primary {{
    background-color: {LAMP_GATE};
    border: 1px solid {LAMP_GATE};
    color: #1B1409;
}}
QPushButton#primary:hover {{
    background-color: {mix(LAMP_GATE, '#FFFFFF', 0.16)};
    border-color: {mix(LAMP_GATE, '#FFFFFF', 0.16)};
    color: #1B1409;
}}
QPushButton#primary:pressed {{
    background-color: {mix(LAMP_GATE, '#000000', 0.14)};
}}
"""
