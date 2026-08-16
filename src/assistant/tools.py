"""Phase 2 tools: one function + one JSON schema each, kept side by side so
they can't drift apart. The schema is the ONLY thing the model ever sees of
a tool - it has no access to the Python source, just the name/description/
parameters below, so it has to be an accurate description of what the
function actually does and expects.

build_tool_schemas() and dispatch() are what llm.py needs to wire these into
an Ollama chat call: the schemas go in the `tools` param of the request, and
dispatch() runs whichever one the model asks for by name.
"""

import datetime
import subprocess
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


def build_tool_schemas(cfg: dict) -> list[dict]:
    """Every tool schema, ready to pass to Ollama's `tools` parameter."""
    return [
        GET_CURRENT_TIME_SCHEMA,
        SEARCH_FILES_SCHEMA,
        build_open_app_schema(cfg),
    ]
