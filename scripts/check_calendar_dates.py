"""Offline checks for Python-side date resolution and event formatting.

This is the test that the direct Calendar API path exists to make possible.
While a model resolved "next Sunday", the only way to check the answer was to
ask it and look - non-deterministic, slow, and unassertable. Now the date is a
value, so every phrase this project has ever got wrong can be pinned to a
literal date, at a fixed "today", forever.

Two dates are used as "today" on purpose:
  - Sunday 23 August 2026, because Sunday is where every week-boundary rule
    either holds or falls over.
  - Wednesday 26 August 2026, an ordinary midweek day.

No GPU, no Ollama, no network, no Google credentials - runs in about a second.
"""

import datetime as dt
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from assistant import calendar_dates as D  # noqa: E402
from assistant import google_calendar as G  # noqa: E402
from assistant import tools  # noqa: E402


def _capped_cfg(max_events: int) -> dict:
    """The real config, with a small enough event cap to force truncation."""
    cfg = json.loads((ROOT / "config" / "default_config.json").read_text(encoding="utf-8"))
    cfg["tools"]["calendar_events"]["google_api"]["max_events"] = max_events
    return cfg

SUNDAY = dt.date(2026, 8, 23)
WEDNESDAY = dt.date(2026, 8, 26)
# datetime.timezone.utc, not ZoneInfo: these checks must run with nothing
# installed beyond the project's own dependencies, and ZoneInfo needs a tz
# database that Windows does not ship.
TZ = dt.timezone.utc

failures: list[str] = []


def check(label: str, got, want) -> None:
    if got == want:
        print(f"ok   {label}")
    else:
        failures.append(f"{label}: got {got!r}, wanted {want!r}")
        print(f"FAIL {label}: got {got!r}, wanted {want!r}")


def span(query: str, today: dt.date):
    """The resolved range as ('start', 'end') ISO strings, or None."""
    found = D.resolve(query, today)
    if found is None:
        return None
    return (found.start.isoformat(), found.end.isoformat())


print("--- relative days (asked on Sunday 23 August 2026) ---")
for query, want in [
    ("what's on my calendar today", ("2026-08-23", "2026-08-23")),
    ("am I busy tonight", ("2026-08-23", "2026-08-23")),
    ("anything this afternoon", ("2026-08-23", "2026-08-23")),
    ("what's on my calendar tomorrow", ("2026-08-24", "2026-08-24")),
    ("whats on tmrw", ("2026-08-24", "2026-08-24")),
    ("what did I have yesterday", ("2026-08-22", "2026-08-22")),
    ("what's on the day after tomorrow", ("2026-08-25", "2026-08-25")),
    ("what's on in 3 days", ("2026-08-26", "2026-08-26")),
]:
    check(f"{query!r}", span(query, SUNDAY), want)

print("\n--- the bug that started this: 'next Sunday' ---")
# The live miss was "what am I doing next Sunday?" answering "nothing" while a
# Work shift sat on that day. The date is now a value, so it can simply be
# asserted - and "next X" is defined as the X in NEXT week's Monday-Sunday
# block, which on a Sunday is seven days out, not today.
check("'next sunday' on a Sunday", span("what am I doing next sunday", SUNDAY),
      ("2026-08-30", "2026-08-30"))
# Sunday is the LAST day of a Monday-Sunday week, so "next Sunday" asked on a
# Wednesday is eleven days out, not four - the coming Sunday still belongs to
# this week. That is the convention doing exactly what it says, and it is the
# strongest argument for disclosing the resolved date in every answer: a reader
# who meant the other Sunday sees it immediately.
check("'next sunday' on a Wednesday is NEXT week's Sunday",
      span("what am I doing next sunday", WEDNESDAY), ("2026-09-06", "2026-09-06"))
check("'this sunday' on a Wednesday is the coming one",
      span("anything this sunday", WEDNESDAY), ("2026-08-30", "2026-08-30"))
check("bare 'sunday' on a Sunday means today", span("what's on sunday", SUNDAY),
      ("2026-08-23", "2026-08-23"))
check("'next friday' is next week's Friday", span("what's on next friday", WEDNESDAY),
      ("2026-09-04", "2026-09-04"))
check("bare 'friday' is the coming Friday", span("what's on friday", WEDNESDAY),
      ("2026-08-28", "2026-08-28"))
check("'last monday' is in the past", span("what did I have last monday", WEDNESDAY),
      ("2026-08-24", "2026-08-24"))

print("\n--- weeks and weekends ---")
check("'this week' midweek runs to Sunday", span("what's on this week", WEDNESDAY),
      ("2026-08-26", "2026-08-30"))
check("'next week' is a whole Mon-Sun block", span("what's on next week", WEDNESDAY),
      ("2026-08-31", "2026-09-06"))
check("'last week' is a whole Mon-Sun block", span("what was on last week", WEDNESDAY),
      ("2026-08-17", "2026-08-23"))
# A Sunday "this week" that stopped at today would return a single day and
# almost certainly report it empty - the exact failure mode this project keeps
# hitting. It deliberately runs through NEXT Sunday instead.
check("'this week' on a Sunday covers the coming week",
      span("what's on this week", SUNDAY), ("2026-08-23", "2026-08-30"))
check("'this weekend' on a Wednesday", span("anything this weekend", WEDNESDAY),
      ("2026-08-29", "2026-08-30"))
check("'this weekend' on a Sunday is the one we're in",
      span("anything this weekend", SUNDAY), ("2026-08-22", "2026-08-23"))
check("'next weekend' on a Wednesday", span("anything next weekend", WEDNESDAY),
      ("2026-09-05", "2026-09-06"))
check("'the next 3 days' is a span from today",
      span("what's on the next 3 days", WEDNESDAY), ("2026-08-26", "2026-08-28"))

print("\n--- explicit dates ---")
check("'august 25'", span("what's on august 25", SUNDAY), ("2026-08-25", "2026-08-25"))
check("'aug 25th'", span("what's on aug 25th", SUNDAY), ("2026-08-25", "2026-08-25"))
check("'25 august'", span("what's on 25 august", SUNDAY), ("2026-08-25", "2026-08-25"))
check("'3rd of september'", span("anything 3rd of september", SUNDAY),
      ("2026-09-03", "2026-09-03"))
check("'8/25' is month-first", span("what's on 8/25", SUNDAY),
      ("2026-08-25", "2026-08-25"))
check("'the 25th' with no month", span("what's on the 25th", SUNDAY),
      ("2026-08-25", "2026-08-25"))
# A bare month/day already past rolls into next year rather than answering
# about a date eleven months gone.
check("'january 3' in August means NEXT January",
      span("what's on january 3", SUNDAY), ("2027-01-03", "2027-01-03"))
check("'the 3rd' already past rolls to next month",
      span("what's on the 3rd", SUNDAY), ("2026-09-03", "2026-09-03"))
check("an impossible date resolves to nothing",
      span("what's on february 30", SUNDAY), None)

print("\n--- questions that name NO date (caller uses its default horizon) ---")
for query in [
    "what's on my calendar",
    "do I have any meetings",
    "when is my next meeting with Chris",
    "may I ask you something",          # 'may' is a modal verb here, not May
    "am I free",
]:
    check(f"{query!r}", span(query, SUNDAY), None)

print("\n--- the resolved date is always disclosed ---")
# The whole safety argument for picking a convention on ambiguous phrases is
# that the user is shown which date it picked. If this stops appearing, the
# convention silently becomes a guess.
one = D.resolve("what's on next sunday", SUNDAY)
check("a single day states its full date", one.spoken_dates(), "Sunday 30 August 2026")
many = D.resolve("what's on next week", WEDNESDAY)
check("a range states both ends", many.spoken_dates(),
      "Monday 31 August to Sunday 6 September 2026")
check("day count of a week", many.days, 7)


print("\n--- formatting events into the listing the model reads ---")


def event(title, start, end, all_day=False, declined=False):
    """A google_calendar.Event from ISO strings, without touching the API."""
    return G.Event(
        title=title,
        start=dt.datetime.fromisoformat(start).replace(tzinfo=TZ),
        end=dt.datetime.fromisoformat(end).replace(tzinfo=TZ),
        all_day=all_day,
        declined=declined,
    )


day = dt.date(2026, 8, 24)
check(
    "a timed event",
    G.format_day([event("Standup", "2026-08-24T09:00", "2026-08-24T09:30")], day),
    ["09:00-09:30 Standup"],
)
check(
    "an all-day event (end date is exclusive)",
    G.format_day(
        [event("Chris birthday", "2026-08-24T00:00", "2026-08-25T00:00", all_day=True)],
        day,
    ),
    ["All day Chris birthday"],
)
check(
    "a declined event is marked, never hidden",
    G.format_day(
        [event("Optional sync", "2026-08-24T14:00", "2026-08-24T15:00", declined=True)],
        day,
    ),
    ["14:00-15:00 Optional sync (you declined)"],
)
# The live bug this mirrors: asking for two events created four, and a listing
# that silently merged them hid it.
check(
    "identical events are flagged as possible duplicates",
    G.format_day(
        [
            event("Work", "2026-08-24T17:00", "2026-08-24T21:00"),
            event("Work", "2026-08-24T17:00", "2026-08-24T21:00"),
        ],
        day,
    ),
    [
        "17:00-21:00 Work (appears twice - possible duplicate)",
        "17:00-21:00 Work (appears twice - possible duplicate)",
    ],
)
# A shift crossing midnight would otherwise print "20:00-02:00" and read as
# having ended in the morning of the same day.
check(
    "an event running past midnight says where it ends",
    G.format_day([event("Night shift", "2026-08-24T20:00", "2026-08-25T02:00")], day),
    ["20:00-02:00 Night shift (ends Tuesday)"],
)
check(
    "and shows on the following day as a continuation",
    G.format_day(
        [event("Night shift", "2026-08-24T20:00", "2026-08-25T02:00")],
        dt.date(2026, 8, 25),
    ),
    ["(continues) 20:00-02:00 Night shift (ends Tuesday)"],
)
check(
    "an event ending at exactly midnight belongs to the day it started",
    G.format_day(
        [event("Evening", "2026-08-24T22:00", "2026-08-25T00:00")],
        dt.date(2026, 8, 25),
    ),
    [],
)
check("a day with nothing on it formats as no lines", G.format_day([], day), [])

print("\n--- a multi-day span ---")
span_two = D.DateRange(dt.date(2026, 8, 24), dt.date(2026, 8, 25), "the next 2 days")
# Every day in the range gets a heading, INCLUDING empty ones: an omitted day
# reads as "I didn't check that day", while "No events" is an actual answer.
check(
    "empty days are stated, not skipped",
    G.format_range([event("Standup", "2026-08-24T09:00", "2026-08-24T09:30")], span_two),
    "Monday 24 August\n  09:00-09:30 Standup\nTuesday 25 August\n  No events",
)
check(
    "a single-day span keeps the bare listing the cache stores",
    G.format_range(
        [event("Standup", "2026-08-24T09:00", "2026-08-24T09:30")],
        D.DateRange(day, day, "tomorrow"),
    ),
    "09:00-09:30 Standup",
)

print("\n--- the API query is bounded, and every page is read ---")
# This is the shape of the worst calendar bug this project has logged: an
# UNBOUNDED, unpaginated query reported a day as free because its events sat on
# page two. Both halves of the fix are asserted here against a fake service, so
# no network or credentials are involved.


class _FakeEvents:
    """Stands in for service.events(), recording how it was queried."""

    def __init__(self, pages):
        self.pages = pages          # list of (items, nextPageToken)
        self.calls = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        index = len(self.calls) - 1
        items, token = self.pages[min(index, len(self.pages) - 1)]
        payload = {"items": items}
        if token:
            payload["nextPageToken"] = token
        return _FakeRequest(payload)


class _FakeRequest:
    def __init__(self, payload):
        self.payload = payload

    # Accepts http= because the real client passes each worker thread its own
    # transport - see GoogleCalendar._http_for_this_thread().
    def execute(self, http=None):
        return self.payload


class _FakeService:
    def __init__(self, events):
        self._events = events

    def events(self):
        return self._events


def fake_calendar(pages):
    calendar = G.GoogleCalendar(pathlib.Path("nope"), pathlib.Path("nope"))
    # Pre-seed everything that would otherwise call Google.
    calendar._timezone = TZ
    calendar._calendar_ids = ["primary"]
    calendar._service = _FakeService(_FakeEvents(pages))
    return calendar


one_day = D.DateRange(dt.date(2026, 8, 24), dt.date(2026, 8, 24), "tomorrow")
calendar = fake_calendar([([], None)])
calendar.read(one_day)
query = calendar._service.events().calls[0]
check("timeMin is midnight on the day asked about",
      query["timeMin"], "2026-08-24T00:00:00+00:00")
# The window is half-open: an inclusive end date becomes midnight at the START
# of the following day, so a 23:30 event on the 24th is still inside it.
check("timeMax is midnight at the start of the NEXT day",
      query["timeMax"], "2026-08-25T00:00:00+00:00")
check("recurring events are expanded into occurrences",
      query["singleEvents"], True)

raw = {
    "summary": "Work",
    "start": {"dateTime": "2026-08-24T17:00:00+00:00"},
    "end": {"dateTime": "2026-08-24T21:00:00+00:00"},
}
paged = fake_calendar([([], "page-2"), ([raw], None)])
events = paged.read(one_day)
check("a second page is fetched, not assumed empty", len(events), 1)
check("the second request carried the page token",
      paged._service.events().calls[1]["pageToken"], "page-2")
# The bug's actual symptom was an empty answer. This is the assertion that the
# symptom is gone.
check("events on page two still reach the listing",
      G.format_day(events, dt.date(2026, 8, 24)), ["17:00-21:00 Work"])

week = D.DateRange(dt.date(2026, 8, 24), dt.date(2026, 8, 30), "next week")
calendar = fake_calendar([([], None)])
calendar.read(week)
query = calendar._service.events().calls[0]
check("a week-long span bounds to the whole week",
      (query["timeMin"], query["timeMax"]),
      ("2026-08-24T00:00:00+00:00", "2026-08-31T00:00:00+00:00"))

print("\n--- a busy calendar must not starve the ones read after it ---")
# max_events is a budget PER CALENDAR, and the merged result is trimmed only
# after sorting. Spending one shared budget in read order looks equivalent and
# is not: a busy first calendar would silently swallow every event on the
# second - the same "confidently reports an empty day" failure by another route.


class _PerCalendarEvents:
    """A fake events() whose contents depend on which calendar is asked for."""

    def __init__(self, by_calendar):
        self.by_calendar = by_calendar
        self.calls = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeRequest({"items": self.by_calendar[kwargs["calendarId"]]})


def timed(title, hour, minute=0, calendar_day="2026-08-24"):
    return {
        "summary": title,
        "start": {"dateTime": f"{calendar_day}T{hour:02d}:{minute:02d}:00+00:00"},
        "end": {"dateTime": f"{calendar_day}T{hour:02d}:{minute:02d}:30+00:00"},
    }


def busy_calendar():
    calendar = G.GoogleCalendar(pathlib.Path("nope"), pathlib.Path("nope"))
    calendar._timezone = TZ
    calendar._calendar_ids = ["work", "personal"]
    calendar._service = _FakeService(_PerCalendarEvents({
        # Exactly fills a max_events=5 budget on its own.
        "work": [timed(f"Shift {n}", 8 + n) for n in range(5)],
        "personal": [timed("Dentist", 8, 30)],
    }))
    return calendar


# The fetch-level property: the budget is per calendar, so a first calendar
# that fills it completely must NOT stop the second from being read at all.
raw = busy_calendar().events_in_range(one_day, max_events=5)
check("a full first calendar does not stop the second being fetched",
      len(raw), 6)
check("and the second calendar's event is among them",
      "Dentist" in [item["summary"] for item in raw], True)

# The merge-level property: the cap applies to the sorted result, so what gets
# dropped is the LATEST event - never "whichever calendar was read last".
titles = [e.title for e in busy_calendar().read(one_day, max_events=5)]
check("the merged result is capped", len(titles), 5)
check("trimmed by time, so the 08:30 event survives",
      titles[:2], ["Shift 0", "Dentist"])
check("and the last event of the day is what falls off",
      "Shift 4" in titles, False)
# Dropping events silently is exactly the failure this project keeps hitting,
# so a truncated answer has to say so. Goes through the real tool entry point,
# with the fake installed as the shared client.
G._CLIENT = busy_calendar()
try:
    answer = tools._calendar_via_api("what's on tomorrow", _capped_cfg(5))
finally:
    G.reset()
check("truncation is disclosed in the answer",
      "Stopped after 5 events" in answer, True)
check("and the answer still states the date it resolved to",
      "Schedule for tomorrow (" in answer, True)

print("\n--- a dead grant is surfaced, a rate limit is not ---")


class _Resp:
    def __init__(self, status):
        self.status = status


class _FakeHttpError(Exception):
    def __init__(self, status, body=""):
        super().__init__(body)
        self.resp = _Resp(status)
        self._body = body

    def __str__(self):
        return self._body


class _Failing:
    def __init__(self, exc):
        self.exc = exc

    def execute(self, http=None):
        raise self.exc


import googleapiclient.errors  # noqa: E402

# _execute catches the real HttpError, so the fake has to be one.
googleapiclient.errors.HttpError = _FakeHttpError

probe = G.GoogleCalendar(pathlib.Path("nope"), pathlib.Path("nope"))
for status, body, should_surface in [
    (401, "invalid credentials", True),
    (403, "insufficientPermissions", True),
    (403, "userRateLimitExceeded", False),
    (500, "backend blew up", False),
]:
    try:
        probe._execute(_Failing(_FakeHttpError(status, body)))
        raised = "nothing"
    except G.CalendarUnavailable:
        raised = "CalendarUnavailable"
    except _FakeHttpError:
        raised = "passed through"
    want = "CalendarUnavailable" if should_surface else "passed through"
    check(f"{status} {body!r}", raised, want)


print("\n--- the cache and the resolver must agree on what a word means ---")
# calendar_cache decides whether a question may be served from the prefetch;
# calendar_dates decides which date a live lookup reads. If these two ever
# disagree, the same sentence answers about different days depending only on
# whether the cache happened to be warm.
from assistant import calendar_cache as C  # noqa: E402

for query in [
    "what's on my calendar today", "am I busy tonight", "anything this afternoon",
    "what's on for the rest of the day", "what's on my calendar tomorrow",
    "whats on tmrw",
]:
    cached_day = C.day_for_query(query)
    resolved = D.resolve(query, WEDNESDAY)
    expected = WEDNESDAY if cached_day == C.TODAY else WEDNESDAY + dt.timedelta(days=1)
    check(
        f"{query!r} -> both say {cached_day}",
        (resolved.start, resolved.end),
        (expected, expected),
    )


print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for failure in failures:
        print(f"  {failure}")
    sys.exit(1)
print("PASS")
