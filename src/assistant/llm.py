"""Phase 2 tool-calling loop: transcribed text -> Ollama -> optional tool
execution -> final answer.

This is the same two-call pattern proven in scripts/check_tool_calling.py:
the first chat call either answers directly or asks for a tool; if it asked
for a tool, we run it locally and send the result back as a second message,
so the model's final reply can actually reference what the tool returned
(e.g. phrase the current time as a sentence, not just print "14:32").
"""

import logging

import ollama

from . import tools

log = logging.getLogger(__name__)


# Without this, qwen2.5:7b-instruct disowns its own tool results on the second
# call: asked to "open claude" it ran open_app successfully, then answered
# "Claude is not a tool or application that I can open. I am Qwen..." - and the
# same thing happened to Spotify ("as a text-based AI, I don't have direct
# access to open applications") in 2 of 3 tries, so this was never really about
# the word "Claude". A small instruct model with no system prompt falls back to
# its chat-assistant persona and treats the tool result as hypothetical.
#
# Measured on the "open claude" case: 0/3 correct with no system prompt, 0/3
# with a more assertive tool-result string, 0/3 with `tool_name` attached to
# the tool message - and 3/3 correct with this. Spotify went 1/3 -> 3/3.
# The last clause is here because the failures kept surfacing the model's
# identity ("I'm Qwen, created by Alibaba Cloud"), which is never useful in a
# spoken answer.
# Added after a live test (docs/BUGS.md) showed conversation memory backfiring:
# asked "what's on Saturday" a second time, then twice asked "are you sure?",
# the model answered all three from the earlier turn's text - no
# calendar_events call at all, confirmed by the absence of any "Tool call:"
# log line. It even said "according to my last check" instead of checking.
# Memory (assistant.memory.ConversationMemory) intentionally stores only past
# question/answer TEXT, never tool results, specifically so a follow-up
# needing fresh data would have to trigger a real tool call - but nothing told
# the model that was the expectation, so it took the cheaper path of just
# reusing a plausible-looking earlier answer.
#
# This wording is the SECOND version, chosen empirically, not the first one
# tried - measured with the real model against 5 trials/case (see BUGS.md and
# the repro script referenced there):
#   plain rephrase ("What do I have on Saturday?")        0/5 -> 0/5 (NOT FIXED)
#   "are you sure there's nothing else?"                   0/5 -> 5/5
#   "are you sure there's two hangouts?"                   0/5 -> 5/5
# The "are you sure" cases are now reliable. The plain-rephrase case is NOT -
# no wording tried moved it off 0/5. Left in because it demonstrably helps the
# cases it helps and cannot make the unfixed case worse; the unfixed case is
# tracked in BUGS.md rather than left silently assumed-fixed.
_SYSTEM_PROMPT = (
    "You are Dawna, a voice assistant running on the user's Windows PC. You have REAL "
    "tools that REALLY execute on this machine - they are not hypothetical. "
    "When a tool result comes back, it is a factual report of something that "
    "ALREADY HAPPENED. Report it as accomplished fact in one short sentence. "
    "Never say you are unable to do something the tool just did, never question "
    "whether an app exists if the tool reported opening it, and never mention "
    "what model you are or who made you. Answers are read aloud, so keep them "
    "brief and conversational. "
    # Added after the assistant, asked to delete a CALENDAR event, reported
    # having moved it to the file review folder - no file tool was ever
    # called and nothing happened at all. The trigger was a phrasing
    # instruction wrongly placed in delete_file's tool DESCRIPTION, which
    # every request sees; that's been removed, and this is the backstop for
    # the same class of leak between tools. See docs/BUGS.md.
    "Describe ONLY what the tool result you actually received says. Never "
    "mention an action, a destination, or a folder that the tool result "
    "itself does not mention, and never describe an action you did not get "
    "a tool result for. "
    # The clause below was written about *questions* ("get a fresh answer"),
    # which left ACTIONS uncovered - and Ollama read the omission literally.
    # Measured: with one earlier "open <app>" exchange replayed from
    # ConversationMemory, qwen2.5:7b called open_app 0/6 times and simply
    # asserted "I've opened Spotify for you" instead. 6/6 correct with no
    # history. So the first app of a session opened and every one after it was
    # a fabrication - reported by Tyson, who spotted the pattern before this
    # was reproduced. See docs/BUGS.md.
    "CRITICAL: a request to DO something - open an app, create, delete, move, "
    "or rename anything - is ALWAYS a brand-new action, never a repeat of an "
    "earlier one. You MUST call the tool again, even if you opened the same "
    "or a different app moments ago. NEVER say you have opened, created, "
    "deleted, moved, or renamed anything unless a tool result in THIS "
    "exchange says so - an earlier turn in this conversation is NOT evidence "
    "that anything happened now. "
    "CRITICAL: if the user's question is about the calendar, email, files, "
    "notes, apps, or any other tool-backed information, you MUST call that "
    "tool again to get a fresh answer - EVEN IF the exact same or a similar "
    "question already appears earlier in this conversation. Do NOT answer a "
    "calendar/email/file/notes/app question by reusing, repeating, or "
    "rewording a previous answer instead of calling the tool - treat every "
    "such question as if you are being asked for the first time."
)


# How many rounds of "model asks for tools -> we run them -> model sees the
# results" one utterance may take. More than one is what lets the model chain:
# "delete my old resume drafts" needs search_files first, then delete_file on
# what it found, which the original single-round version could not express -
# it got exactly one shot at tools and then had to answer. The cap exists
# because nothing stops a model from asking for the same search forever.
MAX_TOOL_ROUNDS = 5


def _content_of(response) -> str:
    """The assistant text from an Ollama response, never a KeyError.

    `content` is normally present, but a message carrying only tool calls can
    omit it. This function's return value goes straight to the overlay and the
    console, so an empty-but-valid reply should read as "no answer" rather
    than crashing the worker thread and flashing the error state.
    """
    message = response.get("message") or {}
    return (message.get("content") or "").strip() or "(no answer)"


def _positional_confirm(base_confirm, index: int, total: int):
    """Wrap a confirm callable so its message says which gate this is.

    When one utterance triggers several confirmations - "delete these five
    files" - each gate on its own looks identical to the last, and there's no
    way to tell a stuck UI from the second of five prompts. Prefixing the
    position is what makes a queue of gates legible.

    A single gate is returned unwrapped: "(1 of 1)" is noise.
    """
    if total <= 1:
        return base_confirm

    def wrapped(message: str) -> bool:
        return base_confirm(f"({index} of {total})  {message}")

    return wrapped


def _build_dispatch_table(cfg: dict, confirm=None) -> dict:
    """Map tool name -> callable(**model_args). Tools that need config
    (the open_app allowlist, the search_files root) get cfg bound here via
    a closure, so dispatch() below can call every tool the same way,
    regardless of whether it happens to need cfg or not.

    `confirm` is threaded through to just the two write tools - see
    tools.create_calendar_event's docstring for what it's for. Falls back to
    tools.DEFAULT_CONFIRM (the console y/n) when nothing was passed in."""
    confirm_fn = confirm or tools.DEFAULT_CONFIRM
    return {
        "get_current_time": lambda: tools.get_current_time(),
        "search_files": lambda query: tools.search_files(query, cfg),
        "open_file": lambda path: tools.open_file(path, cfg),
        "delete_file": lambda path: tools.delete_file(path, cfg, confirm=confirm_fn),
        "rename_file": lambda path, new_name: tools.rename_file(
            path, new_name, cfg, confirm=confirm_fn
        ),
        "move_file": lambda path, destination_folder: tools.move_file(
            path, destination_folder, cfg, confirm=confirm_fn
        ),
        "open_app": lambda name: tools.open_app(name, cfg),
        "web_search": lambda query: tools.web_search(query, cfg),
        "calendar_events": lambda query: tools.calendar_events(query, cfg),
        "create_calendar_event": lambda details: tools.create_calendar_event(
            details, cfg, confirm=confirm_fn
        ),
        "delete_calendar_event": lambda details: tools.delete_calendar_event(
            details, cfg, confirm=confirm_fn
        ),
        "gmail_search": lambda query: tools.gmail_search(query, cfg),
        "notion_search": lambda query: tools.notion_search(query, cfg),
    }


def run(text: str, cfg: dict, confirm=None, on_tool=None, history=None) -> str:
    """Send transcribed text through the tool-calling loop, return the
    model's final natural-language answer.

    `confirm` is a callable(message: str) -> bool used by any tool with a
    real side effect (currently create_calendar_event/delete_calendar_event).
    Defaults to a blocking console y/n if not given; main.py passes the
    overlay's UiBridge.confirm so the real app asks via a clickable button
    instead.

    `on_tool` is an optional callable(tool_name: str) fired just before each
    tool runs, so the UI can say what it's working on. Worth having because
    the connector tools shell out to the Claude CLI and routinely take 30-60s
    - without it the app looks hung rather than busy.

    `history` is an optional list of prior user/assistant message dicts (see
    assistant.memory.ConversationMemory.as_messages()), inserted ahead of the
    new user message so follow-up utterances have something to resolve
    against. Never includes tool-call/tool-result messages - only the plain
    text exchange - so a follow-up needing fresh data still triggers a real
    tool call instead of reasoning over a stale result.
    """
    client = ollama.Client(host=cfg["llm"]["ollama_url"])
    model = cfg["llm"]["model"]
    schemas = tools.build_tool_schemas(cfg)
    base_confirm = confirm or tools.DEFAULT_CONFIRM

    messages = [{"role": "system", "content": _SYSTEM_PROMPT}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": text})

    for _round in range(MAX_TOOL_ROUNDS):
        response = client.chat(model=model, messages=messages, tools=schemas)
        calls = response["message"].get("tool_calls")
        if not calls:
            return _content_of(response)

        # The model's own tool-call message must go back into the conversation
        # before the tool results, or Ollama has no record of what was asked for.
        messages.append(response["message"])

        # Count the gated calls up front so each confirmation can say which
        # of how many it is. Counted per ROUND, not per utterance: a later
        # round's calls don't exist yet, so any total spanning them would be
        # a guess - and a confirmation that misstates how many are coming is
        # worse than one that doesn't mention it.
        gated_total = sum(
            1 for c in calls if c["function"]["name"] in tools.CONFIRM_REQUIRED
        )
        gated_seen = 0

        for call in calls:
            name = call["function"]["name"]
            args = call["function"]["arguments"]
            log.info("Tool call: %s(%s)", name, args)
            if on_tool is not None:
                try:
                    on_tool(name)
                except Exception:
                    # A UI hiccup must never stop the tool from running.
                    log.exception("on_tool callback failed for %s", name)

            if name in tools.CONFIRM_REQUIRED:
                gated_seen += 1
                call_confirm = _positional_confirm(base_confirm, gated_seen, gated_total)
            else:
                call_confirm = base_confirm
            # Rebuilt per call so the gate for THIS call carries its own
            # position. It's just a dict of lambdas - cheap enough that
            # sharing one mutable confirm across calls isn't worth the
            # statefulness.
            dispatch = _build_dispatch_table(cfg, call_confirm)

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

    # Out of rounds. One more call with NO tools, which forces a text answer
    # rather than yet another tool request - the same thing the old two-call
    # version did unconditionally, kept here as the loop's backstop so this
    # function always returns something speakable.
    log.warning("Hit MAX_TOOL_ROUNDS (%s) - forcing a final answer", MAX_TOOL_ROUNDS)
    return _content_of(client.chat(model=model, messages=messages))
