"""Phase 2 tool-calling loop: transcribed text -> Ollama -> optional tool
execution -> final answer.

This is the same two-call pattern proven in scripts/check_tool_calling.py:
the first chat call either answers directly or asks for a tool; if it asked
for a tool, we run it locally and send the result back as a second message,
so the model's final reply can actually reference what the tool returned
(e.g. phrase the current time as a sentence, not just print "14:32").
"""

import json
import logging
import re

from . import ollama_client, tools, vault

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
    # Added after "open Notion" (and earlier "open Discord") got answered
    # directly - "Notion is not installed on your computer" / "I don't have
    # the ability to open applications" - with no open_app call in the log at
    # all, despite both being valid allowlist entries. Root cause was never
    # pinned down (docs/BUGS.md) after 21 attempts failed to reproduce it, so
    # this is the scoped next step from that writeup, not a confirmed fix -
    # recheck the console log for a `Tool call: open_app(...)` line next time
    # this happens to see whether it still recurs.
    "CRITICAL: for ANY request to open an application, you MUST call "
    "open_app. NEVER state that an app is, or is not, installed on this "
    "computer without calling open_app first - you do not know what is "
    "installed until the tool tells you. "
    # The clause above, on its own, over-fired badly: "What GPU do I use for
    # AI work?" called open_app(name="explorer") 5/5 times, actually launching
    # File Explorer to answer a hardware question. Found by benchmarking the
    # memory path, and it predates the vault - a spurious launch is a real
    # side effect, not just wasted latency. The instruction above is kept
    # (it fixed a measured failure of its own) and bounded here instead.
    # See docs/BUGS.md.
    "But open_app is ONLY for an explicit request to open, launch, start, or "
    "run an application. A question that merely asks what something IS, what "
    "you know, or what hardware, settings, or preferences the user has is "
    "NEVER a request to open an app - answer it directly and call NO tool. "
    "CRITICAL: a request to DO something - open an app, create, delete, move, "
    "or rename anything - is ALWAYS a brand-new action, never a repeat of an "
    "earlier one. You MUST call the tool again, even if you opened the same "
    "or a different app moments ago. NEVER say you have opened, created, "
    "deleted, moved, or renamed anything unless a tool result in THIS "
    "exchange says so - an earlier turn in this conversation is NOT evidence "
    "that anything happened now. "
    # "notes" used to appear in the list below, and it collided with the vault
    # injection in run(), which announced itself as "the user's personal
    # notes". Asked "what kind of code style do I prefer?", the model had the
    # answer sitting in its context and called notion_search anyway - because
    # this clause told it any question about "notes" MUST hit a tool. It then
    # answered "I don't have access to your personal code style preferences",
    # which was false, and the Notion round trip produced a 28s worst case.
    # Narrowed to "Notion pages" so it names the actual tool-backed source,
    # and the injection was reworded to stop using the word. See docs/BUGS.md.
    "CRITICAL: if the user's question is about the calendar, email, files, "
    "Notion pages, apps, or any other tool-backed information, you MUST call "
    "that tool again to get a fresh answer - EVEN IF the exact same or a "
    "similar question already appears earlier in this conversation. Do NOT "
    "answer a calendar/email/file/Notion/app question by reusing, repeating, "
    "or rewording a previous answer instead of calling the tool - treat every "
    "such question as if you are being asked for the first time. "
    # The counterpart to the clause above. Facts about the USER come from
    # Dawna's own memory and are already in context when they're relevant -
    # re-fetching them from a connector is both wrong (the connector doesn't
    # have them) and slow. Deliberately scoped to personal facts so it cannot
    # weaken the hard-won instruction above about re-calling tools for fresh
    # calendar/email/file data.
    "CRITICAL: when a message above provides remembered facts about the user, "
    "those facts are TRUE and are your own memory. Answer directly from them. "
    "Never say you don't know or don't have access to something that is "
    "stated there, and never call a tool to look up a personal fact you have "
    "already been given."
)


# How many rounds of "model asks for tools -> we run them -> model sees the
# results" one utterance may take. More than one is what lets the model chain:
# "delete my old resume drafts" needs search_files first, then delete_file on
# what it found, which the original single-round version could not express -
# it got exactly one shot at tools and then had to answer. The cap exists
# because nothing stops a model from asking for the same search forever.
MAX_TOOL_ROUNDS = 5


# Ollama is supposed to put a tool call in the structured `tool_calls` field,
# but qwen2.5:7b-instruct has been observed writing it as plain text in
# `content` instead - e.g. `Open_app {"name": "echotype"}` - asking Dawna to
# open echotype live. The loop only checked the structured field, so that
# text came back as a real final answer: echotype never actually opened, AND
# the fabricated "answer" got stored in ConversationMemory. That second part
# mattered more than it looks - it silently defeated the ACTION_TOOLS memory
# guard in main.py (added for the "only the first app opens" bug, see
# docs/BUGS.md), because that guard only fires via the on_tool callback below,
# which never runs when `calls` is empty. The very next (rephrased) request
# then hit the separate, already-documented "plain rephrase" gap where the
# model treats a plausible-looking prior answer as proof the action is done.
# Recognising this text shape and running it as a real call fixes both at
# once, through the existing machinery: a genuine tool result lands in
# `calls`, on_tool fires, and ACTION_TOOLS keeps it out of memory like any
# other action tool call.
#
# Requires the WHOLE trimmed content to match name + a JSON object - a normal
# spoken answer is not also going to end in raw JSON, so this should not
# misfire on legitimate prose. Only confirmed against the one live case that
# surfaced it, not measured across many trials - treat this as a mitigation
# for a known failure shape, not a proven fix, same as the other
# tool-calling non-determinism workarounds in this file.
_PSEUDO_TOOL_CALL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*(\{.*\})$", re.DOTALL)


def _parse_pseudo_tool_call(content: str, known_tool_names: set) -> dict | None:
    """Turn a text-shaped fake tool call into the same {"function": {"name",
    "arguments"}} shape a real `tool_calls` entry uses, or None if `content`
    isn't unambiguously this pattern."""
    match = _PSEUDO_TOOL_CALL_RE.match(content.strip())
    if not match:
        return None
    name = match.group(1).lower()
    if name not in known_tool_names:
        return None
    try:
        args = json.loads(match.group(2))
    except json.JSONDecodeError:
        return None
    if not isinstance(args, dict):
        return None
    return {"function": {"name": name, "arguments": args}}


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


def _reset_memory_tool(reset_memory) -> str:
    """reset_memory has no cfg-driven implementation in tools.py - it clears
    the running ConversationMemory instance, which only main.py holds. See
    tools.RESET_MEMORY_SCHEMA's comment for why the schema still lives there
    while the behavior is wired up here instead."""
    if reset_memory is None:
        return "No conversation memory to clear."
    reset_memory()
    return "Conversation memory cleared."


def _build_dispatch_table(cfg: dict, confirm=None, reset_memory=None) -> dict:
    """Map tool name -> callable(**model_args). Tools that need config
    (the open_app allowlist, the search_files root) get cfg bound here via
    a closure, so dispatch() below can call every tool the same way,
    regardless of whether it happens to need cfg or not.

    `confirm` is threaded through to the write tools - see
    tools.create_calendar_event's docstring for what it's for. Falls back to
    tools.DEFAULT_CONFIRM (the console y/n) when nothing was passed in.
    `reset_memory` is threaded through the same way, for the one tool that
    needs the running ConversationMemory instance rather than cfg."""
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
        "split_screen": lambda left, right: tools.split_screen(left, right, cfg),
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
        "add_vault_note": lambda note, fact: tools.add_vault_note(
            note, fact, cfg, confirm=confirm_fn
        ),
        "reset_memory": lambda: _reset_memory_tool(reset_memory),
    }


def run(text: str, cfg: dict, confirm=None, on_tool=None, history=None, reset_memory=None) -> str:
    """Send transcribed text through the tool-calling loop, return the
    model's final natural-language answer.

    `confirm` is a callable(message: str) -> bool used by any tool with a
    real side effect (currently create_calendar_event/delete_calendar_event/
    delete_file/rename_file/move_file/add_vault_note). Defaults to a
    blocking console y/n if not given; main.py passes the overlay's
    UiBridge.confirm so the real app asks via a clickable button instead.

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

    `reset_memory` is an optional zero-arg callable (main.py passes
    ConversationMemory.clear) that the reset_memory tool fires - see
    tools.RESET_MEMORY_SCHEMA.
    """
    # A SHARED client (see ollama_client.py): constructing one measured 0.254s
    # on this rig, which is pure overhead repeated on every call. It also
    # carries the request timeout - ollama.Client defaults to timeout=None,
    # which httpx treats as NO timeout at all. Caught live: "what do you know
    # about me" hung the real app for over a minute with the process at
    # near-zero CPU and no subprocess running, so nothing was actually working
    # - it was just stuck with no way out. See docs/BUGS.md.
    client = ollama_client.get_client(cfg)
    model = cfg["llm"]["model"]
    # Without this, Ollama silently runs the model at its own runtime default
    # (measured at 4096 tokens on this install, not the model's real 32k-40k
    # max) - confirmed via a live /api/ps check, not assumed. Raising it costs
    # nothing per-request once loaded (prefill/decode speed measured flat
    # across 4096-32768); the only cost is a one-time ~8-12s reload whenever
    # this value changes, which happens at startup, not mid-session.
    num_ctx = cfg["llm"]["num_ctx"]
    # Keeps the model resident in VRAM between utterances. THE single biggest
    # latency lever measured on this rig: a warm call is ~0.3s, a cold one
    # pays ~6.5s to load the model first (measured, and flat across every
    # num_ctx tried - so shrinking the context window does NOT help here).
    # Ollama's default unloads an idle model after a few minutes, which is
    # exactly wrong for a push-to-talk assistant used in bursts: every "first
    # question after a break" paid full load cost. See docs/BUGS.md.
    keep_alive = cfg["llm"]["keep_alive"]
    schemas = tools.build_tool_schemas(cfg)
    base_confirm = confirm or tools.DEFAULT_CONFIRM

    messages = [{"role": "system", "content": _SYSTEM_PROMPT}]
    if history:
        messages.extend(history)
    # Retrieval happens here, as plain arithmetic, BEFORE the model is ever
    # called - not as a tool the model has to decide to call. That's the
    # whole reason this beats a "roadmap + fetch" pattern: no extra LLM
    # round trip, and no tool-selection step for a small model to get wrong.
    # See vault.retrieve()'s docstring and docs/BUGS.md for the live
    # comparison that motivated this.
    vault_note = vault.retrieve(text, cfg)
    if vault_note:
        # The wording matters and is deliberate. This used to say "the user's
        # personal notes", which collided with _SYSTEM_PROMPT's instruction to
        # always call a tool for questions about "notes" - so the model
        # ignored what was right here and called notion_search instead. Says
        # "your memory" now: it is Dawna's own, and nothing here should read
        # as a pointer to some external source she ought to go fetch.
        # See docs/BUGS.md.
        messages.append({
            "role": "system",
            "content": (
                "From your own memory, these facts about the user are true "
                f"and already available to you - answer from them directly:\n{vault_note}"
            ),
        })
    messages.append({"role": "user", "content": text})

    known_tool_names = {schema["function"]["name"] for schema in schemas}

    for _round in range(MAX_TOOL_ROUNDS):
        # think=False: qwen3 (and other hybrid-reasoning models) default to
        # emitting a long chain-of-thought block before every reply, which
        # measured 10-20x slower than answering directly (BUGS.md) for no
        # accuracy gain we could detect on this model's tool-call decisions -
        # unacceptable for a "processing" blip meant to feel like ~1-2s.
        # Harmless no-op on models without a thinking mode (e.g. qwen2.5),
        # confirmed live rather than assumed.
        response = client.chat(
            model=model, messages=messages, tools=schemas, think=False,
            options={"num_ctx": num_ctx}, keep_alive=keep_alive,
        )
        calls = response["message"].get("tool_calls")
        if not calls:
            pseudo_call = _parse_pseudo_tool_call(
                response["message"].get("content") or "", known_tool_names
            )
            if pseudo_call is None:
                return _content_of(response)
            log.warning(
                "Model wrote a tool call as text instead of a real one; "
                "running it anyway: %s", pseudo_call
            )
            calls = [pseudo_call]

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
            dispatch = _build_dispatch_table(cfg, call_confirm, reset_memory)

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
    return _content_of(client.chat(
        model=model, messages=messages, think=False,
        options={"num_ctx": num_ctx}, keep_alive=keep_alive,
    ))
