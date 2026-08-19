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
from pathlib import Path

import ollama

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


def _load_index(cfg: dict) -> dict:
    path = _index_path(cfg)
    if path is None or not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _save_index(cfg: dict, index: dict) -> None:
    path = _index_path(cfg)
    if path is None:
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump(index, f)


def _embed(cfg: dict, text: str) -> list[float]:
    # timeout set explicitly for the same reason llm.py's chat client sets
    # one - ollama.Client defaults to no timeout at all, so a stalled
    # request would otherwise block the whole pipeline forever (this call
    # runs before the chat loop on every turn). See docs/BUGS.md.
    client = ollama.Client(host=cfg["llm"]["ollama_url"], timeout=cfg["llm"]["request_timeout_seconds"])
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
        rel = str(note_path.relative_to(folder))
        seen.add(rel)
        text = note_path.read_text(encoding="utf-8")
        content_hash = _hash(text)
        existing = index.get(rel)
        if existing and existing["hash"] == content_hash:
            continue
        index[rel] = {"hash": content_hash, "vector": _embed(cfg, text)}
        log.info("Vault: (re)embedded %s", rel)

    for rel in [r for r in index if r not in seen]:
        del index[rel]
        log.info("Vault: dropped %s from index (note no longer exists)", rel)

    _save_index(cfg, index)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def retrieve(query: str, cfg: dict) -> str | None:
    """The single best-matching note's content, or None if nothing clears
    memory.vault.min_similarity (including "no vault configured" and "vault
    is empty"). The comparison is plain arithmetic against vectors already
    computed by sync_index() - only the query itself gets embedded here, so
    this stays fast regardless of vault size."""
    folder = _vault_folder(cfg)
    settings = _settings(cfg)
    if folder is None or not settings:
        return None

    index = _load_index(cfg)
    if not index:
        return None

    query_vector = _embed(cfg, query)

    best_rel, best_score = None, -1.0
    for rel, entry in index.items():
        score = _cosine_similarity(query_vector, entry["vector"])
        if score > best_score:
            best_rel, best_score = rel, score

    if best_rel is None or best_score < settings.get("min_similarity", 0.5):
        return None

    log.info("Vault: retrieved %s (similarity %.3f)", best_rel, best_score)
    return (folder / best_rel).read_text(encoding="utf-8")


def _resolve_note_path(relative: str, cfg: dict) -> Path | None:
    """Contain a model-supplied note name to the vault folder - the same
    resolve()-then-is_relative_to() pattern tools._resolve_managed_path uses
    for file management, closing '..'/symlink escapes the same way."""
    folder = _vault_folder(cfg)
    if folder is None:
        return None

    cleaned = relative.strip().strip('"')
    if not cleaned.lower().endswith(".md"):
        cleaned += ".md"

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
