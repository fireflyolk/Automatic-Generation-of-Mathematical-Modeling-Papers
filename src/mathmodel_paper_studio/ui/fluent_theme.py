"""Initialize Fluent resources with ClearLight Core's HarmonyOS Light Frosted Glass style."""
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme, setThemeColor

from mathmodel_paper_studio.ui.harmony_glass import (
    HARMONY_GLOBAL_QSS,
    HARMONY_PRIMARY,
    build_harmony_palette,
    preferred_harmony_font_family,
)


def apply_fluent_theme(app: QApplication) -> None:
    """Apply HarmonyOS Light Frosted Glass styling while keeping Theme.AUTO nonpersistent."""
    if app is None or QApplication.instance() is not app:
        raise ValueError('Fluent 主题需要当前 QApplication。')
    setTheme(Theme.AUTO, save=False)
    setThemeColor(HARMONY_PRIMARY, save=False)

    font = QFont(app.font())
    font.setFamily(preferred_harmony_font_family())
    app.setFont(font)

    app.setPalette(build_harmony_palette())
    app.setStyleSheet(HARMONY_GLOBAL_QSS)
    app.setProperty('_harmonyGlobalQssApplied', True)
