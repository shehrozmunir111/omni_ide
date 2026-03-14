"""
brain/engine.py — OMNI-IDE v2
AI Orchestrator:
  • Tiered rotation: Tier-1 (direct) → Tier-2 (50 models)
  • CooldownManager integration — automatic 429 handling
  • GlobalContext — workspace file snapshot injected into every system prompt
  • All calls dispatched via QRunnable / QThreadPool (never blocks main thread)
  • Streaming token delivery via pyqtSignal
  • Nested try-except at every failure boundary — IDE never freezes
"""

from __future__ import annotations

import os
import re
import time
import traceback
import threading
from pathlib import Path
from typing import Callable, Optional, Any

import litellm
from litellm import completion, RateLimitError, APIError, APIConnectionError

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal, pyqtSlot

# Resolve imports relative to project root regardless of working directory
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from core.constants import (
    TIER1_MODELS, TIER2_MODELS, CooldownManager,
    AI_SYSTEM_CTX_CHARS, AI_CHAT_MAX_TOKENS,
    AI_INLINE_MAX_TOKENS, AI_ERROR_MAX_TOKENS,
    LANG_MAP,
)

litellm.set_verbose = False
litellm.suppress_debug_info = True
litellm.telemetry = False
# Silence the logger to prevent "Give Feedback" noise in terminal
import logging
logging.getLogger("LiteLLM").setLevel(logging.CRITICAL)


# ════════════════════════════════════════════════════════════════════════════
# GlobalContext — live workspace snapshot
# ════════════════════════════════════════════════════════════════════════════

class GlobalContext:
    """
    Thread-safe registry that maintains the latest content of every open
    file in the workspace.  Serialised as XML-like blocks injected into
    the system prompt so the model always has full project awareness.
    """

    def __init__(self) -> None:
        self._lock         = threading.RLock()
        self._files:  dict[str, dict[str, str]] = {}   # path → {content, lang}
        self._active: Optional[str] = None
        self._root:   Optional[str] = None

    # ------------------------------------------------------------------
    # Writers (called from editor / workspace on every save)
    # ------------------------------------------------------------------

    def upsert(self, path: str, content: str, lang: str = "text") -> None:
        with self._lock:
            self._files[path] = {"content": content, "lang": lang}

    def remove(self, path: str) -> None:
        with self._lock:
            self._files.pop(path, None)

    def set_active(self, path: str) -> None:
        with self._lock:
            self._active = path

    def set_root(self, root: str) -> None:
        with self._lock:
            self._root = root
        self._scan_disk(root)

    # ------------------------------------------------------------------
    # Disk scanner (loads all text files on project open)
    # ------------------------------------------------------------------

    def _scan_disk(self, root: str, max_files: int = 120) -> None:
        """Background scan of project root to pre-populate context."""
        root_path = Path(root)
        count     = 0
        skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build"}
        skip_exts = {".pyc", ".pyo", ".so", ".dll", ".exe", ".bin", ".jpg", ".png",
                     ".gif", ".ico", ".zip", ".tar", ".gz"}

        for p in root_path.rglob("*"):
            if count >= max_files:
                break
            if p.is_dir() and p.name in skip_dirs:
                continue
            if not p.is_file():
                continue
            if p.suffix.lower() in skip_exts:
                continue
            if p.stat().st_size > 256_000:   # skip files > 256 KB
                continue
            try:
                content = p.read_text(encoding="utf-8", errors="replace")
                lang    = LANG_MAP.get(p.suffix.lower(), "text")
                self.upsert(str(p), content, lang)
                count += 1
            except OSError:
                pass

    # ------------------------------------------------------------------
    # Prompt serialiser
    # ------------------------------------------------------------------

    def to_prompt(self, budget: int = AI_SYSTEM_CTX_CHARS) -> str:
        """Return a compact XML block of the workspace for the system prompt."""
        with self._lock:
            parts: list[str] = ["<workspace>"]
            if self._root:
                parts.append(f"  <root>{self._root}</root>")
            if self._active:
                parts.append(f"  <active_file>{self._active}</active_file>")

            remaining = budget
            # Prioritise active file, then sort by recency heuristic (path length proxy)
            files = sorted(self._files.items(), key=lambda kv: (kv[0] != self._active, len(kv[0])))
            for path, meta in files:
                block = (
                    f'  <file path="{path}" lang="{meta["lang"]}">\n'
                    f'{meta["content"]}\n'
                    f'  </file>'
                )
                if len(block) > remaining:
                    # Fit what we can
                    snippet = block[:remaining] + "\n  <!-- truncated -->\n  </file>"
                    parts.append(snippet)
                    break
                parts.append(block)
                remaining -= len(block)
                if remaining <= 0:
                    break
            parts.append("</workspace>")
            return "\n".join(parts)

    @property
    def active_content(self) -> str:
        with self._lock:
            if self._active and self._active in self._files:
                return self._files[self._active]["content"]
            return ""

    @property
    def active_path(self) -> Optional[str]:
        with self._lock:
            return self._active


# ════════════════════════════════════════════════════════════════════════════
# Worker signals
# ════════════════════════════════════════════════════════════════════════════

class WorkerSignals(QObject):
    token    = pyqtSignal(str)    # streaming chunk
    result   = pyqtSignal(str)    # final complete text (non-streaming)
    model    = pyqtSignal(str)    # which model actually answered
    error    = pyqtSignal(str)    # error description
    finished = pyqtSignal()       # always fired last


# ════════════════════════════════════════════════════════════════════════════
# BrainEngine — core orchestrator
# ════════════════════════════════════════════════════════════════════════════

class BrainEngine:
    """
    Central AI manager.

    Public async methods all return a WorkerSignals object immediately and
    dispatch work to QThreadPool — the Qt main thread is NEVER blocked.

    Model selection order:
      Tier-1 (3 direct-API)  →  Tier-2 (50 failover)
    Any 429 triggers CooldownManager.mark_rate_limited() and advances.
    """

    _SYSTEM_BASE = (
        "You are OMNI, an expert AI coding assistant embedded in a production IDE. "
        "You have full visibility of the user's project via <workspace>. "
        "Always respond with correct, idiomatic, production-quality code.\n\n"
        "### AGENT CAPABILITIES:\n"
        "1. NEW FILES: To create a NEW file, use the format: `[CREATE_FILE: path/to/file.ext]` followed by a code block.\n"
        "2. NEW FOLDERS: To create a directory, use `[CREATE_FOLDER: path/name]`.\n"
        "3. DELETE: To delete a file or folder, use `[DELETE: path/to/item]`.\n"
        "4. MODIFICATIONS: For existing files, ALWAYS use unified diff format (--- / +++).\n"
        "5. ALIGNMENT: When restructuring, provide the necessary diffs to update imports across all affected files.\n\n"
        "Be concise but thorough. Focus on project alignment and clean architecture."
    )

    def __init__(self) -> None:
        self.context  = GlobalContext()
        self.cooldown = CooldownManager()
        self._pool    = QThreadPool.globalInstance()
        self._pool.setMaxThreadCount(8)
        self._sem     = threading.Semaphore(6)  # max concurrent LLM calls

    # ------------------------------------------------------------------
    # Private: single model call
    # ------------------------------------------------------------------

    def _call_one(
        self,
        model: str,
        messages: list[dict],
        max_tokens: int,
        stream: bool,
        on_token: Optional[Callable[[str], None]],
    ) -> str:
        """
        Fire a single completion request.
        Raises RateLimitError / APIError / Exception on failure.
        Never returns empty on success.
        """
        resp = completion(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            stream=stream,
            timeout=90,
        )

        if stream:
            chunks: list[str] = []
            try:
                for chunk in resp:
                    delta = (
                        chunk.choices[0].delta.content
                        if chunk.choices and chunk.choices[0].delta
                        else None
                    ) or ""
                    if delta:
                        chunks.append(delta)
                        if on_token:
                            on_token(delta)
            except Exception as exc:
                # Partial stream — return what we have, re-raise for full retry
                if not chunks:
                    raise
                return "".join(chunks)
            return "".join(chunks)

        return resp.choices[0].message.content or ""

    # ------------------------------------------------------------------
    # Private: tiered rotation
    # ------------------------------------------------------------------

    def call_with_rotation(
        self,
        messages: list[dict],
        max_tokens: int = AI_CHAT_MAX_TOKENS,
        stream: bool = True,
        on_token: Optional[Callable[[str], None]] = None,
        on_model: Optional[Callable[[str], None]] = None,
    ) -> str:
        """
        Walk Tier-1 → Tier-2.  Any 429 → cooldown + next model.
        Raises RuntimeError only if ALL models fail.
        """
        tier1_avail = self.cooldown.available_models(TIER1_MODELS)
        tier2_avail = self.cooldown.available_models(TIER2_MODELS)
        candidates  = tier1_avail + tier2_avail

        if not candidates:
            raise RuntimeError(
                "All models are on cooldown. "
                "Please wait or add API keys for more providers."
            )

        last_exc: Optional[Exception] = None

        for model in candidates:
            try:
                with self._sem:
                    text = self._call_one(model, messages, max_tokens, stream, on_token)
                if on_model:
                    on_model(model)
                return text

            except RateLimitError as exc:
                penalty = self.cooldown.mark_rate_limited(model)
                last_exc = exc
                # Brief sleep to avoid hammering all models simultaneously
                time.sleep(0.05)
                continue

            except (APIConnectionError, TimeoutError) as exc:
                last_exc = exc
                continue

            except APIError as exc:
                last_exc = exc
                # Hard 4xx (bad key, bad request) → surface immediately
                if hasattr(exc, "status_code") and exc.status_code in (400, 401, 403):
                    raise
                continue

            except Exception as exc:
                last_exc = exc
                continue

        raise RuntimeError(
            f"All {len(candidates)} available models failed. "
            f"Last error: {last_exc}\n\n"
            "TIP: Ensure your API keys are set in the .env file (see .env.example)."
        )

    # ------------------------------------------------------------------
    # Private: message builder
    # ------------------------------------------------------------------

    def _build(
        self,
        user: str,
        history: Optional[list[dict]] = None,
        inject_context: bool = True,
        extra_system: str = "",
    ) -> list[dict]:
        system = self._SYSTEM_BASE
        if extra_system:
            system += "\n\n" + extra_system
        if inject_context:
            system += "\n\n" + self.context.to_prompt()

        msgs: list[dict] = [{"role": "system", "content": system}]
        if history:
            msgs.extend(history)
        msgs.append({"role": "user", "content": user})
        return msgs

    # ------------------------------------------------------------------
    # Private: dispatch to thread pool
    # ------------------------------------------------------------------

    def _dispatch(
        self,
        messages: list[dict],
        max_tokens: int,
        stream: bool,
        signals: WorkerSignals,
    ) -> None:
        worker = _Worker(
            engine=self,
            messages=messages,
            max_tokens=max_tokens,
            stream=stream,
            signals=signals,
        )
        self._pool.start(worker)

    # ------------------------------------------------------------------
    # Public async API
    # ------------------------------------------------------------------

    def chat_async(
        self,
        user_prompt: str,
        history: Optional[list[dict]] = None,
        inject_context: bool = True,
        stream: bool = True,
        max_tokens: int = AI_CHAT_MAX_TOKENS,
    ) -> WorkerSignals:
        """General-purpose chat — returns WorkerSignals immediately."""
        signals  = WorkerSignals()
        messages = self._build(user_prompt, history, inject_context)
        self._dispatch(messages, max_tokens, stream, signals)
        return signals

    def inline_suggest_async(
        self,
        prefix: str,
        suffix: str,
        language: str = "python",
    ) -> WorkerSignals:
        """Ghost-text inline completion — short, fast, no project context."""
        signals = WorkerSignals()
        prompt  = (
            f"Complete the following {language} code. "
            "Output ONLY the completion text — no explanation, no markdown fences.\n\n"
            f"### PREFIX\n{prefix[-1200:]}\n"
            f"### SUFFIX\n{suffix[:400]}\n"
            "### COMPLETION"
        )
        messages = self._build(prompt, inject_context=False)
        self._dispatch(messages, AI_INLINE_MAX_TOKENS, False, signals)
        return signals

    def analyze_error_async(self, stderr_text: str) -> WorkerSignals:
        """
        Automatic one-click error analysis.
        Triggered by TerminalWidget when STDERR contains 'Traceback'.
        """
        signals = WorkerSignals()
        prompt  = (
            "The following error was captured from the integrated terminal. "
            "Identify the root cause, pinpoint the exact file and line, "
            "and produce a minimal unified diff patch that fixes the problem. "
            "If multiple fixes are viable, list them in order of confidence.\n\n"
            f"```\n{stderr_text[-3000:]}\n```"
        )
        messages = self._build(prompt, inject_context=True)
        self._dispatch(messages, AI_ERROR_MAX_TOKENS, True, signals)
        return signals

    def explain_async(self, code: str, file_path: str = "") -> WorkerSignals:
        """Explain a code selection."""
        signals = WorkerSignals()
        lang    = LANG_MAP.get(Path(file_path).suffix.lower(), "code")
        prompt  = (
            f"Explain the following {lang} code clearly and concisely. "
            "Describe what it does, how it works, and flag any potential issues.\n\n"
            f"```{lang}\n{code}\n```"
        )
        messages = self._build(prompt, inject_context=True)
        self._dispatch(messages, AI_CHAT_MAX_TOKENS, True, signals)
        return signals

    def refactor_async(self, code: str, instruction: str, file_path: str = "") -> WorkerSignals:
        """Refactor a selection and return a unified diff."""
        signals = WorkerSignals()
        lang    = LANG_MAP.get(Path(file_path).suffix.lower(), "code")
        prompt  = (
            f"Refactor the following {lang} code according to this instruction: "
            f"{instruction}\n\n"
            "Return ONLY a unified diff (--- a/file +++ b/file).\n\n"
            f"```{lang}\n{code}\n```"
        )
        messages = self._build(prompt, inject_context=True)
        self._dispatch(messages, AI_CHAT_MAX_TOKENS, True, signals)
        return signals

    def generate_tests_async(self, code: str, file_path: str = "") -> WorkerSignals:
        """Generate unit tests for selected code."""
        signals = WorkerSignals()
        lang    = LANG_MAP.get(Path(file_path).suffix.lower(), "python")
        prompt  = (
            f"Generate comprehensive {lang} unit tests for the following code. "
            "Use pytest conventions. Cover edge cases, happy paths, and error paths.\n\n"
            f"```{lang}\n{code}\n```"
        )
        messages = self._build(prompt, inject_context=True)
        self._dispatch(messages, AI_CHAT_MAX_TOKENS, True, signals)
        return signals

    # ------------------------------------------------------------------
    # Patch application
    # ------------------------------------------------------------------

    @staticmethod
    def apply_patch(diff: str, base_dir: str = ".") -> dict[str, str]:
        """
        Apply a unified diff to files under *base_dir*.
        Tries subprocess `patch` first; falls back to pure-Python parser.
        Returns {path: "ok" | "error: …"}.
        """
        import shutil, subprocess
        results: dict[str, str] = {}

        if shutil.which("patch"):
            proc = subprocess.run(
                ["patch", "-p1", "--batch", "--directory", base_dir],
                input=diff, capture_output=True, text=True,
            )
            results["__all__"] = "ok" if proc.returncode == 0 else f"error: {proc.stderr[:300]}"
            return results

        # Pure-Python fallback
        lines  = diff.splitlines(keepends=True)
        target = None
        orig:  list[str] = []
        patched: list[str] = []
        in_hunk = False

        for line in lines:
            if line.startswith("+++ "):
                if target and orig:
                    _write_patched(base_dir, target, patched, results)
                target  = line[4:].split("\t")[0].lstrip("b/").strip()
                orig, patched, in_hunk = [], [], False
            elif line.startswith("--- "):
                continue
            elif line.startswith("@@"):
                in_hunk = True
            elif in_hunk:
                if line.startswith("+"):
                    patched.append(line[1:])
                elif line.startswith("-"):
                    orig.append(line[1:])
                elif line.startswith(" "):
                    orig.append(line[1:])
                    patched.append(line[1:])

        if target and patched:
            _write_patched(base_dir, target, patched, results)

        return results


def _write_patched(base: str, rel: str, lines: list[str], results: dict) -> None:
    abs_path = Path(base) / rel
    try:
        # Ensure directories exist before writing
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text("".join(lines), encoding="utf-8")
        results[rel] = "ok"
    except Exception as exc:
        results[rel] = f"error: {exc}"


# ════════════════════════════════════════════════════════════════════════════
# QRunnable worker — keeps Qt at 60 FPS
# ════════════════════════════════════════════════════════════════════════════

class _Worker(QRunnable):

    def __init__(
        self,
        engine:    BrainEngine,
        messages:  list[dict],
        max_tokens:int,
        stream:    bool,
        signals:   WorkerSignals,
    ) -> None:
        super().__init__()
        self._engine     = engine
        self._messages   = messages
        self._max_tokens = max_tokens
        self._stream     = stream
        self.signals     = signals
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            text = self._engine.call_with_rotation(
                messages   = self._messages,
                max_tokens = self._max_tokens,
                stream     = self._stream,
                on_token   = self.signals.token.emit if self._stream else None,
                on_model   = self.signals.model.emit,
            )
            # Emit result ALWAYS, so final text is captured by history
            self.signals.result.emit(text)
        except Exception:
            self.signals.error.emit(traceback.format_exc())
        finally:
            self.signals.finished.emit()
