"""Paper, ink and one accent: the theme of the native widgets.

Used by the confirmation dialogs, the tray menu and the fallback pages (the
main interface is the web page in ui_web, which has the same colors). The
accent is chosen on the «Оформление» page.
"""
from __future__ import annotations

from assistant.ui_web.theme import ACCENT, ACCENTS, contrast, luminance, valid_color

BACKGROUND = "#ffffff"
FONT = "Segoe UI"


def mix(color: str, other: str, amount: float) -> str:
    """``color`` blended toward ``other`` (amount 0..1), as #rrggbb."""
    a = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(other[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in zip(a, b, strict=True))


def valid_accent(color: str) -> str:
    return valid_color(color, ACCENT)


def on_color(color: str) -> str:
    """Black or white, whichever reads better on ``color``."""
    return "#000000" if contrast(color, "#000000") >= contrast(color, "#ffffff") else "#ffffff"


def build_style(accent: str = ACCENT, paper: str = BACKGROUND, ink: str = "#000000") -> str:
    accent = valid_accent(accent)
    line, soft, edge = mix(paper, ink, 0.11), mix(paper, ink, 0.05), mix(paper, ink, 0.27)
    muted, faint = mix(ink, paper, 0.38), mix(ink, paper, 0.58)
    bad = "#c4001d" if luminance(paper) > 0.3 else "#ff8a94"
    return f"""
QWidget {{ background: {paper}; color: {ink}; font-family: '{FONT}'; font-size: 10pt; }}
#Sidebar {{ background: {paper}; border: none; border-right: 1px solid {line}; outline: none; padding-top: 8px; }}
#Sidebar::item {{ padding: 10px 16px; margin: 1px 8px; }}
#Sidebar::item:selected {{ background: {ink}; color: {paper}; }}
#Sidebar::item:hover:!selected {{ background: {soft}; }}
QLabel#PageTitle {{ font-size: 15pt; font-weight: 600; padding: 4px 0 8px 0; }}
QLabel#Hero {{ font-size: 20pt; font-weight: 600; background: transparent; }}
QLabel#CardTitle {{ font-size: 11pt; font-weight: 600; background: transparent; }}
QLabel#Muted {{ color: {muted}; }}
QLabel#Accent {{ font-weight: 600; background: transparent; }}
QLabel#Badge {{ background: {soft}; padding: 2px 8px; }}
QFrame#Card, QFrame#HeroCard, QFrame#ChatHeader {{ background: {paper}; border: 1px solid {line}; }}
QFrame#Card QLabel, QFrame#Card QCheckBox, QWidget#Plain, QFrame#HeroCard QLabel, QFrame#ChatHeader QLabel {{
    background: transparent; }}
QFrame#Banner {{ background: {paper}; border: 2px solid {accent}; }}
QPushButton {{ background: {paper}; border: 1px solid {ink}; padding: 7px 14px; }}
QPushButton:hover {{ background: {ink}; color: {paper}; }}
QPushButton:focus {{ border: 2px solid {accent}; padding: 6px 13px; }}
QPushButton:disabled {{ color: {faint}; border-color: {edge}; }}
QPushButton#Primary {{ background: {ink}; color: {paper}; }}
QPushButton#Primary:hover {{ background: {accent}; border-color: {accent}; color: {on_color(accent)}; }}
QPushButton#Danger {{ border-color: {bad}; color: {bad}; }}
QPushButton#Danger:hover {{ background: {bad}; color: {paper}; }}
QPushButton#Action {{ text-align: left; padding: 9px 12px; }}
QPushButton#Swatch {{ min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; padding: 0; }}
QPushButton#Swatch:checked {{ border: 2px solid {ink}; }}
QLineEdit, QPlainTextEdit, QTextEdit, QTextBrowser, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {paper}; border: 1px solid {edge}; padding: 4px; selection-background-color: {ink};
    selection-color: {paper}; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{ border-color: {ink}; }}
QTableWidget, QListWidget, QTreeWidget {{ background: {paper}; border: 1px solid {line}; gridline-color: {line};
    alternate-background-color: {soft}; }}
QListWidget::item:selected, QTableWidget::item:selected, QMenu::item:selected {{ background: {ink}; color: {paper}; }}
QMenu {{ border: 1px solid {ink}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; }}
QHeaderView::section {{ background: {paper}; border: none; border-bottom: 1px solid {ink}; padding: 5px; }}
QTabWidget::pane {{ border: 1px solid {line}; }}
QTabBar::tab {{ background: {paper}; padding: 7px 14px; }}
QTabBar::tab:selected {{ background: {ink}; color: {paper}; }}
QProgressBar {{ background: {soft}; border: none; height: 8px; text-align: center; font-size: 8pt; }}
QProgressBar::chunk {{ background: {ink}; }}
QStatusBar {{ background: {paper}; color: {muted}; }}
QGroupBox {{ border: 1px solid {line}; margin-top: 12px; padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; }}
"""


STYLE = build_style(ACCENT)

STATUS_COLORS = {
    "ready": "#007a47", "ok": "#007a47", "succeeded": "#007a47", "completed": "#007a47",
    "cooling": "#9a5b00", "interrupted": "#9a5b00", "unknown": "#9a5b00", "active": "#000000",
    "running": "#000000", "no_keys": "#6a6a6a", "disabled": "#6a6a6a", "cancelled": "#6a6a6a",
    "exhausted": "#c4001d", "invalid": "#c4001d", "error": "#c4001d", "failed": "#c4001d",
    "blocked_paid": "#c4001d", "denied": "#c4001d",
}

__all__ = ["ACCENT", "ACCENTS", "BACKGROUND", "STATUS_COLORS", "STYLE", "build_style", "mix", "on_color",
           "valid_accent"]
