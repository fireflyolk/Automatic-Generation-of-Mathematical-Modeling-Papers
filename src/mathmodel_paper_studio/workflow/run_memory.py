"""Persistent per-project run memory across desktop restarts (F:-only state)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from mathmodel_paper_studio.bootstrap.paths import AppPaths, validate_managed_path

_MEMORY_FILE = 'run-session-memory.json'
_MAX_PROJECTS = 256
_MAX_EVENTS = 120
_MAX_EVENT_CHARS = 500
_MAX_FILE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class ProjectMemoryRecord:
    project_id: str
    run_id: str
    provider: str
    selected_source_ids: tuple[str, ...] = ()
    recent_events: tuple[str, ...] = ()
    status: str = ''
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            'project_id': self.project_id,
            'run_id': self.run_id,
            'provider': self.provider,
            'selected_source_ids': list(self.selected_source_ids),
            'recent_events': list(self.recent_events[-_MAX_EVENTS:]),
            'status': self.status,
            'updated_at': float(self.updated_at),
        }

    @classmethod
    def from_dict(cls, raw: dict) -> 'ProjectMemoryRecord | None':
        if not isinstance(raw, dict):
            return None
        project_id = raw.get('project_id')
        run_id = raw.get('run_id')
        provider = raw.get('provider', 'codex')
        if not isinstance(project_id, str) or not project_id or not isinstance(run_id, str) or not run_id:
            return None
        selected = tuple(
            item for item in raw.get('selected_source_ids', ())
            if isinstance(item, str) and item
        )[:256]
        events = tuple(
            str(item)[:_MAX_EVENT_CHARS]
            for item in raw.get('recent_events', ())
            if isinstance(item, str) and item
        )[-_MAX_EVENTS:]
        status = str(raw.get('status', ''))[:64]
        try:
            updated_at = float(raw.get('updated_at', 0.0))
        except (TypeError, ValueError):
            updated_at = 0.0
        return cls(
            project_id=project_id,
            run_id=run_id,
            provider=str(provider) if isinstance(provider, str) else 'codex',
            selected_source_ids=selected,
            recent_events=events,
            status=status,
            updated_at=updated_at,
        )


class RunSessionMemory:
    """Atomic JSON store under paths.state preserving run inputs, logs, and active project."""

    def __init__(self, paths: AppPaths):
        if not isinstance(paths, AppPaths):
            raise TypeError('运行记忆需要 AppPaths。')
        self.paths = paths
        self._path = validate_managed_path(paths.state / _MEMORY_FILE)

    def _read_raw(self) -> dict:
        if not self._path.is_file():
            return {'schema_version': 1, 'last_project_id': None, 'projects': {}}
        try:
            if self._path.stat().st_size > _MAX_FILE_BYTES:
                return {'schema_version': 1, 'last_project_id': None, 'projects': {}}
            data = json.loads(self._path.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or not isinstance(data.get('projects'), dict):
                return {'schema_version': 1, 'last_project_id': None, 'projects': {}}
            return data
        except (OSError, ValueError, TypeError):
            return {'schema_version': 1, 'last_project_id': None, 'projects': {}}

    def _write_raw(self, payload: dict) -> None:
        self.paths.state.mkdir(parents=True, exist_ok=True)
        validate_managed_path(self.paths.state)
        encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
        if len(encoded) > _MAX_FILE_BYTES:
            return
        tmp = validate_managed_path(self.paths.state / f'.{_MEMORY_FILE}.{uuid4().hex}.tmp')
        try:
            with tmp.open('xb') as stream:
                stream.write(encoded)
                stream.flush()
            os.replace(tmp, self._path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def load_project(self, project_id: str) -> ProjectMemoryRecord | None:
        data = self._read_raw()
        raw = data.get('projects', {}).get(project_id)
        return ProjectMemoryRecord.from_dict(raw) if isinstance(raw, dict) else None

    def load_last_project_id(self) -> str | None:
        data = self._read_raw()
        pid = data.get('last_project_id')
        return pid if isinstance(pid, str) and pid else None

    def save_last_project_id(self, project_id: str | None) -> None:
        normalized = project_id if isinstance(project_id, str) and project_id else None
        data = self._read_raw()
        if data.get('last_project_id') == normalized and self._path.is_file():
            return
        data['schema_version'] = 1
        data['last_project_id'] = normalized
        self._write_raw(data)

    def save_project(self, record: ProjectMemoryRecord) -> None:
        if not isinstance(record, ProjectMemoryRecord):
            raise TypeError('需要 ProjectMemoryRecord。')
        data = self._read_raw()
        projects = dict(data.get('projects', {}))
        projects[record.project_id] = record.to_dict()
        if len(projects) > _MAX_PROJECTS:
            ordered = sorted(
                projects.items(),
                key=lambda kv: float(kv[1].get('updated_at', 0.0)) if isinstance(kv[1], dict) else 0.0,
            )
            projects = dict(ordered[-_MAX_PROJECTS:])
        data['schema_version'] = 1
        data['projects'] = projects
        self._write_raw(data)

    def remove_project(self, project_id: str) -> None:
        data = self._read_raw()
        projects = dict(data.get('projects', {}))
        changed = projects.pop(project_id, None) is not None
        if data.get('last_project_id') == project_id:
            data['last_project_id'] = None
            changed = True
        if changed:
            data['projects'] = projects
            self._write_raw(data)
