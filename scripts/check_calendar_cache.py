"""Offline checks for the calendar prefetch cache.

The whole risk of this feature sits in one decision: **may this question be
answered from a cached day?** A false negative just means a live lookup (no
harm). A false positive serves the wrong day's events with confidence - which
is the exact failure this project already logged once, when a calendar
follow-up got answered from stale text. So `day_for_query` gets tested far
harder than the plumbing around it.

No GPU, no Ollama, no network, no Claude CLI - runs in about a second.
"""
import datetime as dt
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from assistant import calendar_cache as C  # noqa: E402

CFG = json.loads(
    (pathlib.Path(__file__).resolve().parents[1] / "config" / "default_config.json")
    .read_text(encoding="utf-8")
)

failures: list[str] = []


def check(label: str, got, want) -> None:
    if got == want:
        print(f"ok   {label}")
    else:
        failures.append(f"{label}: got {got!r}, wanted {want!r}")
        print(f"FAIL {label}: got {got!r}, wanted {want!r}")


print("--- questions that MAY be served from cache ---")
for q, want in [
    ("What's on my calendar today?", C.TODAY),
    ("what do i have on today", C.TODAY),
    ("Am I busy tonight?", C.TODAY),
    ("what's on for the rest of the day", C.TODAY),
    ("Do I have anything this afternoon?", C.TODAY),
    ("What's on my calendar tomorrow?", C.TOMORROW),
    ("am i free tomorrow", C.TOMORROW),
    ("whats on tmrw", C.TOMORROW),
]:
    check(f"{q!r}", C.day_for_query(q), want)

print("\n--- questions that MUST go live (a wrong hit here is the real bug) ---")
for q in [
    # Another day named alongside the cached one.
    "What's on today and Friday?",
    "anything tomorrow or Monday?",
    "today or tomorrow, which is busier?",
    # Not one of the cached days at all.
    "What's on my calendar Sunday?",
    "what am I doing next Sunday",
    "what's on next week",
    "anything this weekend?",
    "what did I have yesterday",
    "what's on August 23rd",
    "am I busy on 8/23",
    "what's coming up",
    "what's on this month",
    # No day reference at all.
    "when is my next meeting with Chris",
    "do I have any meetings",
]:
    check(f"{q!r}", C.day_for_query(q), None)

print("\n--- the cache itself ---")


class _Clock:
    """Controllable stand-in for time.monotonic, so ageing is tested without
    actually waiting 15 minutes."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


clock = _Clock()
C._monotonic = clock

calls = []


def fake_fetch(day):
    calls.append(day)
    return f"09:30-17:00 Working ({day})"


cache = C.CalendarCache(CFG, fake_fetch)
check("enabled from config", cache.enabled, True)

# Nothing cached yet -> live lookup.
check("empty cache returns None", cache.lookup("what's on today"), None)

cache.refresh_once()
check("refresh fetched both days", sorted(calls), [C.TODAY, C.TOMORROW])

hit = cache.lookup("what's on my calendar today?")
check("hit returns the listing", hit is not None and "Working (today)" in hit, True)
check("hit discloses freshness", hit is not None and "checked just now" in hit, True)
check("hit states the date", dt.date.today().isoformat() in (hit or ""), True)

check("a non-cached day still misses", cache.lookup("what's on Sunday?"), None)

# Age past max_age_seconds -> refuse to serve, don't quietly serve stale data.
clock.now += cache.max_age_seconds + 1
check("expired entry returns None", cache.lookup("what's on today"), None)

# Fresh again, but the calendar date has rolled over past midnight: "today"
# now means a different date than the one that was fetched.
clock.now = 1000.0
with cache._lock:
    fetched_at, _date, payload = cache._entries[C.TODAY]
    cache._entries[C.TODAY] = (fetched_at, dt.date.today() - dt.timedelta(days=1), payload)
check("stale across midnight returns None", cache.lookup("what's on today"), None)

# A failing fetcher must never poison the cache or raise.
cache2 = C.CalendarCache(CFG, lambda day: (_ for _ in ()).throw(RuntimeError("boom")))
try:
    cache2.refresh_once()
    check("failed refresh does not raise", True, True)
except Exception as exc:  # pragma: no cover
    check("failed refresh does not raise", f"raised {exc}", True)
check("failed refresh caches nothing", cache2.lookup("what's on today"), None)

# Disabled means always live, whatever is in the query.
disabled = json.loads(json.dumps(CFG))
disabled["tools"]["calendar_events"]["cache"]["enabled"] = False
off = C.CalendarCache(disabled, fake_fetch)
off.refresh_once()
check("disabled cache never serves", off.lookup("what's on today"), None)

print()
if failures:
    for f in failures:
        print("FAILURE:", f)
    raise SystemExit(1)
print("PASS")
