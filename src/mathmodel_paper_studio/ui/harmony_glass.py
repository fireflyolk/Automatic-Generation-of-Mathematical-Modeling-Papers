"""HarmonyOS Light Frosted Glass visual system migrated from ClearLight Core."""
from __future__ import annotations

import math
import time
import weakref
from typing import Iterable

from PySide6.QtCore import QByteArray, QEvent, QFile, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QBrush, QColor, QConicalGradient, QFont, QFontDatabase, QGuiApplication,
    QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
    QRadialGradient,
)
from PySide6.QtSvg import QSvgRenderer
from shiboken6 import isValid as qt_is_valid
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFrame, QLabel, QListWidget,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QTextBrowser, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CaptionLabel, CardWidget, ComboBox, FluentIcon, FluentIconBase,
    LineEdit, PrimaryPushButton, ProgressBar, PushButton, SubtitleLabel,
    TextEdit, Theme, TitleLabel, setCustomStyleSheet,
)
from qfluentwidgets.components.widgets.label import FluentLabelBase
from qfluentwidgets.common.icon import drawIcon

# ── Design Tokens (ClearLight Core · HarmonyOS Light Frosted Glass) ──
HARMONY_BG = '#eef3fb'
HARMONY_TEXT = '#101b2d'
HARMONY_MUTED = '#50637c'
HARMONY_PRIMARY = '#0a59f7'
HARMONY_PRIMARY_HOVER = '#0046d5'
HARMONY_GREEN = '#0a9975'
HARMONY_AMBER = '#c9770e'
HARMONY_RED = '#dc3530'
HARMONY_PURPLE = '#6b4de6'

_FONT_CANDIDATES = (
    'HarmonyOS Sans SC',
    'Microsoft YaHei UI',
    'PingFang SC',
    'Microsoft YaHei',
    'Noto Sans CJK SC',
)

_DANGER_BUTTON_NAMES = frozenset((
    'deleteSelectedProject',
    'removeProjectDataFile',
    'clearRunObserver',
))

# Pastel aurora orbs matching ClearLight Core's optical-fx.js
_AURORA_ORBS = (
    (0.16, 0.16, 0.40, 0.22, 0.18, 0.4, 1.1, (72, 152, 255), 0.28),
    (0.84, 0.14, 0.38, 0.19, 0.24, 2.1, 0.7, (255, 190, 96), 0.28),
    (0.78, 0.78, 0.40, 0.21, 0.17, 3.8, 2.5, (30, 206, 178), 0.23),
    (0.22, 0.82, 0.36, 0.18, 0.22, 5.0, 4.1, (134, 120, 255), 0.18),
)

# Prismatic soft sunbeams fanning from top-center
_LIGHT_BEAMS = (
    (-0.50, 0.28, 0.90, 0.3, 0.34, (255, 255, 255), 0.46),
    (-0.20, 0.24, 1.00, 1.6, 0.40, (96, 168, 255), 0.16),
    (0.08, 0.30, 1.04, 2.9, 0.30, (255, 204, 122), 0.18),
    (0.34, 0.24, 0.94, 4.2, 0.38, (38, 204, 176), 0.14),
    (0.56, 0.26, 0.86, 5.4, 0.35, (255, 255, 255), 0.38),
)


def is_offscreen_platform() -> bool:
    """Return True when running in headless offscreen tests (no idle timers)."""
    name = (QGuiApplication.platformName() or '').casefold()
    return name in ('offscreen', 'minimal', 'minimalegl')


def preferred_harmony_font_family() -> str:
    """Select the closest available HarmonyOS / CJK sans-serif family."""
    available = set(QFontDatabase.families())
    for family in _FONT_CANDIDATES:
        if family in available:
            return family
    return 'Microsoft YaHei UI'


def build_harmony_palette() -> QPalette:
    """Build a crisp light HarmonyOS QPalette so widgets stay legible on any OS theme."""
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor('#eef3fb'))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(HARMONY_TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(255, 255, 255, 195))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor('#f4f8ff'))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor('#ffffff'))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(HARMONY_TEXT))
    palette.setColor(QPalette.ColorRole.Text, QColor(HARMONY_TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor('#ffffff'))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(HARMONY_TEXT))
    palette.setColor(QPalette.ColorRole.BrightText, QColor('#ffffff'))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(HARMONY_PRIMARY))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor('#ffffff'))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor('#7c8fa6'))
    palette.setColor(QPalette.ColorRole.Link, QColor(HARMONY_PRIMARY))
    palette.setColor(QPalette.ColorRole.LinkVisited, QColor(HARMONY_PURPLE))
    return palette


# ── Widget-Level QSS Fragments (used via setCustomStyleSheet on qfluentwidgets) ──

_PRIMARY_BUTTON_QSS = """
PrimaryPushButton {
    color: #ffffff;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #2a78ff, stop:1 #0a59f7);
    border: 1px solid rgba(255, 255, 255, 128);
    border-radius: 10px;
    padding: 6px 14px;
    min-height: 22px;
    font-weight: 600;
    outline: none;
}
PrimaryPushButton[hasIcon=true] {
    padding: 6px 14px 6px 34px;
}
PrimaryPushButton:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3e87ff, stop:1 #0e63ff);
    border: 1px solid rgba(255, 255, 255, 180);
    color: #ffffff;
}
PrimaryPushButton:pressed {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0a59f7, stop:1 #0046d5);
    color: rgba(255, 255, 255, 230);
}
PrimaryPushButton:disabled {
    background: rgba(10, 89, 247, 78);
    border: 1px solid rgba(255, 255, 255, 90);
    color: rgba(255, 255, 255, 210);
}
"""

_SECONDARY_BUTTON_QSS = """
PushButton {
    color: #101b2d;
    background: rgba(255, 255, 255, 192);
    border: 1px solid rgba(16, 44, 86, 30);
    border-top: 1px solid rgba(255, 255, 255, 235);
    border-radius: 10px;
    padding: 6px 14px;
    min-height: 22px;
    font-weight: 600;
    outline: none;
}
PushButton[hasIcon=true] {
    padding: 6px 14px 6px 34px;
}
PushButton:hover {
    background: rgba(255, 255, 255, 244);
    border: 1px solid rgba(10, 89, 247, 72);
    color: #0a59f7;
}
PushButton:pressed {
    background: rgba(235, 244, 255, 238);
    border: 1px solid rgba(10, 89, 247, 96);
    color: #0046d5;
}
PushButton:disabled {
    background: rgba(255, 255, 255, 122);
    border: 1px solid rgba(16, 44, 86, 18);
    color: rgba(80, 99, 124, 130);
}
"""

_DANGER_BUTTON_QSS = """
PushButton {
    color: #dc3530;
    background: rgba(255, 236, 235, 198);
    border: 1px solid rgba(220, 53, 48, 72);
    border-radius: 10px;
    padding: 6px 14px;
    min-height: 22px;
    font-weight: 600;
    outline: none;
}
PushButton[hasIcon=true] {
    padding: 6px 14px 6px 34px;
}
PushButton:hover {
    background: rgba(255, 224, 222, 242);
    border: 1px solid rgba(220, 53, 48, 122);
    color: #b8231e;
}
PushButton:pressed {
    background: rgba(255, 212, 210, 242);
    color: #a11c17;
}
PushButton:disabled {
    background: rgba(255, 242, 241, 132);
    border: 1px solid rgba(220, 53, 48, 34);
    color: rgba(220, 53, 48, 115);
}
"""

_COMBO_QSS = """
ComboBox {
    color: #101b2d;
    background: rgba(255, 255, 255, 186);
    border: 1px solid rgba(16, 44, 86, 28);
    border-top: 1px solid rgba(255, 255, 255, 235);
    border-radius: 10px;
    padding: 6px 32px 6px 12px;
    min-height: 22px;
    outline: none;
}
ComboBox:hover {
    background: rgba(255, 255, 255, 236);
    border: 1px solid rgba(10, 89, 247, 74);
}
ComboBox:pressed {
    background: rgba(240, 246, 255, 238);
    border: 1px solid rgba(10, 89, 247, 110);
}
ComboBox:disabled {
    background: rgba(255, 255, 255, 120);
    color: rgba(80, 99, 124, 130);
}
"""

_LINE_EDIT_QSS = """
LineEdit {
    color: #101b2d;
    background: rgba(255, 255, 255, 182);
    border: 1px solid rgba(16, 44, 86, 28);
    border-bottom: 1.5px solid rgba(16, 44, 86, 36);
    border-radius: 10px;
    padding: 6px 12px;
    selection-background-color: rgba(10, 89, 247, 50);
    selection-color: #082357;
}
LineEdit:hover {
    background: rgba(255, 255, 255, 222);
    border: 1px solid rgba(10, 89, 247, 68);
}
LineEdit:focus {
    background: rgba(255, 255, 255, 244);
    border: 1.5px solid #0a59f7;
}
"""

_TEXT_EDIT_QSS = """
TextEdit {
    color: #101b2d;
    background: rgba(255, 255, 255, 178);
    border: 1px solid rgba(16, 44, 86, 28);
    border-radius: 10px;
    padding: 8px 12px;
    selection-background-color: rgba(10, 89, 247, 50);
    selection-color: #082357;
}
TextEdit:hover {
    background: rgba(255, 255, 255, 206);
    border: 1px solid rgba(10, 89, 247, 64);
}
TextEdit:focus {
    background: rgba(255, 255, 255, 236);
    border: 1.5px solid #0a59f7;
}
"""


HARMONY_GLOBAL_QSS = """
/* ClearLight Core · HarmonyOS Light Frosted Glass Global Stylesheet */
QWidget {
    color: #101b2d;
}
QWidget#projectPage, QWidget#templatePage, QWidget#runPanel, QWidget#settingsPage,
QWidget#runTimeline {
    background: transparent;
}
QScrollArea {
    background: transparent;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}
QLabel, BodyLabel, SubtitleLabel, TitleLabel {
    color: #101b2d;
    background: transparent;
}
CaptionLabel {
    color: #50637c;
    background: transparent;
}
TitleLabel {
    font-weight: 700;
}
SubtitleLabel {
    font-weight: 600;
}

/* Native QPushButton (Settings / Observer / Preview dialogs) */
QPushButton {
    color: #101b2d;
    background: rgba(255, 255, 255, 190);
    border: 1px solid rgba(16, 44, 86, 30);
    border-top: 1px solid rgba(255, 255, 255, 235);
    border-radius: 10px;
    padding: 6px 14px;
    min-height: 22px;
    font-weight: 600;
    outline: none;
}
QPushButton:hover {
    background: rgba(255, 255, 255, 244);
    border: 1px solid rgba(10, 89, 247, 74);
    color: #0a59f7;
}
QPushButton:pressed {
    background: rgba(235, 244, 255, 238);
    color: #0046d5;
}
QPushButton:disabled {
    background: rgba(255, 255, 255, 118);
    border: 1px solid rgba(16, 44, 86, 18);
    color: rgba(80, 99, 124, 130);
}
QPushButton#clearRunObserver {
    color: #dc3530;
    background: rgba(255, 236, 235, 196);
    border: 1px solid rgba(220, 53, 48, 72);
}
QPushButton#clearRunObserver:hover {
    background: rgba(255, 224, 222, 240);
    border: 1px solid rgba(220, 53, 48, 120);
    color: #b8231e;
}

/* Frosted Glass Lists */
QListWidget {
    background: rgba(255, 255, 255, 174);
    border: 1px solid rgba(255, 255, 255, 232);
    border-radius: 14px;
    padding: 6px;
    color: #101b2d;
    outline: none;
}
QListWidget::item {
    border-radius: 10px;
    padding: 7px 11px;
    margin: 2px 0;
    color: #1c2c44;
    border: 1px solid transparent;
}
QListWidget::item:hover {
    background: rgba(255, 255, 255, 226);
    border: 1px solid rgba(255, 255, 255, 245);
    color: #101b2d;
}
QListWidget::item:selected {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 rgba(255, 255, 255, 248), stop:1 rgba(226, 240, 255, 236));
    border: 1px solid rgba(10, 89, 247, 68);
    color: #0a59f7;
    font-weight: 600;
}
QListWidget::indicator {
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1.5px solid rgba(16, 44, 86, 56);
    background: rgba(255, 255, 255, 215);
}
QListWidget::indicator:hover {
    border-color: #0a59f7;
}
QListWidget::indicator:checked {
    background: #0a59f7;
    border-color: #0a59f7;
}

/* Frosted Glass Text Areas */
QPlainTextEdit, QTextBrowser {
    background: rgba(255, 255, 255, 178);
    border: 1px solid rgba(16, 44, 86, 24);
    border-top: 1px solid rgba(255, 255, 255, 230);
    border-radius: 12px;
    padding: 8px 12px;
    color: #101b2d;
    selection-background-color: rgba(10, 89, 247, 48);
    selection-color: #082357;
}
QPlainTextEdit:focus, QTextBrowser:focus {
    background: rgba(255, 255, 255, 236);
    border: 1.5px solid #0a59f7;
}

/* Native QComboBox */
QComboBox {
    color: #101b2d;
    background: rgba(255, 255, 255, 186);
    border: 1px solid rgba(16, 44, 86, 28);
    border-top: 1px solid rgba(255, 255, 255, 235);
    border-radius: 10px;
    padding: 5px 28px 5px 12px;
    min-height: 22px;
}
QComboBox:hover {
    background: rgba(255, 255, 255, 234);
    border: 1px solid rgba(10, 89, 247, 74);
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background: rgba(255, 255, 255, 246);
    border: 1px solid rgba(16, 44, 86, 28);
    border-radius: 12px;
    padding: 4px;
    color: #101b2d;
    selection-background-color: rgba(10, 89, 247, 26);
    selection-color: #0a59f7;
    outline: none;
}

/* Sleek HarmonyOS Progress Bar */
QProgressBar {
    background: rgba(16, 44, 86, 22);
    border: 1px solid rgba(255, 255, 255, 200);
    border-radius: 5px;
    min-height: 10px;
    max-height: 10px;
    text-align: center;
}
QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #2a78ff, stop:0.6 #0a59f7, stop:1 #0aa58a);
    border-radius: 4px;
}

/* CheckBox */
QCheckBox {
    color: #101b2d;
    spacing: 8px;
    background: transparent;
}
QCheckBox::indicator {
    width: 17px;
    height: 17px;
    border-radius: 6px;
    border: 1.5px solid rgba(16, 44, 86, 56);
    background: rgba(255, 255, 255, 200);
}
QCheckBox::indicator:hover {
    border-color: #0a59f7;
}
QCheckBox::indicator:checked {
    background: #0a59f7;
    border-color: #0a59f7;
}

/* Splitter */
QSplitter::handle {
    background: rgba(16, 44, 86, 22);
    border-radius: 3px;
    margin: 24px 2px;
}
QSplitter::handle:hover {
    background: rgba(10, 89, 247, 96);
}

/* Minimalist Translucent Pill Scrollbars */
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 4px 1px;
}
QScrollBar::handle:vertical {
    background: rgba(16, 44, 86, 42);
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(10, 89, 247, 115);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 1px 4px;
}
QScrollBar::handle:horizontal {
    background: rgba(16, 44, 86, 42);
    border-radius: 4px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover {
    background: rgba(10, 89, 247, 115);
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
    width: 0px;
}

/* Status Pill Chips */
QLabel[harmonyChip="true"] {
    color: #087a5d;
    background: rgba(226, 251, 244, 210);
    border: 1px solid rgba(10, 153, 117, 74);
    border-radius: 12px;
    padding: 3px 11px;
    font-size: 11.5px;
    font-weight: 600;
}
QLabel[harmonyChip="blue"] {
    color: #0a59f7;
    background: rgba(230, 240, 255, 214);
    border: 1px solid rgba(10, 89, 247, 66);
    border-radius: 12px;
    padding: 3px 11px;
    font-size: 11.5px;
    font-weight: 600;
}
QLabel[harmonyChip="neutral"] {
    color: #50637c;
    background: rgba(255, 255, 255, 178);
    border: 1px solid rgba(255, 255, 255, 232);
    border-radius: 12px;
    padding: 3px 11px;
    font-size: 11.5px;
    font-weight: 600;
}
"""


# ── Custom QPainter Visuals ──

def paint_harmony_aurora(
    painter: QPainter,
    rect: QRect,
    phase: float = 0.0,
    mouse_norm: tuple[float, float] = (0.5, 0.25),
    *,
    show_grid: bool = True,
    show_beams: bool = True,
) -> None:
    """Paint ClearLight Core's luminous pastel aurora backdrop, sunbeams, and 56px grid."""
    w = max(1, rect.width())
    h = max(1, rect.height())
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # 1. Base diagonal luminous sky-glass gradient
    base_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    base_grad.setColorAt(0.0, QColor('#f3f7fe'))
    base_grad.setColorAt(0.48, QColor('#eaf1fc'))
    base_grad.setColorAt(1.0, QColor('#eef6f7'))
    painter.fillRect(rect, base_grad)

    # 2. Four flowing pastel aurora orbs (refracts richly through frosted glass)
    min_dim = min(w, h)
    mx, my = mouse_norm
    for ox, oy, r_scale, sx, sy, px, py, rgb, alpha in _AURORA_ORBS:
        cx = rect.x() + w * (ox + math.sin(phase * sx + px) * 0.045 + (mx - 0.5) * 0.03)
        cy = rect.y() + h * (oy + math.cos(phase * sy + py) * 0.045 + (my - 0.5) * 0.03)
        rad = min_dim * r_scale * 1.38
        orb_grad = QRadialGradient(QPointF(cx, cy), rad)
        r, g, b = rgb
        orb_grad.setColorAt(0.0, QColor(r, g, b, int(255 * alpha)))
        orb_grad.setColorAt(0.50, QColor(r, g, b, int(255 * alpha * 0.42)))
        orb_grad.setColorAt(1.0, QColor(r, g, b, 0))
        painter.fillRect(rect, orb_grad)

    # 3. Silky prismatic light shafts fanning softly from top-center
    if show_beams:
        max_len = math.hypot(w, h) * 0.88
        beam_ox = rect.x() + w * (0.5 + (mx - 0.5) * 0.12)
        beam_oy = rect.y() - h * 0.08
        for angle, spread, length, b_phase, speed, rgb, alpha in _LIGHT_BEAMS:
            sway = math.sin(phase * speed + b_phase) * 0.055
            pulse = 0.84 + 0.16 * math.sin(phase * (speed * 1.25) + b_phase * 1.4)
            theta_deg = math.degrees(math.pi / 2 + angle + sway + (mx - 0.5) * 0.10)
            reach = max_len * length
            r, g, b = rgb
            peak = alpha * pulse

            painter.save()
            painter.translate(beam_ox, beam_oy)
            painter.rotate(theta_deg)
            painter.scale(1.0, spread)
            beam_grad = QRadialGradient(QPointF(reach * 0.16, 0.0), reach * 0.82)
            beam_grad.setColorAt(0.0, QColor(r, g, b, int(255 * peak)))
            beam_grad.setColorAt(0.35, QColor(r, g, b, int(255 * peak * 0.48)))
            beam_grad.setColorAt(0.70, QColor(r, g, b, int(255 * peak * 0.12)))
            beam_grad.setColorAt(1.0, QColor(r, g, b, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(beam_grad))
            painter.drawRect(QRectF(-reach * 0.15, -reach * 0.85, reach * 1.15, reach * 1.7))
            painter.restore()

    # 4. Faint 56px technical grid softly faded toward bottom/outer edges
    if show_grid:
        step = 56
        grid_pen = QPen(QColor(16, 52, 108, 9), 1.0)
        painter.setPen(grid_pen)
        max_y = rect.y() + int(h * 0.88)
        for x in range(rect.x() + step, rect.right(), step):
            painter.drawLine(x, rect.y(), x, max_y)
        for y in range(rect.y() + step, max_y, step):
            painter.drawLine(rect.x(), y, rect.right(), y)

    painter.restore()


def create_harmony_emblem_pixmap(size: int = 28) -> QPixmap:
    """Create ClearLight Core's glowing HarmonyOS Blue rounded-square brand emblem."""
    dpr = 2
    px = size * dpr
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(dpr)

    painter = QPainter(pixmap)
    painter.setRenderHints(
        QPainter.RenderHint.Antialiasing
        | QPainter.RenderHint.TextAntialiasing
        | QPainter.RenderHint.SmoothPixmapTransform
    )

    rect = QRectF(1.0, 1.0, size - 2.0, size - 2.0)
    radius = size * 0.34
    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, QColor('#1f72ff'))
    grad.setColorAt(0.55, QColor('#0a59f7'))
    grad.setColorAt(1.0, QColor('#18a4e0'))
    painter.setBrush(grad)
    painter.setPen(QPen(QColor(255, 255, 255, 215), 1.0))
    painter.drawRoundedRect(rect, radius, radius)

    # Top subtle glass specular highlight
    gloss = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + rect.height() * 0.52))
    gloss.setColorAt(0.0, QColor(255, 255, 255, 115))
    gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gloss)
    painter.drawRoundedRect(rect.adjusted(1.5, 1.5, -1.5, -rect.height() * 0.48), radius * 0.72, radius * 0.72)

    # Crisp centered Chinese brand glyph matching ClearLight's "澄" emblem
    font = QFont(preferred_harmony_font_family())
    font.setPixelSize(int(size * 0.54))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor('#ffffff'))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, '数')
    painter.end()
    return pixmap


def _render_tinted_svg_pixmap(
    icon_obj: FluentIconBase,
    color_hex: str,
    size: int = 16,
) -> QPixmap | None:
    """Render a FluentIcon SVG via QSvgRenderer into a HiDPI QPixmap (no Python QIconEngine)."""
    svg_path = icon_obj.path(Theme.LIGHT)
    if not svg_path:
        return None
    f = QFile(svg_path)
    if not f.open(QFile.OpenModeFlag.ReadOnly):
        return None
    try:
        raw = bytes(f.readAll()).decode('utf-8', errors='replace')
    finally:
        f.close()
    if not raw:
        return None
    # Replace explicit black fills or inject fill color on the root <svg> element
    tinted = raw.replace('fill="black"', f'fill="{color_hex}"').replace('fill="#000000"', f'fill="{color_hex}"').replace('fill="#000"', f'fill="{color_hex}"')
    if color_hex not in tinted:
        tinted = tinted.replace('<path ', f'<path fill="{color_hex}" ', 8)
    renderer = QSvgRenderer(QByteArray(tinted.encode('utf-8')))
    if not renderer.isValid():
        return None
    dpr = 2
    pixmap = QPixmap(size * dpr, size * dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(dpr)
    painter = QPainter(pixmap)
    painter.setRenderHints(
        QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
    )
    renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
    painter.end()
    return pixmap


def _paint_tinted_fluent_icon(
    painter: QPainter,
    icon_obj,
    rect: QRectF,
    color_hex: str,
) -> None:
    """Paint a FluentIconBase with explicit tint using QSvgRenderer (avoids SvgIconEngine)."""
    if isinstance(icon_obj, FluentIconBase):
        size = max(10, int(round(max(rect.width(), rect.height()))))
        pixmap = _render_tinted_svg_pixmap(icon_obj, color_hex, size=size)
        if pixmap is not None:
            painter.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))
            return
    drawIcon(icon_obj, painter, rect)


def _attach_filter(widget: QWidget, flt: QObject) -> QObject:
    """Keep a Python reference to a Qt eventFilter on its widget to prevent GC teardown races."""
    filters = getattr(widget, '_harmony_filters', None)
    if filters is None:
        filters = []
        widget._harmony_filters = filters
    filters.append(flt)
    return flt


class HarmonyGlassCardFilter(QObject):
    """Render CardWidget with ClearLight Core's 20px frosted glass + cursor spotlight."""

    def __init__(self, card: QWidget, radius: float = 20.0):
        super().__init__(card)
        self._card_ref = weakref.ref(card)
        self._radius = radius
        self._hovered = False
        self._cursor = QPointF(0.0, 0.0)
        card.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        card.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        card.installEventFilter(self)

    def eventFilter(self, watched, event):
        etype = event.type()
        if etype not in (
            QEvent.Type.Paint,
            QEvent.Type.HoverEnter,
            QEvent.Type.HoverMove,
            QEvent.Type.HoverLeave,
        ):
            return False
        ref = getattr(self, '_card_ref', None)
        card = ref() if ref is not None else None
        if card is None or watched is not card or not qt_is_valid(card):
            return False
        if etype == QEvent.Type.HoverEnter:
            self._hovered = True
            self._cursor = event.position()
            card.update()
        elif etype == QEvent.Type.HoverMove:
            self._hovered = True
            self._cursor = event.position()
            card.update()
        elif etype == QEvent.Type.HoverLeave:
            self._hovered = False
            card.update()
        elif etype == QEvent.Type.Paint:
            self._paint_glass_card(card)
            return True
        return False

    def _paint_glass_card(self, card: QWidget) -> None:
        w = card.width()
        h = card.height()
        if w <= 2 or h <= 2:
            return

        painter = QPainter(card)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = min(self._radius, w / 2.0 - 2.0, h / 2.0 - 2.0)

        # 1. Soft cool-blue outer elevation shadow halo
        shadow_alpha = 20 if self._hovered else 13
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(18, 52, 108, shadow_alpha))
        painter.drawRoundedRect(QRectF(1.0, 3.0, w - 2.0, h - 3.5), r + 1.0, r + 1.0)
        painter.setBrush(QColor(18, 52, 108, max(5, shadow_alpha // 2)))
        painter.drawRoundedRect(QRectF(0.5, 4.0, w - 1.0, h - 4.0), r + 1.5, r + 1.5)

        body_rect = QRectF(1.5, 1.5, w - 3.0, h - 4.0)
        clip_path = QPainterPath()
        clip_path.addRoundedRect(body_rect, r, r)

        # 2. Frosted glass translucent white vertical gradient
        top_a = 228 if self._hovered else 212
        bot_a = 176 if self._hovered else 156
        bg_grad = QLinearGradient(body_rect.topLeft(), body_rect.bottomLeft())
        bg_grad.setColorAt(0.0, QColor(255, 255, 255, top_a))
        bg_grad.setColorAt(1.0, QColor(248, 252, 255, bot_a))
        painter.fillPath(clip_path, bg_grad)

        # 3. Cursor-reactive specular spotlight (matching ClearLight's optical-fx.js)
        if self._hovered:
            painter.save()
            painter.setClipPath(clip_path)
            spot = QRadialGradient(self._cursor, max(180.0, min(w, h) * 0.72))
            spot.setColorAt(0.0, QColor(255, 255, 255, 165))
            spot.setColorAt(0.42, QColor(110, 178, 255, 34))
            spot.setColorAt(0.76, QColor(30, 206, 178, 12))
            spot.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(body_rect, spot)
            painter.restore()

        # 4. Crisp white frosted glass border + subtle top inner specular rim
        border_pen = QPen(
            QColor(255, 255, 255, 248 if self._hovered else 232),
            1.25,
        )
        painter.setPen(border_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(body_rect, r, r)

        # Subtle cool-slate bottom contour for clean depth against pale backdrop
        outer_pen = QPen(
            QColor(10, 89, 247, 42) if self._hovered else QColor(16, 44, 86, 22),
            1.0,
        )
        painter.setPen(outer_pen)
        painter.drawRoundedRect(body_rect.adjusted(-0.5, -0.5, 0.5, 0.5), r + 0.4, r + 0.4)

        # 5. Cursor-directed prismatic blue/mint rim glow on hover
        if self._hovered:
            cx, cy = body_rect.center().x(), body_rect.center().y()
            angle_deg = -math.degrees(math.atan2(self._cursor.y() - cy, self._cursor.x() - cx))
            conic = QConicalGradient(body_rect.center(), angle_deg)
            conic.setColorAt(0.0, QColor(10, 89, 247, 120))
            conic.setColorAt(0.10, QColor(10, 185, 152, 95))
            conic.setColorAt(0.22, QColor(255, 255, 255, 0))
            conic.setColorAt(0.88, QColor(255, 255, 255, 0))
            conic.setColorAt(1.0, QColor(10, 89, 247, 120))
            painter.setPen(QPen(QBrush(conic), 1.5))
            painter.drawRoundedRect(body_rect, r, r)

        painter.end()


class HarmonyGradientTitleFilter(QObject):
    """Paint major page titles with ClearLight Core's navy-blue-mint gradient."""

    def __init__(self, label: QLabel):
        super().__init__(label)
        self._label_ref = weakref.ref(label)
        label.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Paint:
            return False
        ref = getattr(self, '_label_ref', None)
        label = ref() if ref is not None else None
        if label is None or watched is not label or not qt_is_valid(label):
            return False
        text = label.text()
        if not text:
            return False
        rect = label.contentsRect()
        if rect.width() <= 0 or rect.height() <= 0:
            return False

        painter = QPainter(label)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        font = QFont(label.font())
        font.setBold(True)
        painter.setFont(font)

        fm = painter.fontMetrics()
        text_width = max(80, fm.horizontalAdvance(text))
        grad = QLinearGradient(QPointF(rect.left(), rect.top()),
                               QPointF(rect.left() + text_width, rect.bottom()))
        grad.setColorAt(0.0, QColor('#0f1d35'))
        grad.setColorAt(0.55, QColor('#0a59f7'))
        grad.setColorAt(0.95, QColor('#0a9975'))

        painter.setPen(QPen(QBrush(grad), 1.0))
        painter.drawText(rect, label.alignment() | Qt.AlignmentFlag.AlignVCenter, text)
        painter.end()
        return True


class HarmonyAuroraFilter(QObject):
    """Paint the HarmonyOS pastel aurora background onto any QDialog or container."""

    def __init__(self, widget: QWidget, *, show_grid: bool = True, show_beams: bool = True):
        super().__init__(widget)
        self._widget_ref = weakref.ref(widget)
        self._show_grid = show_grid
        self._show_beams = show_beams
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Paint:
            return False
        ref = getattr(self, '_widget_ref', None)
        widget = ref() if ref is not None else None
        if widget is None or watched is not widget or not qt_is_valid(widget):
            return False
        painter = QPainter(widget)
        paint_harmony_aurora(
            painter,
            widget.rect(),
            phase=0.65,
            mouse_norm=(0.5, 0.22),
            show_grid=getattr(self, '_show_grid', True),
            show_beams=getattr(self, '_show_beams', False),
        )
        painter.end()
        return False


class HarmonyNavPanelFilter(QObject):
    """Paint ClearLight Core's floating 22px frosted glass left sidebar panel."""

    def __init__(self, panel: QWidget):
        super().__init__(panel)
        self._panel_ref = weakref.ref(panel)
        panel.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        panel.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Paint:
            return False
        ref = getattr(self, '_panel_ref', None)
        panel = ref() if ref is not None else None
        if panel is None or watched is not panel or not qt_is_valid(panel):
            return False
        w = panel.width()
        h = panel.height()
        if w <= 12 or h <= 20:
            return False

        painter = QPainter(panel)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        top_offset = 58  # clean 10px gap below the full-width 48px frosted titlebar
        box = QRectF(1.5, top_offset, max(24.0, w - 3.0), max(40.0, h - top_offset - 12))
        radius = 16.0

        # Soft blue-tinted elevation halo
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(18, 52, 108, 16))
        painter.drawRoundedRect(box.adjusted(0.0, 3.0, 0.0, 3.0), radius + 1.0, radius + 1.0)

        # Frosted white vertical glass gradient
        grad = QLinearGradient(box.topLeft(), box.bottomLeft())
        grad.setColorAt(0.0, QColor(255, 255, 255, 206))
        grad.setColorAt(1.0, QColor(246, 251, 255, 148))
        painter.setBrush(grad)
        painter.setPen(QPen(QColor(255, 255, 255, 238), 1.25))
        painter.drawRoundedRect(box, radius, radius)

        # Outer hairline definition
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(16, 44, 86, 22), 1.0))
        painter.drawRoundedRect(box.adjusted(-0.5, -0.5, 0.5, 0.5), radius + 0.5, radius + 0.5)

        # Bottom live-storage indicator matching ClearLight Core's sidebar footer
        if w >= 140 and box.height() >= 220:
            foot_y = box.bottom() - 22.0
            dot_x = box.left() + 20.0
            # Soft mint glow halo + crisp dot
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(10, 153, 117, 64))
            painter.drawEllipse(QPointF(dot_x, foot_y), 6.0, 6.0)
            painter.setBrush(QColor(HARMONY_GREEN))
            painter.drawEllipse(QPointF(dot_x, foot_y), 3.3, 3.3)

            foot_font = QFont(preferred_harmony_font_family())
            foot_font.setPixelSize(11)
            foot_font.setWeight(QFont.Weight.Medium)
            painter.setFont(foot_font)
            painter.setPen(QColor(HARMONY_MUTED))
            painter.drawText(
                QRectF(dot_x + 10.0, foot_y - 10.0, box.width() - 36.0, 20.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                '断点记忆与并行已就绪',
            )
        painter.end()
        return True


class HarmonyNavItemFilter(QObject):
    """Paint navigation items as ClearLight Core's glowing frosted pill tabs."""

    def __init__(self, item: QWidget):
        super().__init__(item)
        self._item_ref = weakref.ref(item)
        item.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Paint:
            return False
        ref = getattr(self, '_item_ref', None)
        item = ref() if ref is not None else None
        if item is None or watched is not item or not qt_is_valid(item):
            return False
        self._paint_pill_item(item)
        return True

    def _paint_pill_item(self, item: QWidget) -> None:
        w, h = item.width(), item.height()
        if w <= 4 or h <= 4:
            return

        painter = QPainter(item)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )

        if getattr(item, 'isPressed', False):
            painter.setOpacity(0.84)
        if not item.isEnabled():
            painter.setOpacity(0.45)

        parent_tree = item.parentWidget()
        is_selected = bool(
            getattr(item, 'isSelected', False)
            or getattr(parent_tree, 'isSelected', False)
        )
        is_enter = bool(getattr(item, 'isEnter', False))
        is_compacted = bool(getattr(item, 'isCompacted', False))

        if is_compacted:
            # Symmetrical centered squircle in collapsed sidebar (never a clipped oval or tight box)
            side = min(32.0, max(24.0, min(w - 8.0, h - 4.0)))
            pill = QRectF((w - side) / 2.0, (h - side) / 2.0, side, side)
            radius = 10.0
        else:
            inset_x = 10.0
            pill = QRectF(inset_x, 3.0, max(20.0, w - inset_x * 2), max(16.0, h - 6.0))
            radius = 11.0

        if is_selected:
            # Soft HarmonyOS Blue elevation halo under active white glass pill
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(10, 89, 247, 36))
            painter.drawRoundedRect(pill.adjusted(0.0, 2.0, 0.0, 2.5), radius, radius)

            grad = QLinearGradient(pill.topLeft(), pill.bottomRight())
            grad.setColorAt(0.0, QColor(255, 255, 255, 250))
            grad.setColorAt(1.0, QColor(226, 240, 255, 236))
            painter.setBrush(grad)
            painter.setPen(QPen(QColor(10, 89, 247, 62), 1.15))
            painter.drawRoundedRect(pill, radius, radius)

            # Inner crisp white specular rim
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(255, 255, 255, 248), 1.0))
            painter.drawRoundedRect(
                pill.adjusted(1.0, 1.0, -1.0, -1.0),
                max(2.0, radius - 1.0),
                max(2.0, radius - 1.0),
            )
        elif is_enter and item.isEnabled():
            painter.setBrush(QColor(255, 255, 255, 192))
            painter.setPen(QPen(QColor(255, 255, 255, 240), 1.0))
            painter.drawRoundedRect(pill, radius, radius)

        # Draw crisp icon (HarmonyOS Blue when selected, slate otherwise — OS-theme independent)
        icon_obj = getattr(item, '_icon', None)
        icon_size = 16.0
        icon_y = (h - icon_size) / 2.0
        icon_x = (w - icon_size) / 2.0 if is_compacted else pill.left() + 14.0
        if icon_obj is not None:
            icon_rect = QRectF(icon_x, icon_y, icon_size, icon_size)
            tint = HARMONY_PRIMARY if is_selected else '#42566f'
            _paint_tinted_fluent_icon(painter, icon_obj, icon_rect, tint)

        if not is_compacted:
            font = QFont(item.font())
            font.setPixelSize(13)
            font.setWeight(QFont.Weight.DemiBold if is_selected else QFont.Weight.Medium)
            painter.setFont(font)
            painter.setPen(QColor(
                HARMONY_PRIMARY if is_selected else ('#101b2d' if is_enter else '#42566f')
            ))
            text_left = icon_x + icon_size + 11.0
            text_rect = QRectF(text_left, 0.0, max(10.0, pill.right() - text_left - 10.0), float(h))
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                item.text(),
            )

        painter.end()


class HarmonyNavToolButtonFilter(QObject):
    """Paint NavigationPanel menu/return tool buttons crisp slate on light frosted glass."""

    def __init__(self, button: QWidget):
        super().__init__(button)
        self._button_ref = weakref.ref(button)
        button.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Paint:
            return False
        ref = getattr(self, '_button_ref', None)
        btn = ref() if ref is not None else None
        if btn is None or watched is not btn or not qt_is_valid(btn):
            return False
        painter = QPainter(btn)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        if not btn.isEnabled():
            painter.setOpacity(0.32)
        elif getattr(btn, 'isPressed', False):
            painter.setOpacity(0.75)

        if getattr(btn, 'isEnter', False) and btn.isEnabled():
            side = min(32.0, max(24.0, min(btn.width() - 8.0, btn.height() - 4.0)))
            rect = QRectF((btn.width() - side) / 2.0, (btn.height() - side) / 2.0, side, side)
            painter.setBrush(QColor(255, 255, 255, 205))
            painter.setPen(QPen(QColor(255, 255, 255, 240), 1.0))
            painter.drawRoundedRect(rect, 10.0, 10.0)

        icon_obj = getattr(btn, '_icon', None)
        if icon_obj is not None:
            icon_rect = QRectF((btn.width() - 15.0) / 2.0, (btn.height() - 15.0) / 2.0, 15.0, 15.0)
            _paint_tinted_fluent_icon(painter, icon_obj, icon_rect, '#364a63')
        painter.end()
        return True


class HarmonyComboArrowFilter(QObject):
    """Ensure ComboBox dropdown arrow stays crisp slate on light frosted glass in OS dark mode."""

    def __init__(self, combo: ComboBox):
        super().__init__(combo)
        self._combo_ref = weakref.ref(combo)
        combo.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Paint:
            return False
        ref = getattr(self, '_combo_ref', None)
        combo = ref() if ref is not None else None
        if combo is None or watched is not combo or not qt_is_valid(combo):
            return False
        QPushButton.paintEvent(combo, event)
        painter = QPainter(combo)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)
        if not combo.isEnabled():
            painter.setOpacity(0.4)
        elif getattr(combo, 'isPressed', False):
            painter.setOpacity(0.72)
        arrow_y = combo.height() / 2.0 - 5.0
        ani = getattr(combo, 'arrowAni', None)
        if ani is not None:
            arrow_y += getattr(ani, 'y', 0.0)
        rect = QRectF(combo.width() - 22.0, arrow_y, 10.0, 10.0)
        _paint_tinted_fluent_icon(painter, FluentIcon.ARROW_DOWN, rect, '#42566f')
        painter.end()
        return True


class HarmonyTitleBarFilter(QObject):
    """Paint ClearLight Core's frosted glass sticky topbar over FluentTitleBar."""

    def __init__(self, title_bar: QWidget):
        super().__init__(title_bar)
        self._title_bar_ref = weakref.ref(title_bar)
        title_bar.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Paint:
            return False
        ref = getattr(self, '_title_bar_ref', None)
        title_bar = ref() if ref is not None else None
        if title_bar is None or watched is not title_bar or not qt_is_valid(title_bar):
            return False
        w, h = title_bar.width(), title_bar.height()
        if w <= 0 or h <= 0:
            return False
        painter = QPainter(title_bar)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        grad = QLinearGradient(0.0, 0.0, 0.0, float(h))
        grad.setColorAt(0.0, QColor(255, 255, 255, 186))
        grad.setColorAt(1.0, QColor(246, 251, 255, 148))
        painter.fillRect(0, 0, w, h, grad)

        # Crisp white specular underline + subtle slate hairline divider
        painter.setPen(QPen(QColor(255, 255, 255, 232), 1.0))
        painter.drawLine(0, h - 2, w, h - 2)
        painter.setPen(QPen(QColor(16, 44, 86, 22), 1.0))
        painter.drawLine(0, h - 1, w, h - 1)
        painter.end()
        return False


class HarmonyClickSparkOverlay(QWidget):
    """Subtle prismatic blue/mint ClickSpark burst overlay (ClearLight optical-fx.js)."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._sparks: list[tuple[float, float, float, float, QColor]] = []
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def spawn(self, pos: QPoint) -> None:
        if is_offscreen_platform():
            return
        now = time.perf_counter()
        count = 8
        for idx in range(count):
            angle = (math.tau * idx) / count + 0.22
            color = QColor(HARMONY_PRIMARY if idx % 2 == 0 else '#0aa58a')
            self._sparks.append((float(pos.x()), float(pos.y()), angle, now, color))
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def _tick(self) -> None:
        now = time.perf_counter()
        self._sparks = [s for s in self._sparks if now - s[3] < 0.36]
        if not self._sparks:
            self._timer.stop()
            self.hide()
            return
        self.update()

    def paintEvent(self, event):
        if not self._sparks:
            return
        now = time.perf_counter()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for sx, sy, angle, start, base_color in self._sparks:
            t = (now - start) / 0.36
            if t < 0.0 or t >= 1.0:
                continue
            ease = 1.0 - (1.0 - t) ** 3
            dist = ease * 22.0
            seg_len = 9.0 * (1.0 - ease)
            x1 = sx + math.cos(angle) * dist
            y1 = sy + math.sin(angle) * dist
            x2 = sx + math.cos(angle) * (dist + seg_len)
            y2 = sy + math.sin(angle) * (dist + seg_len)
            color = QColor(base_color)
            color.setAlpha(int((1.0 - t) * 210))
            pen = QPen(color, 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        painter.end()


class HarmonyWindowBackdropController(QObject):
    """Drive live aurora parallax + ClickSpark bursts for MainWindow (disabled offscreen)."""

    def __init__(self, window: QWidget):
        super().__init__(window)
        self._window_ref = weakref.ref(window)
        self._stopped = False
        self.phase = 0.65
        self.mouse_norm = (0.5, 0.25)
        self._target_mouse = (0.5, 0.25)
        self._start_time = time.perf_counter()
        self._spark_overlay = None
        self._timer = None
        if not is_offscreen_platform():
            self._spark_overlay = HarmonyClickSparkOverlay(window)
            self._timer = QTimer(self)
            self._timer.setInterval(36)
            self._timer.timeout.connect(self._tick)
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
            window.installEventFilter(self)
            window.destroyed.connect(self.stop)

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self._timer is not None and qt_is_valid(self._timer) and self._timer.isActive():
            self._timer.stop()
        app = QApplication.instance()
        if app is not None and qt_is_valid(self):
            app.removeEventFilter(self)

    def _tick(self) -> None:
        window = self._window_ref()
        if self._stopped or window is None or not qt_is_valid(window):
            self.stop()
            return
        if not window.isVisible() or window.isMinimized():
            return
        self.phase = 0.65 + (time.perf_counter() - self._start_time) * 0.65
        mx, my = self.mouse_norm
        tx, ty = self._target_mouse
        self.mouse_norm = (mx + (tx - mx) * 0.06, my + (ty - my) * 0.06)
        window.update()

    def eventFilter(self, watched, event):
        if getattr(self, '_stopped', True):
            return False
        etype = event.type()
        if etype not in (
            QEvent.Type.Show,
            QEvent.Type.Hide,
            QEvent.Type.Close,
            QEvent.Type.Resize,
            QEvent.Type.MouseMove,
            QEvent.Type.MouseButtonPress,
        ):
            return False
        ref = getattr(self, '_window_ref', None)
        window = ref() if ref is not None else None
        if window is None or not qt_is_valid(window):
            return False
        if watched is window:
            if etype == QEvent.Type.Show and self._timer is not None:
                if not self._timer.isActive():
                    self._timer.start()
            elif etype in (QEvent.Type.Hide, QEvent.Type.Close):
                if self._timer is not None and self._timer.isActive():
                    self._timer.stop()
                if etype == QEvent.Type.Close:
                    self.stop()
            elif etype == QEvent.Type.Resize and self._spark_overlay is not None:
                self._spark_overlay.setGeometry(window.rect())
            return False

        if not window.isVisible() or not isinstance(watched, QWidget):
            return False
        if watched.window() is not window:
            return False

        if etype == QEvent.Type.MouseMove:
            pos = watched.mapTo(window, event.position().toPoint())
            w = max(1, window.width())
            h = max(1, window.height())
            self._target_mouse = (
                max(0.0, min(1.0, pos.x() / w)),
                max(0.0, min(1.0, pos.y() / h)),
            )
        elif (
            etype == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
            and self._spark_overlay is not None
        ):
            pos = watched.mapTo(window, event.position().toPoint())
            self._spark_overlay.spawn(pos)
        return False


# ── High-Level Application Helpers ──

def _make_transparent_scroll_area(scroll: QScrollArea) -> None:
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    vp = scroll.viewport()
    if vp is not None:
        vp.setAutoFillBackground(False)
        vp.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        vp.setStyleSheet('background: transparent;')
    inner = scroll.widget()
    if inner is not None:
        inner.setAutoFillBackground(False)
        inner.setStyleSheet('background: transparent;')


def style_glass_card(card: CardWidget, *, radius: float = 16.0) -> None:
    """Attach ClearLight Core's HarmonyOS frosted glass renderer to a CardWidget."""
    if card.property('_harmonyGlassInstalled'):
        return
    card.setProperty('_harmonyGlassInstalled', True)
    card.setBorderRadius(int(radius))
    _attach_filter(card, HarmonyGlassCardFilter(card, radius=radius))
    lay = card.layout()
    if lay is not None:
        margins = lay.contentsMargins()
        if margins.left() < 12 and margins.top() < 12:
            lay.setContentsMargins(12, 12, 12, 12)
        if lay.spacing() < 8:
            lay.setSpacing(8)


def style_gradient_title(label: QLabel) -> None:
    """Apply HarmonyOS blue-to-mint gradient text rendering to a major page TitleLabel."""
    if label.property('_harmonyGradientTitleInstalled'):
        return
    label.setProperty('_harmonyGradientTitleInstalled', True)
    _attach_filter(label, HarmonyGradientTitleFilter(label))


def _normalize_button_icon(button: PushButton, *, is_primary: bool, is_danger: bool) -> None:
    """Lock FluentIcon tint to light-glass contrast via pure-C++ QPixmap QIcon (no SvgIconEngine)."""
    raw_icon = getattr(button, '_icon', None)
    if not isinstance(raw_icon, FluentIconBase):
        return
    color_hex = '#ffffff' if is_primary else (HARMONY_RED if is_danger else '#243852')
    pixmap = _render_tinted_svg_pixmap(raw_icon, color_hex, size=16)
    if pixmap is not None:
        button.setIcon(QIcon(pixmap))


def apply_harmony_glass_tree(root: QWidget) -> None:
    """Recursively apply HarmonyOS Light Frosted Glass styling to a widget subtree."""
    widgets: Iterable[QWidget] = (root, *root.findChildren(QWidget))
    for widget in widgets:
        if isinstance(widget, CardWidget):
            style_glass_card(widget)
        elif isinstance(widget, FluentLabelBase):
            if not widget.property('_harmonyTextColorApplied'):
                widget.setProperty('_harmonyTextColorApplied', True)
                color = QColor(HARMONY_MUTED if isinstance(widget, CaptionLabel) else HARMONY_TEXT)
                widget.setTextColor(color, color)
                # Refine card headings to 16px bold (ClearLight Core hierarchy: 26px page -> 16px card)
                if (
                    isinstance(widget, TitleLabel)
                    and isinstance(widget.parentWidget(), CardWidget)
                    and widget.objectName() != 'runPageTitle'
                ):
                    font = QFont(widget.font())
                    font.setPixelSize(16)
                    font.setWeight(QFont.Weight.Bold)
                    widget.setFont(font)
        elif isinstance(widget, PrimaryPushButton):
            if not widget.property('_harmonyStyled'):
                widget.setProperty('_harmonyStyled', True)
                setCustomStyleSheet(widget, _PRIMARY_BUTTON_QSS, _PRIMARY_BUTTON_QSS)
                _normalize_button_icon(widget, is_primary=True, is_danger=False)
        elif isinstance(widget, PushButton):
            if not widget.property('_harmonyStyled'):
                widget.setProperty('_harmonyStyled', True)
                is_danger = widget.objectName() in _DANGER_BUTTON_NAMES
                qss = _DANGER_BUTTON_QSS if is_danger else _SECONDARY_BUTTON_QSS
                setCustomStyleSheet(widget, qss, qss)
                _normalize_button_icon(widget, is_primary=False, is_danger=is_danger)
        elif isinstance(widget, ComboBox):
            if not widget.property('_harmonyStyled'):
                widget.setProperty('_harmonyStyled', True)
                setCustomStyleSheet(widget, _COMBO_QSS, _COMBO_QSS)
                _attach_filter(widget, HarmonyComboArrowFilter(widget))
        elif isinstance(widget, LineEdit):
            if not widget.property('_harmonyStyled'):
                widget.setProperty('_harmonyStyled', True)
                setCustomStyleSheet(widget, _LINE_EDIT_QSS, _LINE_EDIT_QSS)
        elif isinstance(widget, TextEdit):
            if not widget.property('_harmonyStyled'):
                widget.setProperty('_harmonyStyled', True)
                setCustomStyleSheet(widget, _TEXT_EDIT_QSS, _TEXT_EDIT_QSS)
        elif isinstance(widget, QScrollArea):
            _make_transparent_scroll_area(widget)
        elif isinstance(widget, ProgressBar):
            if not widget.property('_harmonyStyled'):
                widget.setProperty('_harmonyStyled', True)
                widget.setCustomBarColor(QColor(HARMONY_PRIMARY), QColor(HARMONY_PRIMARY))


def apply_harmony_dialog(dialog: QDialog) -> None:
    """Apply ClearLight Core's HarmonyOS frosted glass aurora theme to a QDialog."""
    if not dialog.property('_harmonyDialogInstalled'):
        dialog.setProperty('_harmonyDialogInstalled', True)
        dialog.setPalette(build_harmony_palette())
        _attach_filter(dialog, HarmonyAuroraFilter(dialog, show_grid=True, show_beams=False))
    app = QApplication.instance()
    if app is not None and not app.property('_harmonyGlobalQssApplied'):
        app.setStyleSheet(HARMONY_GLOBAL_QSS)
        app.setProperty('_harmonyGlobalQssApplied', True)
    apply_harmony_glass_tree(dialog)


def install_harmony_window_chrome(window) -> None:
    """Apply ClearLight Core's frosted topbar, floating pill sidebar, and glass theme to MainWindow."""
    app = QApplication.instance()
    if app is not None and not app.property('_harmonyGlobalQssApplied'):
        app.setPalette(build_harmony_palette())
        app.setStyleSheet(HARMONY_GLOBAL_QSS)
        app.setProperty('_harmonyGlobalQssApplied', True)

    window.setPalette(build_harmony_palette())

    # 1. Transparent stacked widget so the luminous HarmonyOS aurora shines behind every page
    window.stackedWidget.setProperty('isTransparent', True)
    window.stackedWidget.setStyleSheet(
        'StackedWidget { background: transparent; border: none; }'
    )

    # 2. Frosted glass top title bar with glowing HarmonyOS Blue brand emblem
    title_bar = window.titleBar
    if title_bar is not None and not title_bar.property('_harmonyTitleBarInstalled'):
        title_bar.setProperty('_harmonyTitleBarInstalled', True)
        _attach_filter(title_bar, HarmonyTitleBarFilter(title_bar))
        if hasattr(title_bar, 'iconLabel'):
            title_bar.iconLabel.setFixedSize(28, 28)
            title_bar.iconLabel.setPixmap(create_harmony_emblem_pixmap(28))
        if hasattr(title_bar, 'titleLabel'):
            font = QFont(preferred_harmony_font_family())
            font.setPixelSize(15)
            font.setBold(True)
            title_bar.titleLabel.setFont(font)
            title_bar.titleLabel.setStyleSheet(
                'QLabel#titleLabel { color: #0f1d35; font-weight: 700; padding: 0 8px; background: transparent; }'
            )
            style_gradient_title(title_bar.titleLabel)
        # Dynamic top-right parallel task status badge (non-focusable, clean & relevant)
        if hasattr(title_bar, 'hBoxLayout') and hasattr(title_bar, 'vBoxLayout'):
            # Align the 28px brand emblem at x=16..44 (center x=30, aligned with collapsed rail)
            title_bar.hBoxLayout.setContentsMargins(16, 0, 0, 0)
            title_bar.hBoxLayout.setSpacing(6)
            badge = QLabel('● 就绪 · 支持多论文并行', title_bar)
            badge.setObjectName('harmonyWorkspaceChip')
            badge.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            badge.setFixedHeight(26)
            badge.setStyleSheet(
                'QLabel#harmonyWorkspaceChip {'
                '  color: #087a5d;'
                '  background: rgba(226, 251, 244, 222);'
                '  border: 1px solid rgba(10, 153, 117, 78);'
                '  border-radius: 10px;'
                '  padding: 0 11px;'
                '  font-size: 11.5px;'
                '  font-weight: 600;'
                '}'
            )
            window._harmony_status_chip = badge
            idx = title_bar.hBoxLayout.indexOf(title_bar.vBoxLayout)
            if idx >= 0:
                title_bar.hBoxLayout.insertWidget(
                    idx, badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                title_bar.hBoxLayout.insertSpacing(idx + 1, 10)
        # Ensure window control buttons stay crisp dark on our light frosted bar (even in OS dark mode)
        _title_bar_controls_qss = (
            'MinimizeButton, MaximizeButton {'
            '  qproperty-normalColor: #243852;'
            '  qproperty-normalBackgroundColor: transparent;'
            '  qproperty-hoverColor: #0a59f7;'
            '  qproperty-hoverBackgroundColor: rgba(10, 89, 247, 24);'
            '  qproperty-pressedColor: #0046d5;'
            '  qproperty-pressedBackgroundColor: rgba(10, 89, 247, 42);'
            '}'
            'CloseButton {'
            '  qproperty-normalColor: #243852;'
            '  qproperty-normalBackgroundColor: transparent;'
            '  qproperty-hoverColor: white;'
            '  qproperty-hoverBackgroundColor: rgb(232, 17, 35);'
            '  qproperty-pressedColor: white;'
            '  qproperty-pressedBackgroundColor: rgb(197, 15, 31);'
            '}'
        )
        setCustomStyleSheet(title_bar, _title_bar_controls_qss, _title_bar_controls_qss)
        for btn_attr in ('minBtn', 'maxBtn', 'closeBtn'):
            btn = getattr(title_bar, btn_attr, None)
            if btn is not None and hasattr(btn, 'setNormalColor'):
                btn.setNormalColor(QColor('#243852'))
                btn.update()

        # Ensure full-width edge-to-edge title bar (override FluentWindow's 46px left cutout)
        title_bar.move(0, 0)
        title_bar.resize(max(window.width(), 1), title_bar.height())
        title_bar.raise_()

    # 3. Floating 16px frosted glass left sidebar + glowing pill nav items
    nav = getattr(window, 'navigationInterface', None)
    if nav is not None and hasattr(nav, 'panel'):
        panel = nav.panel
        if not panel.property('_harmonyNavInstalled'):
            panel.setProperty('_harmonyNavInstalled', True)
            if hasattr(window, 'hBoxLayout'):
                window.hBoxLayout.setContentsMargins(6, 0, 0, 0)
            # Hide the permanently-disabled back arrow in the top-left corner
            if hasattr(nav, 'setReturnButtonVisible'):
                nav.setReturnButtonVisible(False)
            elif hasattr(panel, 'setReturnButtonVisible'):
                panel.setReturnButtonVisible(False)
            # Start menuButton and nav items cleanly inside the floating glass rail below titleBar
            if hasattr(panel, 'vBoxLayout'):
                panel.vBoxLayout.setContentsMargins(0, 66, 0, 16)
            panel.setStyleSheet('NavigationPanel { background: transparent; border: none; }')
            nav.setStyleSheet('NavigationInterface { background: transparent; border: none; }')
            _attach_filter(panel, HarmonyNavPanelFilter(panel))
            # Hide Fluent's flat left-edge indicator bar in favor of HarmonyOS glowing capsule pill
            if hasattr(panel, 'setIndicatorAnimationEnabled'):
                panel.setIndicatorAnimationEnabled(False)
            indicator = getattr(panel, 'indicator', None)
            if indicator is not None:
                indicator.hide()
                indicator.setFixedSize(0, 0)
            # Style menu and return buttons crisp slate
            for tool_attr in ('menuButton', 'returnButton'):
                tool_btn = getattr(panel, tool_attr, None)
                if tool_btn is not None:
                    _attach_filter(tool_btn, HarmonyNavToolButtonFilter(tool_btn))
            # Keep expanded sidebar comfortably wide like ClearLight Core's 212px frosted rail
            if hasattr(nav, 'setExpandWidth'):
                nav.setExpandWidth(212)
            # Default to expanded navigation on standard desktop widths so labels are immediately clear
            if hasattr(nav, 'setMinimumExpandWidth'):
                nav.setMinimumExpandWidth(1040)
            # Style the 4 persistent navigation items (their inner NavigationTreeItem) as HarmonyOS pills
            for nav_item in panel.items.values():
                widget = getattr(nav_item, 'widget', None)
                target_item = getattr(widget, 'itemWidget', widget)
                if target_item is not None and not target_item.property('_harmonyNavItemInstalled'):
                    target_item.setProperty('_harmonyNavItemInstalled', True)
                    target_item.setFixedHeight(42)
                    _attach_filter(target_item, HarmonyNavItemFilter(target_item))
            if hasattr(nav, 'expand') and window.width() >= 1040:
                nav.expand(useAni=False)
            if title_bar is not None:
                title_bar.raise_()

    # 4. Apply glass styling across all child pages and cards
    apply_harmony_glass_tree(window)
