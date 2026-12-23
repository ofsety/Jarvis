"""Tools page: what the assistant can do and what needs confirmation."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QVBoxLayout, QWidget

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission
from assistant.ui_qt.widgets import fill_table, make_table, muted, title

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App

PERMISSION_TEXT = {
    ToolPermission.SAFE: "без подтверждения",
    ToolPermission.LOW: "без подтверждения (низкий риск)",
    ToolPermission.MEDIUM: "с подтверждением",
    ToolPermission.HIGH: "с подтверждением (высокий риск)",
    ToolPermission.RESTRICTED: "отключено",
}
GROUP_TEXT = {"core": "основные", "apps": "приложения", "browser": "Chrome", "terminal": "терминал",
              "dev": "разработка", "messaging": "Telegram", "monitor": "система"}


class ToolsPage(QWidget):
    def __init__(self, app: App) -> None:
        super().__init__()
        self.app = app
        self.table = make_table([tr("Инструмент"), tr("Группа"), tr("Выполнение"), tr("Таймаут, с"), tr("Описание")],
                                stretch=4)
        layout = QVBoxLayout(self)
        layout.addWidget(title(tr("Инструменты")))
        layout.addWidget(muted(tr("Действия с побочным эффектом записываются в журнал и не повторяются вслепую "
                                  "после смены модели или перезапуска. Группы, кроме основных, передаются модели "
                                  "только когда разговор о них (экономия токенов). «По действию» — риск зависит "
                                  "от конкретной команды: чтение выполняется сразу, изменения — с подтверждением.")))
        layout.addWidget(self.table, 1)
        service = app.telegram()
        if service is not None:
            from assistant.ui_qt.pages.telegram_panel import TelegramPanel

            self.telegram = TelegramPanel(service)
            layout.addWidget(self.telegram)
        self.refresh()

    def refresh(self) -> None:
        reg = self.app.registry
        seen: set[int] = set()
        rows = []
        for tool in sorted(reg.list_tools(), key=lambda t: t.name):
            if id(tool) in seen:
                continue
            seen.add(id(tool))
            per_call = type(tool).permission_for is not Tool.permission_for
            mode = (tr("по действию, до: ") + tr(PERMISSION_TEXT.get(tool.permission, tool.permission.value))
                    if per_call else tr(PERMISSION_TEXT.get(tool.permission, tool.permission.value)))
            rows.append([tool.name, tr(GROUP_TEXT.get(tool.group, tool.group)), mode, int(tool.timeout),
                         tool.description])
        fill_table(self.table, rows)
