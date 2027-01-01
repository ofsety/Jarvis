"""Settings page: model chain order, compaction, language, key file status.

Changes are written to ``~/.config/jarvis/jarvis.toml`` (user overrides);
key values are never read into or shown by the GUI.
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from assistant.agent.style import ADDRESS, CUSTOM_LIMIT, LENGTHS, TONES, ReplyStyle
from assistant.config.providers import LLM_PROVIDERS, save_user_overrides
from assistant.i18n import LANGUAGES, tr
from assistant.ui_qt.widgets import muted, title

if TYPE_CHECKING:  # pragma: no cover
    from assistant.app import App


class SettingsPage(QWidget):
    def __init__(self, app: App) -> None:
        super().__init__()
        self.app = app
        cfg = app.config

        # --- chain ---------------------------------------------------------------
        self.chain = QListWidget()
        known: list[str] = list(cfg.chain)
        for provider in LLM_PROVIDERS:
            for model in cfg.provider(provider).get("models", {}):
                ref = f"{provider}:{model}"
                if ref not in known:
                    known.append(ref)
        for ref in known:
            item = QListWidgetItem(ref)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if ref in cfg.chain else Qt.CheckState.Unchecked)
            self.chain.addItem(item)
        up = QPushButton(tr("Выше"))
        up.clicked.connect(lambda: self._move(-1))
        down = QPushButton(tr("Ниже"))
        down.clicked.connect(lambda: self._move(1))
        chain_box = QGroupBox(tr("Порядок моделей (первая — основная, остальные — резерв)"))
        cv = QVBoxLayout(chain_box)
        cv.addWidget(self.chain)
        row = QHBoxLayout()
        row.addWidget(up)
        row.addWidget(down)
        row.addStretch(1)
        cv.addLayout(row)
        cv.addWidget(muted(tr("Только бесплатные модели. OpenRouter — только «:free». Платные endpoints запрещены "
                              "политикой и не включаются из интерфейса.")))

        # --- context -------------------------------------------------------------
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.5, 0.9)
        self.threshold.setSingleStep(0.05)
        self.threshold.setValue(cfg.compaction_threshold)
        self.keep = QSpinBox()
        self.keep.setRange(2, 40)
        self.keep.setValue(cfg.keep_recent_messages)
        self.max_out = QSpinBox()
        self.max_out.setRange(256, 8192)
        self.max_out.setSingleStep(256)
        self.max_out.setValue(cfg.max_output_tokens)
        self.lang = QComboBox()
        for code, name in LANGUAGES:
            self.lang.addItem(name, code)
        current = str(cfg.raw.get("app", {}).get("lang", app.lang))
        self.lang.setCurrentIndex(max(0, self.lang.findData(current)))
        self.confirm = QComboBox()
        self.confirm.addItem(tr("Только необратимые: удаление, перезапись, отправка, git push, принудительное "
                                "закрытие, правки Claude Code"), "high")
        self.confirm.addItem(tr("Все изменения (запись файлов, установка, коммиты, команды)"), "medium")
        current_confirm = str(cfg.raw.get("permissions", {}).get("confirm", "high"))
        self.confirm.setCurrentIndex(max(0, self.confirm.findData(current_confirm)))
        ctx_box = QGroupBox(tr("Контекст и ответы"))
        form = QFormLayout(ctx_box)
        form.addRow(tr("Сжимать историю при заполнении окна на"), self.threshold)
        form.addRow(tr("Последних сообщений дословно"), self.keep)
        form.addRow(tr("Максимум токенов ответа"), self.max_out)
        form.addRow(tr("Язык ответов"), self.lang)
        form.addRow(tr("Спрашивать подтверждение"), self.confirm)

        # --- reply style ("фильтры общения") -------------------------------------
        style = app.style
        self.style_length = self._combo(LENGTHS, style.length)
        self.style_voice_length = self._combo(LENGTHS, style.voice_length)
        self.style_tone = self._combo(TONES, style.tone)
        self.style_address = self._combo(ADDRESS, style.address)
        self.style_custom = QPlainTextEdit(style.custom)
        self.style_custom.setPlaceholderText(tr("Свои правила, например: «без эмодзи», «не извиняйся», "
                                                "«называй меня Алекс»"))
        self.style_custom.setFixedHeight(54)
        style_box = QGroupBox(tr("Стиль общения"))
        sf = QFormLayout(style_box)
        sf.addRow(tr("Длина ответов в чате"), self.style_length)
        sf.addRow(tr("Длина голосовых ответов"), self.style_voice_length)
        sf.addRow(tr("Тон"), self.style_tone)
        sf.addRow(tr("Обращение"), self.style_address)
        sf.addRow(tr("Свои правила"), self.style_custom)
        sf.addRow(muted(tr("Действует со следующего ответа. Можно и голосом: «Джарвис, отвечай короче», "
                           "«давай на вы».")))

        # --- autostart -----------------------------------------------------------
        from PySide6.QtWidgets import QCheckBox

        from assistant.ui_qt.tray import autostart_enabled

        self.autostart = QCheckBox(tr("Запускать Jarvis вместе с Windows (в трее)"))
        self.autostart.setChecked(autostart_enabled())
        self.autostart.toggled.connect(self._toggle_autostart)

        # --- secrets -------------------------------------------------------------
        store = app.providers.secrets
        counts = store.summary()
        lines = [tr("Файл ключей: {0}", store.path), tr("Найден") if store.file_exists else tr("Файл не найден")]
        for name in ("NVIDIA", "GROQ", "CARTESIA", "FISH", "OPENROUTER"):
            lines.append(tr("{0}: ключей {1}", name, counts.get(name, 0)))
        keys_box = QGroupBox(tr("API-ключи"))
        kv = QVBoxLayout(keys_box)
        kv.addWidget(muted("\n".join(lines)))
        kv.addWidget(muted(tr("Формат: NVIDIA_API_KEY_1=…, GROQ_API_KEY_2=… (любое число ключей). Значения ключей "
                              "в интерфейсе и логах не показываются. После изменения файла перезапустите Jarvis.")))
        open_dir = QPushButton(tr("Открыть папку с файлом ключей"))
        open_dir.clicked.connect(self._open_secrets_dir)
        kv.addWidget(open_dir)

        save = QPushButton(tr("Сохранить"))
        save.setObjectName("Primary")
        save.clicked.connect(self.save)
        self.result = muted("")

        for combo in (self.confirm, self.style_length, self.style_voice_length, self.style_tone,
                      self.style_address):
            # Long option texts must not widen the whole window.
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(24)
        self.chain.setMinimumHeight(140)
        content = QWidget()
        layout = QVBoxLayout(content)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        layout.addWidget(title(tr("Настройки")))
        layout.addWidget(chain_box, 1)
        layout.addWidget(ctx_box)
        layout.addWidget(style_box)
        layout.addWidget(self.autostart)
        layout.addWidget(keys_box)
        bottom = QHBoxLayout()
        bottom.addWidget(self.result, 1)
        bottom.addWidget(save)
        layout.addLayout(bottom)

    @staticmethod
    def _combo(options: dict[str, tuple[str, str]], current: str) -> QComboBox:
        box = QComboBox()
        for key, (label, _rule) in options.items():
            box.addItem(label, key)
        box.setCurrentIndex(max(0, box.findData(current)))
        return box

    def current_style(self) -> ReplyStyle:
        return ReplyStyle(
            length=str(self.style_length.currentData()),
            voice_length=str(self.style_voice_length.currentData()),
            tone=str(self.style_tone.currentData()),
            address=str(self.style_address.currentData()),
            sir=self.app.style.sir,
            custom=self.style_custom.toPlainText()[:CUSTOM_LIMIT],
        ).normalized()

    def _toggle_autostart(self, on: bool) -> None:
        from assistant.ui_qt.tray import set_autostart

        try:
            path = set_autostart(on)
            self.result.setText(tr("Автозапуск {0}: {1}", tr("включён") if on else tr("выключен"), path))
        except Exception as exc:
            self.result.setText(tr("Автозапуск не изменён: {0}", exc))

    def _move(self, delta: int) -> None:
        row = self.chain.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.chain.count():
            return
        item = self.chain.takeItem(row)
        self.chain.insertItem(target, item)
        self.chain.setCurrentRow(target)

    def selected_chain(self) -> list[str]:
        return [self.chain.item(i).text() for i in range(self.chain.count())
                if self.chain.item(i).checkState() == Qt.CheckState.Checked]

    def save(self) -> None:
        chain = self.selected_chain()
        if not chain:
            self.result.setText(tr("Нужна хотя бы одна модель."))
            return
        path = save_user_overrides({
            "llm": {"chain": chain, "compaction_threshold": round(self.threshold.value(), 2),
                    "keep_recent_messages": self.keep.value(), "max_output_tokens": self.max_out.value()},
            "app": {"lang": self.lang.currentData()},
            "permissions": {"confirm": self.confirm.currentData()},
        })
        from assistant.tools.permissions import policy_for

        # Applies at once; the rest after a restart.
        self.app.agent.permission_manager.policy = policy_for(str(self.confirm.currentData()))
        self.app.config.raw.setdefault("permissions", {})["confirm"] = self.confirm.currentData()
        self.app.set_style(self.current_style())  # applies from the next answer
        self.result.setText(tr("Сохранено в {0}. Стиль и подтверждения действуют сразу, порядок моделей "
                               "и контекст — после перезапуска Jarvis.",
                               path))

    def _open_secrets_dir(self) -> None:
        folder = self.app.providers.secrets.path.parent
        if folder.is_dir():
            os.startfile(str(folder))  # type: ignore[attr-defined]  # Windows only
        else:
            self.result.setText(tr("Папка {0} не существует. Создайте её и файл secrets.env.", folder))

