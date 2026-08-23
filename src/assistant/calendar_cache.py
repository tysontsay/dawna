"""Background prefetch for the calendar's common case.

Most calendar questions are about *today* or *tomorrow* - two days that can
perfectly well be fetched in the background before they're asked for. This
module keeps those two days warm so the common question answers instantly, and
falls through to a live lookup for anything else.

It was built when a lookup cost ~19s through a headless-Claude subprocess, so
the saving was enormous. Since calendar_events started calling the Google
Calendar API directly (google_calendar.py) the live path is itself well under
a second, and this now shaves a fraction of a second rather than 19 of them.
It stays because it is nearly free - `fetch_day` is injected, so swapping the
fetcher underneath it needed no change here at all, which was the point.

Two design decisions worth stating up front, because both are the difference
between this being useful and being a bug factory:

**The cache stores EVENT DATA, never a finished sentence.** The obvious version
of this - cache the answer to "what's on my calendar tomorrow" and replay it -
is wrong, because the cached prose was written to answer one specific question.
Replay it for "am I free tomorrow afternoon?" and you get a confident answer to
a question nobody asked. Caching the day's events as a compact listing means
any question about that day can be answered from it, by the local model that
already phrases every other tool result. It also means this survives the move
to a direct Calendar API - the payload shape stays the same, only the fetcher
underneath it changes.

**Staleness is disclosed, not hidden.** This project has a logged bug about a
stale calendar answer, and `tools.VOLATILE_TOOLS` exists specifically to stop
old calendar text being reused. A cache deliberately reintroduces exactly that
risk, so every cached result carries how old it is in its own return value -
the one channel that only appears when this actually ran.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import threading

log = logging.getLogger(__name__)

# The two days worth prefetching. Anything else is rare enough that a live
# lookup is the honest answer.
TODAY = "today"
TOMORROW = "tomorrow"


# Phrases that unambiguously mean one of the two cached days. Deliberately
# small: a miss here just means a live lookup, while a WRONG match serves
# the wrong day's events, so this errs heavily toward not matching.
_DAY_PATTERNS = {
    TODAY: (
        r"\btoday\b",
        r"\bthis (?:morning|afternoon|evening)\b",
        r"\btonight\b",
        r"\brest of (?:the |my )?day\b",
    ),
    TOMORROW: (
        r"\btomorrow\b",
        r"\btmrw\b",
    ),
}

# If any of these appear, the question is not purely about one cached day -
# it names another day, a date, a range, or a span - so it goes live even if it
# also says "today". "What's on today and Friday?" must never be served from a
# single day's cache.
_DISQUALIFIERS = (
    r"\byesterday\b",
    r"\bmonday\b", r"\btuesday\b", r"\bwednesday\b", r"\bthursday\b",
    r"\bfriday\b", r"\bsaturday\b", r"\bsunday\b",
    r"\bnext\b", r"\blast\b", r"\bthis week\b", r"\bweekend\b",
    r"\bweek\b", r"\bmonth\b", r"\byear\b",
    r"\bjanuary\b", r"\bfebruary\b", r"\bmarch\b", r"\bapril\b", r"\bmay\b",
    r"\bjune\b", r"\bjuly\b", r"\baugust\b", r"\bseptember\b", r"\boctober\b",
    r"\bnovember\b", r"\bdecember\b",
    r"\d{1,2}(?:st|nd|rd|th)\b",          # "the 23rd"
    r"\d{1,2}[/-]\d{1,2}",                 # "8/23"
    r"\bupcoming\b", r"\bcoming up\b",     # open-ended, not one day
)


def day_for_query(query: str) -> str | None:
    """Which cached day this question is entirely about, or None.

    None means "go and look it up live" and is always the safe answer, so
    every ambiguous case returns it. Kept as a module-level function with no
    dependencies precisely so it can be tested exhaustively without a network,
    a clock, or a cache - see scripts/check_calendar_cache.py.
    """
    text = query.lower()

    for pattern in _DISQUALIFIERS:
        if re.search(pattern, text):
            return None

    matched = [
        day for day, patterns in _DAY_PATTERNS.items()
        if any(re.search(p, text) for p in patterns)
    ]
    # Exactly one day, or it isn't a single-day question ("today or tomorrow?").
    if len(matched) == 1:
        return matched[0]
    return None


def _age_phrase(seconds: float) -> str:
    """How stale this is, in words, for the tool's return value."""
    if seconds < 90:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = minutes // 60
    return f"{hours} hour{'s' if hours != 1 else ''} ago"


class CalendarCache:
    """Holds today's and tomorrow's events, refreshed on a background thread.

    `fetch_day` is injected rather than imported so this module never depends
    on how the events are actually retrieved - that is what lets the headless
    Claude fetcher be swapped for a direct Calendar API call later without
    touching anything here. It takes a day label and returns the day's events
    as text, or raises.
    """

    def __init__(self, cfg: dict, fetch_day):
        settings = cfg["tools"]["calendar_events"].get("cache", {})
        self.enabled = bool(settings.get("enabled", False))
        self.refresh_seconds = float(settings.get("refresh_seconds", 600))
        # Deliberately longer than refresh_seconds: one failed refresh should
        # degrade the answer's stated freshness, not blank the cache and send
        # the next question down the live path.
        self.max_age_seconds = float(settings.get("max_age_seconds", 900))
        self._fetch_day = fetch_day
        self._lock = threading.Lock()
        # day label -> (fetched_at_monotonic, calendar_date, payload)
        self._entries: dict[str, tuple[float, dt.date, str]] = {}
        self._stop = threading.Event()

    # --- reading ----------------------------------------------------------

    def lookup(self, query: str) -> str | None:
        """A cached listing for this question, or None to look it up live."""
        if not self.enabled:
            return None
        day = day_for_query(query)
        if day is None:
            return None

        with self._lock:
            entry = self._entries.get(day)
        if entry is None:
            return None

        fetched_at, calendar_date, payload = entry
        age = _monotonic() - fetched_at
        if age > self.max_age_seconds:
            return None
        # Guards the case this would otherwise get silently wrong: the cache
        # was filled before midnight and is being read after it, so "today"
        # now means a different date than the one that was fetched.
        if calendar_date != _date_for(day):
            return None

        return (
            f"{payload}\n\n"
            f"(This is {day}'s schedule, {_date_for(day).isoformat()}, "
            f"checked {_age_phrase(age)}.)"
        )

    # --- refreshing -------------------------------------------------------

    def refresh_once(self) -> None:
        """Fetch both cached days. Never raises - a failed refresh leaves the
        previous entry in place, and `lookup` ages it out on its own."""
        for day in (TODAY, TOMORROW):
            try:
                payload = self._fetch_day(day)
            except Exception as exc:
                # The message, not the traceback, at warning level: the most
                # likely failure is "Google Calendar is not authorised yet",
                # which is an instruction to the user, and a stack trace every
                # refresh interval would bury it. The traceback is still there
                # at debug level for a failure that is actually a bug.
                log.warning("Calendar cache: refresh failed for %s: %s", day, exc)
                log.debug("Calendar cache: refresh traceback", exc_info=True)
                continue
            if not payload:
                continue
            with self._lock:
                self._entries[day] = (_monotonic(), _date_for(day), payload)
            log.info("Calendar cache: refreshed %s", day)

    def start(self) -> None:
        """Begin refreshing in the background. Daemon thread, same reasoning as
        main.py's warm-up: it must never hold up startup or keep the app
        alive, and its failures must never stop the live path working."""
        if not self.enabled:
            log.info("Calendar cache: disabled")
            return

        def loop() -> None:
            while not self._stop.is_set():
                self.refresh_once()
                self._stop.wait(self.refresh_seconds)

        threading.Thread(target=loop, daemon=True, name="calendar-cache").start()
        log.info("Calendar cache: started (refresh every %.0fs)", self.refresh_seconds)

    def stop(self) -> None:
        self._stop.set()


# Indirection so tests can freeze both without patching the stdlib globally.
def _monotonic() -> float:
    import time
    return time.monotonic()


def _date_for(day: str) -> dt.date:
    today = dt.date.today()
    return today if day == TODAY else today + dt.timedelta(days=1)


# --- the one shared instance ----------------------------------------------
#
# tools.calendar_events() takes only (query, cfg), so the cache is reached
# through a module-level singleton rather than by threading another argument
# through every call site. Set by main.py at startup; left None everywhere
# else, which simply means every lookup goes live - so scripts and tests that
# never install one behave exactly as they did before this existed.
_INSTANCE: CalendarCache | None = None


def install(cache: CalendarCache | None) -> None:
    global _INSTANCE
    _INSTANCE = cache


def active() -> CalendarCache | None:
    return _INSTANCE
