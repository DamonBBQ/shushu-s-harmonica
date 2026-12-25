from __future__ import annotations

import json
from dataclasses import asdict
import queue
import shutil
import sys
import threading
import time
from collections import Counter, OrderedDict
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from ui.qt import QT5, mouse_pos, qt_exec
from ui.qt import (
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QSettings,
    QSignalBlocker,
    QSize,
    QStandardPaths,
    Qt,
    QTimer,
    Signal,
)
from ui.qt import (
    QColor,
    QCursor,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QShortcut,
)
from ui.qt import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.engine import PlaybackOptions, Player
from core.hotkeys import (
    HOTKEY_EMERGENCY,
    HOTKEY_LABELS,
    HOTKEY_MINI_WINDOW,
    HOTKEY_PAUSE,
    HOTKEY_START_STOP,
    GlobalHotkeys,
)
from core.input_backend import (
    DryRunBackend,
    create_backend,
    foreground_process_name,
    is_process_elevated,
)
from core.mapping import OCTAVE_SHIFTS, RANGE_HIGH, RANGE_LOW, Arrangement, STYLES, describe_action, fit_octave, plan_performance
from core.midi_adapt import MidiExportResult, export_harmonica_midi
from core.midi_preprocess import (
    MIDI_PREPROCESS_VERSION,
    MidiPreprocessOptions,
    preprocess_midi,
    sha256_file,
    validate_midi_size,
)
from core.score import SCORE_SUFFIXES, assign_score_artists, is_midi_path, load_score
from core.updater import ScoreUpdater, UpdateError
from core.version import __version__
from ui.artwork import Panorama, cover
from ui.audio_import import AudioImport
from ui.captions import caption
from ui.mini_window import DEFAULT_OPACITY, MAX_OPACITY, MIN_OPACITY, MiniWindow
from ui.theme import LIGHT, palette, resolve_theme, stylesheet
from ui.studio import Studio
from core.license import UPDATES_ENABLED
from ui.update_center import UpdateCenter
from ui.widgets import CheckBox, ComboBox, ElidedLabel, Timeline, clock_text, symbol

if getattr(sys, 'frozen', False):
    SCORES_DIR = Path(sys.executable).resolve().parent / 'scores'
else:
    SCORES_DIR = Path(__file__).resolve().parent.parent / 'scores'

_ACTIVE_STATES = ('countdown', 'playing', 'paused', 'waiting_game')
_SCORE_SUFFIXES = SCORE_SUFFIXES
_AUDIO_SUFFIXES = ('.mp3', '.wav', '.flac')
_SCORE_SOURCE_ROLE = Qt.UserRole + 1
_SCORE_GROUP_ROLE = Qt.UserRole + 2
_SCORE_FAVORITE_ROLE = Qt.UserRole + 3
_SCORE_ARTIST_ROLE = Qt.UserRole + 4
_SONG_PREFERENCES_KEY = 'playback/songPreferences'
_FAVORITES_KEY = 'library/favorites'
_COLLAPSED_GROUPS_KEY = 'library/collapsedGroups'
_DEFAULT_SPEED_PERCENT = 100
_DEFAULT_TRANSPOSE = 0


def _favorite_key(value: str | Path) -> str:
    """收藏统一用文件名（忽略大小写），兼容旧版本可能保存的完整路径。"""
    return Path(value).name.casefold()


_STATE_TEXT = {
    'idle': '空闲',
    'countdown': '准备中…',
    'playing': '演奏中',
    'paused': '已暂停（Shift+F10 继续）',
    'waiting_game': '等待游戏窗口…',
    'finished': '已完成',
}


class _Bridge(QObject):
    hotkey = Signal(int, int)
    hotkey_status = Signal()
    state = Signal(str)
    log = Signal(str)
    progress = Signal(int, int, str)
    score_read = Signal(object, object, object)
    midi_preprocessed = Signal(object, object, object)
    midi_exported = Signal(object, object)


class _ScoreList(QListWidget):
    """Keep group actions independent from the currently selected song."""

    def mousePressEvent(self, event):
        item = self.itemAt(mouse_pos(event))
        if item and item.data(_SCORE_GROUP_ROLE) is not None:
            event.accept()
            if event.button() == Qt.LeftButton:
                self.itemClicked.emit(item)
            return
        super().mousePressEvent(event)


class _ScoreListDelegate(QStyledItemDelegate):
    """在曲目行右侧绘制爱心按钮，并转发点击。"""

    favoriteToggled = Signal(str)
    colors = LIGHT

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        if index.data(_SCORE_GROUP_ROLE) is not None:
            return QSize(0, max(36, option.fontMetrics.height() + 12))
        return QSize(0, max(56, option.fontMetrics.height() + 34))

    @staticmethod
    def _heart_rect(option: QStyleOptionViewItem) -> QRect:
        return QRect(option.rect.right() - 35, option.rect.top(), 30, option.rect.height())

    def _draw_heart(self, painter: QPainter, rect: QRect, liked: bool) -> None:
        cx = rect.center().x()
        cy = rect.center().y() + 1
        size = min(rect.width(), rect.height()) * 0.36
        path = QPainterPath()
        path.moveTo(cx, cy + size * 0.65)
        path.cubicTo(cx - size * 1.5, cy - size * 0.15,
                     cx - size * 0.6, cy - size * 1.15,
                     cx, cy - size * 0.35)
        path.cubicTo(cx + size * 0.6, cy - size * 1.15,
                     cx + size * 1.5, cy - size * 0.15,
                     cx, cy + size * 0.65)
        painter.setPen(QPen(QColor(self.colors.danger if liked else self.colors.secondary), 1.5))
        painter.setBrush(QColor(self.colors.danger) if liked else Qt.NoBrush)
        painter.drawPath(path)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        colors = self.colors
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        selected = bool(option.state & QStyle.State_Selected)
        rect = option.rect.adjusted(0, 1, 0, -1)
        if selected or option.state & QStyle.State_MouseOver:
            painter.setBrush(QColor(colors.selected if selected else colors.fill))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 8, 8)
        font = option.font
        title = index.data(Qt.DisplayRole) or ''
        if index.data(_SCORE_GROUP_ROLE) is not None:
            font.setBold(True)
            font.setPixelSize(15)
            painter.setFont(font)
            painter.setPen(QColor(colors.secondary))
            label = rect.adjusted(8, 0, -8, 0)
        else:
            heart = self._heart_rect(option)
            self._draw_heart(painter, heart, bool(index.data(_SCORE_FAVORITE_ROLE)))
            path = Path(index.data(Qt.UserRole))
            title, artist, edition = caption(path.stem, index.data(_SCORE_ARTIST_ROLE) or '')
            source = '内置' if index.data(_SCORE_SOURCE_ROLE) == 'git' else '本地'
            kind = 'MIDI' if is_midi_path(path) else 'TXT'
            metadata = ' · '.join(filter(None, (artist, kind, source, edition)))
            y = rect.center().y()
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(QRect(rect.x() + 9, y - 19, 40, 40), cover(title))
            label = QRect(rect.x() + 60, y - 21, max(0, rect.width() - 101), 25)
            small = painter.font()
            small.setPixelSize(13)
            painter.setFont(small)
            painter.setPen(QColor(colors.secondary))
            painter.drawText(label.translated(0, 21), Qt.AlignVCenter | Qt.AlignLeft,
                             painter.fontMetrics().elidedText(metadata, Qt.ElideRight, label.width()))
            font.setBold(selected)
            painter.setFont(font)
            painter.setPen(QColor(colors.accent if selected else colors.text))
        painter.drawText(label, Qt.AlignVCenter | Qt.AlignLeft,
                         painter.fontMetrics().elidedText(title, Qt.ElideRight, label.width()))
        painter.restore()

    def editorEvent(
        self,
        event: QEvent,
        model,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> bool:
        if (event.type() == QEvent.MouseButtonPress
                and event.button() == Qt.LeftButton
                and index.data(_SCORE_GROUP_ROLE) is None
                and index.data(Qt.UserRole)
                and self._heart_rect(option).contains(
                    mouse_pos(event))):
            self.favoriteToggled.emit(str(index.data(Qt.UserRole)))
            return True
        return super().editorEvent(event, model, option, index)


class MainWindow(QMainWindow):
    closed = Signal()

    def _read_settings_list(self, key: str) -> list[str]:
        value = self._settings.value(key, [])
        if isinstance(value, str):
            value = [value]
        if isinstance(value, (list, tuple)):
            return [str(item) for item in value if str(item)]
        return []

    def __init__(self):
        super().__init__()
        self.setWindowTitle('三角洲行动 · 口琴自动演奏器')
        screen = self.screen()
        area = screen.availableGeometry() if screen is not None else QRect(0, 0, 1120, 804)
        self.resize(min(1100, area.width() - 20), min(740, area.height() - 64))
        self._colors = LIGHT
        self._song_rows = []
        self.setMinimumSize(800, 540)

        self._bridge = _Bridge()
        self._bridge.hotkey.connect(self._on_hotkey)
        self._bridge.hotkey_status.connect(self._report_hotkey_status)
        self._bridge.state.connect(self._on_state)
        self._bridge.log.connect(self._append_log)
        self._bridge.progress.connect(self._on_progress)
        self._bridge.score_read.connect(self._on_score_read)
        self._bridge.midi_preprocessed.connect(self._on_midi_preprocessed)
        self._bridge.midi_exported.connect(self._on_midi_exported)

        self._player: Player | None = None
        self._pending_double_click: tuple | None = None
        self._play_epoch = 0
        self._player_lock = threading.Lock()
        self._real_playback = False
        self._arrangement = Arrangement()
        self._state = 'idle'
        self._closing = False
        self._updating = False
        self._midi_exporting = False
        self._score_loading = False
        self._score_request: tuple | None = None
        self._reading: set[tuple] = set()
        self._queued_read: tuple | None = None
        self._score_cache = OrderedDict()
        self._source_hashes: dict[Path, tuple[tuple[int, int], str]] = {}
        self._midi_cache_dir = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)) / 'midi-preprocess'
        self._preprocess_queue: queue.Queue[Path | None] = queue.Queue()
        self._preprocess_worker: threading.Thread | None = None
        self._low_confidence_notified: set[str] = set()
        self._plan = None
        self._pending_mini_score: Path | None = None
        self._settings = QSettings('DamonBBQ', 'shushu-s-harmonica')
        self._managed_scores: set[str] = set()
        saved_favorites = self._read_settings_list(_FAVORITES_KEY)
        self._favorites: set[str] = {
            key for value in saved_favorites if (key := _favorite_key(value))
        }
        if set(saved_favorites) != self._favorites:
            self._settings.setValue(_FAVORITES_KEY, sorted(self._favorites))
            self._settings.sync()
        self._collapsed_groups: set[str] = set(self._read_settings_list(_COLLAPSED_GROUPS_KEY))
        self._favorites_only = False
        self._empty_library_text = '曲库为空，可新增歌曲或拖入 MIDI 和简谱 TXT'

        self._build_ui()
        self._build_mini_window()
        self._updates = UpdateCenter(self, SCORES_DIR, self._settings)
        self._updates.busy_changed.connect(self._set_updating)
        self._updates.summary.connect(self._show_update)
        self._updates.log.connect(self._append_log)
        self._updates.available.connect(self._update_available)
        self._updates.scores_installed.connect(self._scores_installed)
        self._updates.restarting.connect(self._restart_for_update)
        if UPDATES_ENABLED:
            QTimer.singleShot(1500, self._startup_update)
        self.combo_theme.currentIndexChanged.connect(self._theme_changed)
        if not QT5:
            QApplication.styleHints().colorSchemeChanged.connect(self._system_theme_changed)
        self._apply_theme()
        self.setAcceptDrops(True)
        self._refresh_scores()
        self._on_state('idle')

        self._hotkeys = GlobalHotkeys(self._dispatch_hotkey, self._hotkey_status_changed)
        self._hotkeys.start()

        if sys.platform != 'win32':
            self._append_log('当前系统不是 Windows：仅支持「仅测试」模式，全局热键不可用')
            self._append_log('在 Windows 上游玩三角洲的电脑上运行，才能发送真实按键')
        else:
            self._append_log('运行权限：' + ('管理员' if is_process_elevated() else '普通用户') + '（需与游戏权限一致）')
            self._append_log('游戏建议使用无边框窗口；若按键无效，请切换英文输入法并尝试以管理员运行')

        self._fg_timer = QTimer(self)
        self._fg_timer.setInterval(1000)
        self._fg_timer.timeout.connect(self._refresh_fg_label)
        self._fg_timer.start()
        self._refresh_fg_label()

    def _build_ui(self):
        central = QWidget()
        central.setObjectName('workspace')
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.addLayout(self._header())
        body = QHBoxLayout()
        root.addLayout(body, 1)
        library = self._library_panel()
        player = self._player_panel()
        settings = self._settings_panel()
        body.addWidget(library, 2)
        right = QVBoxLayout()
        body.addLayout(right, 3)
        right.addWidget(player, 7)
        right.addWidget(settings, 5)
        self._panel_layouts = (library.layout(), player.layout(), settings.layout())
        self._columns = body
        self._right_column = right
        self._compact = None
        self._adapt_layout()
        self._build_status_bar()

        self._clock = QTimer(self)
        self._clock.setInterval(100)
        self._clock.timeout.connect(self._refresh_clock)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, '_panel_layouts'):
            self._adapt_layout()

    def _adapt_layout(self):
        # Fit a scaled laptop desktop by reducing padding, never the type size.
        compact = self.height() < 710 or self.width() < 900
        if compact == self._compact:
            return
        self._compact = compact
        root = self.centralWidget().layout()
        margins = (12, 8, 12, 4) if compact else (20, 16, 20, 8)
        root.setContentsMargins(*margins)
        for layout in (root, self._columns, self._right_column):
            layout.setSpacing(8 if compact else 16)
        inset = 8 if compact else 16
        for layout in self._panel_layouts:
            layout.setContentsMargins(inset, inset, inset, inset)
        library, player, _ = self._panel_layouts
        library.setSpacing(8 if compact else 12)
        player.setSpacing(3 if compact else 7)
        self._panorama.setFixedHeight(74 if compact else 118)
        self._panorama.layout().setContentsMargins(14 if compact else 22, 5, 0, 5)
        self.lbl_track.setStyleSheet('font-size: 24px;' if compact else '')
        self.btn_studio.setText('试听' if compact else '试听与优化')
        self._key_hint.setVisible(not compact)
        self._update_library_summary()
        self._settings_grid.setVerticalSpacing(2 if compact else 8)
        self._settings_grid.setContentsMargins(0, 6 if compact else 12, 0, 0)

    @staticmethod
    def _panel():
        panel = QFrame()
        panel.setObjectName('panel')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        return panel, layout

    def _header(self):
        row = QHBoxLayout()
        row.setSpacing(12)
        logo = symbol('logo', '#006755')
        self.setWindowIcon(logo)
        mark = QLabel()
        mark.setPixmap(logo.pixmap(40, 40))
        row.addWidget(mark)
        title = QLabel('口琴自动演奏器')
        title.setObjectName('title')
        row.addWidget(title)
        version = QLabel(f'v{__version__}')
        version.setObjectName('subtitle')
        row.addWidget(version)
        row.addStretch(1)
        self.combo_theme = ComboBox()
        self.combo_theme.setObjectName('appearance')
        self.combo_theme.setAccessibleName('外观')
        self.combo_theme.setToolTip('选择显示外观，自动保存到本机')
        for label, key in (('跟随系统', 'system'), ('浅色', 'light'), ('深色', 'dark')):
            self.combo_theme.addItem(label, key)
        saved = self._settings.value('appearance/theme', 'system')
        self.combo_theme.setCurrentIndex(max(0, self.combo_theme.findData(saved)))
        row.addWidget(self.combo_theme)
        self.btn_update = QPushButton('检查更新')
        self.btn_update.setObjectName('updateButton')
        self.btn_update.setToolTip('检查程序与内置曲库更新，保留本地曲目')
        self.btn_update.clicked.connect(self._check_for_updates)
        self.btn_update.setVisible(UPDATES_ENABLED)
        row.addWidget(self.btn_update)
        self.btn_mini = QPushButton('迷你浮窗  F11')
        self.btn_mini.setObjectName('miniLauncher')
        self.btn_mini.setToolTip('切换到置顶浮窗')
        self.btn_mini.clicked.connect(self._toggle_mini)
        row.addWidget(self.btn_mini)
        return row

    def _library_panel(self):
        library, left = self._panel()
        header = QHBoxLayout()
        header.setSpacing(8)
        heading = QLabel('曲库')
        heading.setObjectName('section')
        header.addWidget(heading, 1)
        self.btn_refresh = QPushButton()
        self.btn_refresh.setAccessibleName('刷新曲库')
        self.btn_refresh.setIconSize(QSize(20, 20))
        self.btn_refresh.setObjectName('refreshButton')
        self.btn_refresh.setToolTip('重新扫描本地曲库')
        self.btn_refresh.clicked.connect(lambda: self._refresh_scores(preserve_scroll=True))
        header.addWidget(self.btn_refresh)
        self.btn_add = QPushButton('新增歌曲…')
        self.btn_add.setObjectName('importButton')
        self.btn_add.setToolTip('导入 TXT、MIDI 或将 MP3、WAV、FLAC 转谱。同名文件不会覆盖')
        self.btn_add.clicked.connect(self._add_score)
        header.addWidget(self.btn_add)
        left.addLayout(header)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.edit_score_search = QLineEdit()
        self.edit_score_search.setObjectName('scoreSearch')
        self.edit_score_search.setPlaceholderText('搜索歌曲或歌手')
        self.edit_score_search.setAccessibleName('搜索歌曲、歌手或文件名')
        self._search_icon = self.edit_score_search.addAction(
            symbol('search', self._colors.secondary), QLineEdit.LeadingPosition)
        self._search_icon.triggered.connect(self._focus_search)
        self.edit_score_search.setClearButtonEnabled(True)
        self.edit_score_search.setToolTip('按歌曲名、歌手或文件名搜索，按 Ctrl+F 聚焦')
        self.edit_score_search.textChanged.connect(lambda _: self._refresh_scores())
        self._find_shortcut = QShortcut(QKeySequence.Find, self)
        self._find_shortcut.activated.connect(self._focus_search)
        self.combo_score_source = ComboBox()
        self.combo_score_source.setObjectName('scoreSourceFilter')
        self.combo_score_source.setAccessibleName('曲目来源')
        self.combo_score_source.setToolTip('按曲目来源筛选')
        self.combo_score_source.addItem('全部来源', 'all')
        self.combo_score_source.addItem('Git 内置', 'git')
        self.combo_score_source.addItem('本地曲目', 'local')
        self.combo_score_source.currentIndexChanged.connect(lambda _: self._refresh_scores())
        filters.addWidget(self.edit_score_search, 1)
        filters.addWidget(self.combo_score_source)
        left.addLayout(filters)

        self.library_tabs = QTabWidget()
        self.library_tabs.setObjectName('libraryTabs')
        self.tab_all = QWidget()
        self.tab_favorites = QWidget()
        self.library_tabs.addTab(self.tab_all, '全部歌曲')
        self.library_tabs.addTab(self.tab_favorites, '我喜欢的歌曲')
        for page in (self.tab_all, self.tab_favorites):
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, 8, 0, 0)
        self.library_tabs.currentChanged.connect(self._on_library_tab_changed)
        self.list_scores = _ScoreList()
        self.list_scores.setObjectName('scoreList')
        self.list_scores.setAccessibleName('曲库列表')
        self.list_scores.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_scores.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list_scores.setTextElideMode(Qt.ElideRight)
        empty = QVBoxLayout(self.list_scores.viewport())
        self.lbl_empty = QLabel()
        self.lbl_empty.setObjectName('hint')
        self.lbl_empty.setAlignment(Qt.AlignCenter)
        self.lbl_empty.setWordWrap(True)
        self.lbl_empty.setAttribute(Qt.WA_TransparentForMouseEvents)
        empty.addStretch(1)
        empty.addWidget(self.lbl_empty)
        self.btn_clear_filters = QPushButton('清除筛选')
        self.btn_clear_filters.clicked.connect(self._clear_filters)
        empty.addWidget(self.btn_clear_filters, 0, Qt.AlignHCenter)
        empty.addStretch(1)
        self.list_scores.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_scores.customContextMenuRequested.connect(self._show_library_menu)
        self.list_scores.currentItemChanged.connect(self._on_score_selected)
        self.list_scores.itemDoubleClicked.connect(self._on_score_double_clicked)
        self.list_scores.itemClicked.connect(self._on_score_clicked)
        self._score_delegate = _ScoreListDelegate(self.list_scores)
        self._score_delegate.favoriteToggled.connect(self._toggle_favorite)
        self.list_scores.setItemDelegate(self._score_delegate)
        self.tab_all.layout().addWidget(self.list_scores)
        self._delete_shortcut = QShortcut(QKeySequence(Qt.Key_Delete), self.list_scores)
        self._delete_shortcut.setContext(Qt.WidgetShortcut)
        self._delete_shortcut.setAutoRepeat(False)
        self._delete_shortcut.activated.connect(self._delete_selected_score)
        self._favorite_shortcut = QShortcut(QKeySequence('Ctrl+D'), self.list_scores)
        self._favorite_shortcut.setContext(Qt.WidgetShortcut)
        self._favorite_shortcut.setAutoRepeat(False)
        self._favorite_shortcut.activated.connect(self._favorite_current)
        left.addWidget(self.library_tabs, 1)
        self.lbl_update = QLabel()
        self.lbl_update.setTextFormat(Qt.PlainText)
        self.lbl_update.setWordWrap(True)
        self.lbl_update.setObjectName('hint')
        self.lbl_update.hide()
        left.addWidget(self.lbl_update)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._summary_lines = ('', '')
        self.lbl_library_summary = QLabel()
        self.lbl_library_summary.setObjectName('librarySummary')
        self.lbl_library_summary.setWordWrap(True)
        footer.addWidget(self.lbl_library_summary, 1)
        self.btn_delete = QPushButton('删除')
        self.btn_delete.setObjectName('deleteButton')
        self.btn_delete.setToolTip('删除选中曲目，内置曲目下次更新时可能重新下载')
        self.btn_delete.clicked.connect(self._delete_selected_score)
        footer.addWidget(self.btn_delete)
        left.addLayout(footer)
        return library

    def _player_panel(self):
        panel, player = self._panel()
        player.setSpacing(8)
        self._panorama = Panorama()
        art = QHBoxLayout(self._panorama)
        art.setSpacing(0)
        heading = QVBoxLayout()
        heading.setSpacing(3)
        heading.addStretch()
        meta = QHBoxLayout()
        meta.setSpacing(10)
        self.lbl_format = QLabel()
        self.lbl_format.setObjectName('format')
        meta.addWidget(self.lbl_format, 0, Qt.AlignVCenter)
        self.lbl_artist = ElidedLabel()
        self.lbl_artist.setObjectName('artist')
        meta.addWidget(self.lbl_artist, 1)
        heading.addLayout(meta)
        self.lbl_track = ElidedLabel()
        self.lbl_track.setObjectName('trackTitle')
        heading.addWidget(self.lbl_track)
        heading.addStretch()
        art.addLayout(heading, 55)
        art.addStretch(45)
        player.addWidget(self._panorama)
        self.lbl_info = ElidedLabel()
        self.lbl_info.setObjectName('info')
        player.addWidget(self.lbl_info)
        self.track_progress = Timeline()
        player.addWidget(self.track_progress, 1)
        timing = QHBoxLayout()
        self.lbl_elapsed = QLabel('00:00')
        self.lbl_elapsed.setObjectName('progress')
        self.lbl_progress = QLabel('就绪')
        self.lbl_progress.setObjectName('progress')
        self.lbl_progress.setAlignment(Qt.AlignCenter)
        self.lbl_duration = QLabel('00:00')
        self.lbl_duration.setObjectName('progress')
        timing.addWidget(self.lbl_elapsed)
        timing.addWidget(self.lbl_progress, 1)
        timing.addWidget(self.lbl_duration)
        player.addLayout(timing)
        self.btn_previous = QPushButton()
        self.btn_next = QPushButton()
        for button, step, name in ((self.btn_previous, -1, '上一首'), (self.btn_next, 1, '下一首')):
            button.setAccessibleName(name)
            button.setToolTip(f'{name}，切换后手动播放')
            button.clicked.connect(lambda checked=False, delta=step: self._step_song(delta))
        self.btn_play = QPushButton()
        self.btn_play.setObjectName('playButton')
        self.btn_play.setAccessibleName('播放')
        self.btn_play.clicked.connect(self._start_play)
        self.btn_pause = QPushButton()
        self.btn_pause.setObjectName('pauseButton')
        self.btn_pause.setAccessibleName('暂停')
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_stop = QPushButton()
        self.btn_stop.setAccessibleName('急停')
        self.btn_stop.setObjectName('stopButton')
        self.btn_stop.clicked.connect(self._stop)
        self.btn_studio = QPushButton('试听与优化')
        self.btn_studio.setObjectName('studio')
        self.btn_studio.setAccessibleName('试听与优化')
        self.btn_studio.setToolTip('对比旋律与按键计划，调整演奏风格、音域和节奏')
        self.btn_studio.clicked.connect(self._open_studio)
        self.chk_dry = CheckBox('仅测试')
        self.chk_dry.setToolTip('仅沿时间轴演示，不发送任何按键')
        self.chk_dry.setChecked(True)
        self.chk_dry.toggled.connect(self._update_input_mode)
        actions = QGridLayout()
        actions.setHorizontalSpacing(10)
        actions.setColumnStretch(0, 1)
        actions.setColumnStretch(2, 1)
        actions.addWidget(self.chk_dry, 0, 0, Qt.AlignLeft)
        transport = QHBoxLayout()
        transport.setSpacing(9)
        actions.addLayout(transport, 0, 1)
        for button in (self.btn_previous, self.btn_play, self.btn_pause, self.btn_next, self.btn_stop):
            primary = button in (self.btn_play, self.btn_pause)
            button.setProperty('transport', True)
            size = 48 if primary else 38
            button.setFixedSize(size, size)
            button.setIconSize(QSize(24, 24) if primary else QSize(22, 22))
        for button in (self.btn_previous, self.btn_play, self.btn_pause, self.btn_next):
            transport.addWidget(button)
        tools = QHBoxLayout()
        tools.setSpacing(6)
        tools.addWidget(self.btn_stop)
        tools.addStretch(1)
        tools.addWidget(self.btn_studio)
        actions.addLayout(tools, 0, 2)
        self.btn_play.setToolTip('播放 · Shift+F9 可播放或停止')
        self.btn_pause.setToolTip('暂停或继续 · Shift+F10')
        self.btn_stop.setToolTip('急停 · Shift+F8')
        player.addLayout(actions)
        hint = QLabel('Shift+F9 播放/停止    ·    Shift+F10 暂停/继续    ·    Shift+F8 急停')
        hint.setObjectName('subtitle')
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        self._key_hint = hint
        player.addWidget(hint)
        return panel

    def _settings_panel(self):
        panel, layout = self._panel()
        self.settings_tabs = QTabWidget()
        self.settings_tabs.setObjectName('settingsTabs')
        layout.addWidget(self.settings_tabs)
        settings = QWidget()
        midi = QWidget()
        safety = QWidget()
        logs = QWidget()
        for page, label in ((settings, '演奏设置'), (midi, 'MIDI'), (safety, '前台与输入'), (logs, '运行日志')):
            self.settings_tabs.addTab(page, label)
        grid = QGridLayout(settings)
        self._settings_grid = grid
        grid.setHorizontalSpacing(12)
        grid.setColumnStretch(2, 1)
        self.slider_speed = QSlider(Qt.Horizontal)
        self.slider_speed.setRange(50, 200)
        self.slider_speed.setValue(_DEFAULT_SPEED_PERCENT)
        self.slider_speed.setToolTip('速度按当前曲目保存，下次选择时恢复')
        self.lbl_speed = QLabel()
        self.slider_speed.valueChanged.connect(self._on_speed_changed)
        self.slider_mini_opacity = QSlider(Qt.Horizontal)
        self.slider_mini_opacity.setRange(MIN_OPACITY, MAX_OPACITY)
        self.lbl_mini_opacity = QLabel()
        for row, text, slider, value in (
                (0, '播放速度', self.slider_speed, self.lbl_speed),
                (2, '浮窗不透明度', self.slider_mini_opacity, self.lbl_mini_opacity)):
            label = QLabel(text)
            label.setBuddy(slider)
            slider.setAccessibleName(text)
            value.setMinimumWidth(54)
            value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            value.setObjectName('metric')
            grid.addWidget(label, row, 0)
            grid.addWidget(slider, row, 1, 1, 2)
            grid.addWidget(value, row, 3)
        transpose_label = QLabel('移调')
        grid.addWidget(transpose_label, 1, 0)
        self.spin_transpose = QSpinBox()
        self.spin_transpose.setRange(-12, 12)
        self.spin_transpose.setSuffix(' 半音')
        self.spin_transpose.setToolTip('按曲目保存手动移调。MIDI 可额外适配整体八度。')
        self.spin_transpose.valueChanged.connect(self._on_transpose_changed)
        transpose_label.setBuddy(self.spin_transpose)
        self.spin_transpose.setAccessibleName(transpose_label.text())
        self.spin_transpose.setButtonSymbols(QSpinBox.NoButtons)
        self.spin_transpose.setObjectName('transpose')
        self.spin_transpose.setAlignment(Qt.AlignCenter)
        self.spin_transpose.setFixedWidth(78)
        transpose = QHBoxLayout()
        transpose.setSpacing(2)
        self.btn_lower = QPushButton('−')
        self.btn_raise = QPushButton('+')
        for button, name, action in ((self.btn_lower, '降低一个半音', self.spin_transpose.stepDown),
                                     (self.btn_raise, '升高一个半音', self.spin_transpose.stepUp)):
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setObjectName('pitchStep')
            button.setFixedWidth(32)
            button.clicked.connect(action)
        transpose.addWidget(self.btn_lower)
        transpose.addWidget(self.spin_transpose)
        transpose.addWidget(self.btn_raise)
        grid.addLayout(transpose, 1, 1)
        self.chk_auto_fit = CheckBox('自动适配音域')
        self.chk_auto_fit.setChecked(True)
        self.chk_auto_fit.toggled.connect(self._update_info)
        grid.addWidget(self.chk_auto_fit, 1, 2, 1, 2)
        self.chk_loop = CheckBox('单曲循环')
        grid.addWidget(self.chk_loop, 3, 0, 1, 2)
        self.btn_reset = QPushButton('重置速度和移调')
        self.btn_reset.setObjectName('resetSong')
        self.btn_reset.clicked.connect(self._reset_song)
        grid.addWidget(self.btn_reset, 3, 2, 1, 2, Qt.AlignRight)

        details = QVBoxLayout(midi)
        details.setContentsMargins(0, 12, 0, 0)
        self.lbl_midi_summary = ElidedLabel()
        self.lbl_midi_hint = QLabel()
        for label in (self.lbl_midi_summary, self.lbl_midi_hint):
            if label is self.lbl_midi_hint:
                label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
            details.addWidget(label)
        details.addStretch()
        midi_buttons = QHBoxLayout()
        midi_buttons.setSpacing(12)
        self.btn_midi = QPushButton('MIDI 声部…')
        self.btn_midi.setObjectName('midiVoicesButton')
        self.btn_midi.setToolTip('查看旋律声部、置信度，或手动指定轨道与通道')
        self.btn_midi.clicked.connect(self._open_midi_voices)
        self.btn_midi_adapt = QPushButton('MIDI 适配/导出…')
        self.btn_midi_adapt.setObjectName('midiAdaptButton')
        self.btn_midi_adapt.setToolTip('整体选择八度并导出单轨单音旋律')
        self.btn_midi_adapt.clicked.connect(self._open_midi_adapt)
        midi_buttons.addWidget(self.btn_midi)
        midi_buttons.addWidget(self.btn_midi_adapt)
        details.addLayout(midi_buttons)

        sgrid = QGridLayout(safety)
        sgrid.setContentsMargins(0, 12, 0, 0)
        sgrid.setSpacing(12)
        self.lbl_input_mode = QLabel()
        self.lbl_input_mode.setWordWrap(True)
        sgrid.addWidget(self.lbl_input_mode, 0, 0, 1, 2)
        self.chk_foreground = CheckBox('仅在游戏窗口位于前台时演奏')
        self.chk_foreground.setChecked(True)
        self.chk_foreground.setToolTip('窗口失焦时自动暂停，切回游戏后自动继续')
        sgrid.addWidget(self.chk_foreground, 1, 0, 1, 2)
        process_label = QLabel('游戏进程关键字')
        self.edit_process = QLineEdit('DeltaForce')
        self.edit_process.setToolTip('前台进程名包含此关键字即视为游戏窗口')
        process_label.setBuddy(self.edit_process)
        sgrid.addWidget(process_label, 2, 0)
        sgrid.addWidget(self.edit_process, 2, 1)
        sgrid.setRowStretch(3, 1)
        self._update_input_mode()
        self.txt_log = QPlainTextEdit()
        self.txt_log.setObjectName('logText')
        self.txt_log.setAccessibleName('运行日志')
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(800)
        log_layout = QVBoxLayout(logs)
        log_layout.setContentsMargins(0, 8, 0, 0)
        log_layout.addWidget(self.txt_log)
        return panel

    def _build_status_bar(self):
        self.lbl_state = QLabel('空闲')
        self.lbl_state.setObjectName('state')
        self.statusBar().addWidget(self.lbl_state, 1)
        self.lbl_fg = ElidedLabel()
        self.lbl_fg.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.statusBar().addPermanentWidget(self.lbl_fg, 3)
        self.lbl_perm = QLabel()
        self.statusBar().addPermanentWidget(self.lbl_perm)
        if sys.platform == 'win32':
            self.lbl_perm.setText('权限：' + ('管理员' if is_process_elevated() else '普通用户'))
        else:
            self.lbl_perm.setText('仅测试模式')

    def _apply_theme(self):
        self._colors = colors = resolve_theme(self.combo_theme.currentData())
        self.setPalette(palette(colors))
        self.setStyleSheet(stylesheet(colors))
        if QT5:
            self.edit_score_search.ensurePolished()
            self.edit_score_search.setPalette(palette(colors))
        self._score_delegate.colors = colors
        self.list_scores.viewport().update()
        self.track_progress.colors = colors
        self.track_progress.update()
        self.lbl_state.setStyleSheet(f'color: {colors.state(self._state)};')
        self._search_icon.setIcon(symbol('search', colors.secondary))
        self._panorama.colors = colors
        self._panorama.update()
        self.btn_refresh.setIcon(symbol('refresh', colors.secondary))
        self.btn_update.setIcon(symbol('download', colors.text))
        self.btn_mini.setIcon(symbol('mini', colors.panel, colors.panel))
        self.btn_studio.setIcon(symbol('headphones', colors.accent, colors.secondary))
        self.btn_add.setIcon(symbol('add', colors.accent, colors.secondary))
        self.btn_previous.setIcon(symbol('previous', colors.text))
        self.btn_next.setIcon(symbol('next', colors.text))
        self.btn_play.setIcon(symbol('play', colors.on_accent, colors.secondary))
        self.btn_pause.setIcon(symbol('play' if self._state == 'paused' else 'pause', colors.on_accent))
        self.btn_stop.setIcon(symbol('stop', colors.danger, colors.secondary))
        self._mini.apply_theme(colors)
        self._updates._colors = colors
        self._refresh_fg_label()

    def _theme_changed(self):
        self._settings.setValue('appearance/theme', self.combo_theme.currentData())
        self._apply_theme()

    def _system_theme_changed(self, *_):
        if not self._closing and self.combo_theme.currentData() == 'system':
            self._apply_theme()

    def _focus_search(self):
        if self.edit_score_search.isEnabled():
            self.edit_score_search.setFocus()
            self.edit_score_search.selectAll()

    def _clear_filters(self):
        with QSignalBlocker(self.combo_score_source), QSignalBlocker(self.edit_score_search):
            self.combo_score_source.setCurrentIndex(0)
            self.edit_score_search.clear()
        if self._favorites_only:
            self.library_tabs.setCurrentWidget(self.tab_all)
        else:
            self._refresh_scores()

    def _update_library_summary(self):
        self.lbl_library_summary.setText(('\n' if self._compact else ' · ').join(self._summary_lines))

    def _favorite_current(self):
        path = self._selected_path()
        if self.list_scores.isEnabled() and path:
            self._toggle_favorite(str(path))

    def _reset_song(self):
        with QSignalBlocker(self.spin_transpose):
            self.spin_transpose.setValue(_DEFAULT_TRANSPOSE)
        with QSignalBlocker(self.slider_speed):
            self.slider_speed.setValue(_DEFAULT_SPEED_PERCENT)
        self._on_speed_changed(_DEFAULT_SPEED_PERCENT)

    def _update_input_mode(self):
        self._pending_double_click = None
        if self.chk_dry.isChecked() or sys.platform != 'win32':
            mode = '仅测试已开启。播放时只显示进度，不发送按键。'
        else:
            mode = '实奏已开启。将向前台窗口发送按键，Shift+F8 可急停。'
        self.lbl_input_mode.setText(mode)

    def _step_song(self, step: int):
        rows = self._song_rows
        current = self.list_scores.currentRow()
        if len(rows) < 2 or current not in rows or self._pending_mini_score is not None:
            return
        self._select_mini_score(rows[(rows.index(current) + step) % len(rows)])

    def _short_filename(self, name: str) -> str:
        return self.lbl_update.fontMetrics().elidedText(name, Qt.ElideMiddle, 220)

    def _show_update(self, message: str):
        self.lbl_update.setText(message)
        self.lbl_update.show()

    def _refresh_clock(self):
        if self._player is None:
            return
        if self._state == 'countdown':
            remaining = self._player.countdown_remaining
            if remaining:
                label = f'{remaining} 秒后开始'
                if label != self.lbl_progress.text():
                    self.lbl_progress.setText(label)
                    self._update_mini()
            return
        if self._state != 'playing':
            return
        seconds = self._player.elapsed_seconds
        self.track_progress.set_elapsed(seconds)
        self.lbl_elapsed.setText(clock_text(seconds))
        self._mini.set_clock(self.lbl_elapsed.text(), self.lbl_duration.text(),
                             self.track_progress.value() / self.track_progress.maximum())

    def _build_mini_window(self):
        self._mini = MiniWindow()
        self._mini.score_selected.connect(self._select_mini_score)
        self._mini.group_toggled.connect(self._toggle_group)
        self._mini.step_requested.connect(self._step_song)
        self._mini.play_requested.connect(self._start_play)
        self._mini.pause_requested.connect(self._toggle_pause)
        self._mini.stop_requested.connect(self._stop)
        self._mini.restore_requested.connect(self._restore_main_from_mini)
        self._mini.opacity_changed.connect(self._set_mini_opacity)
        self.slider_mini_opacity.valueChanged.connect(self._set_mini_opacity)

        try:
            opacity = int(self._settings.value('miniWindow/opacity', DEFAULT_OPACITY))
        except (TypeError, ValueError):
            opacity = DEFAULT_OPACITY
        self._set_mini_opacity(min(MAX_OPACITY, max(MIN_OPACITY, opacity)))

        self._mini_shortcut = QShortcut(QKeySequence(Qt.Key_F11), self)
        self._mini_shortcut.setAutoRepeat(False)
        self._mini_shortcut.activated.connect(self._on_local_mini_shortcut)

    def _set_mini_opacity(self, opacity: int):
        self._mini.set_opacity(opacity)
        with QSignalBlocker(self.slider_mini_opacity):
            self.slider_mini_opacity.setValue(opacity)
        self.lbl_mini_opacity.setText(f'{opacity}%')
        self._settings.setValue('miniWindow/opacity', opacity)

    def _on_local_mini_shortcut(self):
        if not self._hotkeys.is_registered(HOTKEY_MINI_WINDOW):
            self._toggle_mini()

    def _toggle_mini(self):
        if self._closing or self._updating:
            return
        if self._mini.isVisible():
            self._restore_main()
        else:
            self._update_mini()
            self._place_mini()
            self._mini.show()
            self.hide()

    def _place_mini(self):
        saved = self._settings.value('miniWindow/position')
        self._mini.place(saved if isinstance(saved, QPoint) else None, QCursor.pos())

    def _save_mini_position(self):
        if self._mini.isVisible():
            self._settings.setValue('miniWindow/position', self._mini.collapsed_position())

    def _restore_main_from_mini(self):
        activate = self._state not in _ACTIVE_STATES and not (self._player and self._player.active)
        self._restore_main(activate=activate)

    def _restore_main(self, *, activate: bool = False):
        if self._closing:
            return
        self._save_mini_position()
        self.setAttribute(Qt.WA_ShowWithoutActivating, not activate)
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        self._mini.hide()
        self.setAttribute(Qt.WA_ShowWithoutActivating, False)
        if activate:
            self.raise_()
            self.activateWindow()

    def _score_source(self, path: Path) -> str:
        return 'git' if path.name in self._managed_scores else 'local'

    @staticmethod
    def _source_name(source: str) -> str:
        return 'Git 内置' if source == 'git' else '本地'

    def _groups_can_collapse(self) -> bool:
        return (not self._favorites_only and not self.edit_score_search.text().strip()
                and self.combo_score_source.currentData() == 'all')

    def _refresh_scores(self, selected: Path | None = None, *, preserve_scroll: bool = False, reveal: bool = False):
        selected = selected or self._selected_path()
        scroll_bar = self.list_scores.verticalScrollBar()
        scroll_position = scroll_bar.value() if preserve_scroll else None
        try:
            self._managed_scores = ScoreUpdater(SCORES_DIR).managed_score_names()
        except UpdateError as exc:
            self._managed_scores = set()
            self._append_log(f'读取 Git 曲目清单失败，播放偏好按本地曲目处理：{exc}')
        try:
            files = sorted(
                (path for path in SCORES_DIR.iterdir()
                 if path.suffix.lower() in _SCORE_SUFFIXES and path.is_file()),
                key=lambda path: path.name.lower()) if SCORES_DIR.is_dir() else []
        except OSError as exc:
            self._append_log(f'读取曲库失败：{exc}')
            files = []

        artists = assign_score_artists(path.name for path in files)
        if reveal and selected and artists.get(selected.name) in self._collapsed_groups:
            self._collapsed_groups.remove(artists[selected.name])
            self._settings.setValue(_COLLAPSED_GROUPS_KEY, sorted(self._collapsed_groups))
        artist_counts = Counter(artists.values())
        query = self.edit_score_search.text().strip().casefold()
        source_filter = self.combo_score_source.currentData()
        can_collapse = self._groups_can_collapse()
        visible_files = [
            path for path in files
            if (source_filter == 'all' or self._score_source(path) == source_filter)
            and (not self._favorites_only or _favorite_key(path) in self._favorites)
            and (not query or query in path.stem.casefold() or query in path.name.casefold()
                 or query in artists.get(path.name, '').casefold())
        ]
        git_count = sum(self._score_source(path) == 'git' for path in files)
        local_count = len(files) - git_count
        favorite_count = sum(_favorite_key(path) in self._favorites for path in files)
        count = (f'共 {len(files)} 首' if len(visible_files) == len(files)
                 else f'显示 {len(visible_files)}/{len(files)} 首')
        self._summary_lines = (f'{count} · Git 内置 {git_count}', f'本地 {local_count} · 喜欢 {favorite_count}')
        self._update_library_summary()
        if self._favorites_only:
            self._empty_library_text = (
                '还没有喜欢的歌曲，点击歌曲右侧的爱心即可收藏'
                if not favorite_count else '当前筛选没有匹配的收藏曲目，请调整搜索或来源筛选')
        else:
            self._empty_library_text = (
                '曲库为空，可新增歌曲或拖入 MIDI 和简谱 TXT'
                if not files else '当前筛选没有匹配曲目，请调整搜索或来源筛选'
            )

        stems = Counter(path.stem.casefold() for path in files)

        def add_song(path: Path, grouped: bool = False) -> QListWidgetItem:
            source = self._score_source(path)
            badge = 'Git' if source == 'git' else '本地'
            title = path.name if stems[path.stem.casefold()] > 1 else path.stem
            prefix = '    ' if grouped else ''
            liked = _favorite_key(path) in self._favorites
            item = QListWidgetItem(f'{prefix}[{badge}] {title}')
            item.setData(Qt.UserRole, str(path))
            item.setData(_SCORE_SOURCE_ROLE, source)
            item.setData(_SCORE_ARTIST_ROLE, artists.get(path.name, ''))
            item.setData(_SCORE_FAVORITE_ROLE, liked)
            item.setToolTip(
                f'{self._source_name(source)}曲目\n{path}\n'
                f'{"已喜欢，点击爱心取消" if liked else "点击爱心标记为喜欢"}')
            self.list_scores.addItem(item)
            return item

        def add_artist_group(artist: str, paths: list[Path]) -> None:
            total = artist_counts[artist]
            count = str(total) if len(paths) == total else f'{len(paths)}/{total}'
            collapsed = can_collapse and artist in self._collapsed_groups
            prefix = ('▸ ' if collapsed else '▾ ') if can_collapse else ''
            header = QListWidgetItem(f'{prefix}{artist}（{count} 首）')
            header.setData(_SCORE_GROUP_ROLE, artist)
            header.setFlags(Qt.NoItemFlags)
            font = header.font()
            font.setBold(True)
            header.setFont(font)
            hint = '\n点击展开' if collapsed else '\n点击收起' if can_collapse else ''
            header.setToolTip(f'歌手分组 · 共 {total} 首{hint}')
            self.list_scores.addItem(header)

        with QSignalBlocker(self.list_scores):
            self.list_scores.clear()
            selected_item = None
            grouped: dict[str, list[Path]] = {}
            for path in visible_files:
                artist = artists.get(path.name)
                if artist is None:
                    item = add_song(path)
                    if path == selected:
                        selected_item = item
                else:
                    grouped.setdefault(artist, []).append(path)
            for artist in sorted(grouped, key=str.casefold):
                paths = sorted(grouped[artist], key=lambda path: path.name.lower())
                add_artist_group(artist, paths)
                if can_collapse and artist in self._collapsed_groups:
                    continue
                for path in paths:
                    item = add_song(path, grouped=True)
                    if path == selected:
                        selected_item = item
            if selected_item is None:
                selected_item = next(
                    (self.list_scores.item(row) for row in range(self.list_scores.count())
                     if self.list_scores.item(row).data(Qt.UserRole) is not None),
                    None,
                )
            if selected_item is not None:
                self.list_scores.setCurrentItem(selected_item)
            elif visible_files:
                self._empty_library_text = '歌手分组已收起，展开分组后选曲'
        if scroll_position is not None:
            self.list_scores.doItemsLayout()
            scroll_bar.setValue(scroll_position)
        filtered = self._favorites_only or bool(query) or source_filter != 'all'
        self.lbl_empty.setText('没有匹配的歌曲' if filtered else '拖入 MIDI 或简谱 TXT')
        self.lbl_empty.setVisible(not visible_files)
        self.btn_clear_filters.setVisible(not visible_files and filtered)
        self._song_rows = [row for row in range(self.list_scores.count())
                           if self._item_path(self.list_scores.item(row))]
        self._sync_mini_library(preserve_scroll=preserve_scroll)
        self._restore_song_preferences()
        self._update_info()

    def _check_for_updates(self):
        if (self._closing or self._updating or self._midi_exporting or self._state in _ACTIVE_STATES
                or (self._player and self._player.active)):
            return
        self._pending_double_click = None
        self._updates.show_center()

    def _startup_update(self):
        if not self._closing:
            self._updates.startup_check()

    def _set_updating(self, busy):
        self._updating = busy
        self._update_controls()

    def _update_available(self, available):
        self.btn_update.setText('有更新' if available else '检查更新')

    def _scores_installed(self):
        self._score_cache.clear()
        self._source_hashes.clear()
        self._refresh_scores(preserve_scroll=True)

    def _restart_for_update(self):
        self._closing = True
        self._updating = False
        self.close()

    @staticmethod
    def _item_path(item: QListWidgetItem | None) -> Path | None:
        value = item.data(Qt.UserRole) if item is not None else None
        return Path(value) if value else None

    def _selected_path(self) -> Path | None:
        return self._item_path(self.list_scores.currentItem())

    def _on_score_double_clicked(self, item: QListWidgetItem) -> None:
        target = self._item_path(item)
        if target is None or self._selected_path() != target:
            return
        if self._score_loading and self._score_request and self._score_request[0] == target:
            self._pending_double_click = (self._score_request, self._play_epoch)
        else:
            self._start_play()

    def _on_library_tab_changed(self, index: int):
        page = self.library_tabs.widget(index)
        if page is not None and self.list_scores.parentWidget() is not page:
            page.layout().addWidget(self.list_scores)
            self.list_scores.show()
        self._favorites_only = index == self.library_tabs.indexOf(self.tab_favorites)
        self._refresh_scores(self._selected_path())

    def _on_score_clicked(self, item: QListWidgetItem) -> None:
        artist = item.data(_SCORE_GROUP_ROLE)
        if artist is not None:
            self._toggle_group(artist)

    def _toggle_group(self, artist: str) -> None:
        if self._closing or self._updating or self._midi_exporting or not self._groups_can_collapse():
            return
        if artist in self._collapsed_groups:
            self._collapsed_groups.discard(artist)
        else:
            if self._state in _ACTIVE_STATES or (self._player and self._player.active):
                return
            self._collapsed_groups.add(artist)
        self._settings.setValue(_COLLAPSED_GROUPS_KEY, sorted(self._collapsed_groups))
        self._settings.sync()
        self._refresh_scores(preserve_scroll=True)

    def _toggle_favorite(self, path_value: str) -> None:
        path = Path(path_value)
        name = path.name
        key = _favorite_key(path)
        if key in self._favorites:
            self._favorites.discard(key)
            action = '取消喜欢'
        else:
            self._favorites.add(key)
            action = '标记为喜欢'
        self._settings.setValue(_FAVORITES_KEY, sorted(self._favorites))
        self._settings.sync()
        self._refresh_scores(preserve_scroll=True)
        self._append_log(f'{action}《{name}》')

    def _sync_mini_library(self, *, preserve_scroll: bool = False):
        titles = []
        group_rows = {}
        for row in range(self.list_scores.count()):
            item = self.list_scores.item(row)
            titles.append(item.text())
            artist = item.data(_SCORE_GROUP_ROLE)
            if artist is not None:
                group_rows[row] = artist
        self._mini.set_library(titles, self.list_scores.currentRow(), group_rows=group_rows,
                               can_toggle_groups=self._groups_can_collapse(),
                               preserve_scroll=preserve_scroll)

    def _select_mini_score(self, row: int):
        if (self._closing or self._updating or self._midi_exporting
                or not 0 <= row < self.list_scores.count()):
            return
        target = self._item_path(self.list_scores.item(row))
        if target is None:
            return
        if self._pending_mini_score is not None:
            self._pending_mini_score = target
            return
        if row == self.list_scores.currentRow():
            return
        if self._state in _ACTIVE_STATES or (self._player and self._player.active):
            self._pending_mini_score = target
            self._stop()
            self._update_controls()
            return
        self.list_scores.setCurrentRow(row)

    def _apply_pending_mini_score(self):
        target = self._pending_mini_score
        self._pending_mini_score = None
        if target is None or self._closing:
            return
        for row in range(self.list_scores.count()):
            if self._item_path(self.list_scores.item(row)) == target:
                self.list_scores.setCurrentRow(row)
                return

    def _on_score_selected(self):
        self.lbl_progress.setText('就绪')
        self.track_progress.setValue(0)
        self._sync_mini_library()
        self._restore_song_preferences()
        self._update_info()

    def _update_info(self):
        self._pending_double_click = None
        self._plan = None
        self.lbl_midi_summary.set_full_text('选择 MIDI 曲目后，可查看声部与导出设置。')
        try:
            self._prepare_score()
        finally:
            if self._state not in _ACTIVE_STATES:
                self.lbl_progress.setText('音符密度' if self._plan else '就绪')
                self.lbl_elapsed.setText('00:00')
                if self._plan:
                    score, notes, *_ = self._plan
                    self.track_progress.set_score(notes, score.length, self.slider_speed.value() / 100, self._performance)
                else:
                    self.track_progress.set_score([], 0, 1)
                self.lbl_duration.setText(clock_text(self.track_progress.duration))
            self._update_controls()

    def _prepare_score(self):
        if self._closing:
            return
        path = self._selected_path()
        self._score_loading = False
        self._score_request = None
        self._queued_read = None
        if path is None:
            self.lbl_info.set_full_text(self._empty_library_text)
            self.lbl_midi_hint.clear()
            return
        midi_file = is_midi_path(path)
        octaves = self._arrangement.mode == 'full' or (midi_file and self._arrangement.mode == 'original')
        self.chk_auto_fit.setText('自动八度适配音域' if octaves else '自动移调适配音域')
        try:
            stat = path.stat()
            if midi_file:
                validate_midi_size(stat.st_size)
            signature = (stat.st_size, stat.st_mtime_ns)
            cached_hash = self._source_hashes.get(path)
            if cached_hash is not None and cached_hash[0] == signature:
                source_hash = cached_hash[1]
            else:
                source_hash = sha256_file(path, midi_limit=midi_file)
                self._source_hashes[path] = (signature, source_hash)
        except (OSError, ValueError) as exc:
            self.lbl_info.set_full_text(f'无法读取曲谱：{exc}')
            self.lbl_midi_hint.clear()
            return
        if midi_file:
            options = self._midi_options_for(path, source_hash)
            algorithm = MIDI_PREPROCESS_VERSION
            fingerprint = options.fingerprint
        else:
            options = None
            algorithm = 'txt'
            fingerprint = ''
        key = (path, source_hash, algorithm, fingerprint)
        if key not in self._score_cache:
            self.lbl_info.set_full_text('正在解析曲谱…')
            self.lbl_midi_hint.setText('')
            self._score_loading = True
            self._score_request = key
            if key not in self._reading:
                self._schedule_read(key, options)
            return
        self._score_cache.move_to_end(key)
        score, error = self._score_cache[key]
        if error is not None:
            self.lbl_info.set_full_text(f'无法解析：{error}')
            self.lbl_midi_hint.setText('')
            return
        speed = self.slider_speed.value() / 100.0
        try:
            performance = plan_performance(
                score.events,
                self.spin_transpose.value(),
                self.chk_auto_fit.isChecked(),
                speed=speed,
                octave_only=midi_file, arrangement=self._arrangement,
            )
            self._performance = performance
            notes, applied, dropped = performance.notes, performance.applied, performance.lost
        except (ValueError, ArithmeticError) as exc:
            self.lbl_info.set_full_text(f'无法解析：{exc}')
            self.lbl_midi_hint.setText('')
            return
        self._plan = (score, notes, applied, dropped)
        pitch_label = f'移调 {applied:+d} 半音'
        manual = self.spin_transpose.value()
        if midi_file and applied != manual:
            kind = '八度' if octaves else '自动'
            pitch_label += f'（手动 {manual:+d}，{kind} {applied - manual:+d}）'
        parts = [f'可演奏 {len(notes)}/{len(score.events)} 音',
                 pitch_label]
        if dropped:
            parts.append(f'过密 {len(performance.dense)} / 越界 {len(performance.outside)}')
        if self._arrangement != Arrangement():
            parts.append(STYLES[self._arrangement.style] + f' · 修复 {performance.advanced} 音')
        analysis = score.midi_analysis
        if analysis is not None:
            summary = self._midi_summary(analysis)
            self.lbl_midi_summary.set_full_text(summary)
            if summary:
                parts.append(summary.split(' · ')[0])
            if analysis.confidence_level == 'low':
                parts.append('建议核对声部')
            hint = self._midi_hint(analysis)
            if self._arrangement.mode == 'full':
                hint = hint.replace('超出游戏音域的音符会跳过。', '越界音符单独换八度。')
            self.lbl_midi_hint.setText(hint)
            self._notify_midi_confidence(analysis)
        else:
            self.lbl_midi_hint.setText('')
        self.lbl_info.set_full_text(' · '.join(parts))

    def _schedule_read(self, key, options):
        # Rapid navigation only needs the latest selection after both slots fill.
        if len(self._reading) >= 2:
            self._queued_read = (key, options)
            return
        self._reading.add(key)
        threading.Thread(target=self._read_score, args=(key, options), daemon=True).start()

    def _read_score(self, key, options):
        try:
            score, error = load_score(
                key[0], midi_options=options, cache_dir=self._midi_cache_dir,
                source_sha256=key[1],
            ), None
        except Exception as exc:
            score, error = None, str(exc)
        if not self._closing:
            self._bridge.score_read.emit(key, score, error)

    def _on_score_read(self, key, score, error):
        if self._closing:
            return
        self._reading.discard(key)
        if self._queued_read is not None:
            queued, self._queued_read = self._queued_read, None
            self._schedule_read(*queued)
        if key != self._score_request and not key[0].is_file():
            return
        self._score_cache[key] = (score, error)
        self._score_cache.move_to_end(key)
        if len(self._score_cache) > 8:
            self._score_cache.popitem(last=False)
        if error is not None:
            self._source_hashes.pop(key[0], None)
        if key != self._score_request:
            return
        pending = self._pending_double_click
        self._update_info()
        if (pending and pending == (key, self._play_epoch)
                and self.btn_play.isEnabled() and QApplication.activeModalWidget() is None):
            self._start_play(epoch=pending[1])

    def _song_preference_id(self, path: Path) -> str:
        source = 'git' if path.name in self._managed_scores else 'local'
        return f'{source}:{path.name}'

    def _load_song_preferences(self) -> dict[str, dict[str, object]]:
        raw = self._settings.value(_SONG_PREFERENCES_KEY, '')
        if not isinstance(raw, str) or not raw:
            return {}
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(payload, dict) or payload.get('version') != 1:
            return {}
        songs = payload.get('songs')
        if not isinstance(songs, dict):
            return {}
        preferences: dict[str, dict[str, object]] = {}
        for song_id, values in songs.items():
            if not isinstance(song_id, str) or not isinstance(values, dict):
                continue
            transpose = values.get('transpose', _DEFAULT_TRANSPOSE)
            speed = values.get('speed_percent', _DEFAULT_SPEED_PERCENT)
            if (type(transpose) is not int
                    or not self.spin_transpose.minimum() <= transpose <= self.spin_transpose.maximum()):
                transpose = _DEFAULT_TRANSPOSE
            if (type(speed) is not int
                    or not self.slider_speed.minimum() <= speed <= self.slider_speed.maximum()):
                speed = _DEFAULT_SPEED_PERCENT
            entry: dict[str, object] = {'transpose': transpose, 'speed_percent': speed}
            if isinstance(values.get('arrangement'), dict):
                try:
                    entry['arrangement'] = asdict(Arrangement(**values['arrangement']))
                except (TypeError, ValueError):
                    pass
            midi_values = values.get('midi_preprocess')
            if isinstance(midi_values, dict):
                source_hash = midi_values.get('source_sha256')
                if isinstance(source_hash, str) and len(source_hash) == 64:
                    try:
                        options = MidiPreprocessOptions.from_dict(midi_values)
                    except ValueError:
                        pass
                    else:
                        entry['midi_preprocess'] = {
                            **options.to_dict(),
                            'source_sha256': source_hash,
                            'track_name': str(midi_values.get('track_name', '')),
                        }
            preferences[song_id] = entry
        return preferences

    def _restore_song_preferences(self):
        path = self._selected_path()
        preference = self._load_song_preferences().get(self._song_preference_id(path), {}) if path else {}
        self._arrangement = Arrangement(**preference.get('arrangement', {}))
        speed = preference.get('speed_percent', _DEFAULT_SPEED_PERCENT)
        transpose = preference.get('transpose', _DEFAULT_TRANSPOSE)
        with QSignalBlocker(self.slider_speed), QSignalBlocker(self.spin_transpose):
            self.slider_speed.setValue(speed)
            self.spin_transpose.setValue(transpose)
        self.lbl_speed.setText(f'{speed}%')

    def _save_song_preferences(self):
        path = self._selected_path()
        if path is None:
            return
        preferences = self._load_song_preferences()
        entry = preferences.setdefault(self._song_preference_id(path), {})
        entry.update({
            'arrangement': asdict(self._arrangement),
            'transpose': self.spin_transpose.value(),
            'speed_percent': self.slider_speed.value(),
        })
        self._write_song_preferences(preferences)

    def _write_song_preferences(self, preferences: dict[str, dict[str, object]]):
        payload = {'version': 1, 'songs': preferences}
        self._settings.setValue(
            _SONG_PREFERENCES_KEY,
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')),
        )

    def _midi_options_for(self, path: Path, source_hash: str) -> MidiPreprocessOptions:
        preference = self._load_song_preferences().get(self._song_preference_id(path), {})
        midi = preference.get('midi_preprocess')
        if not isinstance(midi, dict) or midi.get('source_sha256') != source_hash:
            return MidiPreprocessOptions()
        return MidiPreprocessOptions.from_dict(midi)

    def _save_midi_preference(self, options: MidiPreprocessOptions, source_hash: str, track_name: str = ''):
        path = self._selected_path()
        if path is None:
            return
        preferences = self._load_song_preferences()
        entry = preferences.setdefault(self._song_preference_id(path), {
            'transpose': self.spin_transpose.value(),
            'speed_percent': self.slider_speed.value(),
        })
        entry['midi_preprocess'] = {
            **options.to_dict(),
            'source_sha256': source_hash,
            'track_name': track_name,
        }
        self._write_song_preferences(preferences)

    @staticmethod
    def _midi_summary(analysis) -> str:
        if analysis.selected is None:
            return '旧版合并声部'
        levels = {'high': '高', 'medium': '中', 'low': '低', 'manual': '手动'}
        level = levels.get(analysis.confidence_level, '中')
        selected = analysis.selected
        parts = [f'声部 第{selected.track + 1}轨/通道{selected.channel + 1}']
        if selected.track_name:
            parts.append(selected.track_name)
        parts.append(f'置信度{level}')
        if analysis.repaired_short_notes:
            parts.append(f'修复短音 {analysis.repaired_short_notes}')
        if analysis.irreparable_short_notes:
            parts.append(f'密集短音 {analysis.irreparable_short_notes}')
        return ' · '.join(parts)

    @staticmethod
    def _midi_hint(analysis) -> str:
        if analysis.confidence_level == 'legacy':
            return '旧版模式会合并所有非打击乐声部；如声音杂乱，请改回自动识别或手动选声部。'
        if analysis.confidence_level == 'low':
            hint = '自动声部识别置信度较低，建议打开「MIDI 声部」确认旋律。'
        elif analysis.confidence_level == 'medium':
            hint = '已自动选择旋律候选，如有疑问可打开「MIDI 声部」调整。'
        elif analysis.confidence_level == 'manual':
            hint = '手动声部按当前文件内容保存；文件变化后会自动重新识别。'
        else:
            hint = ''
        hint += ' 超出游戏音域的音符会跳过。'
        if analysis.irreparable_short_notes:
            hint += f' 有 {analysis.irreparable_short_notes} 个短音因下一音过密无法延长。'
        return hint.strip()

    def _notify_midi_confidence(self, analysis):
        if analysis.options.mode != 'auto' or analysis.confidence_level != 'low':
            return
        if analysis.source_sha256 in self._low_confidence_notified:
            return
        self._low_confidence_notified.add(analysis.source_sha256)
        self._append_log(f'《{analysis.name}》自动声部识别置信度较低，可点击「MIDI 声部」手动确认')

    def _on_speed_changed(self, value: int):
        self.lbl_speed.setText(f'{value}%')
        self._save_song_preferences()
        self._update_info()

    def _on_transpose_changed(self, _value: int):
        self._save_song_preferences()
        self._update_info()

    def _current_midi_analysis(self):
        if self._plan is None:
            return None
        return self._plan[0].midi_analysis

    @staticmethod
    def _candidate_table(analysis, name: str) -> QTableWidget:
        table = QTableWidget(len(analysis.candidates), 9)
        table.setObjectName(name)
        table.setAccessibleName('旋律候选声部')
        table.setShowGrid(False)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(38)
        table.ensurePolished()
        table.setHorizontalHeaderLabels(('轨道', '通道', '名称', '乐器', '音符', '起音', '音域', '最大复调', '评分'))
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for row, candidate in enumerate(analysis.candidates):
            values = (
                str(candidate.track + 1), str(candidate.channel + 1),
                candidate.track_name or '-', candidate.instrument, str(candidate.note_count),
                str(candidate.onset_count), f'{candidate.pitch_low}–{candidate.pitch_high}',
                str(candidate.max_polyphony), f'{candidate.score:.1f}',
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column in (0, 1, 4, 5, 6, 7, 8):
                    item.setTextAlignment(int(Qt.AlignCenter) if QT5 else Qt.AlignCenter)
                table.setItem(row, column, item)
            if analysis.selected is not None and (
                candidate.track == analysis.selected.track and candidate.channel == analysis.selected.channel
            ):
                table.selectRow(row)
        if analysis.selected is None and analysis.candidates:
            table.selectRow(0)
        header = table.horizontalHeader()
        header.setMinimumSectionSize(58)
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        for column in (2, 3):
            header.setSectionResizeMode(column, QHeaderView.Stretch)
        return table

    def _open_studio(self):
        path = self._selected_path()
        if not path or not self._plan or not self.btn_studio.isEnabled():
            return
        self._pending_double_click = None
        score = self._plan[0]
        dialog = Studio(self, path, score, self._arrangement, self.slider_speed.value(),
                        self.spin_transpose.value(), self.chk_auto_fit.isChecked())
        try:
            if (qt_exec(dialog) == QDialog.Accepted and self._selected_path() == path
                    and self._plan and self._plan[0] is score):
                self._arrangement = dialog.arrangement
                with QSignalBlocker(self.slider_speed):
                    self.slider_speed.setValue(dialog.speed.value())
                self._on_speed_changed(dialog.speed.value())
        finally:
            dialog.deleteLater()

    def _open_midi_voices(self):
        analysis = self._current_midi_analysis()
        if analysis is None or self._closing or self._updating:
            return
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setObjectName('midiVoicesDialog')
        dialog.setWindowTitle(f'MIDI 声部 · {analysis.name}')
        dialog.resize(min(self.width(), 900), 430)
        layout = QVBoxLayout(dialog)
        layout.setSpacing(10)
        info = QLabel('')
        info.setObjectName('hint')
        info.setWordWrap(True)
        layout.addWidget(info)
        table = self._candidate_table(analysis, 'midiCandidateTable')
        layout.addWidget(table, 1)
        levels = {'high': '高', 'medium': '中', 'low': '低', 'manual': '手动', 'legacy': '旧版'}
        level = levels.get(analysis.confidence_level, '中')
        if analysis.selected is None:
            current = '旧版合并所有非打击乐声部'
        else:
            current = f'第{analysis.selected.track + 1}轨 / 通道{analysis.selected.channel + 1}'
        info.setText(
            f'当前：{current} · 置信度{level} {analysis.confidence:.0%} · '
            f'候选分差 {analysis.score_margin:.1%}。轨道编号从 1 开始，通道 10 为打击乐并已排除。'
        )
        options_row = QHBoxLayout()
        options_row.addWidget(QLabel('短音处理'))
        strategy = ComboBox()
        strategy.setObjectName('midiShortNoteStrategy')
        strategy.addItem('自动修复可延长的短音', 'repair')
        strategy.addItem('保留原始短音', 'keep')
        strategy.setCurrentIndex(0 if analysis.options.short_note_strategy == 'repair' else 1)
        strategy.setAccessibleName('短音处理')
        options_row.addWidget(strategy)
        options_row.addStretch(1)
        layout.addLayout(options_row)
        buttons = QHBoxLayout()
        auto_button = QPushButton('恢复自动识别')
        auto_button.setObjectName('midiAuto')
        use_button = QPushButton('使用所选声部')
        use_button.setObjectName('midiUseSelected')
        legacy_button = QPushButton('旧版合并')
        legacy_button.setObjectName('midiLegacy')
        close_button = QPushButton('关闭')
        close_button.setObjectName('midiClose')
        for button in (auto_button, use_button, legacy_button, close_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        def use_selected():
            row = table.currentRow()
            if not 0 <= row < len(analysis.candidates):
                return
            candidate = analysis.candidates[row]
            options = MidiPreprocessOptions(
                mode='manual', track=candidate.track, channel=candidate.channel,
                short_note_strategy=strategy.currentData(),
            )
            self._apply_midi_options(options, candidate.track_name, dialog)

        auto_button.clicked.connect(lambda: self._apply_midi_options(
            MidiPreprocessOptions(mode='auto', short_note_strategy=strategy.currentData()), '', dialog,
        ))
        use_button.clicked.connect(use_selected)
        legacy_button.clicked.connect(lambda: self._apply_midi_options(
            MidiPreprocessOptions(mode='legacy', short_note_strategy=strategy.currentData()), '', dialog,
        ))
        close_button.clicked.connect(dialog.reject)
        qt_exec(dialog)

    def _apply_midi_options(self, options: MidiPreprocessOptions, track_name: str = '', dialog=None):
        analysis = self._current_midi_analysis()
        if analysis is None:
            if dialog is not None:
                dialog.reject()
            return
        path = self._selected_path()
        self._save_midi_preference(options, analysis.source_sha256, track_name)
        self._low_confidence_notified.discard(analysis.source_sha256)
        if path is not None:
            for key in list(self._score_cache):
                if key[0] == path:
                    del self._score_cache[key]
        mode_names = {'auto': '自动识别', 'manual': '手动声部', 'legacy': '旧版合并'}
        self._append_log(f'《{analysis.name}》MIDI 处理已切换为{mode_names[options.mode]}')
        if dialog is not None:
            dialog.accept()
        self._update_info()

    @staticmethod
    def _midi_timing_summary(events) -> str:
        if not events:
            return '没有可分析的音符'
        ordered = sorted(events, key=lambda event: event.start)
        durations = [event.duration for event in ordered]
        intervals = [later.start - earlier.start for earlier, later in zip(ordered, ordered[1:])
                     if later.start > earlier.start + 1e-6]
        parts = [f'时值中位 {median(durations):.3f}s', f'最短时值 {min(durations):.3f}s']
        if intervals:
            parts.extend((f'起音间隔中位 {median(intervals):.3f}s',
                          f'最短起音间隔 {min(intervals):.3f}s'))
        return ' · '.join(parts)

    @staticmethod
    def _midi_octave_preview(analysis, shift: int | None) -> tuple[str, bool]:
        pitches = [event.pitch for event in analysis.events]
        if not pitches:
            return '没有可导出的音符', False
        automatic = shift is None
        if automatic:
            fit = fit_octave(pitches)
            shift = fit.shift
            playable = fit.playable
            source_low, source_high = fit.source_low, fit.source_high
            target_low, target_high = fit.target_low, fit.target_high
        else:
            targets = [pitch + shift for pitch in pitches]
            playable = sum(RANGE_LOW <= pitch <= RANGE_HIGH for pitch in targets)
            in_range = [pitch for pitch in targets if RANGE_LOW <= pitch <= RANGE_HIGH]
            source_low, source_high = min(pitches), max(pitches)
            target_low = min(in_range) if in_range else 0
            target_high = max(in_range) if in_range else 0
        target_range = f'{target_low}–{target_high}' if playable else '无'
        mode = '自动选择' if automatic else '手动选择'
        return (
            f'{mode} {shift:+d} 半音 · 原音域 {source_low}–{source_high} → '
            f'目标音域 {target_range} · 可演奏 {playable}/{len(pitches)} · '
            f'超范围跳过 {len(pitches) - playable}',
            playable > 0,
        )

    def _open_midi_adapt(self):
        analysis = self._current_midi_analysis()
        source = self._selected_path()
        if analysis is None or source is None or self._closing or self._updating or self._midi_exporting:
            return
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setObjectName('midiAdaptDialog')
        dialog.setWindowTitle(f'MIDI 适配/导出 · {analysis.name}')
        dialog.resize(min(self.width(), 900), min(self.height(), 560))
        layout = QVBoxLayout(dialog)
        layout.setSpacing(10)

        summary = QLabel('')
        summary.setObjectName('hint')
        summary.setTextFormat(Qt.PlainText)
        summary.setWordWrap(True)
        layout.addWidget(summary)
        selected = analysis.selected
        if selected is None:
            current = '旧版合并声部'
        else:
            current = (f'第{selected.track + 1}轨 / 通道{selected.channel + 1} / '
                       f'{selected.track_name or "未命名"} / {selected.instrument}')
        low_bpm, high_bpm = analysis.bpm_range
        bpm = f'{low_bpm:g} BPM' if low_bpm == high_bpm else f'{low_bpm:g}–{high_bpm:g} BPM'
        if analysis.is_smpte:
            bpm += '（仅元数据）'
        time_signatures = ' / '.join(dict.fromkeys(
            f'{numerator}/{denominator}'
            for _tick, numerator, denominator, _clocks, _thirty_seconds in analysis.time_signatures
        )) or '未标注'
        keys = ' / '.join(dict.fromkeys(key for _tick, key in analysis.key_signatures)) or '未标注'
        summary.setText(
            f'当前声部：{current} · 总音符 {analysis.total_note_count} · '
            f'声部最大复调 {analysis.max_polyphony} · 时长 {analysis.length:.2f}s · '
            f'{analysis.time_division_label} · {bpm}（tempo 事件 {len(analysis.tempo_changes)}） · '
            f'拍号 {time_signatures} · 调号 {keys}\n'
            f'{self._midi_timing_summary(analysis.events)}'
        )

        table = self._candidate_table(analysis, 'midiAdaptCandidateTable')
        layout.addWidget(table, 1)

        explanation = QLabel(
            f'导出基于原始旋律，整体调整 0 / ±12 / ±24 半音以适配 {RANGE_LOW}–{RANGE_HIGH} 音域。'
            '主窗口的手动移调仅用于播放。导出保留速度、拍号、调号、起音和休止。'
        )
        explanation.setObjectName('hint')
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        octave_row = QHBoxLayout()
        octave_row.addWidget(QLabel('整体八度摆位'))
        octave = ComboBox()
        octave.setObjectName('midiOctaveShift')
        octave.addItem('自动（推荐）', None)
        for shift in OCTAVE_SHIFTS:
            octave.addItem(f'{shift:+d} 半音' if shift else '0 半音（原始八度）', shift)
        octave.setAccessibleName('整体八度摆位')
        octave_row.addWidget(octave)
        octave_row.addStretch(1)
        layout.addLayout(octave_row)
        preview = QLabel('')
        preview.setObjectName('midiAdaptPreview')
        preview.setWordWrap(True)
        layout.addWidget(preview)

        buttons = QHBoxLayout()
        export_button = QPushButton('导出单音 MIDI…')
        export_button.setObjectName('midiExport')
        close_button = QPushButton('关闭')
        close_button.setObjectName('midiAdaptClose')
        buttons.addStretch(1)
        buttons.addWidget(export_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def update_preview():
            text, playable = self._midi_octave_preview(analysis, octave.currentData())
            preview.setText(text)
            export_button.setEnabled(playable and not self._midi_exporting)

        def export_selected():
            if self._midi_exporting:
                return
            documents = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
            initial = Path(documents or Path.home()) / f'{source.stem}_harmonica.mid'
            chosen, _filter = QFileDialog.getSaveFileName(
                dialog, '导出单音 MIDI', str(initial), 'MIDI 文件 (*.mid)',
            )
            if not chosen:
                return
            destination = Path(chosen)
            try:
                resolved = destination.resolve()
                if resolved == source.resolve():
                    raise ValueError('导出路径不能覆盖原始 MIDI 文件')
                if resolved.is_relative_to(SCORES_DIR.resolve()):
                    raise ValueError('请导出到曲库目录之外，避免把衍生 MIDI 混入 scores/')
            except (OSError, ValueError) as exc:
                QMessageBox.warning(dialog, '无法导出', str(exc))
                return
            self._midi_exporting = True
            export_button.setEnabled(False)
            preview.setText('正在后台导出单音 MIDI…')
            self._append_log(f'开始导出《{analysis.name}》单音 MIDI：{destination.name}')
            self._update_controls()
            threading.Thread(
                target=self._run_midi_export,
                args=(source, destination, analysis, octave.currentData()),
                daemon=True,
            ).start()

        octave.currentIndexChanged.connect(lambda *_: update_preview())
        export_button.clicked.connect(export_selected)
        close_button.clicked.connect(dialog.reject)
        update_preview()
        qt_exec(dialog)

    def _run_midi_export(self, source, destination, analysis, octave_shift):
        try:
            result = export_harmonica_midi(
                source, destination, analysis=analysis, octave_shift=octave_shift, overwrite=True,
            )
            error = None
        except Exception as exc:
            result, error = None, str(exc)
        if not self._closing:
            self._bridge.midi_exported.emit(result, error)

    def _on_midi_exported(self, result: MidiExportResult | None, error: str | None):
        self._midi_exporting = False
        self._update_controls()
        if self._closing:
            return
        dialog = self.findChild(QDialog, 'midiAdaptDialog')
        export_button = dialog.findChild(QPushButton, 'midiExport') if dialog is not None else None
        if export_button is not None:
            octave = dialog.findChild(QComboBox, 'midiOctaveShift')
            preview = dialog.findChild(QLabel, 'midiAdaptPreview')
            analysis = self._current_midi_analysis()
            if analysis is not None and octave is not None and preview is not None:
                text, playable = self._midi_octave_preview(analysis, octave.currentData())
                preview.setText(text)
                export_button.setEnabled(playable)
            else:
                export_button.setEnabled(False)
        if error is not None or result is None:
            message = error or '未知导出错误'
            self._append_log(f'MIDI 导出失败：{message}')
            QMessageBox.warning(self, 'MIDI 导出失败', message)
            return
        self._append_log(
            f'MIDI 导出完成：{result.path.name} · {result.exported_notes} 音 · '
            f'八度 {result.octave_shift:+d} · 跳过 {result.dropped_notes}'
        )
        QMessageBox.information(
            self, 'MIDI 导出完成',
            f'已生成单轨、单音 MIDI：\n{result.path}\n\n'
            f'八度摆位 {result.octave_shift:+d} 半音，导出 {result.exported_notes} 音，'
            f'跳过 {result.dropped_notes} 个超范围音符。原始文件未修改。',
        )

    def _show_library_menu(self, position):
        item = self.list_scores.itemAt(position)
        if self._item_path(item):
            self.list_scores.setCurrentItem(item)
        menu = QMenu(self)
        favorite = menu.addAction('取消喜欢' if item and item.data(_SCORE_FAVORITE_ROLE) else '喜欢这首歌')
        favorite.setEnabled(self._item_path(item) is not None)
        add_action = menu.addAction('新增歌曲…')
        delete_action = menu.addAction('删除曲目…')
        delete_action.setEnabled(self._item_path(item) is not None and self.btn_delete.isEnabled())
        menu.addSeparator()
        refresh_action = menu.addAction('刷新曲库')
        chosen = qt_exec(menu, self.list_scores.viewport().mapToGlobal(position))
        menu.deleteLater()
        if chosen == favorite:
            self._favorite_current()
        elif chosen == add_action and self.btn_add.isEnabled():
            self._add_score()
        elif chosen == delete_action:
            self._delete_selected_score()
        elif chosen == refresh_action and self.btn_refresh.isEnabled():
            self._refresh_scores()

    def _delete_selected_score(self):
        if (self._closing or self._updating or self._midi_exporting or self._score_loading
                or self._state in _ACTIVE_STATES or self._pending_mini_score is not None
                or (self._player and self._player.active)):
            return
        path = self._selected_path()
        if path is None:
            return
        item = self.list_scores.currentItem()
        source = item.data(_SCORE_SOURCE_ROLE) if item is not None else self._score_source(path)
        if source == 'git':
            warning = '这是 Git 内置曲目。删除后下次检查更新时可能会重新下载。'
        else:
            warning = '这是本地曲目。删除后不会从网络恢复。'
        answer = QMessageBox.question(
            self,
            '删除曲目',
            f'确定删除《{path.stem}》吗？\n\n{warning}\n此操作无法撤销。\n\n文件：\n{path}',
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            if path.parent.resolve() != SCORES_DIR.resolve() or not path.is_file():
                raise OSError('文件已不存在或不在曲库目录中')
            path.unlink()
        except OSError as exc:
            self._append_log(f'删除曲目失败：{path.name}：{exc}')
            QMessageBox.warning(self, '删除失败', f'无法删除曲目：\n{path}\n\n{exc}')
            return

        for key in list(self._score_cache):
            if key[0] == path:
                del self._score_cache[key]
        self._source_hashes.pop(path, None)
        favorite_key = _favorite_key(path)
        if favorite_key in self._favorites:
            self._favorites.discard(favorite_key)
            self._settings.setValue(_FAVORITES_KEY, sorted(self._favorites))
            self._settings.sync()
        if self._pending_mini_score == path:
            self._pending_mini_score = None
        self._plan = None
        self._refresh_scores()
        self._show_update(f'已删除{self._source_name(source)}曲目：{self._short_filename(path.name)}')
        self._append_log(f'已删除{self._source_name(source)}曲目：{path.name}')

    def _add_score(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, '新增歌曲', '', '歌曲文件 (*.mid *.midi *.mdi *.rmi *.txt *.mp3 *.wav *.flac);;音频转谱 (*.mp3 *.wav *.flac)')
        self._import_scores([Path(path) for path in paths])

    def _convert_audio(self, path: Path):
        dialog = AudioImport(self, path)
        try:
            if qt_exec(dialog) != QDialog.Accepted or self._closing:
                return
            with TemporaryDirectory() as tmp:
                name = path.stem[:120] + '（转谱）'
                candidate = name + '.mid'
                index = 1
                while (SCORES_DIR / candidate).exists():
                    index += 1
                    candidate = f'{name} {index}.mid'
                dest = Path(tmp) / candidate
                dest.write_bytes(dialog.worker.result.data)
                self._import_scores([dest])
        except OSError as exc:
            self._append_log(f'转谱保存失败：{exc}')
        finally:
            dialog.deleteLater()

    def _import_scores(self, paths: list[Path]):
        if (not paths or self._closing or self._updating or self._midi_exporting
                or self._state in _ACTIVE_STATES or (self._player and self._player.active)):
            return
        try:
            SCORES_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._append_log(f'无法创建曲库目录：{exc}')
            return
        for audio in paths:
            if audio.suffix.lower() in _AUDIO_SUFFIXES and audio.is_file():
                self._convert_audio(audio)
        selected = None
        midi_paths: list[Path] = []
        for src in paths:
            if src.suffix.lower() not in _SCORE_SUFFIXES or not src.is_file():
                continue
            dest = SCORES_DIR / src.name
            created = False
            try:
                if is_midi_path(src):
                    validate_midi_size(src.stat().st_size)
                if src.resolve() == dest.resolve():
                    selected = dest
                else:
                    with src.open('rb') as source:
                        try:
                            target = dest.open('xb')
                        except FileExistsError:
                            self._append_log(f'曲库中已存在同名文件：{dest.name}，未覆盖')
                            selected = dest
                        else:
                            created = True
                            with target:
                                shutil.copyfileobj(source, target)
                    if created:
                        shutil.copystat(src, dest)
                        ScoreUpdater(SCORES_DIR).mark_local(dest.name)
                        self._append_log(f'已添加曲谱：{dest.name}')
                        selected = dest
                if is_midi_path(dest):
                    midi_paths.append(dest)
            except (OSError, ValueError, UpdateError) as exc:
                if created:
                    try:
                        dest.unlink(missing_ok=True)
                    except OSError:
                        pass
                self._append_log(f'添加曲谱失败：{exc}')
        if selected is not None:
            with QSignalBlocker(self.combo_score_source), QSignalBlocker(self.edit_score_search):
                self.combo_score_source.setCurrentIndex(0)
                self.edit_score_search.clear()
            if self._favorites_only:
                self.library_tabs.setCurrentWidget(self.tab_all)
            self._refresh_scores(selected, reveal=True)
        self._queue_midi_preprocess(midi_paths)

    def _queue_midi_preprocess(self, paths: list[Path]):
        if not paths or self._closing:
            return
        for path in paths:
            self._preprocess_queue.put(path)
        if self._preprocess_worker is None or not self._preprocess_worker.is_alive():
            self._preprocess_worker = threading.Thread(
                target=self._preprocess_imported_scores, daemon=True,
            )
            self._preprocess_worker.start()

    def _preprocess_imported_scores(self):
        while True:
            path = self._preprocess_queue.get()
            try:
                if path is None:
                    return
                if self._closing:
                    continue
                try:
                    analysis = preprocess_midi(path, cache_dir=self._midi_cache_dir)
                    error = None
                except Exception as exc:
                    analysis, error = None, str(exc)
                if not self._closing:
                    self._bridge.midi_preprocessed.emit(path, analysis, error)
            finally:
                self._preprocess_queue.task_done()

    def _on_midi_preprocessed(self, path, analysis, error):
        if self._closing:
            return
        for key in list(self._score_cache):
            if key[0] == path:
                del self._score_cache[key]
        if error is not None:
            self._append_log(f'MIDI 预处理失败：{path.name}：{error}')
        else:
            summary = self._midi_summary(analysis)
            self._append_log(f'MIDI 预处理完成：{path.name} · {summary}')
        if self._selected_path() == path and not self._score_loading and self._state not in _ACTIVE_STATES:
            self._update_info()

    def dragEnterEvent(self, event):
        if (not self._closing and not self._updating and not self._midi_exporting
                and self._state not in _ACTIVE_STATES
                and not (self._player and self._player.active)):
            if any(url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in _SCORE_SUFFIXES + _AUDIO_SUFFIXES
                   for url in event.mimeData().urls()):
                event.acceptProposedAction()

    def dropEvent(self, event):
        if (not self._closing and not self._updating and not self._midi_exporting
                and self._state not in _ACTIVE_STATES
                and not (self._player and self._player.active)):
            self._import_scores([Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()])
            event.acceptProposedAction()

    def _start_play(self, *, epoch: int | None = None):
        if epoch is None:
            epoch = self._play_epoch
        if (self._closing or self._updating or self._midi_exporting or self._pending_mini_score is not None
                or self._state in _ACTIVE_STATES or (self._player and self._player.active)):
            return
        self._update_info()
        if self._plan is None:
            self._append_log(self.lbl_info.accessibleName())
            return
        score, notes, applied, dropped = self._plan
        if not notes:
            self._append_log('当前速度下没有可演奏的音符，请降低速度或检查曲谱')
            return

        dry = self.chk_dry.isChecked() or sys.platform != 'win32'
        require_fg = self.chk_foreground.isChecked() and not dry
        keyword = self.edit_process.text().strip()
        if require_fg and not keyword:
            self._append_log('启用前台保护时需要填写游戏进程关键字')
            return

        def on_progress(index: int, total: int, note) -> None:
            self._bridge.progress.emit(index, total, describe_action(note))

        opts = PlaybackOptions(
            speed=self.slider_speed.value() / 100.0,
            loop=self.chk_loop.isChecked(),
            countdown=3.0,
            require_foreground=require_fg,
            score_length=score.length,
        )
        with self._player_lock:
            if epoch != self._play_epoch:
                return
            if not dry and not self._hotkeys.emergency_ready:
                reason = '急停热键 Shift+F8 不可用' if self._hotkeys.registration_finished else '正在注册急停热键'
                self._append_log(f'{reason}，可先使用「仅测试」模式')
                return
            try:
                backend = DryRunBackend() if dry else create_backend(self._bridge.log.emit)
            except Exception as exc:
                self._append_log(f'初始化输入后端失败：{exc}')
                return
            self._player = Player(
                backend,
                self._bridge.state.emit,
                self._bridge.log.emit,
                foreground_ok=lambda: backend.foreground_matches(keyword),
                on_progress=on_progress,
            )
            self._real_playback = not dry
            if not self._player.play(notes, opts):
                self._real_playback = False
                self._append_log('启动失败：播放器仍在退出中，请稍后再试')
                return

        self.lbl_progress.setText(f'{opts.countdown:.0f} 秒后开始' if opts.countdown else '准备演奏…')
        self._on_state('countdown')
        self._append_log('仅测试模式：只走时间轴' if dry else '已启用 Windows 输入后端（SendInput）')
        midi_file = score.midi_analysis is not None
        pitch_label = '移调'
        summary = (f'开始演奏《{score.name}》 · {len(notes)} 个音 · {pitch_label} {applied:+d} 半音'
                   f' · 速度 {self.slider_speed.value()}%')
        if dropped:
            reason = '过短或超范围' if midi_file else '过短'
            summary += f' · 跳过 {dropped} 个（{reason}）'
        self._append_log(summary)

    def _toggle_pause(self):
        if self._player and self._state in ('playing', 'waiting_game', 'paused'):
            self._player.toggle_pause()

    def _stop(self):
        if self._player:
            self._player.request_stop()

    def _dispatch_hotkey(self, hotkey_id: int):
        if hotkey_id == HOTKEY_EMERGENCY:
            with self._player_lock:
                # Cancel starts still queued in Qt or waiting for a score to load.
                self._play_epoch += 1
                if self._player and self._player.active:
                    self._player.request_stop()
                    self._bridge.log.emit('急停')
        else:
            self._bridge.hotkey.emit(hotkey_id, self._play_epoch)

    def _hotkey_status_changed(self):
        with self._player_lock:
            if (self._real_playback and self._player and self._player.active
                    and not self._hotkeys.emergency_ready):
                self._player.request_stop()
                self._bridge.log.emit('急停热键已失效，正在停止演奏')
        self._bridge.hotkey_status.emit()

    def _on_hotkey(self, hotkey_id: int, epoch: int | None = None):
        if epoch is not None and epoch != self._play_epoch:
            return
        if self._closing or QApplication.activeModalWidget() is not None:
            return
        if hotkey_id == HOTKEY_START_STOP:
            if self._state in _ACTIVE_STATES:
                self._stop()
            else:
                self._start_play(epoch=epoch)
        elif hotkey_id == HOTKEY_PAUSE:
            self._toggle_pause()
        elif hotkey_id == HOTKEY_MINI_WINDOW:
            self._toggle_mini()

    def _update_controls(self):
        active = self._state in _ACTIVE_STATES or (self._player is not None and self._player.active)
        configurable = (not active and not self._closing and not self._updating
                        and not self._midi_exporting and self._pending_mini_score is None)
        self.btn_studio.setEnabled(configurable and self._plan is not None)
        self.btn_play.setEnabled(configurable and self._plan is not None and bool(self._plan[1]))
        self.btn_stop.setEnabled(active and not self._closing)
        self.btn_pause.setEnabled(not self._closing and self._state in ('playing', 'waiting_game', 'paused'))
        self.btn_pause.setVisible(self.btn_pause.isEnabled())
        self.btn_play.setVisible(not self.btn_pause.isEnabled())
        for widget in (self.library_tabs, self.list_scores, self.btn_add, self.btn_delete, self.btn_refresh, self.btn_update,
                       self.edit_score_search, self.combo_score_source,
                       self.slider_speed, self.chk_auto_fit, self.chk_loop,
                       self.chk_foreground, self.edit_process):
            widget.setEnabled(configurable)
        selected_path = self._selected_path()
        self.btn_delete.setEnabled(configurable and selected_path is not None and not self._score_loading)
        self.spin_transpose.setEnabled(configurable)
        self.btn_lower.setEnabled(configurable and self.spin_transpose.value() > self.spin_transpose.minimum())
        self.btn_raise.setEnabled(configurable and self.spin_transpose.value() < self.spin_transpose.maximum())
        self.chk_dry.setEnabled(configurable and sys.platform == 'win32')
        has_midi = self._current_midi_analysis() is not None
        self.btn_midi.setEnabled(configurable and has_midi)
        self.btn_midi_adapt.setEnabled(configurable and has_midi)
        self.btn_mini.setEnabled(not self._closing and not self._updating)
        self.slider_mini_opacity.setEnabled(not self._closing)
        self.btn_reset.setEnabled(configurable and selected_path is not None)
        can_step = (not self._closing and not self._updating and not self._midi_exporting
                    and self._pending_mini_score is None and len(self._song_rows) > 1)
        self.btn_previous.setEnabled(can_step)
        self.btn_next.setEnabled(can_step)
        self._mini.set_step_enabled(can_step)
        self._update_mini()

    def _update_mini(self):
        item = self.list_scores.currentItem()
        path = self._selected_path()
        name = self._plan[0].name if self._plan is not None else (path.stem if path else '')
        title, artist, edition = caption(name, item.data(_SCORE_ARTIST_ROLE) if item else '')
        self.lbl_track.set_full_text(title or '未选曲谱')
        self.lbl_artist.set_full_text(' · '.join(filter(None, (artist, edition))) or ('当前曲目' if title else ''))
        self.lbl_artist.setVisible(bool(title))
        if path:
            self.lbl_track.setToolTip(path.name)
        self.lbl_format.setVisible(path is not None)
        self.lbl_format.setText('MIDI' if path and is_midi_path(path) else 'TXT')
        self._mini.set_clock(self.lbl_elapsed.text(), self.lbl_duration.text(),
                             self.track_progress.value() / self.track_progress.maximum())
        progress = self.lbl_progress.text() if self._plan is not None else self.lbl_info.accessibleName()
        if self._pending_mini_score is not None:
            progress = '正在切换曲目…'
        self._mini.set_snapshot(
            title, self.lbl_state.text(), progress,
            can_select=(not self._closing and not self._updating and not self._midi_exporting
                        and self.list_scores.count() > 0),
            can_play=self.btn_play.isEnabled(),
            can_pause=self.btn_pause.isEnabled(),
            can_stop=self.btn_stop.isEnabled(),
            state=self._state, dry_run=self.chk_dry.isChecked(),
        )

    def _on_state(self, state: str):
        previous = self._state
        self._state = state
        self.lbl_state.setText(_STATE_TEXT.get(state, state))
        self.lbl_state.setStyleSheet(f'color: {self._colors.state(state)};')
        self.btn_pause.setAccessibleName('继续' if state == 'paused' else '暂停')
        self.btn_pause.setIcon(symbol('play' if state == 'paused' else 'pause', self._colors.on_accent))
        if state in ('countdown', 'playing'):
            if state == 'playing' and previous == 'countdown':
                self.lbl_progress.setText('等待起音…')
            self._clock.start()
            self._refresh_clock()
        else:
            self._clock.stop()
        if state == 'finished':
            self.lbl_elapsed.setText(self.lbl_duration.text())
            self.lbl_progress.setText('演奏完成')
            self.track_progress.setValue(self.track_progress.maximum())
        elif state == 'countdown':
            self.lbl_elapsed.setText('00:00')
            self.track_progress.setValue(0)
        elif state == 'idle' and previous != 'finished':
            self.lbl_elapsed.setText('00:00')
            self.lbl_progress.setText('音符密度' if self._plan else '就绪')
            self.track_progress.setValue(0)
        if state == 'idle':
            self._apply_pending_mini_score()
        self._update_controls()

    def _on_progress(self, index: int, total: int, action: str):
        self.lbl_progress.setText(f'第 {index}/{total} 音 · 按 {action}')
        self._refresh_clock()
        self._update_mini()

    def _refresh_fg_label(self):
        if sys.platform != 'win32':
            self.lbl_fg.set_full_text('前台进程仅在 Windows 可检测')
            self.lbl_fg.setStyleSheet(f'color: {self._colors.secondary};')
            return
        name = foreground_process_name() or '-'
        keyword = self.edit_process.text().strip().lower()
        matched = bool(keyword) and keyword in name.lower()
        self.lbl_fg.set_full_text(f'前台进程: {name}' + ('（关键字匹配）' if matched else ''))
        self.lbl_fg.setStyleSheet(f'color: {self._colors.success if matched else self._colors.secondary};')

    def _report_hotkey_status(self):
        if self._closing or not self._hotkeys.registration_finished:
            return
        missing = [HOTKEY_LABELS[h] for h in self._hotkeys.failed if h in HOTKEY_LABELS]
        if missing:
            self._append_log('热键注册失败（可能被其他程序占用）：' + '、'.join(missing))
            if HOTKEY_MINI_WINDOW in self._hotkeys.failed:
                self._append_log('可在本工具窗口内按 F11 或点击「迷你浮窗」打开小窗')
        else:
            self._append_log('全局热键就绪：Shift+F9 播放/停止，Shift+F10 暂停/继续，Shift+F8 急停，F11 浮窗')

    def _append_log(self, message: str):
        stamp = time.strftime('%H:%M:%S')
        self.txt_log.appendPlainText(f'[{stamp}] {message}')
        if any(text in message for text in ('失败', '出错', '需要填写', '急停热键 Shift+F8 不可用')):
            self.statusBar().showMessage(message, 8000)

    def closeEvent(self, event):
        if self._updating:
            self._append_log('更新尚未结束，请稍候再关闭程序')
            event.ignore()
            return
        if self._midi_exporting:
            self._append_log('MIDI 导出尚未结束，请稍候再关闭程序')
            event.ignore()
            return
        if not self._closing:
            self._closing = True
            self._update_controls()
        if self._player and not self._player.stop(timeout=0):
            self.lbl_state.setText('正在停止演奏…')
            self._update_mini()
            event.ignore()
            QTimer.singleShot(50, self.close)
            return
        if self._updates.isVisible():
            self._updates.reject()
        if self._updates.background and self._updates.job:
            self._updates.job.cancel.set()
        self._fg_timer.stop()
        self._clock.stop()
        self._save_mini_position()
        self._mini.hide()
        self._preprocess_queue.put(None)
        self._settings.sync()
        self._hotkeys.stop()
        super().closeEvent(event)
        self.closed.emit()
