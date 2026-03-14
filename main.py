"""
main.py — OMNI-IDE v2
Final assembly of all modules into the production IDE window.

Layout:
  ┌──────────────────────────────────────────────────────────────────┐
  │  MenuBar  +  ToolBar                                             │
  ├────────────┬─────────────────────────────┬─────────────────────  │
  │  Sidebar   │  Editor Tabs (Centre)        │  AI Chat Panel       │
  │  (Tree)    │                              │  (Right)             │
  │            │                              │                      │
  ├────────────┴─────────────────────────────┴─────────────────────  │
  │  Terminal Dock (Bottom, dockable)                                │
  ├──────────────────────────────────────────────────────────────────┤
  │  Status Bar                                                      │
  └──────────────────────────────────────────────────────────────────┘

Key bindings:
  Ctrl+B       — Build / Run current file
  Ctrl+L       — Ask AI about selection (or whole file)
  Ctrl+I       — Inline ghost-text suggestion
  Ctrl+N       — New file
  Ctrl+O       — Open file
  Ctrl+Shift+O — Open folder
  Ctrl+S       — Save
  Ctrl+Shift+S — Save As
  Ctrl+`       — Toggle terminal
  Ctrl+Shift+A — Toggle AI panel
  Ctrl+Shift+E — Toggle sidebar
  Ctrl+Z / Y   — Undo / Redo
  F5           — Run
"""

from __future__ import annotations

import sys
import os
from pathlib import Path

from PyQt6.QtCore    import Qt, QSize, QTimer, pyqtSignal, pyqtSlot, QSettings, QEvent
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QSplitter, QDockWidget, QStatusBar, QLabel,
    QFileDialog, QMessageBox, QToolBar,
    QTreeView, QHeaderView, QAbstractItemView,
    QScrollArea, QFrame, QTextBrowser, QTextEdit, QPushButton,
    QSizePolicy, QListWidget, QListWidgetItem, QMenu, QDialog,
    QFileIconProvider, QInputDialog,
)
from PyQt6.QtGui import (
    QAction, QFont, QKeySequence,
    QStandardItemModel, QStandardItem, QColor,
    QTextCursor, QKeyEvent, QFileSystemModel, QPalette,
    QIcon, QPainter, QPixmap,
)

# Project-relative imports
sys.path.insert(0, str(Path(__file__).parent))
from core.constants import APP_NAME, APP_VERSION, APP_ORG, PALETTE as C, LANG_MAP, AI_DOCS_MAX_TOKENS, APP_ICON
from brain.engine   import BrainEngine
from ui.editor      import EditorTabWidget, OmniEditor
from ui.terminal    import TerminalWidget, WatchdogThread


# ════════════════════════════════════════════════════════════════════════════
# Minimal AI Chat Panel (self-contained in main.py)
# ════════════════════════════════════════════════════════════════════════════

def _md_to_html(text: str) -> str:
    """Minimal Markdown → HTML for chat bubbles."""
    import html, re
    lines = text.split("\n")
    out:     list[str] = []
    in_code  = False
    code_buf: list[str] = []

    for line in lines:
        if line.startswith("```"):
            if not in_code:
                in_code  = True
                code_buf = []
            else:
                in_code  = False
                body = html.escape("\n".join(code_buf))
                out.append(
                    f'<pre style="background:#1d2026;color:#abb2bf;padding:9px 12px;'
                    f'border-radius:5px;font-family:monospace;font-size:11px;'
                    f'overflow-x:auto;">{body}</pre>'
                )
            continue
        if in_code:
            code_buf.append(line)
            continue

        l = html.escape(line)
        # inline code
        l = re.sub(
            r"`([^`]+)`",
            r'<code style="background:#1d2026;color:#e5c07b;'
            r'border-radius:3px;padding:1px 4px;font-family:monospace;">\1</code>',
            l,
        )
        # bold
        l = re.sub(r"\*\*(.+?)\*\*", r'<b style="color:#e8eaf0;">\1</b>', l)
        # italic
        l = re.sub(r"\*(.+?)\*", r"<i>\1</i>", l)
        # headings
        hm = re.match(r"^(#{1,3})\s+(.*)", l)
        if hm:
            sz = {1: "16", 2: "14", 3: "13"}.get(len(hm.group(1)), "13")
            out.append(
                f'<p style="color:#e8eaf0;font-weight:700;font-size:{sz}px;'
                f'margin:8px 0 3px 0;">{hm.group(2)}</p>'
            )
            continue
        if l.strip() == "":
            out.append('<p style="margin:3px 0;"></p>')
        else:
            out.append(f'<p style="margin:2px 0;color:#abb2bf;">{l}</p>')

    if in_code:
        body = html.escape("\n".join(code_buf))
        out.append(
            f'<pre style="background:#1d2026;color:#abb2bf;padding:9px 12px;'
            f'border-radius:5px;font-family:monospace;font-family:monospace;font-size:11px;'
            f'overflow-x:auto;">{body}</pre>'
        )

    return "".join(out)


class AIChatPanel(QWidget):

    def __init__(self, brain: BrainEngine, parent=None) -> None:
        super().__init__(parent)
        self._brain   = brain
        self._history: list[dict] = []
        self._cur_buf: list[str]  = []
        self._cur_browser: "QTextBrowser | None" = None
        self._cur_layout:  "QVBoxLayout | None"  = None  # Track current assistant bubble layout
        self._history_dirty = False
        import uuid
        self._current_session_id = str(uuid.uuid4())

        self.setObjectName("aiPanel")
        self.setMinimumWidth(240)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header
        hdr = QWidget()
        hdr.setStyleSheet(f"background:{C['bg_dark']};border-bottom:1px solid {C['bg_darkest']};")
        hl  = QHBoxLayout(hdr)
        hl.setContentsMargins(12, 8, 12, 8)
        lbl = QLabel("OMNI AI")
        lbl.setObjectName("aiPanelTitle")
        self._badge = QLabel("ready")
        self._badge.setObjectName("modelBadge")
        self._badge.setStyleSheet(
            f"background:{C['selection']};color:{C['fg_dim']};"
            f"border-radius:10px;padding:2px 10px;font-size:10px;"
        )
        btn_hist = QPushButton("History")
        btn_hist.setFixedHeight(24)
        btn_hist.clicked.connect(self._show_history)
        
        btn_clr = QPushButton("Clear")
        btn_clr.setFixedHeight(24)
        btn_clr.clicked.connect(self._clear)
        
        hl.addWidget(lbl)
        hl.addStretch()
        hl.addWidget(self._badge)
        hl.addWidget(btn_hist)
        hl.addWidget(btn_clr)

        # Quick actions
        qa = QWidget()
        qa.setStyleSheet(f"background:{C['bg_dark']};")
        qa_l = QHBoxLayout(qa)
        qa_l.setContentsMargins(8, 4, 8, 4)
        qa_l.setSpacing(8)

        # ── Explain Button ──
        expl_btn = QPushButton("Explain")
        expl_m = QMenu(self)
        expl_m.addAction("Entire Project", lambda: self._send("Analyse this entire project. How do these modules connect and what is the overall flow?"))
        expl_m.addAction("Current File", lambda: self._send("Explain specifically how this active file works and its key components."))
        expl_m.addAction("Pick File...", self._explain_custom)
        expl_btn.setMenu(expl_m)
        qa_l.addWidget(expl_btn)

        # ── Tests Button ──
        test_btn = QPushButton("Tests")
        test_m = QMenu(self)
        test_m.addAction("Test Current File", lambda: self._send("Write comprehensive pytest unit tests for the active file."))
        test_m.addAction("Test Entire Project", lambda: self._send("Look at the entire project context and design a full test suite. Provide unit tests for core logical paths across all modules."))
        test_btn.setMenu(test_m)
        qa_l.addWidget(test_btn)

        # ── Docs Button ──
        docs_btn = QPushButton("Docs")
        docs_m = QMenu(self)
        docs_m.addAction("Doc Current File", lambda: self._send("Generate professional NumPy-style docstrings for the active file."))
        docs_m.addAction("Full Project AI Report (Word)", self._generate_full_docs_report)
        docs_btn.setMenu(docs_m)
        qa_l.addWidget(docs_btn)

        for b in (expl_btn, test_btn, docs_btn):
            b.setFixedHeight(26)
            b.setStyleSheet(
                f"QPushButton{{background:{C['selection']};color:{C['fg']};border-radius:4px;font-size:11px;padding:0 10px; border:1px solid {C['border']};}}"
                f"QPushButton::menu-indicator{{image:none;}}" # Hide the arrow for cleaner look
            )

        # Chat scroll
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            f"QScrollArea{{border:none;background:{C['bg_dark']};}}"
        )
        self._chat_box = QWidget()
        self._chat_box.setStyleSheet(f"background:{C['bg_dark']};")
        self._chat_layout = QVBoxLayout(self._chat_box)
        self._chat_layout.setContentsMargins(0, 4, 0, 4)
        self._chat_layout.setSpacing(2)
        self._chat_layout.addStretch()
        self._scroll.setWidget(self._chat_box)

        # Input area
        inp_area = QWidget()
        inp_area.setStyleSheet(
            f"background:{C['bg_dark']};border-top:1px solid {C['bg_darkest']};"
        )
        ia_l = QVBoxLayout(inp_area)
        ia_l.setContentsMargins(8, 8, 8, 8)
        ia_l.setSpacing(6)

        self._input = _ChatInput()
        self._input.setObjectName("chatInput")
        self._input.setPlaceholderText("Ask OMNI… (Ctrl+Enter to send)")
        self._input.setMinimumHeight(56)
        self._input.setMaximumHeight(110)
        self._input.submit_requested.connect(self._on_submit)

        send_btn = QPushButton("Send  ⏎")
        send_btn.setObjectName("sendBtn")
        send_btn.setFixedHeight(32)
        send_btn.clicked.connect(self._on_submit)

        ia_l.addWidget(self._input)
        ia_l.addWidget(send_btn)

        root.addWidget(hdr)
        root.addWidget(qa)
        root.addWidget(self._scroll, 1)
        root.addWidget(inp_area)

    # ------------------------------------------------------------------

    def _on_submit(self) -> None:
        text = self._input.toPlainText().strip()
        if not text:
            return

        # Handle @mentions — inject full content of mentioned files
        import re
        mentions = list(set(re.findall(r"@([^\s]+)", text)))
        extra_ctx = []
        for path in mentions:
            try:
                p = Path(path)
                if p.exists() and p.is_file():
                    content = p.read_text(encoding="utf-8", errors="replace")
                    extra_ctx.append(f"### FILE: {path}\n{content}")
            except Exception:
                continue
        
        if extra_ctx:
            text = "I am specifically referring to these files:\n\n" + \
                   "\n\n".join(extra_ctx) + "\n\n---\n\n" + text

        self._input.clear()
        self._send(text)

    def update_file_list(self) -> None:
        """Fetch all text-like files from brain context for @mentions."""
        files = list(self._brain.context._files.keys())
        self._input.set_files(files)

    def _send(self, text: str) -> None:
        self._history_dirty = True
        self._add_bubble("user", text)
        self._history.append({"role": "user", "content": text})
        
        # Pre-append assistant message so it's captured in history even if interrupted
        self._history.append({"role": "assistant", "content": ""})
        
        self._cur_buf   = []
        self._cur_browser, self._cur_layout = self._add_bubble("assistant", "")
        self._badge_state("thinking…", C["yellow"])
        print(f"[OMNI-CHAT] User: {text[:40]}...")

        sig = self._brain.chat_async(
            user_prompt=text,
            history=self._history[:-2], # history before this turn
            inject_context=True,
            stream=True,
        )
        sig.token.connect(self._on_token)
        sig.result.connect(self._on_result)
        sig.model.connect(self._on_model)
        sig.error.connect(self._on_error)
        sig.finished.connect(self._on_done)
        print(f"[OMNI-CHAT] Session ID: {self._current_session_id}")

    @pyqtSlot(str)
    def _on_token(self, tok: str) -> None:
        self._cur_buf.append(tok)
        # Update history in real-time
        if self._history and self._history[-1]["role"] == "assistant":
            self._history[-1]["content"] = "".join(self._cur_buf)
            # PROACTIVE DISK SYNC: Save every 50 tokens to ensure no loss
            if len(self._cur_buf) % 50 == 0:
                self._save_to_history()

        if self._cur_browser:
            self._cur_browser.setHtml(
                f'<body style="background:transparent;">'
                f'{_md_to_html("".join(self._cur_buf))}</body>'
            )
        self._scroll.verticalScrollBar().setValue(
            self._scroll.verticalScrollBar().maximum()
        )

    @pyqtSlot(str)
    def _on_result(self, text: str) -> None:
        print(f"[OMNI-CHAT] Received complete response ({len(text)} chars)")
        if self._cur_browser:
            self._cur_browser.setHtml(
                f'<body style="background:transparent;">{_md_to_html(text)}</body>'
            )
        # Final update
        if self._history and self._history[-1]["role"] == "assistant":
            self._history[-1]["content"] = text
            self._save_to_history() # Final sync
            
            # ── Check for Orchestration and add button ──
            if self._cur_layout and any(x in text for x in ["[CREATE_FILE", "[CREATE_FOLDER", "[DELETE", "--- a/"]):
                btn_box = QHBoxLayout()
                btn_apply = QPushButton("⚡ Apply Project Changes")
                btn_apply.setStyleSheet(
                    f"QPushButton{{background:{C['green']}; color:#1d2026; font-weight:700; "
                    f"border-radius:4px; padding:8px 16px; font-size:11px; margin-top:8px; border:1px solid #1d2026;}}"
                    f"QPushButton:hover{{background:#78a65c; border-color:white;}}"
                )
                btn_apply.clicked.connect(lambda _, t=text, b=btn_apply: self._apply_orchestration(t, b))
                btn_box.addWidget(btn_apply)
                btn_box.addStretch()
                self._cur_layout.addLayout(btn_box)
            
            print(f"[OMNI-CHAT] History updated and synced to disk.")

    @pyqtSlot(str)
    def _on_model(self, mid: str) -> None:
        self._badge_state(mid.split("/")[-1][:26], C["green"])

    @pyqtSlot(str)
    def _on_error(self, err: str) -> None:
        if self._cur_browser:
            self._cur_browser.setHtml(
                f'<body style="background:transparent;">'
                f'<p style="color:{C["red"]};">⚠ {err[:400]}</p></body>'
            )
        self._badge_state("error", C["red"])

    @pyqtSlot()
    def _on_done(self) -> None:
        self._cur_browser = None
        self._cur_buf     = []

    def _explain_custom(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Explain Specific File", "", "All Files (*.*)")
        if path:
            try:
                content = Path(path).read_text(encoding="utf-8", errors="replace")
                prompt = (
                    f"I've picked a specific file: `{path}`.\n\n"
                    f"### FILE CONTENT:\n```\n{content}\n```\n\n"
                    "Please explain exactly what this file does."
                )
                self._send(prompt)
            except Exception as e:
                self._badge_state(f"Error: {str(e)[:20]}", C["red"])

    def _generate_full_docs_report(self) -> None:
        """Analyze project and export to a detailed SRS/Architecture MS Word Doc."""
        srs_prompt = (
            "You are a Senior Technical Architect. Generate a comprehensive Software Requirements Specification (SRS) "
            "and Architectural Design Document for the provided OMNI-IDE project context.\n\n"
            "The document MUST include:\n"
            "1. EXECUTIVE SUMMARY: High-level purpose and core value proposition.\n"
            "2. SYSTEM ARCHITECTURE: Describe the relationship between core, brain, and ui packages. "
            "Identify the event-driven signal/slot architecture.\n"
            "3. FULL DIRECTORY & FILE AUDIT: Iterate through EVERY file in the context. For each file, "
            "provide a detailed description of its role, key classes, and logical importance.\n"
            "4. TECHNOLOGY STACK: Detail the use of PyQt6, QScintilla, LiteLLM, and python-dotenv.\n"
            "5. UI/UX DESIGN: Breakdown of the sidebar, editor, and AI panel layout logic.\n"
            "6. DATA FLOW: How user input travels from the editor/chat to the AI models and back.\n"
            "7. INSTALLATION & SETUP: Clear steps for environment prep and deployment.\n\n"
            "GOAL: Be extremely verbose and technical. Every file must be mentioned by name. "
            "The output should work as a standalone high-level development manual."
        )
        
        self._send(srs_prompt)
        self._badge_state("Architecting SRS…", C["yellow"])
        
        # Use a high-token non-streaming call for the Word generation
        sig = self._brain.chat_async(
            "GENERATE THE FULL SRS DOCUMENT NOW. BE VERBOSE. Include all modules and architecture details.",
            inject_context=True,
            stream=False,
            max_tokens=AI_DOCS_MAX_TOKENS
        )
        # We target the high limit by allowing the AI to use more if it wants
        sig.result.connect(self._save_word_doc)

    def _save_word_doc(self, markdown_text: str) -> None:
        from docx import Document
        from docx.shared import Pt
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        
        doc = Document()
        
        # Style Title
        title = doc.add_heading('Software Requirements Specification (SRS)', 0)
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        
        doc.add_paragraph(f"Generated by OMNI-IDE v{APP_VERSION}").alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.add_page_break()

        # Improved MD to Word logic with basic formatting
        import re
        for line in markdown_text.splitlines():
            line = line.strip()
            if not line:
                continue
                
            if line.startswith("# "):
                doc.add_heading(line[2:], level=1)
            elif line.startswith("## "):
                doc.add_heading(line[3:], level=2)
            elif line.startswith("### "):
                doc.add_heading(line[4:], level=3)
            elif line.startswith("- ") or line.startswith("* "):
                p = doc.add_paragraph(line[2:], style='List Bullet')
                p.paragraph_format.left_indent = Pt(20)
            else:
                p = doc.add_paragraph()
                # Simple bold detection
                parts = re.split(r'(\*\*.*?\*\*)', line)
                for part in parts:
                    if part.startswith("**") and part.endswith("**"):
                        run = p.add_run(part[2:-2])
                        run.bold = True
                    else:
                        p.add_run(part)
                
        # Footer
        section = doc.sections[0]
        footer = section.footer
        footer.paragraphs[0].text = f"© {APP_ORG} - Confidential Documentation"

        path, _ = QFileDialog.getSaveFileName(self, "Save SRS Documentation", "Project_SRS_Report.docx", "Word Files (*.docx)")
        if path:
            doc.save(path)
            self._badge_state("SRS Doc Saved ✓", C["green"])
            QMessageBox.information(self, "Success", f"Professional SRS Documentation saved to:\n{path}")

    def _apply_orchestration(self, text: str, button: QPushButton = None) -> None:
        """Parse and execute CREATE_FOLDER, CREATE_FILE, DELETE and Diffs from AI text."""
        import re, shutil
        base_dir = self._brain.context._root or "."
        log = []

        # 1. Folders
        folders = re.findall(r"\[CREATE_FOLDER:\s*([^\]]+)\]", text)
        for f in folders:
            path = Path(base_dir) / f.strip()
            path.mkdir(parents=True, exist_ok=True)
            log.append(f"Created folder: {f}")

        # 2. Deletions
        deletes = re.findall(r"\[DELETE:\s*([^\]]+)\]", text)
        for d in deletes:
            path = Path(base_dir) / d.strip()
            if path.exists():
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                log.append(f"Deleted: {d}")

        # 3. New Files (Format: [CREATE_FILE: path.py] followed by code)
        file_matches = list(re.finditer(r"\[CREATE_FILE:\s*([^\]]+)\]", text))
        for i, m in enumerate(file_matches):
            fname = m.group(1).strip()
            # Try finding a code block first (cleanest)
            block_match = re.search(r"```(?:\w+)?\n([\s\S]+?)\n```", text[m.end():])
            
            if block_match:
                content = block_match.group(1)
            else:
                # Fallback: take everything until the next tag or end of string
                next_tag = re.search(r"\[(?:CREATE_FILE|CREATE_FOLDER|---)", text[m.end():])
                if next_tag:
                    content = text[m.end():m.end() + next_tag.start()].strip()
                else:
                    content = text[m.end():].strip()
            
            if content:
                fpath = Path(base_dir) / fname
                fpath.parent.mkdir(parents=True, exist_ok=True)
                fpath.write_text(content, encoding="utf-8")
                log.append(f"Created file: {fname}")
                # Tell main window to open it
                mw = self.window()
                if mw and hasattr(mw, "_open_file"):
                    mw._open_file(str(fpath))

        # 3. Unified Diffs
        if "---" in text and "+++" in text:
            results = self._brain.apply_patch(text, base_dir)
            for path, res in results.items():
                if path == "__all__": continue
                log.append(f"Patched: {path} ({res})")

        if log:
            summary = "\n".join(f"• {l}" for l in log)
            QMessageBox.information(self, "Agent Action Successful", f"OMNI has updated your project structure:\n\n{summary}")
            mw = self.window()
            if mw and hasattr(mw, "_sidebar"):
                mw._sidebar.load_directory(base_dir)
            
            # Hide the button after successful apply
            if button:
                button.hide()
        else:
            QMessageBox.warning(self, "No Actions Detected", "No valid orchestration tags were found in this message.")

    def _add_bubble(self, role: str, text: str) -> tuple[QTextBrowser, QVBoxLayout]:
        is_user = role == "user"
        wrap    = QFrame(self._chat_box)
        margin  = "margin: 4px 6px 4px 40px;" if is_user else "margin: 4px 40px 4px 6px;"
        border  = "" if is_user else f"border-left:3px solid {C['accent']};"
        wrap.setStyleSheet(
            f"background:{C['selection'] if is_user else C['bg_darker']};"
            f"border-radius:8px;{margin}{border}"
        )
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(10, 8, 10, 8)
        wl.setSpacing(2)

        role_lbl = QLabel("You" if is_user else "OMNI")
        role_lbl.setStyleSheet(
            f"color:{C['fg_dim']};font-size:10px;font-weight:700;"
            f"text-transform:uppercase;letter-spacing:0.5px;"
        )

        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setReadOnly(True)
        browser.setStyleSheet(
            f"background:transparent;border:none;color:{C['fg']};font-size:12px;"
        )
        browser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if text:
            browser.setHtml(
                f'<body style="background:transparent;">{_md_to_html(text)}</body>'
            )
        
        # Auto-adjust height based on content
        def _adj():
            h = int(browser.document().size().height() + 10)
            browser.setFixedHeight(h)
        
        browser.document().contentsChanged.connect(_adj)
        QTimer.singleShot(10, _adj)

        wl.addWidget(role_lbl)
        wl.addWidget(browser)

        # ── Orchestration Button (For User messages only here, Assistant handled in _on_result) ──
        if is_user and any(x in text for x in ["[CREATE_FILE", "[CREATE_FOLDER", "[DELETE", "--- a/"]):
            btn_box = QHBoxLayout()
            btn_apply = QPushButton("⚡ Apply Project Changes")
            btn_apply.setStyleSheet(
                f"QPushButton{{background:{C['green']}; color:#1d2026; font-weight:700; "
                f"border-radius:4px; padding:6px 12px; font-size:11px; margin-top:5px;}}"
            )
            btn_apply.clicked.connect(lambda _, t=text, b=btn_apply: self._apply_orchestration(t, b))
            btn_box.addWidget(btn_apply)
            btn_box.addStretch()
            wl.addLayout(btn_box)

        self._chat_layout.insertWidget(self._chat_layout.count() - 1, wrap)
        self._scroll.verticalScrollBar().setValue(
            self._scroll.verticalScrollBar().maximum()
        )
        return browser, wl

    def _badge_state(self, text: str, colour: str) -> None:
        self._badge.setText(text[:28])
        self._badge.setStyleSheet(
            f"background:{C['selection']};color:{colour};"
            f"border-radius:10px;padding:2px 10px;font-size:10px;"
        )

    def _clear(self) -> None:
        if self._history_dirty:
            self._save_to_history()
            
        self._history.clear()
        self._history_dirty = False
        import uuid
        self._current_session_id = str(uuid.uuid4())
        
        while self._chat_layout.count() > 1:
            item = self._chat_layout.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()
        self._badge_state("ready", C["fg_dim"])

    def _save_to_history(self) -> None:
        """Persist current session to disk. Overwrites the same session ID file."""
        if not self._history_dirty or not self._history:
            return
            
        import json
        hdir = Path(__file__).parent / "chat_history"
        hdir.mkdir(exist_ok=True)
        
        # Filter out system/meta messages
        content_msgs = [m for m in self._history if m["role"] != "system"]
        if not content_msgs:
            return

        # Use first user message as snippet
        snippet = "Untitled Chat"
        for m in content_msgs:
            if m["role"] == "user":
                val = m["content"].strip()
                if val:
                    snippet = val[:40].replace("\n", " ") + ("..." if len(val)>40 else "")
                    break
        
        fname = hdir / f"chat_{self._current_session_id}.json"
        try:
            with open(fname, "w", encoding="utf-8") as f:
                json.dump({
                    "id": self._current_session_id,
                    "snippet": snippet, 
                    "messages": self._history
                }, f)
            print(f"[OMNI-HISTORY] PERSISTED: {fname.name} ({len(self._history)} messages)")
        except Exception as e:
            print(f"[OMNI-HISTORY] SAVE ERROR: {e}")

    def _show_history(self) -> None:
        """Open a professional history manager with delete options."""
        hdir = Path(__file__).parent / "chat_history"
        if not hdir.exists() or not any(hdir.glob("chat_*.json")):
            QMessageBox.information(self, "History", "No chat history found.")
            return

        dialog = HistoryDialog(hdir, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if dialog.selected_path:
                self._load_history(dialog.selected_path)

    def _load_history(self, path: Path) -> None:
        """Restore a chat session from a JSON file."""
        import json
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                messages = data.get("messages", [])
                
                self._history.clear()
                while self._chat_layout.count() > 1:
                    item = self._chat_layout.takeAt(0)
                    if item and item.widget():
                        item.widget().deleteLater()
                
                self._history = messages
                print(f"[OMNI-HISTORY] RESTORED {len(messages)} messages from {path.name}")
                for msg in messages:
                    role = msg.get("role")
                    if role == "system": continue
                    content = msg.get("content", "").strip()
                    self._add_bubble(role, content or "(No response content saved)")
                
                self._current_session_id = data.get("id", path.stem.replace("chat_", ""))
                self._history_dirty = True 
                
                # Update badge to show WHICH chat is restored
                self._badge_state("restored", C["accent"])
                self._scroll.verticalScrollBar().setValue(0)
                QTimer.singleShot(100, lambda: self._scroll.verticalScrollBar().setValue(
                    self._scroll.verticalScrollBar().maximum()
                ))
        except Exception as e:
            QMessageBox.warning(self, "Error", f"Failed to load history: {e}")

    def inject(self, code: str, path: str) -> None:
        self._input.setPlainText(
            f"Regarding the code in `{path}`:\n```\n{code}\n```\n\n"
        )
        self._input.setFocus()

class HistoryDialog(QDialog):
    def __init__(self, history_dir: Path, parent=None):
        super().__init__(parent)
        self.history_dir = history_dir
        self.selected_path = None
        self._setup_ui()

    def _setup_ui(self):
        self.setWindowTitle("Chat History Manager")
        self.setFixedSize(450, 500)
        self.setStyleSheet(f"""
            QDialog {{ background: {C['bg_dark']}; border: 1px solid {C['border']}; }}
            QLabel {{ color: {C['fg']}; font-size: 13px; font-weight: bold; }}
            QListWidget {{ 
                background: {C['bg_darker']}; border: none; outline: none; 
                border-radius: 4px; padding: 5px;
            }}
            QPushButton {{ 
                background: {C['selection']}; color: {C['fg']}; border-radius: 4px; 
                padding: 4px 12px; font-size: 11px; border: 1px solid {C['border']}; 
            }}
            QPushButton:hover {{ background: {C['accent']}; color: white; }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

        title = QLabel("Previous Conversations")
        layout.addWidget(title)

        self.list = QListWidget()
        layout.addWidget(self.list)

        self._refresh_list()

        btn_close = QPushButton("Cancel")
        btn_close.clicked.connect(self.reject)
        layout.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)

    def _refresh_list(self):
        self.list.clear()
        files = sorted(self.history_dir.glob("chat_*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
        
        import json
        for f in files[:50]:
            try:
                with open(f, "r", encoding="utf-8") as j:
                    data = json.load(j)
                    container = QWidget()
                    item_l = QHBoxLayout(container)
                    item_l.setContentsMargins(8, 4, 8, 4)
                    
                    snippet = QLabel(data.get("snippet", "Untitled Chat"))
                    snippet.setStyleSheet("font-weight: normal; color: #abb2bf;")
                    
                    btn_restore = QPushButton("Restore")
                    btn_restore.setFixedSize(70, 24)
                    btn_restore.clicked.connect(lambda _, p=f: self._confirm_restore(p))
                    
                    btn_del = QPushButton("Delete")
                    btn_del.setFixedSize(60, 24)
                    btn_del.setStyleSheet(f"QPushButton{{background:#3e2a2a; color:#f44747;}} QPushButton:hover{{background:#e06c75; color:white;}}")
                    btn_del.clicked.connect(lambda _, p=f: self._confirm_delete(p))
                    
                    item_l.addWidget(snippet, 1)
                    item_l.addWidget(btn_restore)
                    item_l.addWidget(btn_del)
                    
                    item = QListWidgetItem(self.list)
                    item.setSizeHint(container.sizeHint())
                    self.list.addItem(item)
                    self.list.setItemWidget(item, container)
            except Exception:
                continue

    def _confirm_restore(self, path: Path):
        self.selected_path = path
        self.accept()

    def _confirm_delete(self, path: Path):
        repl = QMessageBox.question(self, "Delete History", f"Delete this conversation permanently?\n{path.name}",
                                   QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if repl == QMessageBox.StandardButton.Yes:
            try:
                # If we're deleting the CURRENT active chat, clear the UI too
                if hasattr(self.parent(), "_current_session_id"):
                    if self.parent()._current_session_id in path.name:
                        self.parent()._clear()
                
                path.unlink()
                self._refresh_list()
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Could not delete: {e}")



class _ChatInput(QTextEdit):
    submit_requested = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAcceptRichText(False)
        self.textChanged.connect(self._on_text_changed)
        
        # Completion popup
        self._popup = QListWidget(self.window())
        self._popup.setWindowFlags(Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self._popup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._popup.setStyleSheet(
            f"background:{C['bg_darker']};color:{C['fg']};border:1px solid {C['border']};"
            f"border-radius:4px;outline:none;"
        )
        self._popup.hide()
        self._popup.itemDoubleClicked.connect(self._on_popup_confirm)
        self._files: list[str] = []

    def set_files(self, files: list[str]) -> None:
        self._files = files

    def _on_text_changed(self) -> None:
        self._update_height()
        self._update_popup()

    def _update_height(self) -> None:
        doc_height = self.document().size().height()
        new_height = int(max(56, min(250, doc_height + 20)))
        if self.height() != new_height:
            self.setFixedHeight(new_height)

    def _update_popup(self) -> None:
        cursor = self.textCursor()
        pos    = cursor.position()
        text   = self.toPlainText()
        
        # Find prefix before cursor (like @foo)
        start = text.rfind("@", 0, pos)
        if start != -1 and " " not in text[start:pos]:
            query = text[start+1:pos].lower()
            matches = [f for f in self._files if query in f.lower()][:15]
            
            if matches:
                self._popup.clear()
                for m in matches:
                    item = QListWidgetItem(Path(m).name)
                    item.setData(Qt.ItemDataRole.UserRole, m)
                    item.setToolTip(m)
                    self._popup.addItem(item)
                
                self._popup.setCurrentRow(0)
                
                # Position popup above cursor
                rect = self.cursorRect()
                gp   = self.mapToGlobal(rect.topLeft())
                self._popup.setGeometry(gp.x(), gp.y() - 175, 280, 170)
                self._popup.show()
                self._popup.raise_()
                return
        
        self._popup.hide()

    def _on_popup_confirm(self) -> None:
        item = self._popup.currentItem()
        if not item: return
        path = item.data(Qt.ItemDataRole.UserRole)
        
        cursor = self.textCursor()
        pos    = cursor.position()
        text   = self.toPlainText()
        start  = text.rfind("@", 0, pos)
        
        cursor.setPosition(start)
        cursor.setPosition(pos, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(f"@{path} ")
        self._popup.hide()

    def keyPressEvent(self, e: QKeyEvent) -> None:  # type: ignore[override]
        if self._popup.isVisible():
            if e.key() == Qt.Key.Key_Escape:
                self._popup.hide()
                return
            if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
                self._on_popup_confirm()
                return
            if e.key() == Qt.Key.Key_Up:
                self._popup.setCurrentRow(max(0, self._popup.currentRow() - 1))
                return
            if e.key() == Qt.Key.Key_Down:
                self._popup.setCurrentRow(min(self._popup.count() - 1, self._popup.currentRow() + 1))
                return

        if (
            e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and e.modifiers() == Qt.KeyboardModifier.ControlModifier
        ):
            self.submit_requested.emit()
            return
        super().keyPressEvent(e)

    def hideEvent(self, e) -> None:
        self._popup.hide()
        super().hideEvent(e)


# ════════════════════════════════════════════════════════════════════════════
# ProjectSidebar
# ════════════════════════════════════════════════════════════════════════════

class ProjectIconProvider(QFileIconProvider):
    """Generates high-quality, colorful icons for file types in the sidebar."""
    def __init__(self):
        super().__init__()
        self._cache = {}
        
    def icon(self, info: 'QFileInfo') -> QIcon:
        if info.isDir():
            return self._gen_icon("📂", "#528bff")
            
        name = info.fileName().lower()
        ext  = info.suffix().lower()
        
        # Specific Filename Matches
        if name == ".gitignore" or name.startswith(".git"):
            return self._gen_icon("GIT", "#f05032")
        if name == ".env":
            return self._gen_icon("⚙", "#f1e05a")
            
        color_map = {
            "py":   ("#3572A5", "🐍"),
            "js":   ("#f1e05a", "JS"),
            "ts":   ("#3178c6", "TS"),
            "html": ("#e34c26", "<>"),
            "css":  ("#563d7c", "#"),
            "json": ("#f1e05a", "{}"),
            "md":   ("#083fa1", "M↓"),
            "txt":  ("#ffffff", "📄"),
            "yml":  ("#cb171e", "Y"),
            "yaml": ("#cb171e", "Y"),
            "sql":  ("#e38c00", "DB"),
            "ini":  ("#ffffff", "⚙"),
            "toml": ("#9c6144", "T"),
        }
        
        if ext in color_map:
            color, txt = color_map[ext]
            return self._gen_icon(txt, color)
            
        return super().icon(info)

    def _gen_icon(self, text: str, color_hex: str) -> QIcon:
        if (text, color_hex) in self._cache:
            return self._cache[(text, color_hex)]
            
        pix = QPixmap(32, 32)
        pix.fill(Qt.GlobalColor.transparent)
        
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        color = QColor(color_hex)
        color.setAlpha(40 if len(text) > 1 else 20)
        painter.setBrush(color)
        painter.drawRoundedRect(2, 2, 28, 28, 6, 6)
        
        painter.setPen(QColor(color_hex))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(2, 2, 28, 28, 6, 6)
        
        font = QFont("Segoe UI", 10, QFont.Weight.Bold) if len(text) > 1 else QFont("Segoe UI Symbol", 14)
        painter.setFont(font)
        painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, text)
        painter.end()
        
        icon = QIcon(pix)
        self._cache[(text, color_hex)] = icon
        return icon

class ProjectSidebar(QWidget):
    file_opened = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebarPanel")
        self.setMinimumWidth(180)
        self.setMaximumWidth(450)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        title = QLabel("EXPLORER")
        title.setObjectName("sidebarTitle")
        layout.addWidget(title)

        self._model = QFileSystemModel()
        self._provider = ProjectIconProvider()
        self._model.setIconProvider(self._provider)
        self._model.setReadOnly(False)
        self._model.setNameFilterDisables(False)
        self._model.setNameFilters(["*", "!__pycache__", "!.git", "!.venv", "!venv", "!node_modules", "!.pytest_cache"])
        
        self._view  = QTreeView()
        self._view.setModel(self._model)
        self._view.setColumnHidden(1, True)
        self._view.setColumnHidden(2, True)
        self._view.setColumnHidden(3, True)
        self._view.setHeaderHidden(True)
        self._view.setAnimated(True)
        self._view.setIndentation(15)
        self._view.setSortingEnabled(True)
        self._view.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        
        self._view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._view.activated.connect(self._on_activate)
        self._view.clicked.connect(self._on_click)
        
        # Enable keyboard delete
        self._view.installEventFilter(self)
        
        # Enable Context Menu
        self._view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._view.customContextMenuRequested.connect(self._on_context_menu)
        
        layout.addWidget(self._view, 1)

    def _on_context_menu(self, point) -> None:
        index = self._view.indexAt(point)
        menu = QMenu(self)
        menu.setStyleSheet(f"QMenu{{background:{C['bg_dark']}; color:{C['fg']}; border:1px solid {C['border']};}} QMenu::item:selected{{background:{C['selection']};}}")
        
        act_new_file = QAction("New File", self)
        act_new_folder = QAction("New Folder", self)
        act_delete = QAction("Delete", self)
        
        act_new_file.triggered.connect(lambda: self._create_item("file", index))
        act_new_folder.triggered.connect(lambda: self._create_item("folder", index))
        act_delete.triggered.connect(self._delete_selected)
        
        menu.addAction(act_new_file)
        menu.addAction(act_new_folder)
        if index.isValid():
            menu.addSeparator()
            menu.addAction(act_delete)
            
        menu.exec(self._view.viewport().mapToGlobal(point))

    def _create_item(self, kind: str, index) -> None:
        # Determine parent directory
        if not index.isValid():
            parent_dir = self._model.rootPath()
        else:
            path = self._model.filePath(index)
            parent_dir = path if self._model.isDir(index) else str(Path(path).parent)
            
        title = "New File" if kind == "file" else "New Folder"
        label = "File Name:" if kind == "file" else "Folder Name:"
        
        name, ok = QInputDialog.getText(self, title, label)
        if ok and name:
            target = Path(parent_dir) / name
            try:
                if kind == "file":
                    target.touch()
                    # Open the new file
                    self.file_opened.emit(str(target))
                else:
                    target.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Failed to create {kind}: {e}")

    def eventFilter(self, source, event) -> bool:
        if event.type() == QEvent.Type.KeyPress and source is self._view:
            if event.key() == Qt.Key.Key_Delete:
                self._delete_selected()
                return True
        return super().eventFilter(source, event)

    def _delete_selected(self) -> None:
        index = self._view.currentIndex()
        if not index.isValid():
            return
            
        path = self._model.filePath(index)
        name = Path(path).name
        
        reply = QMessageBox.question(
            self, "Delete Confirmation",
            f"Are you sure you want to delete '{name}'?\nThis action cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if reply == QMessageBox.StandardButton.Yes:
            try:
                import shutil
                p = Path(path)
                if p.is_dir():
                    shutil.rmtree(p)
                else:
                    p.unlink()
                # Status message would be nice, but we need reference to mw
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Could not delete: {e}")

    def load_directory(self, path: str) -> None:
        idx = self._model.setRootPath(path)
        self._view.setRootIndex(idx)
        
    def _on_click(self, index) -> None:
        """Expand folder on single click."""
        if self._model.isDir(index):
            self._view.setExpanded(index, not self._view.isExpanded(index))

    def _on_activate(self, index) -> None:
        path = self._model.filePath(index)
        if Path(path).is_file():
            self.file_opened.emit(path)


# ════════════════════════════════════════════════════════════════════════════
# Main Window
# ════════════════════════════════════════════════════════════════════════════

class OmniIDEWindow(QMainWindow):

    def __init__(self) -> None:
        super().__init__()
        self._brain = BrainEngine()

        self.setWindowTitle(f"{APP_NAME}  v{APP_VERSION}")
        self.resize(1440, 900)
        self.setMinimumSize(900, 600)

        # Set Window Icon
        if Path(APP_ICON).exists():
            self.setWindowIcon(QIcon(APP_ICON))

        self._build_layout()
        self._build_menubar()
        self._build_toolbar()
        self._build_statusbar()
        self._build_terminal_dock()
        self._load_stylesheet()
        self._wire()
        self._restore_session()

    def closeEvent(self, event) -> None:
        self._ai_panel._save_to_history()
        self._save_session()
        super().closeEvent(event)

    # ── Session persistence ────────────────────────────────────────────

    def _save_session(self) -> None:
        settings = QSettings(APP_ORG, APP_NAME)
        # Store last folder
        root = self._brain.context._root
        if root:
            settings.setValue("last_folder", root)
        
        # Store open files
        files = []
        for i in range(self._tabs.count()):
            editor = self._tabs.widget(i)
            if hasattr(editor, "file_path") and editor.file_path:
                if Path(editor.file_path).exists():
                    files.append(editor.file_path)
        settings.setValue("open_files", files)
        settings.setValue("active_tab", self._tabs.currentIndex())

    def _restore_session(self) -> None:
        settings = QSettings(APP_ORG, APP_NAME)
        
        # Restore folder
        folder = settings.value("last_folder")
        if folder and Path(folder).is_dir():
            self._sidebar.load_directory(str(folder))
            self._brain.context.set_root(str(folder))
            # Wait for scan to populate, then sync @mentions
            QTimer.singleShot(1500, self._ai_panel.update_file_list)
            QTimer.singleShot(1000, self._ai_panel.update_file_list)
        
        # Restore files
        files = settings.value("open_files")
        active_tab = settings.value("active_tab", 0)
        
        if files:
            # If we have files to restore, close the "welcome" tab first
            if self._tabs.count() > 0:
                self._tabs.clear()
            
            for path in files:
                if Path(path).exists():
                    self._open_file(str(path))
            
            # Set active tab
            try:
                idx = int(active_tab)
                if 0 <= idx < self._tabs.count():
                    self._tabs.setCurrentIndex(idx)
            except (ValueError, TypeError):
                pass

    # ── Build layout ───────────────────────────────────────────────────

    def _build_layout(self) -> None:
        self._sidebar   = ProjectSidebar(self)
        self._tabs      = EditorTabWidget(brain=self._brain, parent=self)
        self._ai_panel  = AIChatPanel(brain=self._brain, parent=self)

        self._splitter  = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.addWidget(self._sidebar)
        self._splitter.addWidget(self._tabs)
        self._splitter.addWidget(self._ai_panel)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setStretchFactor(2, 0)
        self._splitter.setSizes([220, 820, 320])
        self._splitter.setHandleWidth(1)

        self.setCentralWidget(self._splitter)

        # Welcome tab
        welcome = self._tabs.new_file("welcome.md")
        welcome.setText(
            "# OMNI-IDE v2\n\n"
            "**Open a folder** with `Ctrl+Shift+O` to begin.\n\n"
            "## Quick Start\n"
            "- `Ctrl+I` — AI inline ghost-text suggestion\n"
            "- `Tab`    — Accept suggestion\n"
            "- `Ctrl+L` — Explain / discuss selection with AI\n"
            "- `Ctrl+B` — Build & run current file\n"
            "- `F5`     — Run current file\n\n"
            "## Model Rotation\n"
            "All 53 models (3 Tier-1 + 50 Tier-2) rotate automatically.\n"
            "429 Rate Limit → model cooled for 60 s → next model tried.\n"
        )

    def _build_terminal_dock(self) -> None:
        self._terminal = TerminalWidget(brain=self._brain, parent=self)
        self._terminal.status_message.connect(self.statusBar().showMessage)

        self._term_dock = QDockWidget("Terminal", self)
        self._term_dock.setWidget(self._terminal)
        self._term_dock.setAllowedAreas(
            Qt.DockWidgetArea.BottomDockWidgetArea
            | Qt.DockWidgetArea.TopDockWidgetArea
        )
        self._term_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
        )
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self._term_dock)

    # ── Menu bar ────────────────────────────────────────────────────────

    def _build_menubar(self) -> None:
        mb = self.menuBar()

        # File
        fm = mb.addMenu("&File")
        for label, shortcut, slot in [
            ("New File",         "Ctrl+N",       self._new_file),
            ("Open File…",       "Ctrl+O",       self._open_file_dlg),
            ("Open Folder…",     "Ctrl+Shift+O", self._open_folder_dlg),
            ("---",              "",              None),
            ("Save",             "Ctrl+S",       self._save),
            ("Save As…",         "Ctrl+Shift+S", self._save_as),
            ("---",              "",              None),
            ("Quit",             "Ctrl+Q",       self.close),
        ]:
            if label == "---":
                fm.addSeparator()
            else:
                a = QAction(label, self)
                if shortcut:
                    a.setShortcut(QKeySequence(shortcut))
                if slot:
                    a.triggered.connect(slot)
                fm.addAction(a)

        # Edit
        em = mb.addMenu("&Edit")
        for label, shortcut, slot in [
            ("Undo",             "Ctrl+Z",  lambda: self._cur_editor() and self._cur_editor().undo()),
            ("Redo",             "Ctrl+Y",  lambda: self._cur_editor() and self._cur_editor().redo()),
            ("---",              "",        None),
            ("Find…",            "Ctrl+F",  self._find),
        ]:
            if label == "---":
                em.addSeparator()
            else:
                a = QAction(label, self)
                if shortcut:
                    a.setShortcut(QKeySequence(shortcut))
                if slot:
                    a.triggered.connect(slot)
                em.addAction(a)

        # View
        vm = mb.addMenu("&View")
        for label, shortcut, slot in [
            ("Toggle Sidebar",       "Ctrl+Shift+E", self._toggle_sidebar),
            ("Toggle AI Panel",      "Ctrl+Shift+A", self._toggle_ai),
            ("Toggle Terminal",      "Ctrl+`",        self._toggle_term),
            ("---",                  "",              None),
            ("Zoom In",              "Ctrl+=",        self._zoom_in),
            ("Zoom Out",             "Ctrl+-",        self._zoom_out),
        ]:
            if label == "---":
                vm.addSeparator()
            else:
                a = QAction(label, self)
                if shortcut:
                    a.setShortcut(QKeySequence(shortcut))
                if slot:
                    a.triggered.connect(slot)
                vm.addAction(a)

        # AI
        am = mb.addMenu("&AI")
        for label, shortcut, slot in [
            ("Explain Selection",    "Ctrl+L",       self._explain_sel),
            ("Inline Suggestion",    "Ctrl+I",       self._inline_suggestion),
            ("Refactor Selection",   "Ctrl+Shift+R", self._refactor_sel),
            ("Generate Tests",       "Ctrl+Shift+T", self._gen_tests),
            ("---",                  "",             None),
            ("Analyse Last Error",   "",             self._analyse_error),
            ("Model Cooldown Status","",             self._show_cooldown),
        ]:
            if label == "---":
                am.addSeparator()
            else:
                a = QAction(label, self)
                if shortcut:
                    a.setShortcut(QKeySequence(shortcut))
                if slot:
                    a.triggered.connect(slot)
                am.addAction(a)

        # Run
        rm = mb.addMenu("&Run")
        for label, shortcut, slot in [
            ("Build & Run",  "Ctrl+B", self._build_run),
            ("Run File",     "F5",     self._run_file),
        ]:
            a = QAction(label, self)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            a.triggered.connect(slot)
            rm.addAction(a)

    # ── Toolbar ─────────────────────────────────────────────────────────

    def _build_toolbar(self) -> None:
        tb = QToolBar("Main", self)
        tb.setMovable(False)
        tb.setIconSize(QSize(16, 16))
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        for label, shortcut, slot in [
            ("New",       "Ctrl+N",        self._new_file),
            ("Open",      "Ctrl+O",        self._open_file_dlg),
            ("Save",      "Ctrl+S",        self._save),
            ("|",         "",              None),
            ("▶ Run",     "F5",            self._run_file),
            ("⚙ Build",   "Ctrl+B",        self._build_run),
            ("|",         "",              None),
            ("✦ Inline",  "Ctrl+I",        self._inline_suggestion),
            ("💬 Ask AI", "Ctrl+L",        self._explain_sel),
        ]:
            if label == "|":
                tb.addSeparator()
            else:
                a = QAction(label, self)
                if shortcut:
                    a.setShortcut(QKeySequence(shortcut))
                if slot:
                    a.triggered.connect(slot)
                tb.addAction(a)

    # ── Status bar ──────────────────────────────────────────────────────

    def _build_statusbar(self) -> None:
        sb = QStatusBar(self)
        self.setStatusBar(sb)
        self._lbl_file   = QLabel("No file")
        self._lbl_cursor = QLabel("Ln 1, Col 1")
        self._lbl_lang   = QLabel("Plain Text")
        self._lbl_model  = QLabel("—")
        for lbl in (self._lbl_file, self._lbl_cursor, self._lbl_lang, self._lbl_model):
            lbl.setStyleSheet(
                f"color:{C['fg_dim']};font-size:11px;padding:0 10px;"
                f"border-right:1px solid {C['selection']};"
            )
        sb.addWidget(self._lbl_file)
        sb.addPermanentWidget(self._lbl_lang)
        sb.addPermanentWidget(self._lbl_cursor)
        sb.addPermanentWidget(self._lbl_model)

    # ── Stylesheet ──────────────────────────────────────────────────────

    def _load_stylesheet(self) -> None:
        qss = Path(__file__).parent / "styles" / "theme.qss"
        if qss.exists():
            QApplication.instance().setStyleSheet(
                qss.read_text(encoding="utf-8")
            )

    # ── Wiring ─────────────────────────────────────────────────────────

    def _wire(self) -> None:
        self._tabs.active_file_changed.connect(self._on_active_changed)
        self._sidebar.file_opened.connect(self._open_file)
        # Connect explain_requested from editors
        self._tabs.currentChanged.connect(self._reconnect_editor_signals)

    def _reconnect_editor_signals(self, _idx: int) -> None:
        e = self._cur_editor()
        if e:
            try:
                e.explain_requested.disconnect()
            except TypeError:
                pass
            e.explain_requested.connect(self._on_explain_requested)
            try:
                e.cursorPositionChanged.disconnect(self._update_cursor)
            except TypeError:
                pass
            e.cursorPositionChanged.connect(self._update_cursor)

    # ── File operations ─────────────────────────────────────────────────

    def _new_file(self) -> None:
        self._tabs.new_file()

    def _open_file(self, path: str) -> None:
        editor = self._tabs.open_file(path)
        self._brain.context.upsert(
            path, editor.text(),
            LANG_MAP.get(Path(path).suffix.lower(), "text"),
        )
        self._reconnect_editor_signals(-1)

    def _open_file_dlg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open File", "", "All Files (*.*)")
        if path:
            self._open_file(path)

    def _open_folder_dlg(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Open Folder", "")
        if folder:
            self._sidebar.load_directory(folder)
            self._brain.context.set_root(folder)
            self._ai_panel.update_file_list()

    def _save(self) -> None:
        e = self._cur_editor()
        if not e:
            return
        if not e.file_path or "untitled" in e.file_path:
            self._save_as()
        else:
            e.save_file()
            self._status(f"Saved: {e.file_path}")

    def _save_as(self) -> None:
        e = self._cur_editor()
        if not e:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save As", e.file_path or "")
        if path:
            e.save_file(path)
            self._tabs.setTabText(self._tabs.currentIndex(), Path(path).name)

    # ── Run / Build ─────────────────────────────────────────────────────

    def _run_file(self) -> None:
        self._save()
        e = self._cur_editor()
        if e and e.file_path:
            self._term_dock.show()
            cmd = "python" if sys.platform == "win32" else "python3"
            self._terminal.run_command(f'{cmd} "{e.file_path}"')

    def _build_run(self) -> None:
        """Ctrl+B — save, then run; Python files auto-detected."""
        self._run_file()

    # ── View toggles ────────────────────────────────────────────────────

    def _toggle_sidebar(self) -> None:
        self._sidebar.setVisible(not self._sidebar.isVisible())

    def _toggle_ai(self) -> None:
        self._ai_panel.setVisible(not self._ai_panel.isVisible())

    def _toggle_term(self) -> None:
        self._term_dock.setVisible(not self._term_dock.isVisible())

    def _zoom_in(self) -> None:
        e = self._cur_editor()
        if e:
            e.zoomIn(1)

    def _zoom_out(self) -> None:
        e = self._cur_editor()
        if e:
            e.zoomOut(1)

    def _find(self) -> None:
        self._status("Find: type in the editor and use Ctrl+H for replace")

    # ── AI actions ──────────────────────────────────────────────────────

    def _inline_suggestion(self) -> None:
        e = self._cur_editor()
        if e:
            e._request_inline()

    def _explain_sel(self) -> None:
        e = self._cur_editor()
        if not e:
            return
        code = e.selectedText() or e.text()
        self._on_explain_requested(code, e.file_path)

    def _on_explain_requested(self, code: str, path: str) -> None:
        self._ai_panel.inject(code, path)
        self._ai_panel.show()

    def _refactor_sel(self) -> None:
        e = self._cur_editor()
        if not e:
            return
        code = e.selectedText() or e.text()
        sig  = self._brain.refactor_async(
            code=code,
            instruction="Apply best-practice refactoring",
            file_path=e.file_path,
        )
        buf: list[str] = []
        sig.token.connect(lambda t: buf.append(t))
        sig.finished.connect(lambda: self._apply_refactor("".join(buf), e))
        sig.error.connect(lambda err: self._status(f"Refactor error: {err[:80]}"))

    def _apply_refactor(self, text: str, editor: OmniEditor) -> None:
        if text.strip().startswith("---"):
            results = self._brain.apply_patch(
                text, self._brain.context._root or "."
            )
            ok = all(v == "ok" for v in results.values())
            self._status("Refactor applied ✓" if ok else "Refactor patch failed")
            if ok and editor.file_path:
                editor.load_file(editor.file_path)
        else:
            self._ai_panel.inject(text, editor.file_path)

    def _gen_tests(self) -> None:
        e = self._cur_editor()
        if not e:
            return
        code = e.selectedText() or e.text()
        sig  = self._brain.generate_tests_async(code, e.file_path)
        buf: list[str] = []
        sig.token.connect(lambda t: buf.append(t))
        sig.finished.connect(
            lambda: self._open_tests_tab("".join(buf), e.file_path)
            if buf else self._status("AI failed to generate tests")
        )

    def _open_tests_tab(self, code: str, original_path: str) -> None:
        name = f"test_{Path(original_path).stem}.py"
        e    = self._tabs.new_file(name)
        e.setText(code)

    def _analyse_error(self) -> None:
        self._terminal.traceback_detected.emit(
            "[Manual trigger — run code in terminal to capture real errors]"
        )

    def _show_cooldown(self) -> None:
        cooled = self._brain.cooldown.all_on_cooldown()
        if not cooled:
            msg = "All 53 models are available — no active cooldowns."
        else:
            rows = "\n".join(
                f"  {m:60s}  {s:.0f}s  (hit #{n})"
                for m, s, n in cooled
            )
            msg = f"Models on cooldown ({len(cooled)}):\n\n{rows}"
        QMessageBox.information(self, "Model Cooldown Status", msg)

    # ── Callbacks ───────────────────────────────────────────────────────

    @pyqtSlot(str)
    def _on_active_changed(self, path: str) -> None:
        self._lbl_file.setText(Path(path).name if path else "No file")
        lang = LANG_MAP.get(Path(path).suffix.lower(), "text")
        self._lbl_lang.setText(lang.capitalize())
        self._reconnect_editor_signals(-1)

    def _update_cursor(self, line: int, col: int) -> None:
        self._lbl_cursor.setText(f"Ln {line+1}, Col {col+1}")

    # ── Helpers ─────────────────────────────────────────────────────────

    def _cur_editor(self) -> "OmniEditor | None":
        return self._tabs.current_editor()

    def _status(self, msg: str, ms: int = 5000) -> None:
        self.statusBar().showMessage(msg, ms)


# ════════════════════════════════════════════════════════════════════════════
# Entry point
# ════════════════════════════════════════════════════════════════════════════

def run_app(splash=None) -> None:
    # ── Taskbar Fix for Windows ────────────────────────────────────────
    if sys.platform == "win32":
        import ctypes
        myappid = f"{APP_ORG}.{APP_NAME}.{APP_VERSION}"
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    
    # Global App Icon
    if Path(APP_ICON).exists():
        app.setWindowIcon(QIcon(APP_ICON))

    from core.constants import FONT_UI, FONT_SIZE_UI
    app.setFont(QFont(FONT_UI, FONT_SIZE_UI))

    window = OmniIDEWindow()
    window.show()
    
    if splash:
        QTimer.singleShot(500, splash.close)
        
    sys.exit(app.exec())


if __name__ == "__main__":
    run_app()
