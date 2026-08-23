# Bug log

Every bug found and fixed on this project, in one place, so `CLAUDE.md` and the
roadmap can stay short status summaries instead of carrying the full story each
time. `docs/CODEBASE.md` still explains bugs inline where they're the *reason*
a piece of code looks the way it does — this file is the narrative version:
what broke, why, how it was found, how it was fixed, and whether the fix has
actually been verified live.

Newest first.

---

## `web_search` was booting eight MCP servers it never used (2026-08-23)

`web_search` measured 24.8s median. Some of that is genuinely fetching and
reading web pages. A chunk of it was not.

### What was wrong

`_run_headless_claude` launched `claude -p` with no flags beyond `--allowedTools`
and `--model`. The CLI therefore did everything it does for an interactive
session, including **connecting to all eight remote MCP servers configured on
this machine** - Gmail, Calendar, Drive, Notion, Higgsfield, plus three
unauthenticated ones that presumably fail and retry. `web_search` needs none of
them; it only uses the built-in WebSearch and WebFetch.

Measured in isolation with a near-zero-token prompt, so the number is startup
and nothing else:

| | median |
|---|---|
| baseline | 4.48s |
| `--strict-mcp-config` | 2.53s |

### The sweep

Five variants, three trials each, on a live weather query - deliberately the
query class with a logged bug (the stale 83F reported at 5am), because it forces
a real WebFetch rather than a cached snippet.

| variant | range | median | source it trusted |
|---|---|---|---|
| A baseline (sonnet) | 11.52-**84.29s** | 12.89s | NWS Central Park, 77F |
| **B + no-MCP/no-persist** | 9.20-14.73s | **11.37s** | NWS Central Park, 77F |
| C B + `--effort low` | 8.60-11.82s | 8.82s | wttr.in, **82F** |
| D haiku + flags | 21.95-28.71s | 25.59s | wttr.in, 82F, **1/3 refused** |
| E B + trimmed system prompt | 9.61-15.18s | 11.90s | NWS Central Park, 77F |

**B shipped.** 12.89s -> 11.37s, and a real call through the tool afterwards
came back in 9.99s with the correct NWS answer.

### The one worth not repeating: `--effort low` looked best and was wrong

C was the fastest variant by 2.5s, and it would have been an easy thing to ship
off the latency column alone. It changed **which source the answer came from**.
Every other variant fetched the NWS Central Park station and reported 77F; C
settled for wttr.in and reported 82F - a 5F disagreement, from a scraped
aggregator, with no station named.

That is precisely the failure `_FRESHNESS_INSTRUCTION` was written to prevent.
Lower effort appears to mean "take the first fetch that answers" rather than
"verify against something authoritative", which undoes the fix rather than
speeding it up. 2.5s is not worth reopening a logged bug.

This is the standing rule doing its job: **check what happened, not just how
long it took.** A latency table alone would have picked the wrong winner.

haiku was rejected twice over - *slower* than sonnet at 25.59s, and it refused
outright on 1 of 3 trials ("I'm unable to retrieve the current weather"), the
same refusal shape it showed on Notion in the 2026-08-20 pass. More evidence
that `model` is a correctness dial and not a smaller-is-faster one.

E was no better than B and adds a hand-written system prompt to maintain, so it
was dropped.

### Also worth knowing

- The 84.29s baseline trial is the known tail that forced the 120s timeout. It
  did not recur in the nine flagged trials, but three trials per variant is
  nowhere near enough to claim it is gone. Treat the timeout as still needed.
- **`--bare` is not an option here.** It skips more startup still, but forces
  `ANTHROPIC_API_KEY` auth - OAuth and keychain are never read - which would
  break the subscription sign-in this project relies on.
- `cli_flags` is per-tool in config for a reason: `gmail_search` and
  `notion_search` still pay the same ~2s MCP startup, but they cannot simply be
  given `--strict-mcp-config`, because their own MCP server is the only tool
  they have. The fix for them is `--strict-mcp-config --mcp-config <just their
  server>`, which is **not done** - it needs each server's config JSON and would
  break a working tool if it were wrong.

---

## Calendar reads left the machine and took 19s to do one HTTP request (2026-08-23)

Not a bug report so much as the retirement of two bug *classes*. Worth logging
here because the fix is structural, and because one genuine defect was found
while doing it.

### What was wrong

`calendar_events` shelled out to a headless Claude subprocess. Measured ~19s per
lookup, of which **~90% was the agent rather than the calendar** — the actual
work is one bounded HTTP request. It also burned session quota per lookup and
sent the question off this machine, which is the opposite of what this project
is for.

> **Correction on cost units (2026-08-23).** Earlier entries in this file, and
> the config comments, priced headless-Claude calls in dollars. That was derived
> from API token pricing and is **wrong for this machine**: the Claude Code CLI
> here runs on Tyson's subscription with per-token billing disabled, so a call
> costs no money - it consumes **session quota**, the same pool his own
> interactive Claude Code sessions draw from. Every conclusion drawn from those
> numbers survives, and the reason gets stronger: quota running out is a hard
> stop mid-task, not a line on a bill. The `total_cost_usd` field quoted further
> down is what the CLI itself reported; it is a useful *relative* signal of how
> much work a call did, not an amount anyone was charged.

Underneath that sat the real problem: **a model was deciding what dates the
question meant.** Two logged bugs came directly from that:

- *"`calendar_events` reported a busy day as empty" (Phase 4)* — an unbounded,
  paginated query where the asked-about day fell on page two.
- *"The second calendar question answered from memory" (2026-08-19)* — a
  follow-up answered from the previous turn's text after the date had moved.

Both were "fixed" with prose: `_CALENDAR_LOOKUP_INSTRUCTION` *asks* the model to
bound its query and follow `nextPageToken`. That is pressure, not a guarantee —
and the standing rule in CLAUDE.md is that only Python binds.

### The fix

`src/assistant/google_calendar.py` reads the Calendar REST API directly, and
`src/assistant/calendar_dates.py` resolves the date **in Python** before any
request is made. Full design in docs/CODEBASE.md; the parts that matter here:

- The window is `timeMin`/`timeMax` from a resolved `DateRange`, `nextPageToken`
  followed to exhaustion, `singleEvents=True`. The page-two bug can no longer be
  expressed.
- Duplicate detection is `_duplicate_keys()` — flagged, never merged — replacing
  the paragraph that used to ask Claude to mention duplicates.
- Scope is `calendar.readonly`, so **Google refuses a write with this token**.
  The write tools stay on the headless path rather than widen it.
- The OAuth browser flow is a separate hand-run script. Inside the voice loop it
  would be indistinguishable from a hang.

The whole point: `scripts/check_calendar_dates.py` now pins ~60 date phrases to
literal dates at a fixed "today", offline, in about a second. **Previously the
only way to check what "next Sunday" resolved to was to ask a model and look.**

### The defect found while building it: Windows ships no time zone database

`zoneinfo.ZoneInfo("America/Los_Angeles")` raises `ZoneInfoNotFoundError` on
Windows unless the `tzdata` package is installed — Windows has no system IANA
database. Bounding a day means knowing where midnight is *in the calendar's own
time zone*, so this is load-bearing, not incidental.

Two things made it nastier than it looks. It fails at the *first real lookup*,
not at import, so it would have surfaced as a broken calendar rather than a
missing dependency. And **the obvious fallback is itself the bug**: the original
code fell back to `ZoneInfo("UTC")`, which raises for exactly the same reason.
The fallback is now `datetime.timezone.utc`, which is built in and cannot fail.
`tzdata` is in `requirements.txt` with the reason attached. On Linux or macOS
this would have passed silently and shipped.

### Also worth not re-deriving

- `build(credentials=...)` creates a transport with **no timeout at all** —
  the same shape as the `ollama.Client(timeout=None)` hang logged on 2026-08-18.
  A socket timeout needs `google_auth_httplib2.AuthorizedHttp` with an explicit
  `httplib2.Http(timeout=...)`, which is why that package is a dependency.
- `static_discovery=True` avoids fetching the API description over the network
  on first build.
- Reading only `primary` would silently miss events on other calendars —
  a ready-made rerun of "confidently reports an empty day". `calendars:
  "selected"` reads everything ticked in the Google Calendar UI.
- Google expires refresh tokens after **7 days** while an OAuth app is in
  "Testing". Publishing the app is what stops Dawna quietly dying weekly; the
  `RefreshError` message says so, because otherwise that failure is baffling.
- The prefetch cache needed **no change at all** — `fetch_day` was injected for
  exactly this. `refresh_seconds` dropped 1800 → 300 now that a refresh is free.

### Status

**Offline: verified.** All 8 check scripts pass, including two new guards — that
the query is bounded and fully paginated (fake service), and that with
`google_api` enabled a calendar lookup shells out to **no subprocess at all**.

**Live: VERIFIED 2026-08-23**, against Tyson's real Google account.

- OAuth completed; `token.json` holds `calendar.readonly` **only**, with a
  refresh token. Confirmed gitignored and invisible to `git status`.
- **~19s -> 0.13s median** (5 trials, 5/5 correct). The first call after startup
  costs 1.24s because it builds the client and reads the time zone and calendar
  list; every call after reuses both. Full table in docs/BENCHMARKS.md.
- The empty day was **checked, not trusted**. "Nothing scheduled tomorrow" is
  correct: 17 events sit in the surrounding month and both neighbouring days
  have entries, so 24 August is genuinely free. Given this project's history of
  false empty days, an empty answer gets audited against a wide window before
  it is believed.

### Latency: nine calendars, read one after another

The first live measurement was **1.15s**, not the "well under 1s" that had been
claimed. The cause was not the API - it was that the account had **9 selected
calendars** and `events_in_range` walked them sequentially, so the lookup cost
nine round trips end to end.

Fixed by fetching every calendar concurrently (`ThreadPoolExecutor`), which
needed one real change: **httplib2 is not thread-safe**, so each worker gets its
own `AuthorizedHttp` from a `threading.local`. The credentials object is still
shared, deliberately - a token refreshed by one thread should be visible to all
of them; it is only the connection underneath that cannot be shared.

That took 1.15s -> 0.88s. The rest of the win came from Tyson unticking the six
Google Classroom calendars (zero events across a 104-day window) in the Google
Calendar UI, leaving one: **0.13s**. Nothing was lost by excluding them - the
"Family" and "Canvas" calendars were audited individually and are both empty
over the same window, and all 24 events in range live on the primary calendar.

Worth noting for later: `calendars: "selected"` needed no config change to
follow that. Unticking a calendar in Google's own UI is now how you change what
Dawna reads, which is the behaviour that was wanted.

**Still unproven:** a silent token refresh after the first hour, and a real
spoken round trip through the hotkey/UI path (Ollama was not running).

---

## Vault retrieval scored 11/29 once the profile note got real (2026-08-20)

**Symptom.** Tyson supplied a realistic ~5KB profile note - identity, work,
technical, projects, people, routines, hobbies - to replace the 575-byte
placeholder. Retrieval collapsed: **11 of 29 test queries correct**. Fourteen
of fifteen questions *about him* failed to retrieve his own profile.

**The measurement that identified the cause.** Scores grouped by what should
have happened:

| class | min | median | max |
|---|---|---|---|
| PROFILE (should find tyson.md) | 0.367 | **0.404** | 0.480 |
| NONE (should find nothing) | 0.305 | **0.425** | 0.540 |

**The classes are inverted** - queries that should match scored *lower* than
queries that should not. No value of `min_similarity` can separate that, so
this was never a tuning problem.

### Cause 1: one vector per FILE, when a file holds many topics

An embedding is a single point representing the average meaning of its input.
A note spanning chess, Next.js, Comme des Garcons and GPUs lands at the
centroid of all of them, which is near none of them.

The clean proof: **"who is Vivian" scored 0.389 against a note containing the
sentence "Vivian - Tyson's stepmom and the clinic manager."** The answer was
in the text and it still fell below threshold. Split the *identical* text into
`##` sections - same embedding model, same query, same words - and it scores
**0.520** against the People section. The model understood it all along; it
was being asked to represent too much at once.

Chunking fixed the ranking across the board, and the right section is picked
every time:

| query | before | after | section found |
|---|---|---|---|
| who is Vivian | 0.389 | **0.520** | People |
| am I good at chess | 0.356 | **0.530** | Hobbies |
| what GPU do I use | 0.451 | **0.550** | Technical |
| when do I wake up | 0.339 | **0.506** | Routines |

PROFILE median went 0.404 -> 0.494. It also shrank the injection from ~5000
characters to a few hundred per turn.

### Cause 2: similarity was being asked a question it does not answer

Chunking alone was **not** enough - still a -0.065 overlap. The remaining
failures show why, and they are structural:

- **"who am I" -> 0.439.** Vague by nature, so it genuinely resembles no
  specific passage. Correct measurement, wrong conclusion: memory is exactly
  what should answer it.
- **"what did I edit in Notion recently?" -> 0.504** against the Projects
  section, which really does discuss Notion. Correct measurement, wrong
  conclusion: `notion_search` should answer it, not a note from weeks ago.

The false positive outscored the true positive and **both scores were right**.
Similarity measures how alike two pieces of wording are; relevance is whether
the text should be used to answer. Those are different questions, and using
the first to decide the second fails in both directions at once.

**Fix: route before ranking** (`vault.route()`), the same shape as
`calendar_cache.day_for_query()` - cheap deterministic matching that refuses
rather than guesses. Recognised self-questions ("who am I", "what do you know
about me") are served the profile note directly; capability questions ("what
can you do") are served the generated capabilities note; a question naming a
tool domain (calendar, email, Notion, files, apps, weather) skips memory
entirely. Similarity then ranks only what is left, which is specific factual
lookups - the thing it is demonstrably good at.

`dawna/capabilities.md` is also **excluded from the similarity pool entirely**.
It lists every tool by name, so it drifts toward every tool query and was the
single worst false positive measured (0.540). It answers an intent, not a
topic, so it is served by intent and never competes on score.

### Also tested and rejected: nomic-embed-text task prefixes

`_embed()` passes raw text with no `search_document:` / `search_query:`
prefix, and uses the same call for both sides - which nomic-embed-text's
training says is wrong. It looked like a free win. It is not:

| configuration | HIT min | HIT median | MISS max | gap |
|---|---|---|---|---|
| one-note / no-prefix | 0.367 | 0.408 | 0.540 | -0.173 |
| one-note / prefixed | 0.400 | 0.502 | 0.631 | -0.231 |
| **chunked / no-prefix** | **0.439** | **0.496** | **0.540** | **-0.101** |
| chunked / prefixed | 0.499 | 0.595 | 0.647 | -0.149 |

The prefixes lift every score *including the false positives*, so separation
gets worse. Higher numbers, same ordering. Left out deliberately - noted here
so it does not get "discovered" and re-attempted later.

### Status

Routing and chunking are implemented and covered offline by
`scripts/check_vault_routing.py` (44 cases, no Ollama needed).
`scripts/measure_vault_retrieval.py` re-measures the threshold against the
real vault and **has not been run yet** - Ollama was down on this machine when
the work landed, so `min_similarity` is still the old 0.44 and has NOT been
re-tuned against the new chunked distribution. Run that script once Ollama is
back and set the threshold from what it reports.

---

## The connector tools were slow because every lookup ran Opus 5 (2026-08-20)

**Symptom, reported by Tyson:** *"the calendar and notion searching is really
really slow. same for web search."*

**How it was measured.** Every connector tool shells out to `claude -p`, so the
CLI's own `--output-format json` reports what the wall clock can't: how many
tool-calling turns it took, which model answered, and the token/cost split.
Adding that flag changes how the answer is printed, not the work done, so the
timings stay honest. Three trials per config, because one fast run proves
nothing here (the standing lesson from `open_app`).

**Root cause: nothing ever set `--model`, so the CLI used the account default -
Opus 5 - for every lookup.** A trivial `claude -p "Reply with exactly: OK"`
came back with `total_cost_usd: 0.27` and a 27,021-token prompt built from
scratch. Opus was answering "what's on my calendar tomorrow" in 6 turns.

The second cause was specific to Notion: **nothing scoped the lookup**, so a
plain "what did I edit recently" became search → open a page → open another,
**13 turns**, against 6 for a calendar lookup.

**Fix.** A per-tool `model` key in `config/default_config.json`, read by
`_run_headless_claude` (which now takes the whole settings dict instead of five
positional args, so the next knob costs one line, not six call sites), plus
`_NOTION_LOOKUP_INSTRUCTION` in `tools.py` - same shape as
`_CALENDAR_LOOKUP_INSTRUCTION`: it says how to *look something up*, never how to
word an answer.

**Measured, sequentially, through the real tool functions** (the first pass ran
4 subprocesses concurrently and distorted the numbers in *both* directions -
it inflated calendar and under-sold Notion, so the sequential re-run is the one
quoted here). Calendar was run as an alternating A/B, new/old/new/old, so a slow
patch of network couldn't land on one arm:

| tool | before | after | turns | correct |
|---|---|---|---|---|
| `calendar_events` | 34.0s (28.6-34.3) | **19.4s** (17.0-26.4) | 6 → 3 | 3/3 both arms |
| `notion_search` | 69.7s | **18.3s** (17.5-18.7) | 13 → 3 | 3/3 |

Notion also got dramatically more *predictable*: a 62-76s spread collapsed to
17.5-18.7s.

### The part worth remembering: faster was also wrong

Haiku was tried on Notion first and **rejected**. It was the fastest option
measured (33.7s median) and it answered *"I don't have access to your Notion
workspace"* in **2 of 3 trials** - a refusal, not an error, so it would have
surfaced in the overlay as a confident wrong answer. The identical model was
correct 3/3 on the calendar lookup.

So `model` is per-tool on purpose and is **not** a "smaller is better" dial.
This is the same class as the `open_app` and `drive_search` misrouting bugs:
the cheap-looking option fails by *declining to use the tool*, which no latency
number will ever show you. Measure correctness over several trials before
changing a model here.

### Follow-up the same day: four tools were STILL on Opus

Tyson's response to the first pass was *"i don't want to ever use opus, so can
we please fix that"* - and he was right that it wasn't fixed. The first pass set
`model` on the two tools it benchmarked (`calendar_events`, `notion_search`) and
left `web_search`, `gmail_search`, `create_calendar_event` and
`delete_calendar_event` with no `model` key at all, which means the CLI kept
falling through to the account default. **Opus was never being chosen; it was
being reached by omission** - the worst kind of default, because nothing in the
config file looks wrong when a key simply isn't there.

Fixed in two layers:

1. **`--model` is now always passed**, defaulting to
   `tools.DEFAULT_HEADLESS_MODEL` (`"sonnet"`). The guarantee is in Python, not
   config, for the same reason as `open_app`'s allowlist - config keys are easy
   to forget, and a forgotten one silently meant Opus. A new headless tool is
   safe by construction now, even if whoever adds it never touches the config.
2. **Explicit `model` on all six tools anyway**, so the assignment is greppable
   rather than implied.

`scripts/check_headless_models.py` guards it: it stubs `subprocess.run` and
asserts against the **command line each tool actually builds**, so it catches a
missing flag rather than a missing config key. It also deletes every `model` key
from a copy of the config and checks the fallback still lands somewhere safe.
Offline, ~1s.

Why sonnet and not haiku as the floor: haiku is measurably faster and is used
where it has been *measured* correct (`calendar_events`), but it refused the
Notion lookup 2 of 3 times. A default is precisely the case where nothing has
been measured yet, so it gets the model that was correct everywhere it was tried.

`web_search` moved onto sonnet as part of this, which required raising its
timeout **90s → 120s**: the measured 94.2s trial that ruled sonnet out an hour
earlier would otherwise be a hard failure rather than a slow answer. With Opus
off the table, raising the timeout is the honest way to absorb that tail.

**Verified live afterwards, 3 sequential trials each through the real tool
functions**, both moved from the Opus account default to sonnet:

| tool | before | after | correct |
|---|---|---|---|
| `gmail_search` | 31.0s | **22.6s** (21.1-26.2) | 3/3 |
| `web_search` | 32.7s | **24.8s** (23.3-31.9) | 3/3 |

The 94.2s tail did not recur - it stands at 1 occurrence in 6 sonnet trials, so
it is real but uncommon, and 120s now covers it. `gmail_search` had never run
on anything but Opus before this, so those are its first non-default numbers.

Final state - every headless tool, all measured, none on Opus:

| tool | model | median | was |
|---|---|---|---|
| `notion_search` | sonnet | 18.3s | 69.7s |
| `calendar_events` | haiku | 19.4s | 34.0s |
| `gmail_search` | sonnet | 22.6s | 31.0s |
| `web_search` | sonnet | 24.8s | 32.7s |
| `create_calendar_event` | sonnet | not timed | write tool, gated |
| `delete_calendar_event` | sonnet | not timed | write tool, gated |

**The two write tools are set to sonnet but have NOT been exercised live at that
model** - doing so means creating and deleting real calendar events, so it needs
a disposable test event and Tyson's go-ahead rather than being slipped into a
latency pass. `delete_calendar_event` was already carrying that caveat from
Phase 4.

Note this only governs *this project*. The account default is still Opus, which
is what an interactive `claude` session or any other tool on this machine will
use - changing that is a Claude Code setting, not something this repo controls.

### `web_search` was measured and deliberately left alone

Sonnet looked like a mild win on the median (27.9s vs 32.7s) but one of its
three trials took **94.2s** - which is past `web_search`'s own 90s timeout, so
in the real app that call would have hard-failed with *"Web search timed out."*
Opus's three trials were 24-38s. Two good runs and one production failure is
not evidence for a change, so the account default stayed.

**Superseded within the hour** by the follow-up above: with Opus ruled out
entirely, "keep the account default" stopped being an option, so `web_search`
moved to sonnet and its timeout went to 120s to cover that tail. The reasoning
is kept here because the tail is real and still the thing to watch - if web
searches start timing out in real use, raise the timeout again rather than
assuming the model is at fault.

### Also measured, so it doesn't get re-derived

- **The local half of the pipeline is not the problem.** `vault.retrieve()`
  0.12s, `build_tool_schemas()` ~0s, a full no-tool `llm.run()` 0.84s. The
  connector subprocess is >90% of any connector answer.
- **~2-4s of every connector call is fixed CLI startup** (Node boot + connecting
  8 MCP servers) before any model work begins. Not worth attacking yet.
- **The first connector call after an idle gap costs roughly double** (40.9s vs
  a ~19s steady state) - the CLI rebuilds its prompt cache per process. This is
  the same shape as the Ollama `keep_alive` finding, but there is no equivalent
  lever on a per-call subprocess.
- **The orphaned `qwen2.5:7b-instruct` `llama-server.exe` is gone.** GPU 0 now
  sits at 8488/12288 MiB with both models resident. The "still open" item in
  CLAUDE.md's runtime-optimization note is resolved.

---

## Three bugs from Tyson's live test run: stale calendar answers, and app names that had to be spelled exactly right (2026-08-19)

### 1. The second calendar question answered from memory instead of asking

**Symptom, reported live:** *"I first asked what's on my calendar for tomorrow,
and it told me exactly what was on my calendar. Right after that I asked what's
on my calendar for Sunday and it told me it didn't see any events."*

**Investigation.** Two documented bugs produce this same symptom and need
opposite fixes, so the diagnostic that mattered was whether `calendar_events`
*fired at all* on the second question - pagination (Phase 4) means the tool ran
and came back empty; memory suppression (Phase 5) means it never ran. Scripted
the exact two-turn sequence with `ConversationMemory` wired as `main.py` wires
it. First run passed, which is why this needed repeating - **2 of 3
reproductions called NO tool on the second question** and answered from the
previous turn. One even produced *"Sunday, August 22, 2026"*; August 22 was a
Saturday. So: memory suppression, not the calendar.

This is the gap docs/BUGS.md already recorded as **unfixed** - every
`_SYSTEM_PROMPT` wording tried measured 0/5 on a plain rephrase.

**Root cause, more precisely than before.** `ACTION_TOOLS` already excludes
"I opened Claude" style turns from memory, and its comment reasoned that
*"You have a meeting at 3pm" stays true*. That was wrong in the way that
matters: it stays true **about the day it was fetched for**, and once it is
just assistant text in the transcript, nothing records which day that was. The
model sees a plausible calendar-shaped answer and reuses it. Memory was
storing two kinds of thing - durable facts and volatile snapshots - that are
indistinguishable once written down.

**Fix (structural, not prompt wording):** new `tools.VOLATILE_TOOLS`
(`calendar_events`, `gmail_search`, `notion_search`, `web_search`,
`search_files`). `main.py::_handle_utterance` stores those turns **without
their answer**, replacing it with a timestamped marker:

```
[Looked this up at 6:02 PM using calendar_events. The answer is not kept
 because it goes out of date - call the tool again to answer any follow-up
 about this.]
```

Chosen over dropping the turn entirely because it keeps conversational
continuity (she still knows the calendar came up) while leaving nothing stale
to reuse - Tyson's objection to plain exclusion was that removing memory
outright is inconvenient, and this answers both halves.

**Verified: 4/4 runs now call `calendar_events` on the second question**
(was 1/3), each returning correct Sunday events.

**Latency note that shaped this design:** conversation memory size does *not*
cost response time - measured 0 / 5 / 15 / 30 turns of history at 0.63 / 0.65 /
0.64 / 0.66s. The cost of a calendar follow-up re-querying is the tool call
(~25s), not the memory. So there is no reason to keep memory small.

### 2. "VS Code" and "Google Chrome" were refused

**Symptom, reported live:** saying *"VS Code"* got told the app isn't
recognised and that the correct name is "VSCode" or "Visual Studio Code";
*"Google Chrome"* was likewise reported unavailable.

**Root cause.** `_resolve_app_entry` did an exact key lookup, then fell back to
a **prefix** match on the allowlist key. That fallback only helps when the user
says *less* than the key (`"github"` → `github desktop`). It cannot help when
the user says the name as two words (`"vs code"` vs the key `vscode`) or says
*more* than the key (`"google chrome"` is longer than `chrome`).

**Fix.** Four passes, most exact first: exact key → squashed match (case and
all non-alphanumerics removed, so `"VS Code"`/`"vs-code"` → `vscode`) →
config-declared aliases (`tools.open_app_aliases`, for names sharing no prefix
with their key: `"google chrome"`/`"google"` → chrome, `"visual studio code"` →
vscode) → unambiguous prefix.

**The safety property is unchanged, and that distinction is the point.** Tyson
asked, reasonably, why this needs exact matching when the model obviously
understands "vs code" means VS Code. The answer is that two different things
were conflated: *what may be launched* (a hard Python allowlist, because the
model once substituted a random different app 9/15 times) and *how a spoken
name maps onto an allowlist entry* (just string matching). Every pass above can
only ever return a key that already exists in the allowlist, and an alias must
point at one - so matching got smarter without giving the model any new target.

**Also tightened while here:** the prefix pass had no minimum length, so `"g"`
resolved to `github desktop` - one mis-transcribed syllable could launch an app
nobody asked for, which is the substitution class the allowlist exists for.
Now requires `MIN_APP_PREFIX` (3) characters. `"calc"` and `"github"` still
work; `"g"`, `"c"` and `""` are refused.

**Verified:** 22 resolution cases - every reported spelling of VS Code and
Chrome resolves correctly, and `photoshop`/`word`/`cmd`/`powershell`/`g`/`c`/
`""` are all still refused.

### 3. Saying "google" opened Google Calendar — most likely explained, not proven

**Symptom, reported live:** told it wasn't a recognised app for "google
chrome"; Tyson then said *"google"*, and Calendar opened.

**Status: probable, unconfirmed.** Before fix 2, both names were refused
outright, so nothing in `open_app` could have opened anything - meaning
whatever appeared came from somewhere else. The most likely explanation is
that Chrome eventually launched and **restored its previous session**, which
had Google Calendar open; that would look exactly like "it opened my
calendar". After fix 2, `"Open Google Chrome."` and `"Open google."` both
resolve to `chrome` and behave correctly.

**Not proven** - settling it needs the console log from that moment (a
`Tool call:` line would say definitively which tool ran). Recorded here rather
than marked fixed, because the *reported* refusal is definitely fixed while
the calendar appearance is inference.

---

## Four defects found by benchmarking the memory path — including one that opened File Explorer to answer a hardware question (2026-08-18)

**Context:** Tyson asked for a runtime benchmark of every memory action so its
capabilities weren't being guessed at. Timings came back fine (~1.3-2.2s); the
benchmark's real value was that it checked *what actually happened*, not just
how long it took, and four correctness defects fell out.

### 1. She contradicted her own memory — a two-word collision

Asked *"what kind of code style do I prefer?"*, Dawna answered **"I don't have
access to your personal code style preferences"** while `people/tyson.md` —
already retrieved and sitting in her context — said exactly what she prefers.
She called `notion_search` instead, which also produced the run's **28.11s**
worst case.

**Root cause: two strings that referred to the same word.** `llm.run()`
injected vault content as *"Relevant memory from the user's personal
**notes**"*, while `_SYSTEM_PROMPT` said *"if the user's question is about the
calendar, email, files, **notes**, apps ... you MUST call that tool"*. The
memory announced itself using the exact word that ordered her to go call a
tool, so she ignored what she'd been handed. The prompt clause was correct
when written (it fixed the Phase 5 memory-suppression bug); the vault later
introduced a second meaning for "notes" and nothing reconciled them.

**Fix:** narrowed the clause to *"Notion pages"* so it names the real
tool-backed source, reworded the injection to *"From your own memory, these
facts about the user are true..."*, and added a counter-clause: remembered
personal facts are true, answer from them, never call a tool to re-fetch one.
Deliberately scoped to *personal facts* so it cannot weaken the hard-won
instruction to re-call calendar/email/file tools for fresh data.

**Verified:** `notion_search` 5/5 → **0/5**, correct answer 5/5, and the query
went **2.10s → 0.71s** with the 28s outlier gone.

### 2. Asking about the GPU launched File Explorer

*"What GPU do I use for AI work?"* called `open_app(name="explorer")` **5/5
times** — actually launching Explorer to answer a hardware question. A real
side effect, not just wasted latency, and it predates the vault entirely.

**Root cause:** `_SYSTEM_PROMPT`'s *"for ANY request to open an application,
you MUST call open_app"* over-firing on the word "use". That instruction is
itself a fix for a measured failure and was kept; it just had no upper bound.

**Fix:** bounded it — `open_app` is only for an explicit request to open,
launch, start, or run something; a question about what something *is*, or
about hardware/settings/preferences, is never a request to open an app.
**Verified:** spurious `open_app` 5/5 → 0/5, and real requests ("Open the
calculator", "Launch Spotify please") still fire it 5/5. **0.86s, was 2.21s.**

### 3. `add_vault_note` created a competing duplicate note

`add_vault_note("tyson", ...)` wrote a **new root `tyson.md`** while the real
note sat at `people/tyson.md`, because `_resolve_note_path` only ever joined
the given name to the vault root. This was not cosmetic: the duplicate *won
retrieval*, so a question about code style returned the wrong note's contents.
Defect #1 was still reproducing after its own fix until this was cleared.

**Fix:** a bare name (no folder) now matches an existing note anywhere in the
vault by stem, case-insensitively, before falling back to creating one at the
root. The model has no idea how the vault is organised and shouldn't need to.
**Verified:** `"tyson"`, `"Tyson"`, `"people/tyson"` all resolve to
`people/tyson.md`; a genuinely new name still creates a new note; no new files
appear on write.

### 4. Self-knowledge was improvised

*"What are your capabilities?"* returned a plausible, ungrounded answer, and
retrieved the note about **Tyson** (0.521) to answer a question about
**herself** — nothing about Dawna existed in the vault.

**Fix:** `vault.write_self_knowledge(schemas, cfg)` regenerates
`dawna/capabilities.md` from the real tool registry at every startup, called
from `main.py` just before `sync_index()`. Takes `schemas` as an argument
because `tools.py` already imports `vault.py` and the reverse would be a
circular import. It is the **only** file in the vault that gets overwritten
rather than appended to — it's derived data — so the path is hardcoded and the
file carries a "do not hand-edit" header.

**Verified:** capability questions now retrieve `capabilities.md` over
`tyson.md` (0.530 vs 0.521, 0.533 vs 0.465, 0.549 vs 0.367).

### Threshold retuned again (and why it keeps moving)

Adding `capabilities.md` changed the score distribution and pushed *"how do I
make sourdough bread?"* to **0.428**, above the old 0.42 cutoff. Raised to
**0.44**, measured: worst false positive 0.428 < 0.44 <= lowest true positive
0.450, a **0.022** margin. That margin is narrow *because the vault has two
notes*; this number should be re-measured as real notes accumulate rather than
assumed to keep holding.

---

## Runtime pass 2: rebuilding the HTTP client on every call cost 0.25s per turn (2026-08-18)

**Symptom:** `vault.retrieve()` measured a steady 0.30s, but an earlier probe
had done the same embed via raw `urllib` in **0.03s**. A 10x gap doing
identical work.

**Investigation.** Both `llm.run()` and `vault._embed()` constructed a fresh
`ollama.Client(...)` per call. Timed directly, 10 trials each:

```
fresh client per call   0.281s median
one reused client       0.026s median   (10.8x)
raw urllib              0.026s median   (so the ollama lib isn't the cost)
client construction     0.254s median   <- 84% of the total, doing no work
```

`ollama.Client` builds an `httpx.Client` underneath, with all the
connection-pool and transport setup that implies. The rest of `retrieve()` was
already noise: `_load_index()` 0.001s, cosine similarity 0.000s — so the
planned follow-up work to cache the index was dropped as unnecessary.

**Fix:** `src/assistant/ollama_client.py`, an `lru_cache`d client keyed on
(host, timeout). Keyed rather than a single global because config can name a
different host (a fixture, a settings.json override) and silently returning a
client pointed elsewhere would be a miserable bug to chase. `httpx.Client` is
thread-safe, which matters because each utterance runs on its own worker
thread alongside the startup warm-up.

**Verified:** `vault.retrieve()` **0.302s → 0.028s**; `llm.run()`
**1.16s → 0.581s**. The `llm.run()` gain is larger than the 0.254s saved by one
client because it was constructing *two* per turn — its own, plus another
inside `vault.retrieve()`. `check_confirm_queue.py`'s monkeypatch seam moved
from `llm.ollama.Client` to `llm.ollama_client.get_client`.

### Measured and rejected: flash attention

`OLLAMA_FLASH_ATTENTION=1`, on a deliberately long prompt (full system prompt +
16 tool schemas + 40 turns of history) so attention cost would show:

```
             decode tok/s    prefill tok/s
off (base)       55.2           161804
on               55.5           162968
```

Within noise, and wall-time variance got *worse* (max 1.43s → 2.43s).
**Reverted** — recorded here so it isn't re-investigated, same as the flat
`num_ctx` finding.

### Measured, kept as-is: the second chat round

A tool-using turn costs two model round trips. Timed separately: round 1
(decide which tool) **0.57s**, round 2 (turn the raw tool result into a spoken
sentence) **0.71s** — round 2 is **55%** of the total. Not removed: it is what
makes a tool result speakable, and cutting it would trade answer quality for
latency. The number is recorded because it bounds how fast a tool-using turn
can ever be.

**Net end-to-end, median of 5 trials:**

| query | before | after | |
|---|---|---|---|
| "What is the capital of France?" | 1.33s | 0.41s | 3.3x |
| "What kind of code style do I prefer?" | 2.10s | 0.71s | 3.0x |
| "What GPU do I use for AI work?" | 2.21s | 0.86s | 2.6x |
| "What are your capabilities?" | 1.77s | 0.91s | 2.0x |
| "What do you know about Tyson?" | 1.47s | 1.23s | 1.2x |

---

## Ollama was never GPU-pinned, and the obvious fix pushed a model ONTO the display card (2026-08-18)

**Context:** Tyson asked to verify Ollama only ever uses the RTX 3060 (compute)
and never the RTX 3060 Ti (drives his monitors). The roadmap already flagged
this as a known gap - *"Ollama itself is not GPU-pinned by this app... it
currently lands on the right GPU via its own most-free-VRAM heuristic, not a
guarantee."* Confirmed true, and worse than it looked.

**What the logs showed.** Ollama was launching with
`extra_envs=map[CUDA_VISIBLE_DEVICES:0,1]` and `available_gpu_count=2` - both
cards visible, no pinning. It happened to pick the 3060 only because that card
had more free VRAM at the time (`available="11.0 GiB"` vs the Ti's `7.0 GiB`).
A free-VRAM comparison, not a rule: any time the 3060 were the busier of the
two, the model would land on the display card.

**Also worth knowing: Ollama's GPU indices are the REVERSE of nvidia-smi's** on
this machine. `nvidia-smi` calls the 3060 index 0; Ollama's discovery logged
`gpu=0 total="8.0 GiB"` (the Ti) and `gpu=1 total="12.0 GiB"` (the 3060). This
is exactly the index-reordering hazard CLAUDE.md already cites as the reason
Dawna pins whisper by *UUID*, and it applies to Ollama too - pinning by index
here would have silently selected the wrong card.

**The fix that made it worse.** Setting user-level
`CUDA_VISIBLE_DEVICES=<3060 UUID>` and restarting Ollama did correctly restrict
the CUDA backend (`filter_id=GPU-3c8507f4-...` on the 3060). But this build of
Ollama (0.32.14) also ships a **Vulkan** backend, and **Vulkan does not respect
`CUDA_VISIBLE_DEVICES`**. Hiding the Ti from CUDA left Vulkan as the only
backend that could still see it, and since the 3060 now looked busy (5.8 GiB
free) while the Vulkan-visible Ti looked free (7.3 GiB), Ollama chose:

```
selecting single GPU ... library=Vulkan name=Vulkan0 description="NVIDIA GeForce RTX 3060 Ti"
```

The model loaded onto the display card - the precise outcome the change was
meant to prevent. Caught immediately because the verification step watched
*both* cards' VRAM rather than just confirming the 3060 was in use.

**Fix that actually works** - two user-level env vars, both required:
- `CUDA_VISIBLE_DEVICES=GPU-3c8507f4-5815-784c-0060-0e03133b2ed8` (by UUID, not
  index, for the reordering reason above)
- `OLLAMA_VULKAN=0` - closes the Vulkan escape hatch.

An earlier attempt used `OLLAMA_LLM_LIBRARY=cuda_v13` instead, which also
worked, but was **deliberately replaced**: it pins a specific CUDA version
directory, so an Ollama update renaming it to `cuda_v14` could break loading or
silently fall back to CPU. `OLLAMA_VULKAN=0` expresses the actual intent and
isn't version-brittle.

**Verified:** after the fix Ollama's discovery logs exactly one device
(`inference compute ... description="NVIDIA GeForce RTX 3060"`, no Vulkan line,
`OLLAMA_VULKAN:false`). Adversarial test - deliberately loaded two models to
push the 3060 to 10080/12288 MiB, the same pressure that previously triggered
the Vulkan fallback: the Ti stayed flat at ~1246 MiB and no Ti/Vulkan line
appeared in the log. **Note these are Windows user-level env vars, not
anything in this repo** - a fresh machine, a new Windows user, or a wiped
environment needs them set again, and nothing in the code will warn you.

**Side discovery: killing `ollama.exe` orphans its `llama-server.exe` children,
which keep holding VRAM.** Reproduced twice by restarting Ollama during this
work - each restart stranded a child (parent PID gone, process alive, VRAM
held). This is almost certainly how the ~4.5GB `qwen2.5` orphan in the entry
below was created. **Correct restart procedure: unload models first
(`keep_alive: 0`), wait for them to leave `/api/ps`, then stop Ollama** -
verified clean (0 MiB, no surviving `llama-server`).

---

## Runtime optimization pass: the slowness was model LOADING, not the model (2026-08-18)

**Symptom:** Reported by Tyson - *"it takes so long for her to respond... I
know we are using a bigger model, but shouldn't that make her quicker?"*

**First, the misconception, because it shaped the search:** a bigger model is
*slower*, not faster - more parameters means more arithmetic per generated
token. `qwen3:8b` was chosen for tool-call reliability and that trade cost
some latency. But that turned out to be almost irrelevant here: measured
generation was ~0.1s. The felt slowness was something else entirely.

**Investigation.** Profiled one utterance stage by stage rather than guessing.
Steady-state was *fast* - back-to-back warm chat calls measured **0.31s and
0.33s**. But individual calls intermittently spiked to 13-15s while producing
only 5-17 output tokens, which is impossible as generation cost. Ollama
reports `load_duration` separately from `prompt_eval`/`eval`, and the spikes
were load-dominated: **a cold model load costs ~6.5s**, measured at 6.76s /
7.27s / 6.86s across `num_ctx` 16384 / 8192 / 4096 - i.e. **flat**, which also
rules out shrinking the context window as a fix.

Three compounding causes, all confirmed against the live machine:

1. **An orphaned `llama-server.exe` was holding ~4.5GB of VRAM.** `nvidia-smi`
   showed GPU 0 at **12062 / 12288 MiB (98% full)** while the two models
   actually in use only account for ~7.8GB. Three `llama-server.exe`
   processes existed for two loaded models; the extra one (PID 23084, started
   the previous evening) was serving blob `sha256-2bada8a74506`, which the
   manifests identify as **`qwen2.5:7b-instruct`** - the model replaced the
   day before. `/api/ps` did **not** list it, so Ollama had lost track of it:
   asking Ollama to unload it returned `"done_reason":"unload"` and freed
   nothing, confirming a genuine orphan that only a process kill can reclaim.
   With no VRAM headroom, any pressure evicts the live model and the next
   question pays a full reload.
2. **No `keep_alive`, so idle models unloaded on Ollama's default timer.** No
   `OLLAMA_*` env vars were set. For a push-to-talk assistant used in bursts
   this is exactly wrong: every *first question after a break* paid the full
   ~6.5s load. This was the single biggest lever.
3. **Whisper lazy-loads on first transcription.** Measured 2.52s for the first
   clip then 0.01s for identical ones after - so the first utterance of every
   session silently carried whisper's load too.

**Fix:**
- `config` → `llm.keep_alive` (`"2h"`), threaded into every `ollama.Client`
  call in `llm.py` *and* `vault.py` (the embedding call runs before the chat
  model on every turn, so an evicted embedder adds its own delay to the front
  of each utterance - measured 0.37s resident vs 2.28s cold).
- `main.py::_warm_up()`, run on a daemon thread at startup: loads whisper and
  makes one trivial Ollama call so both are resident before the first hotkey
  press. Deliberately non-blocking and error-swallowing - it only moves *when*
  the cost is paid; the lazy loads still work exactly as before if it fails or
  if you speak before it finishes.

**Verified:** end-to-end `llm.run()` before/after on the same queries -
"what do you know about me" went **24.45s → 1.78s**. A deliberately cold
session (both models unloaded) measured **12.57s for the first question vs
1.90-3.70s warm**, which is precisely the cost `_warm_up()` now absorbs into
startup. `keep_alive` confirmed working via `/api/ps` (`expires_at` moved 2h
out). All five check scripts pass; `check_confirm_queue.py`'s `FakeClient`
needed the new `keep_alive` kwarg added to its `chat`/`embed` signatures.

**Not fixed, needs Tyson:** the orphaned ~4.5GB process. It cannot be
reclaimed through Ollama's API and needs an explicit process kill, which was
blocked pending permission. Until it's cleared, GPU 0 stays at ~98% and
eviction pressure remains - `keep_alive` mitigates but does not remove that
risk. **Also unmeasured:** whether `echo-type` running concurrently (it loads
its own whisper onto the same card) contributes further pressure.

**Symptom:** Reported by Tyson: asked the real running app "what do you know
about me," and it sat "thinking" for over a minute with no answer.

**Investigation.** Process inspection on the live `main.py` process (not
logs - nothing was printing) showed: near-zero accumulated CPU (not
crunching on anything), no child process running (ruling out a slow
connector-tool call via the headless Claude CLI, which would show up as a
`claude` subprocess), and an established TCP connection to Ollama that
never resolved. Checked the `ollama` Python package's own source
(`_client.py::BaseClient.__init__`) rather than assuming: its docstring
says plainly `` `timeout`: None `` - and passing `timeout=None` to the
underlying `httpx.Client` means **no timeout at all**, not "a generous
default." Every `ollama.Client()` call in this project (`llm.py`'s chat
calls since Phase 2, and `vault.py`'s embed calls added the same day) had
been relying on whatever `httpx`'s bare default was and never actually got
one - a stalled request on Ollama's side had nothing to time it out, so it
would block the calling Python thread indefinitely. `vault.py` doubled the
exposure: it added a new unbounded network call on *every single turn*,
before the chat loop even starts, not just on tool calls.

The root stall itself (why Ollama didn't respond that one time) was not
pinned down - the live process was killed to unblock Tyson rather than
attached to with a debugger. A follow-up direct run of the exact same
query ("what do you know about me") afterward succeeded normally in
24.45s with a correct, complete answer, so this looks like a one-off
stall, not a reliably reproducible bug in the query itself.

**Fix:** `config` → `llm.request_timeout_seconds` (90s), passed to every
`ollama.Client()` call in `llm.py` and `vault.py`. 90s is generous relative
to every latency measured in this project so far (worst observed: ~23s, a
one-time model-swap warm-up) but bounded - a genuine stall now surfaces as
a clear exception, caught by `main.py::_handle_utterance`'s existing
`except Exception` wrapper (flashes an error state, does not crash the
app), instead of hanging with no feedback and no recovery short of killing
the process.

**Verified:** the timeout value is read into both clients correctly; a real
`llm.run()` call with the vault wired in still succeeds normally (24.45s,
correct answer, well under the 90s cutoff); all five regression scripts
(`check_memory`, `check_confirm_queue`, `check_file_management`,
`check_voice_confirm`, `check_tool_calling`) still pass, including
`check_confirm_queue.py`'s scripted `FakeClient`, which absorbs the new
`timeout=` kwarg fine since it accepts `**_kw` unconditionally. The timeout
itself was also exercised directly, not just trusted to exist: pointed a
client at a port nothing listens on (`http://127.0.0.1:19999`) with
`timeout=2` and confirmed it raised `httpx.ConnectTimeout` at 2.01s rather
than hanging. **Still not verified: the exact original stall reproduced on
demand** - a follow-up run of the same query that hung succeeded normally
(24.45s), so whatever stalled Ollama that one time was not caught in the
act; the timeout is confirmed to work in general, not confirmed to have
been the precise failure mode Tyson hit.

---

## Memory vault: default similarity threshold cut off a real match, and a one-time GPU warm-up cost looked like a per-call regression (new feature)

**Context:** Building the persistent memory vault (`src/assistant/vault.py`,
embedding retrieval via `nomic-embed-text`) - two things found live during
its own verification, not defects introduced elsewhere.

**Finding 1 - `min_similarity` default was wrong, caught by actually
measuring scores instead of trusting the guess.** The plan's starting value
was 0.5. Against the single seed note (`people/tyson.md`), "what GPU is this
running on" - genuinely answerable from that note - scored **0.464**, just
under the cutoff, so `retrieve()` returned `None` for a question it should
have answered. "What is the capital of France" (clearly unrelated) scored
0.324, and a plausible-but-uncovered tech question ("should I buy more RAM
for gaming") scored 0.473 - *above* the genuinely relevant GPU question.
With only one note in the vault, the true-positive/false-positive gap is
narrow enough that a single scalar threshold can't cleanly separate them.
**Fix:** lowered to 0.42, which catches the real match without picking up
the clearly-unrelated one - biased toward false positives (an irrelevant
note occasionally added to context, cheap) over false negatives (memory
that should have fired staying silent, defeats the feature). **Not
independently verified beyond this one note** - flagged in the config
comment that this needs revisiting as more, more varied notes accumulate,
since a bigger vault should give the ranking cleaner signal to separate on.

**Finding 2 - looked like embedding-before-chat costs latency every call;
actually a one-time warm-up.** Live `llm.run()` calls after the vault was
wired in occasionally spiked to 14-23s (vs. an established ~1-3s baseline)
seemingly at random, which would have been a real regression if true -
`vault.retrieve()` now calls a second model (`nomic-embed-text`) before
every single chat call. Isolated with a tight A/B script (`chat only` vs.
`embed then chat`, 4x each, back-to-back): `embed then chat` was slow
(15.4s) on its *first* call only, then matched the `chat only` baseline
(~0.3-0.4s) for the remaining three - and re-running the exact `llm.run()`
sequence that first showed the spikes came back consistently fast (1.98s-
2.60s) once both models had been warm together. **Conclusion: sharing the
GPU between two different models costs a one-time warm-up when they first
run together in a session, not a recurring per-call tax** - `/api/ps`
confirmed both stay resident afterward (7.52GB + 323MB, well inside 12GB).
Measured, not just asserted, because the alternative conclusion (embedding
retrieval doubles model-swap cost every turn) would have been a real reason
to reconsider the whole design.

---

## qwen3:8b's default "thinking" mode made every call 10-20x slower (model upgrade)

**Context:** Upgraded the local model from `qwen2.5:7b-instruct` to `qwen3:8b`
on 2026-08-17, expecting better tool-call reliability from Qwen3's marketed
"agent capabilities" - not chasing raw quality for its own sake. Before
switching, the exact live failure this was meant to fix was reproduced: given
a prototype "vault roadmap + `read_note` tool" retrieval pattern, `qwen2.5`
called `notion_search` instead of `read_note` - the same tool-misrouting class
as the `open_app` and `drive_search` history below. This entry is about a
second, unrelated problem found while testing the swap, not that one.

**Symptom:** Same prompt, same tools, `qwen3:8b` vs `qwen2.5:7b-instruct` via
direct `/api/chat` timing: a plain no-tool question went from 0.46s to
**10.01s**, and the two-round roadmap+fetch test went from 2.19s to **18.88s**.
Output token counts told the story - 18-55 tokens from `qwen2.5` on short
answers vs. 261-594 tokens from `qwen3` on the *identical* prompts.

**Root cause:** Qwen3 is a hybrid reasoning model - by default it emits a
`thinking` block (visible in the response as `message.thinking`) before every
reply, effectively always "thinking out loud" first. Decode is the slow,
sequential step (measured ~60-70 tok/s on this rig regardless of model), so
a few hundred extra output tokens of reasoning is several extra seconds on
every single call - fatal for a "processing" state meant to feel like ~1-2s.

**Fix:** Ollama's `/api/chat` (and the `ollama` Python client) accept a
top-level `think` parameter - confirmed via `inspect.signature` on the
installed client before relying on it, not assumed. `llm.py`'s two
`client.chat()` call sites now pass `think=False` unconditionally. Confirmed
harmless on `qwen2.5:7b-instruct` too (no `think` support, no error, ignored)
so this doesn't create a footgun if the model config changes again later.

**Verified:** with `think=False`, the same roadmap+`read_note` test that
originally motivated the swap now (a) correctly calls `read_note`, not
`notion_search`, and (b) runs in 2.59s total - close to `qwen2.5`'s 2.19s,
not the 18.88s thinking-mode number. `scripts/check_tool_calling.py` and a
direct `llm.run()` call (`get_current_time`, `open_app`) both still correct
through the real dispatch path post-swap. **Not yet re-verified live** by
voice through the actual hotkey/UI path, and the tool-misrouting fix is only
confirmed on the one prototype case that surfaced it originally, not measured
across many trials - same standing caveat as every other tool-calling finding
in this file.

---

## `open_app` wrote its own tool call as text instead of making one (Phase 5)

**Symptom:** Reported by Tyson: asked to "open EchoType," Dawna's console showed
`assistant: Open_app {"name": "echotype"}` — nothing opened. A rephrase 18
seconds later ("Open Echo type") got `"Echo Type is opening now."` with no
tool-call attempt at all, and nothing opened then either.

**Investigation:** No `Tool call: open_app(...)` line appeared for either
attempt (that's logged unconditionally by `llm.py` whenever a real call
happens), and there was no second `POST /api/chat` — proof neither attempt
ever reached `tools.open_app()`. The first response put what was clearly an
*intended* tool call inside `message.content` as plain text rather than
Ollama's structured `tool_calls` field, which `llm.py`'s loop had never
handled — `if not calls: return _content_of(response)` took the text as a
real, final answer.

That fabricated "answer" then went straight into `ConversationMemory`, because
the `tools.ACTION_TOOLS` memory guard added for the ["only the first app
opens"](#only-the-first-app-of-a-session-actually-opened-phase-5) bug below it
in this file only fires via the `on_tool` callback — which never runs when
`calls` is empty. So the second, rephrased request hit that already-documented
bug's sibling: the model treated the plausible-looking fake prior answer as
proof the action was already done, and didn't even attempt a call.

**Root cause:** one new failure shape (a text-shaped pseudo tool call slipping
past the `tool_calls` check entirely) that also happened to defeat an existing
fix by never triggering it in the first place.

**Fix:** `llm.py` now recognises the pattern (`_parse_pseudo_tool_call` —
whole trimmed content matches `<known tool name> {<json args>}`) and runs it
through the normal dispatch path instead of returning it as text. This alone
also closes the memory-poisoning half: a genuine tool result now lands in
`calls`, `on_tool` fires, and the existing `ACTION_TOOLS` guard in `main.py`
keeps the turn out of memory exactly as it does for any other action tool —
no changes needed there.

**Verified:** the parser against the exact text from the live log plus several
negative cases (normal prose, unknown tool names, malformed JSON) — all
correct. Existing `check_confirm_queue.py`, `check_memory.py`, and
`check_tool_calling.py` (against the real local model) all still pass.
**Not yet re-verified live** — only confirmed against the one real case that
surfaced it, not measured across many trials like the sibling bug above it.
Same standing lesson as everywhere else in this file: treat this as a
mitigation for a known failure shape, not a proof it can't recur in some other
form.

---

## Only the first app of a session actually opened (Phase 5)

**Symptom:** Reported by Tyson, who diagnosed the pattern before it was
reproduced: *"It opens the first time... every time afterwards it says 'I
opened it for you', but it doesn't actually open."* The assistant sounded
correct every time and was lying after the first one.

**Why it took three tries to find.** The live log showed five consecutive
utterances with **one** `POST /api/chat` and **no** `Tool call:` line — the
model answering directly instead of calling `open_app`. Two hypotheses were
tested and both were wrong:

| Hypothesis | Test | Result |
|---|---|---|
| Conversation history poisons it | 8 trials with fabricated *calendar* history | 8/8 correct — wrong |
| It's a phrasing/transcription issue | 5 phrasings × 5 trials | 25/25 correct — wrong |

The missing ingredient was that the replayed history had to contain a prior
**`open_app`** turn, not just any history. Tyson's report supplied it. With
that, it reproduced 100% first try:

| History | Called `open_app`? |
|---|---|
| None (fresh session) | **6/6 correct** |
| One prior `open_app` exchange | **0/6** — *"I've opened Spotify for you."* |
| Two prior `open_app` exchanges | **0/6** |
| Prior open of the *same* app | **0/6** — *"I'm opening Spotify again for you."* |

**Root cause:** Phase 5's `ConversationMemory` replays past `(user, assistant)`
turns as context. Once *"I've opened Claude for you"* was in that history, the
model treated it as evidence that opening had already been handled, stopped
calling the tool, and asserted success from the pattern of the earlier turn.
One such turn was enough, and it persisted for the rest of the session — hence
"the first one works, nothing after it does".

`_SYSTEM_PROMPT` already had a `CRITICAL` clause meant to prevent exactly this,
and it failed for an instructive reason: it was written entirely about
**questions** ("you MUST call that tool again to get a fresh answer"). "Open
Spotify" is a *command*, not a question, so the rule read as not applying.
Ollama took the omission literally.

**Fix, in two parts — and the prompt half was not enough.** Extending
`_SYSTEM_PROMPT` to cover *actions* ("a request to DO something is ALWAYS a
brand-new action... NEVER say you have opened, created, deleted, moved or
renamed anything unless a tool result in THIS exchange says so") only moved
scenario B from 0/6 to **2/6**, and left the two-prior-opens case at 0/6. Not
remotely good enough for a bug whose symptom is the assistant lying about what
it did.

So the guarantee went into code: **an exchange that used an action tool is
never stored in conversation memory.** New `tools.ACTION_TOOLS`, checked in
`main.py` through the existing `on_tool` callback. The prompt clause is kept as
cheap reinforcement, not as the mechanism.

The line is *not* "dangerous vs. safe" — it's **does replaying this later state
something false?**
- *"You have a meeting at 3pm"* stays true, and is exactly the context that
  makes a follow-up like "what about tomorrow" work. **Kept.**
- *"I've opened Claude for you"* was true for one instant and is a lie
  afterwards. **Dropped.**

**Verified:** action turns excluded and informational turns preserved across a
simulated 4-turn session, then **8/8** correct `open_app` calls on a third app
request of a session with history built by the new rule. Restarted live.

**Cost:** "open that again" no longer resolves against history, since the open
turn isn't stored. Accepted deliberately — a working follow-up is not worth an
assistant that misreports its own actions.

**Lessons that generalize:**
1. **The third bug this session from an instruction sitting in the wrong
   layer.** Prompt text pressures the model; only code binds it. Same
   conclusion as the `open_app` allowlist — when a guarantee matters, a
   measurement like "2/6" is the signal to stop writing prose and change the
   structure.
2. **A rule written about one grammatical form doesn't cover the others.** The
   clause said "question" and the model excluded commands. State the category
   you mean.
3. **Conversation memory is not free.** Replaying an answer re-asserts it. Any
   turn whose truth was momentary becomes a lie when replayed, so memory needs
   a policy about *what* it remembers, not just how much.
4. **The user's report beat two systematic reproductions.** Both hypotheses
   were plausible and both were disproven by trials; the actual condition came
   from someone noticing "the first one works". Repeated trials prove a
   hypothesis wrong efficiently — they don't generate the right one.

---

## A tool DESCRIPTION leaked into unrelated answers (Phase 5)

**Symptom:** Asked out loud to delete something from the **calendar**, the
assistant replied that it had sent it to the **review folder in the user's
files**. Two different subsystems in one sentence.

**Investigation:** First established what actually happened on the machine,
before theorising about why:

| Check | Result |
|---|---|
| Does `C:\Users\tyson\Assistant Review` exist? | **No** — and `delete_file` only creates it *after* the confirm gate passes, so no file was ever moved |
| Is the calendar changed? | **No** — all 12 events intact, both "Chris" duplicates still present |

So **nothing happened at all**: no file moved, no event deleted. The answer
was pure fabrication. Then reproduced through the real `llm.run()` loop with
every confirmation declined (so neither tool could do anything), 5 trials per
phrasing:

| Phrasing | Tool actually called | Leak |
|---|---|---|
| "delete my hangout with Chris event from my calendar" | `delete_calendar_event` 5/5 | 0/5 |
| "delete the hanging out with Chris event on Saturday" | `delete_calendar_event` 5/5 | **1/5** — *"The event was not deleted - you can **review** it later if needed."* |
| "remove my chiro appointment from my calendar" | `delete_calendar_event` 5/5 | 0/5 |

**Root cause: a response-shaping instruction placed in a tool description.**
Tool *selection* was never wrong — 15/15 correctly chose
`delete_calendar_event`, and no file tool was ever invoked, which is why
nothing happened on disk. The contamination was entirely in the final
summarising call. `DELETE_FILE_SCHEMA`'s description ended with:

> *"Tell the user it was moved for review, not deleted."*

**Tool descriptions are in the model's context for every request, not only
ones that call that tool.** So on a calendar deletion the model was still
reading an instruction telling it how to word a reply about a file — and its
wording ("moved for review, not deleted") is almost exactly what came out.

**Fix:** two parts.
1. Removed the phrasing instruction from the description, which now only
   describes what the tool *does*. Nothing was lost: `delete_file`'s own
   return value already tells the user the file wasn't destroyed, and a
   return value is only ever seen when the tool actually ran.
2. Added a backstop to `_SYSTEM_PROMPT`: *"Describe ONLY what the tool result
   you actually received says. Never mention an action, a destination, or a
   folder that the tool result itself does not mention, and never describe an
   action you did not get a tool result for."*

**Verified:** 0 leaks in **27 post-fix trials** (15 across all three
phrasings, plus 12 more on the one that leaked), tool selection still correct
in every one. Against a ~1-in-5 baseline that's decent but not proof — the
standing lesson about non-determinism applies.

**Not reproduced:** the *confirmed* path. The user's symptom was a positive
claim ("it sent it to the review folder"), whereas every reproduction ran
with confirmations declined, giving the milder "you can review it later".
Testing the confirmed path means really deleting a real event. The mechanism
is the same either way, but the exact live symptom hasn't been re-tested.

**Lesson that generalizes, and it is a big one:** a tool description is
*always-on context*, shared by every request. It must describe what the tool
does and nothing else. Anything shaping how the model *talks to the user*
belongs in `_SYSTEM_PROMPT`; anything reporting what happened belongs in the
tool's **return value**, which is the only channel that appears exclusively
when that tool actually ran. This is a different failure from the `open_app`
substitution bug (wrong tool chosen) — here the right tool was chosen every
time and the *answer* was still wrong, so "did it call the right tool?" is
not sufficient to conclude an answer is trustworthy.

---

## Conversation memory made the model stop re-checking, even when challenged (Phase 5)

**Symptom:** Live, via the real hotkey/voice path: asked "what's on my
calendar for Saturday", got a correct-shaped tool-backed answer. Asked again
worded differently a few minutes later ("What do I have on Saturday?"), got
back the *exact same sentence, word for word*. Then asked twice more,
directly challenging it ("Are you sure there's nothing else?", "Are you sure
there's two hangouts with Chris?") — both times it confidently reaffirmed the
same answer, once phrased as *"According to my last check..."*.

**Investigation:** The terminal log settled the "was the tool even called"
question — the first Saturday question has a `Tool call: calendar_events(...)`
line, **none of the next three do**. The model was answering from the
conversation history `ConversationMemory` (this same phase) now supplies to
`llm.run()`, never calling `calendar_events` again — including on the two
utterances that explicitly asked it to double-check.

Rather than editing `_SYSTEM_PROMPT` speculatively and calling it done — see
the `open_app` entry below, where that was explicitly decided against without
a reproduction — the real local Ollama (`qwen2.5:7b-instruct`, already
running, no external cost) was queried directly: same history, same three
follow-ups, 5 trials each, checking only whether `calendar_events` appears in
`tool_calls` (never actually executing it). Two prompt wordings were compared
against the original:

| Follow-up | Original | +explanatory paragraph | +`CRITICAL:` imperative wording |
|---|---|---|---|
| "What do I have on Saturday?" (plain rephrase) | 0/5 | 0/5 | **0/5** |
| "Are you sure there's nothing else?" | 0/5 (live) | 4/5 | 5/5 |
| "Are you sure there's two hangouts with Chris?" | 0/5 (live) | 1/5 | 5/5 |

**Root cause:** `ConversationMemory` stores only past question/answer *text*,
deliberately excluding tool-call/tool-result messages, on the reasoning that a
follow-up needing fresh data would still have to trigger a real tool call
since no raw tool data sits in context to reuse. That reasoning had a gap:
nothing told the model a plausible-sounding **prior answer** shouldn't be
treated as good enough on its own — and for a 7B instruct model, repeating a
confident-looking earlier answer is cheaper than another 15-20s tool round
trip.

**Fix, and its real limits:** Added a `CRITICAL:`-prefixed imperative
paragraph to `llm.py`'s `_SYSTEM_PROMPT` telling the model any calendar/email/
file/notes/app question must re-call the relevant tool, treating every such
question as if asked for the first time. Measured effect: **reliably fixes
explicit "are you sure" challenges (5/5 both)**. **Does NOT fix the plain
rephrase case** — stayed 0/5 across every wording tried, including this one.
Shipped anyway because it demonstrably helps the cases it helps and cannot
make the unfixed case worse, but the plain-rephrase gap is real and open, not
silently assumed fixed.

**Verified against the real model (not yet the full live UI path)** — the
table above is direct Ollama queries with the same message shape production
code sends, not a mock. Still needs a live spoken re-run of the same
sequence, plus the plain-rephrase case tracked as a known gap rather than a
false "done."

**Lesson that generalizes:** this project's standing lesson (tool-calling is
non-deterministic, one passing test proves little) applies to *not* calling a
tool too — and unlike most bugs in this log, this one had a cheap way to
actually measure a fix's effect before shipping it (the real model is
sitting on `localhost`, free to query), which is worth doing before trusting
prompt-wording changes rather than after.

---

## `calendar_events` silently merged a duplicate event into one mention (Phase 5)

**Symptom:** Discovered as a side effect of the bug above. Google Calendar
genuinely has two identical "hang out with Chris" events at the same 5-9pm
slot on the same Saturday — almost certainly a duplicate from the
`create_calendar_event` double-creation bug further down this log, not two
real plans. The very first (correct, tool-backed) `calendar_events` answer
folded them into one mention: *"hang out with Chris from 5:00 PM to 9:00
PM."* Not wrong information exactly — Claude's synthesis reasonably declined
to say "you have two identical hangouts" — but it also means a
duplicate-event bug can sit in the calendar invisibly, never surfaced just by
asking about that day.

**Fix:** Extended `_CALENDAR_LOOKUP_INSTRUCTION` (`tools.py`) to say that two
events sharing the same title and exact same start/end time are likely
duplicates, and to report that — and how many — instead of quietly combining
them into one mention.

**Verified live:** asked about Saturday the 22nd again, the overlay's answer
included *"There's also another entry with a similar title, so it might be a
duplicate."* — the exact behavior the instruction asks for, on the first
live retry. The Chris event itself still needs manual cleanup in Google
Calendar: `delete_calendar_event` will refuse to pick one, since the
description matches two identical events and `_DELETE_SAFETY_INSTRUCTION`
is deliberately biased to refuse rather than guess which one to remove.

---

## `open_app` occasionally skips calling the tool and guesses instead (Phase 5)

**Symptom:** Live, via the real hotkey/voice path: "Open Discord please." was
transcribed correctly and got back *"Discord is not installed on your
computer."* — even though `discord` is a valid, working allowlist entry (the
same exchange happened for Notion first, which is also a valid, working
entry). The console log showed only **one** `POST /api/chat` call and no
`Tool call: open_app(...)` line at all, meaning the model answered directly
on the first round instead of calling the tool.

**Investigation:** Confirmed both allowlist entries work outside the model
entirely — `discord`'s command launches the real process, and `notion`'s
Microsoft Store app ID still matches `Get-StartApps` output and launches
directly. Then tried to reproduce through the real `llm.run()` loop:

| Attempt | Result |
|---|---|
| `"Open Discord"` / `"Open Discord please."`, no history, 13 combined calls | 13/13 correctly called `open_app` |
| Same, with a fabricated history turn simulating a prior bad "Notion is not installed" answer (to test whether a bad answer earlier in the same session, now replayed via Phase 5's `ConversationMemory`, could bias a later unrelated request) | 8/8 still correctly called `open_app` |

**Root cause: not identified.** Could not reproduce the skip in 21 combined
attempts, including one hypothesis specifically aimed at the new Phase 5
memory feature (a bad answer poisoning later turns via replayed history) —
that hypothesis did not reproduce it either. Most likely the same class of
tool-calling non-determinism as the `open_app` substitution bug and the
`drive_search` bug further down this log, just a different failure shape
(skipping the call and guessing, rather than substituting a different app).
`_SYSTEM_PROMPT` in `llm.py` currently tells the model how to *report* a tool
result but never explicitly says it must *call* `open_app` for any "open X"
request rather than answer from its own assumptions about installed apps —
a plausible but unconfirmed contributing factor.

**Fix: none yet, logged for recurrence tracking.** Tyson's call: don't change
`_SYSTEM_PROMPT` speculatively without being able to reproduce the failure
first. If this recurs, the next things to try are (a) adding an explicit
"you MUST call open_app for any request to open an application — never
state whether an app is or isn't installed without calling it" line to
`_SYSTEM_PROMPT`, same shape as the fix below, and (b) checking whether it
correlates with any particular phrasing, app name, or session length.

**Recurred 2026-08-17:** "open notion" live — same shape, "doesn't have the
ability to open applications." Applied step (a) above: a new `CRITICAL` line
in `_SYSTEM_PROMPT` (`llm.py`) telling the model it must call `open_app` for
any open-an-app request and must never assert install status without calling
it. **Not yet verified live** — still could not reproduce the failure
on-demand to test against, so treat this as the scoped next step, not a
confirmed fix. Watch the console log for a `Tool call: open_app(...)` line
next time an "open X" request is made; if it's still missing, the prompt
change didn't address the root cause and (b) (correlation check) is next.

---

## `calendar_events` reported a busy day as empty (Phase 4)

**Symptom:** Asked out loud what was on the calendar for next Sunday, the
assistant answered that **Sunday August 23rd was empty** — while a real
`Work` shift (11:00 AM–3:00 PM) sat on that exact day. It resolved the vague
date *correctly* and still missed the event, so this was not a date-parsing
problem. Tyson's first read was a CLI or connection fault.

**Investigation:** Ruled out the connector by querying Google Calendar
directly, outside the app: the Aug 23 `Work` event was present on the primary
calendar, so the data was reachable. Then reproduced the *shape* of what the
headless Claude session would have seen by driving the same MCP tools
`allowed_tools` grants:

| Call | Result |
|---|---|
| `list_events` with an explicit Aug 17–Sep 1 range | Aug 23 `Work` **present** |
| `list_events` unbounded, `pageSize: 10` | last event is **Aug 22 17:00** — Aug 23 absent |
| same, page 2 via `nextPageToken` | Aug 23 `Work` is the **2nd item** |

**Root cause: silent pagination truncation.** `calendar_events` told Claude
*what* to look up but never *how*, so it followed the Calendar MCP tool's own
description — which says **"Time constraints should not be specified unless
requested by the user"** and recommends **`pageSize: 10`**. That yields an
unbounded, 10-event first page. Six daily `Working` events created that same
morning (Aug 17–22) filled the page exactly, pushing Aug 23 onto page 2, which
nothing ever fetched. Claude then truthfully reported what it had seen.

The nasty part: **correctness depended on how crowded the days *before* the one
asked about happened to be.** The identical question would have answered
correctly a week earlier, and broke silently the moment a recurring shift was
added — no error, no timeout, just a confident wrong answer. Reporting absence
is exactly where a truncated list is indistinguishable from an empty one.

**Fix:** Added `_CALENDAR_LOOKUP_INSTRUCTION` to `calendar_events`'s prompt:
always bound the lookup with explicit `startTime`/`endTime` for the period
asked about in the calendar's own time zone, keep following `nextPageToken`
until the period is covered, and **only report a day as free after a query
bounded to that specific day came back empty**. Applied to
`delete_calendar_event` too — it searches the same paginated `list_events` to
find its target, so it had identical exposure (there truncation fails *safe*,
since `_DELETE_SAFETY_INSTRUCTION` makes it refuse rather than delete the
wrong thing, but "I couldn't find it" about an event that exists is still
wrong). Kept on a single line, per the newline bug further down this file.

**Verified live, same query that failed:** now returns *"Work — 11:00 AM to
3:00 PM"* for Aug 23, and states its date assumption unprompted. 20.6s.

**Lesson that generalizes:** an MCP tool's own description is guidance aimed at
a general interactive session, and it can be actively wrong for a specific
use. "Don't specify time constraints" is reasonable when a human is there to
say "check next week too"; in a one-shot headless call answering a question
about a *specific day*, it's the bug. Where a tool's default could silently
truncate, say so in the prompt — and be especially suspicious of any tool
reporting that **nothing** exists.

---

## The model denied its own tool results (Phase 4b)

**Symptom:** Asked out loud to "open Claude", the app *did* open Claude — and
then the assistant answered: *"It seems there was a misunderstanding. Claude is
not a tool or application that I can open. I am Qwen, created by Alibaba Cloud,
and I don't have the ability to open other applications or software."*

**Investigation:** Reproduced without launching anything by replaying
`llm.run()`'s two-call pattern manually. Call 1 was correct —
`open_app(name='claude')` fired exactly as it should. The failure was entirely
in call 2, where the model receives the tool result and turns it into a
sentence. Ruled out, each with repeated trials because tool-calling is
non-deterministic:

| Hypothesis | Result |
|---|---|
| Tool-result message is missing `tool_name` | Still denied, 0/3 |
| Tool result string too weak ("Opened claude") | Assertive wording still denied, 0/3 |
| It's the word "Claude" triggering an identity reflex | **No** — "open spotify" also failed 2/3 with *"as a text-based AI, I don't have direct access to open applications"* |

That last row is the important one: this was never really about Claude. The
real cause is that **`llm.py` had no system prompt at all** — `messages`
started directly with the user turn. With nothing establishing that its tools
really execute, `qwen2.5:7b-instruct` falls back on its generic
chat-assistant persona and treats the tool result as hypothetical.

**Fix:** Added `_SYSTEM_PROMPT` in `src/assistant/llm.py`, stating that the
tools are real and already executed, that a tool result is an accomplished
fact to report in one short sentence, and that it should never mention which
model it is. Measured after: "open claude" 3/3 correct, "open spotify" 3/3
correct, and re-verified through the real `llm.run()` (not just a replay)
along with `get_current_time` and a no-tool arithmetic question, which were
unaffected. Answers also got noticeably shorter, which suits reading them
aloud later.

**Lesson, again:** the same one this log keeps recording — one passing test
proves very little. "Open Claude" had never been tried before this; the
Phase 2 verification used other apps and happened to land on the 1-in-3 that
worked.

---

## Two mics on screen at once after clicking Confirm (Phase 4b)

**Symptom:** Right after clicking **Confirm**, the card showed *two* mic
glyphs stacked — an orange (gate-coloured) one at the top and a grey
(processing-coloured) one below it — plus a leftover fragment of the confirm
text and the Cancel/Confirm buttons still sitting there. Tyson: *"I don't
know why there are two mic buttons. It just doesn't look quality."*

**Root cause:** The window wasn't shrinking when the body panel hid.
Reproduced and measured: the widget stayed `512x281` after
`body.setVisible(False)`, exactly its confirm-state height. Because the
window has `WA_TranslucentBackground`, the region the panel used to occupy
was never repainted, so the *old* confirm frame's pixels stayed on screen
while the new compact row painted over the top — hence two mics. Qt won't
shrink a top-level window to its `sizeHint` on its own.

**Fix:** `outer.setSizeConstraint(QLayout.SetFixedSize)` on the overlay's
outer layout, so the window tracks its content exactly — growing when a panel
appears and, critically, shrinking when it goes. The fixed width moved from
the window to the card (`card.setFixedWidth`) so the constraint has a stable
width to work from, and `_place()` now calls `layout().activate()` before
reading `height()`, since otherwise it can position using the *previous*
state's height. Verified: 262 → 132 on the transition, and the artifact is
gone from the screenshot.

---

## The overlay had no loading state after Confirm (Phase 4b)

**Symptom:** Clicking **Confirm** on a calendar write left the confirm panel
on screen, buttons and all, completely unchanged for 30-60 seconds. Tyson:
*"I don't actually know if it's working or not. It's just stale. And then
after it finishes, it gives me the green line."*

**Root cause:** Answering the gate unblocks the worker thread, which then
goes straight into a headless Claude call — but nothing told the overlay to
change state, so it kept showing the panel until `show_response()` fired at
the very end.

**Fix:** `Overlay._answer()` now calls `show_processing()` immediately after
invoking the answer callback, so the shimmer runs for the whole tool call.
In the tkinter version this had to be deferred via `after(0, ...)` because
the handler was deleting the canvas items it was running inside; on Qt it can
be called directly. Verified: state is `processing` 200ms after the click and
still `processing` while the tool runs.

---

## Overlay was rewritten from tkinter to Qt (Phase 4b)

**Symptom:** Two rounds of visual fixes to the tkinter overlay still left
Tyson saying *"I still hate the UI, it looks low quality."* Fair — see the
entry below for the first round.

**Root cause:** A framework ceiling, not a tuning problem. tkinter cannot do
drop shadows, true rounded window corners, letter-spacing, hover transitions,
or text rendering anywhere near a browser's. Everything the approved mockup
depended on visually was in the set tkinter can't express.

**Fix:** Rewrote the UI layer on **PySide6 (Qt)** — a new ~100MB dependency,
flagged before installing per CLAUDE.md. The card is a stylesheet-styled
`QFrame` with `border-radius`, a real `QGraphicsDropShadowEffect`, and proper
hover/pressed button states; only the mic + waveform row is still
hand-painted, now with an antialiased `QPainter`. `theme.py` became a Qt
stylesheet, `bridge.py` swapped `root.after(0, ...)` for a Qt signal with
`Qt.QueuedConnection`, `main.py` swapped `tk.Tk`/`mainloop()` for
`QApplication`/`app.exec()`, and `response_window.py` became a Qt window.
`tools.py`, `llm.py`, and the confirm mechanism's *design* were untouched.

**Gotcha found while testing:** `QTimer.singleShot()` called from a worker
thread silently never fires — there's no event loop on that thread. This is
exactly what `UiBridge.post()` is for, and it's the Qt equivalent of the
tkinter rule that you may not touch a widget off the GUI thread. It bit the
test harness, not the app (which always goes through the bridge), but it's
an easy mistake to repeat.

**Verified:** every state screenshotted and reviewed; confirm round-trip
(worker thread blocking on `threading.Event` while `app.exec()` runs on the
main thread) correct for Confirm → `True` and Cancel → `False`; the
post-confirm loading state; open-in-window spawning the subprocess and
dismissing the card; the response window subprocess; and `main.py` starting
cleanly with the hotkey registered.

---

## Overlay panels looked nothing like the approved design (Phase 4b, tkinter era)

**Symptom:** The first working overlay rendered its response/confirm panels as
grey Tk widgets under the styled pill — tiny unrecognisable mic glyph, cramped
text, a default 1990s-looking button. Tyson's words: *"the graphic for the
answer is really bad… the mic you can barely tell is a mic."*

**Root cause:** The panels embedded real `tk.Frame`/`Label`/`Button` widgets
into the canvas. Tk widgets can't do rounded corners, exact hover colours, or
fine padding control, so no amount of configuration was going to make them
match the design. The mic glyph was separately just drawn far too small
(~11px across) to read at a glance.

**Fix:** Everything is now drawn on the single canvas — including body text
(`create_text` with `width=` for wrapping) and buttons (a rounded rect + a
centred text item sharing a tag, with `tag_bind` for click and hover). Hit
testing becomes our job rather than Tk's, which is a fair trade for two
buttons. Also: pill widened 300 → 420px, mic glyph redrawn about 1.7x larger
with a proper cradle arc and base, and real type scale/padding.

**Verified** by screenshotting every state and reviewing them, rather than
assuming — and the canvas buttons were re-tested for real clicks
(`event_generate('<Button-1>')` routed through Tk's own hit-testing), since
the previous `.invoke()`-based test no longer applied once they stopped being
Button widgets.

**Still true, and worth knowing:** Tk cannot do drop shadows, true rounded
*window* corners (the transparent-colour trick approximates it), letter
spacing, or a browser's font rendering. The overlay is much closer to the
design now but will never be pixel-identical to the HTML mockup.

---

## `notion_search` intermittently reports an internal Notion timeout (Phase 4)

**Symptom:** Live two-way test (direct `tools.notion_search()` call, then three
prompts through the real `llm.run()` loop) found 2 of 4 calls came back with
Claude's own natural-language explanation that the Notion search timed out
("It seems that the search in Notion timed out..."), instead of an answer.
The other 2 — including the identical roadmap-lookup query, called directly —
succeeded and returned correct, detailed answers.

**Not a Python-level timeout:** every call exited 0 within
`timeout_seconds` (120s). `_run_headless_claude()`'s own timeout message
("... timed out after Ns") never appeared - Claude's headless session
returned a normal answer, and that answer just happened to report a stall on
the Notion side (workspace-wide `notion-search` calls, specifically; the
`notion-list-recent-pages` query succeeded both times it was tried).

**Root cause:** Not investigated further - could be Notion API-side latency,
rate limiting from four connector calls in quick succession during the test,
or the workspace being large enough that a full-text search occasionally
doesn't return in time. No code defect found on this project's side.

**Fix:** None yet - same class of finding as the `open_app`/tool-calling
non-determinism lesson elsewhere in this log: one passing test proves very
little, and this one is intermittent rather than reliably broken. Left as-is
for now since the tool does work most of the time and degrades to a spoken
"it timed out, try again" rather than a crash or wrong answer.

**Status: usable but flaky.** If this keeps recurring in real use, consider
(a) bumping `notion_search`'s `timeout_seconds` further, or (b) adding a
one-shot retry instruction to the prompt (same shape as `web_search`'s
`_FRESHNESS_INSTRUCTION` / `create_calendar_event`'s
`_NO_DUPLICATE_INSTRUCTION` - telling Claude explicitly to retry once on an
internal tool timeout before giving up, since it doesn't do so on its own).

---

## `create_calendar_event` created duplicate events (Phase 4)

**Symptom:** Asking to add "work from 5 to 9 on Wednesday and Thursday"
created **four** calendar events instead of two.

**Investigation:** The console log showed only one `Tool call:
create_calendar_event(...)` line and one confirmation prompt (`y` typed
once, correctly) — so this wasn't `llm.py`'s dispatch loop calling the tool
twice, and it wasn't the double-`y` typing that seemed suspicious at first
either (the user thought the prompt hadn't registered and retyped `y`, but by
the time that happened the single `_confirm_yes_no()` call had already
returned and the ~4-minute headless call was already running — that second
keystroke went nowhere). The real cause: the headless Claude session itself
invoked the Calendar MCP's `create_event` tool twice per day within that one
`-p` call.

**Fix:** Added `_NO_DUPLICATE_INSTRUCTION` to `create_calendar_event`'s prompt
in `src/assistant/tools.py`, telling Claude explicitly to create each distinct
event exactly once and never retry within a request. Same fix shape as the
`web_search` freshness bug below — granting a tool doesn't limit how many
times Claude chooses to use it, only telling it does.

**Status: not yet re-verified live.** Retesting would create more real
events, so this hasn't been confirmed against a real write since the fix
landed. Do a real spoken "create an event" test before trusting it, and clean
up the 2 duplicate "Work" events already sitting on Aug 19/20 if that hasn't
happened yet.

---

## `drive_search` — Ollama wouldn't reliably call it (Phase 4)

**Symptom:** Feeding real prompts through `llm.run()` (not just calling the
Python function directly) found Ollama skipped calling `drive_search` for
"what is the most recent file in my drive" and the same phrase with "Google
Drive" spelled out — twice in a row, it answered "I don't have access"
instead. "Search my drive for my resume" *did* trigger it correctly.

**Root cause:** Same class of non-determinism as the `open_app` bug below —
`qwen2.5:7b-instruct` doesn't reliably map every reasonable phrasing to the
right tool call, and "list the most recent X" phrasing specifically didn't
land.

**Fix:** None attempted — removed instead. Tuning the schema wording to fix
this would have been the standard move (see the `open_app` bug below for that
approach working), but Drive search wasn't judged useful enough day-to-day to
be worth the investment. Removed from `tools.py`, `llm.py`'s dispatch table,
and `config/default_config.json`. Same judgment already made about
`search_files` in Phase 2.

---

## `web_search` — stale weather data (Phase 3)

**Symptom:** A real test asking for NYC weather at ~5am got back an 83°F
reading — actually a cached afternoon snippet, not the current temperature.

**Root cause:** `--allowedTools "WebSearch"` alone returns cached
search-engine snippets. Granting `WebFetch` too wasn't enough by itself — left
to its own judgement, Claude still defaults to the cheaper snippet-only path
unless told otherwise.

**Fix:** Added `WebFetch` to `allowed_tools`, plus `_FRESHNESS_INSTRUCTION`
appended to the query telling it to verify time-sensitive answers with a live
page fetch. Verified 3/3 after the fix. Cost: ~30-60s per call instead of
~15-20s, since it's genuinely cross-checking instead of trusting the first
snippet.

---

## `web_search` — a newline silently broke `--allowedTools` (Phase 3)

**Symptom:** Found while fixing the bug above — joining
`_FRESHNESS_INSTRUCTION` onto the query with `"\n\n"` made the CLI claim it
had *no* search permission at all, even though `--allowedTools` was set
correctly.

**Root cause:** A Windows-specific argument-passing quirk: the multi-line
argument silently breaks when it passes through `claude.CMD` (an npm
batch-script wrapper) via Python's `subprocess.run()`. The identical
multi-line text worked fine typed directly into a shell — this is specific to
how Python builds the Windows command line for a list of arguments through a
`.CMD` wrapper, not a Claude Code bug.

**Fix:** Keep any appended instruction on a single line. This constraint now
applies to every tool that shells out via `_run_headless_claude()` — see
`docs/CODEBASE.md`'s `web_search` section.

---

## `main.py` had no single-instance guard (Phase 3)

**Symptom:** Two copies of the app were accidentally left running
simultaneously during testing. Windows' hotkey hook lets multiple processes
register the same key, so one hold-to-talk triggered both — concurrent GPU
transcriptions and concurrent `web_search` calls competing for CPU/network.
Almost certainly why a search "took extremely long" once.

**Fix:** Ported `echo-type`'s `_acquire_single_instance()` pattern: a named
Windows mutex (`Dawna_SingleInstance`) checked at startup via
`kernel32.CreateMutexW`. A second launch sees `ERROR_ALREADY_EXISTS`, logs a
warning, and exits before touching the GPU, mic, or hotkey hook. Verified: ran
two processes back-to-back, first got `already_running: False`, second got
`True`.

---

## `open_app` substituted the wrong app (Phase 2)

**Symptom:** Asking to open an app that wasn't in the allowlist (e.g. asking
for Discord) made the model substitute a *different*, allowlisted app (VS
Code or Claude) instead of reporting it as unavailable — in 9 of 15 measured
attempts.

**Root cause:** The schema's parameter description said `"Must be one of:
<list>"`. The model read that as an instruction to always pick something from
the list, rather than a constraint on what would actually be launched.

**Fix:** Changed the wording to explicitly say "do NOT substitute a different
app... pass their name through anyway and the tool will report it as
unavailable." Dropped to 0 of 15 with no loss in recognizing apps that
actually are installed. No `"enum"` in the schema either, for the same
reason — it pressures the model toward the listed values without Ollama
actually enforcing it. The hard guarantee was always in `open_app()` itself,
which can only ever launch a command already written in config — this was a
*behavioral* guardrail bug, not a security one.

**Lesson that generalizes:** tool-calling is non-deterministic. This bug (and
`search_files`'s below) were only caught by repeating the same prompt multiple
times — one passing test proves very little.

---

## `search_files` pointed at an empty folder (Phase 2)

**Symptom:** Searches came back empty even for files that definitely existed.

**Root cause:** Scoped to `C:\Users\tyson\Documents`, which is an empty local
stub — OneDrive had redirected the real Documents folder elsewhere.

**Fix:** Repointed `search_files.roots` in config to the actual OneDrive
paths (`OneDrive\Desktop`, `OneDrive\Documents`) plus `Downloads`.
