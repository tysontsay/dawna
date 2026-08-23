"""Measure how long each of Dawna's tools actually takes.

Run from the repo root:

    .venv\\Scripts\\python.exe scripts\\benchmark_tools.py                 # free + safe
    .venv\\Scripts\\python.exe scripts\\benchmark_tools.py --trials 7
    .venv\\Scripts\\python.exe scripts\\benchmark_tools.py --tier windows
    .venv\\Scripts\\python.exe scripts\\benchmark_tools.py --tier paid --yes-spend
    .venv\\Scripts\\python.exe scripts\\benchmark_tools.py --end-to-end     # needs Ollama

Writes `docs/BENCHMARKS.md` and `docs/benchmarks.json` (the raw trials, so a
later run can be diffed against this one rather than argued about).

## Why this is tiered instead of just running everything

Three of Dawna's tools shell out to the Claude Code CLI, and every trial is a
real call. On this machine that is **not** billed in dollars - per-token billing
is disabled, so the CLI runs on Tyson's subscription and each call consumes
**session quota**, the same pool his own interactive Claude Code sessions draw
from. That is arguably a worse thing to spend without asking than money: running
out is a hard stop mid-task, not a line on a bill. So the tier still needs
`--yes-spend`, and the estimate is in calls and wall time rather than dollars.

Others have **side effects that are not undoable by a benchmark**: `open_app`
launches applications, `split_screen` moves real windows, `open_file` opens
whatever the file's default program is, and the calendar write tools create and
delete events on a real calendar. Those are opt-in (`--tier windows`), and the
calendar write tools are **excluded entirely** - benchmarking a tool whose whole
job is to mutate a real calendar is not a thing this script should do. Time them
by hand against a disposable event if you need the number.

File management IS benchmarked, but inside a temporary directory with a fake
config, exactly like `scripts/check_file_management.py`.

## Why every trial records what HAPPENED, not just how long

CLAUDE.md's standing rule: *tool-calling is non-deterministic, one passing test
proves very little, and you check what happened rather than only how long it
took.* A tool that fails instantly looks fantastic on a latency chart. So each
trial stores a one-line summary of the result and an `ok` flag, and the report
prints correctness beside the timings. **A fast number next to "0/5 ok" is a
broken tool, not a quick one.**

## Two different numbers

`--end-to-end` measures something different from the default. The default times
the Python function. End-to-end goes through `llm.run()` with a spoken-style
question and measures what Tyson actually waits for - including the local model
deciding which tool to call, and whether it picked the right one. That number is
the honest one for "how fast does Dawna feel", and it is the one that varies.
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from assistant import tools  # noqa: E402

CFG = json.loads((ROOT / "config" / "default_config.json").read_text(encoding="utf-8"))

# The headless-Claude tools and roughly how long each call takes (docs/BUGS.md,
# 2026-08-20). Used only to tell the user what a --tier paid run will cost before
# it starts. Deliberately NOT in dollars: this CLI runs on a subscription with
# per-token billing disabled, so the currency is session quota, not money.
SECONDS_PER_CALL = {
    "web_search": 24.8,
    "gmail_search": 22.6,
    "notion_search": 18.3,
}


@dataclass
class Trial:
    seconds: float
    ok: bool
    detail: str


@dataclass
class Result:
    tool: str
    tier: str
    what: str
    trials: list[Trial] = field(default_factory=list)
    skipped: str = ""

    @property
    def times(self) -> list[float]:
        return [t.seconds for t in self.trials]

    @property
    def passed(self) -> int:
        return sum(1 for t in self.trials if t.ok)

    def summary(self) -> str:
        if self.skipped:
            return f"skipped - {self.skipped}"
        if not self.trials:
            return "no trials"
        times = sorted(self.times)
        return (
            f"{times[0]:.3f}-{times[-1]:.3f}s "
            f"(median {statistics.median(times):.3f}s, n={len(times)}, "
            f"{self.passed}/{len(times)} ok)"
        )


def run(result: Result, call, trials: int, verify=None) -> Result:
    """Time `call` `trials` times, recording what each attempt actually did.

    `verify` turns the return value into (ok, one-line detail). Without it a
    call that merely didn't raise counts as ok - which is exactly the trap this
    script's docstring warns about, so every entry below passes one.
    """
    for _ in range(trials):
        started = time.perf_counter()
        try:
            value = call()
            elapsed = time.perf_counter() - started
            ok, detail = verify(value) if verify else (True, str(value)[:80])
        except Exception as exc:  # noqa: BLE001 - a crash is a result, not a stop
            elapsed = time.perf_counter() - started
            ok, detail = False, f"{type(exc).__name__}: {exc}"[:120]
        result.trials.append(Trial(round(elapsed, 4), ok, detail.replace("\n", " ")[:120]))
        print(f"    {elapsed:7.3f}s  {'ok  ' if ok else 'FAIL'}  {detail[:70]}")
    return result


def nonempty(value) -> tuple[bool, str]:
    text = str(value).strip()
    return bool(text), text[:80]


# --- the tiers -------------------------------------------------------------


def tier_local(trials: int) -> list[Result]:
    """Pure local work. No network, no money, no side effects."""
    results = []

    r = Result("get_current_time", "local", "format the current date/time")
    results.append(run(r, lambda: tools.get_current_time(), trials, nonempty))

    # The real configured roots, because the whole point of this number is how
    # long a scan of Tyson's ACTUAL folders takes. A hit and a miss are timed
    # separately: a miss is the worst case, since it cannot stop early.
    # The verifiers are deliberately opposite assertions rather than "did it
    # return something". CLAUDE.md: a tool reporting that NOTHING exists
    # deserves extra suspicion - so the hit case must not report a miss, and
    # the miss case must actually say so rather than inventing a result.
    r = Result("search_files", "local", "search real roots, term that exists")
    results.append(run(
        r, lambda: tools.search_files("pdf", CFG), trials,
        lambda v: ("no files matching" not in str(v).lower(), str(v)[:80]),
    ))
    r = Result("search_files", "local", "search real roots, term that does NOT exist")
    results.append(run(
        r, lambda: tools.search_files("zzzznotarealfilename", CFG), trials,
        lambda v: ("no files matching" in str(v).lower(), str(v)[:80]),
    ))
    return results


def tier_sandboxed(trials: int) -> list[Result]:
    """File management, against a throwaway directory tree.

    Same arrangement as scripts/check_file_management.py - a fake config whose
    managed root is a temp dir - so these are real calls doing real filesystem
    work, but never to anything Tyson owns.
    """
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        sandbox = Path(tmp).resolve()
        managed = sandbox / "managed"
        quarantine = sandbox / "review"
        managed.mkdir(parents=True)
        quarantine.mkdir(parents=True)

        cfg = json.loads(json.dumps(CFG))
        cfg["tools"]["manage_files"]["roots"] = [str(managed)]
        # tools.quarantine.folder, NOT a key under manage_files - see
        # tools._quarantine_folder(). delete_file moves here instead of
        # deleting; without it the tool raises rather than being slow.
        cfg["tools"]["quarantine"] = {"folder": str(quarantine)}
        cfg["tools"]["search_files"]["roots"] = [str(managed)]

        yes = lambda _message: True

        def fresh(name: str) -> Path:
            path = managed / name
            path.write_text("benchmark", encoding="utf-8")
            return path

        counter = {"n": 0}

        # ABSOLUTE paths. A bare "src1.txt" resolves against the process's
        # working directory, not the managed root, so every call was refused -
        # and `nonempty` happily called each refusal a pass. That is precisely
        # the failure this script's docstring warns about, caught by its own
        # harness on the first run: the verifiers below now assert the
        # operation actually HAPPENED, not merely that something came back.
        def rename_once():
            counter["n"] += 1
            n = counter["n"]
            fresh(f"src{n}.txt")
            return tools.rename_file(
                str(managed / f"src{n}.txt"), f"dst{n}.txt", cfg, confirm=yes
            )

        def delete_once():
            counter["n"] += 1
            n = counter["n"]
            fresh(f"gone{n}.txt")
            return tools.delete_file(
                str(managed / f"gone{n}.txt"), cfg, confirm=yes
            )

        def did(word):
            return lambda v: (str(v).lower().startswith(word), str(v)[:80])

        r = Result("rename_file", "sandboxed", "rename a file in a temp root")
        results.append(run(r, rename_once, trials, did("renamed")))

        r = Result("delete_file", "sandboxed", "move a file to quarantine")
        results.append(run(r, delete_once, trials, did("moved")))

        (managed / "sub").mkdir(exist_ok=True)

        def move_once():
            counter["n"] += 1
            n = counter["n"]
            fresh(f"mv{n}.txt")
            return tools.move_file(
                str(managed / f"mv{n}.txt"), str(managed / "sub"), cfg, confirm=yes
            )

        r = Result("move_file", "sandboxed", "move a file into a subfolder")
        results.append(run(r, move_once, trials, did("moved")))

        # The refusal path is worth timing separately: it is the one that runs
        # on every attempt to touch something outside the allowed roots, and it
        # must be cheap enough that it is never tempting to skip.
        r = Result("rename_file", "sandboxed", "REFUSE a path outside the roots")
        results.append(run(
            r,
            lambda: tools.rename_file("../escape.txt", "x.txt", cfg, confirm=yes),
            trials,
            lambda v: ("outside" in str(v).lower(), str(v)[:80]),
        ))
    return results


def tier_calendar(trials: int) -> list[Result]:
    """The direct Google Calendar API path. Free, but needs authorisation."""
    from assistant import calendar_cache, google_calendar

    results = []
    if not google_calendar.enabled(CFG):
        return [Result("calendar_events", "calendar", "direct API",
                       skipped="google_api.enabled is false")]
    if not (ROOT / "token.json").exists():
        return [Result("calendar_events", "calendar", "direct API",
                       skipped="not authorised - run scripts/google_calendar_auth.py")]

    # The cache would answer instantly and measure nothing, so it is bypassed:
    # the number wanted here is what a real lookup costs.
    calendar_cache.install(None)

    # The FIRST call is genuinely different and worth its own row: it builds the
    # API client, refreshes the token if needed, and reads the calendar's time
    # zone and calendar list. Every later call reuses all of that. Folding it
    # into the steady-state rows just showed up as a mystery outlier, so it is
    # measured once, deliberately, and the client is warm from here on.
    google_calendar.reset()
    r = Result("calendar_events", "calendar",
               "FIRST call after startup (builds client, reads timezone + calendar list)")
    results.append(run(
        r, lambda: tools.calendar_events("what's on my calendar tomorrow", CFG), 1,
        lambda v: ("not authorised" not in str(v), str(v).splitlines()[0][:80]),
    ))

    for label, query in [
        ("one day (tomorrow)", "what's on my calendar tomorrow"),
        ("a week", "what's on my calendar next week"),
        ("no date given (default horizon)", "do I have any meetings"),
    ]:
        r = Result("calendar_events", "calendar", label)
        results.append(run(
            r, lambda q=query: tools.calendar_events(q, CFG), trials,
            lambda v: ("not authorised" not in str(v) and "refused" not in str(v),
                       str(v).splitlines()[0][:80]),
        ))
    return results


def tier_windows(trials: int) -> list[Result]:
    """Tools that open real windows. Opt-in, and deliberately few trials."""
    results = []
    r = Result("open_app", "windows", "launch calculator (a real window opens)")
    results.append(run(
        r, lambda: tools.open_app("calculator", CFG), trials, nonempty
    ))
    r = Result("split_screen", "windows", "tile two real windows")
    results.append(run(
        r, lambda: tools.split_screen("calculator", "explorer", CFG), trials, nonempty
    ))
    return results


def tier_paid(trials: int) -> list[Result]:
    """The headless-Claude connector tools. Every trial costs real money."""
    results = []
    for tool, query in [
        ("web_search", "what is the capital of France"),
        ("gmail_search", "unread emails from today"),
        ("notion_search", "my project roadmap"),
    ]:
        function = getattr(tools, tool)
        r = Result(tool, "paid", f"headless Claude: {query!r}")
        results.append(run(
            r, lambda f=function, q=query: f(q, CFG), trials,
            lambda v: ("failed" not in str(v)[:40].lower()
                       and "timed out" not in str(v).lower(),
                       str(v).splitlines()[0][:80]),
        ))
    return results


def tier_end_to_end(trials: int) -> list[Result]:
    """The whole `llm.run()` path - what Tyson actually waits for.

    This is the only tier where the number genuinely varies run to run, because
    the local model decides which tool to call. So the trial records WHICH tool
    fired, and a trial that answered without calling the expected tool counts as
    a failure no matter how fast it was.
    """
    from assistant import llm, ollama_client

    results = []
    try:
        ollama_client.get_client(CFG).list()
    except Exception as exc:  # noqa: BLE001
        return [Result("(all)", "end-to-end", "via llm.run()",
                       skipped=f"Ollama unreachable: {type(exc).__name__}")]

    for expected, question in [
        ("get_current_time", "what time is it"),
        ("calendar_events", "what's on my calendar tomorrow"),
        ("search_files", "find my pdf files"),
        # Arithmetic on purpose. The point is to check Dawna does NOT reach for
        # a tool when she already knows the answer - but a factual question
        # ("capital of France") can plausibly trigger a real web_search, which
        # is a paid Claude call. A sum cannot reasonably need one.
        (None, "what is twelve times twelve"),
    ]:
        label = f"{question!r} (expects {expected or 'no tool'})"
        r = Result(expected or "(no tool)", "end-to-end", label)

        def once(q=question, want=expected):
            called: list[str] = []
            answer = llm.run(
                q, CFG, confirm=lambda _m: False,
                on_tool=called.append,
            )
            return {"answer": answer, "called": called, "want": want}

        results.append(run(
            r, once, trials,
            lambda v: (
                (v["called"][0] if v["called"] else None) == v["want"],
                f"called={v['called'] or 'none'} :: {str(v['answer'])[:50]}",
            ),
        ))
    return results


TIERS = {
    "local": tier_local,
    "sandboxed": tier_sandboxed,
    "calendar": tier_calendar,
    "windows": tier_windows,
    "paid": tier_paid,
}


# --- reporting -------------------------------------------------------------


def write_report(results: list[Result], trials: int, note: str) -> None:
    lines = [
        "# Tool runtime benchmarks",
        "",
        "Generated by `scripts/benchmark_tools.py`. Re-run it rather than editing",
        "this file by hand.",
        "",
        f"- **Generated:** {time.strftime('%Y-%m-%d %H:%M')}",
        f"- **Trials per entry:** {trials} (unless noted)",
        f"- **Machine:** RTX 3060 12GB compute card, Ollama `{CFG['llm']['model']}`",
        "",
        note,
        "",
        "**Read the `ok` column first.** A tool that fails instantly looks fast.",
        "A range next to `0/5 ok` is a broken tool, not a quick one.",
        "",
        "| Tool | Tier | What was measured | Range | Median | Trials | ok |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        if r.skipped:
            lines.append(
                f"| `{r.tool}` | {r.tier} | {r.what} | — | — | 0 | skipped: {r.skipped} |"
            )
            continue
        times = sorted(r.times)
        lines.append(
            f"| `{r.tool}` | {r.tier} | {r.what} | "
            f"{times[0]:.3f}–{times[-1]:.3f}s | {statistics.median(times):.3f}s | "
            f"{len(times)} | {r.passed}/{len(times)} |"
        )
    lines += [
        "",
        "## Previously measured, not re-run here",
        "",
        "The headless-Claude connector tools cost real money per call, so these",
        "are the numbers from the 2026-08-20 model pass (docs/BUGS.md), **3",
        "sequential trials each through the real tool functions**. Re-run them",
        "with `--tier paid --yes-spend`.",
        "",
        "| Tool | Model | Range | Median | Trials | Correct |",
        "|---|---|---|---|---|---|",
        "| `notion_search` | sonnet | — | 18.3s | 3 | 3/3 |",
        "| `calendar_events` (headless path) | haiku | — | 19.4s | 3 | 3/3 |",
        "| `gmail_search` | sonnet | 21.1–26.2s | 22.6s | 3 | 3/3 |",
        "| `web_search` | sonnet | 23.3–31.9s | 24.8s | 3 | 3/3 |",
        "",
        "`web_search` has a real but uncommon tail: one trial in six took 94.2s,",
        "which is why its timeout is 120s rather than 90s.",
        "",
        "## Never measured, and why",
        "",
        "| Tool | Why |",
        "|---|---|",
        "| `create_calendar_event` | Writes a real event. Needs a disposable test event. |",
        "| `delete_calendar_event` | Deletes a real event. Only ever exercised through the confirmation-*decline* path. |",
        "| `open_file` | Launches whatever the file's default program is. |",
        "| `add_vault_note` | Writes to the real memory vault, and needs Ollama for the embedding. |",
        "| `reset_memory` | Clears a dict. Not a latency question. |",
        "",
        "## Opt-in tiers, not run by default",
        "",
        "| Tool | Tier | Why it is opt-in |",
        "|---|---|---|",
        "| `open_app` | `--tier windows` | Launches a real application window. |",
        "| `split_screen` | `--tier windows` | Moves and resizes real windows. |",
        "| `web_search`, `gmail_search`, `notion_search` | `--tier paid --yes-spend` | Each trial is a real Claude CLI call costing money. |",
        "",
        "## Raw trials",
        "",
        "Every individual timing is in `docs/benchmarks.json`, so a later run can be",
        "diffed against this one instead of argued about.",
        "",
    ]
    (ROOT / "docs" / "BENCHMARKS.md").write_text("\n".join(lines), encoding="utf-8")
    (ROOT / "docs" / "benchmarks.json").write_text(
        json.dumps(
            {"generated": time.strftime("%Y-%m-%d %H:%M"), "trials": trials,
             "results": [asdict(r) for r in results]},
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument(
        "--tier", action="append", default=None,
        choices=sorted(TIERS) + ["all"],
        help="repeatable; default is local+sandboxed+calendar (free, no side effects)",
    )
    parser.add_argument("--end-to-end", action="store_true",
                        help="also measure the full llm.run() path (needs Ollama)")
    parser.add_argument("--yes-spend", action="store_true",
                        help="required for --tier paid; those tools cost real money")
    args = parser.parse_args()

    chosen = args.tier or ["local", "sandboxed", "calendar"]
    if "all" in chosen:
        chosen = list(TIERS)

    if "paid" in chosen:
        calls = args.trials * len(SECONDS_PER_CALL)
        minutes = args.trials * sum(SECONDS_PER_CALL.values()) / 60
        if not args.yes_spend:
            print(f"--tier paid makes {calls} real Claude CLI calls (~{minutes:.0f} "
                  "min), charged against your session quota rather than money. "
                  "Re-run with --yes-spend to allow it.")
            return 1
        print(f"Paid tier enabled - {calls} calls, ~{minutes:.0f} min of session quota.\n")

    if shutil.which(CFG["tools"]["web_search"]["cli"]) is None and "paid" in chosen:
        print("The Claude CLI is not on PATH; the paid tier cannot run.")
        return 1

    results: list[Result] = []
    for tier in chosen:
        print(f"\n=== {tier} ===")
        for result in TIERS[tier](args.trials):
            if result.skipped:
                print(f"  {result.tool} - SKIPPED: {result.skipped}")
            else:
                print(f"  {result.tool}: {result.what}")
            results.append(result)

    if args.end_to_end:
        print("\n=== end-to-end (llm.run) ===")
        for result in tier_end_to_end(args.trials):
            print(f"  {result.tool}: {result.what}")
            results.append(result)

    note = f"- **Tiers run:** {', '.join(chosen)}"
    if args.end_to_end:
        note += ", end-to-end"
    write_report(results, args.trials, note)

    print("\n--- summary ---")
    for r in results:
        print(f"{r.tool:24} {r.what[:38]:38} {r.summary()}")
    print(f"\nWrote {ROOT / 'docs' / 'BENCHMARKS.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
