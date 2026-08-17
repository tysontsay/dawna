"""Short-term conversation memory: a rolling window of recent (user, assistant)
text turns, so a follow-up like "what about tomorrow" or "open that again" has
something to resolve against.

Deliberately stores only the plain text exchange, never raw tool-call/
tool-result messages. Those can be paragraphs long (web_search, calendar
summaries) and are often stale a turn later - a follow-up that actually needs
fresh data should make the model re-call the tool, not reason over an old
result. See CLAUDE.md Phase 5 and docs/CODEBASE.md for the full rationale.

Also deliberately in-process only - this resets whenever main.py restarts.
"Short-term" here means the length of one sitting at the keyboard, not
anything durable.
"""

import time


class ConversationMemory:
    """Holds up to `max_turns` recent (user_text, assistant_text) pairs.

    Expires the whole buffer after `idle_timeout_seconds` of no new turns,
    checked lazily in as_messages() rather than with a background timer -
    the buffer is only ever read right before a new llm.run() call, so
    checking staleness at read time is equivalent and needs no extra thread.
    """

    def __init__(self, cfg: dict):
        self._max_turns = cfg["memory"]["max_turns"]
        self._idle_timeout_seconds = cfg["memory"]["idle_timeout_seconds"]
        self._turns: list[tuple[str, str]] = []
        self._last_active: float | None = None

    def add_turn(self, user_text: str, assistant_text: str) -> None:
        self._turns.append((user_text, assistant_text))
        excess = len(self._turns) - self._max_turns
        if excess > 0:
            del self._turns[:excess]
        self._last_active = time.monotonic()

    def as_messages(self) -> list[dict]:
        """Return the buffer as alternating user/assistant message dicts,
        oldest first - the same shape llm.py already builds, so run() can
        just concatenate this in front of the new user message.

        Returns [] (and clears the buffer) if too much idle time has passed
        since the last turn, so a request today doesn't get answered against
        a conversation from hours ago.
        """
        if self._last_active is None:
            return []
        if time.monotonic() - self._last_active > self._idle_timeout_seconds:
            self.clear()
            return []

        messages = []
        for user_text, assistant_text in self._turns:
            messages.append({"role": "user", "content": user_text})
            messages.append({"role": "assistant", "content": assistant_text})
        return messages

    def clear(self) -> None:
        self._turns = []
        self._last_active = None
