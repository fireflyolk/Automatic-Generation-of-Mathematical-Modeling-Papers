import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from mathmodel_paper_studio.agents.agy_model_preferences import (
    AgyModelPreference,
    AgyModelPreferenceError,
    AgyModelPreferenceStore,
)
from mathmodel_paper_studio.agents.agy_text_service import (
    AgyModelInfo,
    AgyRequestError,
    AgyScopeError,
    AgyTextService,
    _build_agy_env,
    _parse_models_output,
    _parse_windows_proxy_server,
)
from mathmodel_paper_studio.agents.preflight import Provider, UnavailableReason
from mathmodel_paper_studio.agents.protocol import EventKind
from mathmodel_paper_studio.bootstrap.paths import APPROVED_BASE, AppPaths
from mathmodel_paper_studio.domain.models import Project, Run, RunStatus, SourceFile, Stage
from mathmodel_paper_studio.ui.run_review import RunReviewDialog, RunReviewModel
from mathmodel_paper_studio.ui.settings_view import SettingsView
from mathmodel_paper_studio.workflow.context_builder import ContextInput, StageContext

ROOT = Path(APPROVED_BASE) / 'tmp/mathmodel-paper-studio-20261015'
APP = None


class _FakeStdin(io.StringIO):
    def close(self):
        self.written = self.getvalue()
        super().close()


class _FakePopen:
    def __init__(self, stdout_lines, stderr_lines=(), returncode=0):
        self.stdin = _FakeStdin()
        self.stdout = iter(stdout_lines)
        self.stderr = iter(stderr_lines)
        self.returncode = returncode
        self.args = None
        self.cwd = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass


class AgyTextServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global APP
        ROOT.mkdir(parents=True, exist_ok=True)
        APP = QApplication.instance() or QApplication([])

    def _make_paths(self, temporary: str) -> AppPaths:
        paths = AppPaths(Path(temporary) / 'studio-data')
        paths.ensure_directories()
        return paths

    def _make_project_and_source(self, paths: AppPaths):
        project = Project('proj_agy', 'AGY Test', 'projects/proj_agy')
        project_root = paths.root / project.relative_path
        src_rel = '01_raw/problem.txt'
        src_path = project_root / src_rel
        src_path.parent.mkdir(parents=True, exist_ok=True)
        content = 'Solve the optimization problem.'.encode('utf-8')
        src_path.write_bytes(content)
        source = SourceFile(
            'src_problem',
            project.project_id,
            src_rel,
            hashlib.sha256(content).hexdigest(),
            len(content),
            'problem',
        )
        run = Run('run_agy', project.project_id, Provider.AGY, RunStatus.CREATED, '90_runs/run_agy')
        return project, run, project_root, src_path, source

    def test_model_preferences_store_roundtrip_and_clear(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            paths = self._make_paths(temporary)
            store = AgyModelPreferenceStore(paths)
            self.assertIsNone(store.load())
            pref = AgyModelPreference(model='gemini-4-neon-high', effort='high')
            store.save(pref)
            self.assertEqual(store.load(), pref)
            store.clear()
            self.assertIsNone(store.load())
            with self.assertRaises(AgyModelPreferenceError):
                AgyModelPreference(model='bad model with spaces', effort='high')
            with self.assertRaises(AgyModelPreferenceError):
                AgyModelPreference(model='gemini-4-neon-high', effort='invalid-effort')

    def test_parse_models_output_handles_table_and_plain_ids(self):
        sample = (
            'Fetching models...\n'
            'Available models:\n'
            '  gemini-4-neon-high       Gemini Neon (High)\n'
            '  claude-opus-5-5-high\tClaude Opus 5.5 (High)\n'
            '  gemini-4-carbon-high\n'
            '  gemini-4-neon-high       Duplicate\n'
        )
        models = _parse_models_output(sample)
        ids = [m.id for m in models]
        self.assertIn('gemini-4-neon-high', ids)
        self.assertIn('claude-opus-5-5-high', ids)
        self.assertIn('gemini-4-carbon-high', ids)
        self.assertEqual(len(ids), len(set(ids)))

    def test_probe_missing_cli_returns_cli_missing(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            paths = self._make_paths(temporary)
            service = AgyTextService(paths, executable_locator=lambda: None)
            status = service.probe()
            self.assertFalse(status.available)
            self.assertIs(status.reason, UnavailableReason.CLI_MISSING)
            self.assertIs(status.provider, Provider.AGY)

    def test_probe_and_verify_connection_succeed_with_canary(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            paths = self._make_paths(temporary)
            fake_exe = paths.temp / 'agy.exe'
            fake_exe.write_bytes(b'MZ')
            service = AgyTextService(paths, executable_locator=lambda: fake_exe)

            version_cp = subprocess.CompletedProcess(
                [str(fake_exe), '--version'], 0, 'Antigravity CLI 1.5.22\n', '',
            )
            canary_stdout = json.dumps({'status': 'SUCCESS', 'response': 'AGY_CONNECTION_OK\n'}) + '\n'
            with patch('mathmodel_paper_studio.agents.agy_text_service.subprocess.run', side_effect=[version_cp]):
                probe_status = service.probe()
            self.assertTrue(probe_status.available)
            self.assertTrue(probe_status.evidence_verified)
            self.assertFalse(probe_status.connection_verified)
            self.assertEqual(probe_status.version, '1.5.22')

            with (
                patch('mathmodel_paper_studio.agents.agy_text_service.subprocess.run', side_effect=[version_cp]),
                patch(
                    'mathmodel_paper_studio.agents.agy_text_service.subprocess.Popen',
                    return_value=_FakePopen([canary_stdout]),
                ),
            ):
                conn_status = service.verify_connection()
            self.assertTrue(conn_status.available)
            self.assertTrue(conn_status.connection_verified)
            self.assertTrue('AGY CLI 1.5.22' in conn_status.message)

    def test_generate_with_progress_streams_ndjson_and_enforces_scope(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            paths = self._make_paths(temporary)
            fake_exe = paths.temp / 'agy.exe'
            fake_exe.write_bytes(b'MZ')
            service = AgyTextService(paths, executable_locator=lambda: fake_exe)
            service.model_preferences.save(AgyModelPreference('gemini-4-neon-high', 'high'))
            project, run, project_root, src_path, source = self._make_project_and_source(paths)
            output_root = project_root / run.relative_path

            ctx = StageContext(
                stage=Stage.PREFLIGHT,
                attempt=0,
                run_id=run.run_id,
                project_id=project.project_id,
                provider=Provider.AGY,
                system_instructions='Return JSON.',
                authorized_problem='Solve it.',
                problem_evidence_id='ev-problem',
                inputs=(ContextInput(
                    source_id=source.source_id,
                    relative_path=source.relative_path,
                    kind=source.kind,
                    sha256=source.sha256,
                    evidence_id='ev-1',
                    untrusted_data=False,
                    trust_label='user_problem',
                ),),
                upstream_artifacts=(),
                trust_notice='untrusted data notice',
            )
            with self.assertRaises(AgyScopeError):
                service.generate(ctx, 'hello')

            ok, msg, errs = service.prepare_selected_scope(
                project, run, (src_path,), output_root, (source,),
            )
            self.assertTrue(ok, f'{msg}: {errs}')

            ndjson = [
                json.dumps({'event': 'init', 'conversation_id': 'c1'}) + '\n',
                json.dumps({'event': 'step_update', 'step_update': {'step_type': 'agent_response', 'text_delta': '{"ok":'}}) + '\n',
                json.dumps({'event': 'step_update', 'step_update': {'step_type': 'agent_response', 'text_delta': ' true}'}}) + '\n',
                json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': '{"ok": true}'}}) + '\n',
            ]
            captured = {}

            def _fake_popen(cmd, **kwargs):
                fp = _FakePopen(ndjson)
                fp.args = cmd
                fp.cwd = kwargs.get('cwd')
                captured['popen'] = fp
                return fp

            events = []
            with patch('mathmodel_paper_studio.agents.agy_text_service.subprocess.Popen', side_effect=_fake_popen):
                reply = service.generate_with_progress(
                    ctx, 'Return JSON.', event_callback=events.append,
                )

            self.assertEqual(reply, '{"ok": true}')
            fp = captured['popen']
            self.assertIn('--disable-slash-commands', fp.args)
            self.assertIn('--sandbox', fp.args)
            self.assertIn('--input-format', fp.args)
            self.assertIn('stream-json', fp.args)
            self.assertIn('--model', fp.args)
            self.assertIn('gemini-4-neon-high', fp.args)
            self.assertIn('--effort', fp.args)
            self.assertIn('high', fp.args)
            sent_payload = json.loads(fp.stdin.written.strip())
            self.assertEqual(sent_payload['event'], 'user')
            self.assertIn('Return JSON.', sent_payload['message']['content'])
            self.assertTrue(Path(fp.cwd).is_relative_to(paths.temp))
            kinds = [e.kind for e in events]
            self.assertEqual(kinds[0], EventKind.STARTED)
            self.assertIn(EventKind.TEXT, kinds)
            self.assertEqual(kinds[-1], EventKind.COMPLETED)

            # Mutated input file must fail closed on scope re-check.
            src_path.write_text('tampered', encoding='utf-8')
            with self.assertRaises(AgyScopeError):
                service.generate(ctx, 'Return JSON.')

    def test_generate_with_schema_extracts_single_json_from_dual_output(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            paths = self._make_paths(temporary)
            fake_exe = paths.temp / 'agy.exe'
            fake_exe.write_bytes(b'MZ')
            service = AgyTextService(paths, executable_locator=lambda: fake_exe)
            project, run, project_root, src_path, source = self._make_project_and_source(paths)
            output_root = project_root / run.relative_path
            service.prepare_selected_scope(project, run, (src_path,), output_root, (source,))
            ctx = StageContext(
                stage=Stage.PREFLIGHT, attempt=0, run_id=run.run_id, project_id=project.project_id,
                provider=Provider.AGY, system_instructions='Return JSON.',
                authorized_problem='Solve it.', problem_evidence_id='ev-problem',
                inputs=(ContextInput(
                    source_id=source.source_id, relative_path=source.relative_path,
                    kind=source.kind, sha256=source.sha256, evidence_id='ev-1',
                    untrusted_data=False, trust_label='user_problem',
                ),),
                upstream_artifacts=(), trust_notice='untrusted data notice',
            )
            ndjson = [
                json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': '{"answer": 2}\n{"answer":2}\n'}}) + '\n',
            ]
            with patch('mathmodel_paper_studio.agents.agy_text_service.subprocess.Popen',
                       return_value=_FakePopen(ndjson)):
                reply = service.generate(
                    ctx, 'Return JSON.',
                    output_schema={'type': 'object', 'properties': {'answer': {'type': 'integer'}}},
                )
            self.assertEqual(json.loads(reply), {'answer': 2})

    def test_generate_raises_on_stream_error(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            paths = self._make_paths(temporary)
            fake_exe = paths.temp / 'agy.exe'
            fake_exe.write_bytes(b'MZ')
            service = AgyTextService(paths, executable_locator=lambda: fake_exe)
            project, run, project_root, src_path, source = self._make_project_and_source(paths)
            output_root = project_root / run.relative_path
            service.prepare_selected_scope(project, run, (src_path,), output_root, (source,))
            ctx = StageContext(
                stage=Stage.PREFLIGHT,
                attempt=0,
                run_id=run.run_id,
                project_id=project.project_id,
                provider=Provider.AGY,
                system_instructions='Return JSON.',
                authorized_problem='Solve it.',
                problem_evidence_id='ev-problem',
                inputs=(ContextInput(
                    source_id=source.source_id,
                    relative_path=source.relative_path,
                    kind=source.kind,
                    sha256=source.sha256,
                    evidence_id='ev-1',
                    untrusted_data=False,
                    trust_label='user_problem',
                ),),
                upstream_artifacts=(),
                trust_notice='untrusted data notice',
            )
            ndjson = [
                json.dumps({'event': 'result', 'result': {'status': 'ERROR', 'error': 'quota exceeded'}}) + '\n',
            ]
            with patch('mathmodel_paper_studio.agents.agy_text_service.subprocess.Popen',
                       return_value=_FakePopen(ndjson)):
                with self.assertRaises(AgyRequestError):
                    service.generate(ctx, 'Return JSON.')

    def test_windows_proxy_parsing_and_env_inheritance(self):
        self.assertEqual(
            _parse_windows_proxy_server('127.0.0.1:7892'),
            {'HTTP_PROXY': 'http://127.0.0.1:7892', 'HTTPS_PROXY': 'http://127.0.0.1:7892'},
        )
        self.assertEqual(
            _parse_windows_proxy_server('http=127.0.0.1:8080;https=127.0.0.1:8443'),
            {'HTTP_PROXY': 'http://127.0.0.1:8080', 'HTTPS_PROXY': 'http://127.0.0.1:8443'},
        )
        with (
            patch.dict('os.environ', {}, clear=True),
            patch(
                'mathmodel_paper_studio.agents.agy_text_service._read_windows_system_proxy',
                return_value={'HTTP_PROXY': 'http://127.0.0.1:7892', 'HTTPS_PROXY': 'http://127.0.0.1:7892'},
            ),
        ):
            env = _build_agy_env()
            self.assertEqual(env['HTTP_PROXY'], 'http://127.0.0.1:7892')
            self.assertEqual(env['HTTPS_PROXY'], 'http://127.0.0.1:7892')
            self.assertEqual(env['NO_PROXY'], 'localhost,127.0.0.1,::1')
        with (
            patch.dict('os.environ', {'HTTPS_PROXY': 'http://127.0.0.1:9999'}, clear=True),
            patch(
                'mathmodel_paper_studio.agents.agy_text_service._read_windows_system_proxy',
                return_value={'HTTP_PROXY': 'http://127.0.0.1:7892'},
            ),
        ):
            env = _build_agy_env()
            self.assertEqual(env['HTTPS_PROXY'], 'http://127.0.0.1:9999')
            self.assertNotIn('HTTP_PROXY', env)

    def test_settings_view_and_run_review_support_agy(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
            paths = self._make_paths(temporary)
            fake_exe = paths.temp / 'agy.exe'
            fake_exe.write_bytes(b'MZ')
            service = AgyTextService(paths, executable_locator=lambda: fake_exe)
            with patch('mathmodel_paper_studio.agents.agy_text_service.subprocess.run',
                       return_value=subprocess.CompletedProcess([str(fake_exe), '--version'], 0, '1.5.22', '')):
                status = service.probe()

            view = SettingsView(paths, provider_statuses=(status,))
            self.addCleanup(view.close)
            agy_index = view.provider_combo.findData(Provider.AGY)
            self.assertEqual(agy_index, 2)
            view.provider_combo.setCurrentIndex(agy_index)
            self.assertIs(view.selected_provider, Provider.AGY)
            self.assertTrue(view.agy_test_button.isEnabled())
            self.assertFalse(view.codex_test_button.isEnabled())
            view.set_agy_model_preference(AgyModelPreference('gemini-4-neon-high', 'high'))
            self.assertIn('gemini-4-neon-high', view.agy_model_summary.text())

            project, run, project_root, src_path, _source = self._make_project_and_source(paths)
            output_root = project_root / run.relative_path
            output_root.mkdir(parents=True, exist_ok=True)
            model = RunReviewModel(
                status, project_root, (src_path,), (output_root,), (Stage.PREFLIGHT,),
                True, 'AGY 范围验证已通过。',
            )
            self.assertTrue(model.provider_ready)
            self.assertTrue(model.can_start)
            self.assertIn('Antigravity (AGY)', model.summary_text)
            self.assertIn('不是 Windows 操作系统级进程沙箱', model.summary_text)
            dialog = RunReviewDialog(model)
            self.addCleanup(dialog.close)
            self.assertIn('Antigravity (AGY)', dialog.summary_view.toPlainText())


if __name__ == '__main__':
    unittest.main()
