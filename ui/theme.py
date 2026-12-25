"""Semantic colors shared by Qt widgets, item delegates and the music timeline."""

from __future__ import annotations

from dataclasses import dataclass
from string import Template

from ui.qt import QT5
from ui.qt import Qt
from ui.qt import QColor, QGuiApplication, QPalette


@dataclass(frozen=True)
class Colors:
    canvas: str
    panel: str
    text: str
    secondary: str
    fill: str
    hover: str
    selected: str
    accent: str
    on_accent: str
    border: str
    line: str
    danger: str
    success: str
    warning: str

    def state(self, state: str) -> str:
        if state in ('playing', 'finished'):
            return self.success
        if state in ('paused', 'waiting_game', 'countdown'):
            return self.warning
        return self.secondary


LIGHT = Colors(
    canvas='#F1F3F7', panel='#FFFFFF', text='#181B22', secondary='#505968',
    fill='#EBEEF3', hover='#E1E6EE', selected='#DFECFF',
    accent='#0556C0', on_accent='#FFFFFF', border='#788292', line='#DCE0E7',
    danger='#B1203D', success='#08663D', warning='#884500',
)
DARK = Colors(
    canvas='#111215', panel='#1D1F24', text='#F5F6FA', secondary='#C2C8D3',
    fill='#2C3038', hover='#393F49', selected='#233D5E',
    accent='#87BBFF', on_accent='#0A2040', border='#8993A3', line='#3A3F49',
    danger='#FF92A6', success='#71DEAC', warning='#FFC077',
)


def resolve_theme(mode: str) -> Colors:
    if mode == 'system':
        if QT5:
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
                    dark = not winreg.QueryValueEx(key, 'AppsUseLightTheme')[0]
            except OSError:
                dark = False
        else:
            dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        return DARK if dark else LIGHT
    return DARK if mode == 'dark' else LIGHT


def palette(colors: Colors) -> QPalette:
    result = QPalette()
    for role, value in (
        (QPalette.Window, colors.panel), (QPalette.Base, colors.panel),
        (QPalette.WindowText, colors.text), (QPalette.Text, colors.text),
        (QPalette.PlaceholderText, colors.secondary), (QPalette.Button, colors.fill),
        (QPalette.ButtonText, colors.text), (QPalette.Highlight, colors.selected),
        (QPalette.HighlightedText, colors.text), (QPalette.Link, colors.accent),
        (QPalette.ToolTipBase, colors.panel), (QPalette.ToolTipText, colors.text),
    ):
        result.setColor(role, QColor(value))
    return result


def stylesheet(colors: Colors) -> str:
    css = _STYLE.substitute(vars(colors))
    if QT5:
        css = css.replace(f'QLineEdit {{ placeholder-text-color: {colors.secondary}; }}', '')
    return css


_STYLE = Template("""
    QWidget { color: $text; font-size: 16px; }
    QMainWindow, QWidget#workspace, QDialog#updateCenter, QStatusBar { background: $canvas; }
    QDialog, QMessageBox, QFrame#panel { background: $panel; }
    QFrame#panel { border-radius: 16px; }
    QWidget#miniWindow { background: $panel; border: 1px solid $border; }
    QLabel, QCheckBox { background: transparent; }
    QLabel#title, QLabel#trackTitle { font-size: 24px; font-weight: 700; }
    QLabel#section { font-size: 20px; font-weight: 600; }
    QLabel#miniTitle { font-size: 18px; font-weight: 600; }
    QLabel#info, QLabel#progress, QLabel#miniProgress, QLabel#miniOpacityLabel,
    QLabel#miniOpacityValue, QLabel#hint, QLabel#librarySummary, QLabel#subtitle,
    QStatusBar QLabel, QToolTip { font-size: 14px; color: $secondary; }
    QLabel#subtitle, QLabel#librarySummary, QStatusBar QLabel { font-size: 13px; }
    QLabel#metric { color: $accent; font-weight: 600; }
    QLabel#state, QLabel#miniStatus { font-size: 14px; font-weight: 600; }
    QLabel#format { color: $accent; background: $selected; border-radius: 6px;
                    padding: 3px 7px; font-size: 13px; font-weight: 600; }
    QProgressBar#miniTimeline { background: $line; border: 0; border-radius: 2px; }
    QProgressBar#miniTimeline::chunk { background: $accent; border-radius: 2px; }
    QStatusBar::item { border: 0; }
    QStatusBar QLabel { padding: 2px 12px; }
    QPushButton, QComboBox, QSpinBox, QLineEdit {
        border-radius: 9px; background: $fill; border: 2px solid transparent;
        padding: 4px 10px; min-height: 24px;
        selection-color: $on_accent; selection-background-color: $accent;
    }
    QLineEdit, QSpinBox { background: $panel; border: 1px solid $border; padding: 5px 10px; }
    QLineEdit { placeholder-text-color: $secondary; }
    QSpinBox { padding-right: 22px; }
    QLineEdit:focus, QSpinBox:focus { border: 2px solid $accent; padding: 4px 9px; }
    QSpinBox:focus { padding-right: 21px; }
    QComboBox { padding-right: 6px; }
    QComboBox::drop-down { width: 20px; border: 0; }
    QComboBox::down-arrow { image: none; width: 0; height: 0; }
    QPushButton[transport="true"] { min-height: 30px; }
    QPushButton { font-weight: 500; }
    QPushButton:hover:enabled, QComboBox:hover:enabled { background: $hover; }
    QPushButton:pressed:enabled, QPushButton:checked { background: $selected; color: $accent; }
    QPushButton#primary:enabled, QPushButton#miniAction:enabled, QPushButton#midiExport:enabled,
    QPushButton#midiUseSelected:enabled {
        background: $accent; color: $on_accent; font-weight: 600;
    }
    QPushButton#primary:hover:enabled, QPushButton#miniAction:hover:enabled,
    QPushButton#midiExport:hover:enabled, QPushButton#midiUseSelected:hover:enabled {
        border-color: $on_accent;
    }
    QPushButton#stopButton:enabled, QPushButton#miniStop:enabled, QPushButton#deleteButton:enabled {
        color: $danger;
    }
    QPushButton#importButton:enabled, QPushButton#resetSong:enabled { color: $accent; }
    QPushButton#deleteButton, QPushButton#resetSong { background: transparent; padding: 3px 6px; }
    QPushButton#deleteButton:hover, QPushButton#resetSong:hover { background: $fill; }
    QPushButton:disabled, QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
    QCheckBox:disabled, QTabBar::tab:disabled { color: $secondary; }
    QPushButton:focus, QComboBox:focus { border-color: $accent; }
    QPushButton#primary:focus, QPushButton#midiExport:focus,
    QPushButton#midiUseSelected:focus { border-color: $text; }
    QWidget#miniWindow QPushButton { padding: 3px 6px; }
    QCheckBox { min-height: 28px; spacing: 8px; }
    QCheckBox::indicator { width: 18px; height: 18px; background: transparent; border: none; }
    QSlider:horizontal { min-height: 28px; }
    QSlider::groove:horizontal { height: 6px; border-radius: 3px; background: $line; }
    QSlider::sub-page:horizontal { background: $accent; border-radius: 3px; }
    QSlider::handle:horizontal {
        margin: -7px 0; width: 18px; border-radius: 10px;
        background: $panel; border: 1px solid $border;
    }
    QSlider::handle:horizontal:focus, QSlider::handle:horizontal:hover { border: 2px solid $accent; }
    QSlider::sub-page:horizontal:disabled { background: $border; }
    QTabWidget::pane { border: none; }
    QTabBar { background: $fill; border-radius: 9px; }
    QTabBar::tab {
        color: $secondary; background: transparent; min-height: 26px;
        padding: 3px 8px; margin: 3px; border-radius: 7px;
    }
    QTabBar::tab:hover:!selected { background: $hover; }
    QTabBar::tab:selected { color: $accent; background: $panel; font-weight: 600; }
    QTabBar::tab:selected:focus { color: $text; text-decoration: underline; }
    QListWidget, QPlainTextEdit, QTableWidget {
        background: $panel; border: 1px solid transparent; border-radius: 8px;
        selection-background-color: $selected; selection-color: $text;
    }
    QListWidget:focus, QTableWidget:focus, QPlainTextEdit:focus { border-color: $accent; }
    QListWidget#miniScoreList::item { min-height: 28px; padding: 4px 8px; border-radius: 7px; }
    QListWidget#miniScoreList::item:hover { background: $fill; }
    QListWidget#miniScoreList::item:selected { color: $text; background: $selected; }
    QHeaderView::section { color: $secondary; background: $fill; padding: 7px; border: 0; font-size: 14px; }
    QTableWidget::item { padding: 4px 8px; }
    QTableWidget::item:selected { color: $text; background: $selected; }
    QScrollBar:vertical { width: 10px; background: transparent; }
    QScrollBar::handle:vertical { min-height: 26px; background: $border; border-radius: 5px; }
    QScrollBar::handle:vertical:hover { background: $secondary; }
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
    QMenu, QComboBox QAbstractItemView, QToolTip {
        background: $panel; color: $text; border: 1px solid $border;
        selection-background-color: $selected; selection-color: $text; padding: 5px;
    }
    QMenu::item { padding: 6px 12px; }
    QMenu::item:selected { background: $selected; }
    QMenu::item:disabled { color: $secondary; }
""")
