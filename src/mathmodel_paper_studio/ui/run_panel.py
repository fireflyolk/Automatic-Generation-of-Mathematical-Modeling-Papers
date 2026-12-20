"""Responsive run status, bounded events, and cancel/resume controls."""
from PySide6.QtCore import QThreadPool, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QListWidget, QPlainTextEdit, QProgressBar, QScrollArea,
    QSplitter, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CaptionLabel, CardWidget, PrimaryPushButton, PushButton, SubtitleLabel, TitleLabel,
)

from mathmodel_paper_studio.agents.preflight import Provider
from mathmodel_paper_studio.domain.models import RunStatus
from mathmodel_paper_studio.domain.models import StageStatus
from mathmodel_paper_studio.ui.workers import FunctionWorker
from mathmodel_paper_studio.ui.harmony_glass import apply_harmony_glass_tree, style_gradient_title
from mathmodel_paper_studio.ui.run_timeline import RunTimelineWidget
from mathmodel_paper_studio.ui.run_observer import RunObserverDialog
from mathmodel_paper_studio.ui.paper_preview import PaperPreviewDialog
from mathmodel_paper_studio.workflow.progress import ProgressKind, RunProgressReporter
from mathmodel_paper_studio.workflow.stages import PauseReason, WORKFLOW_STAGES

_STATUS_TEXT = {
    RunStatus.CREATED: '等待审核', RunStatus.RUNNING: '运行中', RunStatus.PAUSED: '已暂停（断点已保存）',
    RunStatus.COMPLETED: '已完成', RunStatus.FAILED: '运行中断', RunStatus.CANCELLED: '已停止',
}
_PROVIDER_TEXT = {
    Provider.CODEX: 'Codex',
    Provider.DEEPSEEK: 'DeepSeek API',
    Provider.AGY: 'Antigravity (AGY)',
}
_STAGE_TEXT = {
    'preflight': '运行预检', 'data_profile': '数据概况',
    'problem_decomposition': '问题拆解', 'model_proposal': '模型方案',
    'code_generation': '代码生成', 'calculation': '计算与分析',
    'result_validation': '结果验证', 'paper_drafting': '论文撰写', 'docx_qa': 'Word 质量检查',
}
_STAGE_STATUS_TEXT = {
    StageStatus.PENDING: '等待中', StageStatus.RUNNING: '运行中',
    StageStatus.PAUSED: '已暂停', StageStatus.COMPLETED: '已完成',
    StageStatus.FAILED: '失败', StageStatus.CANCELLED: '已取消',
}


def _status_detail(state):
    """Return a diagnostic only when it describes the current terminal error."""
    if state.status not in (RunStatus.PAUSED, RunStatus.FAILED):
        return ''
    detail = state.diagnostics[-1] if state.diagnostics else ''
    if state.status is RunStatus.PAUSED and state.pause_reason is not None:
        detail = detail or f'暂停原因：{state.pause_reason.value}'
    return detail


class RunPanel(QWidget):
    operation_succeeded = Signal(object)
    operation_failed = Signal(str)
    event_received = Signal(str)
    progress_event_received = Signal(object)
    state_changed = Signal(object)
    resume_requested = Signal(str)
    cancel_requested = Signal(str)
    pause_requested = Signal(str)
    project_switch_requested = Signal(str)
    operation_launched = Signal(object, object)
    artifact_access_requested = Signal()
    saved_run_refresh_requested = Signal()
    completed_run_requested = Signal()

    def __init__(self, parent=None, *, thread_pool=None):
        super().__init__(parent)
        self.thread_pool = thread_pool or QThreadPool.globalInstance()
        self.run_id = ''
        self._worker = None
        self._worker_signals = None
        self._worker_managed_externally = False
        self._current_status = RunStatus.CREATED
        self._completed_stages = 0
        self._stage_total = len(WORKFLOW_STAGES)
        self._resume_operation = None
        self._cancel_operation = None
        self._pause_operation = None
        self._has_resumable_next_stage = False
        self._resume_blocked_reason = ''
        self._run_controls_locked = False
        self._viewing_saved_run = False
        self._progress_reporter = None
        self._timeline_user_collapsed = None
        self._timeline_requested_visible = False
        self._parallel_buttons = []
        self.setObjectName('runPanel')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        self.parallel_bar_card = CardWidget(self)
        self.parallel_bar_card.setObjectName('parallelTasksBar')
        parallel_bar_layout = QHBoxLayout(self.parallel_bar_card)
        parallel_bar_layout.setContentsMargins(12, 6, 12, 6)
        parallel_bar_layout.setSpacing(8)
        self.parallel_bar_label = CaptionLabel('并行论文任务：', self.parallel_bar_card)
        parallel_bar_layout.addWidget(self.parallel_bar_label)
        self._parallel_buttons_layout = QHBoxLayout()
        self._parallel_buttons_layout.setContentsMargins(0, 0, 0, 0)
        self._parallel_buttons_layout.setSpacing(6)
        parallel_bar_layout.addLayout(self._parallel_buttons_layout, 1)
        self.parallel_bar_card.hide()
        layout.addWidget(self.parallel_bar_card)

        self.content_scroll_area = QScrollArea(self)
        self.content_scroll_area.setObjectName('runContentScrollArea')
        self.content_scroll_area.setAccessibleName('运行阶段和事件详情')
        self.content_scroll_area.setWidgetResizable(True)
        self.content_scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        content = QWidget(self.content_scroll_area)
        content.setMinimumWidth(0)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 8, 0)
        content_layout.setSpacing(14)

        summary_card = CardWidget(content)
        summary_card.setObjectName('runSummaryCard')
        summary_layout = QVBoxLayout(summary_card)
        run_title = TitleLabel('运行与审核', summary_card)
        run_title.setObjectName('runPageTitle')
        style_gradient_title(run_title)
        summary_layout.addWidget(run_title)
        self.current_agent_label = BodyLabel('当前 Agent：尚未选择', summary_card)
        self.current_agent_label.setObjectName('currentRunAgent')
        summary_layout.addWidget(self.current_agent_label)
        self.status_label = SubtitleLabel('尚未选择运行。', summary_card)
        self.status_label.setObjectName('runStatus')
        self.status_label.setWordWrap(True)
        summary_layout.addWidget(self.status_label)
        self.current_stage_label = CaptionLabel('当前阶段：等待开始', summary_card)
        self.current_stage_label.setObjectName('currentRunStage')
        summary_layout.addWidget(self.current_stage_label)
        self.progress_label = CaptionLabel('阶段进度：尚未开始', summary_card)
        self.progress_label.setObjectName('runProgressLabel')
        summary_layout.addWidget(self.progress_label)
        self.progress_bar = QProgressBar(summary_card)
        self.progress_bar.setObjectName('runProgress')
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, self._stage_total)
        self.progress_bar.setValue(0)
        summary_layout.addWidget(self.progress_bar)
        content_layout.addWidget(summary_card)

        stages_card = CardWidget(content)
        stages_layout = QVBoxLayout(stages_card)
        stages_header = QHBoxLayout()
        stages_header.addWidget(TitleLabel('阶段记录', stages_card), 1)
        self.completed_run_button = PushButton('查看最近完成的运行', stages_card)
        self.completed_run_button.setObjectName('showLastCompletedRun')
        stages_header.addWidget(self.completed_run_button)
        self.open_paper_preview_button = PushButton('实时论文预览', stages_card)
        self.open_paper_preview_button.setObjectName('openLivePaperPreview')
        self.open_paper_preview_button.setAccessibleName('打开实时论文 Word 预览窗口')
        stages_header.addWidget(self.open_paper_preview_button)
        stages_layout.addLayout(stages_header)
        self.stage_list = QListWidget()
        self.stage_list.setObjectName('runStageList')
        self.stage_list.setAccessibleName('运行阶段记录')
        self.stage_list.setMinimumHeight(90)
        stages_layout.addWidget(self.stage_list)
        content_layout.addWidget(stages_card, 1)

        events_card = CardWidget(content)
        events_layout = QVBoxLayout(events_card)
        events_header = QHBoxLayout()
        events_header.addWidget(TitleLabel('运行事件', events_card), 1)
        self.open_observer_button = PushButton('打开观察窗口', events_card)
        self.open_observer_button.setObjectName('openRunObserver')
        self.open_observer_button.setAccessibleName('打开 Agent 实时正文观察窗口')
        events_header.addWidget(self.open_observer_button)
        events_layout.addLayout(events_header)
        self.event_view = QPlainTextEdit()
        self.event_view.setObjectName('runEventView')
        self.event_view.setAccessibleName('运行事件和诊断')
        self.event_view.setReadOnly(True)
        self.event_view.document().setMaximumBlockCount(1024)
        self.event_view.setPlaceholderText('阶段事件和诊断会显示在这里。')
        events_layout.addWidget(self.event_view, 1)
        content_layout.addWidget(events_card, 1)
        self.content_scroll_area.setWidget(content)
        self.run_timeline = RunTimelineWidget(self)
        self.run_timeline.setMinimumWidth(280)
        self.run_timeline.hide()
        self.progress_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.progress_splitter.setObjectName('runProgressSplitter')
        self.progress_splitter.setChildrenCollapsible(True)
        self.content_scroll_area.setMinimumWidth(0)
        self.progress_splitter.addWidget(self.content_scroll_area)
        self.progress_splitter.addWidget(self.run_timeline)
        self.progress_splitter.setStretchFactor(0, 3)
        self.progress_splitter.setStretchFactor(1, 2)
        self.progress_splitter.setSizes([760, 420])
        self.progress_splitter.setCollapsible(0, True)
        self.progress_splitter.setCollapsible(1, False)

        timeline_actions = QHBoxLayout()
        timeline_actions.addStretch(1)
        self.timeline_toggle_button = PushButton('显示实时过程', self)
        self.timeline_toggle_button.setObjectName('toggleRunTimeline')
        self.timeline_toggle_button.setAccessibleName('显示或隐藏 Agent 实时运行过程')
        timeline_actions.addWidget(self.timeline_toggle_button)
        layout.addLayout(timeline_actions)
        layout.addWidget(self.progress_splitter, 1)
        self.progress_event_received.connect(self.run_timeline.append_event)
        self.run_observer = RunObserverDialog(self)
        self.paper_preview = PaperPreviewDialog(self)
        self.progress_event_received.connect(self.run_observer.append_event)
        self.progress_event_received.connect(self.paper_preview.append_event)
        self.open_observer_button.clicked.connect(self._open_observer)
        self.open_paper_preview_button.clicked.connect(self._open_paper_preview)
        self.timeline_toggle_button.clicked.connect(self._toggle_timeline)

        artifact_row = QHBoxLayout()
        self.artifact_access_label = CaptionLabel(
            '论文成果与产物审核位于“项目与数据”页面；关闭窗口会自动保存断点。', self,
        )
        self.artifact_access_label.setWordWrap(True)
        artifact_row.addWidget(self.artifact_access_label, 1)
        self.refresh_saved_run_button = PushButton('刷新运行记录', self)
        self.refresh_saved_run_button.setObjectName('refreshSavedRun')
        artifact_row.addWidget(self.refresh_saved_run_button)
        self.artifact_button = PushButton('查看产物审核', self)
        self.artifact_button.setObjectName('artifactReviewButton')
        self.artifact_button.setAccessibleName('查看运行产物审核')
        artifact_row.addWidget(self.artifact_button)
        layout.addLayout(artifact_row)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.cancel_button = PushButton('取消运行', self)
        self.cancel_button.setObjectName('cancelRunButton')
        self.cancel_button.setAccessibleName('取消运行')
        self.pause_button = PushButton('暂停保存', self)
        self.pause_button.setObjectName('pauseRunButton')
        self.pause_button.setAccessibleName('暂停并保存断点')
        self.pause_button.setToolTip('安全保存当前已完成阶段检查点并暂停，重启后可直接继续')
        self.resume_button = PrimaryPushButton('继续运行', self)
        self.resume_button.setObjectName('resumeRunButton')
        self.resume_button.setAccessibleName('继续运行')
        self.cancel_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        actions.addStretch(1)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.pause_button)
        actions.addWidget(self.resume_button)
        layout.addLayout(actions)
        self.artifact_button.clicked.connect(self.artifact_access_requested.emit)
        self.refresh_saved_run_button.clicked.connect(self.saved_run_refresh_requested.emit)
        self.completed_run_button.clicked.connect(self.completed_run_requested.emit)
        self.cancel_button.clicked.connect(self.cancel)
        self.pause_button.clicked.connect(self.pause)
        self.resume_button.clicked.connect(self.resume)
        apply_harmony_glass_tree(self)

    def begin_progress_run(self, run_id: str) -> RunProgressReporter:
        run_id = str(run_id)
        if self._progress_reporter is not None and self._progress_reporter.run_id == run_id:
            self.set_run_id(run_id)
            return self._progress_reporter
        self.set_run_id(run_id)
        self.run_timeline.reset_for_run(run_id)
        self.run_observer.reset_for_run(run_id)
        self.paper_preview.reset_for_run(run_id)
        self._progress_reporter = RunProgressReporter(
            run_id, self.progress_event_received.emit,
        )
        return self._progress_reporter

    def _open_observer(self):
        self.run_observer.show()
        self.run_observer.raise_()
        self.run_observer.activateWindow()

    def _open_paper_preview(self):
        self.paper_preview.open_preview()

    def closeEvent(self, event):
        self.run_observer.close()
        self.paper_preview.close()
        super().closeEvent(event)

    def _set_timeline_visible(self, visible):
        visible = bool(visible)
        changed = visible != self._timeline_requested_visible
        self._timeline_requested_visible = visible
        self.run_timeline.setVisible(visible)
        self.timeline_toggle_button.setText(
            '隐藏实时过程' if visible else '显示实时过程')
        if visible and changed:
            width = max(320, self.progress_splitter.width())
            side = min(460, max(280, width // 3))
            self.progress_splitter.setSizes([max(0, width - side), side])

    def _toggle_timeline(self):
        visible = not self.run_timeline.isVisible()
        self._timeline_user_collapsed = not visible
        self._set_timeline_visible(visible)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._timeline_user_collapsed is None:
            self._set_timeline_visible(self.width() >= 900)
        else:
            self._set_timeline_visible(not self._timeline_user_collapsed)

    @property
    def active_worker(self):
        return self._worker

    @property
    def current_status(self):
        return self._current_status

    @property
    def progress_reporter(self):
        return self._progress_reporter

    def set_run_id(self, run_id: str):
        self.run_id = str(run_id)

    def set_run_controls_locked(self, locked: bool):
        self._run_controls_locked = bool(locked)
        self._refresh_controls()

    def set_provider(self, provider):
        try:
            provider = Provider(provider)
        except (TypeError, ValueError):
            label = '未支持的 Agent'
        else:
            label = _PROVIDER_TEXT.get(provider, '未支持的 Agent')
        self.current_agent_label.setText(f'当前 Agent：{label}')

    def set_run_state(self, status, message: str = ''):
        status = RunStatus(status)
        if status is not RunStatus.PAUSED:
            self._resume_blocked_reason = ''
            self.resume_button.setToolTip('')
        self._current_status = status
        self.status_label.setText(message or _STATUS_TEXT[status])
        if status is RunStatus.RUNNING:
            self.progress_bar.setRange(0, 0)
            self.progress_label.setText('阶段进度：后台任务正在处理')
            self.current_stage_label.setText('当前阶段：后台运行中')
        else:
            self.progress_bar.setRange(0, self._stage_total)
            value = self._stage_total if status is RunStatus.COMPLETED else self._completed_stages
            self.progress_bar.setValue(value)
            self.progress_label.setText(f'阶段进度：{value}/{self._stage_total} 个阶段完成')
        if status is RunStatus.PAUSED:
            self.current_stage_label.setText('当前阶段：已暂停')
        elif status in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED):
            self.current_stage_label.setText('当前阶段：无（本次运行已结束）')
        self._refresh_controls()
        self.state_changed.emit(status)

    def set_parallel_sessions(self, items, active_project_id=None):
        """Render clickable pills for concurrently tracked paper runs."""
        for button in self._parallel_buttons:
            self._parallel_buttons_layout.removeWidget(button)
            button.deleteLater()
        self._parallel_buttons.clear()
        while self._parallel_buttons_layout.count():
            child = self._parallel_buttons_layout.takeAt(0)
            if child.widget() is not None:
                child.widget().deleteLater()
        if not items:
            self.parallel_bar_card.hide()
            return
        running_count = sum(1 for item in items if item.get('running'))
        paused_count = sum(1 for item in items if item.get('status') is RunStatus.PAUSED)
        self.parallel_bar_label.setText(
            f'并行任务（运行中 {running_count} / 断点 {paused_count}）：'
        )
        for item in items[:5]:
            project_id = item['project_id']
            title = str(item.get('title') or project_id)[:12]
            running = bool(item.get('running'))
            status = item.get('status')
            dot = '●' if running else ('○' if status is RunStatus.PAUSED else '✓')
            state_txt = '运行中' if running else _STATUS_TEXT.get(status, '')
            button = (
                PrimaryPushButton(f'{dot} {title} · {state_txt}', self.parallel_bar_card)
                if project_id == active_project_id
                else PushButton(f'{dot} {title} · {state_txt}', self.parallel_bar_card)
            )
            button.setToolTip(f'切换到项目「{item.get("title") or project_id}」的运行面板')
            button.clicked.connect(
                lambda _checked=False, pid=project_id: self.project_switch_requested.emit(pid),
            )
            self._parallel_buttons_layout.addWidget(button)
            self._parallel_buttons.append(button)
        self._parallel_buttons_layout.addStretch(1)
        apply_harmony_glass_tree(self.parallel_bar_card)
        self.parallel_bar_card.show()

    def set_pause_operation(self, pause_operation):
        self._pause_operation = pause_operation
        self._refresh_controls()

    def set_worker_managed_externally(self, managed: bool):
        self._worker_managed_externally = bool(managed)

    def detach_active_worker(self):
        """Detach UI slots from the current worker without stopping it."""
        worker, signals = self._worker, self._worker_signals
        if signals is not None:
            for signal, slot in (
                (signals.event_received, self._on_event),
                (signals.succeeded, self._on_success),
                (signals.failed, self._on_failure),
                (signals.finished, self._on_finished),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self._worker = None
        self._worker_signals = None
        self._worker_managed_externally = False
        self._pause_operation = None
        self._refresh_controls()
        return worker, signals

    def attach_active_worker(
        self,
        worker,
        signals,
        *,
        run_id: str,
        provider,
        status=RunStatus.RUNNING,
        status_text: str = '',
        completed_stages: int = 0,
        stage_lines=(),
        event_lines=(),
        progress_events=(),
        resume_operation=None,
        cancel_operation=None,
        pause_operation=None,
    ):
        """Attach an already-running background project session to this panel."""
        if self._worker is not None and self._worker is not worker:
            self.detach_active_worker()
        self._viewing_saved_run = False
        self._resume_operation = resume_operation
        self._cancel_operation = cancel_operation
        self._pause_operation = pause_operation
        self._completed_stages = int(completed_stages)
        self._has_resumable_next_stage = True
        self.begin_progress_run(run_id)
        self.set_provider(provider)
        self.stage_list.clear()
        for line in stage_lines:
            self.stage_list.addItem(line)
        self.event_view.clear()
        if event_lines:
            self.event_view.setPlainText('\n'.join(event_lines[-200:]))
        for progress_event in progress_events:
            self.run_timeline.append_event(progress_event)
            self.run_observer.append_event(progress_event)
            self.paper_preview.append_event(progress_event)
        self._worker = worker
        self._worker_signals = signals
        self._worker_managed_externally = True
        if signals is not None:
            signals.event_received.connect(self._on_event)
            signals.succeeded.connect(self._on_success)
            signals.failed.connect(self._on_failure)
            signals.finished.connect(self._on_finished)
        self.set_run_state(status, status_text)

    def _refresh_controls(self):
        active = self._worker is not None
        status_text = self.status_label.text()
        stopping = ('正在取消' in status_text) or ('正在暂停' in status_text)
        self.refresh_saved_run_button.setEnabled(not active)
        self.completed_run_button.setEnabled(not active)
        self.cancel_button.setEnabled(
            not self._run_controls_locked and not self._viewing_saved_run
            and (active or self._current_status in (RunStatus.CREATED, RunStatus.RUNNING, RunStatus.PAUSED))
            and not stopping)
        self.pause_button.setEnabled(
            not self._run_controls_locked and not self._viewing_saved_run
            and active and not stopping)
        can_resume_status = (
            self._current_status is RunStatus.PAUSED
            or (
                self._resume_operation is not None
                and self._has_resumable_next_stage
                and self._current_status in (RunStatus.RUNNING, RunStatus.CANCELLED, RunStatus.FAILED)
            )
        )
        self.resume_button.setEnabled(
            not self._run_controls_locked and not self._viewing_saved_run
            and not self._resume_blocked_reason and not active
            and can_resume_status)

    def clear_saved_run(self):
        if self.run_id:
            self.begin_progress_run('no-saved-run')
        self._progress_reporter = None
        self.set_run_id('')
        self._resume_operation = self._cancel_operation = self._pause_operation = None
        self._has_resumable_next_stage = False
        self._viewing_saved_run = False
        self._completed_stages = 0
        self.stage_list.clear()
        self.event_view.clear()
        self.set_run_state(RunStatus.CREATED, '尚未选择运行。')
        self.cancel_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self.current_stage_label.setText('当前阶段：等待开始')

    def show_saved_run(self, state, *, read_only=True, resume_operation=None,
                       cancel_operation=None, pause_operation=None, recent_events=()):
        if read_only or resume_operation is not None:
            self._resume_operation = resume_operation
            self._cancel_operation = cancel_operation
            self._pause_operation = pause_operation
        self._viewing_saved_run = read_only
        reporter = self.begin_progress_run(state.run_id)
        self.set_workflow_state(state)
        if read_only and state.status is RunStatus.RUNNING:
            self.status_label.setText('最近保存状态为运行中。可刷新运行记录查看进度。')
        elif read_only and state.status is RunStatus.PAUSED:
            self.resume_button.setToolTip('此窗口仅查看已保存记录。请在原运行窗口继续。')
        elif not read_only and state.next_stage is not None and resume_operation is not None:
            stage_name = _STAGE_TEXT.get(state.next_stage.value, state.next_stage.value)
            if state.status in (RunStatus.CANCELLED, RunStatus.FAILED, RunStatus.RUNNING):
                self.status_label.setText(
                    f'已恢复断点（已完成 {self._completed_stages}/{self._stage_total} 阶段），'
                    f'点击「继续运行」可从「{stage_name}」接续。'
                )
            self.resume_button.setToolTip(
                f'从第 {self._completed_stages + 1}/{self._stage_total} 阶段（{stage_name}）接续运行'
            )
        self.event_view.clear()
        if recent_events:
            for line in recent_events[-50:]:
                self.event_view.appendPlainText(str(line))
        self.event_view.appendPlainText(
            f'已从本地断点恢复运行记录（已完成 {self._completed_stages}/{self._stage_total} 个阶段）。'
        )
        for artifact in state.artifacts:
            if self.run_timeline.set_artifact_review_status(
                    artifact.evidence_id, 'pending', '等待重新校验'):
                continue
            reporter.emit(ProgressKind.ARTIFACT_CREATED, '已恢复保存的运行产物',
                          stage=artifact.stage, attempt=artifact.attempt, artifact=artifact)

    def set_workflow_state(self, state):
        self._resume_blocked_reason = ''
        self.resume_button.setToolTip('')
        self.set_run_id(state.run_id)
        self.set_provider(state.provider)
        self.stage_list.clear()
        for record in state.stage_records:
            stage = _STAGE_TEXT.get(record.stage.value, record.stage.value)
            status = _STAGE_STATUS_TEXT.get(record.status, record.status.value)
            self.stage_list.addItem(f'{stage}：{status}（尝试 {record.attempt + 1}）')
        self._completed_stages = len({
            record.stage for record in state.stage_records
            if record.status is StageStatus.COMPLETED
        })
        self._has_resumable_next_stage = state.next_stage is not None
        if state.next_stage is not None:
            stage = _STAGE_TEXT.get(state.next_stage.value, state.next_stage.value)
            self.stage_list.addItem(f'下一阶段：{stage}')
        detail = _status_detail(state)
        self.set_run_state(state.status, _STATUS_TEXT[state.status] + (f'：{detail}' if detail else ''))
        if state.status is RunStatus.PAUSED and state.pause_reason is PauseReason.ADAPTER_UNAVAILABLE:
            self._resume_blocked_reason = (
                '本机受控 Python 隔离尚未通过预检，生成代码没有执行；请先完成运行环境验收。')
            self.resume_button.setToolTip(self._resume_blocked_reason)
        self._refresh_controls()
        if state.next_stage is not None:
            stage = _STAGE_TEXT.get(state.next_stage.value, state.next_stage.value)
            self.current_stage_label.setText(f'当前阶段：{stage}')
        else:
            self.current_stage_label.setText('当前阶段：无（本次运行已结束）')

    def start_operation(self, operation, *, resume_operation=None, cancel_operation=None):
        if self._worker is not None:
            raise RuntimeError('已有后台任务正在运行。')
        if not callable(operation):
            raise TypeError('运行任务必须是可调用对象。')
        self._viewing_saved_run = False
        self._resume_operation = resume_operation
        self._cancel_operation = cancel_operation
        self._launch(operation)

    def _launch(self, operation):
        self._worker = FunctionWorker(operation)
        self._worker_signals = self._worker.signals
        self._worker_managed_externally = False
        self._worker_signals.event_received.connect(self._on_event)
        self._worker_signals.succeeded.connect(self._on_success)
        self._worker_signals.failed.connect(self._on_failure)
        self._worker_signals.finished.connect(self._on_finished)
        self.set_run_state(RunStatus.RUNNING)
        self.operation_launched.emit(self._worker, self._worker_signals)
        self.thread_pool.start(self._worker)

    def _on_event(self, text: str):
        self.event_view.appendPlainText(text)
        self.event_received.emit(text)

    def _on_success(self, result):
        self.operation_succeeded.emit(result)
        if hasattr(result, 'stage_records') and hasattr(result, 'status'):
            self.set_workflow_state(result)
        elif isinstance(result, RunStatus):
            self.set_run_state(result)
        elif self._worker is not None and self._worker.cancel_event.is_set():
            self.set_run_state(RunStatus.CANCELLED, '运行已取消。')
        else:
            self.set_run_state(RunStatus.COMPLETED, '后台任务已完成。')

    def _on_failure(self, message: str):
        self.set_run_state(RunStatus.FAILED, f'运行失败：{message}')
        self.operation_failed.emit(message)

    def _on_finished(self):
        self._worker = None
        signals, self._worker_signals = self._worker_signals, None
        managed = self._worker_managed_externally
        self._worker_managed_externally = False
        if signals is not None and not managed:
            signals.deleteLater()
        self._refresh_controls()
        self.state_changed.emit(self._current_status)

    def pause(self):
        if self._run_controls_locked or self._viewing_saved_run:
            return
        if self._worker is None:
            return
        if callable(self._pause_operation):
            self._pause_operation()
        else:
            self.pause_requested.emit(self.run_id)
            self._worker.cancel()
        self.status_label.setText('正在保存断点并暂停；当前阶段完成后将安全暂停，下次可直接继续。')
        self.pause_button.setEnabled(False)
        self.cancel_button.setEnabled(False)

    def cancel(self):
        if self._run_controls_locked or self._viewing_saved_run:
            return
        if self._worker is not None:
            self._worker.cancel()
            self.status_label.setText('正在取消；当前阶段收到取消信号后会停止。')
            self.cancel_button.setEnabled(False)
            self.pause_button.setEnabled(False)
            return
        if self.run_id:
            if self._cancel_operation is not None:
                self._launch(self._cancel_operation)
            else:
                self.cancel_requested.emit(self.run_id)

    def resume(self):
        if (self._run_controls_locked or self._viewing_saved_run
                or self._resume_blocked_reason or self._worker is not None):
            return
        if self._resume_operation is not None:
            self._launch(self._resume_operation)
        elif self.run_id:
            self.resume_requested.emit(self.run_id)
