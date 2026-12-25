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
    canvas='#EFF3F0', panel='#FFFFFF', text='#172F2D', secondary='#506662',
    fill='#EDF3F0', hover='#E3EDE8', selected='#D8F1E8',
    accent='#006755', on_accent='#FFFFFF', border='#768C86', line='#DCE7E1',
    danger='#AF3249', success='#02634C', warning='#8B510D',
)
DARK = Colors(
    canvas='#101917', panel='#192725', text='#EFF8F4', secondary='#B4C9C4',
    fill='#253734', hover='#304542', selected='#1C4840',
    accent='#75E0C1', on_accent='#0B3229', border='#829D97', line='#344844',
    danger='#FF9BA7', success='#75E0C1', warning='#FBC885',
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
    QWidget#miniWindow { background: transparent; }
    QFrame#miniSurface { background: $panel; border-radius: 18px; border: 1px solid $line; }
    QLabel#title { font-size: 22px; font-weight: 700; }
    QLabel#trackTitle { font-size: 30px; font-weight: 700; }
    QLabel#artist { font-size: 15px; font-weight: 600; color: $accent; }
    QLabel, QCheckBox { background: transparent; }
    QLabel#section { font-size: 20px; font-weight: 600; }
    QLabel#miniTitle { font-size: 19px; font-weight: 600; }
    QLabel#info, QLabel#progress, QLabel#miniProgress, QLabel#miniOpacityLabel,
    QLabel#miniOpacityValue, QLabel#hint, QLabel#librarySummary, QLabel#subtitle,
    QStatusBar QLabel, QToolTip { font-size: 14px; color: $secondary; }
    QLabel#subtitle, QLabel#librarySummary, QStatusBar QLabel { font-size: 13px; }
    QLabel#metric { color: $accent; font-weight: 600; }
    QLabel#state, QLabel#miniStatus { font-size: 14px; font-weight: 600; }
    QLabel#format { color: $on_accent; background: $accent; border-radius: 6px;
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
    QSpinBox#transpose { padding: 4px 1px; background: $fill; border: 1px solid transparent; }
    QSpinBox#transpose:focus { border-color: $accent; }
    QPushButton#pitchStep { padding: 3px 1px; font-size: 19px; }
    QComboBox { padding-right: 6px; }
    QComboBox::drop-down { width: 20px; border: 0; }
    QComboBox::down-arrow { image: none; width: 0; height: 0; }
    QLineEdit#scoreSearch { background: $fill; border: 1px solid transparent; padding: 5px 9px; }
    QLineEdit#scoreSearch:focus { border-color: $accent; }
    QComboBox#appearance, QPushButton#updateButton { background: $panel; }
    QComboBox#appearance:hover, QPushButton#updateButton:hover { background: $hover; }
    QPushButton#miniLauncher, QPushButton#studio, QPushButton#miniChoose,
    QPushButton#importButton { color: $accent; background: $selected; }
    QPushButton#miniLauncher { background: $text; color: $panel; }
    QPushButton#miniLauncher:disabled { background: $secondary; color: $panel; }
    QPushButton#miniLauncher:hover { border-color: $accent; }
    QPushButton#studio:hover, QPushButton#miniChoose:hover, QPushButton#importButton:hover {
        border-color: $accent;
    }
    QPushButton#studio:disabled, QPushButton#importButton:disabled { background: $fill; color: $secondary; }
    QPushButton[transport="true"] { padding: 0; min-height: 0; }
    QPushButton[transport="true"], QPushButton#miniRestore, QPushButton#refreshButton {
        background: transparent; border-radius: 16px;
    }
    QPushButton[transport="true"]:enabled:hover, QPushButton#miniRestore:hover,
    QPushButton#refreshButton:hover { background: $fill; }
    QPushButton#refreshButton { padding: 4px; }
    QPushButton#playButton, QPushButton#pauseButton {
        min-height: 44px; max-height: 44px; border-radius: 24px; background: $fill;
    }
    QPushButton#playButton:enabled, QPushButton#pauseButton:enabled { background: $accent; }
    QPushButton#playButton:enabled:hover, QPushButton#pauseButton:enabled:hover {
        background: $accent; border-color: $selected;
    }
    QPushButton#playButton:focus, QPushButton#pauseButton:focus { border-color: $text; }
    QPushButton#miniAction { border-radius: 16px; min-height: 26px; }
    QPushButton#stopButton:enabled, QPushButton#miniStop:enabled { background: $fill; }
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
    QWidget#miniWindow QPushButton { padding: 3px 7px; }
    QWidget#miniWindow QPushButton[transport="true"], QPushButton#miniRestore { padding: 0; }
    QWidget#miniWindow QLabel#miniProgress { font-size: 13px; }
    QCheckBox { min-height: 28px; spacing: 8px; }
    QCheckBox::indicator { width: 18px; height: 18px; background: transparent; border: none; }
    QSlider:horizontal { min-height: 28px; }
    QSlider::groove:horizontal { height: 4px; border-radius: 2px; background: $line; }
    QSlider::sub-page:horizontal { background: $accent; border-radius: 3px; }
    QSlider::handle:horizontal {
        margin: -7px 0; width: 14px; border-radius: 9px;
        background: $panel; border: 2px solid $accent;
    }
    QSlider::handle:horizontal:focus, QSlider::handle:horizontal:hover { background: $selected; border-color: $text; }
    QSlider::sub-page:horizontal:disabled { background: $border; }
    QTabWidget::pane { border: none; }
    QTabBar { background: transparent; }
    QTabBar::tab {
        color: $secondary; background: transparent; min-height: 26px;
        padding: 3px 9px 6px; margin-right: 5px; border-bottom: 3px solid transparent;
    }
    QTabBar::tab:hover:!selected { background: $hover; }
    QTabBar::tab:selected { color: $accent; border-bottom-color: $accent; font-weight: 600; }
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
    QScrollBar:vertical { width: 6px; background: transparent; }
    QScrollBar::handle:vertical { min-height: 26px; background: $border; border-radius: 3px; }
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
