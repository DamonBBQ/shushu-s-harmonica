"""Capture the running Qt widgets for the README without touching user settings."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ.setdefault('QT_SCALE_FACTOR', '1.5')

from ui import main_window
from ui.audio_import import AudioImport
from ui.qt import QApplication, QAbstractItemView, QSettings, QStandardPaths, QTimer
from ui.studio import Studio


def settle(ready=lambda: True, timeout=10):
    end = time.monotonic() + timeout
    while not ready():
        if time.monotonic() > end:
            raise TimeoutError('Qt did not reach the requested state')
        QApplication.processEvents()
        time.sleep(.01)
    for _ in range(4):
        QApplication.processEvents()


def show_group(view):
    row = max(0, view.currentRow() - 1)
    view.scrollToItem(view.item(row), QAbstractItemView.PositionAtTop)


def capture(window, output, check_updates):
    def save(widget, name):
        settle()
        target = output / f'{name}.png'
        if not widget.grab().save(str(target)):
            raise OSError(target)
        print(target, widget.width(), widget.height(), flush=True)

    def select(pattern):
        path = next(main_window.SCORES_DIR.glob(pattern))
        window._refresh_scores(path, reveal=True)
        settle(lambda: window._plan and window._selected_path() == path)
        show_group(window.list_scores)
        return path

    window.resize(1100, 740)
    window.show()
    window._favorites.update(main_window._favorite_key(path)
                             for path in main_window.SCORES_DIR.glob('*周杰伦*')
                             if any(name in path.stem for name in ('七里香', '彩虹', '晴天')))
    select('*七里香*')
    mini = window._mini
    for mode in ('light', 'dark'):
        window.combo_theme.setCurrentIndex(window.combo_theme.findData(mode))
        window.btn_mini.setFocus()
        save(window, 'main-' + mode)
        window.btn_mini.click()
        save(mini, 'mini-' + mode)
        mini._choose.click()
        settle()
        show_group(mini._library)
        save(mini, 'picker-' + mode)
        mini.restore_requested.emit()
        settle()

    window.resize(800, 540)
    settle()
    show_group(window.list_scores)
    save(window, 'compact')
    window.resize(1100, 740)
    window.chk_dry.setChecked(True)
    window.btn_play.click()
    settle(lambda: window._state == 'playing' and window._player.elapsed_seconds >= 8, timeout=20)
    window.btn_mini.click()
    save(mini, 'mini-playing')
    mini._action.click()
    settle(lambda: window._state == 'paused')
    mini._stop.click()
    settle(lambda: window._state == 'idle')
    mini.restore_requested.emit()

    window.combo_theme.setCurrentIndex(window.combo_theme.findData('light'))
    path = select('千本樱*')
    studio = Studio(window, path, window._plan[0], window._arrangement, 100, 0, True)
    studio.show()
    studio.optimize.click()
    save(studio, 'studio')
    studio.reject()
    convert = AudioImport(window, Path('钢琴弹唱.wav'))
    convert.show()
    save(convert, 'audio-import')
    convert.reject()

    def capture_midi():
        dialog = QApplication.activeModalWidget()
        try:
            save(dialog, 'midi-analysis')
        finally:
            dialog.reject()

    QTimer.singleShot(100, capture_midi)
    window.btn_midi_adapt.click()
    if check_updates:
        center = window._updates
        center.show_center()
        settle(lambda: center.job is None, timeout=90)
        if not center.report.success:
            raise RuntimeError(center.report.app_error or center.report.score_error)
        save(center, 'update-center')
        center.reject()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-updates', action='store_true', help='Query GitHub to capture the update center')
    parser.add_argument('--output', type=Path, default=ROOT / 'docs' / 'images')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory() as temp:
        settings = QSettings(str(Path(temp) / 'capture.ini'), QSettings.IniFormat)
        with patch.object(main_window, 'QSettings', return_value=settings), \
                patch.object(QStandardPaths, 'writableLocation', return_value=temp), \
                patch.object(main_window.GlobalHotkeys, 'start'):
            window = main_window.MainWindow()
            try:
                capture(window, args.output, args.check_updates)
            finally:
                window.close()
                settle(lambda: not window.isVisible() and not window._mini.isVisible())


if __name__ == '__main__':
    main()
