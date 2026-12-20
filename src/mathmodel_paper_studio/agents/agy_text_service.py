"""Antigravity (AGY) CLI text-only service with streaming NDJSON and F:-scoped runs."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

from mathmodel_paper_studio.agents.agy_model_preferences import (
    AgyModelPreferenceError,
    AgyModelPreferenceStore,
)
from mathmodel_paper_studio.agents.preflight import (
    AdapterCapabilities,
    Provider,
    ProviderStatus,
    UnavailableReason,
)
from mathmodel_paper_studio.agents.process_runner import _Redactor
from mathmodel_paper_studio.agents.protocol import AgentEvent, EventKind
from mathmodel_paper_studio.bootstrap.paths import AppPaths, validate_managed_path
from mathmodel_paper_studio.domain.models import Project, Run, SourceFile
from mathmodel_paper_studio.workflow.context_builder import ContextInput, StageContext

_CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
_MAX_SOURCES = 256
_MAX_FILE_BYTES = 16 * 1024 * 1024
_MAX_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_PROMPT_BYTES = 2 * 1024 * 1024
_MAX_RESULT_BYTES = 8 * 1024 * 1024
_CMD_EXE_RE = re.compile(r'"([^"]+agy\.exe)"', re.IGNORECASE)
_VERSION_RE = re.compile(r'\b([0-9]+\.[0-9]+(?:\.[0-9]+)?)\b')
_TEXT_ONLY_GUARD = (
    'Important runtime instruction: Respond strictly with text (or the requested JSON). '
    'Do not call tools, read/write local files, search the web, or execute commands.\n\n'
)


class AgyScopeError(RuntimeError):
    """A prompt did not match the user's locally verified F: scope."""


class AgyRequestError(RuntimeError):
    """The AGY CLI request failed or returned an invalid response."""

    def __init__(self, message: str, diagnostic_code: str = 'agy_cli_error'):
        super().__init__(message)
        self.diagnostic_code = diagnostic_code


@dataclass(frozen=True)
class AgyModelInfo:
    id: str
    display_name: str


@dataclass(frozen=True)
class _Snapshot:
    source: SourceFile
    path: Path
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class _Registration:
    project: Project
    run: Run
    project_root: Path
    output_root: Path
    snapshots: tuple[_Snapshot, ...]


def locate_agy_executable() -> Path | None:
    """Locate the local `agy.exe` binary without spawning cmd.exe."""
    override = os.environ.get('AGY_EXECUTABLE', '').strip()
    if override:
        cand = Path(override)
        if cand.is_file():
            return cand
    found = shutil.which('agy')
    candidates: list[Path] = []
    if found:
        candidates.append(Path(found))
    home_bin = Path.home() / '.gemini' / 'antigravity' / 'bin'
    candidates.extend([
        home_bin / 'agy.exe',
        home_bin / 'agy.cmd',
        Path(r'G:\Antigravity\bin\agy.exe'),
    ])
    for cand in candidates:
        if not cand.is_file():
            continue
        if cand.suffix.casefold() == '.exe':
            return cand
        if cand.suffix.casefold() == '.cmd':
            try:
                text = cand.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            match = _CMD_EXE_RE.search(text)
            if match:
                resolved = Path(match.group(1))
                if resolved.is_file():
                    return resolved
    return None


def _parse_version_text(raw: str) -> str | None:
    match = _VERSION_RE.search(raw or '')
    return match.group(1) if match else None


def _parse_models_output(raw: str) -> tuple[AgyModelInfo, ...]:
    models: list[AgyModelInfo] = []
    seen: set[str] = set()
    for line in (raw or '').splitlines():
        text = line.strip()
        if not text or text.lower().startswith('fetching '):
            continue
        if '\t' in text:
            model_id, display = text.split('\t', 1)
        elif '  ' in text:
            parts = text.split(None, 1)
            model_id, display = parts[0], parts[1] if len(parts) > 1 else parts[0]
        else:
            model_id, display = text, text
        model_id = model_id.strip()
        display = display.strip() or model_id
        if not model_id or model_id in seen or ' ' in model_id:
            continue
        seen.add(model_id)
        models.append(AgyModelInfo(id=model_id, display_name=display))
    return tuple(models)


def _normalize_proxy_url(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ''
    if '://' not in value:
        return f'http://{value}'
    return value


def _parse_windows_proxy_server(raw: str) -> dict[str, str]:
    """Parse IE/WinINET ProxyServer string into HTTP_PROXY/HTTPS_PROXY/ALL_PROXY."""
    text = (raw or '').strip()
    if not text:
        return {}
    result: dict[str, str] = {}
    if '=' in text:
        for entry in text.split(';'):
            part = entry.strip()
            if '=' not in part:
                continue
            scheme, addr = part.split('=', 1)
            key = scheme.strip().lower()
            url = _normalize_proxy_url(addr)
            if not url:
                continue
            if key == 'http':
                result['HTTP_PROXY'] = url
            elif key == 'https':
                result['HTTPS_PROXY'] = url
            elif key in ('socks', 'socks5') and 'ALL_PROXY' not in result:
                result['ALL_PROXY'] = f'socks5://{addr.strip()}' if '://' not in addr.strip() else addr.strip()
        if 'HTTP_PROXY' in result and 'HTTPS_PROXY' not in result:
            result['HTTPS_PROXY'] = result['HTTP_PROXY']
        elif 'HTTPS_PROXY' in result and 'HTTP_PROXY' not in result:
            result['HTTP_PROXY'] = result['HTTPS_PROXY']
    else:
        url = _normalize_proxy_url(text)
        if url:
            result['HTTP_PROXY'] = url
            result['HTTPS_PROXY'] = url
    return result


def _read_windows_system_proxy() -> dict[str, str]:
    """Read enabled HKCU WinINET proxy settings when process env has no proxy."""
    if os.name != 'nt':
        return {}
    try:
        import winreg
    except ImportError:
        return {}
    found: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Environment') as key:
            for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY'):
                try:
                    value, _ = winreg.QueryValueEx(key, name)
                    if isinstance(value, str) and value.strip():
                        found[name] = value.strip()
                except FileNotFoundError:
                    pass
    except OSError:
        pass
    if any(k in found for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY')):
        return found
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Internet Settings',
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, 'ProxyEnable')
            if int(enabled) != 1:
                return found
            server, _ = winreg.QueryValueEx(key, 'ProxyServer')
            if isinstance(server, str):
                found.update(_parse_windows_proxy_server(server))
    except (OSError, ValueError, TypeError):
        pass
    return found


def _build_agy_env() -> dict[str, str]:
    """Build subprocess env inheriting explicit or Windows system proxy settings."""
    env = dict(os.environ)
    upper_keys = {k.upper() for k in env if env[k].strip()}
    has_proxy = bool(upper_keys & {'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'})
    if not has_proxy:
        for key, value in _read_windows_system_proxy().items():
            if key.upper() not in upper_keys and value:
                env[key] = value
                upper_keys.add(key.upper())
        if (upper_keys & {'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'}) and 'NO_PROXY' not in upper_keys:
            env['NO_PROXY'] = 'localhost,127.0.0.1,::1'
    return env


def _terminate_process(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2.0)
    except OSError:
        pass


def _extract_last_json_value(raw: str) -> str | None:
    """Extract the final valid JSON object/array when agy appends schema output."""
    text = raw.strip()
    if not text:
        return None
    try:
        json.loads(text)
        return text
    except (ValueError, TypeError):
        pass
    decoder = json.JSONDecoder()
    last_slice: str | None = None
    idx = 0
    length = len(text)
    while idx < length:
        while idx < length and text[idx].isspace():
            idx += 1
        if idx >= length:
            break
        if text[idx] in '{[':
            try:
                _obj, end = decoder.raw_decode(text, idx)
                last_slice = text[idx:end]
                idx = end
                continue
            except (ValueError, TypeError):
                pass
        idx += 1
    return last_slice


class AgyTextService:
    """Local `agy` CLI adapter supporting probe, canary check, model listing, and NDJSON streaming."""

    supports_output_schema = True

    def __init__(self, paths: AppPaths, *, executable_locator=None):
        if not isinstance(paths, AppPaths):
            raise TypeError('AGY 服务需要经过路径校验的 AppPaths。')
        self.paths = paths
        self._locate = executable_locator or locate_agy_executable
        self.model_preferences = AgyModelPreferenceStore(paths)
        self._lock = threading.RLock()
        self._registrations: dict[str, _Registration] = {}

    @staticmethod
    def _capabilities() -> AdapterCapabilities:
        return AdapterCapabilities(
            streaming=True,
            cancellation=True,
            filesystem_confinement=True,
            network_behavior='provider_transport_only',
            credential_inheritance='cli_native_only',
            tool_profile='text_only_no_environment',
        )

    @staticmethod
    def _status(
        executable: Path | None,
        version: str | None,
        *,
        available: bool,
        reason: UnavailableReason | None = None,
        message: str = '',
        evidence_verified: bool = False,
        connection_verified: bool = False,
    ) -> ProviderStatus:
        return ProviderStatus(
            provider=Provider.AGY,
            executable=str(executable) if executable is not None else None,
            version=version,
            available=available,
            reason=reason,
            message=message,
            capabilities=AgyTextService._capabilities() if evidence_verified else AdapterCapabilities(),
            evidence_verified=evidence_verified,
            connection_verified=connection_verified,
        )

    def probe(self, provider=Provider.AGY, cancel_event=None) -> ProviderStatus:
        """Check local `agy.exe` presence and version without making any model request."""
        if Provider(provider) is not Provider.AGY:
            raise ValueError('AGY 服务仅支持 Provider.AGY。')
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError('AGY 本机探测已取消。')
        exe = self._locate()
        if exe is None:
            return self._status(
                None, None, available=False,
                reason=UnavailableReason.CLI_MISSING,
                message='未找到本机 agy CLI（请确认 Antigravity CLI 已安装并加入 PATH）。',
            )
        try:
            completed = subprocess.run(
                [str(exe), '--version'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=8,
                check=False,
                creationflags=_CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError):
            return self._status(
                exe, None, available=False,
                reason=UnavailableReason.EVIDENCE_UNVERIFIED,
                message='无法执行本机 agy --version；请检查安装路径。',
            )
        version = _parse_version_text(f'{completed.stdout}\n{completed.stderr}')
        if completed.returncode != 0 or not version:
            return self._status(
                exe, version, available=False,
                reason=UnavailableReason.EVIDENCE_UNVERIFIED,
                message='本机 agy CLI 版本检测未通过。',
            )
        return self._status(
            exe, version, available=True, reason=None,
            message=(
                f'已检测到本机 Antigravity (AGY) CLI {version}（使用本机 AGY 登录；'
                '仅发送所选题目与阶段文本，运行目录隔离在 F: 临时空目录；'
                'CLI 进程本身不是 Windows OS 沙箱）。'
            ),
            evidence_verified=True,
            connection_verified=False,
        )

    def verify_connection(self, provider=Provider.AGY, cancel_event=None) -> ProviderStatus:
        """Send a fixed harmless canary prompt via `agy.exe` to confirm login & response."""
        status = self.probe(provider, cancel_event=cancel_event)
        if not status.available or not status.executable:
            return status
        self.paths.ensure_directories()
        with tempfile.TemporaryDirectory(
            dir=self.paths.temp,
            prefix='agy-canary-',
            ignore_cleanup_errors=True,
        ) as isolated_cwd:
            cmd = [
                status.executable,
                '--disable-slash-commands',
                '--sandbox',
                '--output-format', 'json',
                '--print-timeout', '60s',
            ]
            try:
                pref = self.model_preferences.load()
            except AgyModelPreferenceError:
                pref = None
            if pref is not None:
                cmd.extend(['--model', pref.model])
                if pref.effort:
                    cmd.extend(['--effort', pref.effort])
            cmd.append('-p=Reply with exact word AGY_CONNECTION_OK')
            try:
                completed = self._run_blocking_command(cmd, isolated_cwd, cancel_event, timeout=70.0)
            except InterruptedError:
                raise
            except AgyRequestError as exc:
                return self._status(
                    Path(status.executable), status.version,
                    available=True, reason=None,
                    message=f'AGY 连接测试未完成：{exc}',
                    evidence_verified=True, connection_verified=False,
                )
        try:
            payload = json.loads(completed.strip())
        except (ValueError, TypeError):
            payload = {}
        ok = (
            isinstance(payload, dict)
            and payload.get('status') == 'SUCCESS'
            and 'AGY_CONNECTION_OK' in str(payload.get('response', ''))
        )
        if not ok:
            reason_msg = (
                'AGY 固定 canary 测试响应超时，请稍后重试或切换更快的模型。'
                if isinstance(payload, dict) and payload.get('finished_reason') == 'print_timeout'
                else '已找到本机 AGY CLI，但固定 canary 测试未收到预期回复；请确认已在终端完成 agy 登录。'
            )
            return self._status(
                Path(status.executable), status.version,
                available=True, reason=None,
                message=reason_msg,
                evidence_verified=True, connection_verified=False,
            )
        return self._status(
            Path(status.executable), status.version,
            available=True, reason=None,
            message=f'AGY CLI {status.version} 本机连接验证通过（未发送题目或项目文件）。',
            evidence_verified=True, connection_verified=True,
        )

    def list_models(self, cancel_event=None) -> tuple[AgyModelInfo, ...]:
        """Fetch available model IDs via `agy models`."""
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError('AGY 模型列表读取已取消。')
        exe = self._locate()
        if exe is None:
            raise AgyRequestError('未找到本机 agy CLI。', 'agy_missing')
        raw = self._run_blocking_command([str(exe), 'models'], str(self.paths.temp), cancel_event, timeout=30.0)
        return _parse_models_output(raw)

    def _run_blocking_command(self, cmd: list[str], cwd: str, cancel_event, *, timeout: float) -> str:
        Path(cwd).mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=_build_agy_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            creationflags=_CREATE_NO_WINDOW,
        )
        deadline = time.monotonic() + timeout
        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []

        def _drain(stream, bucket):
            try:
                for line in stream:
                    bucket.append(line)
            except Exception:
                pass

        t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
        t_out.start()
        t_err.start()
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    _terminate_process(proc)
                    raise InterruptedError('AGY 请求已取消。')
                if time.monotonic() >= deadline:
                    _terminate_process(proc)
                    raise AgyRequestError('AGY CLI 响应超时（若使用代理，请确认代理运行正常）。', 'agy_timeout')
                time.sleep(0.05)
        finally:
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
        out = ''.join(stdout_chunks)
        err = ''.join(stderr_chunks)
        if proc.returncode != 0 and not out.strip():
            raise AgyRequestError((err.strip() or 'AGY CLI 返回异常退出码。')[:300], 'agy_exit_error')
        return out

    def prepare_selected_scope(
        self,
        project: Project,
        run: Run,
        readable,
        planned_output,
        selected_sources,
        cancel_event=None,
    ):
        """Verify and register exact hash-bound F: inputs for one AGY run."""
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise AgyScopeError('范围检查已取消。')
            if (not isinstance(project, Project) or not isinstance(run, Run)
                    or run.provider is not Provider.AGY or run.project_id != project.project_id):
                raise AgyScopeError('AGY 运行记录与项目不匹配。')
            project_root = validate_managed_path(self.paths.root / project.relative_path)
            output_root = validate_managed_path(Path(planned_output))
            expected_output = validate_managed_path(project_root / run.relative_path)
            if (output_root != expected_output or not output_root.is_relative_to(project_root)
                    or not project_root.is_dir()):
                raise AgyScopeError('AGY 项目或运行目录超出受控范围。')
            selected = tuple(selected_sources)
            paths = tuple(Path(item) for item in readable)
            if (not selected or len(selected) > _MAX_SOURCES or len(paths) != len(selected)):
                raise AgyScopeError('AGY 所选文件清单无效。')
            snapshots: list[_Snapshot] = []
            seen_ids: set[str] = set()
            total = 0
            for source, path in zip(selected, paths):
                if cancel_event is not None and cancel_event.is_set():
                    raise AgyScopeError('范围检查已取消。')
                if not isinstance(source, SourceFile) or source.project_id != project.project_id:
                    raise AgyScopeError('所选文件不属于当前项目。')
                if source.source_id in seen_ids:
                    raise AgyScopeError('所选文件清单包含重复记录。')
                rel = PurePosixPath(source.relative_path)
                if rel.is_absolute() or '\\' in source.relative_path or any(part in ('', '.', '..') for part in rel.parts):
                    raise AgyScopeError('所选文件路径无效。')
                expected_path = validate_managed_path(project_root.joinpath(*rel.parts))
                if validate_managed_path(path) != expected_path:
                    raise AgyScopeError('所选文件路径与项目记录不一致。')
                info = expected_path.stat()
                if not expected_path.is_file() or info.st_size > _MAX_FILE_BYTES:
                    raise AgyScopeError('所选输入不是受限大小的普通文件。')
                digest = hashlib.sha256()
                size = 0
                with expected_path.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        size += len(chunk)
                        digest.update(chunk)
                if size != source.size_bytes or digest.hexdigest() != source.sha256:
                    raise AgyScopeError('所选输入与项目记录的哈希不一致。')
                total += size
                if total > _MAX_TOTAL_BYTES:
                    raise AgyScopeError('所选文件总量超过上限。')
                snapshots.append(_Snapshot(source, expected_path, digest.hexdigest(), size))
                seen_ids.add(source.source_id)
            if sum(1 for item in snapshots if item.source.kind == 'problem') != 1:
                raise AgyScopeError('必须明确选择一个题目文件。')
            registration = _Registration(project, run, project_root, output_root, tuple(snapshots))
            with self._lock:
                self._registrations[run.run_id] = registration
            return True, (
                '本机范围检查通过：AGY 仅接收审核列表中的题目、所选数据摘要与阶段文本；'
                '运行工作目录隔离在 F: 临时空目录，不使用项目工作区工具。'
            ), ()
        except (OSError, TypeError, ValueError, RuntimeError) as exc:
            with self._lock:
                run_id = getattr(run, 'run_id', None)
                if isinstance(run_id, str):
                    self._registrations.pop(run_id, None)
            return False, 'AGY 项目文件范围检查未通过；尚未发送项目内容。', (str(exc)[:300],)

    def _fresh_registration(self, context: StageContext) -> _Registration:
        if not isinstance(context, StageContext) or context.provider is not Provider.AGY:
            raise AgyScopeError('阶段上下文不是 AGY 请求。')
        with self._lock:
            registration = self._registrations.get(context.run_id)
        if (registration is None or context.run_id != registration.run.run_id
                or context.project_id != registration.project.project_id):
            raise AgyScopeError('本次 AGY 运行尚未注册所选文件范围。')
        approved = {item.source.source_id: item for item in registration.snapshots}
        for item in context.inputs:
            if not isinstance(item, ContextInput):
                raise AgyScopeError('阶段输入引用格式无效。')
            expected = approved.get(item.source_id)
            if expected is None or expected.sha256 != item.sha256:
                raise AgyScopeError('阶段上下文引用了未选或已变化的输入。')
        for snap in registration.snapshots:
            try:
                digest = hashlib.sha256()
                size = 0
                with snap.path.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        size += len(chunk)
                        digest.update(chunk)
            except OSError as exc:
                raise AgyScopeError('已注册的输入文件不可读取。') from exc
            if size != snap.size_bytes or digest.hexdigest() != snap.sha256:
                raise AgyScopeError('已注册的输入文件在运行期间发生变化。')
        return registration

    def generate(self, context: StageContext, prompt: str, cancel_event=None, *, output_schema=None) -> str:
        return self._generate(context, prompt, cancel_event, output_schema=output_schema)

    def generate_with_progress(
        self,
        context: StageContext,
        prompt: str,
        cancel_event=None,
        *,
        event_callback,
        output_schema=None,
    ) -> str:
        if not callable(event_callback):
            raise AgyScopeError('AGY 进度回调无效。')
        return self._generate(
            context, prompt, cancel_event,
            event_callback=event_callback,
            output_schema=output_schema,
        )

    def _generate(
        self,
        context: StageContext,
        prompt: str,
        cancel_event=None,
        *,
        event_callback=None,
        output_schema=None,
    ) -> str:
        self._fresh_registration(context)
        if not isinstance(prompt, str) or not prompt:
            raise AgyRequestError('AGY 提示词不能为空。', 'agy_invalid_prompt')
        encoded_prompt = (_TEXT_ONLY_GUARD + prompt).encode('utf-8')
        if len(encoded_prompt) > _MAX_PROMPT_BYTES:
            raise AgyRequestError('AGY 提示词超过大小上限。', 'agy_prompt_too_large')
        exe = self._locate()
        if exe is None:
            raise AgyRequestError('未找到本机 agy CLI。', 'agy_missing')
        try:
            preference = self.model_preferences.load()
        except AgyModelPreferenceError as exc:
            raise AgyRequestError(str(exc), 'agy_bad_preference') from exc

        run_id = context.run_id
        redactor = _Redactor('', ())

        def _emit(kind: EventKind, text: str = '') -> None:
            if event_callback is None:
                return
            try:
                safe = redactor.clean(text, 'agy-message', final=False) if text else ''
                event_callback(AgentEvent(run_id, kind, text=safe))
            except Exception:
                pass

        _emit(EventKind.STARTED)
        self.paths.ensure_directories()
        schema_path: Path | None = None
        proc: subprocess.Popen | None = None
        try:
            with tempfile.TemporaryDirectory(
                dir=self.paths.temp,
                prefix='agy-run-',
                ignore_cleanup_errors=True,
            ) as isolated_cwd:
                try:
                    cmd = [
                        str(exe),
                        '--disable-slash-commands',
                        '--sandbox',
                        '--input-format', 'stream-json',
                        '--output-format', 'stream-json',
                        '--print-timeout', '0s',
                    ]
                    if preference is not None:
                        cmd.extend(['--model', preference.model])
                        if preference.effort:
                            cmd.extend(['--effort', preference.effort])
                    if output_schema is not None:
                        schema_path = Path(isolated_cwd) / f'schema-{uuid4().hex}.json'
                        schema_path.write_text(
                            json.dumps(output_schema, ensure_ascii=False),
                            encoding='utf-8',
                        )
                        cmd.extend(['--json-schema', str(schema_path)])

                    proc = subprocess.Popen(
                        cmd,
                        cwd=isolated_cwd,
                        env=_build_agy_env(),
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding='utf-8',
                        errors='replace',
                        creationflags=_CREATE_NO_WINDOW,
                    )
                    payload = json.dumps(
                        {'event': 'user', 'message': {'content': _TEXT_ONLY_GUARD + prompt}},
                        ensure_ascii=False,
                    )
                    assert proc.stdin is not None
                    proc.stdin.write(payload + '\n')
                    proc.stdin.flush()
                    proc.stdin.close()

                    final_response: str | None = None
                    stream_error: str | None = None
                    accumulated: list[str] = []
                    total_bytes = 0

                    def _watch_cancel():
                        if cancel_event is None:
                            return
                        while proc is not None and proc.poll() is None:
                            if cancel_event.is_set():
                                _terminate_process(proc)
                                return
                            time.sleep(0.08)

                    watcher = threading.Thread(target=_watch_cancel, daemon=True)
                    watcher.start()

                    stderr_bucket: list[str] = []

                    def _drain_stderr():
                        if proc is None or proc.stderr is None:
                            return
                        for err_line in proc.stderr:
                            if len(stderr_bucket) < 40:
                                stderr_bucket.append(err_line)

                    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
                    err_thread.start()

                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        if cancel_event is not None and cancel_event.is_set():
                            _terminate_process(proc)
                            _emit(EventKind.CANCELLED)
                            raise InterruptedError('AGY 运行已取消。')
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            evt = json.loads(line)
                        except (ValueError, TypeError):
                            continue
                        if not isinstance(evt, dict):
                            continue
                        etype = evt.get('event')
                        if etype == 'step_update':
                            su = evt.get('step_update')
                            if isinstance(su, dict) and su.get('step_type') == 'agent_response':
                                delta = su.get('text_delta')
                                if isinstance(delta, str) and delta:
                                    total_bytes += len(delta.encode('utf-8'))
                                    if total_bytes > _MAX_RESULT_BYTES:
                                        _terminate_process(proc)
                                        raise AgyRequestError('AGY 回复超过大小上限。', 'agy_output_limit')
                                    accumulated.append(delta)
                                    _emit(EventKind.TEXT, delta)
                        elif etype == 'result':
                            res = evt.get('result')
                            if isinstance(res, dict):
                                if res.get('status') == 'SUCCESS':
                                    if output_schema is not None and isinstance(res.get('structured_output'), (dict, list)):
                                        final_response = json.dumps(res['structured_output'], ensure_ascii=False)
                                    else:
                                        resp_text = res.get('response')
                                        if isinstance(resp_text, str):
                                            final_response = resp_text
                                else:
                                    stream_error = str(res.get('error') or 'AGY 返回错误状态。')[:300]
                            break

                    try:
                        proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        _terminate_process(proc)
                    err_thread.join(timeout=1.0)
                    if cancel_event is not None and cancel_event.is_set():
                        _emit(EventKind.CANCELLED)
                        raise InterruptedError('AGY 运行已取消。')
                    if stream_error:
                        _emit(EventKind.FAILED, stream_error)
                        raise AgyRequestError(stream_error, 'agy_stream_error')
                    result_text = final_response if final_response is not None else ''.join(accumulated)
                    if output_schema is not None:
                        extracted = _extract_last_json_value(result_text)
                        if extracted is not None:
                            result_text = extracted
                    if not result_text.strip():
                        err_msg = ''.join(stderr_bucket).strip()[:300] or 'AGY 未返回有效内容。'
                        _emit(EventKind.FAILED, err_msg)
                        raise AgyRequestError(err_msg, 'agy_empty_response')
                    _emit(EventKind.COMPLETED)
                    return result_text
                finally:
                    if proc is not None and proc.poll() is None:
                        _terminate_process(proc)
        finally:
            if proc is not None and proc.poll() is None:
                _terminate_process(proc)
            if schema_path is not None:
                try:
                    schema_path.unlink(missing_ok=True)
                except OSError:
                    pass
