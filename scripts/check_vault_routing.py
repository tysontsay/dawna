"""Offline checks for vault routing and note chunking.

These are the two pieces of vault retrieval that are pure Python - no
embedding model, no Ollama, no network - and they are where the correctness
now lives, so they get tested exhaustively.

Background (docs/BUGS.md): retrieval used to decide "should I use this
memory?" purely from a similarity score. That fails in both directions at
once, and both failures were measured on the real vault:

    "who am I"                    0.439 - correctly judged to resemble
                                  nothing specific, so memory was skipped.
                                  But memory is what should answer it.
    "what did I edit in Notion?"  0.504 against the Projects section, which
                                  really does discuss Notion. But a tool
                                  should answer it, not an old note.

The false positive outscored the true positive and BOTH scores were correct,
so no threshold separates them. route() handles those two cases by intent
instead, and similarity now only ranks what's left.

Run: python scripts/check_vault_routing.py
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from assistant import vault  # noqa: E402

failures: list[str] = []


def check(label: str, got, want) -> None:
    if got == want:
        print(f"ok   {label}")
    else:
        failures.append(f"{label}: got {got!r}, wanted {want!r}")
        print(f"FAIL {label}: got {got!r}, wanted {want!r}")


print("--- 'tell me about myself': served from the profile, never scored ---")
for q in [
    "who am I",
    "Who am I?",
    "what do you know about me",
    "What do you know about me?",
    "tell me about myself",
    "what do you remember about me",
]:
    check(f"{q!r}", vault.route(q), vault.ROUTE_PROFILE)

print("\n--- questions about Dawna herself: served from the capabilities note ---")
for q in [
    "what can you do",
    "What can you do?",
    "what tools do you have",
    "what are your capabilities",
    "what are you able to help me with",
]:
    check(f"{q!r}", vault.route(q), vault.ROUTE_CAPABILITIES)

print("\n--- a tool answers these, so memory must be skipped entirely ---")
for q in [
    "what's on my calendar tomorrow?",
    "what did I edit in Notion recently?",
    "do I have any unread emails",
    "search my files for my resume",
    "open spotify",
    "what time is it",
    "what's the weather in Toronto",
    "split the screen with chrome and vscode",
    "am I free today",
]:
    check(f"{q!r}", vault.route(q), vault.ROUTE_TOOL)

print("\n--- everything else falls through to similarity ranking ---")
for q in [
    "who is Vivian",
    "what GPU do I use for AI work",
    "what programming languages do I know",
    "what kind of code style do I prefer",
    "am I good at chess",
    "what brands do I wear",
    "where do I go to school",
    "how do I make sourdough bread",
    "what is the capital of France",
]:
    check(f"{q!r}", vault.route(q), None)

print("\n--- intent beats a stray tool keyword (ordering inside route()) ---")
# "what do you do" is a capability question even though "do" is everywhere;
# a profile question must not be hijacked by an incidental tool word.
check("'what can you do today' -> capabilities",
      vault.route("what can you do today"), vault.ROUTE_CAPABILITIES)
check("'who am I, and what's on my calendar' -> profile",
      vault.route("who am I, and what's on my calendar"), vault.ROUTE_PROFILE)

print("\n--- chunking ---")
NOTE = """# Tyson

Some preamble line here.

## Identity
- Lives in Irvine.

## Hobbies
- Plays chess.
"""
chunks = dict(vault._chunks("people/tyson.md", NOTE))
check("splits into preamble + 2 sections", len(chunks), 3)
check("section keys are note#heading",
      sorted(k for k in chunks if k.endswith(("Identity", "Hobbies"))),
      ["people/tyson.md#Hobbies", "people/tyson.md#Identity"])
check("note title is prepended to each section",
      chunks["people/tyson.md#Hobbies"].startswith("Tyson - Hobbies"), True)
check("section body is kept", "Plays chess" in chunks["people/tyson.md#Hobbies"], True)
check("a section does NOT carry other sections' text",
      "chess" in chunks["people/tyson.md#Identity"], False)

FLAT = "# A fact\n\nTyson prefers tabs over spaces.\n"
flat_chunks = vault._chunks("notes/fact.md", FLAT)
check("a note with no '##' stays one chunk", len(flat_chunks), 1)
check("that chunk keeps the whole note", "tabs over spaces" in flat_chunks[0][1], True)

print("\n--- index versioning ---")
check("INDEX_VERSION is set", isinstance(vault.INDEX_VERSION, int), True)
check("empty index has the current version",
      vault._empty_index()["version"], vault.INDEX_VERSION)
check("empty index has both sections",
      sorted(vault._empty_index()), ["chunks", "notes", "version"])

print("\n--- index keys are POSIX, so constants compare on Windows ---")
# Regression: str(Path.relative_to()) yields BACKSLASHES on Windows, so
# SELF_KNOWLEDGE_NOTE ("dawna/capabilities.md") never matched an index key
# and the capabilities note went on competing on similarity for days despite
# being explicitly excluded. sync_index() uses .as_posix() now.
BACKSLASH = chr(92)
check("SELF_KNOWLEDGE_NOTE uses forward slashes",
      BACKSLASH not in vault.SELF_KNOWLEDGE_NOTE, True)
check("default profile_note uses forward slashes",
      BACKSLASH not in vault._profile_note({}), True)
check("chunk key preserves a posix note path",
      vault._chunks("dawna/capabilities.md", "# X\n\nbody\n")[0][0],
      "dawna/capabilities.md")

print()
if failures:
    for f in failures:
        print("FAILURE:", f)
    raise SystemExit(1)
print("PASS")
