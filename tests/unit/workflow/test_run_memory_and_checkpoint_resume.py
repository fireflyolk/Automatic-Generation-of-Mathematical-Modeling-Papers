"""Unit tests for restart-safe run memory, graceful pause, and checkpoint continuation."""
from __future__ import annotations

import hashlib
import tempfile
import threading
import unittest
from pathlib import Path

from mathmodel_paper_studio.agents.preflight import Provider
from mathmodel_paper_studio.bootstrap.paths import AppPaths
from mathmodel_paper_studio.domain.models import Run, RunStatus, SourceFile, Stage, StageStatus
from mathmodel_paper_studio.projects.project_service import ProjectService
from mathmodel_paper_studio.storage.database import Database
from mathmodel_paper_studio.storage.repositories import ProjectRepository, RunRepository
from mathmodel_paper_studio.workflow.engine import WorkflowEngine
from mathmodel_paper_studio.workflow.run_memory import ProjectMemoryRecord, RunSessionMemory
from mathmodel_paper_studio.workflow.stages import PauseReason, StageOutput, StageResult, WORKFLOW_STAGES

ROOT = Path(r'F:\MathModelPaperStudio\tmp\mathmodel-paper-studio-tests\run-memory-resume')


class _TestWorkflowEngine(WorkflowEngine):
    def __init__(self, paths, projects, runs, *, executed, pause_on_stage=None,
                 pause_event=None, cancel_event=None, cancel_only=False):
        super().__init__(paths, projects, runs)
        self.executed = executed
        self.pause_on_stage = pause_on_stage
        self.pause_event = pause_event
        self.cancel_event = cancel_event
        self.cancel_only = cancel_only

    def _execute_stage(self, context, artifact_directory, cancel_event=None):
        self.executed.append(context.stage)
        if context.stage is self.pause_on_stage:
            if not self.cancel_only and self.pause_event is not None:
                self.pause_event.set()
            if self.cancel_event is not None:
                self.cancel_event.set()
        output = StageOutput(
            f'stage-{context.stage.value}.json',
            f'{{"stage": "{context.stage.value}"}}'.encode('utf-8'),
            kind='stage_output',
        )
        return StageResult(context.stage, context.attempt, StageStatus.COMPLETED, outputs=(output,))


class RunMemoryAndCheckpointResumeTests(unittest.TestCase):
    def setUp(self):
        ROOT.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.paths = AppPaths(Path(self.temp.name) / 'app')
        self.paths.ensure_directories()
        self.db = Database(self.paths)
        self.db.migrate()
        self.projects = ProjectRepository(self.db)
        self.runs = RunRepository(self.db)
        self.service = ProjectService(self.paths, self.projects)

    def _create_project_with_sources(self, title='断点记忆测试项目'):
        project = self.service.create(title, '这是竞赛题目内容，要求建立优化模型并分析灵敏度。', [])
        project_root = self.paths.root / project.relative_path
        problem_path = project_root / '00_inputs' / 'problem-v0001.txt'
        content = problem_path.read_bytes()
        source = SourceFile(
            'src-problem-1', project.project_id, '00_inputs/problem-v0001.txt',
            hashlib.sha256(content).hexdigest(), len(content), 'problem',
        )
        return project, (source,)

    def test_run_session_memory_persists_last_project_and_records_across_restarts(self):
        mem1 = RunSessionMemory(self.paths)
        self.assertIsNone(mem1.load_last_project_id())
        mem1.save_last_project_id('proj-abc')
        mem1.save_project(ProjectMemoryRecord(
            project_id='proj-abc',
            run_id='run-123',
            provider='codex',
            selected_source_ids=('s1', 's2'),
            recent_events=('阶段 1 完成', '断点已保存'),
            status='paused',
            updated_at=1234.5,
        ))

        mem2 = RunSessionMemory(self.paths)
        self.assertEqual('proj-abc', mem2.load_last_project_id())
        loaded = mem2.load_project('proj-abc')
        self.assertIsNotNone(loaded)
        self.assertEqual('run-123', loaded.run_id)
        self.assertEqual(('s1', 's2'), loaded.selected_source_ids)
        self.assertEqual(('阶段 1 完成', '断点已保存'), loaded.recent_events)
        self.assertEqual('paused', loaded.status)

        mem2.remove_project('proj-abc')
        self.assertIsNone(mem2.load_project('proj-abc'))
        self.assertIsNone(mem2.load_last_project_id())

    def test_graceful_pause_event_saves_paused_checkpoint_and_resumes_without_rerunning_stages(self):
        project, sources = self._create_project_with_sources('优雅暂停续跑测试')
        executed = []
        pause_event = threading.Event()
        cancel_event = threading.Event()
        engine = _TestWorkflowEngine(
            self.paths, self.projects, self.runs,
            executed=executed,
            pause_on_stage=Stage.PROBLEM_DECOMPOSITION,
            pause_event=pause_event,
            cancel_event=cancel_event,
        )

        run = Run('a' * 32, project.project_id, Provider.CODEX, RunStatus.CREATED, f'90_runs/{"a" * 32}')
        self.runs.add(run)

        paused_state = engine.start(
            project.project_id, run.run_id, sources, (sources[0].source_id,),
            cancel_event=cancel_event, pause_event=pause_event,
        )
        self.assertIs(paused_state.status, RunStatus.PAUSED)
        self.assertIs(paused_state.pause_reason, PauseReason.USER_PAUSED)
        self.assertEqual(
            [Stage.PREFLIGHT, Stage.DATA_PROFILE, Stage.PROBLEM_DECOMPOSITION],
            executed,
        )
        self.assertIs(paused_state.next_stage, Stage.MODEL_PROPOSAL)

        # Resume in a brand new engine instance (simulating app restart)
        pause_event.clear()
        cancel_event.clear()
        restarted_engine = _TestWorkflowEngine(
            self.paths, self.projects, self.runs, executed=executed,
        )
        completed_state = restarted_engine.resume(
            run.run_id, sources, (sources[0].source_id,),
        )
        self.assertIs(completed_state.status, RunStatus.COMPLETED)
        self.assertEqual(list(WORKFLOW_STAGES), executed)

    def test_continue_from_checkpoint_resumes_previously_cancelled_run_without_repeating_completed_stages(self):
        project, sources = self._create_project_with_sources('历史取消接续测试')
        executed = []
        cancel_event = threading.Event()
        engine = _TestWorkflowEngine(
            self.paths, self.projects, self.runs,
            executed=executed,
            pause_on_stage=Stage.PROBLEM_DECOMPOSITION,
            cancel_event=cancel_event,
            cancel_only=True,
        )

        old_run = Run('b' * 32, project.project_id, Provider.CODEX, RunStatus.CREATED, f'90_runs/{"b" * 32}')
        self.runs.add(old_run)
        cancelled_state = engine.start(
            project.project_id, old_run.run_id, sources, (sources[0].source_id,),
            cancel_event=cancel_event,
        )
        self.assertIs(cancelled_state.status, RunStatus.CANCELLED)
        self.assertEqual(3, len(executed))

        # Now continue from the cancelled run's verified completed stages (stages 1-2 committed; stage 3 was cancelled)!
        resumed_executed = []
        resume_engine = _TestWorkflowEngine(
            self.paths, self.projects, self.runs, executed=resumed_executed,
        )
        new_run = Run('c' * 32, project.project_id, Provider.CODEX, RunStatus.CREATED, f'90_runs/{"c" * 32}')
        continued = resume_engine.continue_from_checkpoint(
            old_run.run_id, new_run, sources, (sources[0].source_id,),
        )
        self.assertIs(continued.status, RunStatus.COMPLETED)
        self.assertEqual(new_run.run_id, continued.run_id)
        # Committed stages (PREFLIGHT, DATA_PROFILE) were NOT re-run; resumed cleanly from PROBLEM_DECOMPOSITION!
        self.assertEqual(list(WORKFLOW_STAGES[2:]), resumed_executed)


if __name__ == '__main__':
    unittest.main()
