"""State shared by the pages: chosen model, appearance, voice state.

Pages never talk to each other directly: the Home page and the Chat header
both change the model through :class:`UiState` and both follow its signals,
so switching pages never resets anything and the two selectors always agree.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from assistant.config.providers import save_user_overrides
from assistant.ui_qt.style import build_style, valid_accent
from assistant.ui_web import packs
from assistant.ui_web.theme import Look

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App

#: Scenes for the Home page (key -> label). Only real, built scenes are listed.
VISUAL_MODES = {"sphere": "Сфера", "none": "Без сцены"}


class UiState(QObject):
    model_changed = Signal(str)
    accent_changed = Signal(str)
    visual_changed = Signal(str)
    look_changed = Signal(object)
    #: Voice/assistant state for indicators: idle, recording, thinking, speaking...
    activity = Signal(str)

    def __init__(self, app: App) -> None:
        super().__init__()
        self.app = app
        ui = dict(app.config.raw.get("ui", {}) or {})
        packs.install()
        self.look = Look.from_config(ui)
        self._style_voice()
        visual = str(ui.get("visual") or "sphere")
        self.visual = visual if visual in VISUAL_MODES else "sphere"
        self.state = "idle"
        #: With the web page shown the Qt widgets are hidden. Restyling them blocks the
        #: window for half a second, so only what is really shown takes ``sheet()``.
        self.widgets_hidden = False
        # Restyling every Qt widget takes ~0.3 s; dragging in a color picker
        # sends dozens of changes, so the widgets follow once it settles.
        self._restyle = QTimer(self, singleShot=True, interval=250)
        self._restyle.timeout.connect(self.apply_style)

    # --- model -------------------------------------------------------------

    @property
    def model(self) -> str:
        return self.app.model_choice

    def set_model(self, ref: str) -> None:
        if ref == self.app.model_choice:
            return
        self.app.select_model(ref)
        self.model_changed.emit(self.app.model_choice)

    # --- appearance ----------------------------------------------------------

    @property
    def accent(self) -> str:
        return self.look.accent

    def sheet(self) -> str:
        return build_style(self.accent, self.look.paper, self.look.ink)

    def apply_style(self, qt: Any = None) -> None:
        qt = qt or QApplication.instance()
        if qt is not None:
            from assistant.ui_qt.tray import jarvis_icon

            qt.setStyleSheet(self.sheet())
            qt.setWindowIcon(jarvis_icon())  # the same drawing as the desktop shortcut

    def set_accent(self, color: str) -> None:
        self.set_look({"accent": valid_accent(color)})

    def set_look(self, patch: dict[str, Any]) -> None:
        """Change and save the appearance; unknown or invalid values are ignored."""
        self._use(self.look.merged(patch))

    def reset_look(self) -> None:
        self._use(self.look.reset())

    def _use(self, new: Look) -> None:
        old = self.look
        if new == old:
            return
        self.look = new
        if new.style != old.style:
            self._style_voice()
        self.app.config.raw.setdefault("ui", {}).update(new.to_config())
        save_user_overrides({"ui": new.to_config()})
        if (new.accent, new.base) != (old.accent, old.base) and not self.widgets_hidden:
            self._restyle.start()
        if new.accent != old.accent:
            self.accent_changed.emit(new.accent)
        self.look_changed.emit(new)

    def _style_voice(self) -> None:
        from assistant.ui_web import packs

        use = getattr(self.app, "use_style_voice", None)
        if use is not None:
            use(self.look.style, packs.voices_of(self.look.style))

    def set_visual(self, mode: str) -> None:
        if mode not in VISUAL_MODES or mode == self.visual:
            return
        self.visual = mode
        self.app.config.raw.setdefault("ui", {})["visual"] = mode
        save_user_overrides({"ui": {"visual": mode}})
        self.visual_changed.emit(mode)

    # --- activity ------------------------------------------------------------

    def set_activity(self, state: str) -> None:
        self.state = state or "idle"
        self.activity.emit(self.state)
