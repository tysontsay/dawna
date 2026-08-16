"""Phase 0 smoke test: does the local Ollama model support tool-calling?

Sends two prompts to a fake get_weather(city) tool:
  1. one that should trigger it ("what's the weather in Tokyo?")
  2. one that shouldn't ("what's 2+2?")

A model reliable enough to build on should call the tool for #1 with the
right argument, and answer #2 directly with no tool call at all.

Run from the repo root (Ollama must already be running):

    .venv\\Scripts\\python.exe scripts\\check_tool_calling.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from assistant.config import load_config  # noqa: E402

# This is the fake tool itself. In a real call we'd look up the weather;
# here we just prove the model can ask for it with the right argument.
def get_weather(city: str) -> str:
    return f"It's sunny and 72F in {city}."


# This schema is the ONLY thing the model ever sees of this tool — it has no
# access to the Python function above, just this description. The model
# decides whether to call it, and with what arguments, based purely on this.
GET_WEATHER_SCHEMA = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": "The city to get the weather for",
                },
            },
            "required": ["city"],
        },
    },
}


def ask(client, model: str, prompt: str) -> None:
    print(f"\nPrompt: {prompt!r}")
    response = client.chat(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        tools=[GET_WEATHER_SCHEMA],
    )
    calls = response["message"].get("tool_calls")
    if not calls:
        print(f"  No tool call. Model answered directly: {response['message']['content']!r}")
        return
    for call in calls:
        name = call["function"]["name"]
        args = call["function"]["arguments"]
        print(f"  Tool call: {name}({args})")
        if name == "get_weather":
            result = get_weather(**args)
            print(f"  (if we executed it: {result!r})")


def main() -> None:
    import ollama  # deferred: only needed for this smoke test

    cfg = load_config()
    model = cfg["llm"]["model"]
    client = ollama.Client(host=cfg["llm"]["ollama_url"])

    ask(client, model, "What's the weather in Tokyo?")
    ask(client, model, "What's 2+2?")


if __name__ == "__main__":
    main()
