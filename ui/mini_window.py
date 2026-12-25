from __future__ import annotations

from ui.qt import global_pos
from ui.qt import QPoint, QSignalBlocker, QSize, Qt, Signal
from ui.qt import QBrush, QColor, QIcon, QCloseEvent, QGuiApplication, QHideEvent, QMouseEvent, QScreen
from ui.qt import QFrame, QGridLayout, QStyleOptionViewItem, QStyledItemDelegate
from ui.qt import (
    QAbstractItemView, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar, QPushButton,
    QSlider, QVBoxLayout, QWidget,
)

from .theme import Colors, LIGHT, palette, stylesheet
from .artwork import cover
from .captions import caption
from .widgets import ElidedLabel, symbol

MIN_OPACITY = 35
MAX_OPACITY = 100
DEFAULT_OPACITY = 85


class _PickerDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if index.data(Qt.UserRole) is None:
            return
        raw = option.text.strip()
        title, artist, edition = caption(raw.partition('] ')[2] or raw, index.data(Qt.UserRole + 2) or '')
        details = [title]
        if artist and not index.data(Qt.UserRole + 2):
            details.append(artist)
        if edition:
            details.append(edition)
        if raw.startswith('[本地] '):
            details.append('本地')
        option.text = '  ·  '.join(details)
        option.icon = QIcon(cover(title))
        option.features |= QStyleOptionViewItem.HasDecoration
        option.decorationSize = QSize(26, 26)


class MiniWindow(QWidget):
    score_selected = Signal(int)
    step_requested = Signal(int)
    group_toggled = Signal(str)
    play_requested = Signal()
    pause_requested = Signal()
    stop_requested = Signal()
    restore_requested = Signal()
    opacity_changed = Signal(int)

    def __init__(self):
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
        super().__init__(None, flags)
        self.setObjectName('miniWindow')
        self.setWindowTitle('口琴迷你播放器')
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(364)
        self._anchor: QPoint | None = None
        self._art_title = None
        self._state = 'idle'
        self._drag_offset: QPoint | None = None
        self._pause_action = False
        self._library_titles: list[str] = []
        self._library_signature: tuple[tuple[str, ...], tuple[tuple[int, str], ...], bool] | None = None

        surface = QFrame()
        surface.setObjectName('miniSurface')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(surface)
        layout = QVBoxLayout(surface)
        layout.setContentsMargins(14, 12, 14, 8)
        layout.setSpacing(7)

        header = QHBoxLayout()
        header.setSpacing(10)
        self._art = QLabel()
        self._art.setFixedSize(46, 46)
        self._art.setScaledContents(True)
        header.addWidget(self._art)
        heading = QVBoxLayout()
        heading.setSpacing(1)
        self._title = ElidedLabel()
        self._title.setObjectName('miniTitle')
        heading.addWidget(self._title)
        details = QHBoxLayout()
        details.setSpacing(6)
        self._status = QLabel()
        self._status.setObjectName('miniStatus')
        self._progress = ElidedLabel()
        self._progress.setObjectName('miniProgress')
        details.addWidget(self._status)
        details.addWidget(self._progress, 1)
        heading.addLayout(details)
        header.addLayout(heading, 1)
        self._time = QLabel()
        self._time.setObjectName('miniProgress')
        header.addWidget(self._time)
        self._restore = self._button('主窗口', 'miniRestore')
        self._restore.setToolTip('返回主窗口 · F11')
        self._restore.clicked.connect(self.restore_requested)
        header.addWidget(self._restore)
        for label in (self._art, self._title, self._status, self._progress, self._time):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addLayout(header)
        self._timeline = QProgressBar()
        self._timeline.setObjectName('miniTimeline')
        self._timeline.setAccessibleName('迷你浮窗播放进度')
        self._timeline.setTextVisible(False)
        self._timeline.setRange(0, 1000)
        self._timeline.setFixedHeight(4)
        self._timeline.setValue(0)
        layout.addWidget(self._timeline)

        controls = QGridLayout()
        controls.setSpacing(8)
        self._choose = self._button('选曲', 'miniChoose')
        self._choose.setCheckable(True)
        self._choose.setToolTip('展开曲库')
        self._choose.setAccessibleName('展开曲库')
        self._choose.clicked.connect(self._set_picker_visible)
        self._action = self._button('播放', 'miniAction')
        self._stop = self._button('停止', 'miniStop')
        self._action.clicked.connect(self._request_action)
        self._stop.clicked.connect(self.stop_requested)
        self._previous = self._button('上一首', 'miniPrevious')
        self._next = self._button('下一首', 'miniNext')
        self._previous.clicked.connect(lambda: self.step_requested.emit(-1))
        self._next.clicked.connect(lambda: self.step_requested.emit(1))
        controls.setColumnStretch(0, 1)
        controls.setColumnStretch(4, 1)
        controls.addWidget(self._choose, 0, 0, Qt.AlignLeft)
        controls.addWidget(self._previous, 0, 1)
        self._action.setToolTip('播放 · Shift+F9')
        self._action.setMinimumWidth(84)
        controls.addWidget(self._action, 0, 2)
        controls.addWidget(self._next, 0, 3)
        controls.addWidget(self._stop, 0, 4, Qt.AlignRight)
        layout.addLayout(controls)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        opacity_label = QLabel('透明度')
        opacity_label.setObjectName('miniOpacityLabel')
        opacity_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._opacity_value = QLabel()
        self._opacity_value.setObjectName('miniOpacityValue')
        self._opacity_value.setMinimumWidth(self._opacity_value.fontMetrics().horizontalAdvance('65%'))
        self._opacity_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._opacity_value.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._opacity_slider = QSlider(Qt.Horizontal)
        self._opacity_slider.setObjectName('miniOpacity')
        self._opacity_slider.setAccessibleName('悬浮窗透明度')
        self._opacity_slider.setToolTip('向右拖动更透明')
        self._opacity_slider.setFocusPolicy(Qt.NoFocus)
        self._opacity_slider.setLayoutDirection(Qt.LeftToRight)
        self._opacity_slider.setRange(0, MAX_OPACITY - MIN_OPACITY)
        self._opacity_slider.valueChanged.connect(self._on_transparency_changed)
        footer.addWidget(opacity_label)
        footer.addWidget(self._opacity_slider, 1)
        footer.addWidget(self._opacity_value)
        layout.addLayout(footer)

        self._library = QListWidget()
        self._library.setObjectName('miniScoreList')
        self._library.setAccessibleName('曲库')
        self._library.setItemDelegate(_PickerDelegate(self._library))
        self._library.setFocusPolicy(Qt.NoFocus)
        self._library.verticalScrollBar().setFocusPolicy(Qt.NoFocus)
        self._library.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._library.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._library.setTextElideMode(Qt.ElideRight)
        self._library.itemClicked.connect(self._on_score_clicked)
        self._library.hide()
        layout.addWidget(self._library)

        self.apply_theme(LIGHT)
        self.set_snapshot('', '空闲', '就绪', can_select=False,
                          can_play=False, can_pause=False, can_stop=False, state='idle')
        self.set_opacity(DEFAULT_OPACITY)

    def apply_theme(self, colors: Colors) -> None:
        self._colors = colors
        self.setPalette(palette(colors))
        self.setStyleSheet(stylesheet(colors))
        self._status.setStyleSheet(f'color: {colors.state(self._state)};')
        self._restore.setIcon(symbol('restore', colors.secondary))
        self._choose.setIcon(symbol('list', colors.accent, colors.secondary))
        self._previous.setIcon(symbol('previous', colors.text, colors.secondary))
        self._next.setIcon(symbol('next', colors.text, colors.secondary))
        self._stop.setIcon(symbol('stop', colors.danger, colors.secondary))
        self._update_action_icon()
        for row in range(self._library.count()):
            item = self._library.item(row)
            if item.data(Qt.UserRole) is None:
                self._style_group(item)

    def _update_action_icon(self):
        icon = 'pause' if self._pause_action and self._state != 'paused' else 'play'
        self._action.setIcon(symbol(icon, self._colors.on_accent, self._colors.secondary))

    def _style_group(self, item):
        item.setForeground(QBrush(QColor(self._colors.text)))
        item.setBackground(QBrush(QColor(self._colors.fill)))

    def set_step_enabled(self, enabled: bool) -> None:
        self._previous.setEnabled(enabled)
        self._next.setEnabled(enabled)

    def set_clock(self, elapsed: str, duration: str, fraction: float) -> None:
        self._timeline.setValue(round(fraction * self._timeline.maximum()))
        self._time.setText(f'{elapsed} / {duration}')

    @staticmethod
    def _button(label: str, name: str) -> QPushButton:
        button = QPushButton(label)
        button.setObjectName(name)
        button.setAccessibleName(label)
        button.setToolTip('急停 · Shift+F8' if name == 'miniStop' else label)
        if name in ('miniRestore', 'miniPrevious', 'miniNext', 'miniStop'):
            button.setText('')
            button.setProperty('transport', True)
            button.setFixedSize(34, 34)
            button.setIconSize(QSize(20, 20))
        button.setFocusPolicy(Qt.NoFocus)
        return button

    def set_snapshot(self, title: str, status: str, progress: str, *, can_select: bool,
                     can_play: bool, can_pause: bool, can_stop: bool,
                     state: str, dry_run: bool = True) -> None:
        if self._art_title != title:
            self._art.setPixmap(cover(title))
            self._art_title = title
        self._title.set_full_text(title or '未选曲谱')
        status_text = {'paused': '已暂停', 'waiting_game': '等前台', 'countdown': '准备中',
                       'idle': '仅测试' if dry_run else '实奏'}.get(state, status)
        self._status.setText(status_text)
        if self._state != state:
            self._state = state
            self._status.setStyleSheet(f'color: {self._colors.state(state)};')
        if state in ('playing', 'paused'):
            self._progress.set_full_text(progress.partition(' · ')[0])
            self._progress.setAccessibleName(progress)
        else:
            self._progress.set_full_text('就绪' if progress == '音符密度' else progress)
        self._choose.setEnabled(can_select)
        if not can_select and not self._library.isHidden():
            self._set_picker_visible(False)
        self._stop.setEnabled(can_stop)
        self._pause_action = can_pause
        self._action.setEnabled(can_play or can_pause)
        action_text = '播放'
        if can_pause:
            action_text = '继续' if state == 'paused' else '暂停'
        if action_text != self._action.text():
            self._action.setText(action_text)
            self._action.setAccessibleName(action_text)
            self._action.setToolTip(action_text + ' · Shift+F10' if can_pause else '播放 · Shift+F9')
            self._update_action_icon()

    def set_library(self, titles: list[str], selected_row: int, *,
                    group_rows: dict[int, str] | None = None, can_toggle_groups: bool = False,
                    preserve_scroll: bool = False) -> None:
        scroll_bar = self._library.verticalScrollBar()
        scroll_position = scroll_bar.value() if preserve_scroll else None
        groups = group_rows or {}
        signature = (tuple(titles), tuple(sorted(groups.items())), can_toggle_groups)
        if signature != self._library_signature:
            self._library_signature = signature
            self._library_titles = titles.copy()
            self._library.clear()
            artist = ''
            for row, title in enumerate(titles):
                item = QListWidgetItem(title)
                if row in groups:
                    artist = groups[row]
                    item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
                    if can_toggle_groups:
                        item.setData(Qt.UserRole + 1, groups[row])
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    self._style_group(item)
                else:
                    item.setData(Qt.UserRole, row)
                    item.setData(Qt.UserRole + 2, artist)
                    item.setToolTip(title.strip())
                self._library.addItem(item)
            if titles:
                self._library.ensurePolished()
                row_height = self._library.sizeHintForRow(0)
                self._library.setFixedHeight(min(204, row_height * min(5, len(titles)) + 2 * self._library.frameWidth()))
        selected_item = self._library.item(selected_row) if 0 <= selected_row < len(titles) else None
        if selected_item is not None and selected_item.data(Qt.UserRole) is None:
            selected_item = next(
                (self._library.item(row) for row in range(self._library.count())
                 if self._library.item(row).data(Qt.UserRole) is not None),
                None,
            )
        self._library.setCurrentItem(selected_item)
        if scroll_position is not None:
            self._library.doItemsLayout()
            scroll_bar.setValue(scroll_position)

    def _set_picker_visible(self, visible: bool) -> None:
        if visible and self._library.isHidden():
            self._anchor = self.pos()
        self._choose.setChecked(visible)
        self._choose.setText('收起' if visible else '选曲')
        self._choose.setToolTip('收起曲库' if visible else '展开曲库')
        self._choose.setAccessibleName(self._choose.toolTip())
        self._library.setVisible(visible)
        # A hidden frame does not propagate its smaller size hint until the next show.
        # Recompute both layouts now so closing the picker also restores the anchor.
        self._library.parentWidget().layout().activate()
        self.layout().invalidate()
        self.layout().activate()
        self.adjustSize()
        if not visible and self._anchor is not None:
            screen = QGuiApplication.screenAt(self._anchor) or self.screen()
            if screen is not None:
                self._move_onto_screen(self._anchor, screen)
            self._anchor = None
        if visible:
            if self._library.currentItem() is not None:
                self._library.scrollToItem(self._library.currentItem())
            screen = self.screen()
            if screen is not None:
                self._move_onto_screen(self.pos(), screen)

    def _on_score_clicked(self, item: QListWidgetItem) -> None:
        row = item.data(Qt.UserRole)
        if row is None:
            artist = item.data(Qt.UserRole + 1)
            if artist is not None:
                self.group_toggled.emit(artist)
            return
        self._set_picker_visible(False)
        self.score_selected.emit(int(row))

    def set_opacity(self, percent: int) -> None:
        value = min(MAX_OPACITY, max(MIN_OPACITY, int(percent)))
        transparency = MAX_OPACITY - value
        with QSignalBlocker(self._opacity_slider):
            self._opacity_slider.setValue(transparency)
        self._opacity_value.setText(f'{transparency}%')
        self.setWindowOpacity(value / 100)

    def _on_transparency_changed(self, percent: int) -> None:
        opacity = MAX_OPACITY - percent
        self.set_opacity(opacity)
        self.opacity_changed.emit(opacity)

    def _request_action(self) -> None:
        if self._pause_action:
            self.pause_requested.emit()
        else:
            self.play_requested.emit()

    def collapsed_position(self) -> QPoint:
        return self._anchor if self._anchor is not None else self.pos()

    def place(self, saved: QPoint | None, fallback: QPoint) -> None:
        self.adjustSize()
        self._drag_offset = None
        if saved is not None:
            screen = QGuiApplication.screenAt(saved)
            if screen is not None:
                self._move_onto_screen(saved, screen)
                return

        screen = QGuiApplication.screenAt(fallback) or QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            position = QPoint(area.x() + area.width() - self.width() - 16, area.top() + 16)
            self._move_onto_screen(position, screen)

    def _move_onto_screen(self, position: QPoint, screen: QScreen) -> None:
        area = screen.availableGeometry()
        max_x = max(area.left(), area.x() + area.width() - self.width())
        max_y = max(area.top(), area.y() + area.height() - self.height())
        x = min(max_x, max(area.left(), position.x()))
        y = min(max_y, max(area.top(), position.y()))
        self.move(x, y)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_offset = global_pos(event) - self.pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self._anchor = None
            anchor = global_pos(event)
            screen = QGuiApplication.screenAt(anchor) or self.screen()
            if screen is not None:
                self._move_onto_screen(anchor - self._drag_offset, screen)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        event.accept()
        self.restore_requested.emit()

    def hideEvent(self, event: QHideEvent) -> None:
        if not self._library.isHidden():
            self._set_picker_visible(False)
        super().hideEvent(event)
