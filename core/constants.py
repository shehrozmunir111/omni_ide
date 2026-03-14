"""
core/constants.py — OMNI-IDE v2
Complete model registry:
  Tier 1 — 3 direct-API primaries
  Tier 2 — 50-model failover (OpenRouter / SambaNova / Groq / Cerebras / Together)
  CooldownManager — thread-safe 60-second per-model blacklist
"""

from __future__ import annotations

import time
import threading
from dataclasses import dataclass, field
from typing import Optional

# ════════════════════════════════════════════════════════════════════════════
# Tier 1 — Hardcoded direct-API primaries (tried first, in order)
# ════════════════════════════════════════════════════════════════════════════

TIER1_MODELS: list[str] = [
    "openai/gpt-4o",
    "anthropic/claude-3-5-sonnet-20241022",
    "openai/gpt-4o-mini",           # fallback within Tier-1 before hitting T2
]

# ════════════════════════════════════════════════════════════════════════════
# Tier 2 — 50-model failover list
# ════════════════════════════════════════════════════════════════════════════

TIER2_MODELS: list[str] = [

    # ── OpenRouter — Free / OSS ──────────────────────────────────────────
    "openrouter/meta-llama/llama-3.1-405b:free",
    "openrouter/meta-llama/llama-3.1-70b:free",
    "openrouter/meta-llama/llama-3.1-8b:free",
    "openrouter/meta-llama/llama-3.3-70b-instruct:free",
    "openrouter/meta-llama/llama-3.2-11b-vision-instruct:free",
    "openrouter/mistralai/mistral-7b-instruct:free",
    "openrouter/mistralai/mixtral-8x7b-instruct:free",
    "openrouter/mistralai/mistral-nemo:free",
    "openrouter/google/gemma-2-9b-it:free",
    "openrouter/google/gemma-2-27b-it:free",
    "openrouter/google/gemini-2.0-flash-exp:free",
    "openrouter/google/gemini-flash-1.5-8b:free",
    "openrouter/qwen/qwen-2-72b-instruct:free",
    "openrouter/qwen/qwen-2.5-72b-instruct:free",
    "openrouter/qwen/qwq-32b:free",
    "openrouter/qwen/qwen-2.5-coder-32b-instruct:free",
    "openrouter/deepseek/deepseek-chat:free",
    "openrouter/deepseek/deepseek-r1:free",
    "openrouter/deepseek/deepseek-coder:free",
    "openrouter/deepseek/deepseek-r1-distill-llama-70b:free",
    "openrouter/microsoft/phi-3.5-mini-128k-instruct:free",
    "openrouter/microsoft/phi-3-medium-128k-instruct:free",
    "openrouter/nousresearch/hermes-3-llama-3.1-405b:free",
    "openrouter/openchat/openchat-7b:free",
    "openrouter/01-ai/yi-large:free",

    # ── OpenRouter — Paid / Premium ──────────────────────────────────────
    "openrouter/anthropic/claude-3-haiku",
    "openrouter/anthropic/claude-3-opus",
    "openrouter/openai/gpt-4o-mini",
    "openrouter/openai/gpt-4-turbo",
    "openrouter/google/gemini-pro-1.5",
    "openrouter/google/gemini-flash-1.5",
    "openrouter/cohere/command-r-plus",
    "openrouter/cohere/command-r",
    "openrouter/perplexity/llama-3.1-sonar-large-128k-online",
    "openrouter/nvidia/llama-3.1-nemotron-70b-instruct",

    # ── SambaNova ────────────────────────────────────────────────────────
    "sambanova/Meta-Llama-3.3-70B-Instruct",
    "sambanova/Meta-Llama-3.1-70B-Instruct",
    "sambanova/Meta-Llama-3.1-405B-Instruct",
    "sambanova/Meta-Llama-3.2-1B-Instruct",
    "sambanova/Meta-Llama-3.2-3B-Instruct",
    "sambanova/Qwen2.5-72B-Instruct",
    "sambanova/Qwen2.5-Coder-32B-Instruct",
    "sambanova/DeepSeek-R1",
    "sambanova/DeepSeek-V3-0324",

    # ── Groq ─────────────────────────────────────────────────────────────
    "groq/llama-3.3-70b-versatile",
    "groq/llama-3.1-70b-versatile",
    "groq/llama-3.1-8b-instant",
    "groq/mixtral-8x7b-32768",
    "groq/gemma2-9b-it",
    "groq/deepseek-r1-distill-llama-70b",
]

_TIER2_COUNT = len(TIER2_MODELS)
assert _TIER2_COUNT == 50, (
    f"Tier-2 list must have exactly 50 entries — found {_TIER2_COUNT}"
)

# ════════════════════════════════════════════════════════════════════════════
# CooldownManager
# ════════════════════════════════════════════════════════════════════════════

COOLDOWN_SECONDS: float = 60.0


@dataclass
class _CooldownEntry:
    expires_at: float
    hit_count:  int = 1


class CooldownManager:
    """
    Thread-safe per-model cooldown registry.

    A model that returns a 429 (Rate Limit) error is blacklisted for
    COOLDOWN_SECONDS.  Repeated hits within the window extend the penalty
    (exponential back-off cap at 10 min).

    Usage:
        mgr = CooldownManager()
        mgr.mark_rate_limited("openai/gpt-4o")
        mgr.is_available("openai/gpt-4o")   # False for 60 s
    """

    MAX_COOLDOWN: float = 600.0   # 10 minutes hard cap

    def __init__(self, cooldown: float = COOLDOWN_SECONDS) -> None:
        self._base     = cooldown
        self._lock     = threading.Lock()
        self._table: dict[str, _CooldownEntry] = {}

    # ------------------------------------------------------------------
    def mark_rate_limited(self, model_id: str) -> float:
        """
        Blacklist *model_id*.  Returns the number of seconds it will be
        excluded for.
        """
        with self._lock:
            existing = self._table.get(model_id)
            if existing:
                # Exponential back-off: 60 → 120 → 240 → … cap 600
                penalty = min(
                    self._base * (2 ** (existing.hit_count - 1)),
                    self.MAX_COOLDOWN,
                )
                existing.expires_at = time.monotonic() + penalty
                existing.hit_count  += 1
            else:
                penalty = self._base
                self._table[model_id] = _CooldownEntry(
                    expires_at=time.monotonic() + penalty,
                    hit_count=1,
                )
            return penalty

    def is_available(self, model_id: str) -> bool:
        """Return True if the model is NOT in cooldown right now."""
        with self._lock:
            entry = self._table.get(model_id)
            if entry is None:
                return True
            if time.monotonic() >= entry.expires_at:
                del self._table[model_id]
                return True
            return False

    def available_models(self, candidates: list[str]) -> list[str]:
        """Filter a list of model IDs to only those currently available."""
        return [m for m in candidates if self.is_available(m)]

    def time_until_available(self, model_id: str) -> float:
        """Seconds until *model_id* exits cooldown (0 if already available)."""
        with self._lock:
            entry = self._table.get(model_id)
            if entry is None:
                return 0.0
            return max(0.0, entry.expires_at - time.monotonic())

    def all_on_cooldown(self) -> list[tuple[str, float, int]]:
        """Return [(model_id, seconds_remaining, hit_count), …] for all cooled models."""
        now = time.monotonic()
        result: list[tuple[str, float, int]] = []
        with self._lock:
            for mid, entry in list(self._table.items()):
                rem = entry.expires_at - now
                if rem > 0:
                    result.append((mid, rem, entry.hit_count))
                else:
                    del self._table[mid]
        return sorted(result, key=lambda x: -x[1])

    def reset(self, model_id: Optional[str] = None) -> None:
        """Manually clear one or all cooldowns."""
        with self._lock:
            if model_id:
                self._table.pop(model_id, None)
            else:
                self._table.clear()


# ════════════════════════════════════════════════════════════════════════════
# Application-wide constants
# ════════════════════════════════════════════════════════════════════════════

APP_NAME          = "OMNI-IDE"
APP_VERSION       = "2.0.0"
APP_ORG           = "OMNI Systems"

from pathlib import Path
ASSETS_DIR        = Path(__file__).parent.parent / "assets"
APP_ICON          = str(ASSETS_DIR / "logo.png")

# Fonts
FONT_CODE         = "JetBrains Mono"
FONT_CODE_FALLBACK= "Courier New"
FONT_UI           = "Inter"
FONT_UI_FALLBACK  = "Segoe UI"
FONT_SIZE_CODE    = 13
FONT_SIZE_UI      = 13

# Editor
EDITOR_EDGE_SOFT  = 80
EDITOR_EDGE_HARD  = 120
EDITOR_TAB_WIDTH  = 4

# AI token budgets
AI_SYSTEM_CTX_CHARS  = 24_000   # chars of project context injected into system prompt
AI_CHAT_MAX_TOKENS   = 4_096
AI_DOCS_MAX_TOKENS   = 8_192
AI_INLINE_MAX_TOKENS = 512
AI_ERROR_MAX_TOKENS  = 2_048

# Terminal
TERMINAL_SCROLLBACK  = 10_000   # lines

# Supported languages for syntax highlighting
LANG_MAP: dict[str, str] = {
    ".py":   "python",
    ".pyw":  "python",
    ".js":   "javascript",
    ".mjs":  "javascript",
    ".ts":   "javascript",
    ".jsx":  "javascript",
    ".tsx":  "javascript",
    ".sql":  "sql",
    ".html": "html",
    ".htm":  "html",
    ".css":  "css",
    ".json": "json",
    ".yaml": "yaml",
    ".yml":  "yaml",
    ".sh":   "bash",
    ".bash": "bash",
    ".cpp":  "cpp",
    ".cc":   "cpp",
    ".h":    "cpp",
    ".c":    "cpp",
    ".java": "java",
    ".rs":   "rust",
    ".go":   "golang",
    ".rb":   "ruby",
    ".xml":  "xml",
    ".toml": "toml",
    ".md":   "markdown",
    ".lua":  "lua",
}

# One-Dark colour palette (shared by QSS + in-code references)
PALETTE: dict[str, str] = {
    "bg":            "#282c34",
    "bg_dark":       "#21252b",
    "bg_darker":     "#1d2026",
    "bg_darkest":    "#181a1f",
    "fg":            "#abb2bf",
    "fg_bright":     "#e8eaf0",
    "fg_dim":        "#5c6370",
    "accent":        "#528bff",
    "accent_light":  "#6b9fff",
    "green":         "#98c379",
    "yellow":        "#e5c07b",
    "red":           "#e06c75",
    "purple":        "#c678dd",
    "cyan":          "#56b6c2",
    "orange":        "#d19a66",
    "selection":     "#3e4451",
    "border":        "#3e4451",
    "border_dark":   "#181a1f",
    "caret_line":    "#2c313a",
    "ghost_text":    "#4b5263",
}
