"""Unit tests for Draw.io XML, Excel 3D workbook, Matplotlib 3D charts, CUMCM LaTeX export, and hedging removal."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from docx import Document
from openpyxl import load_workbook

from mathmodel_paper_studio.paper.flowchart_renderer import (
    FlowchartEdge,
    FlowchartNode,
    FlowchartSpec,
)
from mathmodel_paper_studio.paper.latex_exporter import (
    CUMCM_THESIS_CLS,
    escape_latex,
    export_complete_paper_bundle,
)
from mathmodel_paper_studio.paper.visual_studio import (
    build_architecture_drawio_xml,
    build_excel_and_3d_visuals,
    flowchart_spec_to_drawio_xml,
)
from mathmodel_paper_studio.paper.workflow_notes import publication_text

ROOT = Path(r'F:\MathModelPaperStudio\tmp\mathmodel-paper-studio-tests\latex-visual-export')


class LatexAndVisualExportTests(unittest.TestCase):
    def setUp(self):
        ROOT.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.run_root = Path(self.temp.name) / 'run-demo'
        (self.run_root / '30_code').mkdir(parents=True)
        (self.run_root / '40_results').mkdir(parents=True)
        (self.run_root / '50_figures').mkdir(parents=True)
        (self.run_root / '60_paper').mkdir(parents=True)

    def test_publication_text_eliminates_hedging_and_uncertain_disclaimers(self):
        raw = (
            '通过灵敏度分析与残差检验可知，模型预测误差稳定在 1.8% 以内。'
            '基于当前数据尚不能断言该参数在所有条件下均最优，仅供参考，请人工复核。'
            '综合各项指标，方案二在成本与鲁棒性上取得最佳平衡。'
        )
        cleaned = publication_text(raw)
        self.assertIn('模型预测误差稳定在 1.8% 以内', cleaned)
        self.assertIn('方案二在成本与鲁棒性上取得最佳平衡', cleaned)
        for forbidden in ('不能断言', '仅供参考', '请人工复核'):
            self.assertNotIn(forbidden, cleaned)

    def test_drawio_xml_generators_produce_valid_mxfile_xml(self):
        spec = FlowchartSpec(
            section_key='model',
            caption='塔防最优布局求解流程',
            explanation='展示从网格建模到蒙特卡洛鲁棒检验的完整求解路径。',
            nodes=(
                FlowchartNode('n1', '地图网格建模', 'start', 0, 0),
                FlowchartNode('n2', '整数线性规划求解', 'process', 1, 0),
                FlowchartNode('n3', '蒙特卡洛鲁棒检验', 'end', 2, 0),
            ),
            edges=(
                FlowchartEdge('n1', 'n2', '约束矩阵'),
                FlowchartEdge('n2', 'n3', '最优方案'),
            ),
        )
        xml_spec = flowchart_spec_to_drawio_xml(spec)
        root = ET.fromstring(xml_spec)
        self.assertEqual('mxfile', root.tag)
        self.assertIn('塔防最优布局求解流程', xml_spec)
        self.assertIn('整数线性规划求解', xml_spec)

        arch_xml = build_architecture_drawio_xml(
            '国赛优化建模框架',
            [('数据清洗', '预处理'), ('多目标规划', '核心模型'), ('灵敏度检验', '鲁棒性')],
        )
        arch_root = ET.fromstring(arch_xml)
        self.assertEqual('mxfile', arch_root.tag)
        self.assertIn('国赛优化建模框架', arch_xml)

    def test_excel_3d_workbook_and_matplotlib_3d_charts_are_generated(self):
        csv_path = self.run_root / '40_results' / 'metrics.csv'
        csv_path.write_text(
            'alpha,beta,cost,accuracy,efficiency\n'
            '0.1,1.0,120.5,0.88,0.72\n'
            '0.2,1.5,112.3,0.91,0.79\n'
            '0.3,2.0,104.8,0.94,0.85\n'
            '0.4,2.5,101.2,0.95,0.89\n'
            '0.5,3.0,99.6,0.96,0.91\n',
            encoding='utf-8',
        )
        assets = build_excel_and_3d_visuals(
            self.run_root,
            paper_title='优化参数三维响应分析',
            enable_excel_com=False,
        )
        self.assertIsNotNone(assets.excel_workbook)
        self.assertTrue(assets.excel_workbook.is_file())
        wb = load_workbook(assets.excel_workbook)
        self.assertIn('metrics', wb.sheetnames)
        # Verify at least one native 3D chart exists in the workbook
        chart_count = sum(len(ws._charts) for ws in wb.worksheets)
        self.assertGreaterEqual(chart_count, 1)
        # Verify Matplotlib 3D PNGs were rendered via bundled computation runtime
        self.assertGreaterEqual(len(assets.figures_3d), 1)
        for art in assets.figures_3d:
            self.assertIsNotNone(art.png_path)
            self.assertTrue(art.png_path.is_file())
            self.assertGreater(art.png_path.stat().st_size, 5000)

    def test_export_complete_paper_bundle_creates_cumcm_latex_complete_docx_and_preserves_original_sha(self):
        # Create sample DOCX paper
        paper_path = self.run_root / '60_paper' / 'paper-v0001.docx'
        doc = Document()
        doc.add_heading('基于多目标优化的智能调度模型研究', level=0)
        doc.add_heading('摘要', level=1)
        doc.add_paragraph(
            '本文针对复杂约束下的资源配置问题，建立了混合整数规划与随机仿真联合优化模型。'
            '求解结果表明，最优策略可将综合成本降低 18.6%，系统达标率提升至 96.4%。'
        )
        doc.add_paragraph('关键词：混合整数规划；多目标优化；灵敏度分析；三维响应面')
        doc.add_heading('一、问题重述', level=1)
        doc.add_paragraph('在有限预算与时间窗口内，需要对各节点部署策略进行全局最优规划。')
        doc.add_heading('二、模型建立与求解', level=1)
        doc.add_paragraph('设决策变量为 x_ij，目标函数为最小化总成本与风险加权和。')
        table = doc.add_table(rows=3, cols=3)
        for r_idx, row in enumerate([('方案', '总成本', '达标率'), ('基准方案', '128.4', '81.2%'), ('最优方案', '104.5', '96.4%')]):
            for c_idx, val in enumerate(row):
                table.cell(r_idx, c_idx).text = val
        doc.save(paper_path)
        original_sha = hashlib.sha256(paper_path.read_bytes()).hexdigest()

        # Add CSV data + Python code so appendix & 3D visuals populate
        (self.run_root / '40_results' / 'summary.csv').write_text(
            'x,y,z\n1,2,10\n2,4,18\n3,6,29\n4,8,41\n',
            encoding='utf-8',
        )
        (self.run_root / '30_code' / 'solve.py').write_text(
            'def solve():\n    return 104.5\n',
            encoding='utf-8',
        )

        bundle = export_complete_paper_bundle(
            self.run_root,
            paper_path,
            compile_pdf=False,
            enable_excel_com=False,
        )
        # Original paper-v0001.docx MUST remain byte-for-byte untouched!
        self.assertEqual(original_sha, hashlib.sha256(paper_path.read_bytes()).hexdigest())

        self.assertIsNotNone(bundle.latex_cls_path)
        self.assertTrue(bundle.latex_cls_path.is_file())
        self.assertIn(r'\ProvidesClass{cumcmthesis}', CUMCM_THESIS_CLS)

        self.assertIsNotNone(bundle.latex_main_path)
        self.assertTrue(bundle.latex_main_path.is_file())
        tex = bundle.latex_main_path.read_text(encoding='utf-8')
        self.assertIn(r'\documentclass{cumcmthesis}', tex)
        self.assertIn(r'\begin{cumcmabstract}', tex)
        self.assertIn(r'\cumcmkeywords{', tex)
        self.assertIn(r'\begin{tabular}', tex)
        self.assertIn('def solve():', tex)
        self.assertNotIn('不能断言', tex)

        self.assertIsNotNone(bundle.complete_docx_path)
        self.assertTrue(bundle.complete_docx_path.is_file())
        self.assertNotEqual(bundle.complete_docx_path, paper_path)
        self.assertTrue(bundle.visuals.drawio_files)
        self.assertIsNotNone(bundle.visuals.excel_workbook)
        self.assertEqual(r'100\% \& \$a\_b', escape_latex('100% & $a_b'))


if __name__ == '__main__':
    unittest.main()
