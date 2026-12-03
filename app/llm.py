"""
Thin wrapper around the Groq API.

Every agent call goes through `ask_json`, which:
  1. asks the model for a strict JSON object (easy to parse + validate),
  2. retries on Groq free-tier rate limits (HTTP 429),
  3. falls back to a deterministic rule-based answer if anything fails
     (no key, network down, bad JSON) - so a live class demo never breaks.
"""
import json
import time
from typing import Callable

from . import config

_client = None


def _get_client():
    global _client
    if _client is None:
        from groq import Groq
        _client = Groq(api_key=config.GROQ_API_KEY)
    return _client


def ask_json(system: str, user: str, fallback: Callable[[], dict],
             temperature: float = 0.3, retries: int = 3) -> tuple[dict, dict]:
    """Return (answer_dict, meta). meta = {"mode": "groq"|"mock"|"fallback", "tokens": int}"""
    if config.MOCK_LLM:
        return fallback(), {"mode": "mock", "tokens": 0}

    from groq import RateLimitError
    extra = {}
    if "gpt-oss" in config.GROQ_MODEL:
        # keep the model's thinking short and hidden so tokens go to the JSON answer
        extra = {"reasoning_effort": "low", "include_reasoning": False}
    for attempt in range(retries):
        try:
            resp = _get_client().chat.completions.create(
                model=config.GROQ_MODEL,
                temperature=temperature,
                max_tokens=1500,
                response_format={"type": "json_object"},
                **extra,
                messages=[{"role": "system", "content": system + "\nRespond ONLY with a JSON object."},
                          {"role": "user", "content": user}],
            )
            data = json.loads(resp.choices[0].message.content)
            return data, {"mode": "groq", "tokens": resp.usage.total_tokens}
        except RateLimitError:
            time.sleep(2 * (attempt + 1))          # back off: 2s, 4s, 6s
        except Exception as exc:                   # bad JSON, network, auth...
            print(f"[llm] falling back to rules: {exc!r}")
            break
    return fallback(), {"mode": "fallback", "tokens": 0}


if __name__ == "__main__":  # python -m app.llm   -> quick Groq connectivity test
    ans, meta = ask_json(
        "You are a helpful assistant.",
        'Name one Indian festival that increases grocery demand. JSON: {"festival": str, "why": str}',
        fallback=lambda: {"festival": "(mock mode - no API call made)", "why": "set GROQ_API_KEY in .env"},
    )
    print(meta, ans)
