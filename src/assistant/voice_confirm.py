"""Interpreting a *spoken* answer to the confirmation gate.

A Phase 5 (polish) item, pulled forward at Tyson's request. The gate itself
already exists: Phase 4b's overlay shows Confirm/Cancel buttons, and
`UiBridge.confirm()` blocks the worker thread until one is clicked. This
module adds a **second** way to answer it - hold the dictate hotkey again and
say "confirm" or "cancel". The buttons are untouched and still work; nothing
here replaces them.

Why a fixed vocabulary instead of asking the LLM
------------------------------------------------
This is the one decision in the project that must not be guessed at - it
gates writes to a real calendar. Routing the reply back through Ollama would
add a 1-2s round trip and a second source of non-determinism, and Phase 2's
standing lesson is that model behaviour is non-deterministic (see the
`open_app` substitution bug). A word list is instant, deterministic, and
readable. The cost is that it only understands the words below - which is
exactly why an unrecognised reply re-prompts instead of picking a side.

The bias throughout is toward NOT acting: anything ambiguous returns None
("say that again"), never a silent yes. Same fail-safe philosophy as
`UiBridge.CONFIRM_TIMEOUT_SECONDS` defaulting to no, and as
`tools._confirm_yes_no` treating a closed stdin as no.
"""

import re

# Single words that count as an answer. Matched as whole tokens, never as
# substrings - a substring check would find "no" inside "Notion" and "yes"
# inside "yesterday", which on a gate like this is not a theoretical concern.
_YES_WORDS = frozenset({
    "confirm", "confirmed", "yes", "yeah", "yep", "yup",
    "affirmative", "ok", "okay", "sure", "proceed", "correct", "approved",
})
_NO_WORDS = frozenset({
    "cancel", "cancelled", "dismiss", "no", "nope", "nah", "negative",
    "stop", "abort", "don't", "dont", "never", "nevermind",
})

# Multi-word answers, matched against the normalised string. Kept separate
# from the word sets because "go ahead" must not be reachable by the word
# "go" alone.
_YES_PHRASES = ("go ahead", "do it", "sounds good", "that's right", "thats right")
_NO_PHRASES = ("never mind", "forget it", "not now", "hold off", "leave it")

# An answer to a yes/no gate is short. A longer utterance that happens to
# contain "yes" is much more likely to be a new request that the user didn't
# realise was going to be read as an answer ("yes and also open Chrome"), so
# it's treated as unrecognised rather than as consent. Generous enough for
# "yeah that's right, go ahead please".
_MAX_ANSWER_WORDS = 8

_PUNCTUATION = re.compile(r"[^a-z0-9' ]+")


def _normalise(text: str) -> str:
    """Lowercase, drop punctuation (keeping the apostrophe in "don't"), and
    collapse whitespace, so tokens compare cleanly against the sets above.

    Whisper returns capitalised, punctuated text even for a single word - a
    spoken "confirm" typically arrives as "Confirm." - so this is not
    optional tidying.
    """
    return " ".join(_PUNCTUATION.sub(" ", text.lower()).split())


def classify(text: str) -> bool | None:
    """Read a transcribed utterance as an answer to a pending confirmation.

    Returns True to go ahead, False to cancel, and **None when it can't tell**
    - the caller must re-prompt on None, never assume either way.

    Ambiguity is resolved by refusing: if the utterance contains both a yes
    cue and a no cue, the result is None. That covers the case that actually
    matters, negation ("don't confirm that", "no, cancel it"), without needing
    to parse grammar - both cues are present, so neither wins.
    """
    normalised = _normalise(text)
    if not normalised:
        return None

    words = normalised.split()
    if len(words) > _MAX_ANSWER_WORDS:
        return None

    token_set = set(words)
    # Pad so a phrase can be matched on word boundaries at either end.
    padded = f" {normalised} "

    yes = bool(token_set & _YES_WORDS) or any(f" {p} " in padded for p in _YES_PHRASES)
    no = bool(token_set & _NO_WORDS) or any(f" {p} " in padded for p in _NO_PHRASES)

    if yes == no:  # both cues present, or neither - either way, don't guess
        return None
    return yes
