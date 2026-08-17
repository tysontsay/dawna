"""Check the file-management safety layer: what it allows and what it refuses.

The confirm gate and the Recycle Bin are the second and third safety layers;
this exercises the FIRST one - tools._resolve_managed_path() - which is the
only one enforced in Python and therefore the only one that actually binds.
The open_app bug (docs/BUGS.md) is the standing reminder that schema wording
only pressures the model; if containment is wrong here, nothing downstream
catches it.

Runs entirely in a temporary directory with a fake config, so it never touches
real files and needs no GPU, Ollama, or network.

Run from the repo root:

    .venv\\Scripts\\python.exe scripts\\check_file_management.py

Exits non-zero if any case regresses.
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from assistant import tools  # noqa: E402

failures = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global failures
    if not condition:
        failures += 1
    print(f"{'ok  ' if condition else 'FAIL'} {label}" + (f"  [{detail}]" if detail else ""))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        sandbox = Path(tmp).resolve()
        managed = sandbox / "managed"
        outside = sandbox / "outside"
        subdir = managed / "sub"
        for d in (managed, outside, subdir):
            d.mkdir(parents=True, exist_ok=True)

        inside_file = managed / "notes.txt"
        inside_file.write_text("hello", encoding="utf-8")
        outside_file = outside / "secrets.txt"
        outside_file.write_text("nope", encoding="utf-8")
        exe_file = managed / "installer.exe"
        exe_file.write_bytes(b"MZ")

        # The review folder sits INSIDE the search root here on purpose. The
        # shipped config puts it outside, where nothing could find it anyway -
        # which would make the "hidden from search" check below pass without
        # testing anything. This is the arrangement where the exclusion has to
        # actually work, and it's the one a user would create by pointing
        # quarantine at a folder in OneDrive.
        quarantine = sandbox / "review"
        cfg = {
            "tools": {
                "manage_files": {"roots": [str(managed)]},
                "quarantine": {"folder": str(quarantine)},
                "search_files": {"roots": [str(sandbox)]},
            }
        }

        print("--- containment: what _resolve_managed_path allows ---")
        p, err = tools._resolve_managed_path(str(inside_file), cfg)
        check("a real file inside a managed root is allowed", p is not None and err is None, err or "")

        p, err = tools._resolve_managed_path(str(subdir / "deep.txt"), cfg, must_exist=False)
        check("a nested path inside a root is allowed", p is not None, err or "")

        print("\n--- containment: what it must refuse ---")
        p, err = tools._resolve_managed_path(str(outside_file), cfg)
        check("a file outside every root is refused", p is None and "outside" in (err or ""), err or "")

        # The one that matters most: escaping via "..". resolve() must collapse
        # this to the real location BEFORE the containment check.
        traversal = str(managed / ".." / "outside" / "secrets.txt")
        p, err = tools._resolve_managed_path(traversal, cfg)
        check("'..' traversal out of a root is refused", p is None, f"got {p}")

        p, err = tools._resolve_managed_path(str(managed), cfg)
        check("a managed root itself is refused as a file", p is None, err or "")

        p, err = tools._resolve_managed_path("", cfg)
        check("an empty path is refused", p is None, err or "")

        p, err = tools._resolve_managed_path(str(managed / "ghost.txt"), cfg)
        check("a nonexistent file is refused when must_exist", p is None, err or "")

        p, err = tools._resolve_managed_path(str(subdir), cfg)
        check("a folder is refused when a file is required", p is None, err or "")

        print("\n--- open_file ---")
        out = tools.open_file(str(exe_file), cfg)
        check("refuses to open an .exe", "Refused" in out, out)
        out = tools.open_file(str(outside_file), cfg)
        check("refuses to open outside a root", "Refused" in out, out)

        print("\n--- confirm gate: declining must not touch the file ---")
        deny = lambda _m: False  # noqa: E731
        allow = lambda _m: True  # noqa: E731

        out = tools.rename_file(str(inside_file), "renamed.txt", cfg, confirm=deny)
        check("declined rename leaves the file alone",
              "Cancelled" in out and inside_file.exists(), out)

        out = tools.move_file(str(inside_file), str(subdir), cfg, confirm=deny)
        check("declined move leaves the file alone",
              "Cancelled" in out and inside_file.exists(), out)

        print("\n--- rename rules ---")
        out = tools.rename_file(str(inside_file), "sub/evil.txt", cfg, confirm=allow)
        check("refuses a rename that contains a path separator",
              "Refused" in out and inside_file.exists(), out)

        out = tools.rename_file(str(inside_file), "../escaped.txt", cfg, confirm=allow)
        check("refuses a rename that tries to climb out",
              "Refused" in out and inside_file.exists(), out)

        clash = managed / "taken.txt"
        clash.write_text("existing", encoding="utf-8")
        out = tools.rename_file(str(inside_file), "taken.txt", cfg, confirm=allow)
        check("refuses to overwrite an existing file on rename",
              "Refused" in out and clash.read_text(encoding="utf-8") == "existing", out)

        print("\n--- move rules ---")
        out = tools.move_file(str(inside_file), str(outside), cfg, confirm=allow)
        check("refuses to move a file OUT of the managed roots",
              "Refused" in out and inside_file.exists(), out)

        print("\n--- delete_file: quarantine, never deletion ---")
        gate_messages = []

        def record(decision):
            def _confirm(message: str) -> bool:
                gate_messages.append(message)
                return decision
            return _confirm

        doomed = managed / "doomed.txt"
        doomed.write_text("bye", encoding="utf-8")

        out = tools.delete_file(str(doomed), cfg, confirm=record(False))
        check("declined leaves the file where it was",
              "Cancelled" in out and doomed.exists(), out)
        check("the gate names the full path",
              bool(gate_messages) and str(doomed) in gate_messages[0],
              gate_messages[0] if gate_messages else "no gate")
        check("the gate shows the last-modified date",
              bool(gate_messages) and "last modified" in gate_messages[0],
              gate_messages[0] if gate_messages else "no gate")

        out = tools.delete_file(str(doomed), cfg, confirm=record(True))
        # THE claim of this whole design: the bytes still exist afterwards.
        landed = quarantine / managed.name / "doomed.txt"
        check("confirmed moves the file out of its original folder",
              not doomed.exists(), out)
        check("...and the file STILL EXISTS in the review folder",
              landed.is_file() and landed.read_text(encoding="utf-8") == "bye",
              f"expected {landed}")
        check("the tool says it was not deleted", "NOT been deleted" in out, out)

        # The review folder mirrors where things came from, so a second file
        # of the same name from a different folder must not clobber the first.
        dup = subdir / "doomed.txt"
        dup.write_text("different file, same name", encoding="utf-8")
        tools.delete_file(str(dup), cfg, confirm=record(True))
        nested = quarantine / managed.name / "sub" / "doomed.txt"
        check("a same-named file from another folder keeps its own copy",
              nested.is_file() and landed.is_file()
              and nested.read_text(encoding="utf-8") != landed.read_text(encoding="utf-8"),
              f"expected {nested}")

        # And quarantining the identical path twice keeps both versions.
        doomed.write_text("second version", encoding="utf-8")
        tools.delete_file(str(doomed), cfg, confirm=record(True))
        check("quarantining the same path twice keeps both",
              (quarantine / managed.name / "doomed (2).txt").is_file(),
              str(sorted(p.name for p in (quarantine / managed.name).iterdir())))

        out = tools.delete_file(str(outside_file), cfg, confirm=record(True))
        check("refuses outside a managed root",
              "Refused" in out and outside_file.exists(), out)

        print("\n--- quarantined files are hidden from search ---")
        hidden = tools.search_files("doomed", cfg)
        check("search does not surface quarantined files",
              "No files matching" in hidden, hidden.replace("\n", " | ")[:120])

        print("\n--- the happy paths actually work ---")
        out = tools.rename_file(str(inside_file), "renamed.txt", cfg, confirm=allow)
        renamed = managed / "renamed.txt"
        check("confirmed rename renames", renamed.exists() and not inside_file.exists(), out)

        out = tools.move_file(str(renamed), str(subdir), cfg, confirm=allow)
        check("confirmed move moves", (subdir / "renamed.txt").exists(), out)

    print(f"\n{'PASS' if not failures else str(failures) + ' FAILURE(S)'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
