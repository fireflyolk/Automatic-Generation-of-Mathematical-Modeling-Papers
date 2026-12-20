"""Prevent two desktop processes from executing the same run concurrently."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib

from mathmodel_paper_studio.domain.models import identifier


class WorkflowRunBusyError(RuntimeError):
    """Another window already owns this run's execution."""


@contextmanager
def exclusive_run(root, run_id):
    run_id = identifier(run_id)
    key = f'{str(root).casefold()}\0{run_id}'
    digest = hashlib.sha256(key.encode('utf-8')).hexdigest()
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.ReleaseMutex.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL

    handle = kernel.CreateMutexW(None, False, f'Local\\MathModelPaperStudio.Run.{digest}')
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    acquired = False
    try:
        result = kernel.WaitForSingleObject(handle, 0)
        if result == 0x102:  # WAIT_TIMEOUT
            raise WorkflowRunBusyError('此运行正在其他窗口处理。请在原窗口查看进度，或稍后刷新运行记录。')
        if result not in (0, 0x80):  # signaled or released by a terminated owner
            raise ctypes.WinError(ctypes.get_last_error())
        acquired = True
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)
