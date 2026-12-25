import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import Mock, patch

import mido

from ui.qt import QPoint, QSettings, Qt
from ui.qt import QColor, QPalette
from ui.qt import QT5
if QT5:
    from PySide2.QtTest import QTest
else:
    from PySide6.QtTest import QTest
from ui.qt import QApplication, QListWidget, QMessageBox, QPushButton, QSlider

from core.app_updater import ApplicationRelease, ApplicationUpdater, PreparedUpdate
from core.engine import PlaybackOptions
from core.input_backend import DryRunBackend
from core.midi_preprocess import MidiPreprocessOptions
from core.updater import RemoteScore, UpdateCheck, UpdateError, git_blob_sha
from ui import main_window


class MiniWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.scores_dir = root
        (root / 'a.txt').write_text('TITLE=第一首\nBPM=60\n1-- 2', encoding='utf-8')
        (root / 'b.txt').write_text('TITLE=第二首\nBPM=60\n3-- 4', encoding='utf-8')
        (root / 'c.txt').write_text('TITLE=第三首\nBPM=60\n5-- 6', encoding='utf-8')
        self.settings_path = str(root / 'settings.ini')
        context = patch.multiple(main_window, SCORES_DIR=root, QSettings=self.make_settings)
        context.start()
        self.addCleanup(context.stop)
        appdata_patch = patch.object(
            main_window.QStandardPaths, 'writableLocation',
            return_value=str(root / 'appdata'),
        )
        appdata_patch.start()
        self.addCleanup(appdata_patch.stop)
        hotkey_start = patch.object(main_window.GlobalHotkeys, 'start')
        hotkey_start.start()
        self.addCleanup(hotkey_start.stop)
        self.window = self.open_window()

    def make_settings(self, *_):
        return QSettings(self.settings_path, QSettings.IniFormat)

    def open_window(self):
        window = main_window.MainWindow()
        self.addCleanup(self.close_window, window)
        window.show()
        self.wait_for(window.btn_play.isEnabled)
        return window

    def close_window(self, window):
        window.close()
        self.wait_for(lambda: not window.isVisible() and not window._mini.isVisible())

    def wait_for(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail('Timed out waiting for the Qt window to update')
            self.app.processEvents()
            time.sleep(0.005)

    def test_studio_draft_and_song_preferences(self):
        from ui.qt import QTimer
        from ui.studio import Studio
        w = self.window
        observed = []

        def edit():
            studio = self.app.activeModalWidget()
            if not isinstance(studio, Studio):
                return
            studio.optimize.click()
            studio.speed.setValue(85)
            studio.compare.click()
            observed.append(studio.source.currentData())
            studio.accept()

        QTimer.singleShot(0, edit)
        w.btn_studio.click()
        self.assertEqual(observed, ['melody'])
        self.assertEqual(w._arrangement.style, 'natural')
        self.assertTrue(w._arrangement.repair)
        self.assertEqual(w.slider_speed.value(), 85)
        self.assertIsNone(w._player)
        w.btn_next.click()
        self.wait_for(w.btn_studio.isEnabled)
        self.assertEqual(w._arrangement.style, 'score')
        w.btn_previous.click()
        self.wait_for(w.btn_studio.isEnabled)
        self.assertEqual(w._arrangement.style, 'natural')
        dialog = Studio(w, w._selected_path(), w._plan[0], w._arrangement, 85, 0, True)
        dialog.style.setCurrentIndex(0)
        dialog.reject()
        self.assertEqual(w._arrangement.style, 'natural')

    def test_local_audio_import_keeps_existing_file(self):
        import numpy as np
        import soundfile as sf
        from ui.qt import QTimer
        from ui.audio_import import AudioImport
        window = self.window
        audio = self.scores_dir / '试奏.wav'
        sf.write(audio, .5*np.sin(2*np.pi*440*np.arange(44100)/44100), 44100)
        existing = audio.with_name('试奏（转谱）.mid')
        existing.write_bytes(b'preserved')
        messages = []

        def convert():
            dialog = self.app.activeModalWidget()
            if not isinstance(dialog, AudioImport):
                return
            dialog.mode.setCurrentIndex(dialog.mode.findData(False))
            dialog.start.click()

            def finish():
                messages.append(dialog.status.text())
                if dialog.save.isEnabled():
                    dialog.save.click()
                else:
                    dialog.reject()

            dialog.worker.finished.connect(finish)

        QTimer.singleShot(0, convert)
        window._import_scores([audio])
        self.assertTrue(messages)
        self.assertEqual(existing.read_bytes(), b'preserved')
        self.assertEqual(window._selected_path().name, '试奏（转谱） 2.mid')
        self.wait_for(lambda: window._plan and window._plan[0].midi_analysis)
        self.assertEqual(window._plan[1][0].pitch, 69)
        self.wait_for(lambda: not window._reading and not window._preprocess_queue.unfinished_tasks)

    @staticmethod
    def write_midi(path, variation=0):
        midi = mido.MidiFile(type=1, ticks_per_beat=1000)
        piano = midi.add_track()
        melody = midi.add_track()
        piano.append(mido.MetaMessage('track_name', name='Piano accompaniment'))
        piano.append(mido.Message('program_change', program=0))
        melody.append(mido.MetaMessage('track_name', name='Lead melody'))
        melody.append(mido.Message('program_change', program=73))
        for index, pitch in enumerate((72, 74, 76, 79, 81, 79, 76, 74)):
            start = index * 400
            piano.extend((
                mido.Message('note_on', note=pitch - 12 + variation, time=400 if index else 0),
                mido.Message('note_off', note=pitch - 12 + variation, time=300),
            ))
            melody.extend((
                mido.Message('note_on', note=pitch + variation, time=400 if index else 0),
                mido.Message('note_off', note=pitch + variation, time=320),
            ))
        midi.save(path)

    def write_score(self, name: str) -> Path:
        path = self.scores_dir / name
        path.write_text(f'TITLE={path.stem}\nBPM=60\n1-- 2', encoding='utf-8')
        return path

    def choose_song(self, row):
        mini = self.window._mini
        mini.findChild(QPushButton, 'miniChoose').click()
        library = mini.findChild(QListWidget, 'miniScoreList')
        self.assertTrue(library.isVisible())
        self.assertEqual(library.focusPolicy(), Qt.NoFocus)
        item = library.item(row)
        QTest.mouseClick(library.viewport(), Qt.LeftButton, pos=library.visualItemRect(item).center())
        self.assertFalse(library.isVisible())

    def test_theme_persists_and_is_applied_to_main_mini_and_chart(self):
        from ui.theme import DARK, LIGHT
        w = self.window
        selected = w._selected_path()
        self.assertEqual(w.combo_theme.currentData(), 'system')
        for mode, colors in (('light', LIGHT), ('dark', DARK)):
            w.combo_theme.setCurrentIndex(w.combo_theme.findData(mode))
            self.app.processEvents()
            self.assertEqual(w._selected_path(), selected)
            self.assertEqual(w._colors, colors)
            self.assertEqual(w._mini._colors, colors)
            self.assertEqual(w.track_progress.colors, colors)
            self.assertEqual(w._score_delegate.colors, colors)
            self.assertEqual(w.edit_score_search.palette().color(QPalette.PlaceholderText),
                             QColor(colors.secondary))
            self.assertEqual(w._settings.value('appearance/theme'), mode)
        self.assertEqual(self.open_window().combo_theme.currentData(), 'dark')

    def test_layout_and_type_at_small_window_size(self):
        w = self.window
        w.resize(852, 630)
        w.btn_mini.click()
        w._mini._choose.click()
        self.app.processEvents()
        for control in (w.list_scores, w.btn_play, w.spin_transpose, w._mini._action, w._mini._library):
            self.assertGreaterEqual(control.font().pixelSize(), 16)
        for label in (w.lbl_library_summary, w.lbl_info, w.lbl_elapsed, w._mini._progress):
            self.assertGreaterEqual(label.font().pixelSize(), 12)
        buttons = (w._mini._choose, w._mini._previous, w._mini._action, w._mini._next, w._mini._stop)
        for button in buttons:
            self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text()))
            self.assertTrue(w._mini.rect().contains(button.geometry()))
        w._mini.restore_requested.emit()
        self.app.processEvents()
        self.assertGreaterEqual(w.btn_play.height(), 40)
        self.assertGreaterEqual(w.track_progress.height(), 44)
        self.assertGreaterEqual(w.list_scores.height(), 126)
        self.assertEqual(w.list_scores.font().pixelSize(), 16)
        self.assertFalse(w.list_scores.alternatingRowColors())

    def test_picker_releases_space_and_returns_to_bottom_anchor(self):
        w = self.window
        w.btn_mini.click()
        mini = w._mini
        self.app.processEvents()
        collapsed_height = mini.height()
        area = mini.screen().availableGeometry()
        anchor = QPoint(area.x() + 12, area.bottom() - collapsed_height - 5)
        mini.move(anchor)
        for restore in (False, True):
            mini._choose.click()
            self.app.processEvents()
            self.assertGreater(mini.height(), collapsed_height)
            self.assertLessEqual(mini.geometry().bottom(), area.bottom())
            self.assertEqual(mini.collapsed_position(), anchor)
            if restore:
                mini._restore.click()
                self.app.processEvents()
                w.btn_mini.click()
            else:
                mini._choose.click()
            self.app.processEvents()
            self.assertTrue(mini._library.isHidden())
            self.assertEqual(mini.height(), collapsed_height)
            self.assertEqual(mini.pos(), anchor)

    def test_player_transport_and_pitch_steps(self):
        w = self.window
        w.btn_raise.click()
        self.assertEqual(w.spin_transpose.value(), 1)
        w.spin_transpose.setValue(12)
        self.assertFalse(w.btn_raise.isEnabled())
        w.btn_lower.click()
        self.assertEqual(w.spin_transpose.value(), 11)
        w.btn_reset.click()
        self.assertEqual(w.spin_transpose.value(), 0)
        for state in ('countdown', 'playing', 'paused', 'waiting_game', 'idle'):
            w._on_state(state)
            self.app.processEvents()
            paused = state == 'paused'
            self.assertEqual(w.btn_pause.isVisible(), state in ('paused', 'playing', 'waiting_game'))
            self.assertEqual(w.btn_play.isVisible(), not w.btn_pause.isVisible())
            self.assertEqual(w.btn_pause.accessibleName(), '继续' if paused else '暂停')
            self.assertEqual(w.btn_stop.isEnabled(), state != 'idle')
            self.assertEqual(w.btn_raise.isEnabled(), state == 'idle')
            self.assertEqual(w.btn_lower.isEnabled(), state == 'idle')
            self.assertFalse(w._mini._action.icon().isNull())

    def test_caption_keeps_original_file_searchable_and_picker_selectable(self):
        w = self.window
        path = self.write_score('【FF14】七里香 - 周杰伦.txt')
        self.write_score('晴天 - 周杰伦.txt')
        self.write_score('安静{周杰伦}.txt')
        w.edit_score_search.setText('【FF14】')
        self.wait_for(lambda: w._selected_path() == path and w._plan is not None)
        self.assertEqual(w.lbl_track.accessibleName(), '七里香')
        self.assertIn('周杰伦', w.lbl_artist.accessibleName())
        self.assertEqual(w.lbl_track.toolTip(), path.name)
        self.assertIn(path.stem, w.list_scores.currentItem().text())
        for mode in ('dark', 'light'):
            w.combo_theme.setCurrentIndex(w.combo_theme.findData(mode))
            self.assertFalse(w.grab().isNull())
            w.btn_mini.click()
            w._mini._choose.click()
            self.app.processEvents()
            self.assertFalse(w._mini.grab().isNull())
            self.assertEqual(w._mini._title.accessibleName(), '七里香')
            self.assertEqual(w._mini._library.currentRow(), w.list_scores.currentRow())
            w._mini._restore.click()

    def test_navigation_stays_in_filter_and_skips_group_headers(self):
        w = self.window
        paths = [self.write_score(f'{n} - 周杰伦.txt') for n in ('一', '二', '三')]
        w.edit_score_search.setText('周杰伦')
        self.assertEqual(w.list_scores.count(), 4)
        w.btn_previous.click()
        self.assertEqual(w.list_scores.currentRow(), 3)
        self.assertIn(w._selected_path(), paths)
        w.btn_mini.click()
        w._mini._next.click()
        self.assertEqual(w.list_scores.currentRow(), 1)
        self.assertIsNone(w._player)
        w._mini.restore_requested.emit()
        w.edit_score_search.setText('一 - 周杰伦')
        self.assertFalse(w.btn_previous.isEnabled())
        self.assertFalse(w._mini._next.isEnabled())
        self.wait_for(lambda: not w._reading)

    def test_reset_updates_chart_and_only_resets_current_song(self):
        w = self.window
        w.slider_speed.setValue(200)
        self.assertEqual(w.track_progress.maximum(), 2000)
        self.assertEqual(w.lbl_duration.text(), '00:02')
        w.btn_next.click()
        self.wait_for(w.btn_play.isEnabled)
        w.spin_transpose.setValue(5)
        w.slider_speed.setValue(50)
        w.btn_reset.click()
        self.assertEqual(w.spin_transpose.value(), 0)
        self.assertEqual(w.slider_speed.value(), 100)
        self.assertEqual(w.track_progress.maximum(), 4000)
        w.btn_previous.click()
        self.assertEqual(w.slider_speed.value(), 200)

    def test_time_axis_preserves_silence_and_survives_large_midi_rests(self):
        w = self.window
        notes = w._plan[1]
        chart = w.track_progress
        chart.set_score(notes, 8, 1)
        self.assertEqual(chart.bins, [1, 0, 0, 1, 0, 0, 0, 0])
        chart.set_elapsed(4)
        self.assertEqual(chart.value(), 4000)
        self.assertEqual(chart.maximum(), 8000)
        chart.set_score(notes, 4_000_000, 1)
        chart.set_elapsed(2_000_000)
        self.assertAlmostEqual(chart.value() / chart.maximum(), .5)

    def test_import_from_favorites_reveals_new_track_even_in_collapsed_group(self):
        w = self.window
        for n in ('一', '二', '三'):
            self.write_score(f'{n} - 周杰伦.txt')
        w._refresh_scores()
        w._toggle_group('周杰伦')
        w.library_tabs.setCurrentIndex(1)
        with TemporaryDirectory() as other:
            score = Path(other) / '四 - 周杰伦.txt'
            score.write_text('1 2 3', encoding='utf-8')
            w._import_scores([score])
        self.wait_for(w.btn_play.isEnabled)
        self.assertFalse(w._favorites_only)
        self.assertNotIn('周杰伦', w._collapsed_groups)
        self.assertEqual(w._selected_path().name, score.name)
        self.wait_for(lambda: not w._reading)

    def test_reimport_deleted_bundled_song_as_local_and_preserve_on_update(self):
        w = self.window
        manifest = self.scores_dir / '.git-scores.json'
        manifest.write_text('{"version":1, "scores":["a.txt","b.txt"]}', encoding='utf-8')
        w._refresh_scores()
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            w.btn_delete.click()
        with TemporaryDirectory() as other:
            song = Path(other) / 'a.txt'
            song.write_text('TITLE=我的版本\n1 2 3', encoding='utf-8')
            w._import_scores([song])
        self.wait_for(lambda: w.btn_play.isEnabled() and not w._reading)
        self.assertEqual(w.lbl_track.text(), '我的版本')
        self.assertEqual(w._score_source(w._selected_path()), 'local')
        self.assertEqual(json.loads(manifest.read_text(encoding='utf-8'))['scores'], ['b.txt'])

    def test_pending_double_click_requires_same_song_and_can_be_cancelled(self):
        w = self.window
        with patch.object(w, '_read_score'), patch.object(w, '_start_play') as start:
            w.list_scores.setCurrentRow(1)
            key = w._score_request
            w._on_score_double_clicked(w.list_scores.currentItem())
            w._dispatch_hotkey(main_window.HOTKEY_EMERGENCY)
            w._on_score_read(key, main_window.load_score(key[0]), None)
            start.assert_not_called()
            w.list_scores.setCurrentRow(2)
            key = w._score_request
            w._on_score_double_clicked(w.list_scores.currentItem())
            w.list_scores.setCurrentRow(0)
            w._on_score_read(key, main_window.load_score(key[0]), None)
            start.assert_not_called()
            self.assertEqual(w.lbl_track.text(), '第一首')
            fourth = self.write_score('fourth.txt')
            w._refresh_scores(fourth)
            key = w._score_request
            w._on_score_double_clicked(w.list_scores.currentItem())
            w._on_score_read(key, main_window.load_score(key[0]), None)
            start.assert_called_once()

    def test_emergency_cancels_start_queued_by_hotkey_thread(self):
        w = self.window

        def send_shortcuts():
            w._dispatch_hotkey(main_window.HOTKEY_START_STOP)
            w._dispatch_hotkey(main_window.HOTKEY_EMERGENCY)

        worker = Thread(target=send_shortcuts)
        worker.start()
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        self.app.processEvents()
        self.assertIsNone(w._player)
        self.assertEqual(w._state, 'idle')

    def test_group_headers_do_not_steal_current_song_on_click_or_arrow_keys(self):
        w = self.window
        for name in ('一', '二', '三'):
            self.write_score(f'{name} - 周杰伦.txt')
        w._refresh_scores()
        library = w.list_scores
        library.setCurrentRow(2)
        self.wait_for(w.btn_play.isEnabled)
        header = library.item(3)
        self.assertIsNotNone(header.data(main_window._SCORE_GROUP_ROLE))
        for _ in range(2):
            QTest.mouseClick(library.viewport(), Qt.LeftButton, pos=library.visualItemRect(library.item(3)).center())
            self.assertEqual(library.currentRow(), 2)
        library.setFocus()
        QTest.keyClick(library, Qt.Key_Down)
        self.assertEqual(library.currentRow(), 4)
        QTest.keyClick(library, Qt.Key_Up)
        self.assertEqual(library.currentRow(), 2)
        self.wait_for(lambda: not w._reading)

    def test_compact_layout_hides_shortcut_line_and_restores_it_on_resize(self):
        w = self.window
        for width, height, compact in [(1100, 740, False), (800, 540, True), (1100, 740, False)]:
            w.resize(width, height)
            self.app.processEvents()
            self.assertEqual(w._compact, compact)
            self.assertEqual(w._key_hint.isHidden(), compact)
            self.assertEqual(w.list_scores.font().pixelSize(), 16)
            self.assertTrue(w.btn_play.isVisible())
            self.assertGreaterEqual(w.btn_play.height(), 40)
            self.assertGreaterEqual(w.track_progress.height(), 44)
            self.assertIn('Shift+F8', w.btn_stop.toolTip())
            self.assertEqual(w.lbl_track.text(), '第一首')

    def test_clear_empty_filters_restores_all_sources_and_tabs(self):
        w = self.window
        w.combo_score_source.setCurrentIndex(1)
        w.edit_score_search.setText('没有这首歌')
        w.library_tabs.setCurrentWidget(w.tab_favorites)
        self.app.processEvents()
        self.assertTrue(w.btn_clear_filters.isVisible())
        w.btn_clear_filters.click()
        self.app.processEvents()
        self.assertFalse(w.btn_clear_filters.isVisible())
        self.assertFalse(w.lbl_empty.isVisible())
        self.assertFalse(w._favorites_only)
        self.assertEqual(w.combo_score_source.currentData(), 'all')
        self.assertEqual(w.edit_score_search.text(), '')
        self.assertEqual(w.list_scores.count(), 3)
        self.assertTrue(w.btn_play.isEnabled())

    def test_fast_selection_limits_readers_and_replaces_obsolete_pending_request(self):
        w = self.window
        paths = [self.write_score(f'load-{index}.txt') for index in range(5)]
        w._refresh_scores()
        started = []
        release = Event()
        read = w._read_score

        def slow_read(key, options):
            started.append(key[0])
            release.wait(2)
            read(key, options)

        with patch.object(w, '_read_score', side_effect=slow_read):
            try:
                for path in paths:
                    w._refresh_scores(path)
                self.wait_for(lambda: len(started) >= 2)
                self.assertEqual(len(w._reading), 2)
                self.assertEqual(w._queued_read[0][0], paths[-1])
            finally:
                release.set()
            self.wait_for(lambda: not w._reading and w.btn_play.isEnabled())
        self.assertCountEqual(started, [paths[0], paths[1], paths[-1]])
        self.assertEqual(w.lbl_track.text(), paths[-1].stem)
        self.assertIsNone(w._queued_read)

    def test_countdown_and_time_progress_are_shared_with_mini(self):
        w = self.window
        w._player = Mock(active=True, countdown_remaining=3, elapsed_seconds=0)
        try:
            w._on_state('countdown')
            for second in (3, 2, 1):
                w._player.countdown_remaining = second
                w._refresh_clock()
                self.assertEqual(w.lbl_progress.text(), f'{second} 秒后开始')
                self.assertEqual(w._mini._progress.accessibleName(), w.lbl_progress.text())
                self.assertEqual(w._mini._timeline.value(), 0)
            w._player.elapsed_seconds = 2
            w._on_state('playing')
            self.assertEqual(w.track_progress.value(), 2000)
            self.assertEqual(w._mini._timeline.value(), 500)
            w._on_state('paused')
            w._player.elapsed_seconds = 3
            w._refresh_clock()
            self.assertEqual(w._mini._timeline.value(), 500)
            w._on_state('finished')
            self.assertEqual(w._mini._timeline.value(), 1000)
        finally:
            w._player = None
            w._on_state('idle')

    def test_delete_in_search_field_does_not_delete_music(self):
        w = self.window
        w.edit_score_search.setFocus()
        w.edit_score_search.setText('a')
        w.edit_score_search.setCursorPosition(0)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.No) as confirm:
            QTest.keyClick(w.edit_score_search, Qt.Key_Delete)
        confirm.assert_not_called()
        self.assertEqual(w.edit_score_search.text(), '')

    def test_switch_song_and_restore_opacity_and_position(self):
        mini = self.window._mini
        self.window.btn_mini.click()
        self.assertTrue(mini.isVisible())
        self.assertFalse(self.window.isVisible())
        self.assertTrue(mini.windowFlags() & Qt.WindowStaysOnTopHint)
        self.assertTrue(mini.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        self.assertTrue(mini.testAttribute(Qt.WA_ShowWithoutActivating))

        self.choose_song(2)
        self.wait_for(lambda: self.window.btn_play.isEnabled())
        self.assertEqual(self.window.list_scores.currentRow(), 2)
        self.assertEqual(self.window.lbl_track.text(), '第三首')

        slider = mini.findChild(QSlider, 'miniOpacity')
        self.assertEqual(slider.value(), 15)
        slider.setValue(42)
        self.assertEqual(self.window.slider_mini_opacity.value(), 58)
        self.window.slider_mini_opacity.setValue(72)
        self.assertEqual(slider.value(), 28)
        self.assertAlmostEqual(mini.windowOpacity(), 0.72, delta=0.01)
        position = mini.screen().availableGeometry().topLeft() + QPoint(24, 24)
        mini.move(position)
        mini.restore_requested.emit()
        self.assertTrue(self.window.isVisible())
        self.close_window(self.window)

        reopened = self.open_window()
        reopened.btn_mini.click()
        self.assertEqual(reopened.slider_mini_opacity.value(), 72)
        self.assertEqual(reopened._mini.pos(), position)
        closed = []
        reopened.closed.connect(lambda: closed.append(True))
        self.close_window(reopened)
        self.assertEqual(len(closed), 1)

    def test_song_speed_and_transpose_are_remembered_per_song(self):
        window = self.window
        window.chk_auto_fit.setChecked(False)
        window.list_scores.setCurrentRow(0)
        window.slider_speed.setValue(80)
        window.spin_transpose.setValue(2)

        window.list_scores.setCurrentRow(1)
        self.assertEqual(window.slider_speed.value(), 100)
        self.assertEqual(window.spin_transpose.value(), 0)
        window.slider_speed.setValue(120)
        window.spin_transpose.setValue(-3)

        window.list_scores.setCurrentRow(0)
        self.assertEqual(window.slider_speed.value(), 80)
        self.assertEqual(window.spin_transpose.value(), 2)
        self.wait_for(lambda: window._plan is not None)
        self.assertEqual(window._plan[2], 2)

        self.close_window(window)
        reopened = self.open_window()
        self.assertEqual(reopened.slider_speed.value(), 80)
        self.assertEqual(reopened.spin_transpose.value(), 2)
        reopened.list_scores.setCurrentRow(1)
        self.assertEqual(reopened.slider_speed.value(), 120)
        self.assertEqual(reopened.spin_transpose.value(), -3)

    def test_song_preferences_do_not_transfer_between_local_and_git(self):
        window = self.window
        window.list_scores.setCurrentRow(0)
        window.slider_speed.setValue(80)

        manifest = self.scores_dir / '.git-scores.json'
        manifest.write_text(json.dumps({'version': 1, 'scores': ['a.txt']}), encoding='utf-8')
        window._refresh_scores()
        self.assertEqual(window.slider_speed.value(), 100)

        window.slider_speed.setValue(120)
        manifest.write_text(json.dumps({'version': 1, 'scores': []}), encoding='utf-8')
        window._refresh_scores()
        self.assertEqual(window.slider_speed.value(), 80)

    def test_library_displays_and_filters_git_and_local_sources(self):
        window = self.window
        manifest = self.scores_dir / '.git-scores.json'
        manifest.write_text(json.dumps({'version': 1, 'scores': ['a.txt', 'b.txt']}), encoding='utf-8')
        window._refresh_scores()

        self.assertEqual(window.btn_add.text(), '新增歌曲…')
        self.assertEqual(window.list_scores.count(), 3)
        self.assertEqual(
            [window.list_scores.item(row).text() for row in range(3)],
            ['[Git] a', '[Git] b', '[本地] c'],
        )
        self.assertEqual(
            [window.list_scores.item(row).data(main_window._SCORE_SOURCE_ROLE) for row in range(3)],
            ['git', 'git', 'local'],
        )
        self.assertIn('Git 内置 2', window.lbl_library_summary.text())
        self.assertIn('本地 1', window.lbl_library_summary.text())
        mini_library = window._mini.findChild(QListWidget, 'miniScoreList')
        self.assertEqual(mini_library.item(2).text(), '[本地] c')

        window.combo_score_source.setCurrentIndex(2)
        self.assertEqual(window.list_scores.count(), 1)
        self.assertEqual(window._selected_path(), self.scores_dir / 'c.txt')
        window.edit_score_search.setText('c')
        self.assertEqual(window.list_scores.count(), 1)
        window.edit_score_search.setText('不存在')
        self.assertEqual(window.list_scores.count(), 0)
        self.assertFalse(window.btn_delete.isEnabled())
        self.assertIn('当前筛选没有匹配曲目', window.lbl_info.text())

        window.edit_score_search.clear()
        window.combo_score_source.setCurrentIndex(0)
        self.assertEqual(window.list_scores.count(), 3)

    def test_artist_folder_groups_three_songs_and_filters_inside_it(self):
        window = self.window
        for name in ('七里香 - 周杰伦.txt', '晴天 - 周杰伦.txt', '安静{周杰伦}.txt'):
            self.write_score(name)
        window._refresh_scores()

        self.assertEqual(window.list_scores.count(), 7)
        header = window.list_scores.item(3)
        self.assertEqual(header.text(), '▾ 周杰伦（3 首）')
        self.assertEqual(header.data(main_window._SCORE_GROUP_ROLE), '周杰伦')
        self.assertFalse(header.flags() & Qt.ItemIsSelectable)
        self.assertIsNone(window._item_path(header))
        with patch.object(window, '_start_play') as start_play:
            window._on_score_double_clicked(header)
        start_play.assert_not_called()

        mini_library = window._mini.findChild(QListWidget, 'miniScoreList')
        self.assertEqual(mini_library.count(), 7)
        self.assertEqual(mini_library.item(3).text(), header.text())
        self.assertFalse(mini_library.item(3).flags() & Qt.ItemIsSelectable)
        target = Path(window.list_scores.item(4).data(Qt.UserRole))
        window.btn_mini.click()
        self.choose_song(4)
        self.wait_for(lambda: window._selected_path() == target and window.btn_play.isEnabled())

        window.edit_score_search.setText('周杰伦')
        self.assertEqual(window.list_scores.count(), 4)
        self.assertEqual(window.list_scores.item(0).data(main_window._SCORE_GROUP_ROLE), '周杰伦')
        self.assertEqual(mini_library.count(), 4)
        window.edit_score_search.setText('晴天')
        self.assertEqual(window.list_scores.count(), 2)
        self.assertEqual(window.list_scores.item(0).text(), '周杰伦（1/3 首）')
        self.assertEqual(mini_library.item(0).text(), '周杰伦（1/3 首）')
        self.assertEqual(window._selected_path(), self.scores_dir / '晴天 - 周杰伦.txt')

    def test_artist_folder_disappears_after_deleting_below_threshold(self):
        window = self.window
        paths = [
            self.write_score(name)
            for name in ('七里香 - 周杰伦.txt', '晴天 - 周杰伦.txt', '安静{周杰伦}.txt')
        ]
        window._refresh_scores()
        window.list_scores.setCurrentItem(window.list_scores.item(4))
        self.wait_for(lambda: window._plan is not None and not window._score_loading)

        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            window.btn_delete.click()

        self.assertFalse(paths[0].exists())
        self.assertEqual(window.list_scores.count(), 5)
        self.assertFalse(any(
            window.list_scores.item(row).data(main_window._SCORE_GROUP_ROLE) is not None
            for row in range(window.list_scores.count())
        ))
        mini_library = window._mini.findChild(QListWidget, 'miniScoreList')
        self.assertEqual(mini_library.count(), 5)
        self.assertTrue(all(
            mini_library.item(row).data(Qt.UserRole) is not None
            for row in range(mini_library.count())
        ))

    def test_importing_third_song_creates_artist_folder_and_selects_new_path(self):
        window = self.window
        self.write_score('七里香 - 周杰伦.txt')
        self.write_score('晴天 - 周杰伦.txt')
        window._refresh_scores()
        self.assertFalse(any(
            window.list_scores.item(row).data(main_window._SCORE_GROUP_ROLE) is not None
            for row in range(window.list_scores.count())
        ))

        incoming = self.scores_dir / 'incoming'
        incoming.mkdir()
        source = incoming / '安静{周杰伦}.txt'
        source.write_text('TITLE=安静\nBPM=60\n1-- 2', encoding='utf-8')
        window._import_scores([source])

        destination = self.scores_dir / source.name
        self.assertEqual(window._selected_path(), destination)
        self.assertEqual(window.list_scores.currentItem().data(Qt.UserRole), str(destination))
        self.assertEqual(window.list_scores.count(), 7)
        self.assertEqual(window.list_scores.item(3).text(), '▾ 周杰伦（3 首）')
        mini_library = window._mini.findChild(QListWidget, 'miniScoreList')
        self.assertEqual(mini_library.count(), 7)
        self.assertEqual(mini_library.currentRow(), window.list_scores.currentRow())

    def test_group_header_collapses_and_expands_songs(self):
        window = self.window
        for name in ('七里香 - 周杰伦.txt', '晴天 - 周杰伦.txt', '安静{周杰伦}.txt'):
            self.write_score(name)
        window._refresh_scores()

        header = next(
            window.list_scores.item(row)
            for row in range(window.list_scores.count())
            if window.list_scores.item(row).data(main_window._SCORE_GROUP_ROLE) == '周杰伦')
        window._on_score_clicked(header)
        self.assertEqual(window.list_scores.count(), 4)
        collapsed_header = window.list_scores.item(3)
        self.assertTrue(collapsed_header.text().startswith('▸'))
        self.assertIn('周杰伦', window._collapsed_groups)

        window._on_score_clicked(collapsed_header)
        self.assertEqual(window.list_scores.count(), 7)
        expanded_header = window.list_scores.item(3)
        self.assertTrue(expanded_header.text().startswith('▾'))
        self.assertNotIn('周杰伦', window._collapsed_groups)

    def test_favorites_tab_expands_collapsed_artist_group(self):
        window = self.window
        for name in ('七里香 - 周杰伦.txt', '晴天 - 周杰伦.txt', '安静{周杰伦}.txt'):
            self.write_score(name)
        window._refresh_scores()
        target = self.scores_dir / '晴天 - 周杰伦.txt'
        window._toggle_favorite(str(target))
        header = next(
            window.list_scores.item(row)
            for row in range(window.list_scores.count())
            if window.list_scores.item(row).data(main_window._SCORE_GROUP_ROLE) == '周杰伦')
        window._on_score_clicked(header)
        self.assertIn('周杰伦', window._collapsed_groups)

        window.library_tabs.setCurrentIndex(1)
        self.assertTrue(window.list_scores.isVisible())
        self.assertEqual(window.list_scores.count(), 2)
        self.assertEqual(window.list_scores.item(0).text(), '周杰伦（1/3 首）')
        self.assertEqual(window._item_path(window.list_scores.item(1)), target)
        window._on_score_clicked(window.list_scores.item(0))
        self.assertIn('周杰伦', window._collapsed_groups)

        window.library_tabs.setCurrentIndex(0)
        self.assertEqual(window.list_scores.count(), 4)
        self.assertEqual(window.list_scores.item(3).text(), '▸ 周杰伦（3 首）')

    def test_favorite_toggle_filters_favorites_tab_and_persists(self):
        window = self.window
        target = self.scores_dir / 'b.txt'
        window._toggle_favorite(str(target))

        item = next(
            window.list_scores.item(row)
            for row in range(window.list_scores.count())
            if window._item_path(window.list_scores.item(row)) == target)
        self.assertTrue(item.data(main_window._SCORE_FAVORITE_ROLE))
        self.assertEqual(set(window._favorites), {'b.txt'})

        window.library_tabs.setCurrentIndex(1)
        self.assertTrue(window._favorites_only)
        self.assertIs(window.list_scores.parentWidget(), window.tab_favorites)
        self.assertTrue(window.list_scores.isVisible())
        self.assertEqual(window.list_scores.count(), 1)
        self.assertEqual(window._selected_path(), target)

        window._toggle_favorite(str(target))
        self.assertEqual(window.list_scores.count(), 0)
        self.assertFalse(window._favorites)
        self.assertIn('还没有喜欢的歌曲', window.lbl_info.text())

        window.library_tabs.setCurrentIndex(0)
        self.assertIs(window.list_scores.parentWidget(), window.tab_all)
        self.assertTrue(window.list_scores.isVisible())
        self.assertEqual(window.list_scores.count(), 3)

    def test_legacy_full_path_favorite_is_normalized(self):
        settings = QSettings(self.settings_path, QSettings.IniFormat)
        settings.setValue(
            main_window._FAVORITES_KEY,
            [str(self.scores_dir / 'b.txt')],
        )
        settings.sync()
        window = self.open_window()
        self.assertEqual(window._favorites, {'b.txt'})
        item = next(
            window.list_scores.item(row) for row in range(window.list_scores.count())
            if window._item_path(window.list_scores.item(row)) == self.scores_dir / 'b.txt')
        self.assertTrue(item.data(main_window._SCORE_FAVORITE_ROLE))

    def test_favorite_repeated_toggle_stays_consistent(self):
        window = self.window
        target = self.scores_dir / 'b.txt'
        for _ in range(3):
            window._toggle_favorite(str(target))
        self.assertEqual(window._favorites, {'b.txt'})
        self.assertEqual(len(window._favorites), 1)
        item = next(
            window.list_scores.item(row) for row in range(window.list_scores.count())
            if window._item_path(window.list_scores.item(row)) == target)
        self.assertTrue(item.data(main_window._SCORE_FAVORITE_ROLE))

        window._toggle_favorite(str(target))
        self.assertEqual(window._favorites, set())
        item = next(
            window.list_scores.item(row) for row in range(window.list_scores.count())
            if window._item_path(window.list_scores.item(row)) == target)
        self.assertFalse(item.data(main_window._SCORE_FAVORITE_ROLE))

    def test_heart_click_in_delegate_toggles_favorite(self):
        window = self.window
        original_selection = window._selected_path()
        target = self.write_score('很长的歌名' * 13 + '.txt')
        window._refresh_scores()
        self.app.processEvents()
        row = next(
            row for row in range(window.list_scores.count())
            if window._item_path(window.list_scores.item(row)) == target)
        option = main_window.QStyleOptionViewItem()
        option.rect = window.list_scores.visualItemRect(window.list_scores.item(row))
        heart_rect = window._score_delegate._heart_rect(option)
        self.assertTrue(heart_rect.isValid())
        self.assertLessEqual(heart_rect.right(), window.list_scores.viewport().width())
        QTest.mouseClick(
            window.list_scores.viewport(), Qt.LeftButton,
            pos=heart_rect.center())
        self.assertEqual(window._selected_path(), original_selection)
        self.assertIn(target.name, window._favorites)
        self.assertTrue(window._settings.value(main_window._FAVORITES_KEY))

        item = next(
            window.list_scores.item(index) for index in range(window.list_scores.count())
            if window._item_path(window.list_scores.item(index)) == target)
        self.assertTrue(item.data(main_window._SCORE_FAVORITE_ROLE))
        self.assertIn('已喜欢', item.toolTip())

        window.library_tabs.setCurrentIndex(1)
        self.assertTrue(window.list_scores.isVisible())
        self.assertIs(window.list_scores.parentWidget(), window.tab_favorites)
        self.assertEqual(window.list_scores.count(), 1)
        self.assertEqual(window._selected_path(), target)

        window._toggle_favorite(str(target))
        self.assertNotIn(target.name, window._favorites)

    def test_search_and_mini_can_open_a_collapsed_artist(self):
        window = self.window
        for path in self.scores_dir.glob('*.txt'):
            path.unlink()
        for name in ('七里香 - 周杰伦.txt', '晴天 - 周杰伦.txt', '安静{周杰伦}.txt'):
            self.write_score(name)
        window._refresh_scores()
        window._toggle_group('周杰伦')
        self.assertIsNone(window._selected_path())
        self.assertIn('分组已收起', window.lbl_info.text())

        window.edit_score_search.setText('晴天')
        self.assertEqual(window._selected_path(), self.scores_dir / '晴天 - 周杰伦.txt')
        window.edit_score_search.clear()
        self.assertIn('周杰伦', window._collapsed_groups)

        window.btn_mini.click()
        window._mini._choose.click()
        library = window._mini._library
        self.assertTrue(library.isVisible())
        item = library.item(0)
        QTest.mouseClick(library.viewport(), Qt.LeftButton, pos=library.visualItemRect(item).center())
        self.assertNotIn('周杰伦', window._collapsed_groups)
        self.assertEqual(library.count(), 4)
        self.assertTrue(library.isVisible())

    def test_toggling_groups_preserves_scroll_in_both_windows(self):
        window = self.window
        for index in range(22):
            self.write_score(f'普通曲目{index:02d}.txt')
            self.write_score(f'测试曲目{index:02d} - 张学友.txt')
        for name in ('七里香 - 周杰伦.txt', '晴天 - 周杰伦.txt', '安静{周杰伦}.txt'):
            self.write_score(name)
        window._refresh_scores()

        def group_header(library):
            return next(library.item(row) for row in range(library.count())
                        if '周杰伦（' in library.item(row).text())

        def check_toggle(library):
            header = group_header(library)
            library.scrollToItem(header, QListWidget.PositionAtCenter)
            self.app.processEvents()
            scroll_bar = library.verticalScrollBar()
            position = scroll_bar.value()
            self.assertGreater(position, 0)
            for collapsed in (True, False):
                rect = library.visualItemRect(group_header(library))
                QTest.mouseClick(library.viewport(), Qt.LeftButton, pos=rect.center())
                self.app.processEvents()
                self.assertEqual('周杰伦' in window._collapsed_groups, collapsed)
                self.assertEqual(scroll_bar.value(), position)
                self.assertEqual(library.visualItemRect(group_header(library)).top(), rect.top())

        check_toggle(window.list_scores)
        window.btn_mini.click()
        window._mini._choose.click()
        check_toggle(window._mini._library)

    def test_delete_local_score_requires_confirmation_and_clears_cached_state(self):
        window = self.window
        window.list_scores.setCurrentRow(2)
        self.wait_for(lambda: window._plan is not None and not window._score_loading)
        path = self.scores_dir / 'c.txt'
        cache_key = (path, '0' * 64, 'txt', '')
        window._score_cache[cache_key] = (window._plan[0], None)
        window._source_hashes[path] = ((path.stat().st_size, path.stat().st_mtime_ns), '0' * 64)

        with patch.object(QMessageBox, 'question', return_value=QMessageBox.No):
            window.btn_delete.click()
        self.assertTrue(path.exists())

        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            window.btn_delete.click()

        self.assertFalse(path.exists())
        self.assertEqual(window.list_scores.count(), 2)
        self.assertEqual(window._mini.findChild(QListWidget, 'miniScoreList').count(), 2)
        self.assertNotIn(cache_key, window._score_cache)
        self.assertNotIn(path, window._source_hashes)
        self.assertIn('已删除本地曲目', window.lbl_update.text())
        self.assertIn('已删除本地曲目', window.txt_log.toPlainText())

    def test_delete_git_score_warns_that_update_can_restore_it(self):
        window = self.window
        manifest = self.scores_dir / '.git-scores.json'
        manifest.write_text(json.dumps({'version': 1, 'scores': ['a.txt']}), encoding='utf-8')
        window._refresh_scores()
        window.list_scores.setCurrentRow(0)
        self.wait_for(lambda: window._plan is not None and not window._score_loading)

        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes) as question:
            window.btn_delete.click()

        self.assertFalse((self.scores_dir / 'a.txt').exists())
        self.assertIn('Git 内置曲目', question.call_args.args[2])
        self.assertIn('重新下载', question.call_args.args[2])

    def test_delete_failure_keeps_score_and_reports_error(self):
        window = self.window
        window.list_scores.setCurrentRow(2)
        self.wait_for(lambda: window._plan is not None and not window._score_loading)
        path = self.scores_dir / 'c.txt'

        with (patch.object(Path, 'unlink', side_effect=PermissionError('locked')),
              patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes),
              patch.object(QMessageBox, 'warning') as warning):
            window.btn_delete.click()

        self.assertTrue(path.exists())
        self.assertEqual(window.list_scores.count(), 3)
        warning.assert_called_once()
        self.assertIn('locked', warning.call_args.args[2])

    def test_library_management_controls_follow_playback_state(self):
        window = self.window
        window.list_scores.setCurrentRow(0)
        self.wait_for(lambda: window._plan is not None and not window._score_loading)
        window._state = 'playing'
        window._update_controls()
        self.assertFalse(window.btn_delete.isEnabled())
        self.assertFalse(window.btn_add.isEnabled())
        self.assertFalse(window.edit_score_search.isEnabled())
        self.assertFalse(window.combo_score_source.isEnabled())

        window._state = 'idle'
        window._update_controls()
        self.assertTrue(window.btn_delete.isEnabled())
        self.assertTrue(window.btn_add.isEnabled())
        self.assertTrue(window.edit_score_search.isEnabled())
        self.assertTrue(window.combo_score_source.isEnabled())

    def test_import_resets_filters_and_selects_new_local_song(self):
        window = self.window
        manifest = self.scores_dir / '.git-scores.json'
        manifest.write_text(json.dumps({'version': 1, 'scores': ['a.txt']}), encoding='utf-8')
        window._refresh_scores()
        window.combo_score_source.setCurrentIndex(1)
        window.edit_score_search.setText('a')
        incoming = self.scores_dir / 'incoming'
        incoming.mkdir()
        source = incoming / 'new-song.txt'
        source.write_text('TITLE=新歌\nBPM=60\n1-- 2', encoding='utf-8')

        window._import_scores([source])

        self.assertEqual(window.combo_score_source.currentData(), 'all')
        self.assertEqual(window.edit_score_search.text(), '')
        self.assertEqual(window._selected_path(), self.scores_dir / source.name)
        self.assertEqual(window.list_scores.currentItem().text(), '[本地] new-song')
        self.assertEqual((self.scores_dir / source.name).read_bytes(), source.read_bytes())

    def test_midi_import_preprocesses_copy_without_touching_source_or_scores_cache(self):
        incoming = self.scores_dir / 'incoming'
        incoming.mkdir()
        source = incoming / 'imported.mid'
        self.write_midi(source)
        original = source.read_bytes()
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.window._midi_cache_dir = Path(cache.name)

        self.window._import_scores([source])
        destination = self.scores_dir / source.name
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis is not None
                      and 'MIDI 预处理完成' in self.window.txt_log.toPlainText())

        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(destination.read_bytes(), original)
        self.assertEqual(self.window._plan[0].midi_analysis.selected.track, 1)
        self.assertTrue(self.window.btn_midi.isEnabled())
        self.assertIn('声部', self.window.lbl_info.text())
        self.assertTrue(list(Path(cache.name).glob('*.json')))
        self.assertFalse(list(self.scores_dir.rglob('*.json')))

        self.write_midi(source, variation=1)
        self.window._import_scores([source])
        self.assertEqual(destination.read_bytes(), original)
        self.assertIn('未覆盖', self.window.txt_log.toPlainText())
        self.wait_for(lambda: self.window.txt_log.toPlainText().count('MIDI 预处理完成') == 2
                      and not self.window._score_loading)

    def test_oversized_midi_is_neither_copied_nor_hashed(self):
        incoming = self.scores_dir / 'incoming'
        incoming.mkdir()
        source = incoming / 'large.mid'
        source.write_bytes(b'MThd' + b'x' * 20)
        destination = self.scores_dir / source.name

        with (patch('core.midi_preprocess._MAX_MIDI_BYTES', 8),
              patch.object(main_window, 'sha256_file') as sha256_file):
            self.window._import_scores([source])
            self.assertFalse(destination.exists())
            self.assertIn('超过 64 MiB', self.window.txt_log.toPlainText())
            destination.write_bytes(source.read_bytes())
            self.window._refresh_scores(destination)

        sha256_file.assert_not_called()
        self.assertIn('超过 64 MiB', self.window.lbl_info.text())
        self.assertFalse(self.window.btn_play.isEnabled())

    def test_export_blocks_playback_hotkey_update_and_mini_selection(self):
        window = self.window
        selected = window._selected_path()

        with patch.object(window, '_midi_exporting', True):
            window._update_controls()
            window._on_hotkey(main_window.HOTKEY_START_STOP)
            window._check_for_updates()
            window._select_mini_score(1)

        self.assertIsNone(window._player)
        self.assertFalse(window._updating)
        self.assertEqual(window._selected_path(), selected)

    def test_import_does_not_overwrite_when_existence_check_is_stale(self):
        incoming = self.scores_dir / 'incoming'
        incoming.mkdir()
        source = incoming / 'race.txt'
        source.write_text('TITLE=新文件\nBPM=60\n1-- 2', encoding='utf-8')
        destination = self.scores_dir / source.name
        destination.write_text('TITLE=本地文件\nBPM=60\n3-- 4', encoding='utf-8')
        original = destination.read_bytes()
        original_exists = Path.exists

        def stale_exists(path):
            return False if path == destination else original_exists(path)

        with patch.object(Path, 'exists', stale_exists):
            self.window._import_scores([source])

        self.assertEqual(destination.read_bytes(), original)
        self.assertIn('未覆盖', self.window.txt_log.toPlainText())

    def test_failed_import_removes_partial_destination(self):
        incoming = self.scores_dir / 'incoming'
        incoming.mkdir()
        source = incoming / 'partial.txt'
        source.write_text('TITLE=新文件\nBPM=60\n1-- 2', encoding='utf-8')
        destination = self.scores_dir / source.name

        with patch.object(main_window.shutil, 'copyfileobj', side_effect=OSError('disk full')):
            self.window._import_scores([source])

        self.assertFalse(destination.exists())
        self.assertIn('disk full', self.window.txt_log.toPlainText())

    def test_speed_and_transpose_reuse_cached_source_hash(self):
        path = self.scores_dir / 'hash-reuse.mid'
        self.write_midi(path)
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.window._midi_cache_dir = Path(cache.name)
        self.window._refresh_scores(path)
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis is not None)

        with patch.object(main_window, 'sha256_file', side_effect=AssertionError('重复计算哈希')) as digest:
            self.window.slider_speed.setValue(80)
            self.window.spin_transpose.setValue(2)
            self.app.processEvents()

        digest.assert_not_called()
        self.assertIsNotNone(self.window._plan)
        self.assertEqual(self.window.slider_speed.value(), 80)
        self.assertEqual(self.window.spin_transpose.value(), 2)

    def test_midi_manual_override_is_remembered_and_reset_when_content_changes(self):
        path = self.scores_dir / 'melody.mid'
        self.write_midi(path)
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.window._midi_cache_dir = Path(cache.name)
        self.window._refresh_scores(path)
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis is not None)
        original_hash = self.window._plan[0].midi_analysis.source_sha256
        self.assertEqual(self.window._plan[0].midi_analysis.selected.track, 1)

        self.window._apply_midi_options(MidiPreprocessOptions(mode='manual', track=0, channel=0))
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis.options.mode == 'manual')
        self.assertEqual(self.window._plan[0].midi_analysis.selected.track, 0)
        self.window.list_scores.setCurrentRow(0)
        self.wait_for(lambda: self.window._plan is not None and self.window._plan[0].name == '第一首')
        melody_row = next(row for row in range(self.window.list_scores.count())
                          if Path(self.window.list_scores.item(row).data(Qt.UserRole)) == path)
        self.window.list_scores.setCurrentRow(melody_row)
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis.options.mode == 'manual')

        self.close_window(self.window)
        reopened = self.open_window()
        reopened._midi_cache_dir = Path(cache.name)
        reopened.list_scores.setCurrentRow(melody_row)
        self.wait_for(lambda: reopened._plan is not None
                      and reopened._plan[0].midi_analysis.options.mode == 'manual')
        self.assertEqual(reopened._plan[0].midi_analysis.selected.track, 0)

        self.write_midi(path, variation=1)
        reopened._refresh_scores()
        self.wait_for(lambda: reopened._plan is not None
                      and reopened._plan[0].midi_analysis.source_sha256 != original_hash
                      and reopened._plan[0].midi_analysis.options.mode == 'auto')
        self.assertEqual(reopened._plan[0].midi_analysis.selected.track, 1)

    def test_midi_voice_dialog_lists_candidates_and_switches_modes(self):
        path = self.scores_dir / 'voices.mid'
        self.write_midi(path)
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.window._midi_cache_dir = Path(cache.name)
        self.window._refresh_scores(path)
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis is not None)

        with patch.object(main_window, 'qt_exec', return_value=0):
            self.window._open_midi_voices()
        dialog = self.window.findChild(main_window.QDialog, 'midiVoicesDialog')
        self.assertIsNotNone(dialog)
        table = dialog.findChild(main_window.QTableWidget, 'midiCandidateTable')
        self.assertEqual(table.rowCount(), 2)
        dialog.findChild(QPushButton, 'midiLegacy').click()
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis.options.mode == 'legacy')
        self.assertEqual(self.window._plan[0].midi_analysis.confidence_level, 'legacy')
        dialog.close()
        dialog.deleteLater()
        self.app.processEvents()

        with patch.object(main_window, 'qt_exec', return_value=0):
            self.window._open_midi_voices()
        dialog = self.window.findChild(main_window.QDialog, 'midiVoicesDialog')
        dialog.findChild(QPushButton, 'midiAuto').click()
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis.options.mode == 'auto')
        self.assertEqual(self.window._plan[0].midi_analysis.selected.track, 1)
        dialog.close()
        dialog.deleteLater()
        self.app.processEvents()

    def test_midi_playback_supports_manual_transpose_and_octave_fit(self):
        path = self.scores_dir / 'low-melody.mid'
        self.write_midi(path, variation=-36)
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.window._midi_cache_dir = Path(cache.name)
        self.window._refresh_scores(path)
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis is not None)

        self.assertTrue(self.window.spin_transpose.isEnabled())
        self.assertTrue(self.window.spin_transpose.isVisible())
        self.assertEqual(self.window._plan[2], 12)
        self.assertEqual(len(self.window._plan[1]), 8)
        self.assertTrue(self.window.btn_midi_adapt.isEnabled())
        self.window.spin_transpose.setValue(7)
        self.assertEqual(self.window._plan[2], 19)
        self.assertEqual(len(self.window._plan[1]), 8)
        self.window.chk_auto_fit.setChecked(False)
        self.assertEqual(self.window._plan[2], 7)
        self.assertEqual(len(self.window._plan[1]), 3)
        self.window.chk_auto_fit.setChecked(True)
        self.assertEqual(self.window._plan[2], 19)

    def test_midi_adapt_dialog_shows_analysis_and_octave_preview(self):
        path = self.scores_dir / 'adapt-preview.mid'
        self.write_midi(path, variation=-36)
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.window._midi_cache_dir = Path(cache.name)
        self.window._refresh_scores(path)
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis is not None)

        with patch.object(main_window, 'qt_exec', return_value=0):
            self.window._open_midi_adapt()
        dialog = self.window.findChild(main_window.QDialog, 'midiAdaptDialog')
        self.assertIsNotNone(dialog)
        table = dialog.findChild(main_window.QTableWidget, 'midiAdaptCandidateTable')
        self.assertEqual(table.rowCount(), 2)
        self.assertEqual(table.columnCount(), 9)
        self.assertFalse(table.showGrid())
        self.assertTrue(table.verticalHeader().isHidden())
        self.assertEqual(table.horizontalHeaderItem(5).text(), '起音')
        preview = dialog.findChild(main_window.QLabel, 'midiAdaptPreview')
        self.assertIn('自动选择 +12', preview.text())
        octave = dialog.findChild(main_window.QComboBox, 'midiOctaveShift')
        export_button = dialog.findChild(QPushButton, 'midiExport')
        octave.setCurrentIndex(1)
        self.assertIn('手动选择 +0', preview.text())
        self.assertFalse(export_button.isEnabled())
        octave.setCurrentIndex(3)
        self.assertIn('手动选择 +12', preview.text())
        self.assertTrue(export_button.isEnabled())
        dialog.close()
        dialog.deleteLater()
        self.app.processEvents()

    def test_midi_adapt_dialog_exports_monophonic_file_without_touching_source(self):
        path = self.scores_dir / 'adapt-export.mid'
        self.write_midi(path, variation=-36)
        original = path.read_bytes()
        destination = self.scores_dir.parent / 'adapted.mid'
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.window._midi_cache_dir = Path(cache.name)
        self.window._refresh_scores(path)
        self.wait_for(lambda: self.window._plan is not None
                      and self.window._plan[0].midi_analysis is not None)

        with (patch.object(main_window, 'qt_exec', return_value=0),
              patch.object(main_window.QFileDialog, 'getSaveFileName', return_value=(str(destination), '')),
              patch.object(main_window.QMessageBox, 'information')):
            self.window._open_midi_adapt()
            dialog = self.window.findChild(main_window.QDialog, 'midiAdaptDialog')
            dialog.findChild(QPushButton, 'midiExport').click()
            self.wait_for(lambda: destination.exists() and not self.window._midi_exporting)
            self.assertIn('MIDI 导出完成', self.window.txt_log.toPlainText())
            preview = dialog.findChild(main_window.QLabel, 'midiAdaptPreview')
            self.assertNotIn('正在后台导出', preview.text())
            self.assertTrue(dialog.findChild(QPushButton, 'midiExport').isEnabled())
            dialog.close()
            dialog.deleteLater()
            self.app.processEvents()

        self.assertEqual(path.read_bytes(), original)
        exported = mido.MidiFile(destination)
        self.assertEqual(exported.type, 0)
        self.assertEqual(len(exported.tracks), 1)
        pitches = [message.note for message in exported.tracks[0]
                   if message.type == 'note_on' and message.velocity > 0]
        self.assertEqual(pitches, [48, 50, 52, 55, 57, 55, 52, 50])

    def test_local_shortcut_defers_to_registered_global_shortcut(self):
        window = self.window
        with patch.object(window._hotkeys, 'is_registered', return_value=True):
            window._mini_shortcut.activated.emit()
            self.assertTrue(window.isVisible())
            window._dispatch_hotkey(main_window.HOTKEY_MINI_WINDOW)
            self.assertTrue(window._mini.isVisible())
            window._dispatch_hotkey(main_window.HOTKEY_MINI_WINDOW)
            self.assertTrue(window.isVisible())
        with patch.object(window._hotkeys, 'is_registered', return_value=False):
            window._mini_shortcut.activated.emit()
            self.assertTrue(window._mini.isVisible())

    def test_playback_and_pause_survive_switching_windows(self):
        window = self.window
        window.btn_mini.click()
        action = window._mini.findChild(QPushButton, 'miniAction')
        with patch.object(main_window, 'PlaybackOptions', side_effect=self.without_countdown):
            action.click()
        self.wait_for(lambda: window._state == 'playing' and window.track_progress.value() > 0)
        # At 60 BPM two notes span four beats. The progress unit is now ms.
        self.assertEqual(window.track_progress.maximum(), 4000)
        self.assertEqual(sum(window.track_progress.bins), 2)
        self.assertEqual(window.lbl_duration.text(), '00:04')
        player = window._player
        self.assertTrue(window._mini.findChild(QPushButton, 'miniChoose').isEnabled())
        action.click()
        self.wait_for(lambda: window._state == 'paused')
        window._mini.restore_requested.emit()
        self.assertTrue(window.isVisible())
        self.assertIs(window._player, player)
        self.assertEqual(window._state, 'paused')
        window.btn_mini.click()
        self.assertEqual(action.text(), '继续')
        window._mini.findChild(QPushButton, 'miniStop').click()
        self.wait_for(lambda: window._state == 'idle')
        self.assertEqual(window.track_progress.value(), 0)

    def test_song_selection_waits_for_previous_playback_to_release_input(self):
        stopping = Event()
        release = Event()
        self.addCleanup(release.set)

        class TestBackend(DryRunBackend):
            def release_all(self):
                stopping.set()
                release.wait(2)

        window = self.window
        window.btn_mini.click()
        action = window._mini.findChild(QPushButton, 'miniAction')
        with (patch.object(main_window, 'PlaybackOptions', side_effect=self.without_countdown),
              patch.object(main_window, 'DryRunBackend', TestBackend)):
            action.click()
        self.wait_for(lambda: window._state == 'playing' and window.track_progress.value() > 0)
        self.choose_song(0)
        self.assertFalse(stopping.is_set())
        self.choose_song(2)
        self.wait_for(stopping.is_set)
        self.assertEqual(window.list_scores.currentRow(), 0)
        self.assertFalse(window.btn_play.isEnabled())
        release.set()
        self.wait_for(lambda: window._state == 'idle' and window.btn_play.isEnabled())
        self.assertEqual(window.list_scores.currentRow(), 2)
        self.assertFalse(window._player.active)

    def check_center(self, scores=None, release=None, packaged=True):
        center = self.window._updates
        center.packaged = packaged
        check = scores or UpdateCheck(updates=(), total=3)
        def answer(value):
            return {'side_effect': value} if isinstance(value, Exception) else {'return_value': value}

        with (patch.object(ApplicationUpdater, 'check_for_update', **answer(release)) as app,
              patch.object(main_window.ScoreUpdater, 'check_for_updates', **answer(check)) as library):
            self.window.btn_update.click()
            self.wait_for(lambda: center.job is None)
        app.assert_called_once()
        library.assert_called_once()
        self.assertTrue(center.isVisible())
        self.assertFalse(self.window._updating)
        self.assertTrue(self.window.btn_update.isEnabled())
        return center

    def new_release(self):
        return ApplicationRelease('2.0.0', 'v2.0.0', 'update.zip', '', 1000, '0' * 64,
                                  '新版本说明 <b>保留原文</b>')

    def test_check_updates_reports_latest_without_blocking_ui(self):
        center = self.check_center()
        self.assertIn('暂无可用更新', self.window.lbl_update.text())
        self.assertIn('3 首', center.score_status.text())
        self.assertFalse(center.app_action.isEnabled())
        self.assertFalse(center.score_action.isEnabled())
        self.assertIn('上次成功检查', center.checked_at.text())

    def test_update_network_failure_restores_controls(self):
        center = self.check_center(UpdateError('曲库离线'), UpdateError('程序离线'))
        self.assertIn('更新检查失败', self.window.lbl_update.text())
        self.assertIn('程序离线', center.details.toPlainText())
        self.assertIn('曲库离线', center.details.toPlainText())
        self.assertEqual(center._last_check(), 0)
        self.assertTrue(center.recheck.isEnabled())

    def test_program_check_failure_still_checks_scores_in_packaged_app(self):
        center = self.check_center(release=UpdateError('发布接口超时'))
        self.assertIn('发布接口超时', self.window.txt_log.toPlainText())
        self.assertIn('未全部完成', center.status.text())
        self.assertIn('已核对', center.score_status.text())
        self.assertIn('失败', center.app_status.text())

    def test_library_failure_does_not_hide_app_release_or_enable_score_sync(self):
        center = self.check_center(UpdateError('曲库连接失败'), self.new_release())
        self.assertIn('v2.0.0', center.app_status.text())
        self.assertIn('曲库连接失败', center.details.toPlainText())
        self.assertTrue(center.app_action.isEnabled())
        self.assertFalse(center.score_action.isEnabled())
        self.assertEqual(self.window.btn_update.text(), '有更新')

    def test_update_check_reports_local_name_conflicts(self):
        center = self.check_center(UpdateCheck(updates=(), total=4, local_conflicts=('d.txt',)))
        self.assertIn('保留本地同名曲谱', center.details.toPlainText())
        self.assertIn('d.txt', center.details.toPlainText())
        self.assertFalse(center.score_action.isEnabled())

    def test_update_install_refreshes_library_and_keeps_existing_scores(self):
        data = 'TITLE=第四首\nBPM=60\n7-- 1\n'.encode('utf-8')
        remote = RemoteScore(name='d.txt', blob_sha=git_blob_sha(data), size=len(data))
        check = UpdateCheck(updates=(remote,), total=4, added=('d.txt',))
        center = self.check_center(check, self.new_release())
        self.assertTrue(center.app_action.isEnabled())
        self.assertIn('新增 1', center.score_status.text())
        self.assertIn('d.txt', center.details.toPlainText())
        with (patch.object(main_window.ScoreUpdater, '_download', return_value=data),
              patch.object(main_window.QMessageBox, 'question', return_value=QMessageBox.Yes)):
            center.score_action.click()
            self.wait_for(lambda: center.job is None and self.window.list_scores.count() == 4)
        self.assertEqual((self.scores_dir / 'd.txt').read_bytes(), data)
        self.assertIn('曲库已更新', self.window.lbl_update.text())
        self.assertTrue(center.app_action.isEnabled())
        self.assertFalse(center.score_action.isEnabled())
        self.wait_for(lambda: not self.window._reading)

    def test_update_removes_managed_scores_missing_from_remote(self):
        (self.scores_dir / '.git-scores.json').write_text(json.dumps({
            'version': 1, 'scores': ['a.txt'],
        }), encoding='utf-8')
        check = UpdateCheck(updates=(), total=3, removed=('a.txt',))
        center = self.check_center(check, UpdateError('发行版不可用'))
        self.assertIn('移除', center.details.toPlainText())
        with patch.object(main_window.QMessageBox, 'question', return_value=QMessageBox.No):
            center.score_action.click()
        self.assertTrue((self.scores_dir / 'a.txt').exists())
        with patch.object(main_window.QMessageBox, 'question', return_value=QMessageBox.Yes):
            center.score_action.click()
            self.wait_for(lambda: center.job is None and self.window.list_scores.count() == 2)
        self.assertFalse((self.scores_dir / 'a.txt').exists())
        self.assertTrue((self.scores_dir / 'b.txt').exists())
        self.assertTrue((self.scores_dir / 'c.txt').exists())
        self.assertIn('曲库已更新（1 项变化）', self.window.lbl_update.text())
        self.assertIn('备份', center.details.toPlainText())
        self.wait_for(lambda: not self.window._reading)

    def test_frozen_update_installs_complete_application_package(self):
        center = self.check_center(release=self.new_release())
        self.assertIn('<b>保留原文</b>', center.details.toPlainText())
        prepared = Mock(spec=PreparedUpdate)
        with (patch.object(ApplicationUpdater, 'prepare_update', return_value=prepared) as prepare,
              patch.object(main_window.QMessageBox, 'question', return_value=QMessageBox.Yes),
              patch.object(self.window, 'close') as close):
            center.app_action.click()
            self.wait_for(lambda: prepared.launch.called and close.called)
        prepare.assert_called_once()
        prepared.launch.assert_called_once_with()
        prepared.cleanup.assert_not_called()
        self.assertFalse(self.window._updating)

    def test_cancelling_application_update_restores_controls(self):
        center = self.check_center(release=self.new_release())
        prepared = Mock(spec=PreparedUpdate)
        with (patch.object(ApplicationUpdater, 'prepare_update', return_value=prepared),
              patch.object(main_window.QMessageBox, 'question', return_value=QMessageBox.No)):
            center.app_action.click()
            self.wait_for(lambda: not self.window._updating)
        prepared.cleanup.assert_called_once()
        prepared.launch.assert_not_called()
        self.assertTrue(self.window.btn_update.isEnabled())
        self.assertIn('已取消', self.window.lbl_update.text())

    def test_application_package_failure_restores_controls(self):
        center = self.check_center(release=self.new_release())
        with patch.object(ApplicationUpdater, 'prepare_update', side_effect=UpdateError('校验失败')):
            center.app_action.click()
            self.wait_for(lambda: center.job is None)
        self.assertTrue(self.window.btn_update.isEnabled())
        self.assertIn('校验失败', center.details.toPlainText())
        self.assertTrue(center.app_action.isEnabled())

    def test_source_checkout_cannot_install_an_application_package(self):
        center = self.check_center(release=self.new_release(), packaged=False)
        with (patch('ui.update_center.QDesktopServices.openUrl', return_value=True) as browser,
              patch.object(ApplicationUpdater, 'prepare_update') as prepare):
            center.app_action.click()
            browser.assert_called_once()
            prepare.assert_not_called()
        self.assertIn('源码', center.details.toPlainText())

    def test_cancel_check_cannot_deliver_late_results_or_start_another_job(self):
        center = self.window._updates
        center.packaged = True
        started, resume = Event(), Event()
        def delayed(*args):
            started.set()
            resume.wait(2)
            return self.new_release()
        with (patch.object(ApplicationUpdater, 'check_for_update', side_effect=delayed) as app,
              patch.object(main_window.ScoreUpdater, 'check_for_updates') as library):
            self.window.btn_update.click()
            self.wait_for(started.is_set)
            self.window._check_for_updates()
            center.dismiss.click()
            resume.set()
            self.wait_for(lambda: center.job is None)
        app.assert_called_once()
        library.assert_not_called()
        self.assertTrue(self.window.btn_update.isEnabled())
        self.assertFalse(center.app_action.isEnabled())
        self.assertIn('已取消', center.status.text())

    def test_opt_in_daily_check_only_marks_the_header(self):
        center = self.window._updates
        with (patch.object(ApplicationUpdater, 'check_for_update', return_value=self.new_release()) as app,
              patch.object(main_window.ScoreUpdater, 'check_for_updates', return_value=UpdateCheck((), 3))):
            center.startup_check()
            app.assert_not_called()
            center.auto.setChecked(True)
            center.startup_check()
            self.assertFalse(self.window._updating)
            self.assertTrue(self.window.btn_play.isEnabled())
            self.wait_for(lambda: center.job is None)
            self.assertFalse(center.isVisible())
            self.assertEqual(self.window.btn_update.text(), '有更新')
            center.startup_check()
            app.assert_called_once()

    @staticmethod
    def without_countdown(**options):
        options['countdown'] = 0
        return PlaybackOptions(**options)
