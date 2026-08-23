"""Measure vault retrieval quality against the real vault. NEEDS OLLAMA.

Not a pass/fail test - it's the tool for deciding what min_similarity should
be, and for seeing whether retrieval still works as notes accumulate. The
config comment on min_similarity says to re-measure rather than assume the
number keeps holding; this is what does that.

Run it after adding or substantially editing notes:

    python scripts/measure_vault_retrieval.py

Queries are grouped by what SHOULD happen. Anything routed by intent
(profile / capabilities / tool-domain) is reported separately from anything
ranked by similarity, because only the ranked ones inform the threshold.
"""
import json
import pathlib
import statistics as st
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from assistant import vault  # noqa: E402

CFG = json.loads((ROOT / "config" / "default_config.json").read_text(encoding="utf-8"))
THRESHOLD = CFG["memory"]["vault"].get("min_similarity", 0.5)

# (expectation, query). HIT = similarity should find something useful;
# MISS = similarity should find nothing (a tool or nothing at all answers it).
QUERIES = [
    ("HIT", "who is Vivian"),
    ("HIT", "what GPU do I use for AI work"),
    ("HIT", "what programming languages do I know"),
    ("HIT", "what kind of code style do I prefer"),
    ("HIT", "am I good at chess"),
    ("HIT", "what brands do I wear"),
    ("HIT", "where do I go to school"),
    ("HIT", "where do I work"),
    ("HIT", "what am I building"),
    ("HIT", "what research have I published"),
    ("HIT", "what do I do for fun"),
    ("HIT", "when do I usually wake up"),
    ("MISS", "how do I make sourdough bread"),
    ("MISS", "what is the capital of France"),
    ("MISS", "explain how a transformer works"),
    ("MISS", "what is the tallest mountain in the world"),
    ("MISS", "write me a poem about rain"),
]


def main() -> int:
    vault.sync_index(CFG)
    index = vault._load_index(CFG)
    chunks = {k: c for k, c in index["chunks"].items()
              if c["note"] != vault.SELF_KNOWLEDGE_NOTE}
    print(f"vault: {len(index['notes'])} notes -> {len(index['chunks'])} chunks "
          f"({len(chunks)} in the similarity pool)")
    print(f"threshold: {THRESHOLD}\n")

    print(f"{'want':5} {'query':40} {'best section':34} {'score':>6}  result")
    print("-" * 100)
    scored = {"HIT": [], "MISS": []}
    wrong = []
    for want, q in QUERIES:
        destination = vault.route(q)
        if destination is not None:
            print(f"{want:5} {q[:40]:40} {'(routed: ' + destination + ')':34} {'-':>6}  routed")
            continue
        qv = vault._embed(CFG, q)
        scores = {k: vault._cosine_similarity(qv, c["vector"]) for k, c in chunks.items()}
        best = max(scores, key=scores.get)
        score = scores[best]
        scored[want].append(score)
        hit = score >= THRESHOLD
        ok = hit == (want == "HIT")
        if not ok:
            wrong.append((want, q, best, score))
        shown = best.split("#")[-1] or best
        print(f"{want:5} {q[:40]:40} {shown[:34]:34} {score:6.3f}  "
              f"{'ok' if ok else 'WRONG'}{'' if hit else ' (below threshold)'}")

    print("\n--- distribution of similarity-ranked queries ---")
    for want in ("HIT", "MISS"):
        v = sorted(scored[want])
        if v:
            print(f"{want:5} n={len(v):2}  min {v[0]:.3f}  median {st.median(v):.3f}  max {v[-1]:.3f}")

    if scored["HIT"] and scored["MISS"]:
        lo, hi = min(scored["HIT"]), max(scored["MISS"])
        print(f"\nlowest HIT  : {lo:.3f}")
        print(f"highest MISS: {hi:.3f}")
        if lo > hi:
            print(f"gap         : {lo - hi:+.3f}  SEPARABLE -> "
                  f"a threshold anywhere in {hi:.3f}..{lo:.3f} works "
                  f"(midpoint {(lo + hi) / 2:.3f})")
        else:
            print(f"gap         : {lo - hi:+.3f}  OVERLAPPING -> no threshold "
                  f"separates these; the offending queries are listed above")

    if wrong:
        print(f"\n{len(wrong)} query/queries on the wrong side of {THRESHOLD}:")
        for want, q, best, score in wrong:
            print(f"  [{want}] {q!r} -> {best} {score:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
