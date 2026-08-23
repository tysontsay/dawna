"""Turn a spoken calendar question into an explicit date range, in Python.

Every date phrase in this project used to be resolved by a *model* - the
headless Claude session was handed "what's on my calendar next Sunday?" and
left to work out which Sunday that was. That is the root of two logged bug
classes (docs/BUGS.md): the paginated empty day, where an unbounded query was
scanned instead of a bounded one, and the stale follow-up, where a second
question was answered from the first question's text without anyone noticing
the date had moved.

Resolving the date here instead kills both structurally rather than by
wording. A date range is a value that can be asserted against in a test with
no network, no clock, and no model - which is the whole point, and why this
module imports nothing else from this project.

**Two conventions are picked here on purpose, because English does not settle
them.** Both are stated in the answer the user actually sees, so a wrong guess
is visible immediately instead of silently returning the wrong day:

- A **week runs Monday to Sunday** (ISO). "next week" is that whole block.
- **"next Friday" means the Friday of next week**, while a bare "Friday" or
  "this Friday" means the next Friday to come (today included, if today is a
  Friday). These genuinely differ by seven days and speakers disagree about
  which they mean, so the resolved date is always disclosed.

Anything this module is not confident about returns None, which the caller
reads as "use the default upcoming horizon" - never as "empty". Same instinct
as calendar_cache.day_for_query: a miss is cheap, a confident wrong day is the
real bug.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

# dateutil's weekday tokens (MO, TU, ...) let us say "the Sunday on or after
# this date" as arithmetic instead of hand-rolled modulo, which is where
# off-by-one-week mistakes usually live.
from dateutil.relativedelta import FR, MO, SA, SU, TH, TU, WE, relativedelta

_WEEKDAY_TOKENS = {
    "monday": MO, "tuesday": TU, "wednesday": WE, "thursday": TH,
    "friday": FR, "saturday": SA, "sunday": SU,
}

# Full names only. Abbreviations are deliberately absent: "sat", "sun", "wed"
# and "mon" are all ordinary English words, and a false match here sends back a
# confidently wrong day, whereas a miss just falls through to the default
# horizon and still shows the user their week.
_WEEKDAY_RE = "|".join(_WEEKDAY_TOKENS)

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12,
    "dec": 12,
}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))

# "may" is a month AND a modal verb ("may I..."). Requiring a day number beside
# every month name is what disambiguates it, and it costs nothing: a bare month
# with no day is a whole-month question, which is out of scope here anyway.
_ORDINAL = r"(?:st|nd|rd|th)?"


@dataclass(frozen=True)
class DateRange:
    """An inclusive span of calendar dates, plus how to say it out loud.

    `end` is INCLUSIVE - "today" is start == end. The caller converts this to
    the half-open [timeMin, timeMax) the Calendar API wants, in one place, so
    the fencepost is decided once rather than at every call site.
    """

    start: dt.date
    end: dt.date
    label: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def spoken_dates(self) -> str:
        """The range as literal dates, for disclosure in the answer."""
        if self.start == self.end:
            return _pretty(self.start, with_year=True)
        return f"{_pretty(self.start)} to {_pretty(self.end, with_year=True)}"


def _pretty(date: dt.date, with_year: bool = False) -> str:
    """A date as "Sunday 3 August".

    Built by hand rather than with a strftime format because the no-leading-
    zero day directive is platform-specific (%-d on Linux, %#d on Windows).
    """
    stem = f"{date.strftime('%A')} {date.day} {date.strftime('%B')}"
    return f"{stem} {date.year}" if with_year else stem


def resolve(query: str, today: dt.date | None = None) -> DateRange | None:
    """The date range this question is about, or None if it names no date.

    `today` is injected rather than read from the clock so the whole resolver
    is testable at any date - including the ones that actually break things,
    like a question asked on a Sunday about "this week".
    """
    if today is None:
        today = dt.date.today()
    text = query.lower()

    # Order matters: the most specific, least ambiguous phrasings are tried
    # first, so "the day after tomorrow" is never eaten by the "tomorrow" rule
    # and "next week" is never eaten by the bare-weekday rule.
    for rule in (
        _rule_explicit_month_day,
        _rule_numeric_date,
        _rule_day_after_tomorrow,
        _rule_relative_day_words,
        _rule_in_n_days,
        _rule_next_n_days,
        _rule_weekend,
        _rule_week,
        _rule_weekday,
        _rule_day_of_month,
    ):
        found = rule(text, today)
        if found is not None:
            return found
    return None


# --- individual rules ------------------------------------------------------
#
# Each takes the lowercased query and today's date, and returns a DateRange or
# None. Kept as separate named functions rather than one long if/elif chain so
# each can be read - and reasoned about - on its own.


def _rule_explicit_month_day(text: str, today: dt.date) -> DateRange | None:
    """A named month with a day number: "August 25", "25 August", "Aug 3rd"."""
    patterns = (
        rf"\b({_MONTH_RE})\s+(\d{{1,2}}){_ORDINAL}\b(?:,?\s*(\d{{4}}))?",
        rf"\b(\d{{1,2}}){_ORDINAL}\s+(?:of\s+)?({_MONTH_RE})\b(?:,?\s*(\d{{4}}))?",
    )
    for index, pattern in enumerate(patterns):
        match = re.search(pattern, text)
        if not match:
            continue
        if index == 0:
            month_word, day_text, year_text = match.groups()
        else:
            day_text, month_word, year_text = match.groups()
        return _from_parts(_MONTHS[month_word], int(day_text), year_text, today)
    return None


def _rule_numeric_date(text: str, today: dt.date) -> DateRange | None:
    """A written date like "8/25" or "8-25", read US-style month-first."""
    match = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", text)
    if not match:
        return None
    return _from_parts(int(match.group(1)), int(match.group(2)), match.group(3), today)


def _from_parts(
    month: int, day: int, year_text: str | None, today: dt.date
) -> DateRange | None:
    """Shared tail of the two explicit-date rules.

    A bare "August 25" with no year means the NEXT one. Rolling forward rather
    than assuming this year is what keeps "what's on January 3rd", asked in
    December, from answering about a date eleven months past.
    """
    if year_text:
        year = int(year_text)
        if year < 100:
            year += 2000
        date = _safe_date(year, month, day)
    else:
        date = _safe_date(today.year, month, day)
        if date is not None and date < today:
            date = _safe_date(today.year + 1, month, day)
    if date is None:
        return None
    return DateRange(date, date, _pretty(date))


def _rule_day_after_tomorrow(text: str, today: dt.date) -> DateRange | None:
    if re.search(r"\bday after tomorrow\b", text):
        date = today + dt.timedelta(days=2)
        return DateRange(date, date, "the day after tomorrow")
    return None


def _rule_relative_day_words(text: str, today: dt.date) -> DateRange | None:
    """today / tonight / tomorrow / yesterday.

    The "today" phrasings mirror calendar_cache._DAY_PATTERNS on purpose - the
    two must agree about what counts as a question about today, or the cache
    and the live path would resolve the same sentence to different days.
    """
    if re.search(r"\btomorrow\b|\btmrw\b", text):
        date = today + dt.timedelta(days=1)
        return DateRange(date, date, "tomorrow")
    if re.search(
        r"\btoday\b|\btonight\b|\bthis (?:morning|afternoon|evening)\b"
        r"|\brest of (?:the |my )?day\b",
        text,
    ):
        return DateRange(today, today, "today")
    if re.search(r"\byesterday\b", text):
        date = today - dt.timedelta(days=1)
        return DateRange(date, date, "yesterday")
    return None


def _rule_in_n_days(text: str, today: dt.date) -> DateRange | None:
    """A single day some distance out: "in 3 days"."""
    match = re.search(r"\bin (\d{1,3}) days?\b", text)
    if not match:
        return None
    offset = int(match.group(1))
    if offset > 365:
        return None
    date = today + dt.timedelta(days=offset)
    return DateRange(date, date, f"in {offset} day{'s' if offset != 1 else ''}")


def _rule_next_n_days(text: str, today: dt.date) -> DateRange | None:
    """A span starting today: "the next 3 days", "next 2 weeks"."""
    match = re.search(r"\bnext (\d{1,2}) (days?|weeks?)\b", text)
    if not match:
        return None
    count, unit = int(match.group(1)), match.group(2)
    days = count * (7 if unit.startswith("week") else 1)
    if not 1 <= days <= 365:
        return None
    return DateRange(
        today, today + dt.timedelta(days=days - 1), f"the next {count} {unit}"
    )


def _rule_weekend(text: str, today: dt.date) -> DateRange | None:
    """The Saturday/Sunday now coming, or the one after it for "next"."""
    if not re.search(r"\bweekend\b", text):
        return None
    if today.weekday() == 6:
        # On a Sunday the weekend is already half over - "this weekend" still
        # means the one we are standing in, not the one six days away.
        saturday = today - dt.timedelta(days=1)
    else:
        # today itself if today IS a Saturday.
        saturday = today + relativedelta(weekday=SA(+1))
    if re.search(r"\bnext weekend\b", text):
        saturday += dt.timedelta(days=7)
        label = "next weekend"
    else:
        label = "this weekend"
    return DateRange(saturday, saturday + dt.timedelta(days=1), label)


def _rule_week(text: str, today: dt.date) -> DateRange | None:
    """"this week" (today through Sunday), "next week", or "last week".

    "this week" runs from TODAY, not from Monday: asked on a Thursday, nobody
    means "tell me about Monday". "next week" and "last week" are whole
    Monday-to-Sunday blocks, because those are entirely in the future or
    entirely in the past.

    Sunday is the exception, and it matters. By the Monday-to-Sunday rule the
    week ends today, so "what's on this week" asked on a Sunday would return a
    single day - and most likely report an empty one. But a person asking on a
    Sunday almost always means the week about to start. So Sunday's "this
    week" runs through NEXT Sunday, erring toward showing too much rather than
    toward the failure this project keeps hitting: confidently reporting that
    nothing is scheduled.
    """
    if not re.search(r"\bweek\b", text):
        return None
    monday = today - dt.timedelta(days=today.weekday())
    sunday = monday + dt.timedelta(days=6)
    if re.search(r"\bnext week\b", text):
        return DateRange(
            monday + dt.timedelta(days=7), sunday + dt.timedelta(days=7), "next week"
        )
    if re.search(r"\blast week\b|\bprevious week\b", text):
        return DateRange(
            monday - dt.timedelta(days=7), sunday - dt.timedelta(days=7), "last week"
        )
    if re.search(r"\bthis week\b|\brest of (?:the |my )?week\b", text):
        end = sunday + dt.timedelta(days=7) if today.weekday() == 6 else sunday
        return DateRange(today, end, "this week")
    return None


def _rule_weekday(text: str, today: dt.date) -> DateRange | None:
    """A named weekday, with or without this/next/last.

    See the module docstring for why "next Friday" and "this Friday" are seven
    days apart here, and why the resolved date is always disclosed.
    """
    match = re.search(rf"\b(?:(next|this|last|on)\s+)?({_WEEKDAY_RE})\b", text)
    if not match:
        return None
    modifier, name = match.group(1), match.group(2)
    token = _WEEKDAY_TOKENS[name]

    if modifier == "last":
        # The most recent one that has already happened - never today.
        date = (today - dt.timedelta(days=1)) + relativedelta(weekday=token(-1))
        label = f"last {name.capitalize()}"
    elif modifier == "next":
        # The one in NEXT week's Monday-to-Sunday block.
        next_monday = today + dt.timedelta(days=7 - today.weekday())
        date = next_monday + relativedelta(weekday=token(+1))
        label = f"next {name.capitalize()}"
    else:
        # Bare or "this": the next one to come, today included.
        date = today + relativedelta(weekday=token(+1))
        label = name.capitalize()
    return DateRange(date, date, label)


def _rule_day_of_month(text: str, today: dt.date) -> DateRange | None:
    """A day number with no month named: "the 25th" - the next 25th to come."""
    match = re.search(r"\bthe (\d{1,2})(?:st|nd|rd|th)\b", text)
    if not match:
        return None
    day = int(match.group(1))
    if not 1 <= day <= 31:
        return None
    date = _safe_date(today.year, today.month, day)
    if date is None or date < today:
        following = today + relativedelta(months=1)
        date = _safe_date(following.year, following.month, day)
    if date is None:
        return None
    return DateRange(date, date, _pretty(date))


def _safe_date(year: int, month: int, day: int) -> dt.date | None:
    """A date, or None if that combination does not exist (February 30th).

    A misheard number should degrade to "I could not work out that date" - and
    so to the default horizon - never to a ValueError escaping the tool loop.
    """
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None
