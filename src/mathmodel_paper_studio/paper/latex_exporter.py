"""CUMCM standard LaTeX project generator, XeLaTeX PDF compiler, and Word/PDF bundle exporter."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from zipfile import ZipFile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt

from mathmodel_paper_studio.bootstrap.paths import validate_managed_path
from mathmodel_paper_studio.paper.visual_studio import (
    VisualArtifact,
    VisualBundleResult,
    build_excel_and_3d_visuals,
)
from mathmodel_paper_studio.paper.workflow_notes import publication_text

_CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

# Self-contained CUMCM (全国大学生数学建模竞赛) XeLaTeX thesis class
CUMCM_THESIS_CLS = r"""\NeedsTeXFormat{LaTeX2e}
\ProvidesClass{cumcmthesis}[2026/12/19 CUMCM Mathematical Modeling Thesis Class]
\LoadClass[a4paper,12pt,UTF8]{ctexart}

\RequirePackage{geometry}
\geometry{left=2.5cm,right=2.5cm,top=2.5cm,bottom=2.5cm}

\RequirePackage{amsmath,amssymb,amsthm,bm}
\RequirePackage{graphicx}
\RequirePackage{float}
\RequirePackage{booktabs}
\RequirePackage{longtable}
\RequirePackage{tabularx}
\RequirePackage{array}
\RequirePackage{multirow}
\RequirePackage{caption}
\RequirePackage{setspace}
\RequirePackage{fancyhdr}
\RequirePackage{xcolor}
\RequirePackage{listings}
\RequirePackage[hidelinks]{hyperref}

\onehalfspacing

% CUMCM official heading typography
\ctexset{
  section = {
    format+ = \zihao{4}\heiti\bfseries\centering,
    name = {,、},
    number = \chinese{section},
    aftername = \hspace{0pt},
    beforeskip = 12pt plus 4pt minus 2pt,
    afterskip = 8pt plus 2pt minus 2pt,
  },
  subsection = {
    format+ = \zihao{-4}\heiti\bfseries\raggedright,
    beforeskip = 8pt plus 2pt minus 2pt,
    afterskip = 5pt plus 1pt minus 1pt,
  },
  subsubsection = {
    format+ = \zihao{-4}\heiti\raggedright,
    beforeskip = 6pt plus 2pt minus 2pt,
    afterskip = 4pt plus 1pt minus 1pt,
  }
}

\captionsetup{
  font={small,bf},
  labelfont={bf},
  labelsep=quad,
  justification=centering
}

\pagestyle{fancy}
\fancyhf{}
\cfoot{\zihao{-5}\thepage}
\renewcommand{\headrulewidth}{0pt}

\lstset{
  basicstyle=\ttfamily\footnotesize,
  breaklines=true,
  breakatwhitespace=false,
  frame=single,
  rulecolor=\color[RGB]{200,214,232},
  backgroundcolor=\color[RGB]{247,250,255},
  keywordstyle=\color[RGB]{10,89,247}\bfseries,
  commentstyle=\color[RGB]{10,153,117},
  stringstyle=\color[RGB]{180,90,10},
  numbers=left,
  numberstyle=\tiny\color[RGB]{120,136,158},
  showstringspaces=false,
  tabsize=4,
  columns=flexible
}

\newcommand{\cumcmtitle}[1]{\def\@cumcmtitle{#1}}
\newcommand{\cumcmkeywords}[1]{\def\@cumcmkeywords{#1}}
\def\@cumcmtitle{数学建模论文}
\def\@cumcmkeywords{}

\newenvironment{cumcmabstract}{%
  \thispagestyle{empty}
  \begin{center}
    {\zihao{3}\heiti\bfseries \@cumcmtitle \par}
    \vspace{14pt}
    {\zihao{4}\heiti\bfseries 摘\quad 要 \par}
  \end{center}
  \vspace{6pt}
  \zihao{-4}\songti
}{%
  \par\vspace{12pt}
  \noindent{\heiti\bfseries 关键词：}\@cumcmkeywords
  \newpage
  \setcounter{page}{1}
}
"""

_LATEX_SPECIAL = {
    '\\': r'\textbackslash{}',
    '&': r'\&',
    '%': r'\%',
    '$': r'\$',
    '#': r'\#',
    '_': r'\_',
    '{': r'\{',
    '}': r'\}',
    '~': r'\textasciitilde{}',
    '^': r'\textasciicircum{}',
}
_LATEX_RE = re.compile(r'[\\&%$#_{}~^]')

_HEADING_PREFIX_RE = re.compile(
    r'^(?:[一二三四五六七八九十百]+[、.．]\s*|[0-9]+(?:\.[0-9]+)*[、.．\s]+)'
)


@dataclass(frozen=True)
class ExportBundleResult:
    docx_path: Path | None
    complete_docx_path: Path | None
    latex_dir: Path | None
    latex_main_path: Path | None
    latex_cls_path: Path | None
    pdf_path: Path | None
    word_pdf_path: Path | None
    visuals: VisualBundleResult
    pdf_engine: str
    compile_log: str = ''


def escape_latex(text: str) -> str:
    """Escape plain prose safely for XeLaTeX while stripping control characters."""
    cleaned = ''.join(ch for ch in str(text) if ord(ch) >= 32 or ch in '\n\t')
    return _LATEX_RE.sub(lambda m: _LATEX_SPECIAL[m.group(0)], cleaned)


def _strip_heading_prefix(text: str) -> str:
    stripped = _HEADING_PREFIX_RE.sub('', text.strip()).strip()
    return stripped or text.strip()


def _sanitize_equation_latex(expr: str) -> str:
    text = str(expr).strip()
    if text.startswith('$$') and text.endswith('$$'):
        text = text[2:-2].strip()
    elif text.startswith('$') and text.endswith('$'):
        text = text[1:-1].strip()
    # Replace common Unicode math symbols with clean LaTeX equivalents
    replacements = (
        ('≤', r'\le '), ('≥', r'\ge '), ('≠', r'\ne '), ('≈', r'\approx '),
        ('×', r'\times '), ('·', r'\cdot '), ('÷', r'\div '), ('±', r'\pm '),
        ('∑', r'\sum '), ('∏', r'\prod '), ('∫', r'\int '), ('∞', r'\infty '),
        ('α', r'\alpha '), ('β', r'\beta '), ('γ', r'\gamma '), ('δ', r'\delta '),
        ('ε', r'\varepsilon '), ('θ', r'\theta '), ('λ', r'\lambda '), ('μ', r'\mu '),
        ('σ', r'\sigma '), ('τ', r'\tau '), ('φ', r'\varphi '), ('ω', r'\omega '),
        ('Δ', r'\Delta '), ('Ω', r'\Omega '), ('∈', r'\in '), ('∀', r'\forall '),
    )
    for src, dst in replacements:
        text = text.replace(src, dst)
    return text


def find_xelatex_executable() -> Path | None:
    """Locate xelatex.exe across PATH and common MiKTeX / TeX Live locations."""
    for name in ('xelatex', 'xelatex.exe'):
        hit = shutil.which(name)
        if hit and Path(hit).is_file():
            return Path(hit)
    candidates = (
        Path(r'F:\lateX下载的地方\miktex\bin\x64\xelatex.exe'),
        Path(r'C:\Program Files\MiKTeX\miktex\bin\x64\xelatex.exe'),
        Path.home() / 'AppData' / 'Local' / 'Programs' / 'MiKTeX' / 'miktex' / 'bin' / 'x64' / 'xelatex.exe',
        Path(r'C:\texlive\2025\bin\windows\xelatex.exe'),
        Path(r'C:\texlive\2024\bin\windows\xelatex.exe'),
        Path(r'D:\texlive\2025\bin\windows\xelatex.exe'),
        Path(r'D:\MiKTeX\miktex\bin\x64\xelatex.exe'),
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    env_path = os.environ.get('XELATEX_EXE', '').strip()
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    return None


def _extract_docx_structure(docx_path: Path) -> dict:
    """Read title, abstract, keywords, sections, tables, and embedded images from a Word DOCX."""
    doc = Document(str(docx_path))
    title = ''
    abstract_lines: list[str] = []
    keywords = ''
    sections: list[dict] = []
    current_sec: dict | None = None
    current_sub: dict | None = None
    in_abstract = False

    for para in doc.paragraphs:
        raw = para.text.strip()
        if not raw:
            continue
        style_name = (para.style.name if para.style is not None else '').casefold()
        cleaned = publication_text(raw) or raw

        if not title and ('title' in style_name or (not sections and not in_abstract and len(cleaned) <= 72)):
            if cleaned not in ('摘要', '摘 要', '摘　要'):
                title = cleaned
                continue

        if cleaned in ('摘要', '摘 要', '摘　要'):
            in_abstract = True
            continue

        if in_abstract and (cleaned.startswith('关键词') or cleaned.startswith('关键字')):
            keywords = re.sub(r'^关键[词字]\s*[:：]?\s*', '', cleaned).strip()
            in_abstract = False
            continue

        is_h1 = ('heading 1' in style_name or '标题 1' in style_name
                 or bool(re.match(r'^[一二三四五六七八九十]+[、.．]', cleaned) and len(cleaned) <= 45))
        is_h2 = ('heading 2' in style_name or '标题 2' in style_name
                 or bool(re.match(r'^[0-9]+\.[0-9]+\s*\S', cleaned) and len(cleaned) <= 55))

        if is_h1:
            in_abstract = False
            current_sec = {
                'title': _strip_heading_prefix(cleaned),
                'paragraphs': [],
                'subsections': [],
            }
            sections.append(current_sec)
            current_sub = None
        elif is_h2:
            in_abstract = False
            if current_sec is None:
                current_sec = {'title': '模型分析与求解', 'paragraphs': [], 'subsections': []}
                sections.append(current_sec)
            current_sub = {'title': _strip_heading_prefix(cleaned), 'paragraphs': []}
            current_sec['subsections'].append(current_sub)
        elif in_abstract:
            abstract_lines.append(cleaned)
        else:
            if current_sub is not None:
                current_sub['paragraphs'].append(cleaned)
            elif current_sec is not None:
                current_sec['paragraphs'].append(cleaned)
            else:
                abstract_lines.append(cleaned)

    tables: list[tuple[list[str], list[list[str]]]] = []
    for tbl in doc.tables:
        rows = [[cell.text.strip().replace('\n', ' ') for cell in row.cells] for row in tbl.rows]
        if len(rows) >= 2 and len(rows[0]) >= 2:
            tables.append((rows[0], rows[1:41]))

    # Extract embedded PNG/JPG figures from DOCX media/
    embedded_images: list[tuple[str, bytes]] = []
    try:
        with ZipFile(docx_path, 'r') as zf:
            for member in sorted(zf.namelist()):
                if member.startswith('word/media/') and Path(member).suffix.casefold() in ('.png', '.jpg', '.jpeg'):
                    embedded_images.append((Path(member).name, zf.read(member)))
    except Exception:
        pass

    return {
        'title': title or docx_path.stem,
        'abstract': '\n\n'.join(abstract_lines) if abstract_lines else '本文针对竞赛问题建立完整数学模型并给出定量求解与敏感性验证。',
        'keywords': keywords or '数学建模；优化求解；灵敏度分析；数值仿真',
        'sections': sections,
        'tables': tables,
        'embedded_images': embedded_images,
    }


def _collect_run_figures(run_root: Path, visuals: VisualBundleResult) -> list[tuple[str, Path]]:
    """Collect calculation PNGs, Draw.io diagrams, and 3D charts without duplicates."""
    seen: set[Path] = set()
    collected: list[tuple[str, Path]] = []

    def _add(caption: str, path: Path | None):
        if path is None or not path.is_file():
            return
        resolved = path.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        collected.append((caption, path))

    for art in visuals.drawio_figures:
        _add(art.title, art.png_path)
    for art in visuals.figures_3d:
        _add(art.title, art.png_path)

    fig_root = run_root / '50_figures'
    if fig_root.is_dir():
        for png in sorted(fig_root.rglob('*.png')):
            if png.name.startswith('.'):
                continue
            label = png.stem.replace('-', ' ').replace('_', ' ')
            _add(f'数值计算与模型可视化结果（{label}）', png)

    return collected


def _build_latex_table(headers: list[str], rows: list[list[str]], caption: str) -> str:
    ncols = len(headers)
    col_spec = 'l' + 'c' * (ncols - 1)
    head_line = ' & '.join(r'\textbf{' + escape_latex(h[:24]) + '}' for h in headers) + r' \\'
    body_lines = []
    for row in rows[:24]:
        padded = (row + [''] * ncols)[:ncols]
        body_lines.append(' & '.join(escape_latex(cell[:36]) for cell in padded) + r' \\')
    body = '\n'.join(body_lines)
    return (
        '\\begin{table}[H]\n'
        '  \\centering\n'
        f'  \\caption{{{escape_latex(caption)}}}\n'
        '  \\resizebox{\\linewidth}{!}{%\n'
        f'  \\begin{{tabular}}{{{col_spec}}}\n'
        '    \\toprule\n'
        f'    {head_line}\n'
        '    \\midrule\n'
        f'{body}\n'
        '    \\bottomrule\n'
        '  \\end{tabular}%\n'
        '  }\n'
        '\\end{table}\n'
    )


def _render_latex_source(
    parsed: dict,
    copied_figures: list[tuple[str, str]],
    source_code: str,
) -> str:
    lines = [
        r'\documentclass{cumcmthesis}',
        '',
        f'\\cumcmtitle{{{escape_latex(parsed["title"])}}}',
        f'\\cumcmkeywords{{{escape_latex(parsed["keywords"])}}}',
        '',
        r'\begin{document}',
        '',
        r'\begin{cumcmabstract}',
        escape_latex(parsed['abstract']),
        r'\end{cumcmabstract}',
        '',
    ]

    sections = parsed['sections'] or [{'title': '问题分析与数学模型', 'paragraphs': [parsed['abstract']], 'subsections': []}]
    inserted_tables = False
    inserted_figures = False

    for s_idx, sec in enumerate(sections):
        sec_title = sec['title']
        lines.append(f'\\section{{{escape_latex(sec_title)}}}')
        for para in sec.get('paragraphs', ()):
            lines.append(escape_latex(para))
            lines.append('')
        for sub in sec.get('subsections', ()):
            lines.append(f'\\subsection{{{escape_latex(sub["title"])}}}')
            for para in sub.get('paragraphs', ()):
                lines.append(escape_latex(para))
                lines.append('')

        # Place tables & figures naturally inside Results / Solution / Model section
        if not inserted_tables and parsed['tables'] and any(k in sec_title for k in ('结果', '求解', '符号', '讨论', '检验')):
            for t_idx, (headers, rows) in enumerate(parsed['tables'], start=1):
                lines.append(_build_latex_table(headers, rows, f'核心指标与建模数据汇总表 {t_idx}'))
            inserted_tables = True

        if not inserted_figures and copied_figures and any(k in sec_title for k in ('结果', '求解', '检验', '分析', '讨论')):
            for caption, rel_fig in copied_figures:
                lines.extend([
                    r'\begin{figure}[H]',
                    r'  \centering',
                    f'  \\includegraphics[width=0.84\\linewidth]{{{rel_fig}}}',
                    f'  \\caption{{{escape_latex(caption)}}}',
                    r'\end{figure}',
                    '',
                ])
            inserted_figures = True

    if not inserted_tables and parsed['tables']:
        lines.append(r'\section{核心计算数据表}')
        for t_idx, (headers, rows) in enumerate(parsed['tables'], start=1):
            lines.append(_build_latex_table(headers, rows, f'核心指标与建模数据汇总表 {t_idx}'))

    if not inserted_figures and copied_figures:
        lines.append(r'\section{模型可视化、流程图与三维分析图}')
        for caption, rel_fig in copied_figures:
            lines.extend([
                r'\begin{figure}[H]',
                r'  \centering',
                f'  \\includegraphics[width=0.84\\linewidth]{{{rel_fig}}}',
                f'  \\caption{{{escape_latex(caption)}}}',
                r'\end{figure}',
                '',
            ])

    if source_code.strip():
        lines.extend([
            r'\newpage',
            r'\section*{附录：核心求解程序代码}',
            r'\addcontentsline{toc}{section}{附录：核心求解程序代码}',
            r'\begin{lstlisting}[language=Python]',
            source_code.strip()[:18000],
            r'\end{lstlisting}',
            '',
        ])

    lines.append(r'\end{document}')
    return '\n'.join(lines) + '\n'


def compile_latex_to_pdf(latex_dir: Path, tex_name: str = 'main.tex', *, timeout: int = 120) -> tuple[Path | None, str]:
    """Compile main.tex to PDF with 2 passes of XeLaTeX."""
    xelatex = find_xelatex_executable()
    if xelatex is None:
        return None, '未检测到本地 XeLaTeX 环境。'
    validate_managed_path(latex_dir)
    cmd = [
        str(xelatex),
        '-interaction=nonstopmode',
        '-halt-on-error',
        tex_name,
    ]
    log_tail = ''
    for _pass in range(2):
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(latex_dir),
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=timeout,
                check=False,
                creationflags=_CREATE_NO_WINDOW,
            )
            log_tail = (proc.stdout + '\n' + proc.stderr)[-2000:]
            if proc.returncode != 0:
                return None, log_tail
        except (OSError, subprocess.SubprocessError) as exc:
            return None, str(exc)
    pdf = latex_dir / (Path(tex_name).stem + '.pdf')
    if pdf.is_file() and pdf.stat().st_size > 500:
        return pdf, log_tail
    return None, log_tail


def export_docx_to_pdf_via_word(docx_path: Path, pdf_path: Path) -> Path | None:
    """Use Microsoft Word COM (ExportAsFixedFormat) to export DOCX to PDF."""
    if sys.platform != 'win32':
        return None
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None

    word = None
    doc = None
    pythoncom.CoInitialize()
    try:
        word = win32com.client.DispatchEx('Word.Application')
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(str(docx_path.resolve()), ReadOnly=True)
        # 17 == wdExportFormatPDF
        doc.ExportAsFixedFormat(OutputFileName=str(pdf_path.resolve()), ExportFormat=17)
        if pdf_path.is_file() and pdf_path.stat().st_size > 500:
            return pdf_path
    except Exception:
        return None
    finally:
        try:
            if doc is not None:
                doc.Close(False)
        except Exception:
            pass
        try:
            if word is not None:
                word.Quit()
        except Exception:
            pass
        pythoncom.CoUninitialize()
    return None


def _build_complete_docx_with_visuals(
    source_docx: Path,
    target_docx: Path,
    extra_visuals: list[VisualArtifact],
) -> Path:
    """Create a complete Word copy appending any newly rendered Draw.io / 3D figures."""
    validate_managed_path(source_docx)
    validate_managed_path(target_docx.parent)
    doc = Document(str(source_docx))

    # Clean any stray hedging clauses from paragraph text without altering styles/equations
    for para in doc.paragraphs:
        if para.text.strip():
            cleaned = publication_text(para.text)
            if cleaned and cleaned != para.text and not para._p.findall('.//{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath'):
                para.text = cleaned

    valid_visuals = [v for v in extra_visuals if v.png_path is not None and v.png_path.is_file()]
    if valid_visuals:
        heading = doc.add_heading('模型技术路线图与三维可视化分析', level=1)
        heading.alignment = WD_ALIGN_PARAGRAPH.LEFT
        for idx, visual in enumerate(valid_visuals, start=1):
            pic_p = doc.add_paragraph()
            pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            pic_p.add_run().add_picture(str(visual.png_path), width=Cm(14.8))
            cap_p = doc.add_paragraph()
            cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = cap_p.add_run(f'附图 {idx}  {visual.title}')
            run.bold = True
            run.font.size = Pt(10.5)

    doc.save(str(target_docx))
    return target_docx


def export_complete_paper_bundle(
    run_root: Path,
    docx_path: Path,
    *,
    compile_pdf: bool = True,
    enable_excel_com: bool = True,
    enable_word_pdf_fallback: bool = True,
) -> ExportBundleResult:
    """Export CUMCM LaTeX project, enhanced Word DOCX, Draw.io diagrams, Excel 3D charts, and PDF."""
    validate_managed_path(run_root)
    validate_managed_path(docx_path)
    paper_dir = validate_managed_path(run_root / '60_paper')
    latex_dir = validate_managed_path(paper_dir / 'latex')
    latex_fig_dir = validate_managed_path(latex_dir / 'figures')
    latex_fig_dir.mkdir(parents=True, exist_ok=True)

    parsed = _extract_docx_structure(docx_path)
    section_pairs = tuple(
        (sec['title'], (sec['paragraphs'][0][:42] if sec['paragraphs'] else '核心模型分析与计算'))
        for sec in parsed['sections'][:5]
    )

    # 1. Generate Draw.io diagram + Excel 3D workbook + 3D PNG charts
    visuals = build_excel_and_3d_visuals(
        run_root,
        paper_title=parsed['title'],
        section_titles=section_pairs,
        enable_excel_com=enable_excel_com,
    )

    # 2. Build enhanced complete Word deliverable without mutating hash-verified paper-v*.docx
    complete_docx = validate_managed_path(paper_dir / 'paper-complete.docx')
    extra_visuals = [*visuals.drawio_figures, *visuals.figures_3d]
    _build_complete_docx_with_visuals(docx_path, complete_docx, extra_visuals)

    # 3. Copy figures into latex/figures/ with clean ASCII filenames for rock-solid XeLaTeX
    copied_figures: list[tuple[str, str]] = []
    fig_counter = 0
    for caption, src_png in _collect_run_figures(run_root, visuals):
        fig_counter += 1
        ext = src_png.suffix.casefold() or '.png'
        dest_name = f'fig-{fig_counter:02d}{ext}'
        shutil.copyfile(src_png, latex_fig_dir / dest_name)
        copied_figures.append((caption, f'figures/{dest_name}'))

    if not copied_figures and parsed['embedded_images']:
        for img_name, img_bytes in parsed['embedded_images'][:12]:
            fig_counter += 1
            ext = Path(img_name).suffix.casefold() or '.png'
            dest_name = f'fig-{fig_counter:02d}{ext}'
            (latex_fig_dir / dest_name).write_bytes(img_bytes)
            copied_figures.append((f'模型计算与可视化图 {fig_counter}', f'figures/{dest_name}'))

    # 4. Read Python modeling source code for CUMCM appendix
    source_code = ''
    src_candidates = [run_root / '30_src' / 'generated.py']
    for code_dir_name in ('30_src', '30_code'):
        code_dir = run_root / code_dir_name
        if code_dir.is_dir():
            src_candidates.extend(sorted(code_dir.glob('*.py')))
    for src_candidate in src_candidates:
        if src_candidate.is_file():
            try:
                source_code = src_candidate.read_text(encoding='utf-8', errors='replace')
                if source_code.strip():
                    break
            except OSError:
                source_code = ''

    # 5. Write cumcmthesis.cls and main.tex
    cls_path = validate_managed_path(latex_dir / 'cumcmthesis.cls')
    main_tex = validate_managed_path(latex_dir / 'main.tex')
    cls_path.write_text(CUMCM_THESIS_CLS, encoding='utf-8', newline='\n')
    tex_source = _render_latex_source(parsed, copied_figures, source_code)
    main_tex.write_text(tex_source, encoding='utf-8', newline='\n')

    # 6. Compile PDF via XeLaTeX (with Word COM PDF fallback)
    final_pdf: Path | None = None
    word_pdf: Path | None = None
    pdf_engine = 'none'
    compile_log = ''
    if compile_pdf:
        compiled_pdf, compile_log = compile_latex_to_pdf(latex_dir, 'main.tex')
        if compiled_pdf is not None:
            final_pdf = validate_managed_path(paper_dir / 'paper-cumcm.pdf')
            shutil.copyfile(compiled_pdf, final_pdf)
            pdf_engine = 'xelatex'
        elif enable_word_pdf_fallback:
            word_target = validate_managed_path(paper_dir / 'paper-word.pdf')
            word_pdf = export_docx_to_pdf_via_word(complete_docx, word_target)
            if word_pdf is not None:
                final_pdf = word_pdf
                pdf_engine = 'word_com'

    return ExportBundleResult(
        docx_path=docx_path,
        complete_docx_path=complete_docx,
        latex_dir=latex_dir,
        latex_main_path=main_tex,
        latex_cls_path=cls_path,
        pdf_path=final_pdf,
        word_pdf_path=word_pdf,
        visuals=visuals,
        pdf_engine=pdf_engine,
        compile_log=compile_log,
    )
