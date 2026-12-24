"""Thin wrapper around the Claude API: credentials, structured JSON calls, and cost tracking.

Credentials: ANTHROPIC_API_KEY if set; otherwise the environment variable *named* by
"api_key_env" in workbench.local.json (git-ignored, so a personal variable name never
lands in the repo); otherwise the SDK's own resolution (e.g. an `ant auth login` profile).
"""

from __future__ import annotations

import json
import os
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import anthropic

ROOT = Path(__file__).resolve().parents[1]
LOCAL_CONFIG = ROOT / "workbench.local.json"

DEFAULT_MODEL = os.environ.get("WORKBENCH_MODEL", "claude-opus-5")
DEFAULT_EFFORT = os.environ.get("WORKBENCH_EFFORT", "high")

# Server-side refusal fallback: if a request is declined by a safety classifier, the API
# re-runs it on Anthropic's recommended fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# USD per million tokens: (input, output). Cache reads bill at 0.1x input, writes at 1.25x.
PRICES = {
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-4-5": (1.0, 5.0),
}


class LLMError(RuntimeError):
    pass


class LLMTruncated(LLMError):
    """The model used its whole output budget (mostly thinking) without answering.

    On a few hard cases the model can reason at great length without converging. Retrying
    just repeats the expense, so callers treat this as "no answer" and move on."""
    cost: float = 0.0


@contextmanager
def api_errors():
    """Turn SDK exceptions into LLMError, with a message that is safe to show visitors."""
    try:
        yield
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        raise LLMError("Claude API rejected the credentials; check your API key") from e
    except anthropic.RateLimitError as e:
        raise LLMError("the Claude API is rate limiting this app; try again in a minute") from e
    except anthropic.APIConnectionError as e:
        raise LLMError("could not reach the Claude API; try again shortly") from e
    except anthropic.APIStatusError as e:
        raise LLMError(f"the Claude API returned an error (HTTP {e.status_code})") from e


_ESCAPED_UNICODE = re.compile(r"\\u([0-9a-fA-F]{4})")


def unescape_text(value):
    """Models occasionally double-escape non-ASCII inside JSON strings, so a student would
    see a literal \\u2248 instead of the approximately-equal sign. Undo that, recursively."""
    if isinstance(value, str):
        return _ESCAPED_UNICODE.sub(lambda m: chr(int(m.group(1), 16)), value)
    if isinstance(value, list):
        return [unescape_text(v) for v in value]
    if isinstance(value, dict):
        return {k: unescape_text(v) for k, v in value.items()}
    return value


def _local_config() -> dict:
    try:
        return json.loads(LOCAL_CONFIG.read_text())
    except (OSError, ValueError):
        return {}


def _saved_user_env(name: str) -> str | None:
    """On Windows, a variable saved for the user (System Properties, SetEnvironmentVariable)
    only reaches programs started afterwards. Read the saved value directly so a terminal
    or app that was already open still works."""
    if os.name != "nt":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
            return value or None
    except OSError:
        return None


def _api_key() -> str | None:
    names = ["ANTHROPIC_API_KEY"]
    if _local_config().get("api_key_env"):
        names.append(_local_config()["api_key_env"])
    for name in names:
        key = os.environ.get(name) or _saved_user_env(name)
        if key:
            return key
    return None


# A typical call takes 10-60 s. The SDK default (10 min per attempt, retried) let a dropped
# connection stall a benchmark run for over 20 minutes; fail fast and retry instead.
REQUEST_TIMEOUT = anthropic.Timeout(240.0, connect=15.0)


def make_client() -> anthropic.Anthropic:
    key = _api_key()
    opts = {"max_retries": 3, "timeout": REQUEST_TIMEOUT}
    if key:
        return anthropic.Anthropic(api_key=key, **opts)
    return anthropic.Anthropic(**opts)  # SDK default credential chain


def credentials_available() -> bool:
    return _api_key() is not None


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add(self, usage, model: str) -> float:
        p_in, p_out = PRICES.get(model, PRICES["claude-opus-5"])
        read = getattr(usage, "cache_read_input_tokens", 0) or 0
        write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cost = (usage.input_tokens * p_in + read * p_in * 0.1 + write * p_in * 1.25
                + usage.output_tokens * p_out) / 1e6
        with self._lock:
            self.calls += 1
            self.input_tokens += usage.input_tokens
            self.output_tokens += usage.output_tokens
            self.cache_read_tokens += read
            self.cache_write_tokens += write
            self.cost_usd += cost
        return cost

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("calls", "input_tokens", "output_tokens",
                                               "cache_read_tokens", "cache_write_tokens", "cost_usd")}


class JsonLLM(Protocol):
    """Anything that can answer a conversation with JSON matching a schema.
    The real implementation calls Claude; tests substitute a scripted fake."""
    model: str

    def json(self, system: str, messages: list[dict], schema: dict) -> tuple[dict, list, float]:
        """Returns (parsed JSON, assistant content blocks to append to history, cost in USD)."""
        ...


class ClaudeJSON:
    def __init__(self, model: str = DEFAULT_MODEL, effort: str = DEFAULT_EFFORT,
                 client: anthropic.Anthropic | None = None, max_tokens: int = 24000):
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens  # caps the worst-case cost of one call (~$0.60 on Opus 5)
        self.client = client or make_client()
        self.usage = Usage()

    def json(self, system: str, messages: list[dict], schema: dict) -> tuple[dict, list, float]:
        kwargs = {}
        if self.model in ("claude-opus-5", "claude-fable-5-1"):
            kwargs = {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        # Streamed so a large max_tokens can't hit HTTP timeouts.
        with api_errors():
            with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=self.max_tokens,
                # the system prompt is identical for every case, so cache it
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=messages,
                output_config={"effort": self.effort,
                               "format": {"type": "json_schema", "schema": schema}},
                **kwargs,
            ) as stream:
                response = stream.get_final_message()

        cost = self.usage.add(response.usage, response.model)
        if response.stop_reason == "refusal":
            raise LLMError(f"request refused ({getattr(response.stop_details, 'category', None)})")
        if response.stop_reason == "max_tokens":
            err = LLMTruncated(f"used all {self.max_tokens} output tokens without answering")
            err.cost = cost
            raise err
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise LLMError("response had no text block")
        return unescape_text(json.loads(text)), list(response.content), cost
