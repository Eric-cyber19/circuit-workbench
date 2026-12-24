"""Spending limits for the public site.

Two layers, both persisted to a small JSON file so a restart doesn't reset them:
  * a global daily budget in USD: when today's AI spend reaches it, AI features pause
    until tomorrow (UTC). Viewing examples and simulating stay free and always work.
  * per-visitor daily quotas for each AI action (by client IP).

This is the in-app half of the protection; also set a spend limit in the Anthropic
Console so there is a hard ceiling outside the app.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import threading
from pathlib import Path

DEFAULT_QUOTAS = {"extract": 5, "chat": 25, "debug": 3}


class LimitExceeded(Exception):
    def __init__(self, message: str, retry: str = "tomorrow"):
        super().__init__(message)
        self.retry = retry


class SpendGuard:
    def __init__(self, path: Path, daily_budget_usd: float | None = None,
                 quotas: dict[str, int] | None = None):
        self.path = path
        self.daily_budget = float(daily_budget_usd if daily_budget_usd is not None
                                  else os.environ.get("WORKBENCH_DAILY_BUDGET_USD", "3"))
        self.quotas = {**DEFAULT_QUOTAS, **(quotas or {})}
        for action in self.quotas:
            env = os.environ.get(f"WORKBENCH_QUOTA_{action.upper()}")
            if env:
                self.quotas[action] = int(env)
        self._lock = threading.Lock()
        self._state = self._load()

    @staticmethod
    def _today() -> str:
        return dt.datetime.now(dt.timezone.utc).date().isoformat()

    def _roll_over(self) -> None:
        """Start a fresh day if the date changed. Call with the lock held."""
        if self._state["day"] != self._today():
            self._state = {"day": self._today(), "spent": 0.0, "visitors": {}}

    def _load(self) -> dict:
        try:
            state = json.loads(self.path.read_text())
        except (OSError, ValueError):
            state = {}
        if state.get("day") != self._today():
            state = {"day": self._today(), "spent": 0.0, "visitors": {}}
        return state

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state))
        tmp.replace(self.path)

    @staticmethod
    def _visitor_key(ip: str) -> str:
        return hashlib.sha256(ip.encode()).hexdigest()[:16]  # don't store raw IPs

    def check(self, action: str, ip: str) -> None:
        """Raise LimitExceeded if this visitor may not run `action` now."""
        with self._lock:
            self._roll_over()
            if self._state["spent"] >= self.daily_budget:
                raise LimitExceeded("The demo has used today's AI budget. The 3D viewer, "
                                    "examples and simulation still work; AI features "
                                    "come back tomorrow.")
            used = self._state["visitors"].get(self._visitor_key(ip), {}).get(action, 0)
            if used >= self.quotas.get(action, 0):
                raise LimitExceeded(f"You've reached today's limit of {self.quotas[action]} "
                                    f"{action} requests. Try again tomorrow.")

    def record(self, action: str, ip: str, cost_usd: float) -> None:
        with self._lock:
            self._roll_over()
            v = self._state["visitors"].setdefault(self._visitor_key(ip), {})
            v[action] = v.get(action, 0) + 1
            self._state["spent"] = round(self._state["spent"] + cost_usd, 6)
            self._save()

    def status(self, ip: str) -> dict:
        with self._lock:
            self._roll_over()
            used = self._state["visitors"].get(self._visitor_key(ip), {})
            return {
                "budget_remaining_today": max(0.0, round(self.daily_budget - self._state["spent"], 4)),
                "ai_available": self._state["spent"] < self.daily_budget,
                "remaining": {a: max(0, q - used.get(a, 0)) for a, q in self.quotas.items()},
            }
