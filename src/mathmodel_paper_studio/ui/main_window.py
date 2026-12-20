"""Chinese PySide6 workbench shell; providers stay closed without fresh trusted evidence."""
import hashlib
import inspect
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from pathlib import PurePosixPath
from uuid import uuid4

from PySide6.QtCore import Qt, QUrl, QThreadPool, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CaptionLabel, CardWidget, FluentIcon, FluentWindow,
    FluentSystemColor, PrimaryPushButton, PushButton,
    SubtitleLabel, Theme, TitleLabel, MessageBox, qconfig, setCustomStyleSheet,
)

from mathmodel_paper_studio.agents.preflight import (
    AdapterCapabilities, Provider, ProviderStatus, UnavailableReason,
)
from mathmodel_paper_studio.agents.codex_model_preferences import (
    CodexModelPreferenceError,
    CodexModelPreferenceStore,
)
from mathmodel_paper_studio.agents.deepseek_model_preferences import (
    DEFAULT_DEEPSEEK_EFFORT,
    DEFAULT_DEEPSEEK_MODEL,
    DeepSeekModelPreference,
    DeepSeekModelPreferenceError,
    DeepSeekModelPreferenceStore,
)
from mathmodel_paper_studio.agents.agy_model_preferences import (
    AgyModelPreferenceError,
    AgyModelPreferenceStore,
)
from mathmodel_paper_studio.agents.agy_text_service import AgyTextService
from mathmodel_paper_studio.agents.providers.deepseek_api import DeepSeekApiClient
from mathmodel_paper_studio.agents.codex_text_service import CodexTextService
from mathmodel_paper_studio.bootstrap.paths import AppPaths, validate_managed_path
from mathmodel_paper_studio.domain.models import Run, RunStatus, SourceFile, Stage, StageStatus
from mathmodel_paper_studio.inputs.import_service import MAX_PROBLEM_TEXT_BYTES
from mathmodel_paper_studio.execution.python_runner import PythonRunner, RunArtifactLayout
from mathmodel_paper_studio.execution.windows_sandbox import (
    WindowsSandboxExecutor,
    resolve_computation_runtime_root,
)
from mathmodel_paper_studio.paper.docx_qa import DocxQaReport, run_docx_qa
from mathmodel_paper_studio.paper.latex_exporter import export_complete_paper_bundle
from mathmodel_paper_studio.paper.standards import get_default_paper_standard, get_paper_standard
from mathmodel_paper_studio.paper.template_inspector import inspect_template
from mathmodel_paper_studio.paper.template_mapping import TemplateMapping
from mathmodel_paper_studio.projects.manifest import latest_manifest
from mathmodel_paper_studio.projects.project_service import ProjectService
from mathmodel_paper_studio.storage.database import Database
from mathmodel_paper_studio.storage.repositories import ProjectRepository, RunRepository
from mathmodel_paper_studio.ui.project_wizard import ProjectWizard
from mathmodel_paper_studio.ui.project_editor import ProjectEditorDialog
from mathmodel_paper_studio.ui.agy_model_dialog import AgyModelDialog
from mathmodel_paper_studio.ui.codex_model_dialog import CodexModelDialog
from mathmodel_paper_studio.ui.deepseek_model_dialog import DeepSeekModelDialog
from mathmodel_paper_studio.ui.harmony_glass import (
    HarmonyWindowBackdropController,
    install_harmony_window_chrome,
    paint_harmony_aurora,
    style_gradient_title,
)
from mathmodel_paper_studio.ui.run_panel import RunPanel, _STAGE_TEXT, _STAGE_STATUS_TEXT
from mathmodel_paper_studio.ui.run_review import RunReviewDialog, RunReviewModel
from mathmodel_paper_studio.ui.settings_view import SettingsView
from mathmodel_paper_studio.ui.template_mapping_view import TemplateMappingView
from mathmodel_paper_studio.ui.workers import FunctionWorker
from mathmodel_paper_studio.workflow.checkpoint import CheckpointStore
from mathmodel_paper_studio.workflow.live_engine import LiveWorkflowEngine
from mathmodel_paper_studio.workflow.provider_clients import ProviderClientRegistry
from mathmodel_paper_studio.workflow.progress import ProgressKind, RunProgressReporter
from mathmodel_paper_studio.workflow.run_memory import ProjectMemoryRecord, RunSessionMemory
from mathmodel_paper_studio.workflow.stages import PauseReason, WORKFLOW_STAGES

_MAX_PROFILE_BYTES = 1024 * 1024
_MAX_SOURCE_BYTES = 64 * 1024 * 1024
_STATUS_SYSTEM_COLORS = {
    'success': FluentSystemColor.SUCCESS_FOREGROUND,
    'warning': FluentSystemColor.CAUTION_FOREGROUND,
    'error': FluentSystemColor.CRITICAL_FOREGROUND,
}


def _status_color_pair(state):
    system_color = _STATUS_SYSTEM_COLORS.get(state)
    if system_color is not None:
        return tuple(system_color.color(theme).name() for theme in (Theme.LIGHT, Theme.DARK))
    if state != 'loading':
        return None
    accent = qconfig.get(qconfig.themeColor)
    hue, saturation, value, _ = accent.getHsvF()
    dark = QColor.fromHsvF(hue, min(saturation * 0.84, 1), 1)
    light = QColor.fromHsvF(hue if hue >= 0 else 0, saturation, min(value * 0.75, 1))
    return light.name(), dark.name()


def _set_feedback(label, text, state):
    label.setText(text)
    label.setProperty('state', state)
    colors = _status_color_pair(state)
    if colors is None:
        setCustomStyleSheet(label, '', '')
        if hasattr(label, 'setTextColor'):
            label.setTextColor(QColor('#50637c'), QColor('#50637c'))
        return
    light, _dark = colors
    # Always render crisp high-contrast light-canvas foregrounds on HarmonyOS frosted glass
    # even when Windows itself is in Dark Mode.
    refined = {
        'success': '#047857',
        'warning': '#b45309',
        'error': '#c81e1e',
        'loading': '#0a59f7',
    }.get(state, light)
    setCustomStyleSheet(
        label,
        f'QLabel {{ color: {refined}; }}',
        f'QLabel {{ color: {refined}; }}',
    )


@dataclass(frozen=True)
class _ArtifactReviewResult:
    artifacts: tuple[tuple[str, str, Path | None, bool], ...]
    paper_path: Path | None
    qa_report: DocxQaReport | None
    review_items: tuple[str, ...]
    run_root: Path | None = None
    run_status: RunStatus | None = None
    completed_stages: int = 0
    next_stage: Stage | None = None


@dataclass
class _ProjectRunSession:
    project_id: str
    project_title: str
    run: Run
    pause_event: threading.Event = field(default_factory=threading.Event)
    worker: object = None
    worker_signals: object = None
    latest_state: object = None
    status: RunStatus = RunStatus.CREATED
    status_text: str = ''
    event_lines: list[str] = field(default_factory=list)
    progress_events: list[object] = field(default_factory=list)
    resume_operation: object = None
    cancel_operation: object = None
    pause_operation: object = None
    deepseek_client: object = None
    selected_source_ids: tuple[str, ...] = ()
    progress_reporter: object = None

    @property
    def is_running(self) -> bool:
        return self.worker is not None

    @property
    def completed_stages(self) -> int:
        state = self.latest_state
        if state is None or not hasattr(state, 'stage_records'):
            return 0
        return len({
            record.stage for record in state.stage_records
            if record.status is StageStatus.COMPLETED
        })

    def stage_lines(self) -> tuple[str, ...]:
        state = self.latest_state
        if state is None or not hasattr(state, 'stage_records'):
            return ()
        lines = []
        for record in state.stage_records:
            stage = _STAGE_TEXT.get(record.stage.value, record.stage.value)
            status = _STAGE_STATUS_TEXT.get(record.status, record.status.value)
            lines.append(f'{stage}：{status}（尝试 {record.attempt + 1}）')
        if getattr(state, 'next_stage', None) is not None:
            stage = _STAGE_TEXT.get(state.next_stage.value, state.next_stage.value)
            lines.append(f'下一阶段：{stage}')
        return tuple(lines)


class _WorkspaceNavigation:
    """Keep the QTabWidget navigation calls used by the workflow."""

    def __init__(self, window, pages):
        self._window = window
        self._pages = tuple(pages)

    def setCurrentWidget(self, widget):
        if widget not in self._pages:
            raise ValueError('页面不属于当前工作台。')
        self._window.switchTo(widget)

    def currentWidget(self):
        return self._window.stackedWidget.currentWidget()

    def count(self):
        return len(self._pages)

    def widget(self, index):
        return self._pages[index]


class MainWindow(FluentWindow):
    """Project list, imports, template mapping, run review, and artifact access."""
    project_selected = Signal(object)

    def __init__(self, paths: AppPaths, *, project_repository=None, run_repository=None,
                 project_service=None, workflow_engine=None, provider_statuses=None,
                 scope_verifier=None, thread_pool=None, codex_probe=None, agy_probe=None,
                 parent=None):
        super().__init__(parent)
        if not isinstance(paths, AppPaths):
            raise TypeError('主窗口需要经过路径校验的 AppPaths。')
        self.paths = paths
        self.paths.ensure_directories()
        if thread_pool is None:
            pool = QThreadPool.globalInstance()
            if pool.maxThreadCount() < 8:
                pool.setMaxThreadCount(max(8, os.cpu_count() or 4))
            self.thread_pool = pool
        else:
            self.thread_pool = thread_pool
        self.database = Database(paths)
        self.database.migrate()
        self.projects = project_repository or ProjectRepository(self.database)
        self.runs = run_repository or RunRepository(self.database)
        self.project_service = project_service or ProjectService(paths, self.projects)
        self.deepseek_model_preferences = DeepSeekModelPreferenceStore(paths)
        self.agy_model_preferences = AgyModelPreferenceStore(paths)
        self.run_memory = RunSessionMemory(paths)
        self._workflow_injected = workflow_engine is not None
        codex_runtime = None
        agy_runtime = None
        if workflow_engine is None:
            codex_runtime = CodexTextService(paths)
            agy_runtime = AgyTextService(paths)
            provider_clients = ProviderClientRegistry({
                Provider.CODEX: codex_runtime,
                Provider.DEEPSEEK: DeepSeekApiClient(
                    preference_resolver=self.deepseek_model_preferences.load,
                ),
                Provider.AGY: agy_runtime,
            })
            workflow_engine = LiveWorkflowEngine(
                paths, self.projects, self.runs, provider_client=provider_clients,
                computation_runner=PythonRunner(executor=WindowsSandboxExecutor(
                    resolve_computation_runtime_root(),
                )),
            )
        self.workflow = workflow_engine
        self.scope_verifier = scope_verifier
        self.codex_model_preferences = CodexModelPreferenceStore(paths)
        self.deepseek_model_service = self._provider_client(Provider.DEEPSEEK)
        if not callable(getattr(self.deepseek_model_service, 'list_models', None)):
            self.deepseek_model_service = DeepSeekApiClient(
                preference_resolver=self.deepseek_model_preferences.load,
            )
        self.codex_model_service = codex_runtime or self._provider_client(Provider.CODEX)
        if not callable(getattr(self.codex_model_service, 'list_models', None)):
            self.codex_model_service = CodexTextService(paths)
        self.codex_probe = codex_probe or codex_runtime or self._provider_client(Provider.CODEX)
        self._codex_probe_generation = 0
        self._codex_probe_workers = {}
        self._codex_model_workers = {}
        self._codex_model_dialogs = set()
        agy_client = None
        if agy_runtime is None:
            try:
                agy_client = self._provider_client(Provider.AGY)
            except (KeyError, ValueError):
                agy_client = None
        self.agy_model_service = agy_runtime or agy_client
        if not callable(getattr(self.agy_model_service, 'list_models', None)):
            self.agy_model_service = AgyTextService(paths)
        self.agy_probe = agy_probe or agy_runtime or agy_client or self.agy_model_service
        self._agy_probe_generation = 0
        self._agy_probe_workers = {}
        self._agy_model_workers = {}
        self._agy_model_dialogs = set()
        self._deepseek_model_workers = {}
        self._deepseek_model_dialogs = set()
        self._window_closing = False
        self._project = None
        self._sources = ()
        self._source_revision = None
        self._project_load_generation = 0
        self._project_load_workers = {}
        self._artifact_review_generation = 0
        self._artifact_review_workers = {}
        self._artifact_review_evidence_by_token = {}
        self._artifact_review_context_by_token = {}
        self._run_review_generation = 0
        self._run_review_workers = {}
        self._run_review_pending = False
        self._project_delete_generation = 0
        self._project_delete_workers = {}
        self._run_controls_locked_project_id = None
        self._active_run = None
        self._project_sessions: dict[str, _ProjectRunSession] = {}
        self._deepseek_consent_run_id = None
        self._deepseek_consents: dict[str, object] = {}
        self._export_generation = 0
        self._export_workers = {}
        self._current_run_root: Path | None = None
        self._current_paper_path: Path | None = None
        self._current_export_paths: dict[str, Path | None] = {}
        self._review_dialog = None
        self.setWindowTitle('数模论文工作台')
        self.resize(1180, 780)
        self.project_list = QListWidget()
        self.project_list.setMinimumWidth(180)
        self.project_list.setMaximumWidth(260)
        self.project_list.setAccessibleName('项目列表')
        self.new_project_button = PrimaryPushButton('新建项目')
        self.new_project_button.setIcon(FluentIcon.FOLDER_ADD)
        self.new_project_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.new_project_button.setAccessibleName('新建项目')
        self.delete_project_button = PushButton('删除选中项目')
        self.delete_project_button.setObjectName('deleteSelectedProject')
        self.delete_project_button.setAccessibleName('删除选中的项目及其导入材料和运行产物')
        self.delete_project_button.setEnabled(False)
        self.delete_project_button.setToolTip('先选择要删除的项目。')
        self.project_list.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.project_page = self._build_project_page()
        self.template_view = TemplateMappingView(thread_pool=self.thread_pool)
        self.run_panel = RunPanel(thread_pool=self.thread_pool)
        self.settings_view = SettingsView(
            paths, provider_statuses,
            codex_model_preferences=self.codex_model_preferences,
            deepseek_model_preferences=self.deepseek_model_preferences,
            agy_model_preferences=self.agy_model_preferences,
        )
        destinations = (
            (self.project_page, 'projectPage', FluentIcon.FOLDER, '项目与数据'),
            (self.template_view, 'templatePage', FluentIcon.DOCUMENT, 'Word 模板'),
            (self.run_panel, 'runPanel', FluentIcon.PLAY, '运行与审核'),
            (self.settings_view, 'settingsPage', FluentIcon.SETTING, '设置'),
        )
        self.navigation_destinations = tuple(text for _, _, _, text in destinations)
        for page, object_name, icon, text in destinations:
            page.setObjectName(object_name)
            self.addSubInterface(page, icon, text)
        self.workspace = _WorkspaceNavigation(self, tuple(page for page, *_ in destinations))
        self.project_list.itemSelectionChanged.connect(self._select_project)
        self.new_project_button.clicked.connect(self._new_project)
        self.delete_project_button.clicked.connect(self._delete_selected_project)
        self.template_view.project_creation_requested.connect(self._new_project)
        self.template_view.export_bundle_requested.connect(self._export_complete_bundle)
        self.template_view.open_pdf_requested.connect(self._open_exported_pdf)
        self.template_view.open_latex_dir_requested.connect(self._open_exported_latex_dir)
        self.template_view.open_excel_3d_requested.connect(self._open_exported_excel_3d)
        self.template_view.open_drawio_dir_requested.connect(self._open_exported_drawio_dir)
        self.run_button.clicked.connect(self._review_run)
        self.edit_project_button.clicked.connect(self._edit_project)
        self.open_word_button.clicked.connect(self._open_selected_word)
        self.open_pdf_button.clicked.connect(self._open_exported_pdf)
        self.export_bundle_button.clicked.connect(self._export_complete_bundle)
        self.artifact_list.itemDoubleClicked.connect(self._open_artifact_item)
        self.settings_view.provider_changed.connect(self._provider_changed)
        self.settings_view.codex_connection_test_requested.connect(self._start_codex_probe)
        self.settings_view.codex_model_settings_requested.connect(self._open_codex_model_settings)
        self.settings_view.deepseek_model_settings_requested.connect(
            self._open_deepseek_model_settings,
        )
        self.settings_view.agy_connection_test_requested.connect(self._start_agy_probe)
        self.settings_view.agy_model_settings_requested.connect(self._open_agy_model_settings)
        self.run_panel.artifact_access_requested.connect(self._show_artifact_review)
        self.run_panel.saved_run_refresh_requested.connect(self._select_project)
        self.run_panel.completed_run_requested.connect(
            lambda: self._select_project(completed_only=True))
        self.run_panel.project_switch_requested.connect(self._switch_to_project_id)
        self.run_panel.operation_launched.connect(self._on_run_panel_operation_launched)
        self.run_panel.operation_succeeded.connect(self._run_succeeded)
        self.run_panel.operation_failed.connect(self._run_failed)
        self.run_panel.state_changed.connect(self._run_state_changed)
        self.run_panel.resume_requested.connect(self._resume_run)
        self.run_panel.cancel_requested.connect(self._cancel_paused_run)
        self._provider_changed(self.settings_view.selected_status)
        self._load_projects()
        self._harmony_backdrop = HarmonyWindowBackdropController(self)
        install_harmony_window_chrome(self)
        self._refresh_parallel_indicators()

    def _build_project_page(self):
        page = QWidget()
        page.setMinimumWidth(0)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(12)
        title = TitleLabel('项目与数据', page)
        title.setObjectName('projectPageTitle')
        style_gradient_title(title)
        header.addWidget(title, 0)
        self.data_root_label = CaptionLabel(f'数据目录：{self.paths.root}', page)
        self.data_root_label.setWordWrap(True)
        self.data_root_label.hide()
        header.addStretch(1)
        self.selected_project_label = BodyLabel('尚未选择项目', page)
        self.selected_project_label.setObjectName('activeProjectHeader')
        self.selected_project_label.setAccessibleName('活动项目状态')
        self.selected_project_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )
        self.selected_project_label.setWordWrap(True)
        _set_feedback(self.selected_project_label, '尚未选择项目', 'neutral')
        header.addWidget(self.selected_project_label, 1)
        layout.addLayout(header)

        columns = QHBoxLayout()
        columns.setSpacing(12)
        selector = QVBoxLayout()
        selector.addWidget(BodyLabel('项目列表', page))
        selector.addWidget(self.new_project_button)
        selector.addWidget(self.project_list, 1)
        selector.addWidget(self.delete_project_button)
        columns.addLayout(selector, 0)

        self.project_details_scroll = QScrollArea(page)
        self.project_details_scroll.setObjectName('projectDetailsScrollArea')
        self.project_details_scroll.setWidgetResizable(True)
        self.project_details_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.project_details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        details = QWidget(self.project_details_scroll)
        details.setMinimumWidth(0)
        details_layout = QVBoxLayout(details)
        details_layout.setContentsMargins(2, 2, 8, 10)
        details_layout.setSpacing(12)

        self.empty_state_card = CardWidget(details)
        empty_layout = QVBoxLayout(self.empty_state_card)
        empty_layout.addWidget(TitleLabel('开始一个数模项目', self.empty_state_card))
        self.empty_state_label = BodyLabel(
            '选择左侧项目查看题目、数据文件和论文产物，也可以先新建项目。',
            self.empty_state_card,
        )
        self.empty_state_label.setObjectName('emptyProjectState')
        self.empty_state_label.setWordWrap(True)
        empty_layout.addWidget(self.empty_state_label)
        details_layout.addWidget(self.empty_state_card)

        self.problem_card = CardWidget(details)
        problem_layout = QVBoxLayout(self.problem_card)
        problem_layout.addWidget(TitleLabel('题目与数据摘要', self.problem_card))
        edit_row = QHBoxLayout()
        edit_row.setContentsMargins(0, 0, 0, 0)
        self.edit_project_button = PushButton('编辑题目与数据', self.problem_card)
        self.edit_project_button.setObjectName('editProjectInputs')
        self.edit_project_button.setAccessibleName('编辑当前项目题目文本和数据文件')
        self.edit_project_button.setEnabled(False)
        edit_row.addWidget(self.edit_project_button, 0, Qt.AlignmentFlag.AlignLeft)
        edit_row.addStretch(1)
        problem_layout.addLayout(edit_row)
        problem_layout.addWidget(CaptionLabel('竞赛题目文本', self.problem_card))
        self.problem_view = QPlainTextEdit(self.problem_card)
        self.problem_view.setAccessibleName('当前项目题目文本')
        self.problem_view.setReadOnly(True)
        self.problem_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.problem_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.problem_view.setMaximumHeight(140)
        problem_layout.addWidget(self.problem_view)
        problem_layout.addWidget(CaptionLabel('数据概况', self.problem_card))
        self.data_summary = QPlainTextEdit(self.problem_card)
        self.data_summary.setAccessibleName('当前项目数据摘要')
        self.data_summary.setReadOnly(True)
        self.data_summary.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.data_summary.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.data_summary.setMaximumHeight(130)
        problem_layout.addWidget(self.data_summary)
        details_layout.addWidget(self.problem_card)

        self.source_card = CardWidget(details)
        sources_layout = QVBoxLayout(self.source_card)
        sources_layout.addWidget(TitleLabel('来源文件与运行范围', self.source_card))
        sources_note = CaptionLabel(
            '勾选本次参与建模与论文生成的题目及数据附件。',
            self.source_card,
        )
        sources_note.setWordWrap(True)
        sources_layout.addWidget(sources_note)
        self.source_list = QListWidget(self.source_card)
        self.source_list.setAccessibleName('本次运行可选输入文件')
        self.source_list.setMinimumHeight(140)
        self.source_list.setWordWrap(True)
        self.source_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.source_list.itemChanged.connect(self._selection_changed)
        sources_layout.addWidget(self.source_list)
        details_layout.addWidget(self.source_card)

        self.artifact_card = CardWidget(details)
        artifacts_layout = QVBoxLayout(self.artifact_card)
        artifacts_layout.addWidget(TitleLabel('论文成果与交付', self.artifact_card))
        self.artifact_list = QListWidget(self.artifact_card)
        self.artifact_list.setAccessibleName('本次运行产物')
        self.artifact_list.setMaximumHeight(150)
        self.artifact_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        artifacts_layout.addWidget(self.artifact_list)
        self.qa_summary = BodyLabel('选择项目后将展示论文完成度与一键交付状态。', self.artifact_card)
        self.qa_summary.setAccessibleName('论文产物审核状态')
        self.qa_summary.setWordWrap(True)
        _set_feedback(self.qa_summary, self.qa_summary.text(), 'neutral')
        artifacts_layout.addWidget(self.qa_summary)
        artifact_actions = QHBoxLayout()
        artifact_actions.setContentsMargins(0, 2, 0, 0)
        artifact_actions.setSpacing(8)
        self.export_bundle_button = PushButton('导出交付包', self.artifact_card)
        self.export_bundle_button.setObjectName('quickExportBundleButton')
        self.export_bundle_button.setAccessibleName('一键生成国赛 LaTeX Word PDF 与三维图表')
        self.export_bundle_button.setToolTip('一键生成国赛 LaTeX、完整 Word、PDF、Draw.io 流程图与三维图表')
        self.export_bundle_button.setEnabled(False)
        self.open_pdf_button = PushButton('打开 PDF', self.artifact_card)
        self.open_pdf_button.setObjectName('openPaperPdfButton')
        self.open_pdf_button.setAccessibleName('打开已生成的国赛标准 PDF 论文')
        self.open_pdf_button.setEnabled(False)
        artifact_actions.addWidget(self.export_bundle_button, 0)
        artifact_actions.addWidget(self.open_pdf_button, 0)
        artifact_actions.addStretch(1)
        artifacts_layout.addLayout(artifact_actions)
        details_layout.addWidget(self.artifact_card)

        actions = QVBoxLayout()
        actions.setSpacing(8)
        self.run_button = PrimaryPushButton('审核本次运行范围…', details)
        self.run_button.setIcon(FluentIcon.PLAY)
        self.run_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.run_button.setAccessibleName('审核本次运行范围')
        self.run_button.setEnabled(False)
        self.open_word_button = PushButton('在 Word 中打开论文', details)
        self.open_word_button.setIcon(FluentIcon.DOCUMENT)
        self.open_word_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.open_word_button.setAccessibleName('在 Word 中打开论文')
        self.open_word_button.setEnabled(False)
        actions.addWidget(self.run_button)
        actions.addWidget(self.open_word_button)
        details_layout.addLayout(actions)
        self.project_details_scroll.setWidget(details)
        columns.addWidget(self.project_details_scroll, 1)
        layout.addLayout(columns, 1)

        self.setTabOrder(self.new_project_button, self.project_list)
        self.setTabOrder(self.project_list, self.source_list)
        self.setTabOrder(self.source_list, self.run_button)
        self.setTabOrder(self.run_button, self.open_word_button)
        self._set_project_page_state(False)
        return page

    def _set_project_page_state(self, has_project: bool):
        self.empty_state_card.setVisible(not has_project)
        self.problem_card.setVisible(has_project)
        self.source_card.setVisible(has_project)
        self.artifact_card.setVisible(has_project)
        self.run_button.setVisible(has_project)
        self.open_word_button.setVisible(has_project)
        self.open_pdf_button.setVisible(has_project)
        self.export_bundle_button.setVisible(has_project)
        self.edit_project_button.setVisible(has_project)

    def _switch_to_project_id(self, project_id: str):
        for row in range(self.project_list.count()):
            item = self.project_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == project_id:
                self.project_list.setCurrentRow(row)
                self.workspace.setCurrentWidget(self.run_panel)
                return

    def _load_projects(self):
        current_id = self._project.project_id if self._project is not None else None
        preferred_id = current_id or self.run_memory.load_last_project_id()
        preferred_row = None
        self.project_list.blockSignals(True)
        self.project_list.clear()
        for row, project in enumerate(self.projects.list_all()):
            item = QListWidgetItem(project.title)
            item.setData(Qt.ItemDataRole.UserRole, project.project_id)
            self.project_list.addItem(item)
            if project.project_id == current_id:
                item.setSelected(True)
            if project.project_id == preferred_id:
                preferred_row = row
        self.project_list.blockSignals(False)
        if current_id is None and self.project_list.count():
            self.project_list.setCurrentRow(preferred_row if preferred_row is not None else 0)
        elif self.project_list.count() == 0:
            self._project = None
            self._sources = ()
            self._source_revision = None
            self._current_run_root = None
            self._current_paper_path = None
            self._current_export_paths = {}
            _set_feedback(self.selected_project_label, '尚未选择项目', 'neutral')
            self.problem_view.clear()
            self.source_list.clear()
            self.data_summary.clear()
            self.run_button.setEnabled(False)
            self.open_word_button.setEnabled(False)
            self.open_pdf_button.setEnabled(False)
            self.export_bundle_button.setEnabled(False)
            self.edit_project_button.setEnabled(False)
            self._set_project_page_state(False)
            if hasattr(self, 'template_view'):
                self.template_view.set_export_state(
                    has_paper=False,
                    status_text='尚未选择项目；请先新建或选择一个数模项目。',
                )
        self._refresh_delete_project_button()

    def _new_project(self):
        wizard = ProjectWizard(self.project_service, self, thread_pool=self.thread_pool)
        wizard.project_created.connect(lambda _project: self._load_projects())
        wizard.exec()

    def _detach_managed_panel_worker_if_switching(self, target_project_id: str):
        if self.run_panel.active_worker is None or self._active_run is None:
            return
        active_pid = getattr(self._active_run, 'project_id', None)
        if not active_pid or active_pid == target_project_id:
            return
        session = self._project_sessions.get(active_pid)
        if session is not None and session.worker is self.run_panel.active_worker:
            self.run_panel.detach_active_worker()

    def _select_project(self, *, failed_run_id=None, completed_only=False):
        items = self.project_list.selectedItems()
        if not items:
            return
        project = self.projects.get(items[0].data(Qt.ItemDataRole.UserRole))
        if project is None:
            self._show_error('\u9879\u76ee\u8bb0\u5f55\u5df2\u4e0d\u5b58\u5728\uff0c\u8bf7\u5237\u65b0\u5217\u8868\u3002')
            return
        if completed_only and self.run_panel.active_worker is not None:
            self._show_error('当前项目正在后台运行，请先暂停保存或等待完成后再查看历史运行。')
            return
        self._detach_managed_panel_worker_if_switching(project.project_id)
        for worker, _signals in tuple(self._project_load_workers.values()):
            worker.cancel()
        for worker, _signals in tuple(self._run_review_workers.values()):
            worker.cancel()
        for worker, _signals in tuple(self._artifact_review_workers.values()):
            worker.cancel()
        self._artifact_review_generation += 1
        self._run_review_generation += 1
        self._run_review_pending = False
        self._project_load_generation += 1
        token = self._project_load_generation
        self._project = project
        self._sources = ()
        self._source_revision = None
        self._current_run_root = None
        self._current_paper_path = None
        self._current_export_paths = {}
        try:
            self.run_memory.save_last_project_id(project.project_id)
        except OSError:
            pass
        self._set_project_page_state(True)
        _set_feedback(self.selected_project_label, f'活动项目：{project.title} · 正在读取', 'loading')
        self.problem_view.clear()
        self.source_list.blockSignals(True)
        self.source_list.clear()
        self.source_list.blockSignals(False)
        self.data_summary.setPlainText('正在读取题目与数据摘要…')
        self.run_button.setEnabled(False)
        self.open_word_button.setEnabled(False)
        self.open_word_button.setProperty('paperPath', '')
        self.open_pdf_button.setEnabled(False)
        self.export_bundle_button.setEnabled(False)
        self.artifact_list.clear()
        _set_feedback(self.qa_summary, '正在读取已保存的运行与成果…', 'loading')
        self.edit_project_button.setEnabled(False)
        project_root = self.paths.root / project.relative_path
        worker = FunctionWorker(lambda cancel, emit: self._read_project_snapshot(
            project, project_root, cancel, emit, failed_run_id=failed_run_id,
            completed_only=completed_only))
        signals = worker.signals
        self._project_load_workers[token] = (worker, signals)
        signals.succeeded.connect(lambda result, token=token: self._project_load_succeeded(token, result))
        signals.failed.connect(lambda message, token=token: self._project_load_failed(token, message))
        signals.finished.connect(lambda token=token: self._project_load_finished(token))
        self.thread_pool.start(worker)
        self._refresh_delete_project_button()
        self._refresh_parallel_indicators()
        self.project_selected.emit(project)

    def _project_load_succeeded(self, token, snapshot):
        if token != self._project_load_generation:
            return
        (project_root, sources, problem, summary, revision, saved_state, saved_error,
         failed_run_id, completed_only) = snapshot
        try:
            self.template_view.set_project_root(project_root)
            self._sources = sources
            self._source_revision = revision
            self.source_list.blockSignals(True)
            self.source_list.clear()
            for source in sources:
                file_path = project_root / source.relative_path
                kind_label = {
                    'problem': '竞赛题目',
                    'docx_data': 'DOCX 数据',
                    'docx': 'Word 模板',
                    'csv': 'CSV 数据',
                    'xlsx': 'Excel 数据',
                }.get(source.kind, source.kind.upper())
                display_name = Path(source.relative_path).name
                item = QListWidgetItem(f'{kind_label}  {display_name}')
                item.setToolTip(source.relative_path)
                item.setData(Qt.ItemDataRole.UserRole, source.source_id)
                item.setData(Qt.ItemDataRole.UserRole + 1, str(file_path))
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                if source.kind == 'problem':
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                self.source_list.addItem(item)
            self.problem_view.setPlainText(problem)
            self.data_summary.setPlainText(summary)
            _set_feedback(self.selected_project_label, f'活动项目：{self._project.title} · 已就绪', 'success')
            templates = [item for item in sources if item.kind == 'docx']
            if templates:
                self.template_view.set_template_path(project_root / templates[0].relative_path)
            else:
                self.template_view.set_builtin_standard()
            self._set_run_enabled(bool(sources) and not self._run_review_pending)
            self._refresh_edit_project_button()
            live_session = self._project_sessions.get(self._project.project_id)
            if live_session is not None and live_session.is_running and not completed_only:
                self._attach_session_to_panel(live_session)
                _set_feedback(
                    self.qa_summary,
                    f'该项目正在后台运行（已完成 {live_session.completed_stages}/{len(WORKFLOW_STAGES)} 阶段），'
                    '可切换至其他项目并行处理。',
                    'loading',
                )
            else:
                self._apply_saved_run(saved_state, saved_error, failed_run_id, completed_only)
        except (OSError, ValueError, TypeError) as exc:
            self._project_load_failed(token, str(exc))
        finally:
            self.source_list.blockSignals(False)

    def _project_load_failed(self, token, message):
        if token != self._project_load_generation:
            return
        self._sources = ()
        self._source_revision = None
        self.run_button.setEnabled(False)
        self.edit_project_button.setEnabled(False)
        _set_feedback(self.qa_summary, '当前项目未能完成读取。', 'error')
        self.data_summary.setPlainText(f'\u8f93\u5165\u6e05\u5355\u65e0\u6cd5\u9a8c\u8bc1\uff1a{str(message)[:1000]}')
        if self._project is not None:
            _set_feedback(self.selected_project_label, f'{self._project.title} \uff08\u8f93\u5165\u68c0\u67e5\u5931\u8d25\uff09', 'error')

    def _project_load_finished(self, token):
        entry = self._project_load_workers.pop(token, None)
        if entry is not None:
            _worker, signals = entry
            signals.deleteLater()
        self._refresh_delete_project_button()

    def _delete_selected_project(self):
        items = self.project_list.selectedItems()
        if not items:
            return
        project_id = items[0].data(Qt.ItemDataRole.UserRole)
        project = self.projects.get(project_id)
        if project is None:
            self._show_error('项目记录已不存在，请刷新列表后重试。')
            self._load_projects()
            return
        if self._project_delete_block_reason(project_id):
            self._show_error(self._project_delete_block_reason(project_id))
            self._refresh_delete_project_button()
            return

        if not self._confirm_project_deletion(project):
            return

        self._project_delete_generation += 1
        token = self._project_delete_generation
        worker = FunctionWorker(lambda _cancel, _emit: self.project_service.delete(project_id))
        signals = worker.signals
        self._project_delete_workers[token] = (worker, signals, project_id)
        signals.succeeded.connect(
            lambda deleted, token=token: self._project_delete_succeeded(token, deleted),
        )
        signals.failed.connect(
            lambda message, token=token: self._project_delete_failed(token, message),
        )
        signals.finished.connect(lambda token=token: self._project_delete_finished(token))
        self.delete_project_button.setText('正在删除项目…')
        self.project_list.setEnabled(False)
        self.new_project_button.setEnabled(False)
        if self._project is not None and self._project.project_id == project_id:
            self._set_run_enabled(False)
            self.edit_project_button.setEnabled(False)
        if self._active_run is not None and self._active_run.project_id == project_id:
            self._run_controls_locked_project_id = project_id
            self.run_panel.set_run_controls_locked(True)
        self.thread_pool.start(worker)
        self._refresh_delete_project_button()

    def _confirm_project_deletion(self, project):
        confirmation = QMessageBox(self)
        confirmation.setWindowTitle('确认删除项目')
        confirmation.setText(f'确定永久删除项目“{project.title}”吗？')
        confirmation.setInformativeText(
            '这会删除应用数据目录中的项目副本，包括导入的题目和数据、运行记录及生成产物。'
            '项目目录外的原始选中文件会保留；位于项目目录内的文件会随目录删除。此操作无法撤销。',
        )
        confirmation.setIcon(QMessageBox.Icon.Warning)
        confirmation.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        confirmation.button(QMessageBox.StandardButton.Yes).setText('删除项目')
        confirmation.button(QMessageBox.StandardButton.No).setText('取消')
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        return confirmation.exec() == QMessageBox.StandardButton.Yes

    def _project_delete_block_reason(self, project_id):
        if self._project_delete_workers:
            return '另一个项目正在删除，请等待完成后重试。'
        session = self._project_sessions.get(project_id)
        if session is not None and session.is_running:
            return '该项目仍在后台运行；请先暂停保存或取消运行后再删除。'
        if (self._active_run is not None and getattr(self._active_run, 'project_id', None) == project_id
                and (self.run_panel.active_worker is not None
                     or self.run_panel.current_status in
                     (RunStatus.CREATED, RunStatus.RUNNING))):
            return '该项目仍有任务正在启动或运行；请先结束或取消运行后再删除。'
        if (self._project_load_workers or self._run_review_workers
                or self._artifact_review_workers or self._run_review_pending):
            return '该项目正在读取或检查，请等待操作完成后再删除。'
        return ''

    def _project_is_being_deleted(self, project_id):
        return any(entry[2] == project_id for entry in self._project_delete_workers.values())

    def _set_run_enabled(self, enabled):
        if (self._project is not None
                and self._project_is_being_deleted(self._project.project_id)):
            enabled = False
        self.run_button.setEnabled(bool(enabled))

    def _refresh_delete_project_button(self):
        if self._window_closing or not hasattr(self, 'delete_project_button'):
            return
        items = self.project_list.selectedItems()
        if not items:
            self.delete_project_button.setEnabled(False)
            self.delete_project_button.setToolTip('先选择要删除的项目。')
            return
        project_id = items[0].data(Qt.ItemDataRole.UserRole)
        reason = self._project_delete_block_reason(project_id)
        exists = self.projects.get(project_id) is not None
        self.delete_project_button.setEnabled(exists and not reason)
        self.delete_project_button.setToolTip(reason or '删除所选项目及应用目录中的副本。')

    def _project_delete_succeeded(self, token, deleted):
        if token != self._project_delete_generation or deleted is None:
            return
        self._clear_deleted_project_state(deleted.project_id)
        self.delete_project_button.setText('删除选中项目')
        self._load_projects()

    def _project_delete_failed(self, token, message):
        if token != self._project_delete_generation:
            return
        entry = self._project_delete_workers.get(token)
        project_id = entry[2] if entry is not None else None
        if project_id is not None:
            try:
                record_exists = self.projects.get(project_id) is not None
            except Exception as lookup_error:
                self.delete_project_button.setText('删除选中项目')
                self._show_error(
                    f'删除操作返回错误，且无法确认项目记录状态：{str(lookup_error)[:500]}；'
                    f'原错误：{str(message)[:500]}',
                )
                return
            if not record_exists:
                self._clear_deleted_project_state(project_id)
                self.delete_project_button.setText('删除选中项目')
                self._load_projects()
                self._show_error(
                    f'项目已从列表删除，但临时文件清理失败。请检查残留目录：{str(message)[:1000]}',
                )
                return
        self.delete_project_button.setText('删除选中项目')
        self._load_projects()
        self._show_error(f'删除项目失败：{str(message)[:1000]}')

    def _clear_deleted_project_state(self, project_id):
        self._project_sessions.pop(project_id, None)
        try:
            self.run_memory.remove_project(project_id)
        except OSError:
            pass
        self._refresh_parallel_indicators()
        if self._project is None or self._project.project_id != project_id:
            return
        self._project = None
        self._sources = ()
        self._source_revision = None
        self._current_run_root = None
        self._current_paper_path = None
        self._current_export_paths = {}
        self.problem_view.clear()
        self.source_list.clear()
        self.data_summary.clear()
        self.artifact_list.clear()
        self.open_word_button.setEnabled(False)
        self.open_word_button.setProperty('paperPath', '')
        self.open_pdf_button.setEnabled(False)
        self.export_bundle_button.setEnabled(False)
        self.edit_project_button.setEnabled(False)
        self.run_button.setEnabled(False)
        self._set_project_page_state(False)
        _set_feedback(self.selected_project_label, '尚未选择项目', 'neutral')
        run_belongs_to_project = (
            self._active_run is not None and self._active_run.project_id == project_id
        )
        if run_belongs_to_project:
            self._active_run = None
            self.run_panel.set_run_id('')
            self.run_panel.stage_list.clear()
            self.run_panel.event_view.clear()
            self.run_panel.set_run_state(RunStatus.CANCELLED, '关联项目已删除。')

    def _project_delete_finished(self, token):
        entry = self._project_delete_workers.pop(token, None)
        if entry is not None:
            _worker, signals, project_id = entry
            signals.deleteLater()
            if self._run_controls_locked_project_id == project_id:
                self.run_panel.set_run_controls_locked(False)
                self._run_controls_locked_project_id = None
        self.project_list.setEnabled(True)
        self.new_project_button.setEnabled(True)
        self.delete_project_button.setText('删除选中项目')
        self._set_run_enabled(self._project is not None and bool(self._sources)
                              and not self._run_review_pending)
        self._refresh_edit_project_button()
        self._refresh_delete_project_button()

    def _read_project_snapshot(self, project, project_root, cancel_event, emit_event, *,
                               failed_run_id=None, completed_only=False):
        project_id = project.project_id
        project_root = validate_managed_path(project_root)
        if not project_root.is_dir():
            raise ValueError('\u9879\u76ee\u76ee\u5f55\u4e0d\u5b58\u5728\u3002')
        emit_event('\u5f00\u59cb\u8bfb\u53d6\u548c\u6821\u9a8c\u9879\u76ee\u8f93\u5165\u3002')
        sources = self._load_sources(project_id, project_root, cancel_event=cancel_event,
                                     emit_event=emit_event)
        self._raise_if_cancelled(cancel_event)
        problem_source = next((item for item in sources if item.kind == 'problem'), None)
        if problem_source is None:
            raise ValueError('\u9879\u76ee\u7f3a\u5c11\u9898\u76ee\u6587\u672c\u8f93\u5165\u3002')
        problem = self._read_small_text(
            project_root / problem_source.relative_path, MAX_PROBLEM_TEXT_BYTES)
        summary = self._load_data_summary(project_root, cancel_event=cancel_event)
        revisions = set()
        for source in sources:
            match = re.search(r'(?:problem|source-[0-9]{4})-v([0-9]{4})\.', source.relative_path)
            if match is not None:
                revisions.add(int(match.group(1)))
        if len(revisions) != 1:
            raise ValueError('项目输入版本不一致，请重新读取项目。')
        saved_state, saved_error = self._read_saved_run(
            project, cancel_event, failed_run_id, completed_only=completed_only)
        return (project_root, sources, problem, summary, revisions.pop(),
                saved_state, saved_error, failed_run_id, completed_only)

    def _read_saved_run(self, project, cancel_event, run_id=None, *, completed_only=False):
        """Read the best saved run checkpoint referenced by memory or the project index."""
        try:
            if run_id is not None:
                run = self.runs.get(run_id)
                if run is None or run.project_id != project.project_id or not run.checkpoint_sha256:
                    return None, ''
            else:
                list_runs = getattr(self.runs, 'list_for_project', None)
                runs = list_runs(project.project_id) if callable(list_runs) else ()
                memory_record = None if completed_only else self.run_memory.load_project(project.project_id)
                preferred_id = memory_record.run_id if memory_record is not None else None
                candidates = []
                preferred_candidate = None
                for record in runs:
                    self._raise_if_cancelled(cancel_event)
                    if record.project_id != project.project_id or not record.checkpoint_sha256:
                        continue
                    if completed_only and record.status is not RunStatus.COMPLETED:
                        continue
                    root = validate_managed_path(self.paths.root / project.relative_path / record.relative_path)
                    try:
                        stamp = root.stat()
                    except FileNotFoundError:
                        continue
                    created = getattr(stamp, 'st_birthtime_ns', stamp.st_ctime_ns)
                    entry = (created, record.run_id, record)
                    candidates.append(entry)
                    if preferred_id and record.run_id == preferred_id:
                        preferred_candidate = entry
                if preferred_candidate is not None and preferred_candidate[2].status in (
                        RunStatus.PAUSED, RunStatus.RUNNING):
                    run = preferred_candidate[2]
                else:
                    run = max(candidates)[2] if candidates else None
            self._raise_if_cancelled(cancel_event)
            if run is None:
                return None, ''
            layout = RunArtifactLayout(self.paths, project, run)
            state = CheckpointStore(layout, self.runs).recover(run)
            self._raise_if_cancelled(cancel_event)
            return state, ''
        except InterruptedError:
            raise
        except (OSError, TypeError, ValueError, RuntimeError) as exc:
            return None, str(exc)[:500]

    def _apply_saved_run(self, state, error, failed_run_id, completed_only):
        # Preserve an unmanaged worker (e.g. a unit test directly driving run_panel).
        active_pid = getattr(self._active_run, 'project_id', None)
        active_managed = active_pid in self._project_sessions if active_pid else False
        if (self.run_panel.active_worker is not None and not active_managed
                and (failed_run_id != self.run_panel.run_id
                     or self.run_panel.current_status is not RunStatus.FAILED)):
            return
        local_run = (
            self._active_run is not None
            and self._project is not None
            and getattr(self._active_run, 'project_id', None) == self._project.project_id
            and self.run_panel.current_status in (
                RunStatus.CREATED, RunStatus.RUNNING, RunStatus.PAUSED,
            )
            and (self.run_panel.active_worker is not None or not completed_only)
        )
        if local_run and (state is None or state.run_id != self._active_run.run_id):
            if not completed_only:
                _set_feedback(self.qa_summary, '当前项目正在处理另一次运行。', 'neutral')
                return
            local_run = False
        message = self.run_panel.status_label.text()
        busy = message.startswith('运行失败：此运行正在其他窗口处理。')
        if failed_run_id is not None and (state is None or state.status is RunStatus.RUNNING and not busy):
            _set_feedback(self.qa_summary, message, 'error')
            return
        if not local_run:
            self._active_run = None
        if state is None:
            self.run_panel.clear_saved_run()
            self.run_panel.set_provider(self.settings_view.selected_status.provider)
            self._sync_export_ui(None, None)
            empty = (
                '当前项目暂无已完成的论文运行。'
                if completed_only
                else '当前项目尚未开始运行，勾选数据后点击「审核本次运行范围…」即可开始。'
            )
            _set_feedback(self.qa_summary,
                          f'无法读取已保存的运行：{error}' if error else empty,
                          'error' if error else 'neutral')
            return
        if (not local_run
                and state.next_stage is not None
                and state.status in (
                    RunStatus.PAUSED, RunStatus.RUNNING, RunStatus.CANCELLED, RunStatus.FAILED,
                )):
            self._show_saved_resumable_run(state)
        else:
            memory_record = self.run_memory.load_project(self._project.project_id) if self._project else None
            recent = memory_record.recent_events if memory_record and memory_record.run_id == state.run_id else ()
            self.run_panel.show_saved_run(state, read_only=not local_run, recent_events=recent)
        self._run_succeeded(state)

    def _show_saved_resumable_run(self, state):
        """Restore any paused, interrupted, or stopped run so it can resume seamlessly."""
        project = self._project
        if project is None:
            self.run_panel.show_saved_run(state)
            return
        run = self.runs.get(state.run_id)
        if run is None:
            self.run_panel.show_saved_run(state)
            return
        sources = tuple(self._sources)
        memory_record = self.run_memory.load_project(project.project_id)
        if memory_record is not None and memory_record.selected_source_ids:
            valid_ids = {s.source_id for s in sources}
            selected_ids = tuple(sid for sid in memory_record.selected_source_ids if sid in valid_ids)
        else:
            selected_ids = ()
        if not selected_ids:
            if state.status is RunStatus.PAUSED and state.next_stage is Stage.DOCX_QA:
                selected_ids = tuple(source.source_id for source in sources if source.kind in ('problem', 'docx'))
            else:
                selected_ids = tuple(source.source_id for source in sources)
        recent = memory_record.recent_events if memory_record and memory_record.run_id == state.run_id else ()
        pause_event = threading.Event()
        project_root = validate_managed_path(self.paths.root / project.relative_path)
        can_direct_resume = state.status is RunStatus.PAUSED
        expected_stage = Stage.DOCX_QA if (can_direct_resume and state.next_stage is Stage.DOCX_QA) else None

        def _prepare_session_for_resume(target_run, emit):
            engine = self._engine_for_session(target_run)
            deepseek_client = None
            if target_run.provider is Provider.DEEPSEEK:
                deepseek_client = self._provider_client_for_engine(engine, Provider.DEEPSEEK)
                authorize = getattr(deepseek_client, 'authorize_chargeable_requests', None)
                is_authorized = getattr(deepseek_client, '_is_authorized', None)
                already_ok = callable(is_authorized) and is_authorized(target_run.run_id)
                if not already_ok and callable(authorize):
                    pref = None
                    try:
                        pref = self.deepseek_model_preferences.load()
                    except DeepSeekModelPreferenceError:
                        pref = None
                    if pref is None:
                        authorize(target_run.run_id)
                    else:
                        authorize(target_run.run_id, preference=pref)
                    self._deepseek_consents[target_run.run_id] = deepseek_client
                    self._deepseek_consent_run_id = target_run.run_id
            elif target_run.provider is Provider.CODEX:
                codex_client = self._provider_client_for_engine(engine, Provider.CODEX)
                prep = getattr(codex_client, 'prepare_selected_scope', None)
                if callable(prep):
                    selected_set = set(selected_ids)
                    selected_sources = tuple(s for s in sources if s.source_id in selected_set)
                    readable = tuple(project_root / s.relative_path for s in selected_sources)
                    output_root = validate_managed_path(project_root / target_run.relative_path)
                    ok, msg, errs = prep(project, target_run, readable, output_root, selected_sources)
                    if not ok:
                        detail = '；'.join(errs) if errs else msg
                        raise RuntimeError(f'Codex 范围复检未通过：{detail}')
                    emit('Codex 本机文件范围复检已通过。')
            elif target_run.provider is Provider.AGY:
                agy_client = self._provider_client_for_engine(engine, Provider.AGY)
                prep = getattr(agy_client, 'prepare_selected_scope', None)
                if callable(prep):
                    selected_set = set(selected_ids)
                    selected_sources = tuple(s for s in sources if s.source_id in selected_set)
                    readable = tuple(project_root / s.relative_path for s in selected_sources)
                    output_root = validate_managed_path(project_root / target_run.relative_path)
                    ok, msg, errs = prep(project, target_run, readable, output_root, selected_sources)
                    if not ok:
                        detail = '；'.join(errs) if errs else msg
                        raise RuntimeError(f'AGY 范围复检未通过：{detail}')
                    emit('AGY 本机文件范围复检已通过。')
            return engine, deepseek_client

        def _revoke_if_needed(deepseek_client, target_run_id, result_state):
            if deepseek_client is None:
                return
            status = result_state if isinstance(result_state, RunStatus) else getattr(result_state, 'status', None)
            try:
                status = RunStatus(status)
            except (TypeError, ValueError):
                status = None
            if status is not RunStatus.PAUSED:
                revoke = getattr(deepseek_client, 'revoke_chargeable_requests', None)
                if callable(revoke):
                    try:
                        revoke(target_run_id)
                    except Exception:
                        pass
                self._deepseek_consents.pop(target_run_id, None)
                if self._deepseek_consent_run_id == target_run_id:
                    self._deepseek_consent_run_id = None

        def resume(cancel, emit):
            pause_event.clear()
            reporter = self.run_panel.progress_reporter
            if can_direct_resume:
                engine, ds_client = _prepare_session_for_resume(run, emit)
                try:
                    emit('正在从已保存的断点检查点接续运行…')
                    kwargs = {'cancel_event': cancel, 'progress': reporter}
                    if expected_stage is not None:
                        kwargs['expected_stage'] = expected_stage
                    if self._supports_kwarg(engine.resume, 'pause_event'):
                        kwargs['pause_event'] = pause_event
                    result = engine.resume(state.run_id, sources, selected_ids, **kwargs)
                    _revoke_if_needed(ds_client, run.run_id, result)
                    return result
                except Exception:
                    _revoke_if_needed(ds_client, run.run_id, RunStatus.FAILED)
                    raise
            else:
                new_run_id = uuid4().hex
                new_run = Run(
                    new_run_id, project.project_id, state.provider,
                    RunStatus.CREATED, f'90_runs/{new_run_id}',
                )
                engine, ds_client = _prepare_session_for_resume(new_run, emit)
                continue_reporter = RunProgressReporter(
                    new_run.run_id, self.run_panel.progress_event_received.emit,
                )
                try:
                    emit(f'正在继承上次已完成阶段并从「{_STAGE_TEXT.get(state.next_stage.value, state.next_stage.value)}」接续运行…')
                    result = engine.continue_from_checkpoint(
                        state.run_id, new_run, sources, selected_ids,
                        cancel_event=cancel, pause_event=pause_event,
                        progress=continue_reporter,
                    )
                    _revoke_if_needed(ds_client, new_run.run_id, result)
                    return result
                except Exception:
                    _revoke_if_needed(ds_client, new_run.run_id, RunStatus.FAILED)
                    raise

        cancel_op = None
        if can_direct_resume:
            def cancel(_cancel, emit):
                emit('正在取消已暂停的运行。')
                return self.workflow.cancel(state.run_id, progress=self.run_panel.progress_reporter)
            cancel_op = cancel

        def pause_op():
            pause_event.set()
            if self.run_panel.active_worker is not None:
                self.run_panel.active_worker.cancel()

        session = _ProjectRunSession(
            project_id=project.project_id,
            project_title=project.title,
            run=run,
            pause_event=pause_event,
            latest_state=state,
            status=state.status,
            event_lines=list(recent),
            resume_operation=resume,
            cancel_operation=cancel_op,
            pause_operation=pause_op,
            selected_source_ids=selected_ids,
        )
        self._project_sessions[project.project_id] = session
        self._active_run = run
        self.run_panel.show_saved_run(
            state,
            read_only=False,
            resume_operation=resume,
            cancel_operation=cancel_op,
            pause_operation=pause_op,
            recent_events=recent,
        )
        self._refresh_parallel_indicators()

    def _show_saved_word_qa(self, state):
        self._show_saved_resumable_run(state)

    def _load_sources(self, project_id: str, project_root: Path, *, cancel_event=None,
                      emit_event=None) -> tuple[SourceFile, ...]:
        _revision, _manifest, value = latest_manifest(project_root)
        records = []
        for index, item in enumerate(value['sources'], start=1):
            self._raise_if_cancelled(cancel_event)
            if not isinstance(item, dict) or not isinstance(item.get('record'), dict):
                raise ValueError('\u9879\u76ee\u8f93\u5165\u6e05\u5355\u8bb0\u5f55\u65e0\u6548\u3002')
            source = SourceFile(**item['record'])
            if source.project_id != project_id:
                raise ValueError('\u8f93\u5165\u8bb0\u5f55\u4e0e\u5f53\u524d\u9879\u76ee\u4e0d\u5339\u914d\u3002')
            file_path = validate_managed_path(project_root / source.relative_path)
            if (not file_path.is_relative_to(project_root) or not file_path.is_file()
                    or file_path.stat().st_size != source.size_bytes
                    or source.size_bytes > _MAX_SOURCE_BYTES):
                raise ValueError('\u9879\u76ee\u8f93\u5165\u526f\u672c\u5927\u5c0f\u6216\u6587\u4ef6\u72b6\u6001\u5df2\u53d8\u5316\u3002')
            digest = hashlib.sha256()
            with file_path.open('rb') as stream:
                chunk = stream.read(128 * 1024)
                while chunk:
                    self._raise_if_cancelled(cancel_event)
                    digest.update(chunk)
                    chunk = stream.read(128 * 1024)
            if digest.hexdigest() != source.sha256:
                raise ValueError('\u9879\u76ee\u8f93\u5165\u526f\u672c\u54c8\u5e0c\u6821\u9a8c\u5931\u8d25\uff0c\u5df2\u7981\u6b62\u8fd0\u884c\u3002')
            records.append(source)
            if emit_event is not None:
                emit_event(f'\u5df2\u6821\u9a8c\u8f93\u5165 {index}/{len(value["sources"])}\u3002')
        if not records or not any(item.kind == 'problem' for item in records):
            raise ValueError('\u9879\u76ee\u7f3a\u5c11\u9898\u76ee\u6587\u672c\u8f93\u5165\u3002')
        return tuple(records)

    @staticmethod
    def _raise_if_cancelled(cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError('\u9879\u76ee\u5df2\u5207\u6362\uff0c\u5df2\u505c\u6b62\u5f53\u524d\u6587\u4ef6\u6821\u9a8c\u3002')

    @staticmethod
    def _read_small_text(path: Path, limit: int) -> str:
        if path.stat().st_size > limit:
            raise ValueError('题目文本超过 1 MiB 上限。')
        return path.read_text(encoding='utf-8')

    @staticmethod
    def _load_data_summary(project_root: Path, cancel_event=None) -> str:
        summaries = []
        revision, _manifest_path, manifest = latest_manifest(project_root)
        analysis = validate_managed_path(project_root / '10_analysis')
        if not analysis.is_dir():
            return '当前项目没有数据摘要。'
        profile_names = []
        version_suffix = '' if revision == 1 else f'-v{revision:04d}'
        for item in manifest['sources']:
            record = item.get('record') if isinstance(item, dict) else None
            if not isinstance(record, dict) or record.get('kind') not in ('csv', 'xlsx', 'docx_data'):
                continue
            source = SourceFile(**record)
            match = re.fullmatch(r'00_inputs/source-([0-9]{4})-v([0-9]{4})\.[a-z0-9]+',
                                 source.relative_path)
            if match is None or int(match.group(2)) != revision:
                raise ValueError('当前数据摘要与输入版本不匹配。')
            profile_names.append(f'source-{match.group(1)}{version_suffix}-profile.json')
        for name in profile_names:
            MainWindow._raise_if_cancelled(cancel_event)
            path = validate_managed_path(analysis / name)
            if not path.is_relative_to(project_root):
                raise ValueError('\u6570\u636e\u6458\u8981\u8d85\u51fa\u9879\u76ee\u76ee\u5f55\u3002')
            if not path.is_file() or path.stat().st_size > _MAX_PROFILE_BYTES:
                raise ValueError('数据摘要缺失或超过 1 MiB 上限。')
            value = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(value, dict):
                raise ValueError('数据摘要格式无效。')
            if value.get('kind') == 'docx_data':
                summaries.append(
                    f"{path.name}：DOCX，{value.get('paragraph_count', '?')} 段文字，"
                    f"{value.get('table_count', '?')} 个表格，{value.get('character_count', '?')} 字符"
                )
            else:
                summaries.append(f"{path.name}：{value.get('row_count', '?')} 行，{len(value.get('columns', []))} 列")
        return '\n'.join(summaries) if summaries else '未添加数据附件，将根据题目内容开展建模。'

    def _can_edit_project(self) -> bool:
        if (self._project is None or not self._sources or self._source_revision is None
                or self._run_review_pending
                or self._project_is_being_deleted(self._project.project_id)):
            return False
        list_runs = getattr(self.runs, 'list_for_project', None)
        if not callable(list_runs):
            return True
        try:
            return not any(run.status in (RunStatus.CREATED, RunStatus.RUNNING, RunStatus.PAUSED)
                           for run in list_runs(self._project.project_id))
        except Exception:
            return False

    def _refresh_edit_project_button(self):
        if hasattr(self, 'edit_project_button'):
            self.edit_project_button.setEnabled(self._can_edit_project())

    def _edit_project(self):
        if not self._can_edit_project():
            self._refresh_edit_project_button()
            self._show_error('当前项目尚未完成输入校验，或有等待、运行中、暂停的运行记录；请先结束该运行后再编辑。')
            return
        project_root = self.paths.root / self._project.relative_path
        try:
            problem_source = next(item for item in self._sources if item.kind == 'problem')
            problem = self._read_small_text(
                project_root / problem_source.relative_path, MAX_PROBLEM_TEXT_BYTES)
            dialog = ProjectEditorDialog(
                self.project_service, self._project, project_root, self._sources, problem,
                revision=self._source_revision, thread_pool=self.thread_pool, parent=self,
            )
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self._select_project()
        except (OSError, StopIteration, TypeError, ValueError) as exc:
            self._show_error(f'无法打开项目编辑器：{str(exc)[:1000]}')

    def _selection_changed(self, *_):
        if self._project is not None and self._sources:
            selected_ids = set(self._selected_sources()[1])
            selected_templates = tuple(
                source for source in self._sources
                if source.kind == 'docx' and source.source_id in selected_ids
            )
            project_root = validate_managed_path(self.paths.root / self._project.relative_path)
            if len(selected_templates) == 1:
                candidate = project_root / selected_templates[0].relative_path
                if self.template_view.template_path != candidate:
                    self.template_view.set_template_path(candidate)
            elif not selected_templates and self.template_view.template_path is not None:
                self.template_view.set_builtin_standard()
        self._set_run_enabled(self._project is not None and bool(self._sources)
                              and not self._run_review_pending)

    def _selected_sources(self):
        selected_ids = []
        readable = []
        for row in range(self.source_list.count()):
            item = self.source_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == next(
                    (source.source_id for source in self._sources if source.kind == 'problem'), None):
                chosen = True
            else:
                chosen = item.checkState() == Qt.CheckState.Checked
            if chosen:
                selected_ids.append(item.data(Qt.ItemDataRole.UserRole))
                readable.append(Path(item.data(Qt.ItemDataRole.UserRole + 1)))
        return tuple(readable), tuple(selected_ids)

    def _review_run(self):
        if (self._project is None or self._run_review_pending
                or self._project_is_being_deleted(self._project.project_id)):
            return
        readable, selected_ids = self._selected_sources()
        if not readable or not selected_ids:
            self._show_error('\u8bf7\u9009\u62e9\u81f3\u5c11\u4e00\u4e2a\u53ef\u8bfb\u8f93\u5165\u6587\u4ef6\u3002')
            return
        provider_status = self.settings_view.selected_status
        deepseek_model_preference = None
        if provider_status.provider is Provider.DEEPSEEK:
            try:
                deepseek_model_preference = self.deepseek_model_preferences.load()
                if deepseek_model_preference is None:
                    deepseek_model_preference = DeepSeekModelPreference(
                        DEFAULT_DEEPSEEK_MODEL, DEFAULT_DEEPSEEK_EFFORT,
                    )
            except DeepSeekModelPreferenceError:
                provider_status = ProviderStatus(
                    Provider.DEEPSEEK, None, None, False,
                    UnavailableReason.EVIDENCE_UNVERIFIED,
                    'DeepSeek 模型设置文件无效；本次运行已阻止。',
                    DeepSeekApiClient.capabilities(), False,
                )
        run_id = uuid4().hex
        run = Run(run_id, self._project.project_id, provider_status.provider,
                  RunStatus.CREATED, f'90_runs/{run_id}')
        project = self._project
        self._run_review_generation += 1
        token = self._run_review_generation
        self._run_review_pending = True
        self.run_button.setEnabled(False)
        self._refresh_edit_project_button()
        self._refresh_delete_project_button()
        _set_feedback(self.qa_summary, '\u6b63\u5728\u540e\u53f0\u68c0\u67e5\u672c\u6b21\u6587\u4ef6\u8303\u56f4\u2026', 'loading')
        selected = set(selected_ids)
        selected_sources = tuple(source for source in self._sources if source.source_id in selected)
        worker = FunctionWorker(lambda cancel, emit: self._prepare_run_review(
            project, run, readable, selected_ids, provider_status, cancel, emit,
            selected_sources, deepseek_model_preference))
        signals = worker.signals
        self._run_review_workers[token] = (worker, signals)
        signals.succeeded.connect(lambda result, token=token: self._run_review_ready(token, result))
        signals.failed.connect(lambda message, token=token: self._run_review_failed(token, message))
        signals.finished.connect(lambda token=token: self._run_review_finished(token))
        self.thread_pool.start(worker)
        self._refresh_delete_project_button()

    def _verify_deepseek_scope(self, project, run, readable, planned_output):
        try:
            project_root = validate_managed_path(self.paths.root / project.relative_path)
            output_root = validate_managed_path(Path(planned_output))
            expected_output = validate_managed_path(project_root / run.relative_path)
            if output_root != expected_output or not output_root.is_relative_to(project_root):
                raise ValueError('输出目录超出本项目范围。')
            if not readable:
                raise ValueError('没有明确选择可读输入。')
            for candidate in readable:
                path = validate_managed_path(Path(candidate))
                if path == project_root or not path.is_relative_to(project_root) or not path.is_file():
                    raise ValueError('输入文件超出本项目范围或不可读。')
        except (OSError, TypeError, ValueError):
            return False, '本机文件范围检查未通过，DeepSeek 请求已阻止。', (
                '输入或输出路径未通过 F: 项目目录校验。',
            )
        return True, (
            'DeepSeek 仅接收审核页列出的文本；没有文件附件、工具调用或本机文件访问权限。'
        ), ()

    def _prepare_run_review(self, project, run, readable, selected_ids, provider_status,
                            cancel_event, emit_event, selected_sources=(),
                            deepseek_model_preference=None):
        self._raise_if_cancelled(cancel_event)
        project_root = validate_managed_path(self.paths.root / project.relative_path)
        planned_output = validate_managed_path(project_root / run.relative_path)
        review_status = provider_status
        scope_verified = False
        scope_message = '\u5c1a\u672a\u5b8c\u6210\u672c\u6b21\u53ef\u4fe1\u9694\u79bb\u4e0e\u6587\u4ef6\u8303\u56f4\u9884\u68c0\u3002'
        scope_errors = ()
        scope_verifier = self.scope_verifier
        codex_scope_verifier = None
        agy_scope_verifier = None
        if run.provider is Provider.CODEX:
            probe = getattr(self.codex_probe, 'probe', None)
            try:
                if not callable(probe):
                    raise RuntimeError('Codex 本机策略探测接口不可用。')
                fresh_status = probe(Provider.CODEX, cancel_event=cancel_event)
                if (not isinstance(fresh_status, ProviderStatus)
                        or fresh_status.provider is not Provider.CODEX):
                    raise RuntimeError('Codex 本机策略探测未返回可信状态。')
                review_status = fresh_status
            except Exception:
                self._raise_if_cancelled(cancel_event)
                review_status = ProviderStatus(
                    Provider.CODEX, None, None, False, UnavailableReason.EVIDENCE_UNVERIFIED,
                    '本次 Codex 本机策略预检未完成，自动运行保持关闭。',
                    AdapterCapabilities(), False,
                )
            codex_scope_verifier = getattr(self.codex_probe, 'prepare_selected_scope', None)
        elif run.provider is Provider.AGY:
            probe = getattr(self.agy_probe, 'probe', None)
            try:
                if not callable(probe):
                    raise RuntimeError('AGY 本机探测接口不可用。')
                fresh_status = probe(Provider.AGY, cancel_event=cancel_event)
                if (not isinstance(fresh_status, ProviderStatus)
                        or fresh_status.provider is not Provider.AGY):
                    raise RuntimeError('AGY 本机探测未返回有效状态。')
                review_status = fresh_status
            except Exception:
                self._raise_if_cancelled(cancel_event)
                review_status = ProviderStatus(
                    Provider.AGY, None, None, False, UnavailableReason.EVIDENCE_UNVERIFIED,
                    '本次 AGY 本机探测未完成，自动运行保持关闭。',
                    AdapterCapabilities(), False,
                )
            agy_scope_verifier = getattr(self.agy_probe, 'prepare_selected_scope', None)
        elif scope_verifier is None and run.provider is Provider.DEEPSEEK:
            scope_verifier = self._verify_deepseek_scope

        checks = []
        if run.provider is Provider.CODEX:
            if scope_verifier is not None:
                checks.append(scope_verifier)
            if callable(codex_scope_verifier):
                checks.append(lambda p, r, inputs, output: codex_scope_verifier(
                    p, r, inputs, output, selected_sources, cancel_event=cancel_event))
            if not checks:
                scope_message = 'Codex 本次所选文件未通过受控范围登记；自动运行保持关闭。'
                scope_errors = ('缺少 Codex 所选范围验证器。',)
        elif run.provider is Provider.AGY:
            if scope_verifier is not None:
                checks.append(scope_verifier)
            if callable(agy_scope_verifier):
                checks.append(lambda p, r, inputs, output: agy_scope_verifier(
                    p, r, inputs, output, selected_sources, cancel_event=cancel_event))
            if not checks:
                scope_message = 'AGY 本次所选文件未通过受控范围登记；自动运行保持关闭。'
                scope_errors = ('缺少 AGY 所选范围验证器。',)
        elif scope_verifier is not None:
            checks.append(scope_verifier)

        if checks:
            check_messages = []
            check_errors = []
            check_results = []
            for check in checks:
                try:
                    verified = check(project, run, readable, planned_output)
                    if not isinstance(verified, (tuple, list)) or len(verified) != 3:
                        raise ValueError('范围检查结果格式无效。')
                    passed, message, errors = verified
                    if type(passed) is not bool or not isinstance(message, str):
                        raise ValueError('范围检查结果类型无效。')
                    check_results.append(passed)
                    check_messages.append(message)
                    if not isinstance(errors, (tuple, list)):
                        raise ValueError('范围检查错误列表无效。')
                    check_errors.extend(str(error)[:500] for error in errors)
                except Exception as exc:
                    check_results.append(False)
                    check_messages.append('本次所选文件范围检查未完成。')
                    check_errors.append(f'范围验证失败：{str(exc)[:500]}')
            scope_verified = bool(check_results) and all(check_results)
            scope_message = '；'.join(message for message in check_messages if message)
            scope_errors = tuple(dict.fromkeys(check_errors))
        self._raise_if_cancelled(cancel_event)
        model = RunReviewModel(
            review_status, project_root, readable, (planned_output,), WORKFLOW_STAGES,
            bool(scope_verified), str(scope_message), scope_errors=tuple(scope_errors),
            docx_data_files=tuple(project_root / item.relative_path for item in selected_sources
                                  if item.kind == 'docx_data'),
            docx_template_files=tuple(project_root / item.relative_path for item in selected_sources
                                      if item.kind == 'docx'),
            deepseek_model_preference=deepseek_model_preference,
        )
        emit_event('\u672c\u6b21\u6587\u4ef6\u8303\u56f4\u9884\u68c0\u5df2\u5b8c\u6210\u3002')
        return run, tuple(readable), tuple(selected_ids), model

    def _run_review_ready(self, token, result):
        if token != self._run_review_generation:
            return
        run, readable, selected_ids, model = result
        dialog = RunReviewDialog(model, self)
        self._review_dialog = dialog
        dialog.start_requested.connect(lambda reviewed_model: self._start_run(
            run, readable, selected_ids,
            deepseek_model_preference=reviewed_model.deepseek_model_preference,
        ))
        dialog.edit_scope_requested.connect(lambda: self.workspace.setCurrentWidget(self.project_page))
        dialog.change_agent_requested.connect(lambda: self.workspace.setCurrentWidget(self.settings_view))
        dialog.exec()
        self._review_dialog = None
        self._run_review_pending = False
        self._set_run_enabled(self._project is not None and bool(self._sources))
        self._refresh_edit_project_button()
        self._refresh_delete_project_button()

    def _run_review_failed(self, token, message):
        if token != self._run_review_generation:
            return
        self._run_review_pending = False
        self._set_run_enabled(self._project is not None and bool(self._sources))
        self._refresh_edit_project_button()
        self._refresh_delete_project_button()
        _set_feedback(self.qa_summary, f'\u8fd0\u884c\u524d\u8303\u56f4\u9884\u68c0\u5931\u8d25\uff1a{str(message)[:1000]}', 'error')

    def _run_review_finished(self, token):
        entry = self._run_review_workers.pop(token, None)
        if entry is not None:
            _worker, signals = entry
            signals.deleteLater()
        self._refresh_delete_project_button()

    @staticmethod
    def _supports_kwarg(fn, name: str) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        for param in sig.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
                return True
        return False

    def _provider_client_for_engine(self, engine, provider):
        client_or_registry = getattr(engine, 'provider_client', None)
        resolver = getattr(client_or_registry, 'for_provider', None)
        return resolver(provider) if callable(resolver) else client_or_registry

    def _engine_for_session(self, run: Run):
        """Return primary workflow or a dedicated per-run engine for concurrent DeepSeek runs."""
        if self._workflow_injected or run.provider is not Provider.DEEPSEEK:
            return self.workflow
        primary_ds = self._provider_client(Provider.DEEPSEEK)
        authorized_id = getattr(primary_ds, '_authorized_run_id', None)
        if authorized_id is None or authorized_id == run.run_id:
            return self.workflow
        # Another DeepSeek run holds the primary client; create an isolated per-run client
        # so each concurrent paper keeps its own single-run DeepSeek authorization.
        isolated_clients = ProviderClientRegistry({
            Provider.CODEX: self._provider_client(Provider.CODEX),
            Provider.DEEPSEEK: DeepSeekApiClient(
                preference_resolver=self.deepseek_model_preferences.load,
            ),
        })
        return LiveWorkflowEngine(
            self.paths, self.projects, self.runs, provider_client=isolated_clients,
            computation_runner=PythonRunner(executor=WindowsSandboxExecutor(
                resolve_computation_runtime_root(),
            )),
        )

    def _is_project_run_blocking(self, project_id: str, *, exclude_run_id: str | None = None) -> bool:
        session = self._project_sessions.get(project_id)
        if session is not None and session.run.run_id != exclude_run_id:
            if session.is_running or session.status is RunStatus.PAUSED:
                return True
        if (self._active_run is not None
                and getattr(self._active_run, 'project_id', None) == project_id
                and self._active_run.run_id != exclude_run_id
                and (self.run_panel.active_worker is not None
                     or self.run_panel.current_status is RunStatus.PAUSED)):
            return True
        if self.run_panel.active_worker is not None:
            active_pid = getattr(self._active_run, 'project_id', None)
            if active_pid is None or active_pid not in self._project_sessions:
                return True
        return False

    def _persist_session_memory(self, session: _ProjectRunSession):
        try:
            self.run_memory.save_project(ProjectMemoryRecord(
                project_id=session.project_id,
                run_id=session.run.run_id,
                provider=session.run.provider.value,
                status=session.status.value,
                selected_source_ids=tuple(session.selected_source_ids),
                recent_events=tuple(session.event_lines[-40:]),
                updated_at=time.time(),
            ))
        except OSError:
            pass

    def _refresh_parallel_indicators(self):
        items = []
        running_count = 0
        for pid, session in self._project_sessions.items():
            if session.is_running:
                running_count += 1
            if session.is_running or session.status in (RunStatus.PAUSED, RunStatus.COMPLETED):
                items.append({
                    'project_id': pid,
                    'title': session.project_title,
                    'running': session.is_running,
                    'status': session.status,
                })
        active_pid = self._project.project_id if self._project is not None else None
        if hasattr(self, 'run_panel'):
            self.run_panel.set_parallel_sessions(items, active_project_id=active_pid)
        chip = getattr(self, '_harmony_status_chip', None)
        if chip is not None:
            if running_count > 0:
                chip.setText(f'● 并行运行中：{running_count} 项')
            else:
                chip.setText('● 就绪 · 支持多论文并行')

    def _attach_session_to_panel(self, session: _ProjectRunSession):
        self._active_run = session.run
        self.run_panel.attach_active_worker(
            session.worker,
            session.worker_signals,
            run_id=session.run.run_id,
            provider=session.run.provider,
            status=session.status,
            status_text=session.status_text or '后台运行中（支持切换其他项目并行处理）',
            completed_stages=session.completed_stages,
            stage_lines=session.stage_lines(),
            event_lines=session.event_lines,
            progress_events=session.progress_events,
            resume_operation=session.resume_operation,
            cancel_operation=session.cancel_operation,
            pause_operation=session.pause_operation,
        )
        self._refresh_parallel_indicators()

    def _on_run_panel_operation_launched(self, worker, signals):
        if self._active_run is None:
            return
        pid = getattr(self._active_run, 'project_id', None) or (
            self._project.project_id if self._project is not None else None
        )
        if not pid:
            return
        session = self._project_sessions.get(pid)
        if session is None:
            # Only manage sessions whose active run matches the tracked project or was explicitly started.
            if self._project is None or self._project.project_id != pid:
                return
            session = _ProjectRunSession(
                project_id=pid,
                project_title=getattr(self._project, 'title', pid),
                run=self._active_run,
            )
            self._project_sessions[pid] = session
        session.worker = worker
        session.worker_signals = signals
        session.status = RunStatus.RUNNING
        session.status_text = '后台运行中'
        self.run_panel.set_worker_managed_externally(True)
        if session.pause_operation is not None:
            self.run_panel.set_pause_operation(session.pause_operation)
        signals.event_received.connect(lambda text, pid=pid: self._on_session_event(pid, text))
        signals.succeeded.connect(lambda result, pid=pid: self._on_session_succeeded(pid, result))
        signals.failed.connect(lambda msg, pid=pid: self._on_session_failed(pid, msg))
        signals.finished.connect(lambda pid=pid, w=worker, s=signals: self._on_session_finished(pid, w, s))
        self._persist_session_memory(session)
        self._refresh_parallel_indicators()

    def _on_session_event(self, project_id: str, text: str):
        session = self._project_sessions.get(project_id)
        if session is None:
            return
        session.event_lines.append(text)
        if len(session.event_lines) > 200:
            del session.event_lines[:-200]

    def _on_session_succeeded(self, project_id: str, result):
        session = self._project_sessions.get(project_id)
        if session is None:
            return
        if hasattr(result, 'stage_records') and hasattr(result, 'status'):
            session.latest_state = result
            session.status = result.status
            if hasattr(result, 'run_id') and result.run_id != session.run.run_id:
                updated_run = self.runs.get(result.run_id)
                if updated_run is not None:
                    session.run = updated_run
                    if self._project is not None and self._project.project_id == project_id:
                        self._active_run = updated_run
        elif isinstance(result, RunStatus):
            session.status = result
        else:
            session.status = RunStatus.COMPLETED
        self._persist_session_memory(session)
        self._refresh_parallel_indicators()

    def _on_session_failed(self, project_id: str, message: str):
        session = self._project_sessions.get(project_id)
        if session is None:
            return
        session.status = RunStatus.FAILED
        session.status_text = f'运行中断：{message}'
        session.event_lines.append(session.status_text)
        self._persist_session_memory(session)
        self._refresh_parallel_indicators()

    def _on_session_finished(self, project_id: str, worker, signals):
        session = self._project_sessions.get(project_id)
        if session is not None and session.worker is worker:
            session.worker = None
            session.worker_signals = None
            self._persist_session_memory(session)
        if signals is not None:
            signals.deleteLater()
        self._refresh_parallel_indicators()
        self._refresh_delete_project_button()

    def _start_run(self, run: Run, sources, selected_ids, *, deepseek_model_preference=None):
        if self._is_project_run_blocking(run.project_id, exclude_run_id=run.run_id):
            self._show_error('当前项目有一项运行仍在后台或暂停；请先结束、继续或取消该运行，再开始新运行。')
            return
        # Allow another project to keep running concurrently in the background.
        self._detach_managed_panel_worker_if_switching(run.project_id)
        engine = self._engine_for_session(run)
        self.run_panel.set_provider(run.provider)
        deepseek_client = None
        if run.provider is Provider.DEEPSEEK:
            deepseek_client = self._provider_client_for_engine(engine, Provider.DEEPSEEK)
            authorize = getattr(deepseek_client, 'authorize_chargeable_requests', None)
            if not callable(authorize):
                self._show_error('DeepSeek 文本服务尚未接入；本次运行没有发送任何请求。')
                return
            try:
                # This method is reachable only after the DeepSeek-specific
                # disclosure and consent button has been clicked.
                if deepseek_model_preference is None:
                    authorize(run.run_id)
                else:
                    authorize(run.run_id, preference=deepseek_model_preference)
                self._deepseek_consent_run_id = run.run_id
                self._deepseek_consents[run.run_id] = deepseek_client
            except (ValueError, TypeError, RuntimeError):
                self._show_error('DeepSeek 本次费用授权未能建立；没有发送任何请求。')
                return
        consent_active = deepseek_client is not None
        progress_reporter = self.run_panel.begin_progress_run(run.run_id)
        pause_event = threading.Event()
        project_title = getattr(self._project, 'title', run.project_id) if self._project is not None else run.project_id

        def revoke_consent():
            nonlocal consent_active
            if consent_active:
                deepseek_client.revoke_chargeable_requests(run.run_id)
                consent_active = False
                self._deepseek_consents.pop(run.run_id, None)
                if self._deepseek_consent_run_id == run.run_id:
                    self._deepseek_consent_run_id = None

        def finish_or_retain_consent(state):
            status = state if isinstance(state, RunStatus) else getattr(state, 'status', None)
            try:
                status = RunStatus(status)
            except (TypeError, ValueError):
                status = None
            if status is not RunStatus.PAUSED:
                revoke_consent()
            return state

        run_sources = tuple(self._sources)

        def operation(cancel, emit):
            pause_event.clear()
            try:
                emit('运行请求已进入后台线程（支持多论文并行与断点记忆）。')
                kwargs = {'cancel_event': cancel, 'progress': progress_reporter}
                if self._supports_kwarg(engine.start, 'pause_event'):
                    kwargs['pause_event'] = pause_event
                state = engine.start(run.project_id, run.run_id, run_sources,
                                     selected_ids, **kwargs)
                return finish_or_retain_consent(state)
            except Exception:
                revoke_consent()
                raise

        def resume_operation(cancel, emit):
            pause_event.clear()
            try:
                emit('正在恢复已验证的运行检查点。')
                kwargs = {'cancel_event': cancel, 'progress': progress_reporter}
                if self._supports_kwarg(engine.resume, 'pause_event'):
                    kwargs['pause_event'] = pause_event
                state = engine.resume(run.run_id, run_sources, selected_ids, **kwargs)
                return finish_or_retain_consent(state)
            except Exception:
                revoke_consent()
                raise

        def cancel_operation(cancel, emit):
            try:
                emit('正在取消已暂停运行。')
                state = engine.cancel(run.run_id, progress=progress_reporter)
                return finish_or_retain_consent(RunStatus.CANCELLED if state is None else state)
            except Exception:
                revoke_consent()
                raise

        def pause_operation():
            pause_event.set()
            session_obj = self._project_sessions.get(run.project_id)
            if session_obj is not None and session_obj.worker is not None:
                session_obj.worker.cancel()
            elif self.run_panel.active_worker is not None:
                self.run_panel.active_worker.cancel()

        session = _ProjectRunSession(
            project_id=run.project_id,
            project_title=project_title,
            run=run,
            pause_event=pause_event,
            status=RunStatus.RUNNING,
            resume_operation=resume_operation,
            cancel_operation=cancel_operation,
            pause_operation=pause_operation,
            deepseek_client=deepseek_client,
            selected_source_ids=tuple(selected_ids),
            progress_reporter=progress_reporter,
        )

        try:
            self.runs.add(run)
            self._active_run = run
            self._project_sessions[run.project_id] = session
            self._persist_session_memory(session)
            self._refresh_edit_project_button()
            self.artifact_list.clear()
            self.open_word_button.setEnabled(False)
            self.open_word_button.setProperty('paperPath', '')
            self.open_pdf_button.setEnabled(False)
            self.export_bundle_button.setEnabled(False)
            _set_feedback(self.qa_summary, '运行已开始；完成后将自动生成完整论文与三维图表。', 'loading')
            self.run_panel.set_run_id(run.run_id)
            self.run_panel.set_pause_operation(pause_operation)
            self.workspace.setCurrentWidget(self.run_panel)
            self.run_panel.start_operation(operation, resume_operation=resume_operation,
                                           cancel_operation=cancel_operation)
            self._refresh_delete_project_button()
            self._refresh_parallel_indicators()
        except Exception as exc:
            revoke_consent()
            self._project_sessions.pop(run.project_id, None)
            if self._active_run is run:
                self._active_run = None
            self.run_panel.set_run_state(RunStatus.FAILED, '运行未能启动。')
            self._refresh_delete_project_button()
            self._refresh_parallel_indicators()
            self._show_error(f'无法启动运行：{exc}')

    def _run_succeeded(self, result):
        self._refresh_edit_project_button()
        self._refresh_delete_project_button()
        if (not hasattr(result, 'artifacts') or self._project is None
                or getattr(result, 'project_id', self._project.project_id) != self._project.project_id):
            return
        if result.artifacts:
            self._start_artifact_review(result)
            if getattr(result, 'pause_reason', None) is not None:
                done = len({
                    r.stage for r in getattr(result, 'stage_records', ())
                    if r.status is StageStatus.COMPLETED
                })
                _set_feedback(
                    self.qa_summary,
                    f'已保存断点（已完成 {done}/{len(WORKFLOW_STAGES)} 阶段），正在整理已生成成果…',
                    'warning',
                )
        else:
            self.artifact_list.clear()
            self.open_word_button.setEnabled(False)
            self._sync_export_ui(None, None)
            done = len({
                r.stage for r in getattr(result, 'stage_records', ())
                if r.status is StageStatus.COMPLETED
            })
            next_stage = getattr(result, 'next_stage', None)
            if next_stage is not None:
                stage_name = _STAGE_TEXT.get(next_stage.value, next_stage.value)
                _set_feedback(
                    self.qa_summary,
                    f'已保存断点（已完成 {done}/{len(WORKFLOW_STAGES)} 阶段，下一阶段：{stage_name}），'
                    '切至「运行与审核」点击「继续运行」即可接续。',
                    'warning',
                )
            else:
                _set_feedback(self.qa_summary, '本次运行尚未产生论文成果文件。', 'neutral')

    def _start_artifact_review(self, state):
        if self._project is None:
            return
        for worker, _signals in tuple(self._artifact_review_workers.values()):
            worker.cancel()
        self._artifact_review_generation += 1
        token = self._artifact_review_generation
        self._artifact_review_evidence_by_token[token] = tuple(state.artifacts)
        project = self._project
        run_id = getattr(state, 'run_id', self.run_panel.run_id)
        reporter = self.run_panel.progress_reporter
        if reporter is not None and reporter.run_id != run_id:
            reporter = None
        self._artifact_review_context_by_token[token] = (
            project.project_id, run_id, reporter,
        )
        project_root = self.paths.root / project.relative_path
        template_source = next((project_root / source.relative_path for source in self._sources
                                if source.kind == 'docx'), None)
        worker = FunctionWorker(lambda cancel, emit: self._inspect_run_artifacts(
            state, project_root, template_source, cancel, emit))
        signals = worker.signals
        self._artifact_review_workers[token] = (worker, signals)
        signals.succeeded.connect(lambda result, token=token: self._artifact_review_succeeded(token, result))
        signals.failed.connect(lambda message, token=token: self._artifact_review_failed(token, message))
        signals.finished.connect(lambda token=token: self._artifact_review_finished(token))
        _set_feedback(self.qa_summary, '\u6b63\u5728\u540e\u53f0\u6821\u9a8c\u4ea7\u7269\u54c8\u5e0c\u5e76\u68c0\u67e5 Word \u7ed3\u6784\u2026', 'loading')
        self.open_word_button.setEnabled(False)
        self.thread_pool.start(worker)
        self._refresh_delete_project_button()

    def _inspect_run_artifacts(self, state, project_root, template_source, cancel_event, emit_event):
        rows = []
        review_items = []
        paper_path = None
        paper_manifest_path = None
        for index, artifact in enumerate(state.artifacts, start=1):
            self._raise_if_cancelled(cancel_event)
            path = None
            verified = False
            try:
                path = validate_managed_path(project_root / artifact.relative_path)
                if not path.is_relative_to(project_root):
                    raise ValueError('\u4ea7\u7269\u8def\u5f84\u79bb\u5f00\u4e86\u9879\u76ee\u76ee\u5f55\u3002')
                if not path.is_file() or path.stat().st_size != artifact.size_bytes:
                    raise ValueError('\u4ea7\u7269\u6587\u4ef6\u5927\u5c0f\u4e0e\u8bb0\u5f55\u4e0d\u5339\u914d\u3002')
                if artifact.size_bytes > _MAX_SOURCE_BYTES:
                    raise ValueError('\u4ea7\u7269\u8d85\u8fc7 64 MiB \u4e0a\u9650\u3002')
                digest = hashlib.sha256()
                with path.open('rb') as stream:
                    chunk = stream.read(128 * 1024)
                    while chunk:
                        self._raise_if_cancelled(cancel_event)
                        digest.update(chunk)
                        chunk = stream.read(128 * 1024)
                if digest.hexdigest() != artifact.sha256:
                    raise ValueError('\u4ea7\u7269\u54c8\u5e0c\u6821\u9a8c\u5931\u8d25\u3002')
                verified = True
            except (OSError, TypeError, ValueError) as exc:
                review_items.append(f'\u4ea7\u7269\u6821\u9a8c\u5931\u8d25 {artifact.relative_path}\uff1a{exc}')
            rows.append((artifact.kind, artifact.relative_path, path, verified))
            if verified and artifact.kind == 'paper':
                if path.suffix.casefold() == '.docx':
                    paper_path = path
                else:
                    review_items.append('\u8bba\u6587\u4ea7\u7269\u4e0d\u662f DOCX \u6587\u4ef6\u3002')
            if verified and Path(artifact.relative_path).name == 'paper-manifest.json':
                paper_manifest_path = path
            emit_event(f'\u5df2\u68c0\u67e5\u4ea7\u7269 {index}/{len(state.artifacts)}\u3002')

        report = None
        if paper_path is None:
            review_items.append('\u672a\u627e\u5230\u53ef\u6821\u9a8c\u54c8\u5e0c\u7684 DOCX \u8bba\u6587\u3002')
        elif paper_manifest_path is not None:
            try:
                if paper_manifest_path.stat().st_size > 1024 * 1024:
                    raise ValueError('论文清单超过大小上限。')
                manifest = json.loads(paper_manifest_path.read_text(encoding='utf-8'))
                run_root = validate_managed_path(project_root / '90_runs' / state.run_id)
                template_mode = manifest.get('template_mode')
                if template_mode == 'builtin':
                    relative_template = manifest.get('template_relative_path')
                    relative = PurePosixPath(relative_template) if isinstance(relative_template, str) else None
                    if (relative is None or not relative_template or relative.is_absolute() or '\\' in relative_template
                            or any(part in ('', '.', '..') for part in relative.parts)):
                        raise ValueError('内置模板相对路径无效。')
                    source_template = validate_managed_path(run_root.joinpath(*relative.parts))
                    if not source_template.resolve(strict=True).is_relative_to(run_root.resolve(strict=True)):
                        raise ValueError('内置模板路径离开本次运行目录。')
                elif template_mode == 'custom':
                    relative_template = manifest.get('template_source_project_relative_path')
                    relative = PurePosixPath(relative_template) if isinstance(relative_template, str) else None
                    if (relative is not None and relative_template and not relative.is_absolute()
                            and '\\' not in relative_template
                            and all(part not in ('', '.', '..') for part in relative.parts)):
                        source_template = validate_managed_path(project_root.joinpath(*relative.parts))
                        if not source_template.resolve(strict=True).is_relative_to(project_root.resolve(strict=True)):
                            raise ValueError('自定义模板路径离开项目目录。')
                    elif template_source is not None:
                        source_template = validate_managed_path(template_source)
                    else:
                        raise ValueError('论文清单缺少自定义模板相对路径。')
                else:
                    raise ValueError('论文清单中的模板模式不可用。')
                inspection = inspect_template(source_template)
                if inspection.template_sha256 != manifest.get('template_sha256'):
                    raise ValueError('论文模板哈希与本次清单不一致。')
                mapping = TemplateMapping.from_dict(manifest['mapping'])
                mapping.validate_for(inspection)
                standard_record = manifest.get('paper_standard', {})
                if not isinstance(standard_record, dict):
                    standard_record = {}
                standard = get_paper_standard(
                    standard_record.get('standard_id'), standard_record.get('version'),
                    standard_record.get('sha256'),
                )
                if standard is None:
                    standard = get_default_paper_standard()
                    review_items.append('论文规范档案版本无法解析；已按当前规范检查文档结构，未验证历史质量目标。')
                expected_evidence = manifest.get('expected_evidence_ids', [])
                report = run_docx_qa(
                    paper_path, inspection, mapping,
                    required_section_keys=manifest.get('required_sections', ()),
                    required_figure_keys=manifest.get('required_figures', ()),
                    expected_evidence_ids=expected_evidence,
                    standard=standard,
                    standard_sections=manifest.get('standard_sections_included', ()),
                    keyword_count=manifest.get('keyword_count'),
                    expected_equation_count=manifest.get('equation_count'),
                    expected_flowchart_count=manifest.get('flowchart_count'),
                    content_character_count=manifest.get('content_character_count'),
                    table_character_count=manifest.get('table_character_count'),
                    problem_coverage=manifest.get('problem_coverage', ()),
                    problem_coverage_evidence=manifest.get('problem_coverage_evidence', ()),
                    pending_references=manifest.get('pending_references', ()),
                )
            except (KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
                review_items.append(f'论文清单或模板无法完成结构检查：{str(exc)[:500]}')
        elif template_source is None:
            review_items.append('\u6ca1\u6709\u53ef\u7528\u7684\u6e90 Word \u6a21\u677f\uff0c\u4e14\u8fd0\u884c\u6e05\u5355\u4e0d\u5b58\u5728\uff0c\u7ed3\u6784\u68c0\u67e5\u672a\u8fd0\u884c\u3002')
        else:
            try:
                inspection = inspect_template(template_source)
                version = self._latest_template_mapping_version(project_root)
                if version is None:
                    review_items.append('\u6a21\u677f\u6620\u5c04\u672a\u4fdd\u5b58\uff0c\u7ed3\u6784\u68c0\u67e5\u672a\u8fd0\u884c\u3002')
                else:
                    mapping = TemplateMapping.load(project_root, version=version)
                    required_sections = tuple(item.section_key for item in mapping.bindings
                                              if item.kind == 'heading')
                    expected_evidence = tuple(item.evidence_id for item in state.artifacts
                                              if item.kind not in ('paper', 'validation'))
                    report = run_docx_qa(
                        paper_path, inspection, mapping,
                        required_section_keys=required_sections,
                        expected_evidence_ids=expected_evidence,
                    )
            except (OSError, TypeError, ValueError) as exc:
                review_items.append(f'\u6a21\u677f\u4e0d\u53d7\u652f\u6301\u6216\u7ed3\u6784\u68c0\u67e5\u672a\u5b8c\u6210\uff1a{str(exc)[:500]}')
        run_id_val = getattr(state, 'run_id', None)
        resolved_run_root = (
            validate_managed_path(project_root / '90_runs' / run_id_val)
            if isinstance(run_id_val, str) and run_id_val
            else None
        )
        completed_stages = len({
            record.stage for record in getattr(state, 'stage_records', ())
            if record.status is StageStatus.COMPLETED
        })
        return _ArtifactReviewResult(
            tuple(rows),
            paper_path,
            report,
            tuple(review_items),
            run_root=resolved_run_root,
            run_status=getattr(state, 'status', None),
            completed_stages=completed_stages,
            next_stage=getattr(state, 'next_stage', None),
        )

    @staticmethod
    def _latest_template_mapping_version(project_root):
        directory = validate_managed_path(project_root / '70_review')
        if not directory.is_dir():
            return None
        versions = []
        for candidate in directory.glob('template-mapping-v*.json'):
            match = re.fullmatch(r'template-mapping-v([0-9]{4})\.json', candidate.name)
            if match is not None:
                version = int(match.group(1))
                if 1 <= version <= 9999:
                    versions.append(version)
        return max(versions, default=None)

    @staticmethod
    def _format_docx_qa_summary(report, review_items=()):
        lines = []
        if report is None:
            lines.append('\u8bba\u6587\u7ed3\u6784\u68c0\u67e5\u672a\u6267\u884c\u3002')
        elif not report.package_valid or report.structural_status == 'failed':
            lines.append('\u7ed3\u6784\u68c0\u67e5\u672a\u901a\u8fc7\u3002')
        elif report.structural_status == 'review_required':
            lines.append('\u7ed3\u6784\u68c0\u67e5\u9700\u4eba\u5de5\u590d\u6838\u3002')
        else:
            lines.append('\u7ed3\u6784\u68c0\u67e5\u901a\u8fc7\uff1b\u4ecd\u9700\u4eba\u5de5\u590d\u6838\u3002')
        if report is not None:
            groups = (
                ('\u7f3a\u5c11\u7ae0\u8282', report.missing_sections),
                ('\u672a\u66ff\u6362\u5360\u4f4d\u7b26', report.unresolved_placeholders),
                ('\u7f3a\u5c11\u56fe\u7247', report.missing_figures),
                ('\u5173\u7cfb\u9519\u8bef', report.broken_relationships),
                ('\u5f85\u8865\u5f15\u7528', report.pending_citations),
                ('\u5f85\u4eba\u5de5\u6838\u9a8c', report.pending_reviews),
                ('\u7f3a\u5c11\u8bc1\u636e\u5f15\u7528', report.missing_evidence),
                ('\u4ea7\u7269\u5305\u68c0\u67e5\u9519\u8bef', report.package_errors),
                ('\u8bba\u6587\u8d28\u91cf\u5efa\u8bae', report.quality_warnings),
            )
            lines.extend(f'{label}\uff1a{"; ".join(values)}' for label, values in groups if values)
            if report.standard_id is not None:
                lines.append(f'论文规范：{report.standard_id} {report.standard_version}（SHA-256 {report.standard_sha256}）')
                if report.minimum_pages is not None and report.maximum_pages is not None:
                    page_target = f'{report.minimum_pages}–{report.maximum_pages} 页（中心 {report.target_pages} 页）'
                else:
                    page_target = f'约 {report.target_pages} 页'
                lines.append(f'篇幅目标：{page_target}；实际页数：'
                             f'{report.actual_pages if report.actual_pages is not None else "未渲染，未知"}')
                lines.append(f'公式对象数：{report.equation_count}；编号检查：{report.caption_numbering_status}')
                body_floor = (f'（最低 {report.minimum_body_characters:,}）'
                              if report.minimum_body_characters is not None else '')
                lines.append(f'结构化流程图数：{report.flowchart_count}；正文字符数：'
                             f'{report.content_character_count:,}{body_floor}')
                lines.append(f'表格字符数：{report.table_character_count:,}；逐题论证闭环：{report.problem_coverage_status}')
                if report.missing_problem_coverage:
                    lines.append('缺少逐题论证内容：' + '、'.join(report.missing_problem_coverage))
                if report.workflow_notes:
                    lines.append('正文包含内部工作流提示：' + '、'.join(report.workflow_notes))
        lines.extend(f'\u590d\u6838\u9879\uff1a{item}' for item in review_items)
        lines.append('\u6570\u5b66\u7ed3\u8bba\u548c\u6570\u503c\u5c1a\u672a\u72ec\u7acb\u9a8c\u8bc1\uff0c\u8bf7\u4eba\u5de5\u590d\u6838\u3002')
        lines.append('Word \u9875\u9762\u6e32\u67d3\uff1a\u672a\u6267\u884c\u3002')
        return '\n'.join(lines)

    @staticmethod
    def _format_artifact_overview(result: _ArtifactReviewResult, export_paths: dict) -> tuple[str, str]:
        """Return a concise, high-signal UI summary without boilerplate disclaimers."""
        report = result.qa_report
        paper_path = result.paper_path
        if paper_path is None:
            done = getattr(result, 'completed_stages', 0)
            total = len(WORKFLOW_STAGES)
            next_stage = getattr(result, 'next_stage', None)
            if next_stage is not None:
                stage_name = _STAGE_TEXT.get(next_stage.value, next_stage.value)
                return (
                    f'已保存断点（已完成 {done}/{total} 阶段，下一阶段：{stage_name}），'
                    '切换至「运行与审核」点击「继续运行」即可接续。',
                    'warning',
                )
            failed_checks = [item for item in result.review_items if '校验失败' in item]
            if failed_checks:
                return failed_checks[0], 'error'
            return f'已完成 {done}/{total} 个阶段，尚未生成最终论文文件。', 'neutral'

        highlights = []
        if report is not None:
            if report.content_character_count:
                highlights.append(f'正文 {report.content_character_count:,} 字')
            if report.equation_count:
                highlights.append(f'公式 {report.equation_count} 个')
            if report.flowchart_count:
                highlights.append(f'流程图 {report.flowchart_count} 张')
            if report.table_character_count:
                highlights.append(f'表格 {report.table_character_count:,} 字')
        ready_formats = ['Word']
        if export_paths.get('pdf'):
            ready_formats.append('国赛 PDF')
        if export_paths.get('latex_dir'):
            ready_formats.append('国赛 LaTeX')
        if export_paths.get('excel_3d'):
            ready_formats.append('Excel 三维图')
        if export_paths.get('drawio_dir'):
            ready_formats.append('Draw.io 流程图')
        if export_paths.get('charts_3d_dir'):
            ready_formats.append('三维可视化图')

        issues = []
        if report is not None:
            if not report.package_valid or report.package_errors:
                issues.append('DOCX 包结构异常')
            if report.missing_sections:
                issues.append('缺少章节：' + '、'.join(report.missing_sections[:3]))
            if report.unresolved_placeholders:
                issues.append(f'未替换占位符 {len(report.unresolved_placeholders)} 处')
            if report.missing_figures:
                issues.append(f'缺失图表 {len(report.missing_figures)} 处')

        headline = '论文成果已就绪' if not issues else '论文已生成（存在待修正项）'
        parts = [headline]
        if highlights:
            parts.append(' · '.join(highlights))
        parts.append('已就绪格式：' + ' / '.join(ready_formats))
        if issues:
            parts.append('待处理：' + '；'.join(issues))
            return ' | '.join(parts), 'warning'
        return ' | '.join(parts), 'success'

    @staticmethod
    def _detect_export_artifacts(run_root: Path | None, paper_path: Path | None) -> dict[str, Path | None]:
        found: dict[str, Path | None] = {
            'paper_complete': None,
            'pdf': None,
            'latex_dir': None,
            'excel_3d': None,
            'drawio_dir': None,
            'charts_3d_dir': None,
        }
        if run_root is None or not run_root.is_dir():
            return found
        complete_docx = run_root / '60_paper' / 'paper-complete.docx'
        if complete_docx.is_file():
            found['paper_complete'] = complete_docx
        for pdf_name in ('paper-cumcm.pdf', 'paper-word.pdf'):
            candidate = run_root / '60_paper' / pdf_name
            if candidate.is_file() and candidate.stat().st_size > 1024:
                found['pdf'] = candidate
                break
        latex_dir = run_root / '60_paper' / 'latex'
        if (latex_dir / 'main.tex').is_file():
            found['latex_dir'] = latex_dir
        excel_3d = run_root / '40_results' / 'paper-charts-3d.xlsx'
        if excel_3d.is_file():
            found['excel_3d'] = excel_3d
        drawio_dir = run_root / '50_figures' / 'drawio'
        if drawio_dir.is_dir() and any(drawio_dir.glob('*.drawio')):
            found['drawio_dir'] = drawio_dir
        charts_3d_dir = run_root / '50_figures' / 'charts_3d'
        if charts_3d_dir.is_dir() and any(charts_3d_dir.glob('*.png')):
            found['charts_3d_dir'] = charts_3d_dir
        return found

    def _sync_export_ui(self, run_root: Path | None, paper_path: Path | None, *, status_text: str = ''):
        self._current_run_root = run_root
        self._current_paper_path = paper_path
        found = self._detect_export_artifacts(run_root, paper_path)
        self._current_export_paths = found
        has_paper = paper_path is not None and run_root is not None
        self.export_bundle_button.setEnabled(has_paper)
        self.open_pdf_button.setEnabled(found['pdf'] is not None)
        if hasattr(self, 'template_view'):
            summary = status_text
            if not summary:
                if not has_paper:
                    summary = '当前项目尚无已生成的论文；请先完成论文撰写阶段后再一键导出。'
                elif found['pdf'] is not None and found['latex_dir'] is not None:
                    summary = '已生成国赛标准 LaTeX 源码、完整 Word、编译 PDF、Draw.io 流程图与三维图表，可直接打开交付。'
                else:
                    summary = '已检测到 Word 论文，点击「一键生成国赛 LaTeX / Word / PDF」即可打包全部交付文件与三维图。'
            self.template_view.set_export_state(
                has_paper=has_paper,
                pdf_path=found['pdf'],
                latex_dir=found['latex_dir'],
                excel_3d_path=found['excel_3d'],
                drawio_dir=found['drawio_dir'],
                status_text=summary,
            )
        return found

    def _populate_friendly_artifact_list(self, result: _ArtifactReviewResult, found: dict[str, Path | None]):
        self.artifact_list.clear()
        added_paths: set[str] = set()

        def _add_item(label: str, path: Path | None, tip: str = ''):
            item = QListWidgetItem(label)
            if path is not None:
                item.setData(Qt.ItemDataRole.UserRole, str(path))
                added_paths.add(str(path))
            if tip:
                item.setToolTip(tip)
            self.artifact_list.addItem(item)

        if found.get('pdf') is not None:
            _add_item(
                f'国赛标准 PDF 论文（{found["pdf"].name}）  ·  双击打开',
                found['pdf'],
                str(found['pdf']),
            )
        if found.get('paper_complete') is not None:
            _add_item(
                '完整 Word 论文（含三维图与 Draw.io 流程图）  ·  双击打开',
                found['paper_complete'],
                str(found['paper_complete']),
            )
        elif result.paper_path is not None:
            _add_item(
                f'Word 论文（{result.paper_path.name}）  ·  双击打开',
                result.paper_path,
                str(result.paper_path),
            )
        if found.get('latex_dir') is not None:
            _add_item(
                '国赛 LaTeX 源码包（cumcmthesis.cls + main.tex）  ·  双击打开目录',
                found['latex_dir'],
                str(found['latex_dir']),
            )
        if found.get('excel_3d') is not None:
            _add_item(
                'Excel 三维图表工作簿（paper-charts-3d.xlsx）  ·  双击打开',
                found['excel_3d'],
                str(found['excel_3d']),
            )
        if found.get('drawio_dir') is not None:
            count = len(list(found['drawio_dir'].glob('*.drawio')))
            _add_item(
                f'Draw.io 流程图源文件（共 {count} 个）  ·  双击打开目录',
                found['drawio_dir'],
                str(found['drawio_dir']),
            )
        if found.get('charts_3d_dir') is not None:
            count = len(list(found['charts_3d_dir'].glob('*.png')))
            _add_item(
                f'三维可视化图表（共 {count} 张 PNG）  ·  双击打开目录',
                found['charts_3d_dir'],
                str(found['charts_3d_dir']),
            )

        stage_labels = []
        figure_count = 0
        table_count = 0
        code_count = 0
        failed_count = 0
        for kind, relative_path, path, verified in result.artifacts:
            if not verified:
                failed_count += 1
                _add_item(f'校验异常：{Path(relative_path).name}', path, relative_path)
                continue
            if kind == 'figure':
                figure_count += 1
            elif kind == 'table':
                table_count += 1
            elif kind == 'code':
                code_count += 1
            elif kind != 'paper':
                for stage_key, stage_name in _STAGE_TEXT.items():
                    if f'/{stage_key}/' in relative_path.replace('\\', '/') and stage_name not in stage_labels:
                        stage_labels.append(stage_name)
        run_root = getattr(result, 'run_root', None)
        if figure_count or table_count or code_count:
            summary_bits = []
            if figure_count:
                summary_bits.append(f'图表 {figure_count} 张')
            if table_count:
                summary_bits.append(f'数据表 {table_count} 份')
            if code_count:
                summary_bits.append(f'求解代码 {code_count} 份')
            _add_item(
                '计算与可视化成果：' + ' · '.join(summary_bits) + '  ·  双击打开目录',
                run_root,
                str(run_root or ''),
            )
        if stage_labels:
            _add_item(
                f'已保存阶段检查点（{len(stage_labels)} 项）：' + '、'.join(stage_labels[:6])
                + (' 等' if len(stage_labels) > 6 else ''),
                run_root,
                '已完成并通过 SHA-256 校验的断点检查点',
            )
        elif self.artifact_list.count() == 0 and failed_count == 0 and result.artifacts:
            _add_item(
                f'已验证运行产物（共 {len(result.artifacts)} 项）',
                run_root,
            )

    def _artifact_review_succeeded(self, token, result):
        if (token != self._artifact_review_generation
                or not self._artifact_review_context_is_current(token)):
            return
        _project_id, _run_id, reporter = self._artifact_review_context_by_token[token]
        evidence_by_path = {
            item.relative_path: item for item in self._artifact_review_evidence_by_token.get(token, ())
        }
        for kind, relative_path, path, verified in result.artifacts:
            evidence = evidence_by_path.get(relative_path)
            if evidence is not None:
                review_status = 'passed' if verified else 'failed'
                review_summary = 'SHA-256 校验通过' if verified else '路径、大小或 SHA-256 校验未通过'
                if kind == 'paper' and verified:
                    report = result.qa_report
                    if report is None:
                        review_status = 'warning'
                        review_summary += '；Word 结构检查未完成'
                    elif not report.package_valid or report.structural_status == 'failed':
                        review_status = 'failed'
                        review_summary += '；Word 结构检查未通过'
                    elif report.structural_status == 'review_required':
                        review_status = 'warning'
                        review_summary += '；Word 结构检查存在提示项'
                    else:
                        review_summary += '；Word 结构检查通过'
                self.run_panel.run_timeline.set_artifact_review_status(
                    evidence.evidence_id, review_status, review_summary,
                )
                if reporter is not None:
                    reporter.emit(
                        ProgressKind.ARTIFACT_REVIEWED,
                        f'产物审核：{relative_path}',
                        stage=evidence.stage,
                        attempt=evidence.attempt,
                        item_id=evidence.evidence_id,
                        detail=review_summary,
                    )
        paper_path = result.paper_path
        found = self._sync_export_ui(getattr(result, 'run_root', None), paper_path)
        self._populate_friendly_artifact_list(result, found)
        display_word = found.get('paper_complete') or paper_path
        self.open_word_button.setEnabled(display_word is not None)
        self.open_word_button.setProperty('paperPath', '' if display_word is None else str(display_word))
        summary_text, state = self._format_artifact_overview(result, found)
        _set_feedback(self.qa_summary, summary_text, state)

    def _artifact_review_failed(self, token, message):
        if (token != self._artifact_review_generation
                or not self._artifact_review_context_is_current(token)):
            return
        _project_id, _run_id, reporter = self._artifact_review_context_by_token[token]
        for evidence in self._artifact_review_evidence_by_token.get(token, ()):
            self.run_panel.run_timeline.set_artifact_review_status(
                evidence.evidence_id, 'failed', '产物审核失败。',
            )
            if reporter is not None:
                reporter.emit(
                    ProgressKind.ARTIFACT_REVIEWED,
                    '产物审核未完成',
                    stage=evidence.stage,
                    attempt=evidence.attempt,
                    item_id=evidence.evidence_id,
                    detail='产物审核失败。',
                )
        self.open_word_button.setEnabled(False)
        self._sync_export_ui(None, None)
        _set_feedback(self.qa_summary, f'产物检查失败：{str(message)[:300]}', 'error')

    def _open_artifact_item(self, item):
        raw = item.data(Qt.ItemDataRole.UserRole)
        if not raw:
            return
        self._open_managed_target(Path(raw), '成果文件')

    def _open_managed_target(self, target: Path | None, label: str):
        if target is None:
            self._show_error(f'尚未生成{label}，请先点击「导出 LaTeX / Word / PDF」。')
            return
        try:
            path = validate_managed_path(Path(target))
            if not path.exists():
                raise ValueError(f'{label}不存在。')
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except (OSError, ValueError) as exc:
            self._show_error(f'无法打开{label}：{exc}')

    def _open_exported_pdf(self):
        self._open_managed_target(self._current_export_paths.get('pdf'), '国赛标准 PDF 论文')

    def _open_exported_latex_dir(self):
        self._open_managed_target(self._current_export_paths.get('latex_dir'), '国赛 LaTeX 源码目录')

    def _open_exported_excel_3d(self):
        self._open_managed_target(self._current_export_paths.get('excel_3d'), 'Excel 三维图表工作簿')

    def _open_exported_drawio_dir(self):
        self._open_managed_target(self._current_export_paths.get('drawio_dir'), 'Draw.io 流程图目录')

    def _export_complete_bundle(self):
        if self._current_run_root is None or self._current_paper_path is None:
            self._show_error('当前项目还没有已生成的 Word 论文，请先完成论文运行。')
            return
        run_root = self._current_run_root
        paper_path = self._current_paper_path
        project_title = self._project.title if self._project is not None else '数学建模竞赛论文'
        self._export_generation += 1
        token = self._export_generation
        self.export_bundle_button.setEnabled(False)
        self.template_view.set_export_busy(True, '正在后台生成 Draw.io 流程图、Excel/3D 图表、国赛 LaTeX 源码与 PDF…')
        _set_feedback(self.qa_summary, '正在一键生成国赛 LaTeX / Word / PDF 与三维图表…', 'loading')

        def _work(_cancel, _emit):
            return export_complete_paper_bundle(
                run_root,
                paper_path,
                compile_pdf=True,
                enable_excel_com=True,
            )

        worker = FunctionWorker(_work)
        signals = worker.signals
        self._export_workers[token] = (worker, signals, run_root, paper_path)
        signals.succeeded.connect(lambda bundle, token=token: self._export_bundle_succeeded(token, bundle))
        signals.failed.connect(lambda msg, token=token: self._export_bundle_failed(token, msg))
        signals.finished.connect(lambda token=token: self._export_bundle_finished(token))
        self.thread_pool.start(worker)

    def _export_bundle_succeeded(self, token, bundle):
        if token != self._export_generation:
            return
        entry = self._export_workers.get(token)
        run_root = entry[2] if entry is not None else self._current_run_root
        paper_path = entry[3] if entry is not None else self._current_paper_path
        bits = []
        if bundle.latex_main_path is not None:
            bits.append('国赛 LaTeX')
        if bundle.complete_docx_path is not None:
            bits.append('完整 Word')
            self.open_word_button.setEnabled(True)
            self.open_word_button.setProperty('paperPath', str(bundle.complete_docx_path))
        if bundle.pdf_path is not None:
            bits.append(f'PDF（{bundle.pdf_engine}）')
        visuals = getattr(bundle, 'visuals', None)
        if visuals is not None:
            if visuals.excel_workbook is not None:
                bits.append('Excel 三维图')
            if visuals.drawio_files:
                bits.append(f'Draw.io 图 {len(visuals.drawio_files)} 张')
            if visuals.figures_3d:
                bits.append(f'三维图表 {len(visuals.figures_3d)} 张')
        status_text = '一键导出完成：' + ' · '.join(bits) if bits else '导出已完成。'
        found = self._sync_export_ui(run_root, paper_path, status_text=status_text)
        _set_feedback(self.qa_summary, status_text, 'success')
        dummy_result = _ArtifactReviewResult(
            (), paper_path, None, (), run_root=run_root,
        )
        self._populate_friendly_artifact_list(dummy_result, found)

    def _export_bundle_failed(self, token, message):
        if token != self._export_generation:
            return
        self.template_view.set_export_busy(False, f'一键导出失败：{str(message)[:300]}')
        self.export_bundle_button.setEnabled(self._current_paper_path is not None)
        _set_feedback(self.qa_summary, f'一键导出失败：{str(message)[:300]}', 'error')

    def _export_bundle_finished(self, token):
        entry = self._export_workers.pop(token, None)
        if entry is not None:
            entry[1].deleteLater()
        self.template_view.set_export_busy(False)
        self.export_bundle_button.setEnabled(self._current_paper_path is not None)

    def _artifact_review_finished(self, token):
        entry = self._artifact_review_workers.pop(token, None)
        self._artifact_review_evidence_by_token.pop(token, None)
        self._artifact_review_context_by_token.pop(token, None)
        if entry is not None:
            _worker, signals = entry
            signals.deleteLater()
        self._refresh_delete_project_button()

    def _artifact_review_context_is_current(self, token):
        context = self._artifact_review_context_by_token.get(token)
        if context is None or self._project is None:
            return False
        project_id, run_id, _reporter = context
        return (
            self._project.project_id == project_id
            and self.run_panel.run_id == run_id
            and self.run_panel.run_timeline.run_id == run_id
        )

    def _run_failed(self, message):
        self._refresh_edit_project_button()
        self._refresh_delete_project_button()
        _set_feedback(self.qa_summary, f'\u8fd0\u884c\u5931\u8d25\uff1a{message}', 'error')
        if (self._active_run is not None and self._project is not None
                and self._active_run.project_id == self._project.project_id):
            self._select_project(failed_run_id=self._active_run.run_id)

    def _run_state_changed(self, status):
        self._refresh_delete_project_button()
        codex_run = self._active_run is not None and self._active_run.provider is Provider.CODEX
        codex_run_active = codex_run and (
            self.run_panel.active_worker is not None
            or status in (RunStatus.CREATED, RunStatus.RUNNING, RunStatus.PAUSED)
        )
        self.settings_view.codex_model_button.setEnabled(not codex_run_active)
        self.settings_view.codex_model_button.setToolTip(
            '本次 Codex 运行结束后才能更改模型与推理强度。'
            if codex_run_active else ''
        )
        deepseek_run = self._active_run is not None and self._active_run.provider is Provider.DEEPSEEK
        deepseek_run_active = deepseek_run and (
            self.run_panel.active_worker is not None
            or status in (RunStatus.CREATED, RunStatus.RUNNING, RunStatus.PAUSED)
        )
        self.settings_view.deepseek_model_button.setEnabled(not deepseek_run_active)
        self.settings_view.deepseek_model_button.setToolTip(
            '本次 DeepSeek 运行结束后才能更改模型与推理强度。'
            if deepseek_run_active else ''
        )
        agy_run = self._active_run is not None and self._active_run.provider is Provider.AGY
        agy_run_active = agy_run and (
            self.run_panel.active_worker is not None
            or status in (RunStatus.CREATED, RunStatus.RUNNING, RunStatus.PAUSED)
        )
        self.settings_view.agy_model_button.setEnabled(not agy_run_active)
        self.settings_view.agy_model_button.setToolTip(
            '本次 AGY 运行结束后才能更改模型与推理强度。'
            if agy_run_active else ''
        )

    def _open_selected_word(self):
        raw = self.open_word_button.property('paperPath')
        if not raw:
            self._show_error('当前运行没有可打开的 Word 论文。')
            return
        try:
            path = validate_managed_path(Path(raw))
            if not path.is_file() or path.suffix.casefold() != '.docx':
                raise ValueError('论文文件不可用。')
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except (OSError, ValueError) as exc:
            self._show_error(f'无法打开 Word 论文：{exc}')

    def _start_codex_probe(self):
        if self.codex_probe is None:
            self.settings_view.set_codex_probe_failure()
            return
        self.settings_view.set_codex_probe_pending()
        self._codex_probe_generation += 1
        token = self._codex_probe_generation
        def verify(cancel, _emit):
            verify_connection = getattr(self.codex_probe, 'verify_connection', None)
            if not callable(verify_connection):
                raise RuntimeError('Codex 固定连接 canary 接口不可用。')
            return verify_connection(Provider.CODEX, cancel)
        worker = FunctionWorker(verify)
        signals = worker.signals
        self._codex_probe_workers[token] = (worker, signals)
        signals.succeeded.connect(
            lambda result, token=token: self._codex_probe_succeeded(token, result))
        signals.failed.connect(
            lambda _message, token=token: self._codex_probe_failed(token))
        signals.finished.connect(lambda token=token: self._codex_probe_finished(token))
        try:
            self.thread_pool.start(worker)
        except Exception:
            worker.cancel()
            self._codex_probe_workers.pop(token, None)
            self.settings_view.set_codex_probe_failure()

    def _open_codex_model_settings(self):
        preference_error = False
        try:
            preference = self.codex_model_preferences.load()
        except CodexModelPreferenceError:
            preference = None
            preference_error = True
        dialog = CodexModelDialog(
            self.codex_model_preferences, preference, self,
            preference_error=preference_error,
        )
        key = id(dialog)
        self._codex_model_dialogs.add(key)
        dialog.load_requested.connect(
            lambda dialog=dialog: self._start_codex_model_load(dialog),
        )
        dialog.preference_saved.connect(self.settings_view.set_codex_model_preference)
        self._start_codex_model_load(dialog)
        try:
            dialog.exec()
        finally:
            self._codex_model_dialogs.discard(key)
            entry = self._codex_model_workers.get(key)
            if entry is not None:
                entry[1].cancel()
            dialog.deleteLater()

    def _start_codex_model_load(self, dialog):
        if self._window_closing:
            return
        dialog.set_loading()
        key = id(dialog)
        previous = self._codex_model_workers.get(key)
        if previous is not None:
            previous[1].cancel()
        worker = FunctionWorker(
            lambda cancel, _emit: self.codex_model_service.list_models(cancel),
        )
        signals = worker.signals
        self._codex_model_workers[key] = (dialog, worker, signals)
        signals.succeeded.connect(
            lambda models, key=key, worker=worker:
                self._codex_model_load_succeeded(key, worker, models),
        )
        signals.failed.connect(
            lambda message, key=key, worker=worker:
                self._codex_model_load_failed(key, worker, message),
        )
        signals.finished.connect(
            lambda key=key, worker=worker: self._codex_model_load_finished(key, worker),
        )
        try:
            self.thread_pool.start(worker)
        except Exception as exc:
            worker.cancel()
            self._codex_model_workers.pop(key, None)
            dialog.set_load_error(str(exc))

    def _open_deepseek_model_settings(self):
        preference_error = False
        try:
            preference = self.deepseek_model_preferences.load()
        except DeepSeekModelPreferenceError:
            preference = None
            preference_error = True
        dialog = DeepSeekModelDialog(
            self.deepseek_model_preferences, preference, self,
            preference_error=preference_error,
        )
        key = id(dialog)
        self._deepseek_model_dialogs.add(key)
        dialog.load_requested.connect(
            lambda dialog=dialog: self._start_deepseek_model_load(dialog),
        )
        dialog.preference_saved.connect(self.settings_view.set_deepseek_model_preference)
        self._start_deepseek_model_load(dialog)
        try:
            dialog.exec()
        finally:
            self._deepseek_model_dialogs.discard(key)
            entry = self._deepseek_model_workers.get(key)
            if entry is not None:
                entry[1].cancel()
            dialog.deleteLater()

    def _start_deepseek_model_load(self, dialog):
        if self._window_closing:
            return
        dialog.set_loading()
        key = id(dialog)
        previous = self._deepseek_model_workers.get(key)
        if previous is not None:
            previous[1].cancel()
        worker = FunctionWorker(
            lambda cancel, _emit: self.deepseek_model_service.list_models(cancel),
        )
        signals = worker.signals
        self._deepseek_model_workers[key] = (dialog, worker, signals)
        signals.succeeded.connect(
            lambda models, key=key, worker=worker:
                self._deepseek_model_load_succeeded(key, worker, models),
        )
        signals.failed.connect(
            lambda message, key=key, worker=worker:
                self._deepseek_model_load_failed(key, worker, message),
        )
        signals.finished.connect(
            lambda key=key, worker=worker: self._deepseek_model_load_finished(key, worker),
        )
        try:
            self.thread_pool.start(worker)
        except Exception as exc:
            worker.cancel()
            self._deepseek_model_workers.pop(key, None)
            dialog.set_load_error(str(exc))

    def _deepseek_model_load_succeeded(self, key, worker, models):
        entry = self._deepseek_model_workers.get(key)
        if (entry is None or entry[1] is not worker or key not in self._deepseek_model_dialogs
                or self._window_closing):
            return
        entry[0].set_models(models)

    def _deepseek_model_load_failed(self, key, worker, message):
        entry = self._deepseek_model_workers.get(key)
        if (entry is None or entry[1] is not worker or key not in self._deepseek_model_dialogs
                or self._window_closing):
            return
        entry[0].set_load_error(message)

    def _deepseek_model_load_finished(self, key, worker):
        entry = self._deepseek_model_workers.get(key)
        if entry is not None and entry[1] is worker:
            self._deepseek_model_workers.pop(key, None)
            entry[2].deleteLater()

    def _codex_model_load_succeeded(self, key, worker, models):
        entry = self._codex_model_workers.get(key)
        if (entry is None or entry[1] is not worker or key not in self._codex_model_dialogs
                or self._window_closing):
            return
        entry[0].set_models(models)

    def _codex_model_load_failed(self, key, worker, message):
        entry = self._codex_model_workers.get(key)
        if (entry is None or entry[1] is not worker or key not in self._codex_model_dialogs
                or self._window_closing):
            return
        entry[0].set_load_error(message)

    def _codex_model_load_finished(self, key, worker):
        entry = self._codex_model_workers.get(key)
        if entry is not None and entry[1] is worker:
            self._codex_model_workers.pop(key, None)
            entry[2].deleteLater()

    def _codex_probe_succeeded(self, token, result):
        if token != self._codex_probe_generation or self._window_closing:
            return
        status = getattr(result, 'status', result)
        if not isinstance(status, ProviderStatus) or status.provider is not Provider.CODEX:
            self.settings_view.set_codex_probe_failure()
            return
        self.settings_view.set_codex_probe_status(status)

    def _codex_probe_failed(self, token):
        if token == self._codex_probe_generation and not self._window_closing:
            self.settings_view.set_codex_probe_failure()

    def _codex_probe_finished(self, token):
        entry = self._codex_probe_workers.pop(token, None)
        if entry is not None:
            _worker, signals = entry
            signals.deleteLater()

    def _start_agy_probe(self):
        if self.agy_probe is None:
            self.settings_view.set_agy_probe_failure()
            return
        self.settings_view.set_agy_probe_pending()
        self._agy_probe_generation += 1
        token = self._agy_probe_generation

        def verify(cancel, _emit):
            verify_connection = getattr(self.agy_probe, 'verify_connection', None)
            if not callable(verify_connection):
                raise RuntimeError('AGY 固定连接 canary 接口不可用。')
            return verify_connection(Provider.AGY, cancel)

        worker = FunctionWorker(verify)
        signals = worker.signals
        self._agy_probe_workers[token] = (worker, signals)
        signals.succeeded.connect(
            lambda result, token=token: self._agy_probe_succeeded(token, result))
        signals.failed.connect(
            lambda _message, token=token: self._agy_probe_failed(token))
        signals.finished.connect(lambda token=token: self._agy_probe_finished(token))
        try:
            self.thread_pool.start(worker)
        except Exception:
            worker.cancel()
            self._agy_probe_workers.pop(token, None)
            self.settings_view.set_agy_probe_failure()

    def _agy_probe_succeeded(self, token, result):
        if token != self._agy_probe_generation or self._window_closing:
            return
        status = getattr(result, 'status', result)
        if not isinstance(status, ProviderStatus) or status.provider is not Provider.AGY:
            self.settings_view.set_agy_probe_failure()
            return
        self.settings_view.set_agy_probe_status(status)

    def _agy_probe_failed(self, token):
        if token == self._agy_probe_generation and not self._window_closing:
            self.settings_view.set_agy_probe_failure()

    def _agy_probe_finished(self, token):
        entry = self._agy_probe_workers.pop(token, None)
        if entry is not None:
            _worker, signals = entry
            signals.deleteLater()

    def _open_agy_model_settings(self):
        preference_error = False
        try:
            preference = self.agy_model_preferences.load()
        except AgyModelPreferenceError:
            preference = None
            preference_error = True
        dialog = AgyModelDialog(
            self.agy_model_preferences, preference, self,
            preference_error=preference_error,
        )
        key = id(dialog)
        self._agy_model_dialogs.add(key)
        dialog.load_requested.connect(
            lambda dialog=dialog: self._start_agy_model_load(dialog),
        )
        dialog.preference_saved.connect(self.settings_view.set_agy_model_preference)
        self._start_agy_model_load(dialog)
        try:
            dialog.exec()
        finally:
            self._agy_model_dialogs.discard(key)
            entry = self._agy_model_workers.get(key)
            if entry is not None:
                entry[1].cancel()
            dialog.deleteLater()

    def _start_agy_model_load(self, dialog):
        if self._window_closing:
            return
        dialog.set_loading()
        key = id(dialog)
        previous = self._agy_model_workers.get(key)
        if previous is not None:
            previous[1].cancel()
        worker = FunctionWorker(
            lambda cancel, _emit: self.agy_model_service.list_models(cancel),
        )
        signals = worker.signals
        self._agy_model_workers[key] = (dialog, worker, signals)
        signals.succeeded.connect(
            lambda models, key=key, worker=worker:
                self._agy_model_load_succeeded(key, worker, models),
        )
        signals.failed.connect(
            lambda message, key=key, worker=worker:
                self._agy_model_load_failed(key, worker, message),
        )
        signals.finished.connect(
            lambda key=key, worker=worker: self._agy_model_load_finished(key, worker),
        )
        try:
            self.thread_pool.start(worker)
        except Exception as exc:
            worker.cancel()
            self._agy_model_workers.pop(key, None)
            dialog.set_load_error(str(exc))

    def _agy_model_load_succeeded(self, key, worker, models):
        entry = self._agy_model_workers.get(key)
        if (entry is None or entry[1] is not worker or key not in self._agy_model_dialogs
                or self._window_closing):
            return
        entry[0].set_models(models)

    def _agy_model_load_failed(self, key, worker, message):
        entry = self._agy_model_workers.get(key)
        if (entry is None or entry[1] is not worker or key not in self._agy_model_dialogs
                or self._window_closing):
            return
        entry[0].set_load_error(message)

    def _agy_model_load_finished(self, key, worker):
        entry = self._agy_model_workers.get(key)
        if entry is not None and entry[1] is worker:
            self._agy_model_workers.pop(key, None)
            entry[2].deleteLater()

    def _provider_changed(self, status):
        self._set_run_enabled(self._project is not None and bool(self._sources)
                              and not self._run_review_pending)
        self.run_button.setToolTip(status.message)
        if self._active_run is None and self.run_panel.active_worker is None and not self.run_panel.run_id:
            self.run_panel.set_provider(status.provider)

    def _show_artifact_review(self):
        self.workspace.setCurrentWidget(self.project_page)


    def _provider_client(self, provider):
        client_or_registry = getattr(self.workflow, 'provider_client', None)
        resolver = getattr(client_or_registry, 'for_provider', None)
        return resolver(provider) if callable(resolver) else client_or_registry

    def _resume_run(self, run_id):
        if self._active_run is None or self._active_run.run_id != run_id:
            self._show_error('当前窗口没有可继续的运行记录。')

    def _cancel_paused_run(self, run_id):
        if self._active_run is None or self._active_run.run_id != run_id:
            self._show_error('当前窗口没有可取消的运行记录。')

    def closeEvent(self, event):
        if self._project_delete_workers:
            self._show_error('正在删除项目，请等待完成后再关闭窗口。')
            event.ignore()
            return
        # Gracefully pause all running parallel sessions so checkpoints save as PAUSED (not CANCELLED)
        running_sessions = []
        for session in tuple(self._project_sessions.values()):
            session.pause_event.set()
            if session.worker is not None:
                running_sessions.append(session)
                if hasattr(session.worker, 'cancel'):
                    session.worker.cancel()
            self._persist_session_memory(session)
        if self.run_panel.active_worker is not None:
            self.run_panel.cancel()
        if running_sessions:
            # Give active workers a brief moment to commit their PAUSED checkpoint cleanly.
            deadline = time.monotonic() + 1.2
            while any(s.worker is not None for s in running_sessions) and time.monotonic() < deadline:
                time.sleep(0.02)
        for session in running_sessions:
            if session.status is RunStatus.RUNNING:
                session.status = RunStatus.PAUSED
            self._persist_session_memory(session)
        # Revoke all active DeepSeek consents cleanly
        consents_to_revoke = dict(self._deepseek_consents)
        if self._deepseek_consent_run_id is not None and self._deepseek_consent_run_id not in consents_to_revoke:
            consents_to_revoke[self._deepseek_consent_run_id] = self._provider_client(Provider.DEEPSEEK)
        for run_id, client in consents_to_revoke.items():
            revoke = getattr(client, 'revoke_chargeable_requests', None)
            try:
                if not callable(revoke):
                    raise RuntimeError('DeepSeek 授权客户端不可用。')
                revoke(run_id)
                self._deepseek_consents.pop(run_id, None)
                if self._deepseek_consent_run_id == run_id:
                    self._deepseek_consent_run_id = None
            except Exception as exc:
                self._show_error(f'无法撤销 DeepSeek 本次运行授权：{exc}')
                event.ignore()
                return
        self._window_closing = True
        for worker, _signals in tuple(self._codex_probe_workers.values()):
            worker.cancel()
        for _dialog, worker, _signals in tuple(self._codex_model_workers.values()):
            worker.cancel()
        for _dialog, worker, _signals in tuple(self._deepseek_model_workers.values()):
            worker.cancel()
        for worker, _signals in tuple(self._agy_probe_workers.values()):
            worker.cancel()
        for _dialog, worker, _signals in tuple(self._agy_model_workers.values()):
            worker.cancel()
        for worker, _signals, _rr, _pp in tuple(self._export_workers.values()):
            worker.cancel()
        if hasattr(self, '_harmony_backdrop'):
            self._harmony_backdrop.stop()
        super().closeEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Keep the frosted glass top bar full-width edge-to-edge (no 46px FluentWindow cutout).
        title_bar = getattr(self, 'titleBar', None)
        if title_bar is not None:
            title_bar.move(0, 0)
            title_bar.resize(self.width(), title_bar.height())
            title_bar.raise_()

    def paintEvent(self, event):
        backdrop = getattr(self, '_harmony_backdrop', None)
        phase = backdrop.phase if backdrop is not None else 0.65
        mouse = backdrop.mouse_norm if backdrop is not None else (0.5, 0.25)
        painter = QPainter(self)
        paint_harmony_aurora(
            painter,
            self.rect(),
            phase=phase,
            mouse_norm=mouse,
            show_grid=True,
            show_beams=True,
        )
        painter.end()

    def _show_error(self, message):
        MessageBox('操作未完成', str(message)[:2000], self).exec()
