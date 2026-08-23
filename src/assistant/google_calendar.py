"""Read the user's Google Calendar directly, over the Calendar REST API.

This replaces a headless Claude subprocess. That subprocess worked, but it was
an *agent* wrapped around what is really one bounded HTTP request: measured at
~19s per lookup, of which roughly 90% was the agent thinking rather than the
calendar answering (docs/BUGS.md). It also cost money per lookup and sent the
question off this machine, which is the opposite of what this project is for.

Three things are worth knowing before changing anything here:

**Read-only is enforced by Google, not by this file.** SCOPES asks for
`calendar.readonly`, so the token this code holds is *incapable* of writing -
the API rejects a write attempt regardless of what the code asks for. That is
a stronger guarantee than any check in this repo could be, and it is the same
reasoning as open_app's allowlist: Python binds, wording only pressures. The
write tools (create/delete) deliberately stay on the headless-Claude path so
this token never needs a scope that can modify a calendar.

**The OAuth browser flow never runs from inside the assistant.** Authorising
opens a browser and blocks until a human clicks something, which inside the
voice loop would look exactly like a hang. So this module only ever *loads* an
existing token (refreshing it silently when it has expired); getting the first
one is a deliberate, separate act - `scripts/google_calendar_auth.py`. If no
usable token exists, the tool says so in words rather than blocking.

**Every calendar the user has selected is read, not just "primary".** Reading
only the primary calendar is a ready-made instance of the failure this project
keeps logging - confidently reporting an empty day when the events were simply
somewhere the query never looked.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo

from .calendar_dates import DateRange

log = logging.getLogger(__name__)

# Read-only, and deliberately the *narrowest* Calendar scope there is. Widening
# this is a security decision, not a convenience one: the token stored in
# token.json inherits whatever is listed here, so a broader scope would leave a
# file on disk capable of modifying a real calendar. If this list changes,
# token.json must be deleted and re-authorised - Google grants scopes at
# consent time, so an existing token silently keeps the OLD set.
SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]


class CalendarUnavailable(Exception):
    """The calendar cannot be read right now, with a reason fit to show a user.

    Distinct from a generic exception on purpose: the tool layer turns this
    into a sentence the assistant reads out, so the message must always say
    what the user can actually do about it.
    """


class GoogleCalendar:
    """A thin, thread-safe reader for one Google account's calendars.

    Thread safety matters here and is easy to miss: the background prefetch
    thread (calendar_cache.py) and the tool call on the main path can both be
    inside this object at once, and the underlying httplib2 connection that
    googleapiclient builds is *not* safe to share between threads. One lock
    around every API call is far simpler than a per-thread service, and the
    calls are short enough that contention never shows up.
    """

    def __init__(
        self,
        credentials_path: Path,
        token_path: Path,
        calendars: str | list[str] = "selected",
        timeout_seconds: float = 15.0,
    ) -> None:
        self.credentials_path = Path(credentials_path)
        self.token_path = Path(token_path)
        self.calendars = calendars
        self.timeout_seconds = timeout_seconds
        self._lock = threading.Lock()
        self._service = None
        self._creds = None
        # One httplib2 connection PER THREAD. httplib2 is not thread-safe, and
        # events_in_range fetches every calendar concurrently, so sharing one
        # would be a data race rather than a speedup.
        self._local = threading.local()
        self._timezone: dt.tzinfo | None = None
        self._calendar_ids: list[str] | None = None

    # --- authentication ---------------------------------------------------

    def _build_service(self):
        """Load the stored token and build the API client. Never interactive.

        Imports live inside the function rather than at module top level so
        that importing `tools.py` - which every offline check script does -
        does not require the Google libraries to be installed. Without this,
        adding this feature would have broken six passing test scripts on any
        machine that had not run pip yet.
        """
        import google_auth_httplib2
        import httplib2
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        if not self.token_path.exists():
            raise CalendarUnavailable(
                "Google Calendar is not authorised yet on this machine. Run "
                "'python scripts/google_calendar_auth.py' once to sign in."
            )

        try:
            creds = Credentials.from_authorized_user_file(
                str(self.token_path), SCOPES
            )
        except (ValueError, KeyError) as exc:
            raise CalendarUnavailable(
                f"The saved Google Calendar token could not be read ({exc}). "
                "Delete token.json and run 'python "
                "scripts/google_calendar_auth.py' to sign in again."
            ) from exc

        if not creds.valid:
            # An expired access token is the NORMAL state - they last an hour,
            # and the refresh below is silent and takes a fraction of a second.
            # A missing refresh token is the abnormal one, and is what happens
            # if the OAuth app is left in "Testing": Google expires the refresh
            # token after seven days, so this would start failing weekly.
            if not (creds.expired and creds.refresh_token):
                raise CalendarUnavailable(
                    "The saved Google Calendar sign-in is no longer valid. Run "
                    "'python scripts/google_calendar_auth.py' to sign in again."
                )
            try:
                creds.refresh(Request())
            except RefreshError as exc:
                raise CalendarUnavailable(
                    f"Google refused to refresh the Calendar sign-in ({exc}). "
                    "If the OAuth app is still in Testing, its refresh tokens "
                    "expire after 7 days - publish the app, then run 'python "
                    "scripts/google_calendar_auth.py' again."
                ) from exc
            self.token_path.write_text(creds.to_json(), encoding="utf-8")
            log.info("Google Calendar: refreshed the stored token")

        # An explicit socket timeout, which is the whole reason
        # google-auth-httplib2 is a dependency: build(credentials=...) makes a
        # transport with NO timeout, so a network stall inside the voice loop
        # would hang the answer indefinitely rather than failing in words.
        self._creds = creds
        authorised = self._new_http()
        # static_discovery uses the API description bundled with the library
        # instead of fetching it over the network on first build - that fetch
        # is otherwise a second or more added to the very first lookup.
        return build(
            "calendar", "v3", http=authorised,
            cache_discovery=False, static_discovery=True,
        )

    def _new_http(self):
        """A fresh authorised transport, with an explicit socket timeout.

        The timeout is the whole reason google-auth-httplib2 is a dependency:
        build(credentials=...) makes a transport with NO timeout, so a network
        stall inside the voice loop would hang the answer indefinitely rather
        than failing in words.
        """
        import google_auth_httplib2
        import httplib2

        return google_auth_httplib2.AuthorizedHttp(
            self._creds, http=httplib2.Http(timeout=self.timeout_seconds)
        )

    def _http_for_this_thread(self):
        """This thread's own transport, built once and reused.

        The credentials object is shared - that is fine and wanted, since a
        token refreshed by one thread should be seen by all of them. It is only
        the HTTP connection underneath that cannot be shared.
        """
        http = getattr(self._local, "http", None)
        if http is None:
            http = self._local.http = self._new_http()
        return http

    def _ensure_service(self):
        if self._service is None:
            self._service = self._build_service()
        return self._service

    # --- what to read -----------------------------------------------------

    def timezone(self) -> dt.tzinfo:
        """The calendar's own time zone.

        Bounding a day means knowing where midnight is, and that is a property
        of the calendar, not of this machine - which is why the old prompt
        said "in the calendar's own time zone" rather than trusting the local
        clock. Cached for the process: it effectively never changes, and it is
        wanted on every single lookup.

        The fallback is `datetime.timezone.utc`, not `ZoneInfo("UTC")`, because
        ZoneInfo needs a tz database and **Windows does not ship one** - so on
        this machine the "safe" fallback would itself raise without the tzdata
        package installed. datetime.timezone.utc is built in and always works.
        """
        if self._timezone is None:
            service = self._ensure_service()
            entry = self._execute(service.calendars().get(calendarId="primary"))
            name = entry.get("timeZone") or "UTC"
            try:
                self._timezone = ZoneInfo(name)
            except Exception:
                log.warning(
                    "Google Calendar: could not load time zone %r (is the "
                    "tzdata package installed?) - falling back to UTC", name,
                )
                self._timezone = dt.timezone.utc
        return self._timezone

    def calendar_ids(self) -> list[str]:
        """Which calendars to read - by default every one the user has ticked.

        "selected" mirrors what the user actually sees in the Google Calendar
        UI, so the answer matches the app they would check by hand.
        """
        if isinstance(self.calendars, list):
            return self.calendars
        if self._calendar_ids is None:
            service = self._ensure_service()
            ids: list[str] = []
            page_token = None
            while True:
                response = self._execute(service.calendarList().list(
                    pageToken=page_token, showDeleted=False
                ))
                for item in response.get("items", []):
                    # Google omits "selected" entirely when a calendar is
                    # unticked, so this reads as "ticked, or the primary one".
                    if item.get("selected") or item.get("primary"):
                        ids.append(item["id"])
                page_token = response.get("nextPageToken")
                if not page_token:
                    break
            self._calendar_ids = ids or ["primary"]
            log.info("Google Calendar: reading %d calendar(s)", len(self._calendar_ids))
        return self._calendar_ids

    # --- reading events ---------------------------------------------------

    def events_in_range(self, span: DateRange, max_events: int = 200) -> list[dict]:
        """Every event overlapping `span`, from every selected calendar.

        `span.end` is inclusive, so the API window runs to midnight at the
        START of the following day - the half-open fencepost is converted here,
        once, rather than at each call site.

        Pagination is followed to exhaustion. That is not defensive padding:
        the single worst calendar bug in this project was an unbounded,
        unpaginated query that reported a day as free because its events sat on
        page two (docs/BUGS.md).

        `max_events` is a budget **per calendar**, and the caller trims the
        merged, date-sorted result. Applying it to the running total instead
        looks equivalent and is not: calendars are read one after another, so a
        busy first calendar would exhaust the budget and every event on the
        later ones would silently vanish - the same "confidently reports an
        empty day" failure, just with a different cause.
        """
        tz = self.timezone()
        start = dt.datetime.combine(span.start, dt.time.min, tzinfo=tz)
        end = dt.datetime.combine(
            span.end + dt.timedelta(days=1), dt.time.min, tzinfo=tz
        )

        service = self._ensure_service()
        calendar_ids = self.calendar_ids()

        def one_calendar(calendar_id: str) -> list[dict]:
            """Every page of one calendar, on this worker's own connection."""
            http = self._http_for_this_thread()
            found: list[dict] = []
            page_token = None
            while True:
                response = self._execute(service.events().list(
                    calendarId=calendar_id,
                    timeMin=start.isoformat(),
                    timeMax=end.isoformat(),
                    # Expands recurring events into their actual occurrences;
                    # without it a weekly meeting comes back as one rule and
                    # never appears on the day being asked about.
                    singleEvents=True,
                    orderBy="startTime",
                    maxResults=250,
                    pageToken=page_token,
                ), http=http)
                found.extend(response.get("items", []))
                page_token = response.get("nextPageToken")
                if not page_token or len(found) >= max_events:
                    break
            return found

        # Concurrently, because this is nine independent round trips and doing
        # them in a row is nine times the waiting for no reason. Measured on
        # Tyson's account (9 calendars): ~1.15s sequential, and the whole
        # lookup is bounded by the slowest single calendar once parallel.
        # Errors are NOT swallowed - a calendar that fails to load has to
        # surface, or the answer quietly becomes "nothing scheduled".
        if len(calendar_ids) == 1:
            return one_calendar(calendar_ids[0])

        collected: list[dict] = []
        with ThreadPoolExecutor(max_workers=min(8, len(calendar_ids))) as pool:
            for found in pool.map(one_calendar, calendar_ids):
                collected.extend(found)
        return collected

    def read(self, span: DateRange, max_events: int = 200) -> list["Event"]:
        """`events_in_range`, normalised, sorted and capped, under the lock."""
        with self._lock:
            raw = self.events_in_range(span, max_events)
            tz = self.timezone()
        events = [_normalise(item, tz) for item in raw]
        events = [event for event in events if event is not None]
        # All-day events sort before timed ones on the same date, which is how
        # a person reads a day: the banner across the top, then the schedule.
        events.sort(key=lambda e: (e.start.date(), not e.all_day, e.start))
        # Trim AFTER merging and sorting, never per calendar - so what gets
        # dropped is the furthest-out events, not whichever calendar happened
        # to be read last.
        return events[:max_events]

    def _execute(self, request, http=None):
        """Run one API request, turning a dead grant into a CalendarUnavailable.

        Without this a revoked or expired grant comes back as an HttpError 401
        or 403, which `calendar_events` would treat as a transient failure and
        quietly fall back to the ~19s headless path. The assistant would keep
        answering and nobody would ever learn the fast path was dead - exactly
        the silent degradation this whole design is trying to avoid. A dead
        grant is a setup problem and has to be said out loud.
        """
        from googleapiclient.errors import HttpError

        try:
            return request.execute(http=http) if http else request.execute()
        except HttpError as exc:
            status = exc.resp.status
            # 403 is overloaded: it covers both "you are not allowed" and
            # "you asked too often". Only the first is a setup problem - a rate
            # limit really is transient, and telling the user to re-authorise
            # over one would send them to fix something that isn't broken.
            transient_403 = status == 403 and any(
                reason in str(exc)
                for reason in ("rateLimitExceeded", "userRateLimitExceeded",
                               "quotaExceeded", "backendError")
            )
            if status == 401 or (status == 403 and not transient_403):
                raise CalendarUnavailable(
                    f"Google refused the Calendar request ({status}). The "
                    "sign-in may have been revoked or expired - run 'python "
                    "scripts/google_calendar_auth.py' to sign in again."
                ) from exc
            raise


class Event:
    """One occurrence, flattened to just what the listing needs."""

    __slots__ = ("title", "start", "end", "all_day", "declined")

    def __init__(
        self,
        title: str,
        start: dt.datetime,
        end: dt.datetime,
        all_day: bool,
        declined: bool,
    ) -> None:
        self.title = title
        self.start = start
        self.end = end
        self.all_day = all_day
        self.declined = declined

    def key(self) -> tuple:
        """What makes two entries "the same event", for duplicate detection."""
        return (self.title.strip().lower(), self.start, self.end)


def _normalise(item: dict, tz: dt.tzinfo) -> Event | None:
    """One API event dict -> an Event, or None if it is unusable.

    Returning None rather than raising keeps one malformed entry from taking
    out the whole day's answer.
    """
    start_node, end_node = item.get("start"), item.get("end")
    if not start_node or not end_node:
        return None
    try:
        start, all_day = _parse_boundary(start_node, tz)
        end, _ = _parse_boundary(end_node, tz)
    except ValueError:
        log.warning("Google Calendar: skipping event with unparseable time")
        return None

    # Google reports the user's own RSVP among the attendees, marked "self".
    # A declined event is still shown - marked, never hidden - because quietly
    # dropping it is how a listing ends up disagreeing with the app.
    declined = any(
        attendee.get("self") and attendee.get("responseStatus") == "declined"
        for attendee in item.get("attendees", [])
    )
    return Event(
        title=(item.get("summary") or "(no title)").strip(),
        start=start,
        end=end,
        all_day=all_day,
        declined=declined,
    )


def _parse_boundary(node: dict, tz: dt.tzinfo) -> tuple[dt.datetime, bool]:
    """A Calendar start/end node -> (datetime in `tz`, is_all_day)."""
    if "dateTime" in node:
        return dt.datetime.fromisoformat(node["dateTime"]).astimezone(tz), False
    # All-day events carry a bare date, and their END date is EXCLUSIVE - a
    # one-day event on the 23rd ends on the 24th. Callers must not print it.
    return dt.datetime.fromisoformat(node["date"]).replace(tzinfo=tz), True


# --- turning events into the text the model reads --------------------------
#
# The shape here is not new: it is exactly what the headless prefetch prompt
# used to ask Claude to produce ("HH:MM-HH:MM Title", "All day Title"), which
# is what lets calendar_cache keep storing the same payload it always has. The
# difference is that Python now produces it, so it cannot drift.


def format_day(events: list[Event], day: dt.date) -> list[str]:
    """One day's events as display lines. Empty list means nothing scheduled."""
    lines: list[str] = []
    duplicates = _duplicate_keys(events)
    for event in events:
        if not _touches(event, day):
            continue
        lines.append(_format_event(event, day, flag_duplicate=event.key() in duplicates))
    return lines


def format_range(events: list[Event], span: DateRange) -> str:
    """The whole span as text, ready to hand to the local model.

    A single day keeps the bare, header-less listing the cache already stores.
    A multi-day span gets a date heading per day, including the empty ones -
    an omitted day reads as "I didn't check that day", whereas "No events" is
    an answer.
    """
    if span.start == span.end:
        lines = format_day(events, span.start)
        return "\n".join(lines) if lines else ""

    blocks: list[str] = []
    day = span.start
    while day <= span.end:
        lines = format_day(events, day)
        body = "\n".join(f"  {line}" for line in lines) if lines else "  No events"
        blocks.append(f"{day.strftime('%A')} {day.day} {day.strftime('%B')}\n{body}")
        day += dt.timedelta(days=1)
    return "\n".join(blocks)


def _touches(event: Event, day: dt.date) -> bool:
    """Does this event appear on `day`?

    All-day ends are exclusive, timed ends are inclusive-ish: an event running
    to exactly midnight belongs to the day it started, not the next one.
    """
    last = event.end.date() - dt.timedelta(days=1) if event.all_day else event.end.date()
    if not event.all_day and event.end.time() == dt.time.min:
        last = (event.end - dt.timedelta(seconds=1)).date()
    return event.start.date() <= day <= max(last, event.start.date())


def _format_event(event: Event, day: dt.date, flag_duplicate: bool = False) -> str:
    if event.all_day:
        line = f"All day {event.title}"
    else:
        start = event.start.strftime("%H:%M")
        end = event.end.strftime("%H:%M")
        line = f"{start}-{end} {event.title}"
        # A shift that runs past midnight would otherwise print as "20:00-02:00"
        # and read as a six-hour event that ended in the morning.
        if event.end.date() != event.start.date():
            line += f" (ends {event.end.strftime('%A')})"
        if event.start.date() != day:
            line = f"(continues) {line}"
    if event.declined:
        line += " (you declined)"
    if flag_duplicate:
        line += " (appears twice - possible duplicate)"
    return line


def _duplicate_keys(events: list[Event]) -> set[tuple]:
    """Events sharing a title and exact times - flagged, never merged.

    A live test once created four events where two were asked for, and the
    listing hid it by silently collapsing them. The old fix was an instruction
    to the headless model; this is the same fix in Python, where it holds.
    """
    seen: dict[tuple, int] = {}
    for event in events:
        seen[event.key()] = seen.get(event.key(), 0) + 1
    return {key for key, count in seen.items() if count > 1}


# --- the one shared client -------------------------------------------------
#
# Same singleton pattern as calendar_cache, and for the same reason: tools take
# only (query, cfg), so there is nowhere to thread a client through. Built
# lazily on first use so that importing this module costs nothing.

_CLIENT: GoogleCalendar | None = None
_CLIENT_LOCK = threading.Lock()


def settings_for(cfg: dict) -> dict:
    return cfg["tools"]["calendar_events"].get("google_api", {})


def enabled(cfg: dict) -> bool:
    return bool(settings_for(cfg).get("enabled", False))


def client(cfg: dict) -> GoogleCalendar:
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            settings = settings_for(cfg)
            root = Path(__file__).resolve().parents[2]
            _CLIENT = GoogleCalendar(
                credentials_path=root / settings.get("credentials_path", "credentials.json"),
                token_path=root / settings.get("token_path", "token.json"),
                calendars=settings.get("calendars", "selected"),
                timeout_seconds=float(settings.get("timeout_seconds", 15)),
            )
        return _CLIENT


def reset() -> None:
    """Drop the cached client - used by tests, and after re-authorising."""
    global _CLIENT
    with _CLIENT_LOCK:
        _CLIENT = None
