"""Check queued confirmations and multi-round tool calling in llm.run().

Two behaviours that are hard to see by hand, because both need the model to
ask for several things at once:

  1. **A queue of gates.** If one utterance triggers five deletions, the user
     should get five separate confirmations, each labelled "(n of 5)" so a
     queue is distinguishable from a stuck UI.
  2. **Chaining.** "Delete my old drafts" needs search_files FIRST and then
     delete_file on what it found. The original single-round loop could not
     express that - it got one shot at tools and then had to answer.

Ollama is replaced with a scripted fake client, so this runs with no GPU, no
model, and no network, and the tool calls are exactly the ones we choose.
Files live in a temp directory; nothing real is touched.

Run from the repo root:

    .venv\\Scripts\\python.exe scripts\\check_confirm_queue.py

Exits non-zero if any case regresses.
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from assistant import llm  # noqa: E402
from assistant.config import load_config  # noqa: E402

failures = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    """Detail is printed only on failure - a passing check that prints its
    failure message anyway is how you end up trusting a broken test."""
    global failures
    if not condition:
        failures += 1
    print(f"{'ok  ' if condition else 'FAIL'} {label}" + ("" if condition else f"  [{detail}]"))


def _tool_call(name: str, **args) -> dict:
    return {"function": {"name": name, "arguments": args}}


class FakeClient:
    """Replays a scripted list of responses, one per chat() call."""

    def __init__(self, script):
        self.script = list(script)
        self.calls_seen = []

    def __call__(self, *_a, **_kw):   # stands in for ollama_client.get_client(cfg)
        return self

    def chat(self, model, messages, tools=None, think=None, options=None, keep_alive=None):
        self.calls_seen.append({"had_tools": tools is not None})
        if not self.script:
            return {"message": {"content": "(script exhausted)"}}
        return self.script.pop(0)

    def embed(self, model, input, keep_alive=None):
        # Only reached if a test's cfg points memory.vault.folder at a real,
        # non-empty vault - vault.retrieve() short-circuits to None before
        # embedding anything if the folder is missing or has no indexed
        # notes, which is the isolation this script relies on below. Present
        # anyway so a future test that DOES want vault content doesn't have
        # to rediscover this the same way this one did.
        return {"embeddings": [[0.0] * 768]}


def main() -> int:
    cfg = load_config()

    with tempfile.TemporaryDirectory() as tmp:
        managed = Path(tmp).resolve() / "managed"
        managed.mkdir(parents=True)
        cfg["tools"]["manage_files"] = {"roots": [str(managed)]}
        # Redirected to an empty temp folder, same reason as manage_files
        # above: without this, llm.run() -> vault.retrieve() would read the
        # REAL memory vault (a real folder on this machine, not a fixture),
        # which is both wrong test isolation and pointless network chatter
        # for a script that's supposed to run with no GPU/model/network. An
        # empty folder means retrieve() short-circuits to None before ever
        # touching FakeClient.embed().
        cfg["memory"]["vault"] = {"folder": str(Path(tmp).resolve() / "vault")}

        targets = []
        for i in range(5):
            f = managed / f"draft_{i}.txt"
            f.write_text("x", encoding="utf-8")
            targets.append(f)

        # rename_file, not delete_file, drives the queue cases below. Both are
        # in tools.CONFIRM_REQUIRED and gate identically, but delete_file
        # refuses *before* the gate when send2trash isn't installed - correct
        # behaviour (don't ask someone to confirm something you can't do) that
        # would silently make every assertion here vacuous on a machine
        # without it. rename_file needs no optional dependency, so these stay
        # meaningful everywhere. delete_file's own rules are covered in
        # scripts/check_file_management.py.
        print("--- five renames in one utterance ---")
        seen = []

        def record_and_decline(message: str) -> bool:
            seen.append(message)
            return False   # decline everything: nothing should change

        script = [
            {"message": {"tool_calls": [
                _tool_call("rename_file", path=str(t), new_name=f"kept_{i}.txt")
                for i, t in enumerate(targets)
            ]}},
            {"message": {"content": "Done."}},
        ]
        fake = FakeClient(script)
        original_client = llm.ollama_client.get_client
        llm.ollama_client.get_client = lambda cfg: fake
        try:
            llm.run("rename my old drafts", cfg, confirm=record_and_decline)
        finally:
            llm.ollama_client.get_client = original_client

        check("one confirmation per file", len(seen) == 5, f"got {len(seen)}")
        labelled = [f"({i} of 5)" in m for i, m in enumerate(seen, start=1)]
        check("each gate is labelled with its position",
              len(seen) == 5 and all(labelled),
              "; ".join(m.splitlines()[0][:44] for m in seen))
        check("declining all five changed nothing",
              all(t.exists() for t in targets), "some files were renamed")

        # --- 2. a single gate must NOT be labelled ---
        print("\n--- a lone confirmation stays unlabelled ---")
        seen.clear()
        script = [
            {"message": {"tool_calls": [
                _tool_call("rename_file", path=str(targets[0]), new_name="solo.txt")
            ]}},
            {"message": {"content": "Done."}},
        ]
        fake = FakeClient(script)
        llm.ollama_client.get_client = lambda cfg: fake
        try:
            llm.run("rename that draft", cfg, confirm=record_and_decline)
        finally:
            llm.ollama_client.get_client = original_client
        check("single gate has no '(1 of 1)' noise",
              len(seen) == 1 and " of " not in seen[0], seen[0] if seen else "no gate")

        # --- 3. chaining across rounds: search THEN act ---
        print("\n--- chaining: search_files, then rename_file ---")
        seen.clear()
        script = [
            {"message": {"tool_calls": [_tool_call("search_files", query="draft")]}},
            {"message": {"tool_calls": [
                _tool_call("rename_file", path=str(targets[1]), new_name="found.txt")
            ]}},
            {"message": {"content": "Renamed the draft."}},
        ]
        fake = FakeClient(script)
        llm.ollama_client.get_client = lambda cfg: fake
        try:
            answer = llm.run("rename my draft", cfg, confirm=record_and_decline)
        finally:
            llm.ollama_client.get_client = original_client
        check("a second round of tool calls is allowed", len(seen) == 1, f"gates seen: {len(seen)}")
        check("the final text answer is returned", answer == "Renamed the draft.", answer)

        # --- 4. runaway tool calls are capped ---
        print("\n--- a model that never stops asking for tools ---")
        # Enough tool-call responses to outlast the cap, then the answer the
        # backstop call gets. In reality that last call passes no tools, so
        # the model *cannot* return tool_calls to it - the script mirrors that.
        script = [
            {"message": {"tool_calls": [_tool_call("search_files", query="x")]}}
        ] * llm.MAX_TOOL_ROUNDS
        script.append({"message": {"content": "forced answer"}})
        fake = FakeClient(script)
        llm.ollama_client.get_client = lambda cfg: fake
        try:
            answer = llm.run("loop forever", cfg, confirm=record_and_decline)
        finally:
            llm.ollama_client.get_client = original_client
        tool_rounds = sum(1 for c in fake.calls_seen if c["had_tools"])
        check(f"stops after MAX_TOOL_ROUNDS ({llm.MAX_TOOL_ROUNDS})",
              tool_rounds == llm.MAX_TOOL_ROUNDS, f"ran {tool_rounds} rounds")
        check("still returns a text answer after giving up",
              answer == "forced answer", answer)
        check("the giving-up call passes NO tools",
              fake.calls_seen[-1]["had_tools"] is False)

    # delete_file's own behaviour (Recycle Bin, and its refusal when
    # send2trash is missing) is asserted in scripts/check_file_management.py,
    # where the rest of the per-tool rules live. This file is only about how
    # gates are *queued*.

    print(f"\n{'PASS' if not failures else str(failures) + ' FAILURE(S)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
