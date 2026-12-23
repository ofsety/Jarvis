"""Telegram login panel (phone -> code -> optional 2FA password).

The code and the password go straight from these fields to Telethon; they
are never logged, stored by Jarvis or shown to the language model.
"""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout

from assistant.i18n import tr
from assistant.ui_qt.bridge import run_bg
from assistant.ui_qt.widgets import muted

STATUS_TEXT = {
    "not_installed": "Telethon не установлен (pip install telethon). Работает только резервный режим tg://.",
    "not_configured": ("Нет TELEGRAM_API_ID / TELEGRAM_API_HASH в secrets.env (получите на my.telegram.org → "
                       "API development tools). Пока работает резервный режим tg://: Jarvis открывает чат, "
                       "а вы отправляете сообщение сами."),
    "logged_out": "Не выполнен вход. Введите номер телефона и получите код.",
    "ready": "Вход выполнен",
}


class TelegramPanel(QGroupBox):
    def __init__(self, service: Any) -> None:
        super().__init__("Telegram")
        self.service = service
        self.status = muted(tr("Проверка…"))
        self.phone = QLineEdit()
        self.phone.setPlaceholderText("+7 900 000-00-00")
        self.code = QLineEdit()
        self.code.setPlaceholderText(tr("Код из Telegram"))
        self.password = QLineEdit()
        self.password.setPlaceholderText(tr("Пароль 2FA (если включён)"))
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.get_code = QPushButton(tr("Получить код"))
        self.get_code.clicked.connect(self._request_code)
        self.sign_in = QPushButton(tr("Войти"))
        self.sign_in.clicked.connect(self._submit_code)
        self.send_password = QPushButton(tr("Подтвердить пароль"))
        self.send_password.clicked.connect(self._submit_password)
        self.logout_btn = QPushButton(tr("Выйти"))
        self.logout_btn.clicked.connect(self._logout)
        self.recheck = QPushButton(tr("Проверить"))
        self.recheck.clicked.connect(self.refresh)

        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        for field, button in ((self.phone, self.get_code), (self.code, self.sign_in),
                              (self.password, self.send_password)):
            row = QHBoxLayout()
            row.addWidget(field, 1)
            row.addWidget(button)
            layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.recheck)
        row.addWidget(self.logout_btn)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(muted(tr("Сессия хранится в ~/.config/jarvis/telegram.session (как вход с нового "
                                  "устройства). Каждое сообщение отправляется только после подтверждения.")))
        self._show_login(False, False)
        self.refresh()

    def _show_login(self, phone: bool, code: bool, password: bool = False) -> None:
        for w in (self.phone, self.get_code):
            w.setVisible(phone)
        for w in (self.code, self.sign_in):
            w.setVisible(code)
        for w in (self.password, self.send_password):
            w.setVisible(password)

    def _busy(self, text: str) -> None:
        self.status.setText(text)

    def _error(self, message: str) -> None:
        self.status.setText(tr("Ошибка: {0}", message))

    def refresh(self) -> None:
        self._busy(tr("Проверка…"))
        run_bg(self.service.status, self._on_status, self._error)

    def _on_status(self, status: str) -> None:
        if status == "ready":
            run_bg(self.service.me, lambda me: self.status.setText(tr("Вход выполнен: {0}", me)), self._error)
            self._show_login(False, False)
            self.logout_btn.setVisible(True)
            return
        self.logout_btn.setVisible(False)
        self.status.setText(tr(STATUS_TEXT.get(status, status)))
        self._show_login(status == "logged_out", False)

    def _request_code(self) -> None:
        phone = self.phone.text().strip()
        self._busy(tr("Отправка кода…"))

        def done(_: Any) -> None:
            self.status.setText(tr("Код отправлен в Telegram (или по SMS). Введите его."))
            self._show_login(True, True)
        run_bg(lambda: self.service.request_code(phone), done, self._error)

    def _submit_code(self) -> None:
        code = self.code.text().strip()
        self.code.clear()
        self._busy(tr("Вход…"))

        def done(result: str) -> None:
            if result == "password_needed":
                self.status.setText(tr("Включена двухэтапная проверка: введите пароль."))
                self._show_login(False, False, True)
            else:
                self.refresh()
        run_bg(lambda: self.service.submit_code(code), done, self._error)

    def _submit_password(self) -> None:
        password = self.password.text()
        self.password.clear()
        self._busy(tr("Проверка пароля…"))
        run_bg(lambda: self.service.submit_password(password), lambda _: self.refresh(), self._error)

    def _logout(self) -> None:
        self._busy(tr("Выход…"))
        run_bg(self.service.logout, lambda _: self.refresh(), self._error)
