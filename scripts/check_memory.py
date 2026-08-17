"""Check ConversationMemory's eviction, ordering, and idle-expiry behavior.

Unlike scripts/check_tool_calling.py this needs no GPU, no Ollama, and no
network - it's pure buffer/timestamp logic, so it's cheap to re-run after any
edit to memory.py. Idle expiry is tested by monkeypatching time.monotonic
rather than actually sleeping for idle_timeout_seconds.

Run from the repo root:

    .venv\\Scripts\\python.exe scripts\\check_memory.py

Exits non-zero if any case fails.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from assistant import memory  # noqa: E402

_CFG = {"memory": {"max_turns": 3, "idle_timeout_seconds": 100}}


def _fake_clock(start: float = 1000.0):
    """A mutable monotonic-clock stand-in: state() reads it, advance() moves
    it forward. Lets expiry be tested without a real sleep."""
    state = {"t": start}
    return state


def check_empty_buffer_returns_no_messages() -> str | None:
    mem = memory.ConversationMemory(_CFG)
    if mem.as_messages() != []:
        return f"expected [] before any turn, got {mem.as_messages()!r}"
    return None


def check_single_turn_shape() -> str | None:
    mem = memory.ConversationMemory(_CFG)
    mem.add_turn("what time is it", "it's 3pm")
    got = mem.as_messages()
    expected = [
        {"role": "user", "content": "what time is it"},
        {"role": "assistant", "content": "it's 3pm"},
    ]
    if got != expected:
        return f"expected {expected!r}, got {got!r}"
    return None


def check_eviction_past_max_turns() -> str | None:
    mem = memory.ConversationMemory(_CFG)  # max_turns=3
    for i in range(5):
        mem.add_turn(f"user {i}", f"assistant {i}")
    got = mem.as_messages()
    # Only the last 3 turns (2, 3, 4) should survive, oldest first.
    expected_users = ["user 2", "user 3", "user 4"]
    got_users = [m["content"] for m in got if m["role"] == "user"]
    if got_users != expected_users:
        return f"expected surviving turns {expected_users!r}, got {got_users!r}"
    return None


def check_idle_expiry_clears_buffer() -> str | None:
    mem = memory.ConversationMemory(_CFG)  # idle_timeout_seconds=100
    clock = _fake_clock()
    memory.time.monotonic = lambda: clock["t"]
    try:
        mem.add_turn("hello", "hi there")
        clock["t"] += 50  # still within the 100s window
        if mem.as_messages() == []:
            return "expired too early (50s < 100s idle timeout)"
        clock["t"] += 51  # now 101s since the turn was added
        if mem.as_messages() != []:
            return "did not expire after exceeding idle_timeout_seconds"
        if mem._turns != []:
            return "expiry must clear the underlying buffer, not just the read"
    finally:
        memory.time.monotonic = __import__("time").monotonic
    return None


def check_clear() -> str | None:
    mem = memory.ConversationMemory(_CFG)
    mem.add_turn("a", "b")
    mem.clear()
    if mem.as_messages() != []:
        return "clear() did not empty the buffer"
    return None


CASES = [
    check_empty_buffer_returns_no_messages,
    check_single_turn_shape,
    check_eviction_past_max_turns,
    check_idle_expiry_clears_buffer,
    check_clear,
]


def main() -> int:
    failures = 0
    for case in CASES:
        error = case()
        ok = error is None
        if not ok:
            failures += 1
        print(f"{'ok  ' if ok else 'FAIL'} {case.__name__}" + (f" -> {error}" if error else ""))

    print(f"\n{len(CASES) - failures}/{len(CASES)} passed")
    if failures:
        print("Some cases failed - check memory.py")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
