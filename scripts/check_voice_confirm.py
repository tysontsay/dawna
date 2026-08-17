"""Check that spoken answers to the confirmation gate are read correctly.

Exercises `assistant.voice_confirm.classify()` against transcripts shaped the
way faster-whisper actually returns them (capitalised, punctuated, sometimes a
single word). Unlike scripts/check_tool_calling.py this needs no GPU, no
Ollama, and no network - the classifier is pure string work, which is the
whole reason it isn't the model's job. So this is fast and worth re-running
after any edit to the word lists.

Run from the repo root:

    .venv\\Scripts\\python.exe scripts\\check_voice_confirm.py

Exits non-zero if any case regresses.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from assistant import voice_confirm  # noqa: E402

# (transcript, expected) where True=confirm, False=cancel, None="couldn't tell,
# re-prompt". None is a *feature*, not a gap - see the module docstring.
CASES = [
    # --- clear yes ---
    ("Confirm.", True),
    ("confirm", True),
    ("Yes.", True),
    ("Yeah.", True),
    ("Yep!", True),
    ("Affirmative.", True),
    ("Okay.", True),
    ("Sure.", True),
    ("Proceed.", True),
    ("Go ahead.", True),
    ("Do it.", True),
    ("Yeah that's right, go ahead please.", True),

    # --- clear no ---
    ("Cancel.", False),
    ("Dismiss.", False),
    ("No.", False),
    ("Nope.", False),
    ("Negative.", False),
    ("Stop.", False),
    ("Abort.", False),
    ("Never mind.", False),
    ("Nevermind.", False),
    ("Forget it.", False),
    # Uncertainty resolves to "don't", which is the fail-safe direction for a
    # gate that writes to a real calendar. Deliberate, not a near-miss.
    ("I don't know.", False),

    # --- must NOT be read as an answer ---
    ("", None),                              # nothing transcribed
    ("No, confirm it.", None),               # both cues -> refuse to guess
    ("Don't confirm that.", None),           # negation -> refuse to guess
    ("Search Notion for my notes.", None),   # 'Notion' must not match 'no'
    ("What did I do yesterday?", None),      # 'yesterday' must not match 'yes'
    ("Open Chrome.", None),
    ("What time is it?", None),
    # Long enough that it's plainly a new request, not an answer, even though
    # it opens with "yes" - see _MAX_ANSWER_WORDS.
    ("Yes and also open Chrome and then search the web for me", None),
]


def main() -> int:
    failures = 0
    for text, expected in CASES:
        got = voice_confirm.classify(text)
        # `is`, not `==`: False == 0 and None is falsy, so identity is the only
        # comparison that tells "cancel" apart from "couldn't tell".
        ok = got is expected
        if not ok:
            failures += 1
        print(f"{'ok  ' if ok else 'FAIL'} {text!r:55} -> {got!r} (expected {expected!r})")

    print(f"\n{len(CASES) - failures}/{len(CASES)} passed")
    if failures:
        print("Some cases regressed - check the word lists in voice_confirm.py")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
