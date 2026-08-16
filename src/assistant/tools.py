"""The assistant's tools: one function + one JSON schema each, kept side by
side so they can't drift apart. The schema is the ONLY thing the model ever
sees of a tool - it has no access to the Python source, just the name/
description/parameters below, so it has to be an accurate description of what
the function actually does and expects.

build_tool_schemas() is what llm.py passes to Ollama's `tools` param, and
llm.py's dispatch table maps each tool name back to the function here.
"""

import datetime
import shutil
import subprocess
import tempfile
from pathlib import Path


def get_current_time() -> str:
    return datetime.datetime.now().strftime("%A, %B %d, %Y at %I:%M %p")


GET_CURRENT_TIME_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_current_time",
        "description": "Get the current local date and time",
        "parameters": {"type": "object", "properties": {}},
    },
}


MAX_SEARCH_RESULTS = 20


def search_files(query: str, cfg: dict) -> str:
    settings = cfg["tools"]["search_files"]
    roots = [Path(r) for r in settings["roots"]]
    # Every word must appear somewhere in the file name, in any order, rather
    # than the whole query being one literal substring. Spoken queries are
    # multi-word ("my tyson resume"), and real file names glue words together
    # with underscores and dates ("Tyson_Tsay_Resume_SpaceX.pdf") - so a
    # single-substring match would miss almost all of them. Lowercased
    # because rglob and `in` are both case-sensitive.
    terms = query.lower().split()
    if not terms:
        return "No search text given."

    matches: list[str] = []
    missing: list[str] = []
    for root in roots:
        if not root.is_dir():
            missing.append(str(root))
            continue
        for path in root.rglob("*"):
            name = path.name.lower()
            if all(term in name for term in terms) and path.is_file():
                matches.append(str(path))
                # Stop walking once we have more than we'll show; a broad
                # query across a big folder tree would otherwise keep
                # scanning long after the answer is decided.
                if len(matches) > MAX_SEARCH_RESULTS:
                    break
        if len(matches) > MAX_SEARCH_RESULTS:
            break

    if not matches:
        where = ", ".join(str(r) for r in roots)
        note = f" (note: these folders do not exist: {', '.join(missing)})" if missing else ""
        return f"No files matching {query!r} found in {where}{note}"

    shown = matches[:MAX_SEARCH_RESULTS]
    suffix = "\n(more results were truncated)" if len(matches) > MAX_SEARCH_RESULTS else ""
    return "\n".join(shown) + suffix


SEARCH_FILES_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_files",
        "description": (
            "Find files whose FILE NAME contains the given text. This searches "
            "file names only - it does NOT read or search the contents of "
            "files. Looks in the user's OneDrive (Desktop and Documents) and "
            "Downloads folders."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Text to look for in file names",
                },
            },
            "required": ["query"],
        },
    },
}


def app_names(cfg: dict) -> list[str]:
    """The allowlist's app names, minus the "_comment" documentation key."""
    return sorted(k for k in cfg["tools"]["open_app"] if not k.startswith("_"))


def open_app(name: str, cfg: dict) -> str:
    allowlist = cfg["tools"]["open_app"]
    known = app_names(cfg)
    requested = name.lower().strip()

    command = allowlist.get(requested)
    if command is None:
        # Speech won't always produce the exact key ("open GitHub" vs the
        # "github desktop" entry), so fall back to a prefix match - but only
        # when it's unambiguous, so "c" never silently picks between
        # calculator/chrome/claude. This still only ever selects a name that
        # is already in the allowlist, so the safety property holds.
        candidates = [k for k in known if k.startswith(requested)]
        if len(candidates) == 1:
            requested = candidates[0]
            command = allowlist[requested]
        else:
            return f"Unknown app {name!r}. Known apps: {', '.join(known)}"

    # A config value is either a single path or a full command with args.
    # Normalizing to a list means Popen is called the same way for both.
    if isinstance(command, str):
        command = [command]

    # No shell=True: the model's text is never interpreted by a shell. It can
    # only ever pick a key, and we run that key's pre-written command.
    subprocess.Popen(command)
    return f"Opened {requested}"


def build_open_app_schema(cfg: dict) -> dict:
    """Built from config rather than hardcoded, so the list of apps the model
    is told about can never drift from the list it's actually allowed to
    open. Adding an app to the config alone is enough for the model to
    start using it.

    The "do NOT substitute" wording is load-bearing, not padding. An earlier
    version said "Must be one of: <list>", and the model read that as an
    instruction to *always* pick something from the list - asking for Discord
    launched VS Code or Claude instead, in 9 of 15 measured attempts. Telling
    it to pass the requested name through verbatim dropped that to 0 of 15,
    with no loss in recognising apps that ARE installed. There is also no
    "enum" here for the same reason: it pressures the model toward the listed
    values without actually constraining them (Ollama does not enforce it).

    Note this is a *behavioural* guardrail, so treat it as best-effort. The
    hard guarantee is in open_app() itself, which can only ever launch a
    command already written in the config.
    """
    apps = ", ".join(app_names(cfg))
    return {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Open an application on the user's computer by name",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": (
                            "The name of the app the user asked to open, copied "
                            "exactly as they said it. Do NOT substitute a "
                            "different app: if the one they asked for is not "
                            "available, pass their name through anyway and the "
                            "tool will report it as unavailable. Currently "
                            f"installed apps are: {apps}"
                        ),
                    },
                },
                "required": ["name"],
            },
        },
    }


# --- web search -----------------------------------------------------------


# Granting WebFetch is not enough by itself - it only means Claude COULD read
# a live page, not that it will. Left to its own judgement it defaults to the
# cheaper WebSearch-snippet-only path, and snippets can be stale: a real test
# reported 83F for New York at 5am, which turned out to be a cached afternoon
# reading. Explicitly telling it to verify freshness for time-sensitive
# queries is what actually changes its behaviour - confirmed by testing the
# same weather query with and without this instruction.
_FRESHNESS_INSTRUCTION = (
    "If this question is about something time-sensitive (current weather, "
    "live conditions, today's news, current status), verify with a live page "
    "fetch rather than trusting a cached search snippet alone - snippets can "
    "be hours stale or reflect the wrong time of day. Sanity-check the "
    "result against the current time before answering. Otherwise, answer "
    "directly without over-searching."
)


def web_search(query: str, cfg: dict) -> str:
    """Answer a question that needs current information, by handing it to the
    Claude Code CLI in headless mode ("-p" = print: one prompt in, an answer
    out, no interactive session).

    Chosen over a search API because Claude *synthesises* an answer instead of
    returning a list of links - which is what we want to read (and later
    speak) back. It reuses the existing Claude subscription rather than
    needing a new API key.

    This is the only tool that sends anything off this machine.
    """
    settings = cfg["tools"]["web_search"]

    cli = shutil.which(settings["cli"])
    if cli is None:
        return (
            f"Web search is unavailable: the {settings['cli']!r} CLI was not "
            "found on PATH."
        )

    # A single line, deliberately - joining with "\n\n" here silently broke
    # --allowedTools when this argument passes through claude.CMD (an npm
    # batch-script wrapper) via Python's subprocess.run(). The newline
    # apparently corrupts the wrapper's argument forwarding to the real
    # process, making it report "no permission" for tools that WERE granted.
    # The identical multi-line text worked fine typed directly into a shell -
    # this is specific to how Python's subprocess builds the Windows command
    # line for a list of arguments, not a Claude Code behaviour.
    prompt = f"{query} {_FRESHNESS_INSTRUCTION}"

    # A list, never shell=True: the query is passed as one argv element, so a
    # misheard phrase full of quotes or ampersands is just text, not commands.
    command = [cli, "-p", prompt, "--allowedTools", settings["allowed_tools"]]

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            # Without this, Windows decodes the CLI's output using the legacy
            # system codepage (cp1252) and mangles anything non-ASCII - "74°F"
            # came back as "74?F". errors="replace" keeps a bad byte from
            # raising mid-search.
            encoding="utf-8",
            errors="replace",
            timeout=settings["timeout_seconds"],
            # Run somewhere neutral. Claude Code reads a CLAUDE.md from its
            # working directory, so launching it inside this repo would make
            # it follow *this project's* instructions - it really did answer a
            # test query with "Hi Tyson" before this was set.
            cwd=tempfile.gettempdir(),
        )
    except subprocess.TimeoutExpired:
        return f"Web search timed out after {settings['timeout_seconds']}s."
    except OSError as exc:
        return f"Web search could not start: {exc}"

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:300]
        return f"Web search failed: {detail or 'no error output'}"

    answer = result.stdout.strip()
    return answer or "Web search returned nothing."


WEB_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Look something up on the internet and get an answer back. Use this "
            "for anything you do not already know or that changes over time - "
            "news, weather, prices, sports results, recent events, or facts you "
            "are unsure about. Takes about 15 seconds, so prefer answering "
            "directly when you already know the answer."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "What to look up, as a clear self-contained question"
                    ),
                },
            },
            "required": ["query"],
        },
    },
}


def build_tool_schemas(cfg: dict) -> list[dict]:
    """Every tool schema, ready to pass to Ollama's `tools` parameter."""
    return [
        GET_CURRENT_TIME_SCHEMA,
        SEARCH_FILES_SCHEMA,
        build_open_app_schema(cfg),
        WEB_SEARCH_SCHEMA,
    ]
