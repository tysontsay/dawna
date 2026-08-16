"""Phase 2 tool-calling loop: transcribed text -> Ollama -> optional tool
execution -> final answer.

This is the same two-call pattern proven in scripts/check_tool_calling.py:
the first chat call either answers directly or asks for a tool; if it asked
for a tool, we run it locally and send the result back as a second message,
so the model's final reply can actually reference what the tool returned
(e.g. speak the current time back in a sentence, not just print "14:32").
"""

import logging

import ollama

from . import tools

log = logging.getLogger(__name__)


def _build_dispatch_table(cfg: dict) -> dict:
    """Map tool name -> callable(**model_args). Tools that need config
    (the open_app allowlist, the search_files root) get cfg bound here via
    a closure, so dispatch() below can call every tool the same way,
    regardless of whether it happens to need cfg or not."""
    return {
        "get_current_time": lambda: tools.get_current_time(),
        "search_files": lambda query: tools.search_files(query, cfg),
        "open_app": lambda name: tools.open_app(name, cfg),
        "web_search": lambda query: tools.web_search(query, cfg),
    }


def run(text: str, cfg: dict) -> str:
    """Send transcribed text through the tool-calling loop, return the
    model's final natural-language answer."""
    client = ollama.Client(host=cfg["llm"]["ollama_url"])
    model = cfg["llm"]["model"]
    dispatch = _build_dispatch_table(cfg)

    messages = [{"role": "user", "content": text}]
    response = client.chat(
        model=model, messages=messages, tools=tools.build_tool_schemas(cfg)
    )
    calls = response["message"].get("tool_calls")

    if not calls:
        return response["message"]["content"]

    # The model's own tool-call message must go back into the conversation
    # before the tool results, or Ollama has no record of what was asked for.
    messages.append(response["message"])

    for call in calls:
        name = call["function"]["name"]
        args = call["function"]["arguments"]
        log.info("Tool call: %s(%s)", name, args)
        fn = dispatch.get(name)
        if fn is None:
            result = f"Unknown tool: {name}"
        else:
            try:
                result = fn(**args)
            except Exception as exc:
                log.exception("Tool %s failed", name)
                result = f"Tool {name} failed: {exc}"
        messages.append({"role": "tool", "content": str(result)})

    final = client.chat(model=model, messages=messages)
    return final["message"]["content"]
