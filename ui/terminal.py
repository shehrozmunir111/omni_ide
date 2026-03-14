"""
ui/terminal.py — OMNI-IDE v2
Integrated terminal:
  • QProcess-based shell execution (bash / cmd)
  • Full colour ANSI-strip output
  • Command history (up/down arrows)
  • STDERR pipe: if output contains 'Traceback' → one-click AI fix button
  • WatchdogFileWatcher: monitors project directory using watchdog library
  • FileWatcher signals used by WorkspaceManager to reload changed files
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Optional, Callable

from PyQt6.QtCore    import (
    Qt, QObject, QProcess, QTimer, pyqtSignal, pyqtSlot, QThread,
)
from PyQt6.QtGui     import (
    QFont, QColor, QTextCharFormat, QTextCursor, QKeyEvent,
)
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPlainTextEdit,
    QPushButton, QLabel, QLineEdit, QFrame,
)

sys.path.insert(0, str(Path(__file__).parent.parent))
from core.constants import (
    FONT_CODE, FONT_CODE_FALLBACK, FONT_SIZE_CODE,
    TERMINAL_SCROLLBACK, PALETTE as C,
)

TRACEBACK_RE = re.compile(r"Traceback \(most recent call last\)", re.MULTILINE)
ANSI_ESC_RE  = re.compile(r"\x1b\[[0-9;]*[mGKHF]")


def _strip_ansi(text: str) -> str:
    return ANSI_ESC_RE.sub("", text)


# ════════════════════════════════════════════════════════════════════════════
# WatchdogThread — wraps watchdog.Observer in a QThread
# ════════════════════════════════════════════════════════════════════════════

class WatchdogThread(QThread):
    """
    Runs watchdog.Observer on a background thread.
    Emits file_changed(path) and dir_changed(path) on the Qt event loop.
    """

    file_changed = pyqtSignal(str)
    dir_changed  = pyqtSignal(str)

    def __init__(self, watch_path: str, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._path     = watch_path
        self._observer = None
        self._running  = False

    def run(self) -> None:
        try:
            from watchdog.observers import Observer
            from watchdog.events    import FileSystemEventHandler

            class _Handler(FileSystemEventHandler):
                def __init__(self, sig_file, sig_dir) -> None:
                    self._sf = sig_file
                    self._sd = sig_dir

                def on_modified(self, event):
                    if event.is_directory:
                        self._sd.emit(event.src_path)
                    else:
                        self._sf.emit(event.src_path)

                def on_created(self, event):
                    if event.is_directory:
                        self._sd.emit(event.src_path)
                    else:
                        self._sf.emit(event.src_path)

                def on_deleted(self, event):
                    if event.is_directory:
                        self._sd.emit(event.src_path)
                    else:
                        self._sf.emit(event.src_path)

            handler        = _Handler(self.file_changed, self.dir_changed)
            self._observer = Observer()
            self._observer.schedule(handler, self._path, recursive=True)
            self._observer.start()
            self._running = True
            self._observer.join()
        except ImportError:
            pass   # watchdog not installed; degrade gracefully
        except Exception:
            pass

    def stop(self) -> None:
        if self._observer:
            self._observer.stop()
            self._observer.join()


# ════════════════════════════════════════════════════════════════════════════
# _AIErrorBanner — one-click fix strip that appears after a Traceback
# ════════════════════════════════════════════════════════════════════════════

class _AIErrorBanner(QFrame):

    fix_requested = pyqtSignal(str)   # full stderr text

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._stderr_buf = ""
        self.setStyleSheet(
            f"background:{C['bg_darkest']};border-top:2px solid {C['red']};"
        )
        self.setFixedHeight(40)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 4, 12, 4)

        icon  = QLabel("⚠")
        icon.setStyleSheet(f"color:{C['red']};font-size:16px;")
        msg   = QLabel("Runtime error detected —")
        msg.setStyleSheet(f"color:{C['fg']};font-size:12px;")

        btn = QPushButton("✦ One-Click AI Fix")
        btn.setStyleSheet(
            f"background:{C['red']};color:#fff;font-weight:700;"
            f"border-radius:5px;padding:4px 14px;font-size:12px;"
        )
        btn.clicked.connect(self._on_click)

        self._btn_close = QPushButton("✕")
        self._btn_close.setFixedSize(22, 22)
        self._btn_close.setStyleSheet(
            f"background:transparent;color:{C['fg_dim']};border:none;font-size:14px;"
        )
        self._btn_close.clicked.connect(self.hide)

        layout.addWidget(icon)
        layout.addWidget(msg)
        layout.addWidget(btn)
        layout.addStretch()
        layout.addWidget(self._btn_close)
        self.hide()

    def show_for(self, stderr: str) -> None:
        self._stderr_buf = stderr
        self.show()

    def _on_click(self) -> None:
        self.fix_requested.emit(self._stderr_buf)
        self.hide()


# ════════════════════════════════════════════════════════════════════════════
# TerminalWidget
# ════════════════════════════════════════════════════════════════════════════

class TerminalWidget(QWidget):
    """
    Fully integrated terminal.

    Signals:
        traceback_detected(str)  — stderr captured containing Traceback
        command_finished(int)    — process exit code
    """

    traceback_detected = pyqtSignal(str)
    command_finished   = pyqtSignal(int)
    status_message     = pyqtSignal(str)

    def __init__(
        self,
        brain,                          # BrainEngine — injected
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._brain      = brain
        self._process:   Optional[QProcess] = None
        self._stderr_buf = ""

        self._build_ui()

    # ── UI ─────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Toolbar
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(8, 3, 8, 3)

        self._lbl_status = QLabel("● idle")
        self._lbl_status.setStyleSheet(
            f"color:{C['fg_dim']};font-size:11px;"
        )

        for label, slot in [("Clear", self._clear), ("Kill", self._kill)]:
            btn = QPushButton(label)
            btn.setFixedHeight(22)
            btn.setStyleSheet(
                f"background:{C['selection']};color:{C['fg']};"
                f"border-radius:3px;padding:0 10px;font-size:11px;"
            )
            if label == "Kill":
                btn.setEnabled(False)
                self._btn_kill = btn
            btn.clicked.connect(slot)
            toolbar.addWidget(btn)

        toolbar.insertWidget(0, self._lbl_status)
        toolbar.insertStretch(1)

        # Output pane
        self._output = QPlainTextEdit()
        self._output.setReadOnly(True)
        self._output.setMaximumBlockCount(TERMINAL_SCROLLBACK)
        font = QFont(FONT_CODE, FONT_SIZE_CODE - 1)
        font.setFixedPitch(True)
        if not font.exactMatch():
            font.setFamily(FONT_CODE_FALLBACK)
        self._output.setFont(font)
        self._output.setStyleSheet(
            f"background:{C['bg_darker']};color:{C['fg']};"
            f"border:none;selection-background-color:{C['selection']};"
        )

        # Error banner
        self._error_banner = _AIErrorBanner(self)
        self._error_banner.fix_requested.connect(self._on_fix_request)
        self.traceback_detected.connect(self._error_banner.show_for)

        # Input row
        input_row = QHBoxLayout()
        input_row.setContentsMargins(6, 0, 6, 4)
        self._lbl_prompt = QLabel("$")
        self._lbl_prompt.setStyleSheet(
            f"color:{C['green']};font-family:monospace;font-size:13px;"
        )
        self._input = _HistoryLineEdit()
        self._input.setPlaceholderText("Enter command…")
        self._input.setStyleSheet(
            f"background:{C['bg_darker']};color:{C['fg']};"
            f"border:none;border-top:1px solid {C['border']};"
            f"font-family:'{FONT_CODE}',monospace;font-size:12px;padding:3px 6px;"
        )
        self._input.returnPressed.connect(self._run_input)
        input_row.addWidget(self._lbl_prompt)
        input_row.addWidget(self._input)

        root.addLayout(toolbar)
        root.addWidget(self._output, 1)
        root.addWidget(self._error_banner)
        root.addLayout(input_row)

    # ── Command execution ───────────────────────────────────────────────

    def run_command(self, cmd: str) -> None:
        """Public: programmatically run a shell command."""
        self._input.setText(cmd)
        self._run_input()

    def _run_input(self) -> None:
        cmd = self._input.text().strip()
        if not cmd:
            return
        self._input.push_history(cmd)
        self._input.clear()

        self._append(f"$ {cmd}\n", C["fg_dim"])
        self._stderr_buf = ""
        self._error_banner.hide()

        if self._process and self._process.state() != QProcess.ProcessState.NotRunning:
            self._kill()

        self._process = QProcess(self)
        self._process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self._process.readyReadStandardOutput.connect(self._on_stdout)
        self._process.readyReadStandardError.connect(self._on_stderr)
        self._process.finished.connect(self._on_finished)

        shell   = os.environ.get("SHELL", "/bin/bash") if sys.platform != "win32" else "cmd.exe"
        sh_flag = "-c" if sys.platform != "win32" else "/c"
        self._process.start(shell, [sh_flag, cmd])

        if not self._process.waitForStarted(3000):
            self._append("[error] Could not start process\n", C["red"])
            return

        self._btn_kill.setEnabled(True)
        self._set_status("running", C["yellow"])

    def _on_stdout(self) -> None:
        raw  = bytes(self._process.readAllStandardOutput()).decode("utf-8", errors="replace")
        text = _strip_ansi(raw)
        self._append(text, C["fg"])

    def _on_stderr(self) -> None:
        raw  = bytes(self._process.readAllStandardError()).decode("utf-8", errors="replace")
        text = _strip_ansi(raw)
        self._stderr_buf += text
        self._append(text, C["red"])
        if TRACEBACK_RE.search(self._stderr_buf):
            # Debounce: wait 800 ms for the full trace to arrive
            QTimer.singleShot(800, self._flush_traceback)

    def _flush_traceback(self) -> None:
        if self._stderr_buf and TRACEBACK_RE.search(self._stderr_buf):
            self.traceback_detected.emit(self._stderr_buf)

    def _on_finished(self, code: int, _status) -> None:
        # Final drain
        self._on_stdout()
        self._on_stderr()
        colour = C["green"] if code == 0 else C["red"]
        sym    = "✓" if code == 0 else "✗"
        self._append(f"\n[{sym} exited {code}]\n", colour)
        self._btn_kill.setEnabled(False)
        self._set_status("idle", C["fg_dim"])
        self.command_finished.emit(code)
        self._process = None

    def _on_fix_request(self, stderr: str) -> None:
        """Triggered by the one-click fix banner → route to BrainEngine."""
        self.status_message.emit("Analysing error…")
        signals = self._brain.analyze_error_async(stderr)
        buf: list[str] = []

        @pyqtSlot(str)
        def _tok(t: str) -> None:
            buf.append(t)
            self._append(t, C["cyan"])

        @pyqtSlot()
        def _done() -> None:
            self.status_message.emit("AI analysis complete")

        signals.token.connect(_tok)
        signals.finished.connect(_done)
        signals.error.connect(
            lambda e: self._append(f"\n[AI Error] {e[:300]}\n", C["red"])
        )

    # ── Helpers ─────────────────────────────────────────────────────────

    def _append(self, text: str, colour: str) -> None:
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(colour))
        cursor = self._output.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text, fmt)
        self._output.setTextCursor(cursor)
        self._output.ensureCursorVisible()

    def _clear(self) -> None:
        self._output.clear()

    def _kill(self) -> None:
        if self._process:
            self._process.kill()

    def _set_status(self, label: str, colour: str) -> None:
        self._lbl_status.setText(f"● {label}")
        self._lbl_status.setStyleSheet(f"color:{colour};font-size:11px;")


# ════════════════════════════════════════════════════════════════════════════
# _HistoryLineEdit
# ════════════════════════════════════════════════════════════════════════════

class _HistoryLineEdit(QLineEdit):
    def __init__(self) -> None:
        super().__init__()
        self._history: list[str] = []
        self._idx = -1

    def push_history(self, cmd: str) -> None:
        if cmd and (not self._history or self._history[-1] != cmd):
            self._history.append(cmd)
        self._idx = -1

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        k = event.key()
        if k == Qt.Key.Key_Up:
            if self._history:
                self._idx = min(self._idx + 1, len(self._history) - 1)
                self.setText(self._history[-(self._idx + 1)])
            return
        if k == Qt.Key.Key_Down:
            if self._idx > 0:
                self._idx -= 1
                self.setText(self._history[-(self._idx + 1)])
            elif self._idx == 0:
                self._idx = -1
                self.clear()
            return
        super().keyPressEvent(event)
