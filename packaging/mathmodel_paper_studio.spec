# -*- mode: python ; coding: utf-8 -*-
"""Onedir only: source/config/login state is never collected as data."""
import os
import hashlib
import json
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_submodules

project = Path(SPECPATH).parent
sys.path.insert(0, str(project / "src"))
from mathmodel_paper_studio.bootstrap.paths import AppPaths, validate_managed_path
validate_managed_path(project)
build_root = validate_managed_path(Path(os.environ["MMPS_BUILD_ROOT"]))
license_root = validate_managed_path(Path(os.environ["MMPS_LICENSE_ROOT"]))
computation_runtime = validate_managed_path(Path(os.environ["MMPS_COMPUTATION_RUNTIME_ROOT"]))
runtime_manifest_path = validate_managed_path(computation_runtime / "runtime-manifest.json")
runtime_python = validate_managed_path(computation_runtime / "python.exe")
runtime_entry = validate_managed_path(computation_runtime / "sandbox_entry.py")
source_runtime_entry = validate_managed_path(project / "packaging" / "runtime" / "sandbox_entry.py")
runtime_lock = validate_managed_path(project / "requirements-execution.lock")
if not all(path.is_file() for path in (runtime_manifest_path, runtime_python, runtime_entry)):
    raise ValueError("The locked F: computation runtime is incomplete")
if hashlib.sha256(runtime_entry.read_bytes()).digest() != hashlib.sha256(
        source_runtime_entry.read_bytes()).digest():
    raise ValueError("The computation runtime Sandbox launcher differs from the current host protocol")
runtime_manifest = json.loads(runtime_manifest_path.read_text(encoding="utf-8"))
lock_digest = hashlib.sha256(runtime_lock.read_bytes()).hexdigest()
required_runtime_packages = {"numpy", "pandas", "scipy", "matplotlib", "python-docx",
                             "openpyxl", "pypdf"}
if (runtime_manifest.get("schema_version") != 1
        or runtime_manifest.get("lock_sha256") != lock_digest
        or not required_runtime_packages.issubset(runtime_manifest.get("packages", {}))):
    raise ValueError("The computation runtime does not match requirements-execution.lock")
hook = build_root / "runtime_f_drive.py"
hook.write_text(
    "import sys, ctypes\n"
    "from pathlib import Path\n"
    "from mathmodel_paper_studio.bootstrap.paths import AppPaths, validate_application_resource_path\n"
    "try:\n"
    "    validate_application_resource_path(Path(sys.executable))\n"
    "    validate_application_resource_path(Path(sys._MEIPASS))\n"
    "    root = sys.argv[sys.argv.index('--root') + 1] if '--root' in sys.argv else None\n"
    "    paths = AppPaths(root) if root is not None else AppPaths()\n"
    "    paths.configure_environment()\n"
    "except (ValueError, OSError, RuntimeError, IndexError):\n"
    "    if '--startup-check' not in sys.argv:\n"
    "        ctypes.windll.user32.MessageBoxW(None, '\u65e0\u6cd5\u5b89\u5168\u8bbf\u95ee F: \u5b58\u50a8\u76ee\u5f55\uff0c\u8bf7\u8fde\u63a5\u78c1\u76d8\u5e76\u9009\u62e9\u6279\u51c6\u7684 F: \u5de5\u4f5c\u76ee\u5f55\u3002', 'MathModel Paper Studio', 16)\n"
    "    raise SystemExit(1)\n",
    encoding="utf-8",
)
a = Analysis(
    [str(project / "scripts" / "verify_f_drive_outputs.py")],
    pathex=[str(project / "src")],
    binaries=[],
    datas=[(str(license_root), "licenses"),
           (str(computation_runtime), "computation-runtime")],
    hiddenimports=collect_submodules("mathmodel_paper_studio") + [
        "qfluentwidgets._rc.resource",
        "qframelesswindow._rc.resource",
        "PySide6.QtSvg",
        "win32com.client",
        "pythoncom",
        "pywintypes",
    ],
    hookspath=[], hooksconfig={}, runtime_hooks=[str(hook)],
    excludes=["tests", "pytest", "coverage", "pip", "setuptools",
              "tkinter", "numpy", "scipy", "matplotlib"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="MathModelPaperStudio", debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=False,
    runtime_tmpdir=str(AppPaths().temp),
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="MathModelPaperStudio")
