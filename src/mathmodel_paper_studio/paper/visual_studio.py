"""Draw.io diagram generator, Excel 3D chart exporter, and Matplotlib 3D visualizer."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from html import escape
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from openpyxl import Workbook
from openpyxl.chart import BarChart3D, Reference, SurfaceChart3D
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from mathmodel_paper_studio.bootstrap.paths import validate_managed_path
from mathmodel_paper_studio.execution.windows_sandbox import resolve_computation_runtime_root
from mathmodel_paper_studio.paper.flowchart_renderer import FlowchartSpec, render_flowchart_png

_CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


@dataclass(frozen=True)
class VisualArtifact:
    kind: str  # 'drawio', 'excel_3d', 'matplotlib_3d'
    title: str
    png_path: Path | None
    source_path: Path | None


@dataclass(frozen=True)
class VisualBundleResult:
    drawio_files: tuple[Path, ...] = ()
    excel_workbook: Path | None = None
    figures_3d: tuple[VisualArtifact, ...] = ()
    drawio_figures: tuple[VisualArtifact, ...] = ()
    notes: tuple[str, ...] = ()


def find_drawio_executable() -> Path | None:
    """Locate local draw.io Desktop executable across PATH and common Windows paths."""
    for name in ('draw.io', 'drawio', 'draw.io.exe'):
        hit = shutil.which(name)
        if hit and Path(hit).is_file():
            return Path(hit)
    candidates = (
        Path(r'F:\draw.io下载的位置\draw.io.exe'),
        Path(r'C:\Program Files\draw.io\draw.io.exe'),
        Path(r'C:\Program Files (x86)\draw.io\draw.io.exe'),
        Path.home() / 'AppData' / 'Local' / 'Programs' / 'draw.io' / 'draw.io.exe',
        Path(r'D:\Program Files\draw.io\draw.io.exe'),
        Path(r'E:\Program Files\draw.io\draw.io.exe'),
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    env_path = os.environ.get('DRAWIO_EXE', '').strip()
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    return None


def _drawio_node_style(kind: str) -> str:
    base = (
        'whiteSpace=wrap;html=1;fontFamily=Microsoft YaHei;'
        'fontSize=13;fontStyle=1;shadow=1;arcSize=18;'
    )
    if kind == 'start':
        return base + 'rounded=1;fillColor=#e6f7f2;strokeColor=#0a9975;strokeWidth=2;fontColor=#085c47;'
    if kind == 'end':
        return base + 'rounded=1;fillColor=#e8f1ff;strokeColor=#0a59f7;strokeWidth=2;fontColor=#083a9e;'
    if kind == 'decision':
        return base + 'rhombus;fillColor=#fff4e0;strokeColor=#d98212;strokeWidth=2;fontColor=#8a4e06;'
    return base + 'rounded=1;fillColor=#f7faff;strokeColor=#2c6de8;strokeWidth=1.8;fontColor=#101b2d;'


def flowchart_spec_to_drawio_xml(spec: FlowchartSpec, *, diagram_title: str = '') -> str:
    """Serialize a validated FlowchartSpec into an editable academic .drawio mxfile XML."""
    mxfile = ET.Element('mxfile', {'host': 'MathModelPaperStudio', 'type': 'device'})
    diagram = ET.SubElement(mxfile, 'diagram', {
        'id': 'mmps-flow-1',
        'name': diagram_title or spec.caption or '建模流程图',
    })
    model = ET.SubElement(diagram, 'mxGraphModel', {
        'dx': '1200', 'dy': '820', 'grid': '1', 'gridSize': '10',
        'guides': '1', 'tooltips': '1', 'connect': '1', 'arrows': '1',
        'fold': '1', 'page': '1', 'pageScale': '1', 'pageWidth': '1169',
        'pageHeight': '827', 'background': '#ffffff',
    })
    root = ET.SubElement(model, 'root')
    ET.SubElement(root, 'mxCell', {'id': '0'})
    ET.SubElement(root, 'mxCell', {'id': '1', 'parent': '0'})

    grouped: dict[int, list] = {}
    for node in spec.nodes:
        grouped.setdefault(node.level, []).append(node)

    canvas_w = 1040
    node_w = 240
    node_h = 68
    level_gap = 128

    # Title banner cell
    title_text = diagram_title or spec.caption
    if title_text:
        t_cell = ET.SubElement(root, 'mxCell', {
            'id': 'title_banner',
            'value': title_text,
            'style': (
                'text;html=1;align=center;verticalAlign=middle;resizable=0;'
                'fontFamily=Microsoft YaHei;fontSize=17;fontStyle=1;fontColor=#101b2d;'
            ),
            'vertex': '1',
            'parent': '1',
        })
        ET.SubElement(t_cell, 'mxGeometry', {
            'x': '40', 'y': '18', 'width': str(canvas_w - 80), 'height': '36', 'as': 'geometry',
        })

    cell_ids: dict[str, str] = {}
    for level, items in sorted(grouped.items()):
        cell_span = (canvas_w - 80) / max(1, len(items))
        for idx, node in enumerate(items):
            cid = f'node_{node.node_id}'
            cell_ids[node.node_id] = cid
            w = node_w + 16 if node.kind == 'decision' else node_w
            h = node_h + 18 if node.kind == 'decision' else node_h
            x = int(40 + idx * cell_span + (cell_span - w) / 2)
            y = int(76 + level * level_gap)
            cell = ET.SubElement(root, 'mxCell', {
                'id': cid,
                'value': node.label,
                'style': _drawio_node_style(node.kind),
                'vertex': '1',
                'parent': '1',
            })
            ET.SubElement(cell, 'mxGeometry', {
                'x': str(x), 'y': str(y), 'width': str(w), 'height': str(h), 'as': 'geometry',
            })

    for e_idx, edge in enumerate(spec.edges, start=1):
        src_id = cell_ids.get(edge.source)
        dst_id = cell_ids.get(edge.target)
        if not src_id or not dst_id:
            continue
        ecell = ET.SubElement(root, 'mxCell', {
            'id': f'edge_{e_idx}',
            'value': edge.label or '',
            'style': (
                'edgeStyle=orthogonalEdgeStyle;rounded=1;orthogonalLoop=1;'
                'jettySize=auto;html=1;strokeColor=#3b5b84;strokeWidth=2;'
                'endArrow=block;endFill=1;fontFamily=Microsoft YaHei;fontSize=11;fontColor=#364a63;'
            ),
            'edge': '1',
            'parent': '1',
            'source': src_id,
            'target': dst_id,
        })
        ET.SubElement(ecell, 'mxGeometry', {'relative': '1', 'as': 'geometry'})

    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(mxfile, encoding='unicode')


def build_architecture_drawio_xml(title: str, stages: tuple[tuple[str, str], ...]) -> str:
    """Build a polished multi-stage modeling architecture .drawio diagram."""
    mxfile = ET.Element('mxfile', {'host': 'MathModelPaperStudio', 'type': 'device'})
    diagram = ET.SubElement(mxfile, 'diagram', {'id': 'arch-1', 'name': '模型总体技术路线'})
    model = ET.SubElement(diagram, 'mxGraphModel', {
        'dx': '1260', 'dy': '760', 'grid': '1', 'gridSize': '10',
        'guides': '1', 'connect': '1', 'arrows': '1', 'page': '1',
        'pageWidth': '1169', 'pageHeight': '620', 'background': '#ffffff',
    })
    root = ET.SubElement(model, 'root')
    ET.SubElement(root, 'mxCell', {'id': '0'})
    ET.SubElement(root, 'mxCell', {'id': '1', 'parent': '0'})

    header = ET.SubElement(root, 'mxCell', {
        'id': 'hdr',
        'value': title or '数学建模求解技术路线图',
        'style': (
            'text;html=1;align=center;verticalAlign=middle;fontFamily=Microsoft YaHei;'
            'fontSize=18;fontStyle=1;fontColor=#101b2d;'
        ),
        'vertex': '1', 'parent': '1',
    })
    ET.SubElement(header, 'mxGeometry', {'x': '40', 'y': '20', 'width': '1020', 'height': '36', 'as': 'geometry'})

    palette = (
        ('#e6f7f2', '#0a9975', '#085c47'),
        ('#e8f1ff', '#0a59f7', '#083a9e'),
        ('#fff4e0', '#d98212', '#8a4e06'),
        ('#f1ecff', '#6b4de6', '#3d2499'),
        ('#e8f7fb', '#0e85a8', '#084e63'),
    )
    items = stages[:6] or (
        ('数据预处理与特征分析', '清洗原始数据、识别异常值与关键统计特征'),
        ('核心数学模型构建', '建立目标函数、约束体系与多阶段耦合关系'),
        ('算法求解与仿真计算', 'Python 数值求解与多场景参数寻优'),
        ('灵敏度与稳健性检验', '参数扰动评估、三维响应面与误差分析'),
        ('综合结论与决策建议', '量化结论输出与可执行推广方案'),
    )
    cols = min(len(items), 5)
    box_w = 186
    box_h = 110
    gap = 24
    total_w = cols * box_w + (cols - 1) * gap
    start_x = max(36, int((1100 - total_w) / 2))
    y = 96

    prev_id = None
    for idx, (heading, desc) in enumerate(items[:cols]):
        fill, stroke, fcolor = palette[idx % len(palette)]
        cid = f'stage_{idx + 1}'
        label = f'<b>{escape(heading)}</b><br/><span style="font-size:11px;font-weight:normal;color:#42566f;">{escape(desc[:42])}</span>'
        cell = ET.SubElement(root, 'mxCell', {
            'id': cid,
            'value': label,
            'style': (
                f'rounded=1;whiteSpace=wrap;html=1;arcSize=16;shadow=1;'
                f'fillColor={fill};strokeColor={stroke};strokeWidth=2;'
                f'fontFamily=Microsoft YaHei;fontSize=13;fontColor={fcolor};spacing=8;'
            ),
            'vertex': '1', 'parent': '1',
        })
        x = start_x + idx * (box_w + gap)
        ET.SubElement(cell, 'mxGeometry', {
            'x': str(x), 'y': str(y), 'width': str(box_w), 'height': str(box_h), 'as': 'geometry',
        })
        if prev_id is not None:
            edge = ET.SubElement(root, 'mxCell', {
                'id': f'e_{idx}',
                'value': '',
                'style': 'edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeColor=#3b5b84;strokeWidth=2;endArrow=block;endFill=1;',
                'edge': '1', 'parent': '1', 'source': prev_id, 'target': cid,
            })
            ET.SubElement(edge, 'mxGeometry', {'relative': '1', 'as': 'geometry'})
        prev_id = cid

    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(mxfile, encoding='unicode')


def export_drawio_to_png(drawio_path: Path, png_path: Path, *, timeout: int = 35) -> Path | None:
    """Export a .drawio file to high-DPI PNG using local draw.io.exe if installed."""
    exe = find_drawio_executable()
    if exe is None:
        return None
    validate_managed_path(drawio_path)
    validate_managed_path(png_path.parent)
    png_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(exe),
        '--export',
        '--format', 'png',
        '--scale', '2',
        '--border', '16',
        '--output', str(png_path),
        str(drawio_path),
    ]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        if completed.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 200:
            return png_path
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def render_flowchart_with_drawio(
    spec: FlowchartSpec,
    output_dir: Path,
    stem: str,
) -> tuple[bytes, Path]:
    """Save an editable .drawio file and render PNG via draw.io.exe (fallback to Qt painter)."""
    validate_managed_path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    drawio_path = validate_managed_path(output_dir / f'{stem}.drawio')
    png_path = validate_managed_path(output_dir / f'{stem}.png')
    xml_text = flowchart_spec_to_drawio_xml(spec)
    drawio_path.write_text(xml_text, encoding='utf-8')
    exported = export_drawio_to_png(drawio_path, png_path)
    if exported is not None:
        return exported.read_bytes(), drawio_path
    fallback_bytes = render_flowchart_png(spec)
    png_path.write_bytes(fallback_bytes)
    return fallback_bytes, drawio_path


# ── Excel 3D Workbook + Excel COM Export + Matplotlib 3D Visualization ──

def _parse_numeric_csv(csv_path: Path) -> tuple[list[str], list[list[str]], list[int]] | None:
    """Return (headers, rows, numeric_col_indices) if CSV has chartable numeric columns."""
    try:
        text = csv_path.read_text(encoding='utf-8-sig')
    except (OSError, UnicodeDecodeError):
        return None
    rows = list(csv.reader(text.splitlines()))
    if len(rows) < 3 or len(rows[0]) < 2:
        return None
    headers = [cell.strip() or f'列{i + 1}' for i, cell in enumerate(rows[0])]
    data_rows = [r for r in rows[1:61] if len(r) == len(headers)]
    if len(data_rows) < 2:
        return None
    numeric_cols: list[int] = []
    for col_idx in range(len(headers)):
        valid = 0
        for row in data_rows:
            try:
                val = float(row[col_idx])
                if val == val and abs(val) < 1e300:
                    valid += 1
            except (ValueError, TypeError):
                pass
        if valid >= max(2, int(len(data_rows) * 0.7)):
            numeric_cols.append(col_idx)
    if not numeric_cols:
        return None
    return headers, data_rows, numeric_cols


def _export_excel_charts_via_com(xlsx_path: Path, png_dir: Path) -> list[VisualArtifact]:
    """Use installed Microsoft Excel COM to export embedded 3D charts directly to PNG."""
    if sys.platform != 'win32':
        return []
    artifacts: list[VisualArtifact] = []
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return []

    excel = None
    wb = None
    pythoncom.CoInitialize()
    try:
        excel = win32com.client.DispatchEx('Excel.Application')
        excel.Visible = False
        excel.DisplayAlerts = False
        wb = excel.Workbooks.Open(str(xlsx_path.resolve()), ReadOnly=True)
        chart_idx = 0
        for ws in wb.Worksheets:
            co_count = ws.ChartObjects().Count
            for i in range(1, co_count + 1):
                chart_idx += 1
                co = ws.ChartObjects(i)
                out_png = validate_managed_path(png_dir / f'excel-3d-{chart_idx:02d}.png')
                co.Chart.Export(str(out_png), 'PNG')
                if out_png.is_file() and out_png.stat().st_size > 200:
                    title = str(getattr(co.Chart, 'ChartTitle', None).Text) if getattr(co.Chart, 'HasTitle', False) else f'{ws.Name} 三维柱状图'
                    artifacts.append(VisualArtifact(
                        kind='excel_3d',
                        title=title,
                        png_path=out_png,
                        source_path=xlsx_path,
                    ))
    except Exception:
        return artifacts
    finally:
        try:
            if wb is not None:
                wb.Close(False)
        except Exception:
            pass
        try:
            if excel is not None:
                excel.Quit()
        except Exception:
            pass
        pythoncom.CoUninitialize()
    return artifacts


def _find_matplotlib_python() -> Path | None:
    """Locate a Python interpreter that has matplotlib+numpy installed."""
    candidates: list[Path] = []
    try:
        candidates.append(resolve_computation_runtime_root() / 'python.exe')
    except Exception:
        pass
    if getattr(sys, 'frozen', False):
        meipass = Path(getattr(sys, '_MEIPASS', ''))
        candidates.append(meipass / 'computation-runtime' / 'python.exe')
        candidates.append(Path(sys.executable).parent / '_internal' / 'computation-runtime' / 'python.exe')
    candidates.append(Path(r'F:\MathModelPaperStudio\runtime\computation-runtime\python.exe'))
    candidates.append(Path(sys.executable))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _render_matplotlib_3d_via_runtime(csv_files: list[Path], out_dir: Path) -> list[VisualArtifact]:
    """Render high-DPI 3D surface / 3D bar plots using bundled computation-runtime matplotlib."""
    py_exe = _find_matplotlib_python()
    if py_exe is None:
        return []

    manifest_out = validate_managed_path(out_dir / '_charts_3d_manifest.json')
    script = r'''
import csv, json, math, sys
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import cm

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

out_dir = Path(sys.argv[1])
manifest_path = Path(sys.argv[2])
csv_paths = [Path(p) for p in sys.argv[3:]]
results = []

def parse_csv(p):
    rows = list(csv.reader(p.read_text(encoding="utf-8-sig").splitlines()))
    if len(rows) < 3 or len(rows[0]) < 2:
        return None
    headers = [c.strip() or f"C{i+1}" for i, c in enumerate(rows[0])]
    data = [r for r in rows[1:41] if len(r) == len(headers)]
    if len(data) < 2:
        return None
    num_cols = []
    for ci in range(len(headers)):
        vals = []
        for r in data:
            try:
                v = float(r[ci])
                if math.isfinite(v):
                    vals.append(v)
            except Exception:
                pass
        if len(vals) >= max(2, int(len(data) * 0.75)):
            num_cols.append(ci)
    return headers, data, num_cols

idx = 0
for cp in csv_paths[:4]:
    parsed = parse_csv(cp)
    if not parsed:
        continue
    headers, data, num_cols = parsed
    # Pick label column (first non-numeric or col 0) and up to 5 numeric value columns
    label_col = next((i for i in range(len(headers)) if i not in num_cols), 0)
    val_cols = [c for c in num_cols if c != label_col][:5]
    if not val_cols:
        val_cols = num_cols[:5]
    if len(val_cols) < 1:
        continue

    mat = np.zeros((min(len(data), 16), len(val_cols)), dtype=float)
    row_labels = []
    for ri, row in enumerate(data[:16]):
        row_labels.append(str(row[label_col])[:12])
        for ci, col_i in enumerate(val_cols):
            try:
                v = float(row[col_i])
                mat[ri, ci] = v if math.isfinite(v) else 0.0
            except Exception:
                mat[ri, ci] = 0.0

    idx += 1
    stem = cp.stem
    fig = plt.figure(figsize=(8.6, 5.8), dpi=240, facecolor="#ffffff")
    ax = fig.add_subplot(111, projection="3d")
    ax.set_facecolor("#f8fbff")

    n_rows, n_cols = mat.shape
    if n_rows >= 4 and n_cols >= 3:
        # Smooth 3D Surface + wireframe for multi-variable landscape
        X, Y = np.meshgrid(np.arange(n_cols), np.arange(n_rows))
        surf = ax.plot_surface(X, Y, mat, cmap=cm.viridis, edgecolor="#ffffff", linewidth=0.45, alpha=0.92, antialiased=True)
        fig.colorbar(surf, shrink=0.58, aspect=14, pad=0.10, label="数值")
        title = f"{stem} 多维三维响应曲面图"
    else:
        # Crisp 3D Bar Chart
        xs, ys = np.meshgrid(np.arange(n_cols), np.arange(n_rows))
        xs_f = xs.ravel()
        ys_f = ys.ravel()
        zs_f = np.zeros_like(xs_f, dtype=float)
        dz = mat.ravel()
        norm_dz = (dz - dz.min()) / (max(1e-9, dz.max() - dz.min()))
        colors = cm.coolwarm(norm_dz)
        ax.bar3d(xs_f - 0.28, ys_f - 0.28, zs_f, 0.56, 0.56, dz, color=colors, shade=True, edgecolor="#ffffff", linewidth=0.3)
        title = f"{stem} 三维定量对比柱状图"

    ax.set_xticks(np.arange(n_cols))
    ax.set_xticklabels([headers[c][:10] for c in val_cols], fontsize=8, rotation=15)
    step = max(1, n_rows // 6)
    ax.set_yticks(np.arange(0, n_rows, step))
    ax.set_yticklabels([row_labels[i] for i in range(0, n_rows, step)], fontsize=8)
    ax.set_xlabel("指标维度", labelpad=8, fontsize=9.5, fontweight="bold")
    ax.set_ylabel(headers[label_col][:12], labelpad=8, fontsize=9.5, fontweight="bold")
    ax.set_zlabel("计算数值", labelpad=6, fontsize=9.5, fontweight="bold")
    ax.set_title(title, fontsize=12, fontweight="bold", color="#101b2d", pad=12)
    ax.view_init(elev=25, azim=-46)
    plt.tight_layout()
    out_png = out_dir / f"surface-3d-{idx:02d}-{stem[:24]}.png"
    fig.savefig(out_png, dpi=240, bbox_inches="tight", facecolor="#ffffff")
    plt.close(fig)
    results.append({"title": title, "png": str(out_png), "source": str(cp)})

manifest_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
'''
    try:
        completed = subprocess.run(
            [str(py_exe), '-c', script, str(out_dir), str(manifest_out), *(str(p) for p in csv_files)],
            capture_output=True,
            timeout=60,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        if completed.returncode != 0 or not manifest_out.is_file():
            return []
        entries = json.loads(manifest_out.read_text(encoding='utf-8'))
        artifacts = []
        for entry in entries:
            png = Path(entry['png'])
            if png.is_file():
                artifacts.append(VisualArtifact(
                    kind='matplotlib_3d',
                    title=str(entry.get('title', png.stem)),
                    png_path=png,
                    source_path=Path(entry['source']),
                ))
        return artifacts
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def build_excel_and_3d_visuals(
    run_root: Path,
    *,
    paper_title: str = '',
    section_titles: tuple[tuple[str, str], ...] = (),
    enable_excel_com: bool = True,
) -> VisualBundleResult:
    """Generate editable Draw.io architecture diagram, Excel 3D workbook, and 3D PNG charts."""
    validate_managed_path(run_root)
    results_dir = validate_managed_path(run_root / '40_results')
    figures_dir = validate_managed_path(run_root / '50_figures')
    drawio_dir = validate_managed_path(figures_dir / 'drawio')
    charts_3d_dir = validate_managed_path(figures_dir / 'charts_3d')
    results_dir.mkdir(parents=True, exist_ok=True)
    drawio_dir.mkdir(parents=True, exist_ok=True)
    charts_3d_dir.mkdir(parents=True, exist_ok=True)

    notes: list[str] = []
    drawio_files: list[Path] = []
    drawio_figures: list[VisualArtifact] = []

    # 1. Editable Draw.io modeling technical roadmap + PNG export via draw.io.exe
    arch_drawio = validate_managed_path(drawio_dir / 'model-architecture.drawio')
    arch_png = validate_managed_path(drawio_dir / 'model-architecture.png')
    arch_xml = build_architecture_drawio_xml(paper_title or '数学建模总体技术路线图', section_titles)
    arch_drawio.write_text(arch_xml, encoding='utf-8')
    drawio_files.append(arch_drawio)
    exported_png = export_drawio_to_png(arch_drawio, arch_png)
    if exported_png is not None:
        drawio_figures.append(VisualArtifact(
            kind='drawio',
            title='数学建模总体技术路线图（Draw.io）',
            png_path=exported_png,
            source_path=arch_drawio,
        ))
        notes.append('已调用 Draw.io 导出高清架构流程图。')
    else:
        notes.append('已生成可编辑 .drawio 流程图文件。')

    # Collect existing .drawio files generated during paper drafting
    for existing_dio in sorted(drawio_dir.glob('*.drawio')):
        if existing_dio not in drawio_files:
            drawio_files.append(existing_dio)

    # 2. Discover computed CSV result tables for Excel 3D workbook + 3D charts
    csv_files = sorted(
        p for p in results_dir.rglob('*.csv')
        if p.is_file() and not p.name.startswith('.')
    )
    excel_workbook_path: Path | None = None
    figures_3d: list[VisualArtifact] = []

    if csv_files:
        wb = Workbook()
        # Remove initial empty sheet once we populate real sheets
        default_ws = wb.active
        sheets_added = 0
        header_fill = PatternFill('solid', fgColor='0A59F7')
        header_font = Font(name='Microsoft YaHei', size=10, bold=True, color='FFFFFF')
        body_font = Font(name='Microsoft YaHei', size=10, color='101B2D')
        thin = Side(style='thin', color='CBD8EA')
        cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)

        for csv_path in csv_files[:8]:
            parsed = _parse_numeric_csv(csv_path)
            if parsed is None:
                continue
            headers, data_rows, num_cols = parsed
            sheet_name = csv_path.stem[:28].replace('/', '_').replace('\\', '_')
            ws = wb.create_sheet(title=sheet_name)
            sheets_added += 1

            # Header row
            for c_idx, h in enumerate(headers, start=1):
                cell = ws.cell(row=1, column=c_idx, value=h)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal='center', vertical='center')
                cell.border = cell_border

            # Data rows (store numbers as real floats so Excel 3D charts plot cleanly)
            for r_idx, row in enumerate(data_rows, start=2):
                for c_idx, raw_val in enumerate(row, start=1):
                    val: object = raw_val
                    try:
                        fval = float(raw_val)
                        if fval == fval and abs(fval) < 1e300:
                            val = fval
                    except (ValueError, TypeError):
                        pass
                    cell = ws.cell(row=r_idx, column=c_idx, value=val)
                    cell.font = body_font
                    cell.border = cell_border

            # Auto-fit columns
            for col in ws.columns:
                max_len = max(len(str(c.value or '')) for c in col)
                ws.column_dimensions[col[0].column_letter].width = min(26, max(10, max_len + 4))

            # Add native Excel 3D chart (SurfaceChart3D for >=3 numeric cols & >=4 rows, else BarChart3D)
            label_col = next((i for i in range(len(headers)) if i not in num_cols), 0)
            plot_cols = [c for c in num_cols if c != label_col][:5] or num_cols[:5]
            if plot_cols and len(data_rows) >= 2:
                min_c = min(plot_cols) + 1
                max_c = max(plot_cols) + 1
                max_r = min(len(data_rows) + 1, 21)
                if max_c - min_c >= 2 and max_r >= 5:
                    chart = SurfaceChart3D()
                    chart.title = f'{sheet_name} 三维响应曲面图'
                else:
                    chart = BarChart3D()
                    chart.title = f'{sheet_name} 三维柱状对比图'
                    chart.type = 'col'
                chart.style = 10
                chart.width = 18
                chart.height = 11
                data_ref = Reference(ws, min_col=min_c, max_col=max_c, min_row=1, max_row=max_r)
                cats_ref = Reference(ws, min_col=label_col + 1, min_row=2, max_row=max_r)
                chart.add_data(data_ref, titles_from_data=True)
                chart.set_categories(cats_ref)
                ws.add_chart(chart, f'{ws.cell(row=1, column=len(headers) + 2).column_letter}2')

        if sheets_added > 0:
            wb.remove(default_ws)
            excel_workbook_path = validate_managed_path(results_dir / 'paper-charts-3d.xlsx')
            wb.save(excel_workbook_path)
            notes.append(f'已生成含 {sheets_added} 个三维图表工作表的 Excel 文件。')

            if enable_excel_com:
                com_charts = _export_excel_charts_via_com(excel_workbook_path, charts_3d_dir)
                if com_charts:
                    figures_3d.extend(com_charts)
                    notes.append(f'已通过 Excel COM 导出 {len(com_charts)} 张三维图。')

        # Always complement with publication-grade Matplotlib 3D surface/bar charts
        mpl_charts = _render_matplotlib_3d_via_runtime(csv_files, charts_3d_dir)
        if mpl_charts:
            figures_3d.extend(mpl_charts)
            notes.append(f'已生成 {len(mpl_charts)} 张高分辨率 Matplotlib 三维图。')

    return VisualBundleResult(
        drawio_files=tuple(drawio_files),
        excel_workbook=excel_workbook_path,
        figures_3d=tuple(figures_3d),
        drawio_figures=tuple(drawio_figures),
        notes=tuple(notes),
    )
