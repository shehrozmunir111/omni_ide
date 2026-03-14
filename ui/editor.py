"""
ui/editor.py — OMNI-IDE v2
QScintilla-based code editor:
  • Lexer syntax highlighting: Python, JS, SQL, HTML, CSS, JSON, YAML, Bash, C++, Java
  • Auto-completion from document symbols
  • Code folding (boxed-tree style)
  • Edge markers at 80 and 120 chars (Atom One-Dark colours)
  • PEP 8-compliant Python auto-indent on Enter
  • Ghost Text overlay (transparent italic label at cursor)
    → Tab to accept | Escape to dismiss | Ctrl+I to request
  • Ctrl+L → explain selection in AI panel
  • Debounced content-changed signal → GlobalContext update
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Optional

from PyQt6.QtCore    import Qt, QTimer, pyqtSignal, QPoint
from PyQt6.QtGui     import QFont, QColor, QKeyEvent, QFontMetrics
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QTabWidget, QLabel, QApplication

try:
    from PyQt6.Qsci import (
        QsciScintilla,
        QsciLexerPython, QsciLexerJavaScript, QsciLexerSQL,
        QsciLexerHTML,   QsciLexerCSS,        QsciLexerJSON,
        QsciLexerYAML,   QsciLexerBash,       QsciLexerCPP,
        QsciLexerJava,   QsciLexerRuby,       QsciLexerXML,
    )
    try:
        from PyQt6.Qsci import QsciLexerMarkdown
        _HAS_MD_LEXER = True
    except ImportError:
        _HAS_MD_LEXER = False
    QSCI_OK = True
except ImportError:
    QSCI_OK = False
    class QsciScintilla(QWidget):  # type: ignore
        pass

sys.path.insert(0, str(Path(__file__).parent.parent))
from core.constants import (
    FONT_CODE, FONT_CODE_FALLBACK, FONT_SIZE_CODE,
    EDITOR_EDGE_SOFT, EDITOR_EDGE_HARD, EDITOR_TAB_WIDTH,
    LANG_MAP, PALETTE as C,
)


# ════════════════════════════════════════════════════════════════════════════
# Lexer factory
# ════════════════════════════════════════════════════════════════════════════

def _build_lexer(ext: str, font: QFont) -> Optional[object]:
    if not QSCI_OK:
        return None
    lang = LANG_MAP.get(ext.lower(), "")

    cls_map: dict[str, type] = {
        "python":     QsciLexerPython,
        "javascript": QsciLexerJavaScript,
        "sql":        QsciLexerSQL,
        "html":       QsciLexerHTML,
        "css":        QsciLexerCSS,
        "json":       QsciLexerJSON,
        "yaml":       QsciLexerYAML,
        "bash":       QsciLexerBash,
        "cpp":        QsciLexerCPP,
        "java":       QsciLexerJava,
        "ruby":       QsciLexerRuby,
        "xml":        QsciLexerXML,
    }
    if _HAS_MD_LEXER:
        cls_map["markdown"] = QsciLexerMarkdown  # type: ignore

    cls = cls_map.get(lang)
    if cls is None:
        return None

    lexer = cls()
    lexer.setFont(font)
    lexer.setDefaultFont(font)
    lexer.setDefaultPaper(QColor(C["bg"]))
    lexer.setDefaultColor(QColor(C["fg"]))
    
    # CRITICAL: Force every possible style index to use the background AND foreground 
    # to prevent white backgrounds or unreadable text in ANY language.
    for i in range(128):
        lexer.setPaper(QColor(C["bg"]), i)
        lexer.setColor(QColor(C["fg"]), i)

    def _c(idx: int, color: str) -> None:
        lexer.setColor(QColor(color), idx)
        lexer.setPaper(QColor(C["bg"]), idx)
        lexer.setFont(font, idx)

    if lang == "python":
        from PyQt6.Qsci import QsciLexerPython as LP
        _c(LP.Comment,             C["fg_dim"])
        _c(LP.CommentBlock,        C["fg_dim"])
        _c(LP.Keyword,             C["purple"])
        _c(LP.ClassName,           C["yellow"])
        _c(LP.FunctionMethodName,  C["accent"])
        _c(LP.SingleQuotedString,  C["green"])
        _c(LP.DoubleQuotedString,  C["green"])
        _c(LP.TripleSingleQuotedString, C["green"])
        _c(LP.TripleDoubleQuotedString, C["green"])
        _c(LP.Number,              C["orange"])
        _c(LP.Operator,            C["cyan"])
        _c(LP.Identifier,          C["fg"])
        _c(LP.Decorator,           C["red"])
        _c(LP.HighlightedIdentifier, C["yellow"])

    elif lang == "javascript":
        from PyQt6.Qsci import QsciLexerJavaScript as LJ
        _c(LJ.Comment,             C["fg_dim"])
        _c(LJ.CommentLine,         C["fg_dim"])
        _c(LJ.CommentDoc,          C["fg_dim"])
        _c(LJ.Keyword,             C["purple"])
        _c(LJ.SingleQuotedString,  C["green"])
        _c(LJ.DoubleQuotedString,  C["green"])
        _c(LJ.Number,              C["orange"])
        _c(LJ.Operator,            C["cyan"])
        _c(LJ.Identifier,          C["fg"])
        _c(LJ.RegEx,               C["red"])

    elif lang == "sql":
        from PyQt6.Qsci import QsciLexerSQL as LS
        _c(LS.Comment,             C["fg_dim"])
        _c(LS.CommentLine,         C["fg_dim"])
        _c(LS.Keyword,             C["purple"])
        _c(LS.Number,              C["orange"])
        _c(LS.SingleQuotedString,  C["green"])
        _c(LS.DoubleQuotedString,  C["green"])
        _c(LS.Operator,            C["cyan"])

    return lexer


# ════════════════════════════════════════════════════════════════════════════
# GhostTextOverlay
# ════════════════════════════════════════════════════════════════════════════

class GhostTextOverlay(QLabel):
    """
    Transparent italicised label that floats at the current cursor position
    to display AI-suggested ghost text.

    Tab → accept (insert)
    Escape / any printable key → dismiss
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._suggestion = ""
        font = QFont(FONT_CODE, FONT_SIZE_CODE)
        font.setItalic(True)
        self.setFont(font)
        self.setStyleSheet(
            f"color: {C['ghost_text']}; background: transparent; border: none;"
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    # ------------------------------------------------------------------

    @property
    def suggestion(self) -> str:
        return self._suggestion

    def set_suggestion(self, text: str) -> None:
        self._suggestion = text
        if text:
            first = text.split("\n")[0]
            self.setText(first)
            self.adjustSize()
            self.show()
            self.raise_()
        else:
            self.hide()

    def clear_suggestion(self) -> None:
        self._suggestion = ""
        self.hide()


# ════════════════════════════════════════════════════════════════════════════
# OmniEditor — single file pane
# ════════════════════════════════════════════════════════════════════════════

class OmniEditor(QsciScintilla):

    # Signals
    inline_requested  = pyqtSignal(str, str, str)   # prefix, suffix, language
    content_changed   = pyqtSignal(str, str)         # file_path, content  (debounced)
    explain_requested = pyqtSignal(str, str)          # selected_code, file_path
    status_message    = pyqtSignal(str)               # message for status bar

    def __init__(self, file_path: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.file_path   = file_path
        self._is_python  = Path(file_path).suffix.lower() in (".py", ".pyw")

        # Ghost text overlay
        self._ghost = GhostTextOverlay(self)

        # Debounce timer for content-changed
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(400)
        self._debounce.timeout.connect(self._emit_changed)

        self._setup_font()
        self._setup_appearance()
        self._setup_margins()
        self._setup_folding()
        self._setup_autoindent()
        self._setup_autocomplete()
        self._apply_lexer()
        self._wire()

    # ── Setup ──────────────────────────────────────────────────────────

    def _setup_font(self) -> None:
        font = QFont(FONT_CODE, FONT_SIZE_CODE)
        font.setFixedPitch(True)
        if not font.exactMatch():
            font.setFamily(FONT_CODE_FALLBACK)
        self._font = font
        self.setFont(font)

    def _setup_appearance(self) -> None:
        self.setPaper(QColor(C["bg"]))
        self.setColor(QColor(C["fg"]))
        self.setCaretForegroundColor(QColor(C["accent"]))
        self.setCaretLineVisible(True)
        self.setCaretLineBackgroundColor(QColor(C["caret_line"]))
        self.setSelectionBackgroundColor(QColor(C["selection"]))
        self.setSelectionForegroundColor(QColor(C["fg_bright"]))
        self.setMarginsBackgroundColor(QColor(C["bg_dark"]))
        self.setMarginsForegroundColor(QColor(C["fg_dim"]))
        
        # Space / Whitespace styling
        self.setWhitespaceBackgroundColor(QColor(C["bg"]))
        self.setWhitespaceForegroundColor(QColor(C["fg_dim"]))
        self.setPaper(QColor(C["bg"]))

        # Matched braces
        self.setBraceMatching(QsciScintilla.BraceMatch.SloppyBraceMatch)
        self.setMatchedBraceBackgroundColor(QColor(C["selection"]))
        self.setMatchedBraceForegroundColor(QColor(C["cyan"]))
        self.setUnmatchedBraceBackgroundColor(QColor(C["red"] + "44"))
        self.setUnmatchedBraceForegroundColor(QColor(C["red"]))

        # Edge columns — multi-line edge
        self.setEdgeMode(QsciScintilla.EdgeMode.EdgeMultipleLines)
        try:
            self.SendScintilla(
                QsciScintilla.SCI_MULTIEDGEADDLINE,
                EDITOR_EDGE_SOFT,
                int(QColor(C["selection"]).rgb()),
            )
            self.SendScintilla(
                QsciScintilla.SCI_MULTIEDGEADDLINE,
                EDITOR_EDGE_HARD,
                int(QColor(C["red"] + "55").rgb()),
            )
        except Exception:
            self.setEdgeColumn(EDITOR_EDGE_SOFT)
            self.setEdgeColor(QColor(C["selection"]))

        # Tab / indent
        self.setTabWidth(EDITOR_TAB_WIDTH)
        self.setIndentationsUseTabs(False)
        self.setBackspaceUnindents(True)
        self.setTabIndents(True)
        self.setIndentationGuides(True)
        self.setIndentationGuidesBackgroundColor(QColor(C["selection"]))
        self.setIndentationGuidesForegroundColor(QColor(C["selection"]))

        self.setEolMode(QsciScintilla.EolMode.EolUnix)
        self.setEolVisibility(False)
        self.setWhitespaceVisibility(QsciScintilla.WhitespaceVisibility.WsInvisible)

    def _setup_margins(self) -> None:
        # Margin 0 — line numbers
        self.setMarginType(0, QsciScintilla.MarginType.NumberMargin)
        self.setMarginWidth(0, "00000")
        # Margin 1 — symbols (breakpoints, error markers)
        self.setMarginType(1, QsciScintilla.MarginType.SymbolMargin)
        self.setMarginWidth(1, 18)
        self.setMarginSensitivity(1, True)
        # Margin 2 — fold
        self.setMarginType(2, QsciScintilla.MarginType.SymbolMarginDefaultForegroundColor)
        self.setMarginWidth(2, 14)

    def _setup_folding(self) -> None:
        self.setFolding(QsciScintilla.FoldStyle.BoxedTreeFoldStyle)
        self.setFoldMarginColors(QColor(C["bg_dark"]), QColor(C["bg_dark"]))

    def _setup_autoindent(self) -> None:
        self.setAutoIndent(True)

    def _setup_autocomplete(self) -> None:
        self.setAutoCompletionSource(QsciScintilla.AutoCompletionSource.AcsAll)
        self.setAutoCompletionThreshold(2)
        self.setAutoCompletionCaseSensitivity(True)
        self.setAutoCompletionReplaceWord(True)

    def _apply_lexer(self) -> None:
        ext   = Path(self.file_path).suffix if self.file_path else ""
        lexer = _build_lexer(ext, self._font)
        if lexer:
            self.setLexer(lexer)

    def _wire(self) -> None:
        self.textChanged.connect(self._debounce.start)
        self.cursorPositionChanged.connect(self._reposition_ghost)

    # ── Ghost text ──────────────────────────────────────────────────────

    def show_ghost(self, text: str) -> None:
        """Called by EditorTabWidget after inline AI suggestion arrives."""
        if not text.strip():
            return
        self._ghost.set_suggestion(text)
        self._reposition_ghost()

    def _reposition_ghost(self) -> None:
        if not self._ghost.suggestion:
            return
        line, col = self.getCursorPosition()
        pos = self.positionFromLineIndex(line, col)
        x = int(self.SendScintilla(QsciScintilla.SCI_POINTXFROMPOSITION, 0, pos))
        y = int(self.SendScintilla(QsciScintilla.SCI_POINTYFROMPOSITION, 0, pos))
        self._ghost.move(x, y)

    def _accept_ghost(self) -> None:
        text = self._ghost.suggestion
        self._ghost.clear_suggestion()
        if not text:
            return
        line, col = self.getCursorPosition()
        self.insertAt(text, line, col)
        lines = text.split("\n")
        if len(lines) == 1:
            self.setCursorPosition(line, col + len(lines[0]))
        else:
            self.setCursorPosition(line + len(lines) - 1, len(lines[-1]))
        self.status_message.emit("Ghost text accepted")

    # ── Key handling ────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        key = event.key()
        mod = event.modifiers()
        ctrl = Qt.KeyboardModifier.ControlModifier

        # Ctrl+I — request inline suggestion
        if key == Qt.Key.Key_I and mod == ctrl:
            self._request_inline()
            return

        # Ctrl+L — explain selection → AI panel
        if key == Qt.Key.Key_L and mod == ctrl:
            sel = self.selectedText() or self.text()
            self.explain_requested.emit(sel, self.file_path)
            return

        # Tab — accept ghost OR normal tab
        if key == Qt.Key.Key_Tab and mod == Qt.KeyboardModifier.NoModifier:
            if self._ghost.suggestion:
                self._accept_ghost()
                return

        # Escape — dismiss ghost
        if key == Qt.Key.Key_Escape:
            if self._ghost.suggestion:
                self._ghost.clear_suggestion()
                return

        # Any printable key → dismiss ghost
        if self._ghost.suggestion and event.text() and not event.text().isspace():
            self._ghost.clear_suggestion()

        # Python smart indent on Enter
        if self._is_python and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._python_enter(event)
            return

        super().keyPressEvent(event)

    def _python_enter(self, event: QKeyEvent) -> None:
        """PEP 8 auto-indent: increase after ':', decrease after return/pass/…"""
        line, _ = self.getCursorPosition()
        raw     = self.text(line)
        stripped = raw.rstrip()
        indent   = len(raw) - len(raw.lstrip())

        super().keyPressEvent(event)

        if stripped.endswith(":"):
            new_indent = indent + EDITOR_TAB_WIDTH
        elif re.match(r"^\s*(return|pass|raise|break|continue|yield)\b", raw):
            new_indent = max(0, indent - EDITOR_TAB_WIDTH)
        else:
            new_indent = indent

        self.insert(" " * new_indent)
        new_line, _ = self.getCursorPosition()
        self.setCursorPosition(new_line, new_indent)

    # ── Inline suggestion ───────────────────────────────────────────────

    def _request_inline(self) -> None:
        pos  = self.SendScintilla(QsciScintilla.SCI_GETCURRENTPOS)
        full = self.text()
        lang = LANG_MAP.get(Path(self.file_path).suffix.lower(), "text")
        self.inline_requested.emit(full[:pos], full[pos:], lang)
        self.status_message.emit("Requesting inline suggestion…")

    # ── Content changed ──────────────────────────────────────────────────

    def _emit_changed(self) -> None:
        self.content_changed.emit(self.file_path, self.text())

    # ── File IO ─────────────────────────────────────────────────────────

    def load_file(self, path: str) -> bool:
        try:
            content = Path(path).read_text(encoding="utf-8", errors="replace")
            self.file_path  = path
            self._is_python = Path(path).suffix.lower() in (".py", ".pyw")
            self._apply_lexer()
            self.setText(content)
            self.setModified(False)
            return True
        except OSError:
            return False

    def save_file(self, path: Optional[str] = None) -> bool:
        target = path or self.file_path
        if not target:
            return False
        try:
            Path(target).write_text(self.text(), encoding="utf-8")
            self.file_path = target
            self.setModified(False)
            return True
        except OSError:
            return False

    # ── Markers ─────────────────────────────────────────────────────────

    def mark_error_line(self, line: int) -> None:
        """Highlight a line (0-based) with the error marker."""
        self.markerAdd(line, 1)

    def clear_markers(self) -> None:
        self.markerDeleteAll(-1)


# ════════════════════════════════════════════════════════════════════════════
# EditorTabWidget
# ════════════════════════════════════════════════════════════════════════════

class EditorTabWidget(QTabWidget):

    active_file_changed = pyqtSignal(str)   # path

    def __init__(self, brain, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._brain = brain
        self.setTabsClosable(True)
        self.setMovable(True)
        self.setDocumentMode(True)
        self.tabCloseRequested.connect(self._close_tab)
        self.currentChanged.connect(self._on_current_changed)
        self._path_index: dict[str, int] = {}

    # ------------------------------------------------------------------

    def open_file(self, path: str) -> OmniEditor:
        if path in self._path_index:
            self.setCurrentIndex(self._path_index[path])
            return self.currentWidget()  # type: ignore

        editor = self._make_editor(path)
        editor.load_file(path)
        name = Path(path).name
        idx  = self.addTab(editor, name)
        self._path_index[path] = idx
        self.setCurrentIndex(idx)
        return editor

    def new_file(self, name: str = "untitled.py") -> OmniEditor:
        editor = self._make_editor(name)
        idx    = self.addTab(editor, name)
        self.setCurrentIndex(idx)
        return editor

    def current_editor(self) -> Optional[OmniEditor]:
        w = self.currentWidget()
        return w if isinstance(w, OmniEditor) else None

    # ------------------------------------------------------------------

    def _make_editor(self, path: str) -> OmniEditor:
        editor = OmniEditor(file_path=path, parent=self)
        editor.inline_requested.connect(self._on_inline_request)
        editor.content_changed.connect(self._on_content_changed)
        # explain_requested connected externally by main.py
        return editor

    def _on_inline_request(self, prefix: str, suffix: str, lang: str) -> None:
        editor = self.sender()
        if not isinstance(editor, OmniEditor):
            return
        signals = self._brain.inline_suggest_async(prefix, suffix, lang)
        signals.result.connect(lambda t, e=editor: e.show_ghost(t))
        signals.error.connect(lambda err: print(f"[Inline] {err[:200]}"))

    def _on_content_changed(self, path: str, content: str) -> None:
        lang = LANG_MAP.get(Path(path).suffix.lower(), "text")
        self._brain.context.upsert(path, content, lang)

    def _close_tab(self, index: int) -> None:
        w = self.widget(index)
        if isinstance(w, OmniEditor):
            self._path_index.pop(w.file_path, None)
        self.removeTab(index)
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        self._path_index = {}
        for i in range(self.count()):
            w = self.widget(i)
            if isinstance(w, OmniEditor) and w.file_path:
                self._path_index[w.file_path] = i

    def _on_current_changed(self, idx: int) -> None:
        w = self.widget(idx)
        if isinstance(w, OmniEditor):
            self._brain.context.set_active(w.file_path)
            self.active_file_changed.emit(w.file_path)
