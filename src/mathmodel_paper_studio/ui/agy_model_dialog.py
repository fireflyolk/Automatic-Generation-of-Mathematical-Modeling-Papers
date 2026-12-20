"""Model and reasoning-effort picker for the local Antigravity (AGY) CLI."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QVBoxLayout
from qfluentwidgets import BodyLabel, ComboBox, PrimaryPushButton, PushButton, TitleLabel

from mathmodel_paper_studio.agents.agy_model_preferences import (
    AgyModelPreference,
    AgyModelPreferenceError,
    AgyModelPreferenceStore,
)
from mathmodel_paper_studio.ui.harmony_glass import apply_harmony_dialog, style_gradient_title

_EFFORT_CHOICES = (
    ('沿用所选模型默认', None),
    ('低（low）', 'low'),
    ('中（medium）', 'medium'),
    ('高（high）', 'high'),
    ('超高（xhigh）', 'xhigh'),
    ('极限（max）', 'max'),
)


class AgyModelDialog(QDialog):
    """Loads the local `agy models` catalog and persists only a validated selection."""

    load_requested = Signal()
    preference_saved = Signal(object)

    def __init__(
        self,
        preference_store: AgyModelPreferenceStore,
        current_preference: AgyModelPreference | None = None,
        parent=None,
        *,
        preference_error: bool = False,
    ):
        super().__init__(parent)
        if not isinstance(preference_store, AgyModelPreferenceStore):
            raise TypeError('AGY 模型窗口需要 AgyModelPreferenceStore。')
        if current_preference is not None and not isinstance(current_preference, AgyModelPreference):
            raise TypeError('当前 AGY 模型设置类型无效。')
        self.preference_store = preference_store
        self.current_preference = current_preference
        self.preference_error = bool(preference_error)
        self._models = ()
        self.setWindowTitle('AGY 模型与推理强度')
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        dialog_title = TitleLabel('AGY 模型与推理强度', self)
        style_gradient_title(dialog_title)
        layout.addWidget(dialog_title)
        self.disclosure_label = BodyLabel(
            '从本机 agy CLI 读取可用模型列表；不会发送题目或项目文件。', self,
        )
        self.disclosure_label.setWordWrap(True)
        layout.addWidget(self.disclosure_label)

        form = QFormLayout()
        self.model_combo = ComboBox(self)
        self.model_combo.setObjectName('agyModelCombo')
        self.effort_combo = ComboBox(self)
        self.effort_combo.setObjectName('agyReasoningEffortCombo')
        for label, value in _EFFORT_CHOICES:
            self.effort_combo.addItem(label, userData=value)
        form.addRow('模型', self.model_combo)
        form.addRow('推理强度', self.effort_combo)
        layout.addLayout(form)

        self.status_label = BodyLabel('正在读取本机 AGY 模型列表…', self)
        self.status_label.setObjectName('agyModelCatalogStatus')
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self.refresh_button = PushButton('重新加载', self)
        self.refresh_button.setObjectName('refreshAgyModelCatalogButton')
        self.save_button = PrimaryPushButton('保存', self)
        self.save_button.setObjectName('saveAgyModelSelectionButton')
        self.cancel_button = PushButton('取消', self)
        self.cancel_button.setObjectName('cancelAgyModelSelectionButton')
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.save_button)
        actions.addWidget(self.cancel_button)
        layout.addLayout(actions)

        self.model_combo.currentIndexChanged.connect(self._model_changed)
        self.refresh_button.clicked.connect(self._request_reload)
        self.save_button.clicked.connect(self._save_preference)
        self.cancel_button.clicked.connect(self.reject)
        self.set_loading()
        apply_harmony_dialog(self)

    def set_loading(self):
        self.status_label.setText('正在读取本机 AGY 模型列表…')
        self.model_combo.setEnabled(False)
        self.effort_combo.setEnabled(False)
        self.save_button.setEnabled(False)
        self.refresh_button.setEnabled(False)

    def set_load_error(self, message):
        self.status_label.setText(f'模型列表读取失败：{str(message)[:500]}')
        self.model_combo.setEnabled(False)
        self.effort_combo.setEnabled(False)
        self.save_button.setEnabled(False)
        self.refresh_button.setEnabled(True)

    def set_models(self, models):
        models = tuple(models)
        if len(models) > 500:
            self.set_load_error('AGY 返回的模型列表超出上限。')
            return
        self._models = models
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItem('沿用 AGY CLI 默认模型', userData=None)
        for model in models:
            label = f'{model.display_name}（{model.id}）' if model.display_name and model.display_name != model.id else model.id
            self.model_combo.addItem(label, userData=model.id)
        selected_index = 0
        if self.current_preference is not None:
            for idx in range(1, self.model_combo.count()):
                if self.model_combo.itemData(idx) == self.current_preference.model:
                    selected_index = idx
                    break
        self.model_combo.setCurrentIndex(selected_index)
        self.model_combo.blockSignals(False)

        desired_effort = self.current_preference.effort if self.current_preference is not None else None
        effort_index = self.effort_combo.findData(desired_effort)
        self.effort_combo.setCurrentIndex(effort_index if effort_index >= 0 else 0)

        if self.preference_error:
            self.status_label.setText('已保存的 AGY 模型设置损坏，重新保存即可修复。')
        elif self.current_preference is not None and selected_index == 0:
            self.status_label.setText('已保存的模型不在当前列表中，请重新选择或沿用默认。')
        else:
            self.status_label.setText(
                f'已加载 {len(models)} 个可用 AGY 模型。'
                if models else '当前未返回可选模型；将沿用 AGY CLI 默认设置。'
            )
        self.model_combo.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.save_button.setEnabled(True)
        self._model_changed()

    def _request_reload(self):
        self.set_loading()
        self.load_requested.emit()

    def _model_changed(self, *_):
        self.effort_combo.setEnabled(self.model_combo.currentData() is not None)

    def _save_preference(self):
        model_id = self.model_combo.currentData()
        try:
            if model_id is None:
                self.preference_store.clear()
                preference = None
            else:
                preference = AgyModelPreference(
                    model=model_id,
                    effort=self.effort_combo.currentData(),
                )
                self.preference_store.save(preference)
        except (AgyModelPreferenceError, OSError, ValueError, TypeError) as exc:
            self.status_label.setText(f'设置未保存：{str(exc)[:500]}')
            return
        self.current_preference = preference
        self.preference_saved.emit(preference)
        self.accept()
