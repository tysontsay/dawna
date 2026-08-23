"""Guard: no headless tool may ever run on Opus.

Tyson's standing instruction is to never use Opus. The way it gets used is not
a deliberate choice - it's an OMISSION: leave `--model` off the command and the
Claude CLI silently falls through to the signed-in account's default, which on
this machine is Opus 5. That is exactly how four tools stayed on Opus after the
first pass of the latency fix.

So this checks the built command line itself rather than the config file: it
monkeypatches subprocess.run to capture argv without ever launching the CLI, so
this runs offline in about a second and needs no GPU, no Ollama and no network.
"""
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from assistant import tools  # noqa: E402

_RAW = json.loads(
    (pathlib.Path(__file__).resolve().parents[1] / "config" / "default_config.json")
    .read_text(encoding="utf-8")
)


def _without_google_api(cfg: dict) -> dict:
    """A copy of the config with the direct Calendar API turned off.

    calendar_events prefers a direct REST call now and only shells out to the
    Claude CLI as a fallback, so with the API enabled there is no command line
    to inspect. The fallback is still reachable - a network failure, or the API
    switched off - and it is still capable of reaching Opus by omission, so it
    is still exactly what this guard exists to check.
    """
    copy = json.loads(json.dumps(cfg))
    copy["tools"]["calendar_events"].setdefault("google_api", {})["enabled"] = False
    return copy


CFG = _without_google_api(_RAW)

# Every tool that shells out, with a call that reaches _run_headless_claude.
# The two write tools get a confirm that says yes - the point is to inspect the
# command they BUILD, and subprocess.run is stubbed, so nothing is ever created
# or deleted.
YES = lambda _message: True
CALLS = {
    "web_search":            lambda: tools.web_search("test", CFG),
    "calendar_events":       lambda: tools.calendar_events("test", CFG),
    "gmail_search":          lambda: tools.gmail_search("test", CFG),
    "notion_search":         lambda: tools.notion_search("test", CFG),
    "create_calendar_event": lambda: tools.create_calendar_event("test", CFG, confirm=YES),
    "delete_calendar_event": lambda: tools.delete_calendar_event("test", CFG, confirm=YES),
}


class _FakeCompleted:
    returncode = 0
    stdout = "stubbed"
    stderr = ""


def _capture(monkey_target=subprocess):
    """Run every tool with subprocess.run stubbed out, returning {tool: argv}."""
    seen = {}
    real = monkey_target.run

    def fake_run(command, *a, **k):
        seen["argv"] = list(command)
        return _FakeCompleted()

    captured = {}
    monkey_target.run = fake_run
    try:
        for name, call in CALLS.items():
            seen.clear()
            call()
            captured[name] = seen.get("argv", [])
    finally:
        monkey_target.run = real
    return captured


def main() -> int:
    # tools.py calls subprocess.run through its own module reference.
    argvs = _capture(tools.subprocess)
    failures = []

    print("--- every headless tool passes an explicit --model ---")
    for name, argv in sorted(argvs.items()):
        if "--model" not in argv:
            failures.append(f"{name}: no --model in command (would fall through to the account default)")
            print(f"FAIL {name}: no --model")
            continue
        model = argv[argv.index("--model") + 1]
        if "opus" in model.lower():
            failures.append(f"{name}: runs on {model!r}")
            print(f"FAIL {name}: {model}")
        else:
            print(f"ok   {name:24} --model {model}")

    # Per-tool cli_flags are a measured latency win (docs/BUGS.md), and they are
    # easy to lose silently in a refactor - the tool keeps working, just ~1.5s
    # slower per call, with nothing failing to point at.
    print("\n--- per-tool cli_flags reach the command line ---")
    for name, expected in [
        ("web_search", ["--strict-mcp-config", "--no-session-persistence"]),
    ]:
        argv = argvs[name]
        missing = [flag for flag in expected if flag not in argv]
        if missing:
            failures.append(f"{name}: cli_flags missing from command: {missing}")
            print(f"FAIL {name}: missing {missing}")
        else:
            print(f"ok   {name:24} {' '.join(expected)}")
    # The connector tools must NOT get --strict-mcp-config: it would load no MCP
    # servers at all, and theirs is the only tool they have.
    for name in ("gmail_search", "notion_search"):
        if "--strict-mcp-config" in argvs[name]:
            failures.append(f"{name}: --strict-mcp-config would remove its own MCP server")
            print(f"FAIL {name}: --strict-mcp-config would break it")
        else:
            print(f"ok   {name:24} keeps its MCP servers")

    print("\n--- the Python-level default is itself not Opus ---")
    if "opus" in tools.DEFAULT_HEADLESS_MODEL.lower():
        failures.append(f"DEFAULT_HEADLESS_MODEL is {tools.DEFAULT_HEADLESS_MODEL!r}")
        print(f"FAIL DEFAULT_HEADLESS_MODEL = {tools.DEFAULT_HEADLESS_MODEL}")
    else:
        print(f"ok   DEFAULT_HEADLESS_MODEL = {tools.DEFAULT_HEADLESS_MODEL}")

    # The real regression risk: a NEW tool, or a config block with the key
    # dropped. Both must still be safe.
    print("\n--- a tool whose config omits 'model' still cannot reach Opus ---")
    stripped = json.loads(json.dumps(CFG))
    for block in stripped["tools"].values():
        if isinstance(block, dict):
            block.pop("model", None)
    argv = []

    def fake_run(command, *a, **k):
        argv.extend(command)
        return _FakeCompleted()

    real = tools.subprocess.run
    tools.subprocess.run = fake_run
    try:
        tools.calendar_events("test", stripped)
    finally:
        tools.subprocess.run = real
    if "--model" in argv and "opus" not in argv[argv.index("--model") + 1].lower():
        print(f"ok   falls back to --model {argv[argv.index('--model') + 1]}")
    else:
        failures.append("config without 'model' did not fall back to a safe default")
        print("FAIL no safe fallback")

    # The flip side of the guard above, and the whole point of the change that
    # made it necessary: with the direct Calendar API enabled, a calendar
    # lookup must not shell out to the Claude CLI AT ALL. If a refactor ever
    # routes it back through the subprocess, the tool silently costs ~19s and
    # real money again while still passing every check above.
    print("\n--- with google_api on, a calendar lookup shells out to nothing ---")
    argv = []
    real = tools.subprocess.run
    tools.subprocess.run = fake_run
    try:
        answer = tools.calendar_events("what's on my calendar tomorrow", _RAW)
    finally:
        tools.subprocess.run = real
    if argv:
        failures.append(f"calendar_events still ran a subprocess: {argv[:3]}")
        print(f"FAIL ran a subprocess: {argv[:3]}")
    else:
        # Unauthorised on this machine is fine and expected in a test run - the
        # assertion is that it never reached the CLI, and that what comes back
        # tells the user what to do rather than pretending the day is empty.
        print(f"ok   no subprocess ({answer.splitlines()[0][:60]}...)")

    print()
    if failures:
        for f in failures:
            print("FAILURE:", f)
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
