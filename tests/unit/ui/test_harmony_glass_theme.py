"""Unit tests for ClearLight Core HarmonyOS Light Frosted Glass UI styling."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(r'F:\MathModelPaperStudio\tmp\mathmodel-paper-studio-harmony-glass\tests')
_CHILD_FLAG = 'MATHMODEL_HARMONY_GLASS_CHILD'


if os.environ.get(_CHILD_FLAG) == '1':
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout
    from qfluentwidgets import (
        BodyLabel, CaptionLabel, CardWidget, ComboBox, FluentIcon,
        LineEdit, PrimaryPushButton, ProgressBar, PushButton, Theme,
        TitleLabel, qconfig,
    )

    from mathmodel_paper_studio.bootstrap.paths import AppPaths
    from mathmodel_paper_studio.ui.fluent_theme import apply_fluent_theme
    from mathmodel_paper_studio.ui.harmony_glass import (
        HARMONY_PRIMARY,
        HarmonyClickSparkOverlay,
        apply_harmony_dialog,
        apply_harmony_glass_tree,
        create_harmony_emblem_pixmap,
        is_offscreen_platform,
        paint_harmony_aurora,
        style_gradient_title,
    )
    from mathmodel_paper_studio.ui.main_window import MainWindow

    APP = None

    class _EmptyProjects:
        def list_all(self):
            return ()

        def get(self, _project_id):
            return None

    class _NoopPool:
        def start(self, _worker):
            pass

    class HarmonyGlassThemeTests(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            global APP
            ROOT.mkdir(parents=True, exist_ok=True)
            APP = QApplication.instance() or QApplication([])

        @classmethod
        def tearDownClass(cls):
            APP.closeAllWindows()
            APP.processEvents()

        def test_apply_fluent_theme_preserves_auto_and_sets_harmony_blue(self):
            apply_fluent_theme(APP)
            self.assertIs(qconfig.themeMode.value, Theme.AUTO)
            self.assertEqual(HARMONY_PRIMARY, qconfig.themeColor.value.name().lower())
            self.assertTrue(APP.property('_harmonyGlobalQssApplied'))
            self.assertIn('#0a59f7', APP.styleSheet())

        def test_aurora_painter_and_brand_emblem_render_non_empty_pixels(self):
            img = QImage(320, 200, QImage.Format.Format_ARGB32)
            img.fill(Qt.GlobalColor.transparent)
            painter = QPainter(img)
            paint_harmony_aurora(painter, QRect(0, 0, 320, 200), phase=0.5, mouse_norm=(0.4, 0.3))
            painter.end()
            self.assertGreater(img.pixelColor(160, 100).alpha(), 200)

            emblem = create_harmony_emblem_pixmap(28)
            self.assertFalse(emblem.isNull())
            self.assertEqual(56, emblem.width())

        def test_dialog_and_controls_render_with_harmony_glass_filters(self):
            apply_fluent_theme(APP)
            dialog = QDialog()
            self.addCleanup(dialog.close)
            lay = QVBoxLayout(dialog)
            heading = TitleLabel('测试页面', dialog)
            style_gradient_title(heading)
            lay.addWidget(heading)
            card = CardWidget(dialog)
            card_lay = QVBoxLayout(card)
            card_lay.addWidget(TitleLabel('卡片标题', card))
            card_lay.addWidget(BodyLabel('正文内容', card))
            card_lay.addWidget(CaptionLabel('说明文字', card))
            primary = PrimaryPushButton('主按钮', card)
            primary.setIcon(FluentIcon.PLAY)
            secondary = PushButton('次按钮', card)
            secondary.setIcon(FluentIcon.FOLDER)
            danger = PushButton('删除', card)
            danger.setObjectName('deleteSelectedProject')
            combo = ComboBox(card)
            combo.addItem('选项一')
            edit = LineEdit(card)
            bar = ProgressBar(card)
            for w in (primary, secondary, danger, combo, edit, bar):
                card_lay.addWidget(w)
            lay.addWidget(card)

            apply_harmony_dialog(dialog)
            apply_harmony_glass_tree(dialog)
            dialog.resize(420, 360)
            dialog.show()
            APP.processEvents()
            pixmap = dialog.grab()
            self.assertFalse(pixmap.isNull())
            self.assertTrue(card.property('_harmonyGlassInstalled'))
            self.assertTrue(primary.property('_harmonyStyled'))
            self.assertTrue(secondary.property('_harmonyStyled'))
            self.assertTrue(danger.property('_harmonyStyled'))
            self.assertTrue(combo.property('_harmonyStyled'))
            self.assertTrue(edit.property('_harmonyStyled'))
            self.assertTrue(bar.property('_harmonyStyled'))
            self.assertTrue(is_offscreen_platform())

            overlay = HarmonyClickSparkOverlay(dialog)
            overlay.spawn(QPoint(20, 20))
            self.assertFalse(overlay.isVisible())
            dialog.close()
            dialog.deleteLater()
            APP.processEvents()

        def test_main_window_installs_harmony_chrome_and_renders_cleanly(self):
            apply_fluent_theme(APP)
            tmp = tempfile.TemporaryDirectory(dir=ROOT)
            self.addCleanup(tmp.cleanup)
            window = MainWindow(
                AppPaths(Path(tmp.name) / 'app'),
                project_repository=_EmptyProjects(),
                project_service=object(),
                workflow_engine=object(),
                run_repository=object(),
                thread_pool=_NoopPool(),
            )
            window.resize(1120, 740)
            window.show()
            APP.processEvents()
            self.assertTrue(window.stackedWidget.property('isTransparent'))
            self.assertTrue(window.titleBar.property('_harmonyTitleBarInstalled'))
            self.assertTrue(window.navigationInterface.panel.property('_harmonyNavInstalled'))
            self.assertFalse(window.grab().isNull())
            window.close()
            window.deleteLater()
            APP.processEvents()

else:
    class HarmonyGlassThemeProcessTests(unittest.TestCase):
        def test_harmony_glass_theme_in_isolated_qt_process(self):
            ROOT.mkdir(parents=True, exist_ok=True)
            environment = dict(os.environ)
            environment.update({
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
                env=environment,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=30,
                check=False,
            )
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn('Ran 4 tests', result.stderr)


if __name__ == '__main__':
    unittest.main()
