"""
core/bootstrapper.py — OMNI-IDE v2
Self-healing launcher:
  • Checks for required packages and minimum versions
  • Auto-installs / upgrades missing or outdated dependencies via pip
  • Wraps the application entry point in a global exception handler
  • Logs all crashes to crash_log.txt with full traceback + system context
  • Shows a native dialog on fatal error (no silent death)
"""

from __future__ import annotations

import os
import sys
import platform
import subprocess
import traceback
import datetime
from pathlib import Path
from typing import Callable

# ---------------------------------------------------------------------------
# Minimum version requirements
# ---------------------------------------------------------------------------

REQUIRED_PACKAGES: list[tuple[str, str, str]] = [
    # (import_name,  pip_name,              min_version)
    ("PyQt6",        "PyQt6>=6.6.0",        "6.6.0"),
    ("litellm",      "litellm>=1.40.0",     "1.40.0"),
    ("watchdog",     "watchdog>=4.0.0",     "4.0.0"),
    ("orjson",       "orjson>=3.9.0",       "3.9.0"),
    ("dotenv",       "python-dotenv",       "0.1.0"),
    ("docx",         "python-docx",         "1.1.0"),
]

# QScintilla is a separate check — different import name
QSCINTILLA_PIP  = "PyQt6-QScintilla>=2.14.0"
QSCINTILLA_MIN  = "2.14.0"

CRASH_LOG_PATH  = Path(__file__).parent.parent / "crash_log.txt"
APP_ROOT        = Path(__file__).parent.parent


# ---------------------------------------------------------------------------
# Version comparison helper
# ---------------------------------------------------------------------------

def _version_tuple(v: str) -> tuple[int, ...]:
    """Convert '1.40.2' → (1, 40, 2)."""
    return tuple(int(x) for x in v.split(".")[:3] if x.isdigit())


def _installed_version(import_name: str) -> str | None:
    """Return the installed version string, or None if not installed."""
    try:
        import importlib.metadata
        # Map import name → dist name for common mismatches
        dist_map = {
            "PyQt6":   "PyQt6",
            "litellm": "litellm",
            "watchdog":"watchdog",
            "orjson":  "orjson",
        }
        dist = dist_map.get(import_name, import_name)
        return importlib.metadata.version(dist)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Dependency bootstrap
# ---------------------------------------------------------------------------

def _pip_install(pip_spec: str) -> bool:
    """Run pip install for the given spec. Returns True on success."""
    print(f"[bootstrapper] Installing: {pip_spec}", flush=True)
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--upgrade", pip_spec],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"[bootstrapper] ERROR: {result.stderr[:400]}", flush=True)
        return False
    print(f"[bootstrapper] OK: {pip_spec}", flush=True)
    return True


def ensure_dependencies() -> list[str]:
    """
    Check and install all required packages.
    Returns list of any packages that STILL failed after install attempts.
    """
    failed: list[str] = []

    all_packages = list(REQUIRED_PACKAGES)

    for import_name, pip_spec, min_ver in all_packages:
        installed = _installed_version(import_name)
        needs_install = False

        if installed is None:
            print(f"[bootstrapper] Missing: {import_name}", flush=True)
            needs_install = True
        elif _version_tuple(installed) < _version_tuple(min_ver):
            print(
                f"[bootstrapper] Outdated: {import_name} "
                f"(got {installed}, need {min_ver})",
                flush=True,
            )
            needs_install = True
        else:
            print(f"[bootstrapper] OK: {import_name} {installed}", flush=True)

        if needs_install:
            if not _pip_install(pip_spec):
                failed.append(import_name)

    # QScintilla check (import is PyQt6.Qsci)
    try:
        from PyQt6.Qsci import QsciScintilla  # noqa: F401
        print("[bootstrapper] OK: PyQt6-QScintilla", flush=True)
    except ImportError:
        print("[bootstrapper] Missing: PyQt6-QScintilla", flush=True)
        if not _pip_install(QSCINTILLA_PIP):
            failed.append("PyQt6-QScintilla")

    return failed


# ---------------------------------------------------------------------------
# Crash logger
# ---------------------------------------------------------------------------

def _write_crash_log(exc_type, exc_value, exc_tb) -> str:
    """Write a crash report to crash_log.txt. Returns the log file path."""
    now    = datetime.datetime.now().isoformat(sep=" ", timespec="seconds")
    lines  = [
        "=" * 72,
        f"OMNI-IDE CRASH REPORT — {now}",
        "=" * 72,
        f"Python  : {sys.version}",
        f"Platform: {platform.platform()}",
        f"CWD     : {os.getcwd()}",
        "",
        "TRACEBACK:",
        "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
        "",
    ]
    report = "\n".join(lines)

    try:
        with open(CRASH_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(report)
    except OSError:
        pass  # can't log — at least we tried

    return str(CRASH_LOG_PATH)


# ---------------------------------------------------------------------------
# Global exception handler
# ---------------------------------------------------------------------------

def _global_exception_hook(exc_type, exc_value, exc_tb):
    """
    Installed as sys.excepthook.
    Logs the crash and shows a Qt error dialog instead of terminating silently.
    """
    log_path = _write_crash_log(exc_type, exc_value, exc_tb)

    # Print to stderr as well (useful when running from terminal)
    traceback.print_exception(exc_type, exc_value, exc_tb, file=sys.stderr)

    # Attempt to show a GUI dialog if Qt is available
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance()
        if app is None:
            app = QApplication(sys.argv)

        msg = QMessageBox()
        msg.setWindowTitle("OMNI-IDE — Unhandled Exception")
        msg.setIcon(QMessageBox.Icon.Critical)
        msg.setText(
            f"<b>OMNI-IDE encountered an unexpected error.</b><br><br>"
            f"<code>{exc_type.__name__}: {str(exc_value)[:200]}</code>"
        )
        msg.setInformativeText(
            f"A full crash report has been saved to:<br>"
            f"<code>{log_path}</code><br><br>"
            f"The application will attempt to continue running."
        )
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.exec()
    except Exception:
        pass   # If even Qt fails, the log is all we can do


def install_exception_hook() -> None:
    """Must be called once before the app starts."""
    sys.excepthook = _global_exception_hook


# ---------------------------------------------------------------------------
# Bootstrap splash (shown while pip is running)
# ---------------------------------------------------------------------------

class BootstrapSplash:
    """
    Minimal CLI splash — shown before Qt is guaranteed available.
    Upgrades to a QSplashScreen once Qt is confirmed.
    """

    def __init__(self) -> None:
        self._qt_splash = None

    def show_cli(self, message: str) -> None:
        print(f"[OMNI-IDE] {message}", flush=True)

    def show_qt(self, message: str) -> None:
        if self._qt_splash:
            try:
                self._qt_splash.showMessage(
                    message,
                    alignment=0x84,   # AlignBottom | AlignHCenter
                )
                from PyQt6.QtWidgets import QApplication
                QApplication.processEvents()
            except Exception:
                pass

    def update(self, message: str) -> None:
        self.show_cli(message)
        self.show_qt(message)

    def launch_qt_splash(self) -> None:
        """Upgrade to a real QSplashScreen after Qt is confirmed working."""
        try:
            from PyQt6.QtWidgets import QSplashScreen, QApplication
            from PyQt6.QtGui     import QPixmap, QPainter, QColor, QFont
            from PyQt6.QtCore    import Qt

            from core.constants import APP_ICON
            px = QPixmap(480, 260)
            px.fill(QColor("#21252b"))

            painter = QPainter(px)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            
            # Draw Logo if exists
            if Path(APP_ICON).exists():
                icon_px = QPixmap(APP_ICON).scaled(100, 100, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                painter.drawPixmap(190, 40, icon_px)
            
            painter.setPen(QColor("#528bff"))
            f = QFont("Inter", 26, QFont.Weight.Bold)
            painter.setFont(f)
            painter.drawText(px.rect().adjusted(0, 100, 0, 0), Qt.AlignmentFlag.AlignCenter, "OMNI-IDE")
            
            painter.setPen(QColor("#5c6370"))
            f2 = QFont("Inter", 11)
            painter.setFont(f2)
            painter.drawText(
                px.rect().adjusted(0, 160, 0, 0),
                Qt.AlignmentFlag.AlignCenter,
                "Initialising…",
            )
            painter.end()

            from PyQt6.QtWidgets import QSplashScreen
            splash = QSplashScreen(px)
            splash.show()
            QApplication.processEvents()
            self._qt_splash = splash
        except Exception:
            pass

    def close(self) -> None:
        if self._qt_splash:
            try:
                self._qt_splash.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def load_env_file() -> None:
    """Load .env file if it exists, using python-dotenv or simple fallback."""
    env_path = APP_ROOT / ".env"
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(dotenv_path=env_path)
    except ImportError:
        # Simple fallback parser
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip().strip("'").strip('"')

def bootstrap_and_launch(main_fn: Callable[[], None]) -> None:
    """
    Full bootstrap sequence:
      1. Install exception hook
      2. Check / install dependencies
      3. Show splash
      4. Call main_fn()
    """
    install_exception_hook()
    load_env_file()

    splash = BootstrapSplash()
    splash.show_cli("Starting OMNI-IDE…")
    splash.show_cli("Checking dependencies…")

    failed = ensure_dependencies()
    if failed:
        splash.show_cli(
            f"WARNING: Could not install: {', '.join(failed)}. "
            "Some features may be unavailable."
        )

    # Now Qt should be available — init the app object early for the splash
    try:
        from PyQt6.QtWidgets import QApplication
        if QApplication.instance() is None:
            _app = QApplication(sys.argv)
        splash.launch_qt_splash()
        splash.update("Loading OMNI-IDE…")
    except Exception as exc:
        splash.show_cli(f"Qt init warning: {exc}")

    try:
        main_fn(splash=splash)
    except SystemExit:
        raise
    except Exception:
        _global_exception_hook(*sys.exc_info())
    finally:
        splash.close()
