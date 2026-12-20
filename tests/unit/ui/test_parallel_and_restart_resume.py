"""Isolated Qt process tests for parallel multi-paper execution and restart-safe resume."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(r'F:\MathModelPaperStudio\tmp\mathmodel-paper-studio-tests\ui-parallel-restart')
_CHILD_FLAG = 'MATHMODEL_PARALLEL_RESTART_CHILD'


if os.environ.get(_CHILD_FLAG) == '1':
    from PySide6.QtCore import QThreadPool
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from mathmodel_paper_studio.agents.preflight import Provider
    from mathmodel_paper_studio.bootstrap.paths import AppPaths
    from mathmodel_paper_studio.domain.models import Run, RunStatus, Stage, StageStatus
    from mathmodel_paper_studio.execution.python_runner import RunArtifactLayout
    from mathmodel_paper_studio.ui.main_window import MainWindow
    from mathmodel_paper_studio.workflow.checkpoint import CheckpointStore
    from mathmodel_paper_studio.workflow.stages import (
        ArtifactDigest, PauseReason, StageResult, WORKFLOW_STAGES, WorkflowState,
    )

    APP = None

    class _ParallelFakeWorkflow:
        def __init__(self, both_running: threading.Barrier, release: threading.Event):
            self.provider_client = None
            self.both_running = both_running
            self.release = release
            self.started_threads: dict[str, int] = {}

        def start(self, project_id, run_id, sources, selected_ids, *,
                  cancel_event=None, pause_event=None, progress=None):
            self.started_threads[project_id] = threading.get_ident()
            try:
                self.both_running.wait(timeout=5.0)
            except threading.BrokenBarrierError:
                pass
            self.release.wait(timeout=5.0)
            run = Run(run_id, project_id, Provider.CODEX, RunStatus.CREATED, f'90_runs/{run_id}')
            state = WorkflowState.initial(run).start()
            if pause_event is not None and pause_event.is_set():
                return state.pause(PauseReason.USER_PAUSED, '用户暂停保存断点。')
            return state.record(StageResult(Stage.PREFLIGHT, 0, StageStatus.COMPLETED))

        def resume(self, *args, **kwargs):
            return RunStatus.COMPLETED

        def cancel(self, *args, **kwargs):
            return RunStatus.CANCELLED

    class ParallelAndRestartTests(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            global APP
            ROOT.mkdir(parents=True, exist_ok=True)
            APP = QApplication.instance() or QApplication([])

        @classmethod
        def tearDownClass(cls):
            APP.closeAllWindows()
            APP.processEvents()
            QThreadPool.globalInstance().waitForDone(5000)

        def test_two_papers_execute_in_parallel_and_stay_clean_when_switching(self):
            temp = tempfile.TemporaryDirectory(dir=ROOT)
            self.addCleanup(temp.cleanup)
            paths = AppPaths(Path(temp.name) / 'app')
            barrier = threading.Barrier(2)
            release = threading.Event()
            self.addCleanup(release.set)
            wf = _ParallelFakeWorkflow(barrier, release)
            pool = QThreadPool()
            pool.setMaxThreadCount(4)
            self.addCleanup(pool.waitForDone, 5000)
            window = MainWindow(paths, workflow_engine=wf, thread_pool=pool)
            self.addCleanup(window.close)
            self.assertFalse(window.data_root_label.isVisible())

            proj_a = window.project_service.create('并行论文A', '题目 A 内容', [])
            proj_b = window.project_service.create('并行论文B', '题目 B 内容', [])
            window._load_projects()

            # Wait for initial selection load
            deadline = time.monotonic() + 5
            while (window._project_load_workers or window._project is None) and time.monotonic() < deadline:
                QTest.qWait(10)

            # Start Run A on Project A
            window._project = proj_a
            run_a = Run('1' * 32, proj_a.project_id, Provider.CODEX, RunStatus.CREATED, f'90_runs/{"1" * 32}')
            window._start_run(run_a, (), ())

            # Start Run B on Project B WHILE Run A is still running!
            window._project = proj_b
            run_b = Run('2' * 32, proj_b.project_id, Provider.CODEX, RunStatus.CREATED, f'90_runs/{"2" * 32}')
            window._start_run(run_b, (), ())

            # Wait until both workers hit the barrier simultaneously on separate threads
            deadline = time.monotonic() + 5
            while len(wf.started_threads) < 2 and time.monotonic() < deadline:
                QTest.qWait(10)

            self.assertEqual(2, len(wf.started_threads))
            self.assertNotEqual(
                wf.started_threads[proj_a.project_id],
                wf.started_threads[proj_b.project_id],
            )
            self.assertIn('并行运行中：2', window._harmony_status_chip.text())
            self.assertFalse(window.run_panel.parallel_bar_card.isHidden())

            release.set()
            pool.waitForDone(5000)
            APP.processEvents()

        def test_reopening_app_restores_last_project_and_enables_resume_on_cancelled_checkpoint(self):
            temp = tempfile.TemporaryDirectory(dir=ROOT)
            self.addCleanup(temp.cleanup)
            paths = AppPaths(Path(temp.name) / 'app')
            pool = QThreadPool()
            self.addCleanup(pool.waitForDone, 5000)

            first = MainWindow(paths, thread_pool=pool)
            proj1 = first.project_service.create('项目一', '题目1', [])
            proj2 = first.project_service.create('项目二断点恢复', '题目2', [])
            # Save a previously CANCELLED run with 3 completed stages on proj2
            run = Run('3' * 32, proj2.project_id, Provider.CODEX, RunStatus.CREATED, f'90_runs/{"3" * 32}')
            first.runs.add(run)
            layout = RunArtifactLayout.create(paths, proj2, run)
            store = CheckpointStore(layout, first.runs)
            state = WorkflowState.initial(run).start()
            store.persist(state, run)
            for idx, st in enumerate((Stage.PREFLIGHT, Stage.DATA_PROFILE, Stage.PROBLEM_DECOMPOSITION)):
                p = layout.root / f'{st.value}.json'
                p.write_text('{"ok": true}', encoding='utf-8')
                raw = p.read_bytes()
                dig = ArtifactDigest(
                    layout.project_relative(f'{st.value}.json'),
                    hashlib.sha256(raw).hexdigest(), f'ev-{idx}', 'stage_output',
                    st, 0, idx + 1, len(raw),
                )
                state = state.record(StageResult(st, 0, StageStatus.COMPLETED), (dig,))
                store.persist(state, first.runs.get(run.run_id))
            state = state.cancel()
            store.persist(state, first.runs.get(run.run_id))
            first.run_memory.save_last_project_id(proj2.project_id)
            first.close()

            # Reopen fresh MainWindow -> should auto-select proj2, enable Resume, and avoid boilerplate QA noise!
            second = MainWindow(paths, thread_pool=pool)
            self.addCleanup(second.close)
            deadline = time.monotonic() + 10
            while (second._project_load_workers or not second.run_panel.run_id
                   or second._artifact_review_workers) and time.monotonic() < deadline:
                QTest.qWait(15)

            self.assertEqual(proj2.project_id, second._project.project_id)
            self.assertEqual(run.run_id, second.run_panel.run_id)
            self.assertTrue(second.run_panel.resume_button.isEnabled())
            self.assertNotIn('数学结论和数值尚未独立验证', second.qa_summary.text())
            self.assertNotIn('Word 页面渲染：未执行', second.qa_summary.text())
            self.assertIn('已完成 3/9', second.qa_summary.text())

else:
    class ParallelAndRestartProcessTests(unittest.TestCase):
        def test_parallel_and_restart_contracts_in_isolated_qt_process(self):
            ROOT.mkdir(parents=True, exist_ok=True)
            env = dict(os.environ)
            env.update({
                _CHILD_FLAG: '1',
                'QT_QPA_PLATFORM': 'offscreen',
                'PYTHONPATH': os.pathsep.join((
                    str(Path(__file__).resolve().parents[3]),
                    str(Path(__file__).resolve().parents[3] / 'src'),
                )),
                'TEMP': str(ROOT), 'TMP': str(ROOT), 'TMPDIR': str(ROOT),
                'PYTHONPYCACHEPREFIX': str(ROOT / 'pycache'),
                'PYTHONIOENCODING': 'utf-8',
                'XDG_CACHE_HOME': str(ROOT / 'qt-cache'),
            })
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve())],
                cwd=Path(__file__).resolve().parents[3],
                env=env, capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=45, check=False,
            )
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn('Ran 2 tests', result.stderr)


if __name__ == '__main__':
    unittest.main()
