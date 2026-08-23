"""Persistent, cross-session memory: a folder of markdown notes (an Obsidian
vault) Dawna can retrieve from on every turn, on top of the short-term
ConversationMemory in memory.py. Read access is automatic; writes only
happen through tools.add_vault_note, which is confirm-gated - see its
docstring for why.

Retrieval is embedding-based rather than a model-driven "read this file"
tool call: a small local embedding model turns the live question into one
vector and compares it against vectors already computed for each note, in
plain Python, before the chat model is ever invoked. This was chosen over a
model-driven "roadmap + fetch" pattern after live testing showed that
approach was both 4-5x slower and caused the model to call the wrong tool
entirely (notion_search instead of the intended fetch tool) - see
docs/BUGS.md.

Embedding a note happens once, when it is new or its content has changed
(checked by content hash), not on every turn - only the short live query
gets embedded per call. See docs/CODEBASE.md.
"""

import hashlib
import json
import logging
import re
from pathlib import Path

from . import ollama_client

log = logging.getLogger(__name__)


def _settings(cfg: dict) -> dict | None:
    return cfg.get("memory", {}).get("vault")


def _vault_folder(cfg: dict) -> Path | None:
    """The vault folder, created on first use if it doesn't exist yet.
    Returns None on a config with no vault block (e.g. an old settings.json
    or a test fixture), same degrade-gracefully pattern as
    tools._quarantine_folder."""
    settings = _settings(cfg)
    if not settings or not settings.get("folder"):
        return None
    folder = Path(settings["folder"]).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    return folder.resolve()


def _index_path(cfg: dict) -> Path | None:
    folder = _vault_folder(cfg)
    if folder is None:
        return None
    # Sits inside the vault folder itself so it travels with it and resets
    # by deleting one file. Not a .md file, so the note glob below never
    # picks it up as a note.
    return folder / ".dawna_index.json"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Bumped whenever the index's SHAPE changes, so an index written by an older
# version is thrown away and rebuilt rather than silently misread. Version 2
# stores one vector per SECTION of a note instead of one per note - see
# _chunks() for why that mattered. Version 3 keys notes by POSIX path, so
# comparisons against constants like SELF_KNOWLEDGE_NOTE work on Windows.
INDEX_VERSION = 3


def _empty_index() -> dict:
    return {"version": INDEX_VERSION, "notes": {}, "chunks": {}}


def _load_index(cfg: dict) -> dict:
    path = _index_path(cfg)
    if path is None or not path.exists():
        return _empty_index()
    try:
        with open(path, encoding="utf-8") as f:
            index = json.load(f)
    except (json.JSONDecodeError, OSError):
        # A truncated or hand-mangled index must never crash startup - the
        # worst case is re-embedding every note, which is seconds of work.
        log.warning("Vault: index unreadable - rebuilding from scratch")
        return _empty_index()
    if index.get("version") != INDEX_VERSION:
        log.info("Vault: index written by an older version - rebuilding")
        return _empty_index()
    return index


def _save_index(cfg: dict, index: dict) -> None:
    path = _index_path(cfg)
    if path is None:
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump(index, f)


def _embed(cfg: dict, text: str) -> list[float]:
    # A SHARED client, not a fresh one per call: constructing an ollama.Client
    # measured 0.254s on this rig - 84% of this function's total cost, paid on
    # every single turn since retrieve() runs ahead of the chat call. See
    # ollama_client.py for the numbers. It also carries the request timeout,
    # without which a stalled request blocks forever (docs/BUGS.md).
    client = ollama_client.get_client(cfg)
    # keep_alive for the same reason llm.py sets it: this call runs on EVERY
    # turn before the chat model is touched, so an evicted embedding model
    # adds its own reload delay to the front of every single utterance.
    # Measured: retrieve() was 0.37s with the model resident vs 2.28s when it
    # had to come back from disk. It's only ~0.3GB, so keeping it pinned is
    # cheap. See docs/BUGS.md.
    response = client.embed(
        model=_settings(cfg)["embedding_model"], input=text,
        keep_alive=cfg["llm"]["keep_alive"],
    )
    return response["embeddings"][0]


def _chunks(rel: str, text: str) -> list[tuple[str, str]]:
    """Split one note into (key, text) pairs, one per '##' section.

    THE reason this exists: an embedding is a single point representing the
    average meaning of whatever text it is given. A note covering seven
    unrelated topics - identity, hardware, projects, family, hobbies - lands
    at the average of all of them, which is close to none of them. Measured
    on the real profile note: "who is Vivian" scored 0.389 against a note
    containing the sentence "Vivian - Tyson's stepmom and the clinic
    manager", i.e. below the retrieval threshold with the answer sitting
    right there in the text. Split the identical text into sections and the
    same query scores 0.520 against the People section. Nothing about the
    embedding model changed; it was being asked to represent too much at
    once. See docs/BUGS.md.

    The note's '#' title is prepended to every chunk because a bare section
    heading is ambiguous on its own - "Hobbies" could belong to anyone,
    "Tyson - Hobbies" could not.

    A note with no '##' headings stays a single chunk, which is both the
    sensible default and what short notes (one fact, added by
    add_vault_note) should do anyway.
    """
    title = next(
        (line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("# ")),
        rel,
    )
    sections = re.split(r"^## ", text, flags=re.M)
    if len(sections) == 1:
        return [(rel, text)]

    chunks = []
    # sections[0] is whatever sits above the first '##' - the title and any
    # preamble. Kept as its own chunk when it has real content, so a fact
    # written before the first heading is not silently unindexed.
    preamble = sections[0].strip()
    if len(preamble.splitlines()) > 1:
        chunks.append((f"{rel}#", preamble))
    for section in sections[1:]:
        heading, _, body = section.partition("\n")
        heading = heading.strip()
        chunks.append((f"{rel}#{heading}", f"{title} - {heading}\n{body.strip()}"))
    return chunks


def sync_index(cfg: dict) -> None:
    """(Re)embed every vault note whose content is new or has changed since
    the last sync, and drop index entries for notes that no longer exist.
    Safe to call repeatedly - an unchanged note costs one hash comparison,
    nothing more, so this being called on every startup is not wasted work.

    Called once at Dawna startup (main.py), and again right after any vault
    write (tools.add_vault_note), so a note added mid-session is retrievable
    immediately rather than only after the next restart. A note edited by
    hand in Obsidian while Dawna is already running is NOT picked up until
    the next sync - there is no live file-watcher here.
    """
    folder = _vault_folder(cfg)
    if folder is None:
        return

    index = _load_index(cfg)
    seen = set()
    for note_path in folder.rglob("*.md"):
        # as_posix(), NOT str(): on Windows str() yields backslashes, which
        # silently broke every comparison against a forward-slash constant -
        # SELF_KNOWLEDGE_NOTE ("dawna/capabilities.md") never matched, so the
        # capabilities note kept competing on similarity despite being
        # explicitly excluded. Keys are platform-independent now.
        rel = note_path.relative_to(folder).as_posix()
        seen.add(rel)
        text = note_path.read_text(encoding="utf-8")
        content_hash = _hash(text)
        if index["notes"].get(rel) == content_hash:
            continue

        # The note changed (or is new), so drop all of its old sections
        # before re-adding - otherwise a renamed or deleted heading would
        # leave an orphaned chunk in the index forever.
        for key in [k for k, c in index["chunks"].items() if c["note"] == rel]:
            del index["chunks"][key]

        for key, chunk_text in _chunks(rel, text):
            index["chunks"][key] = {
                "note": rel,
                "text": chunk_text,
                "vector": _embed(cfg, chunk_text),
            }
        index["notes"][rel] = content_hash
        log.info("Vault: (re)embedded %s (%d sections)", rel,
                 sum(1 for c in index["chunks"].values() if c["note"] == rel))

    for rel in [r for r in index["notes"] if r not in seen]:
        del index["notes"][rel]
        for key in [k for k, c in index["chunks"].items() if c["note"] == rel]:
            del index["chunks"][key]
        log.info("Vault: dropped %s from index (note no longer exists)", rel)

    _save_index(cfg, index)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


# --- routing, which happens BEFORE any similarity is computed -------------
#
# Similarity answers "how alike is this wording?". What retrieval actually
# needs to know is "should this memory be used?". Those are different
# questions, and measuring the first to decide the second fails in two
# directions at once - both of which were measured on the real vault:
#
#   "who am I"                        -> 0.439, correctly judged to resemble
#                                       nothing in particular, so memory was
#                                       skipped. But memory is exactly what
#                                       should answer it.
#   "what did I edit in Notion?"      -> 0.504 against the Projects section,
#                                       which really does discuss Notion. But
#                                       notion_search should answer it, not a
#                                       note written weeks ago.
#
# The false positive outscored the true positive and BOTH scores were right,
# so no threshold can separate them. The fix is not a better number, it's to
# stop asking similarity to make this call: recognise the two intents that
# similarity provably cannot handle, and let it rank only what's left - which
# is specific factual lookups, the thing it is genuinely good at ("who is
# Vivian" 0.520, "what GPU do I use" 0.550). Same shape as
# calendar_cache.day_for_query(): cheap deterministic matching first, and it
# refuses rather than guesses. See docs/BUGS.md.

# A question naming one of these is a job for a TOOL, and the tool's live
# answer beats anything a note can say. Memory is skipped entirely.
_TOOL_DOMAIN_PATTERNS = (
    r"\bcalendar\b", r"\bschedule\b", r"\bmeeting\b", r"\bappointment\b",
    r"\bemail\b", r"\bemails\b", r"\bgmail\b", r"\binbox\b", r"\bunread\b",
    r"\bnotion\b",
    r"\bfile\b", r"\bfiles\b", r"\bfolder\b", r"\bdocument\b",
    r"\bopen\b", r"\blaunch\b", r"\bsplit\b",
    r"\bweather\b", r"\bsearch the web\b", r"\bgoogle\b",
    r"\bwhat time\b", r"\btoday\b", r"\btomorrow\b",
)

# "Tell me about myself" - vague by nature, so it scores low against every
# specific passage. The whole profile is the right answer.
_PROFILE_INTENT_PATTERNS = (
    r"\bwho am i\b",
    r"\bwhat do you know about me\b",
    r"\bwhat do you know about myself\b",
    r"\btell me about me\b",
    r"\btell me about myself\b",
    r"\bwhat have you got on me\b",
    r"\bwhat's in your memory\b",
    r"\bwhat do you remember about me\b",
)

# Questions about Dawna herself. Served from the generated capabilities note
# by intent, and that note is kept OUT of the similarity pool entirely - it
# lists every tool by name, so it is semantically close to every tool query
# and was the single worst false positive measured (0.540).
_CAPABILITY_INTENT_PATTERNS = (
    r"\bwhat can you do\b",
    r"\bwhat are you able to\b",
    r"\bwhat tools do you have\b",
    r"\byour capabilities\b",
    r"\bwhat are your (?:tools|abilities|capabilities|features)\b",
    r"\bcan you help me with\b",
    r"\bwhat do you do\b",
)

ROUTE_TOOL = "tool"
ROUTE_PROFILE = "profile"
ROUTE_CAPABILITIES = "capabilities"


def _matches(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(p, text) for p in patterns)


def route(query: str) -> str | None:
    """Which fixed answer this question wants, or None to fall through to
    similarity ranking.

    Order matters. The intent checks run BEFORE the tool-domain check,
    because "what can you do" legitimately contains no tool word but
    "what do you know about me" could plausibly pick one up from an
    unrelated clause - and an intent match is a much stronger signal than a
    stray keyword. Kept dependency-free (no clock, no network, no config)
    so it can be tested exhaustively - see scripts/check_vault_routing.py.
    """
    text = query.lower()
    if _matches(text, _CAPABILITY_INTENT_PATTERNS):
        return ROUTE_CAPABILITIES
    if _matches(text, _PROFILE_INTENT_PATTERNS):
        return ROUTE_PROFILE
    if _matches(text, _TOOL_DOMAIN_PATTERNS):
        return ROUTE_TOOL
    return None


def _profile_note(cfg: dict) -> str:
    settings = _settings(cfg) or {}
    return settings.get("profile_note", "people/tyson.md")


def _read_note(cfg: dict, rel: str) -> str | None:
    folder = _vault_folder(cfg)
    if folder is None:
        return None
    path = folder / rel
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


def retrieve(query: str, cfg: dict) -> str | None:
    """The best memory to answer this question with, or None for "use no
    memory" (which also covers no vault configured and an empty vault).

    Three paths, in order: a recognised intent is served directly, a
    tool-domain question gets nothing, and anything else is ranked by
    similarity across note SECTIONS. Only the query is embedded here -
    section vectors are precomputed by sync_index() - so this stays fast
    regardless of vault size.
    """
    folder = _vault_folder(cfg)
    settings = _settings(cfg)
    if folder is None or not settings:
        return None

    destination = route(query)
    if destination == ROUTE_TOOL:
        log.info("Vault: skipped (a tool answers this)")
        return None
    if destination == ROUTE_CAPABILITIES:
        log.info("Vault: routed to %s by intent", SELF_KNOWLEDGE_NOTE)
        return _read_note(cfg, SELF_KNOWLEDGE_NOTE)
    if destination == ROUTE_PROFILE:
        rel = _profile_note(cfg)
        log.info("Vault: routed to %s by intent", rel)
        return _read_note(cfg, rel)

    index = _load_index(cfg)
    if not index["chunks"]:
        return None

    query_vector = _embed(cfg, query)

    best_key, best_score = None, -1.0
    for key, chunk in index["chunks"].items():
        # The capabilities note is served by intent above and deliberately
        # never competes on similarity - it names every tool, so it drifts
        # toward every tool question.
        if chunk["note"] == SELF_KNOWLEDGE_NOTE:
            continue
        score = _cosine_similarity(query_vector, chunk["vector"])
        if score > best_score:
            best_key, best_score = key, score

    if best_key is None or best_score < settings.get("min_similarity", 0.5):
        return None

    log.info("Vault: retrieved %s (similarity %.3f)", best_key, best_score)
    # The SECTION, not the whole note: it's what actually matched, and it
    # keeps the injection to a few hundred characters instead of several
    # thousand on every turn.
    return index["chunks"][best_key]["text"]


# The one note in the vault that Dawna writes herself, wholesale, every
# startup. Everything else in the vault is Tyson's - hand-written in Obsidian
# or appended one fact at a time through add_vault_note.
SELF_KNOWLEDGE_NOTE = "dawna/capabilities.md"


def write_self_knowledge(schemas: list[dict], cfg: dict) -> None:
    """Regenerate the capabilities note from the REAL tool registry.

    Exists because asked "what are your capabilities?" Dawna improvised a
    plausible, ungrounded answer - and retrieved the note about *Tyson* to
    answer a question about *herself*, since nothing about her existed in the
    vault. Generating this from `tools.build_tool_schemas()` means the answer
    can't drift from what she can actually do: add or remove a tool and this
    note follows on the next startup. See docs/BUGS.md.

    Takes `schemas` as an argument rather than importing tools: tools.py
    already imports this module, so importing it back would be a circular
    import. main.py has both and passes the schemas in.

    This is the ONLY place the vault is overwritten rather than appended to -
    it's derived data and must mirror the registry exactly, unlike a note
    Tyson wrote. The path is hardcoded to SELF_KNOWLEDGE_NOTE so this can
    never clobber anything else, and the file says so at the top.
    """
    folder = _vault_folder(cfg)
    if folder is None:
        return

    lines = [
        "# What Dawna Can Do",
        "",
        "<!-- AUTO-GENERATED from the tool registry on every startup.",
        "     Do not hand-edit: your changes will be overwritten.",
        "     To change what's here, add or remove a tool in tools.py. -->",
        "",
        "These are Dawna's real capabilities, tools, and abilities - what she",
        "can and cannot do for the user. She has exactly these tools and no",
        "others:",
        "",
    ]
    for schema in schemas:
        fn = schema["function"]
        lines.append(f"- **{fn['name']}** - {fn.get('description', '').strip()}")
    lines.append("")
    lines.append(
        "She cannot do anything outside this list. She has no spoken voice "
        "output and no wake word - she is push-to-talk only."
    )

    path = folder / SELF_KNOWLEDGE_NOTE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _resolve_note_path(relative: str, cfg: dict) -> Path | None:
    """Contain a model-supplied note name to the vault folder - the same
    resolve()-then-is_relative_to() pattern tools._resolve_managed_path uses
    for file management, closing '..'/symlink escapes the same way.

    A BARE name (no folder in it) matches an existing note anywhere in the
    vault before falling back to creating one at the top level. Without this,
    add_vault_note("tyson", ...) created a second, competing tyson.md at the
    root while the real note sat in people/ - and the duplicate then won
    retrieval and produced wrong answers about the user. The model has no idea
    how the vault is organised and shouldn't need to; matching by name is what
    makes "remember this about me" land in the note that already exists.
    See docs/BUGS.md.
    """
    folder = _vault_folder(cfg)
    if folder is None:
        return None

    cleaned = relative.strip().strip('"').replace("\\", "/")
    if not cleaned.lower().endswith(".md"):
        cleaned += ".md"

    # Bare name -> prefer an existing note with that stem, wherever it lives.
    # Sorted for determinism: if two notes somehow share a stem, always pick
    # the same one rather than whatever the filesystem happens to yield first.
    if "/" not in cleaned:
        stem = cleaned[:-3].lower()
        for existing in sorted(folder.rglob("*.md")):
            if existing.stem.lower() == stem:
                return existing.resolve()

    try:
        candidate = (folder / cleaned).expanduser().resolve()
    except (OSError, ValueError):
        return None

    if candidate != folder and not candidate.is_relative_to(folder):
        return None
    return candidate


def add_note(relative_path: str, fact: str, cfg: dict) -> str:
    """Append-only write: create the note (with a heading) if it doesn't
    exist yet, otherwise add `fact` as one more bullet. Never overwrites
    existing content, so a wrong or garbled write can't destroy what was
    already there - same non-destructive philosophy as delete_file's
    quarantine-not-delete. Does NOT re-sync the index itself; the caller
    (tools.add_vault_note) does that once after the write."""
    path = _resolve_note_path(relative_path, cfg)
    if path is None:
        return "Refused: could not resolve a safe note path in the memory vault."

    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        title = path.stem.replace("-", " ").replace("_", " ").title()
        path.write_text(f"# {title}\n\n- {fact}\n", encoding="utf-8")
    else:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"- {fact}\n")

    return f"Added to {path.name} in the memory vault."
