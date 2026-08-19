"""One shared, reused Ollama client per (host, timeout).

Why this module exists: `llm.run()` and `vault._embed()` each used to build a
fresh `ollama.Client(...)` on every call, and constructing one is NOT cheap -
it builds an `httpx.Client` underneath, with all the connection-pool and
transport setup that implies.

Measured on this rig, same embed call, 10 trials each:

    fresh client per call   0.281s median
    one reused client       0.026s median   (10.8x faster)
    raw urllib              0.026s median   (so the ollama lib isn't the cost)
    client construction     0.254s median   <- 84% of the total, doing no work

That 0.25s was being paid on *every* turn before the model was even reached,
because vault.retrieve() runs ahead of the chat call. See docs/BUGS.md.

Deliberately keyed on (host, timeout) rather than caching a single global:
config is passed around as a dict and could name a different host or timeout
(a test fixture, a settings.json override), and silently handing back a client
pointed at the wrong host would be a genuinely confusing bug to chase.

Thread safety: `httpx.Client` is documented as thread-safe, which matters here
because main.py runs each utterance on its own worker thread and the startup
warm-up on another. A race in `lru_cache` can at worst construct two clients
and discard one - harmless.
"""

from functools import lru_cache

import ollama


@lru_cache(maxsize=8)
def _cached(host: str, timeout: float):
    return ollama.Client(host=host, timeout=timeout)


def get_client(cfg: dict):
    """The shared client for this config's Ollama host.

    Takes cfg (not host/timeout) so callers read the same way as the rest of
    the codebase; the cache key is the extracted pair, since a dict isn't
    hashable and two equal configs should share one client.
    """
    return _cached(cfg["llm"]["ollama_url"], cfg["llm"]["request_timeout_seconds"])
