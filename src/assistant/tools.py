"""The assistant's tools: one function + one JSON schema each, kept side by
side so they can't drift apart. The schema is the ONLY thing the model ever
sees of a tool - it has no access to the Python source, just the name/
description/parameters below, so it has to be an accurate description of what
the function actually does and expects.

build_tool_schemas() is what llm.py passes to Ollama's `tools` param, and
llm.py's dispatch table maps each tool name back to the function here.
"""

import ctypes
import datetime
import logging
import os
import shutil
import subprocess
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

from . import calendar_cache, calendar_dates, google_calendar, vault

log = logging.getLogger(__name__)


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

    # Quarantined files are excluded. They're the ones the user has already
    # said to get rid of, so surfacing them in "find my resume" would put the
    # discarded copy alongside the real one - and the model choosing the wrong
    # one of those is exactly the mistake quarantine exists to make cheap.
    # Skipped rather than merely deprioritised: this folder is a bin.
    quarantine = _quarantine_folder(cfg)

    matches: list[str] = []
    missing: list[str] = []
    for root in roots:
        if not root.is_dir():
            missing.append(str(root))
            continue
        for path in root.rglob("*"):
            if quarantine is not None and path.is_relative_to(quarantine):
                continue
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


# --- file management (Phase 5) --------------------------------------------
#
# These are the first tools that modify the user's filesystem, so the safety
# model matters more than the features. Three layers, in order of how much
# they're trusted:
#
#   1. _resolve_managed_path() - the HARD guarantee, in Python. Every path the
#      model supplies is resolved and checked to be inside a configured root.
#      Nothing else in this section touches a path that didn't come through it.
#      This is the same lesson as the open_app allowlist (see BUGS.md): the
#      schema wording only *pressures* the model, it never enforces anything.
#   2. The confirm gate - a human sees the exact resolved path before any
#      write happens.
#   3. The Recycle Bin - deletes are recoverable, so even a wrong answer to
#      the gate isn't final.
#
# Layer 1 is the one that has to be right. The model is choosing paths from
# `search_files` output it may have mis-copied, from a spoken request that may
# have been mis-transcribed - so "the model asked for it" is never sufficient
# reason to touch a file.
#
# Note on the `confirm=None` defaults below: the calendar write tools spell
# this `confirm=DEFAULT_CONFIRM`, but they're defined further down the file,
# *after* that name exists. These sit above it, so they take None and fall
# back to DEFAULT_CONFIRM inside the body, where the global is resolved at
# call time. Same behaviour, and the injected-callable contract is unchanged.


# Opening a file hands it to whatever Windows has registered for that
# extension - which for these means "execute this code". `run_shell_command`
# was dropped in Phase 3 specifically to remove arbitrary code execution from
# this project; open_file() on a freshly-downloaded .exe would quietly put it
# back, and Downloads is a configured root. Refused outright rather than
# gated behind a confirmation, because the confirmation text ("open
# setup.exe?") looks entirely reasonable and tells the user nothing about
# what they're agreeing to.
_UNSAFE_OPEN_SUFFIXES = frozenset({
    ".exe", ".bat", ".cmd", ".com", ".msi", ".scr", ".ps1", ".psm1", ".vbs",
    ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".jar", ".reg", ".lnk",
    ".pif", ".cpl", ".msc", ".msp", ".gadget", ".inf",
})

# Tools whose effects are real enough to need a human in the loop. llm.py
# reads this to count how many confirmations an utterance is about to trigger,
# so each gate can say "2 of 5" instead of arriving with no context.
CONFIRM_REQUIRED = frozenset({
    "create_calendar_event",
    "delete_calendar_event",
    "move_file",
    "rename_file",
    "delete_file",
    "add_vault_note",
})


# Tools that DO something rather than report something. An exchange that used
# one of these is never stored in conversation memory - see main.py.
#
# The distinction that matters is not "is it dangerous" but "does replaying it
# later state something false". "You have a meeting at 3pm" stays true, and is
# exactly the context that makes a follow-up like "what about tomorrow" work.
# "I've opened Claude for you" describes a one-off event that is over, and
# replaying it taught the model that opening had already been handled: with one
# such turn in history, qwen2.5:7b called open_app 0/6 times and asserted
# success instead. Strengthening the system prompt only got that to 2/6, so the
# guarantee lives here in code - the same conclusion as the open_app allowlist.
# See docs/BUGS.md.
ACTION_TOOLS = CONFIRM_REQUIRED | frozenset({
    "open_app",
    "open_file",
    "reset_memory",
    "split_screen",
})


# Tools whose ANSWERS go stale. The comment above says "You have a meeting at
# 3pm" stays true - that turned out to be wrong in the way that matters. It
# stays true about the day it was fetched for, and the model cannot tell which
# day that was once it's just assistant text in the transcript.
#
# Found live by Tyson: he asked what was on his calendar tomorrow (correct,
# tool called), then what was on it Sunday - and 2 of 3 reproductions called
# NO tool at all, answering from the previous turn. One even fabricated
# "Sunday, August 22" when August 22 was a Saturday. This is the
# "plain rephrase" gap docs/BUGS.md records as unfixed after every wording of
# _SYSTEM_PROMPT was tried (0/5).
#
# So the fix is structural, like ACTION_TOOLS above: main.py stores a
# timestamped placeholder for these turns instead of the answer text. Nothing
# stale exists to reuse, so re-calling the tool is the only way to answer -
# but the conversation still records that the topic came up, which is what
# keeps "we were talking about my calendar" working.
VOLATILE_TOOLS = frozenset({
    "calendar_events",
    "gmail_search",
    "notion_search",
    "web_search",
    "search_files",
})


def _managed_roots(cfg: dict) -> list[Path]:
    """The folders file management is allowed to touch, fully resolved.

    Resolved (not just absolute) because the containment check below compares
    against these: if a root were left as an unresolved path containing a
    symlink or a junction, a path that really does escape it could still
    compare as being inside.
    """
    settings = cfg["tools"]["manage_files"]
    return [Path(r).expanduser().resolve() for r in settings["roots"]]


def _resolve_managed_path(
    raw: str, cfg: dict, must_exist: bool = True, must_be_file: bool = True
) -> tuple[Path | None, str | None]:
    """Turn a model-supplied path string into a path this project is allowed
    to act on. Returns (path, None) on success or (None, reason) on refusal.

    The containment check is `resolve()` first, `is_relative_to()` second, and
    that order is the whole point: resolve() collapses "..", symlinks, and
    Windows junctions into a real location, so a path like
    "OneDrive\\..\\..\\Windows\\System32\\drivers\\etc\\hosts" is compared as
    what it actually points at rather than as the string it was written as. A
    string-prefix check alone would pass that happily.

    Returns a *reason* rather than raising because the model only ever sees
    this tool's return value - a refusal it can read and relay to the user is
    more useful than a traceback it never sees.
    """
    if not raw or not raw.strip():
        return None, "No file path was given."

    try:
        path = Path(raw.strip().strip('"')).expanduser().resolve()
    except (OSError, ValueError) as exc:
        return None, f"That is not a usable file path ({exc})."

    roots = _managed_roots(cfg)
    if not any(path == root or path.is_relative_to(root) for root in roots):
        allowed = ", ".join(str(r) for r in roots)
        return None, (
            f"Refused: {path} is outside the folders this assistant may "
            f"manage. Allowed folders are: {allowed}"
        )

    # Refusing to act on a root itself is separate from the containment check
    # above, which deliberately allows `path == root` so a root can still be a
    # move destination. What must never happen is renaming or deleting the
    # root - one confirmed mistake would take the whole tree with it.
    if any(path == root for root in roots) and must_be_file:
        return None, f"Refused: {path} is a top-level managed folder, not a file."

    if must_exist and not path.exists():
        return None, f"No such file: {path}"
    if must_exist and must_be_file and not path.is_file():
        return None, f"Not a file (it may be a folder): {path}"

    return path, None


def open_file(path: str, cfg: dict) -> str:
    """Open a file with its default Windows application. Not confirm-gated:
    opening a document can't lose data. Executables are refused outright -
    see _UNSAFE_OPEN_SUFFIXES."""
    resolved, error = _resolve_managed_path(path, cfg)
    if error:
        return error

    if resolved.suffix.lower() in _UNSAFE_OPEN_SUFFIXES:
        return (
            f"Refused: {resolved.name} is an executable or script "
            f"({resolved.suffix}). This assistant does not run programs - open "
            f"it yourself if you really meant to."
        )

    try:
        # os.startfile is the Windows "open with the default handler" call -
        # the same thing double-clicking does. Deliberately not a subprocess:
        # there's no command line to get quoting wrong.
        os.startfile(str(resolved))  # noqa: S606 - path is validated above
    except OSError as exc:
        return f"Could not open {resolved.name}: {exc}"
    return f"Opened {resolved.name}."


OPEN_FILE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "open_file",
        "description": (
            "Open one existing file with its default application, given its "
            "full path. Use search_files first to find the path. Cannot open "
            "programs or scripts."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Full path to the file, as returned by search_files",
                },
            },
            "required": ["path"],
        },
    },
}


def _quarantine_folder(cfg: dict) -> Path | None:
    """The review folder, resolved, or None if this config has no quarantine
    block. Returns None rather than raising so a partial config (a test
    fixture, an old settings.json) degrades to "no exclusions" instead of
    breaking search entirely."""
    settings = cfg.get("tools", {}).get("quarantine")
    if not settings or not settings.get("folder"):
        return None
    return Path(settings["folder"]).expanduser().resolve()


def _quarantine_target(source: Path, cfg: dict) -> Path:
    """Where `source` should land inside the quarantine folder.

    Mirrors the file's original location under the quarantine root -
    "OneDrive\\Documents\\resume.pdf" rather than a flat "resume.pdf" - which
    does two jobs at once: names stop colliding (three different resume.pdf
    files stay three files), and the folder itself becomes the record of
    where everything came from, so putting something back is just dragging it
    up the same path. A flat folder would need a manifest file to answer
    "where was this?", and a manifest is one more thing to get out of sync.
    """
    quarantine = _quarantine_folder(cfg)
    if quarantine is None:
        raise KeyError("config tools.quarantine.folder is not set")

    relative = None
    for root in _managed_roots(cfg):
        if source.is_relative_to(root):
            # root.name keeps the roots apart: OneDrive\... vs Downloads\...
            relative = Path(root.name) / source.relative_to(root)
            break
    if relative is None:
        # Unreachable via the tools (the source always passed containment
        # first), but a flat fallback is better than a crash if that ever
        # stops being true.
        relative = Path(source.name)

    target = quarantine / relative
    # Same file quarantined twice: keep both rather than overwriting the
    # earlier one, which would destroy exactly what this folder exists to
    # preserve.
    if target.exists():
        stem, suffix, n = target.stem, target.suffix, 2
        while target.exists():
            target = target.with_name(f"{stem} ({n}){suffix}")
            n += 1
    return target


def delete_file(path: str, cfg: dict, confirm=None) -> str:
    """Move one file to the user's quarantine folder. Confirm-gated.

    **This never deletes anything.** Tyson's call, replacing an earlier
    Recycle Bin implementation: "instead of having a delete thing at all,
    we just have a separate folder... that I can look over and delete later."
    It is a strictly better shape for this project, because the realistic
    failure here is the model picking the WRONG file - a misheard request, a
    mis-copied path - and containment can't catch that (both roots are full
    of the user's real files). Quarantine makes that failure cost nothing:
    the file still exists, in a folder built to be reviewed.

    It also removed two caveats the Recycle Bin version couldn't fix: Windows
    can bypass the bin entirely (disabled per-drive, or file over the size
    limit), and the bin is a poor review surface for "what has this thing
    been touching?".

    The tool keeps the name `delete_file` deliberately - see the schema note.

    Note the destination is NOT model-supplied: it comes from config and is
    derived from the source. The model chooses only WHAT to quarantine, never
    where it goes.
    """
    confirm = confirm or DEFAULT_CONFIRM
    resolved, error = _resolve_managed_path(path, cfg)
    if error:
        return error

    target = _quarantine_target(resolved, cfg)
    size_kb = max(1, resolved.stat().st_size // 1024)
    modified = datetime.datetime.fromtimestamp(resolved.stat().st_mtime)
    # Modified date is in the gate on purpose: "delete my OLD draft" is a
    # recency claim, and the date is how a wrong pick gets spotted at a
    # glance. Path and size alone don't show that.
    if not confirm(
        f"Move to the review folder: {resolved}\n"
        f"({size_kb} KB, last modified {modified:%d %b %Y})"
    ):
        return f"Cancelled - {resolved.name} was not moved."

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(resolved), str(target))
    except OSError as exc:
        return f"Could not move {resolved.name} to the review folder: {exc}"
    return (
        f"Moved {resolved.name} to the review folder ({target}). "
        f"It has NOT been deleted - review and delete it yourself when ready."
    )


# Kept named `delete_file` even though it quarantines, and the choice is
# worth stating: the schema name is the strongest signal the model has when
# matching "delete this file" to a tool, and this project already has two
# logged bugs about the model failing to call the right tool (`open_app`
# substituting, `drive_search` never firing). A truthful-but-obscure name like
# `quarantine_file` would trade a real reliability risk for a naming nicety.
# The description carries the honesty instead - it says plainly that nothing
# is deleted, which is what the model relays back to the user.
DELETE_FILE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "delete_file",
        "description": (
            # NOTE: this description states what the tool DOES. It must never
            # tell the model how to word its reply ("tell the user it was
            # moved for review..."), which an earlier version did - and that
            # caused a real bug: asked to delete a CALENDAR event, the
            # assistant reported having sent it to the file review folder.
            # Tool descriptions sit in context for EVERY request, not just
            # ones that call this tool, so a phrasing instruction here leaks
            # into unrelated answers. Response shaping belongs in llm.py's
            # _SYSTEM_PROMPT; what this tool did is already carried by its own
            # return value. See docs/BUGS.md.
            "Remove one file from where it currently lives, given its full "
            "path. The file is not destroyed - it is moved to a holding "
            "folder the user empties themselves. Asks the user to confirm "
            "first. Use search_files to find the path. Call this once per "
            "file - do not guess at paths."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Full path to the file, as returned by search_files",
                },
            },
            "required": ["path"],
        },
    },
}


def rename_file(path: str, new_name: str, cfg: dict, confirm=None) -> str:
    """Rename one file in place, keeping it in its current folder.
    Confirm-gated."""
    confirm = confirm or DEFAULT_CONFIRM
    resolved, error = _resolve_managed_path(path, cfg)
    if error:
        return error

    clean = (new_name or "").strip().strip('"')
    if not clean:
        return "No new name was given."
    # A bare file name only. Accepting a path here would make "rename" a
    # covert move - potentially out of the managed roots - so the two stay
    # separate operations with separate confirmations.
    if any(sep in clean for sep in ("/", "\\")) or clean in (".", ".."):
        return (
            f"Refused: {clean!r} looks like a path, not a file name. Use "
            f"move_file to put a file in a different folder."
        )

    target = resolved.with_name(clean)
    if target == resolved:
        return f"{resolved.name} is already called that - nothing to do."
    if target.exists():
        return f"Refused: {clean} already exists in {resolved.parent} - it would be overwritten."

    if not confirm(f"Rename: {resolved}\n         to: {clean}"):
        return f"Cancelled - {resolved.name} was not renamed."

    try:
        resolved.rename(target)
    except OSError as exc:
        return f"Could not rename {resolved.name}: {exc}"
    return f"Renamed {resolved.name} to {clean}."


RENAME_FILE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "rename_file",
        "description": (
            "Rename one existing file, keeping it in the same folder. Asks "
            "the user to confirm first. To put a file in a different folder, "
            "use move_file instead."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Full path to the file, as returned by search_files",
                },
                "new_name": {
                    "type": "string",
                    "description": (
                        "The new file name only, with extension, no folders "
                        "(e.g. 'resume_2026.pdf')"
                    ),
                },
            },
            "required": ["path", "new_name"],
        },
    },
}


def move_file(path: str, destination_folder: str, cfg: dict, confirm=None) -> str:
    """Move one file into another folder. Confirm-gated.

    Both ends are validated: the source must be a managed file and the
    destination must be a managed folder, so a move can never be used to
    carry a file out of the managed roots (or drag one in from outside).
    """
    confirm = confirm or DEFAULT_CONFIRM
    resolved, error = _resolve_managed_path(path, cfg)
    if error:
        return error

    folder, error = _resolve_managed_path(
        destination_folder, cfg, must_exist=True, must_be_file=False
    )
    if error:
        return error
    if not folder.is_dir():
        return f"Refused: {folder} is not a folder."

    target = folder / resolved.name
    if target == resolved:
        return f"{resolved.name} is already in {folder} - nothing to do."
    if target.exists():
        return f"Refused: {resolved.name} already exists in {folder} - it would be overwritten."

    if not confirm(f"Move: {resolved}\n        to: {folder}"):
        return f"Cancelled - {resolved.name} was not moved."

    try:
        shutil.move(str(resolved), str(target))
    except OSError as exc:
        return f"Could not move {resolved.name}: {exc}"
    return f"Moved {resolved.name} to {folder}."


MOVE_FILE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "move_file",
        "description": (
            "Move one existing file into a different folder, keeping its "
            "name. Asks the user to confirm first. Both the file and the "
            "destination folder must be inside the user's managed folders."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Full path to the file, as returned by search_files",
                },
                "destination_folder": {
                    "type": "string",
                    "description": "Full path to the folder to move the file into",
                },
            },
            "required": ["path", "destination_folder"],
        },
    },
}


def app_names(cfg: dict) -> list[str]:
    """The allowlist's app names, minus the "_comment" documentation key."""
    return sorted(k for k in cfg["tools"]["open_app"] if not k.startswith("_"))


# How long to wait for a launched app's process to appear before calling it a
# failure. Generous because a cold start off a slow disk is not a failure -
# _wait_for_process returns the moment it sees the process, so a fast app
# costs a fraction of this and only a genuine failure pays it in full.
OPEN_APP_VERIFY_SECONDS = 8.0
OPEN_APP_POLL_SECONDS = 0.25
# Used only when there's no process name to watch for: just long enough to
# notice a command that dies instantly with an error.
OPEN_APP_SETTLE_SECONDS = 0.4

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    """Win32 PROCESSENTRY32W - one entry from a process snapshot."""

    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _process_running(image_name: str) -> bool:
    """True if a process with this executable name is running.

    Deliberately the Win32 snapshot API via ctypes rather than shelling out to
    `tasklist`. Two reasons, and the first is the important one:

    1. CLAUDE.md's safety rules exist because this project *removed* command
       execution when `run_shell_command` was dropped. Adding a spawned
       command back in - even a fixed, well-quoted one - re-opens a door that
       was deliberately closed, and "it's only tasklist" is how that door gets
       propped open. Nothing here runs a command at all.
    2. This gets polled repeatedly while waiting for an app to start.
       Spawning a process per poll to ask "has a process started" is both
       slow and slightly absurd.

    Never raises - a verification helper that can crash the tool it's meant to
    make safer would be a poor trade. Returns False if the API misbehaves,
    which degrades to "couldn't confirm", never to a false success.
    """
    wanted = image_name.lower()
    if not wanted.endswith(".exe"):
        wanted += ".exe"

    snapshot = None
    try:
        kernel32 = ctypes.windll.kernel32
        snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snapshot == INVALID_HANDLE_VALUE:
            return False

        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == wanted:
                return True
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return False
    except Exception:
        log.exception("Could not enumerate processes to verify %s", image_name)
        return False
    finally:
        if snapshot not in (None, INVALID_HANDLE_VALUE):
            ctypes.windll.kernel32.CloseHandle(snapshot)


def _wait_for_process(image_name: str) -> bool:
    """Poll for up to OPEN_APP_VERIFY_SECONDS, returning as soon as the
    process appears. False means it never did."""
    deadline = time.monotonic() + OPEN_APP_VERIFY_SECONDS
    while time.monotonic() < deadline:
        if _process_running(image_name):
            return True
        time.sleep(OPEN_APP_POLL_SECONDS)
    return False


def _normalize_open_command(entry) -> tuple[list[str], str | None]:
    """Turn one allowlist value into (command_list, process_to_watch_for).

    Three accepted config shapes, so existing entries keep working:
      "C:\\path\\app.exe"                     -> single path
      ["explorer.exe", "shell:AppsFolder\\.."] -> command with arguments
      {"command": <either of the above>, "process": "App.exe"}

    When no "process" is given, it's inferred from the command - but only for
    a direct .exe path. A launcher like explorer.exe or Update.exe is NOT the
    process that ends up running, so inferring from those would verify the
    wrong thing and report failure for a perfectly good launch; those entries
    need "process" spelled out, and get no verification without it.
    """
    process = None
    if isinstance(entry, dict):
        process = entry.get("process")
        entry = entry["command"]

    command = [entry] if isinstance(entry, str) else list(entry)

    if process is None and len(command) == 1 and command[0].lower().endswith(".exe"):
        process = Path(command[0]).name

    return command, process


# Shortest spoken fragment allowed to select an app by prefix alone. See the
# prefix pass in _resolve_app_entry for why this floor exists at all.
MIN_APP_PREFIX = 3


def _squash(name: str) -> str:
    """Lowercase and strip everything that only varies by how a name is
    WRITTEN rather than what it means: spaces, hyphens, underscores, dots.
    "VS Code", "vs-code" and "vscode" all squash to "vscode".

    This is what makes matching tolerant without making it loose - it can
    only ever change which ALLOWLISTED key is selected, never introduce a
    new target. See _resolve_app_entry.
    """
    return "".join(c for c in name.lower().strip() if c.isalnum())


def _resolve_app_entry(name: str, cfg: dict) -> tuple[str, list[str], str | None] | None:
    """Resolve a spoken app name against the open_app allowlist, or None if
    it doesn't match unambiguously.

    Pulled out of open_app() so split_screen() can resolve app names exactly
    the same way - two separate copies of this logic is exactly the kind of
    thing that quietly drifts apart after one of them gets tweaked.

    Four passes, most exact first. Every one of them can only ever return a
    key that is already in the allowlist, so the hard safety guarantee is
    unchanged - what got smarter is the MATCHING, not what may be launched.
    That distinction matters: the allowlist exists because the model once
    substituted a random different app 9/15 times (docs/BUGS.md), and none of
    this gives it any new target to pick.

    Reported live by Tyson: "VS Code" and "Google Chrome" were both refused.
    Exact lookup missed them because speech gives "vs code" (two words) for
    the key "vscode", and the prefix pass below only helps when the user says
    LESS than the key ("github" -> "github desktop"), never more - and
    "google chrome" is longer than "chrome". See docs/BUGS.md.
    """
    allowlist = cfg["tools"]["open_app"]
    known = app_names(cfg)
    requested = name.lower().strip()

    command = allowlist.get(requested)

    if command is None:
        # Pass 2: ignore spacing/punctuation differences ("vs code" -> vscode).
        squashed = _squash(requested)
        for key in known:
            if _squash(key) == squashed:
                requested, command = key, allowlist[key]
                break

    if command is None:
        # Pass 3: config-declared aliases, for the names no amount of
        # normalising will reach - "google chrome" and "chrome" share no
        # prefix, and neither do "visual studio code" and "vscode". Aliases
        # are matched squashed too, so an alias covers its own spelling
        # variants without needing to be listed several times.
        aliases = cfg["tools"].get("open_app_aliases", {})
        squashed = _squash(requested)
        for alias, target in aliases.items():
            if alias.startswith("_"):
                continue          # documentation key
            if _squash(alias) == squashed and target in allowlist:
                requested, command = target, allowlist[target]
                break

    if command is None:
        # Pass 4: unambiguous prefix, so "open GitHub" still finds the
        # "github desktop" entry. Only when exactly one key matches, so "c"
        # never silently picks between calculator/chrome/claude.
        #
        # MIN_PREFIX exists because "unambiguous" is not the same as
        # "intended": a single letter can be unambiguous purely by accident of
        # what's installed - "g" resolved to github desktop, so one
        # mis-transcribed syllable would have launched an app nobody asked
        # for. That's the same class as the substitution bug the allowlist
        # was built for (docs/BUGS.md). Three characters is enough for every
        # real abbreviation in use ("calc", "github") while refusing noise.
        squashed = _squash(requested)
        if len(squashed) < MIN_APP_PREFIX:
            return None
        candidates = [k for k in known if _squash(k).startswith(squashed)]
        if len(candidates) == 1:
            requested = candidates[0]
            command = allowlist[requested]
        else:
            return None

    command, process = _normalize_open_command(command)
    return requested, command, process


def open_app(name: str, cfg: dict) -> str:
    resolved = _resolve_app_entry(name, cfg)
    if resolved is None:
        return f"Unknown app {name!r}. Known apps: {', '.join(app_names(cfg))}"
    requested, command, process = resolved

    # No shell=True: the model's text is never interpreted by a shell. It can
    # only ever pick a key, and we run that key's pre-written command.
    already = _process_running(process) if process else False
    try:
        proc = subprocess.Popen(command)
    except OSError as exc:
        return f"Could not open {requested}: {exc}"

    if process is None:
        # Nothing to watch for, so the most this can honestly claim is that the
        # command started. The one real failure it can still catch is the
        # command dying immediately with an error.
        time.sleep(OPEN_APP_SETTLE_SECONDS)
        code = proc.poll()
        if code not in (None, 0):
            return f"Failed to open {requested}: the launch command exited with code {code}."
        return f"Started {requested} (could not verify it actually opened)."

    if already:
        # Launching again is usually a no-op for single-instance apps, so
        # "Opened it" would be misleading - the window may not even come
        # forward. Say what is actually true.
        return f"{requested} was already running."

    if _wait_for_process(process):
        return f"Opened {requested}"

    # THE case this whole mechanism exists for. GitHub Desktop's Squirrel stub
    # exits 0 having launched nothing, so both Popen and the exit code look
    # perfectly healthy while no window ever appears - and open_app reported
    # "Opened github desktop" for a launch that did not happen. See
    # docs/BUGS.md.
    return (
        f"Failed to open {requested}: the command ran without error but "
        f"{process} never started. The entry for {requested!r} in the "
        f"open_app config is probably pointing at the wrong thing."
    )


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


# --- split_screen: Win32 window enumeration/positioning --------------------
#
# All via ctypes, same reasoning as _process_running above: no new
# dependency (pywin32 was the obvious alternative), and no shelling out to a
# command this project deliberately doesn't have (run_shell_command was
# dropped - see CLAUDE.md Safety Rules).
#
# Explicit argtypes/restype are declared for every user32/dwmapi call used
# here. ctypes' default type-guessing for pointer-sized (HWND) arguments is
# not reliable on 64-bit Windows - a wrong guess doesn't raise, it just
# corrupts the call, which is a worse failure mode than a normal exception.
# _process_running above gets away without this because it only passes
# small integers and structures, never a raw HWND.

_user32 = ctypes.windll.user32
_dwmapi = ctypes.windll.dwmapi

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL
_user32.EnumChildWindows.argtypes = [wintypes.HWND, _WNDENUMPROC, wintypes.LPARAM]
_user32.EnumChildWindows.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL
_user32.SystemParametersInfoW.argtypes = [
    wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT,
]
_user32.SystemParametersInfoW.restype = wintypes.BOOL

_dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
]
_dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long  # HRESULT

_DWMWA_CLOAKED = 14
_SPI_GETWORKAREA = 0x0030
_SW_RESTORE = 9
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SW_SHOWNORMAL = 1
_SW_SHOWMAXIMIZED = 3


class _WINDOWPLACEMENT(ctypes.Structure):
    """Win32 WINDOWPLACEMENT - used only for its showCmd field, to tell a
    window's CURRENT state (normal/minimized/maximized) apart from what
    GetWindowRect reports, which is meaningless to compare against a
    requested half-screen rect while a window is still maximized."""

    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


_user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
_user32.GetWindowPlacement.restype = wintypes.BOOL


def _show_cmd(hwnd) -> int:
    wp = _WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
    _user32.GetWindowPlacement(hwnd, ctypes.byref(wp))
    return wp.showCmd


def _process_pids(image_name: str) -> list[int]:
    """PIDs of every running process with this executable name.

    Same Toolhelp32 snapshot walk as _process_running, extended to collect
    every matching PID instead of stopping at the first. An app can be
    multi-process under one exe name (Chrome's renderer subprocesses, for
    example), so split_screen needs the full set to find the one that owns
    the actual UI window.
    """
    wanted = image_name.lower()
    if not wanted.endswith(".exe"):
        wanted += ".exe"

    pids: list[int] = []
    snapshot = None
    try:
        kernel32 = ctypes.windll.kernel32
        snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snapshot == INVALID_HANDLE_VALUE:
            return pids

        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == wanted:
                pids.append(entry.th32ProcessID)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return pids
    except Exception:
        log.exception("Could not enumerate processes to find PIDs for %s", image_name)
        return pids
    finally:
        if snapshot not in (None, INVALID_HANDLE_VALUE):
            ctypes.windll.kernel32.CloseHandle(snapshot)


def _is_window_cloaked(hwnd) -> bool:
    """True for a DWM-cloaked window: visible per IsWindowVisible, but not
    actually shown on any monitor (e.g. a UWP app - Spotify, Notion - parked
    on another virtual desktop). Without this check, a titled cloaked window
    can outrank the real one in _find_main_window's area comparison, and
    split_screen ends up carefully positioning a window nobody can see while
    the visible one never moves.
    """
    cloaked = wintypes.DWORD(0)
    hr = _dwmapi.DwmGetWindowAttribute(
        hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
    )
    return hr == 0 and cloaked.value != 0


# Window classes that must never be treated as "the app's window", no matter
# how large or how well their PID matches - found live while testing
# split_screen against explorer.exe: its process also owns the desktop icon
# layer ("Program Manager", class Progman) and the taskbar, and Progman is
# VISIBLE, TITLED, and full-screen - it out-sized every other candidate and
# got picked as "explorer's window". SetWindowPos on it happened to be
# silently ignored by Windows this time (its rect never actually moved), but
# nothing guarantees that holds on every Windows build, and the failure mode
# if it didn't - the desktop icon layer resized to a quarter of the screen -
# is exactly the kind of thing this project's Safety Rules exist to prevent.
# Excluding by class is what actually fixes it: PID/title/size all looked
# like a legitimate match, so nothing else here would have caught this.
_EXCLUDED_WINDOW_CLASSES = frozenset({
    "Progman",                 # desktop icon layer / "Program Manager"
    "WorkerW",                 # wallpaper host window(s), also explorer.exe
    "Shell_TrayWnd",           # the taskbar
    "Shell_SecondaryTrayWnd",  # a taskbar on a secondary monitor
})

_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int


def _window_class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _window_pid(hwnd) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _hosts_pid(hwnd, pids: set) -> bool:
    """True if `hwnd` itself, or one of its immediate child windows, is
    owned by one of `pids`.

    Needed for legacy UWP apps - confirmed live with Calculator. Its visible
    top-level window belongs to a shared host process, ApplicationFrameHost
    .exe, not CalculatorApp.exe (the process split_screen actually launches
    and watches via the open_app allowlist) - the app's own process owns
    only a child window inside that host frame. Checking one level of
    children catches this without hardcoding "ApplicationFrameHost.exe" by
    name, so it also covers any other app using the same hosting pattern.
    Positioning the TOP-LEVEL hwnd is still correct either way - it's what's
    actually on screen; the child window has no independent position.
    """
    if _window_pid(hwnd) in pids:
        return True

    found = False

    def _child_callback(child_hwnd, _lparam):
        nonlocal found
        if _window_pid(child_hwnd) in pids:
            found = True
            return False  # match found, stop enumerating children
        return True

    _user32.EnumChildWindows(hwnd, _WNDENUMPROC(_child_callback), 0)
    return found


def _find_main_window(pids: set):
    """The largest visible, titled, uncloaked top-level window owned (or
    hosted, see _hosts_pid) by one of `pids`, or None if there isn't one.

    "Largest" is a simple heuristic, not a guarantee: it's what lets this
    pick the real app window over a stray small/utility window when a
    multi-process app has several windows across the matched PIDs.
    """
    best_hwnd = None
    best_area = -1

    def _callback(hwnd, _lparam):
        nonlocal best_hwnd, best_area
        if not _user32.IsWindowVisible(hwnd):
            return True
        if _user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        if not _hosts_pid(hwnd, pids):
            return True
        if _window_class(hwnd) in _EXCLUDED_WINDOW_CLASSES:
            return True
        if _is_window_cloaked(hwnd):
            return True
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        area = (rect.right - rect.left) * (rect.bottom - rect.top)
        if area > best_area:
            best_area = area
            best_hwnd = hwnd
        return True

    _user32.EnumWindows(_WNDENUMPROC(_callback), 0)
    return best_hwnd


def _get_work_area() -> tuple[int, int, int, int]:
    """Primary monitor's work area (the full screen minus the taskbar), as
    (left, top, right, bottom). Only the primary monitor, matching this
    machine's single-display setup (see CLAUDE.md Hardware/Environment)."""
    rect = wintypes.RECT()
    _user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    return rect.left, rect.top, rect.right, rect.bottom


SNAP_SETTLE_SECONDS = 0.2
SNAP_MAX_ATTEMPTS = 3


def _snap_window(hwnd, x: int, y: int, width: int, height: int) -> None:
    """Restore (un-maximize/un-minimize) then move+resize a window, verifying
    the result and retrying if the window didn't actually end up restored.

    NOACTIVATE keeps this from stealing focus from whatever the user was
    doing - the same reasoning as the overlay's own never-takes-focus design.

    The retry loop exists because of a real failure found live: asked to
    split-screen Discord (Electron, custom titlebar), ShowWindow(SW_RESTORE)
    and SetWindowPos both reported success and even set
    GetWindowPlacement().rcNormalPosition to the exact correct half-screen
    rect - but Discord's own window-state logic re-asserted itself as
    maximized right after, so what was actually on screen was still
    full-screen (plus its ~8px invisible resize-border overflow on every
    edge, GetWindowRect read (-8,-8)-(1928,1048) against an 1920x1080
    screen). A single ShowWindow+SetWindowPos call is not reliable against
    an app with its own custom maximize/restore handling; checking
    GetWindowPlacement's showCmd afterward is what actually catches this -
    GetWindowRect alone would have looked identical to a legitimate
    already-correct window if compared naively, since rcNormalPosition really
    was right the whole time.
    """
    for _attempt in range(SNAP_MAX_ATTEMPTS):
        _user32.ShowWindow(hwnd, _SW_RESTORE)
        _user32.SetWindowPos(hwnd, None, x, y, width, height, _SWP_NOZORDER | _SWP_NOACTIVATE)
        time.sleep(SNAP_SETTLE_SECONDS)
        if _show_cmd(hwnd) != _SW_SHOWMAXIMIZED:
            return
    log.warning(
        "split_screen: window kept re-maximizing itself after %d attempts "
        "(hwnd=%s) - it may have its own window-state logic fighting this.",
        SNAP_MAX_ATTEMPTS, hwnd,
    )


def _ensure_app_running(command: list[str], process: str | None) -> str | None:
    """Launch `command` if `process` isn't already running, and wait for it
    to appear. Returns None on success, or an error string on failure.

    A smaller sibling of open_app()'s launch logic: split_screen only needs
    the yes/no outcome, not open_app's richer "opened" vs "already running"
    wording, so this doesn't reuse open_app() itself.
    """
    if process and _process_running(process):
        return None
    try:
        subprocess.Popen(command)
    except OSError as exc:
        return f"could not start it: {exc}"
    if process is None:
        time.sleep(OPEN_APP_SETTLE_SECONDS)
        return None
    if _wait_for_process(process):
        return None
    return "the launch command ran but the app's process never appeared"


WINDOW_WAIT_SECONDS = 6.0
WINDOW_POLL_SECONDS = 0.25


def _wait_for_window(pids: set):
    """Poll _find_main_window for up to WINDOW_WAIT_SECONDS, returning as
    soon as a match appears. None means it never did.

    A process existing is not the same as its window being ready to find and
    reposition - confirmed live. Store/MSIX-launched apps (Spotify, Notion,
    Claude) route through explorer.exe's AppsFolder activation, an extra hop
    before the real window actually renders/uncloaks, so the process can be
    running well before _find_main_window would find anything. A single
    immediate check read that gap as "no window" - see split_screen()'s
    docstring for what that broke.
    """
    deadline = time.monotonic() + WINDOW_WAIT_SECONDS
    hwnd = _find_main_window(pids)
    while hwnd is None and time.monotonic() < deadline:
        time.sleep(WINDOW_POLL_SECONDS)
        hwnd = _find_main_window(pids)
    return hwnd


def split_screen(left: str, right: str, cfg: dict) -> str:
    """Snap two apps to the left and right halves of the screen, launching
    either one first if it isn't already running.

    Resolves both names through the same open_app allowlist open_app() uses
    (_resolve_app_entry), so this can never act on an arbitrary process name
    the model happens to type - only ever an app already vetted for
    open_app.

    Launching is a separate pass from window-finding, deliberately. Found
    live: asked for Spotify (left) + Chrome (right), Spotify launched but
    _find_main_window couldn't see its window yet (see _wait_for_window's
    docstring) - and the original single-pass version treated that as fatal
    and returned immediately, so Chrome was NEVER launched at all. Now both
    apps get launched regardless of how either one's window search goes.
    """
    resolved_sides = []
    for name in (left, right):
        resolved = _resolve_app_entry(name, cfg)
        if resolved is None:
            return f"Unknown app {name!r}. Known apps: {', '.join(app_names(cfg))}"
        resolved_sides.append(resolved)

    (left_name, left_command, left_process), (right_name, right_command, right_process) = resolved_sides

    if left_name == right_name:
        return f"Both sides resolved to the same app ({left_name!r}) - pick two different apps."

    for requested, _command, process in resolved_sides:
        if process is None:
            return (
                f"Can't split-screen {requested!r}: its open_app config entry "
                "has no process name to find its window by."
            )

    for requested, command, process in resolved_sides:
        error = _ensure_app_running(command, process)
        if error:
            return f"Could not open {requested} for split screen: {error}"

    hwnds = []
    for requested, _command, process in resolved_sides:
        pids = set(_process_pids(process))
        hwnd = _wait_for_window(pids)
        if hwnd is None:
            return f"{requested} is running, but no visible window was found to position."
        hwnds.append(hwnd)

    wa_left, wa_top, wa_right, wa_bottom = _get_work_area()
    half_width = (wa_right - wa_left) // 2
    height = wa_bottom - wa_top

    _snap_window(hwnds[0], wa_left, wa_top, half_width, height)
    _snap_window(hwnds[1], wa_left + half_width, wa_top, wa_right - wa_left - half_width, height)

    return f"Split the screen: {left_name} on the left, {right_name} on the right."


def build_split_screen_schema(cfg: dict) -> dict:
    """Built from config, same reasoning as build_open_app_schema: the list
    of apps the model is told about can never drift from what's actually
    allowlisted."""
    apps = ", ".join(app_names(cfg))
    return {
        "type": "function",
        "function": {
            "name": "split_screen",
            "description": (
                "Arrange two applications side by side on screen at once, "
                "one on the left half and one on the right half. Launches "
                "either app first if it isn't already open."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "left": {
                        "type": "string",
                        "description": (
                            "The app to put on the LEFT half, copied exactly "
                            "as the user said it. Do NOT substitute a "
                            f"different app. Currently installed apps are: {apps}"
                        ),
                    },
                    "right": {
                        "type": "string",
                        "description": (
                            "The app to put on the RIGHT half, copied exactly "
                            "as the user said it. Do NOT substitute a "
                            f"different app. Currently installed apps are: {apps}"
                        ),
                    },
                },
                "required": ["left", "right"],
            },
        },
    }


# --- headless Claude CLI helper --------------------------------------------


# The model used by any headless tool whose config block doesn't name one.
# Deliberately NOT the account default: this is the backstop that keeps a new
# tool (or a config block someone forgot to fill in) off Opus 5. Sonnet is the
# safe floor rather than haiku - haiku is faster and is used where it has been
# measured correct (calendar_events), but it REFUSED the Notion lookup 2 of 3
# times in benchmarking, so it is opt-in per tool, never the default.
DEFAULT_HEADLESS_MODEL = "sonnet"



def _run_headless_claude(label: str, prompt: str, settings: dict) -> str:
    """Shell out to the Claude Code CLI in headless mode ("-p" = print: one
    prompt in, one answer out, no interactive session) and return its answer
    as plain text.

    `label` (e.g. "Web search", "Calendar lookup") names the caller in any
    error message, since the model only ever sees this function's return
    value, never an exception.

    Shared by every tool that delegates to Claude instead of calling an API
    directly - `web_search` first, now also the Calendar/Gmail/Drive
    connector tools. Claude *synthesises* an answer instead of returning raw
    data, which is what we want to show in the overlay card, and it reuses
    the existing Claude subscription rather than needing separate API keys
    for each service.
    """
    cli = settings["cli"]
    timeout_seconds = settings["timeout_seconds"]
    resolved = shutil.which(cli)
    if resolved is None:
        return f"{label} is unavailable: the {cli!r} CLI was not found on PATH."

    # A list, never shell=True: the prompt is passed as one argv element, so a
    # misheard phrase full of quotes or ampersands is just text, not commands.
    command = [resolved, "-p", prompt, "--allowedTools", settings["allowed_tools"]]

    # Extra CLI flags, per tool, from config. Exists because the flags that make
    # a lookup faster are NOT the same for every tool: web_search wants every
    # MCP server skipped (it needs none of them), while the Gmail/Notion tools
    # obviously cannot have theirs taken away. Anything listed here is passed
    # through verbatim, before --model.
    command += list(settings.get("cli_flags", []))

    # Which Claude model answers this lookup, and the single biggest latency
    # lever these tools have (see docs/BUGS.md for the numbers).
    #
    # `--model` is ALWAYS passed - never omitted. Omitting it makes the CLI
    # fall through to whatever the signed-in account's default is, which on
    # this machine was Opus 5: far more model than a calendar lookup needs,
    # 2-4x slower, and Tyson's explicit instruction is to never use it. That
    # fallback is exactly how four tools stayed on Opus after the first pass
    # of this fix - config keys are easy to forget, so the guarantee lives
    # here in Python rather than in the config file, the same reasoning as
    # open_app's allowlist and _resolve_managed_path(): schema and config
    # wording only express an intention, Python is what binds.
    #
    # Verified over 18 benchmarked runs: every run with an explicit --model
    # billed only that model, every run without it billed Opus. (A little
    # haiku always shows up alongside it for the CLI's own internal
    # housekeeping - that isn't the answering model and can't be turned off.)
    model = settings.get("model") or DEFAULT_HEADLESS_MODEL
    command += ["--model", model]

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            # Without this, Windows decodes the CLI's output using the legacy
            # system codepage (cp1252) and mangles anything non-ASCII - "74°F"
            # came back as "74?F". errors="replace" keeps a bad byte from
            # raising mid-call.
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            # Run somewhere neutral. Claude Code reads a CLAUDE.md from its
            # working directory, so launching it inside this repo would make
            # it follow *this project's* instructions - it really did answer a
            # test query with "Hi Tyson" before this was set.
            cwd=tempfile.gettempdir(),
        )
    except subprocess.TimeoutExpired:
        return f"{label} timed out after {timeout_seconds}s."
    except OSError as exc:
        return f"{label} could not start: {exc}"

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:300]
        return f"{label} failed: {detail or 'no error output'}"

    answer = result.stdout.strip()
    return answer or f"{label} returned nothing."


# Headless mode means Claude can never ask a clarifying follow-up - it has to
# act on one shot. Left to itself it sometimes hedges instead of answering, so
# this pushes it to make a reasonable call on anything ambiguous and say what
# it assumed, rather than stalling.
_ONE_SHOT_INSTRUCTION = (
    "You cannot ask a follow-up question - this is a one-shot request. If "
    "anything is ambiguous (a date, a name, which item was meant), make the "
    "most reasonable interpretation and clearly state what you assumed."
)


# Fixes a real miss: "what am I doing next Sunday?" answered "nothing" while a
# Work shift sat on that exact day. Not a connector or CLI fault - the Calendar
# MCP's own list_events description says "time constraints should not be
# specified unless requested by the user" and recommends pageSize 10, so
# Claude dutifully read an UNBOUNDED, 10-event first page. Six daily "Working"
# events filled that page exactly, the asked-about day landed on page 2, and
# nothing fetched page 2 - so it truthfully reported what it had seen.
#
# The insidious part is that correctness depended on how crowded the days
# *before* the one asked about happened to be: the same question answered
# correctly a week earlier, and silently broke when a recurring shift was
# added. Bounding the query to the day being asked about is what makes the
# answer depend on the date instead. Full writeup in docs/BUGS.md.
#
# MUST stay on one line (no "\n") - a multi-line argument through claude.CMD
# silently breaks --allowedTools on Windows. See the newline bug in BUGS.md.
_CALENDAR_LOOKUP_INSTRUCTION = (
    "Always bound the lookup with explicit startTime and endTime covering "
    "exactly the day or period being asked about, in the calendar's own time "
    "zone. Never list events unbounded and scan the result: an unbounded list "
    "is paginated, so the day asked about can fall past the first page and "
    "look empty when it is not. If a response has a nextPageToken and you "
    "have not yet covered the whole period asked about, keep fetching pages "
    "before answering. Only report a day or period as free after a query "
    "bounded to that specific day or period came back empty. If two or more "
    "events have the same title and the same start and end time, they are "
    "likely duplicates rather than one event - mention that you found what "
    "looks like a duplicate and how many, instead of silently combining them "
    "into a single mention."
)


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
    """Answer a question that needs current information.

    This is the only tool that sends anything off this machine.
    """
    settings = cfg["tools"]["web_search"]
    # A single line, deliberately - joining with "\n\n" here silently broke
    # --allowedTools when this argument passes through claude.CMD (an npm
    # batch-script wrapper) via Python's subprocess.run(). The newline
    # apparently corrupts the wrapper's argument forwarding to the real
    # process, making it report "no permission" for tools that WERE granted.
    # The identical multi-line text worked fine typed directly into a shell -
    # this is specific to how Python's subprocess builds the Windows command
    # line for a list of arguments, not a Claude Code behaviour.
    prompt = f"{query} {_FRESHNESS_INSTRUCTION}"
    return _run_headless_claude(
        "Web search", prompt, settings
    )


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


# --- Google connector tools (Calendar / Gmail / Drive) ---------------------


# The exact --allowedTools MCP names in config/default_config.json are a best
# guess (this session's own connector tools are named e.g.
# "mcp__claude_ai_Google_Calendar__list_events") and were NOT confirmed live -
# the connectors were mid-outage when these tools were written. If a call
# below fails with something like "no permission" or "unknown tool", that
# naming is the first thing to check. See docs/CODEBASE.md.


# Asks for the day's events as DATA rather than as an answer, for the
# background prefetch (calendar_cache.py). The distinction matters: a cached
# sentence only answers the question it was written for, while a cached listing
# can answer any question about that day - see calendar_cache's docstring.
_CALENDAR_LISTING_INSTRUCTION = (
    "List every event on that day, one per line, as 'HH:MM-HH:MM Title' using "
    "the calendar's own time zone, or all-day events as 'All day Title'. If "
    "the day has no events at all, reply with exactly NONE. Output only those "
    "lines - no preamble, no summary, no commentary."
)


def _default_span(cfg: dict) -> calendar_dates.DateRange:
    """What "what's on my calendar?" means when it names no date at all.

    A horizon rather than a refusal: the question is common, and answering it
    with the next week of events is both useful and honest, since the range
    covered is stated in the reply.
    """
    settings = google_calendar.settings_for(cfg)
    days = int(settings.get("default_horizon_days", 7))
    today = datetime.date.today()
    return calendar_dates.DateRange(
        today, today + datetime.timedelta(days=days - 1), f"the next {days} days"
    )


def _calendar_via_api(query: str, cfg: dict) -> str:
    """Answer a calendar question straight from the Calendar REST API.

    The division of labour is the entire point of this path: **Python decides
    which dates the question is about, and the API returns exactly those days.**
    Neither model gets a say in the date any more, which is what structurally
    retires the paginated-empty-day and stale-follow-up bugs rather than
    pressuring them with prompt wording (docs/BUGS.md).

    The result is a listing plus the literal dates it covers - never a finished
    sentence. Phrasing stays with the local model in llm.py, exactly as it
    already does for the cached path, so any question about those days can be
    answered from one fetch.
    """
    settings = google_calendar.settings_for(cfg)
    span = calendar_dates.resolve(query) or _default_span(cfg)
    max_events = int(settings.get("max_events", 200))

    calendar = google_calendar.client(cfg)
    events = calendar.read(span, max_events=max_events)
    listing = google_calendar.format_range(events, span)

    # Disclosure, not decoration. The one thing that makes a resolved date safe
    # is that the user can see which date it resolved to - see the "next
    # Friday" note in calendar_dates.py.
    header = f"Schedule for {span.label} ({span.spoken_dates()}):"
    if not listing:
        return f"Nothing is scheduled for {span.label} ({span.spoken_dates()})."
    if len(events) >= max_events:
        listing += (
            f"\n\n(Stopped after {max_events} events - there may be more in "
            "this period.)"
        )
    return f"{header}\n{listing}"


def calendar_day_listing(day: str, cfg: dict) -> str:
    """One day's events as a compact listing, for the background prefetch.

    `day` is a plain word - "today" or "tomorrow" - and is resolved the same
    way the live path resolves it, so the cache and a live lookup can never
    disagree about which date a word meant.
    """
    settings = cfg["tools"]["calendar_events"]

    if google_calendar.enabled(cfg):
        span = calendar_dates.resolve(day)
        if span is None:
            raise RuntimeError(f"Calendar prefetch: could not resolve {day!r}")
        calendar = google_calendar.client(cfg)
        lines = google_calendar.format_day(
            calendar.read(span, max_events=int(settings.get("max_events", 200))),
            span.start,
        )
        return "\n".join(lines) if lines else f"No events scheduled {day}."

    prompt = (
        f"What is on my calendar {day}? "
        f"{_CALENDAR_LOOKUP_INSTRUCTION} {_CALENDAR_LISTING_INSTRUCTION}"
    )
    answer = _run_headless_claude("Calendar prefetch", prompt, settings)
    # Never cache an error string as if it were a schedule. Every failure from
    # the helper is prefixed with the label it was given.
    if answer.startswith("Calendar prefetch "):
        raise RuntimeError(answer)
    if answer.strip().upper() == "NONE":
        return f"No events scheduled {day}."
    return answer


def calendar_events(query: str, cfg: dict) -> str:
    """Look up events on the user's Google Calendar - read-only.

    Three paths, in order of cost: the background prefetch cache (instant), a
    direct Calendar API call (well under a second), and the original headless
    Claude subprocess (~19s), which now only runs as a fallback.
    """
    settings = cfg["tools"]["calendar_events"]

    # The common case - "what's on my calendar today/tomorrow" - may already be
    # sitting in the background cache. Only a question entirely about one
    # prefetched day qualifies, and the cached value states its own age;
    # anything else falls through. See calendar_cache.py.
    cache = calendar_cache.active()
    if cache is not None:
        cached = cache.lookup(query)
        if cached is not None:
            log.info("Calendar: answered from prefetch cache")
            return cached

    if google_calendar.enabled(cfg):
        try:
            return _calendar_via_api(query, cfg)
        except google_calendar.CalendarUnavailable as exc:
            # A setup problem - no token, a dead grant. Surfaced in words
            # rather than papered over with the slow path, because the slow
            # path working is exactly what would hide it: the assistant would
            # keep answering, 19s at a time, and nobody would know why.
            log.warning("Calendar: direct API unavailable: %s", exc)
            return str(exc)
        except Exception:
            # Anything transient - a network stall, a 5xx from Google. Here
            # falling back IS the right call: the question still gets answered.
            log.exception("Calendar: direct API failed, falling back to Claude")

    # Single-space joins, never "\n" - see _CALENDAR_LOOKUP_INSTRUCTION.
    prompt = f"{query} {_CALENDAR_LOOKUP_INSTRUCTION} {_ONE_SHOT_INSTRUCTION}"
    return _run_headless_claude(
        "Calendar lookup", prompt, settings
    )


CALENDAR_EVENTS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "calendar_events",
        "description": (
            "Look up events on the user's Google Calendar - upcoming events, "
            "a specific day, or events matching a search like a person's "
            "name. Read-only: never creates, changes, or deletes anything."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "What to look up, e.g. \"what's on my calendar "
                        "tomorrow\" or \"do I have a meeting with Sarah this "
                        "week\""
                    ),
                },
            },
            "required": ["query"],
        },
    },
}


def _confirm_yes_no(message: str) -> bool:
    """Block on a typed y/n at the console. This is the fallback confirm
    implementation - main.py's real run passes the overlay's
    UiBridge.confirm() instead (a clickable Confirm/Cancel button), so this
    only fires when nothing else was wired up (e.g. calling a tool directly
    from a script). Both share the same signature - message in, bool out -
    on purpose, so either can be dropped in via the `confirm` parameter
    below without the calling tool caring which one it got.

    Defaults to "no" on anything but an explicit y/yes - including a closed
    stdin (EOFError), since a tool with real side effects should never fire
    because confirmation couldn't be asked.
    """
    print(message)
    try:
        answer = input("Confirm? [y/N]: ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes")


# Named so llm.py can reference this as the default without reaching into a
# private, underscore-prefixed symbol.
DEFAULT_CONFIRM = _confirm_yes_no


# A live test asking for "work from 5 to 9 on Wednesday and Thursday" created
# FOUR events instead of two - one Python-level call, one confirmation, but
# the headless Claude session called the Calendar MCP's create_event tool
# twice per day on its own. Telling it explicitly not to duplicate/retry is
# what actually changes that - same class of fix as web_search's
# _FRESHNESS_INSTRUCTION, where granting a capability wasn't enough by itself.
_NO_DUPLICATE_INSTRUCTION = (
    "Create each distinct event EXACTLY ONCE - call the create-event tool "
    "exactly one time per distinct day/time described, never more. If the "
    "request covers multiple days, create exactly one event per day, then "
    "stop; do not retry or re-create an event you already created in this "
    "same request, even if you are unsure whether the first call succeeded."
)


def create_calendar_event(details: str, cfg: dict, confirm=DEFAULT_CONFIRM) -> str:
    """Create an event on the user's Google Calendar - the first tool in this
    project with a real, irreversible side effect, so it's gated by an
    explicit confirmation step per CLAUDE.md's safety rules.

    `confirm` defaults to the console y/n but is normally overridden by
    llm.run()'s own `confirm` argument, which main.py sets to the overlay's
    UiBridge.confirm() - a clickable Confirm/Cancel button instead of a
    console prompt. tools.py itself never imports anything UI-related, so
    it stays testable without a GUI.

    The confirmation echoes back the request text, not the event Claude will
    actually resolve (date/time/attendees) - we don't have those fields until
    after the write happens. A known, documented limitation; see
    docs/CODEBASE.md.
    """
    settings = cfg["tools"]["create_calendar_event"]
    if not confirm(f"Assistant wants to create this calendar event: {details!r}"):
        return "Cancelled - the user did not confirm creating this event."

    prompt = f"Create this calendar event: {details} {_ONE_SHOT_INSTRUCTION} {_NO_DUPLICATE_INSTRUCTION}"
    return _run_headless_claude(
        "Calendar event creation", prompt, settings,
    )


CREATE_CALENDAR_EVENT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "create_calendar_event",
        "description": (
            "Create a new event on the user's Google Calendar. This WRITES "
            "to a real calendar and asks the user to confirm before it runs "
            "- expect it to sometimes come back cancelled."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "details": {
                    "type": "string",
                    "description": (
                        "The event as the user described it, e.g. \"meeting "
                        "with Bob tomorrow at 3pm for an hour\" - include "
                        "everything they said about title, date, time, "
                        "duration, and attendees"
                    ),
                },
            },
            "required": ["details"],
        },
    },
}


# Deleting the wrong event is much harder to undo than creating an unwanted
# one, so this is stricter than _ONE_SHOT_INSTRUCTION: told to refuse and ask
# rather than guess when a description could match more than one event, and
# to respect recurring-series boundaries (delete the one occurrence described,
# not the whole series, unless the user actually asked for that).
# The "unless the choice doesn't matter" clause was added after this
# deadlocked live. Two near-identical events ("Hangout with Chris" and
# "Hanging out with Chris", same day, same 5-9pm slot) could not be told
# apart by any description, so every attempt was refused as ambiguous - and
# the refusal asked the user to "be more specific next time", which for true
# duplicates is impossible. Tyson said "it doesn't matter which" repeatedly
# and had no way to act on it: a safety rule with no escape hatch stops being
# a safety rule and becomes a dead end.
#
# The bounded escape: permission to pick applies to ONE event, and the answer
# must say which one went and how many are left, so "delete the duplicate"
# can never quietly become "delete both".
_DELETE_SAFETY_INSTRUCTION = (
    "Only delete an event if you can identify exactly one unambiguous match. "
    "If more than one event could match this description, do NOT delete "
    "anything - instead list the candidates you found and explain the "
    "ambiguity so the user can be more specific. EXCEPTION: if the request "
    "says the choice between similar events does not matter (for example "
    "\"it doesn't matter which\", \"either one\", \"just one of them\", "
    "\"they are duplicates\"), then delete exactly ONE of the matching "
    "events and state clearly which one you deleted and how many similar "
    "events are still left. Never delete more than one event per request, "
    "whatever the wording. If the matching event is part of a recurring "
    "series, delete only the single occurrence described, not the whole "
    "series, unless the user explicitly asked to delete the whole series."
)


def delete_calendar_event(details: str, cfg: dict, confirm=DEFAULT_CONFIRM) -> str:
    """Delete an event on the user's Google Calendar - a real, irreversible
    side effect, so it's gated by an explicit confirmation step per
    CLAUDE.md's safety rules, the same as create_calendar_event.

    `confirm` is the same injected dependency create_calendar_event uses -
    see that docstring for why it's not a direct UI import.

    Unlike create_calendar_event, this also grants search/list tools so
    Claude can find the event to delete - see _DELETE_SAFETY_INSTRUCTION for
    why it's told to refuse rather than guess when that search is ambiguous.
    """
    settings = cfg["tools"]["delete_calendar_event"]
    if not confirm(f"Assistant wants to delete this calendar event: {details!r}"):
        return "Cancelled - the user did not confirm deleting this event."

    # Gets _CALENDAR_LOOKUP_INSTRUCTION too: this tool has to *find* the event
    # before deleting it, using the same paginated list_events, so it has the
    # same exposure calendar_events had. Here the truncation fails safe (it
    # can't find the event, so _DELETE_SAFETY_INSTRUCTION makes it refuse
    # rather than delete something else) - but "I couldn't find it" about an
    # event that exists is still wrong, and bounding the search fixes it.
    prompt = (
        f"Delete this calendar event: {details} "
        f"{_CALENDAR_LOOKUP_INSTRUCTION} {_DELETE_SAFETY_INSTRUCTION}"
    )
    return _run_headless_claude(
        "Calendar event deletion", prompt, settings,
    )


DELETE_CALENDAR_EVENT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "delete_calendar_event",
        "description": (
            "Delete an event from the user's Google Calendar. This WRITES "
            "(deletes) on a real calendar and asks the user to confirm "
            "before it runs - expect it to sometimes come back cancelled, "
            "and it will refuse rather than guess if the description matches "
            "more than one event."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "details": {
                    "type": "string",
                    "description": (
                        "The event to delete as the user described it, e.g. "
                        "\"the duplicate work event on Wednesday\" or \"my "
                        "3pm meeting with Bob tomorrow\". Include everything "
                        "they said that identifies which event they mean, AND "
                        "copy through any words giving permission to choose "
                        "between similar events (\"it doesn't matter which\", "
                        "\"either one\", \"they're duplicates\"). Those words "
                        "are essential: without them a request about two "
                        "identical events is refused as ambiguous, so "
                        "dropping them leaves the user unable to delete "
                        "either one."
                    ),
                },
            },
            "required": ["details"],
        },
    },
}


def gmail_search(query: str, cfg: dict) -> str:
    """Search or read the user's Gmail - read-only."""
    settings = cfg["tools"]["gmail_search"]
    prompt = f"{query} {_ONE_SHOT_INSTRUCTION}"
    return _run_headless_claude(
        "Gmail search", prompt, settings
    )


GMAIL_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "gmail_search",
        "description": (
            "Search or read the user's Gmail - find emails matching a query, "
            "or summarize/read a specific email. Read-only: never sends, "
            "deletes, or modifies anything."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "What to find or read, e.g. \"emails from Sarah this "
                        "week\" or \"summarize the latest email about the "
                        "invoice\""
                    ),
                },
            },
            "required": ["query"],
        },
    },
}


# --- Notion connector tool -------------------------------------------------


# Note the naming shape differs from the Google connectors above: the Notion
# MCP tools are "mcp__claude_ai_Notion__notion-search" - underscores up to the
# server name, then HYPHENS inside the tool name, and the tool name repeats
# the "notion-" prefix. Guessing "..._search" or "...__search" by analogy with
# Gmail/Calendar would silently fail with a no-permission error, which is the
# same failure mode docs/BUGS.md warns about for guessed MCP names.
# Notion was the slowest tool in the project by a wide margin: 62.6s median
# over 3 trials, and the reason was visible in the turn count - 13 tool-calling
# turns, against 6 for a calendar lookup. Nothing scoped the lookup, so a plain
# "what did I edit recently" turned into a search followed by opening page
# after page to see what was in them. This is the same shape of fix as
# _CALENDAR_LOOKUP_INSTRUCTION: it says how to LOOK SOMETHING UP, never how to
# word the answer (see CLAUDE.md's tool-description convention).
#
# Measured with model="sonnet" (config), 3 trials each: sonnet alone 40.6s
# median / 3.7 turns, sonnet + this instruction 34.4s median / 3.0 turns, both
# correct 3/3. Honest reading: the big win is the model change, and THIS
# instruction's extra ~6s is within the run-to-run spread at 3 trials - it is
# kept because it reliably removed the wandering (turns 3.7 -> 3.0, worst case
# 41s -> 34.5s) and cannot make the answer wrong, not because 6s was proven.
_NOTION_LOOKUP_INSTRUCTION = (
    "Use the fewest tool calls that can answer this. For anything about what "
    "was recently edited, viewed, or worked on, call list-recent-pages and "
    "answer from the titles and timestamps it returns. Use search only to "
    "find specific content by topic. Do not fetch a page's full contents "
    "unless the question asks about what is inside that particular page."
)


def notion_search(query: str, cfg: dict) -> str:
    """Search and read the user's Notion workspace - read-only."""
    settings = cfg["tools"]["notion_search"]
    prompt = f"{query} {_NOTION_LOOKUP_INSTRUCTION} {_ONE_SHOT_INSTRUCTION}"
    return _run_headless_claude(
        "Notion search", prompt, settings
    )


NOTION_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "notion_search",
        "description": (
            # Deliberately lists several phrasings rather than one. drive_search
            # was dropped in Phase 4 because qwen2.5 wouldn't fire it for "what
            # is the most recent file in my drive" even though "search my drive
            # for X" worked - naming the shapes a request actually arrives in
            # is the fix that worked for open_app. Notion is used daily here,
            # so it's worth the wording investment Drive wasn't.
            "Search and read the user's Notion workspace. Use this for "
            "anything in their notes, docs, or project pages: finding a page "
            "by name or topic, reading what a specific page says, listing "
            "recently edited pages, or looking something up in a Notion "
            "database. Use it whenever the user says \"Notion\", or asks "
            "about their notes, docs, roadmap, or workspace. Read-only: "
            "never creates, edits, or deletes anything."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "What to find or read, e.g. \"find my project "
                        "roadmap page\", \"what does my meeting notes page "
                        "say about the deadline\", or \"what did I edit in "
                        "Notion recently\""
                    ),
                },
            },
            "required": ["query"],
        },
    },
}


def add_vault_note(note: str, fact: str, cfg: dict, confirm=DEFAULT_CONFIRM) -> str:
    """Append one fact to the persistent memory vault (src/assistant/vault.py)
    - gated by confirmation because a wrong or garbled fact becoming trusted
    memory later is the real risk here, not the write itself (which is
    already append-only and contained to the vault folder - see
    vault.add_note). Re-syncs the vault index immediately after writing so
    the new fact is retrievable in this same session, not only after the
    next restart.
    """
    if not confirm(f"Add to the memory vault ({note}): {fact!r}"):
        return "Cancelled - the user did not confirm adding this to the memory vault."

    result = vault.add_note(note, fact, cfg)
    vault.sync_index(cfg)
    return result


ADD_VAULT_NOTE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "add_vault_note",
        "description": (
            "Save a fact to the user's persistent memory vault, for future "
            "sessions to recall. ONLY use this when the user explicitly asks "
            "to remember, save, or add something to memory - never "
            "automatically as a side effect of an ordinary conversation. "
            "Asks the user to confirm before writing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note": {
                    "type": "string",
                    "description": (
                        "Which note this belongs to, e.g. \"tyson\" or "
                        "\"coffee-preferences\" - short, topic-like, no file "
                        "extension needed"
                    ),
                },
                "fact": {
                    "type": "string",
                    "description": "The fact to remember, as one clear sentence",
                },
            },
            "required": ["note", "fact"],
        },
    },
}


# reset_memory has no paired function here, unlike every other tool in this
# file: what it actually does is clear the running ConversationMemory
# instance, which lives only in main.py's closure, not anything derivable
# from cfg. llm.py's dispatch table wires this schema straight to the
# `reset_memory` callable injected into llm.run() (same injection pattern as
# `confirm`), so the schema still lives here with every other tool - only
# the implementation doesn't.
RESET_MEMORY_SCHEMA = {
    "type": "function",
    "function": {
        "name": "reset_memory",
        "description": (
            "Clear the assistant's short-term conversation memory - what it "
            "remembers from earlier in this session. Use this when the user "
            "asks to forget the conversation, start fresh, or clear memory. "
            "Does NOT affect the persistent memory vault."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}


def build_tool_schemas(cfg: dict) -> list[dict]:
    """Every tool schema, ready to pass to Ollama's `tools` parameter."""
    return [
        GET_CURRENT_TIME_SCHEMA,
        SEARCH_FILES_SCHEMA,
        OPEN_FILE_SCHEMA,
        DELETE_FILE_SCHEMA,
        RENAME_FILE_SCHEMA,
        MOVE_FILE_SCHEMA,
        build_open_app_schema(cfg),
        build_split_screen_schema(cfg),
        WEB_SEARCH_SCHEMA,
        CALENDAR_EVENTS_SCHEMA,
        CREATE_CALENDAR_EVENT_SCHEMA,
        DELETE_CALENDAR_EVENT_SCHEMA,
        GMAIL_SEARCH_SCHEMA,
        NOTION_SEARCH_SCHEMA,
        ADD_VAULT_NOTE_SCHEMA,
        RESET_MEMORY_SCHEMA,
    ]
