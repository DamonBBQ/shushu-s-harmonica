import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import numpy as np
import soundfile as sf

from core import neural, separation
from core.mapping import Arrangement, plan_performance, PlayNote, to_action
from core.midi_preprocess import preview_midi
from core.preview import Synth, tones
from core.score import ScoreEvent, load_score
from core.transcribe import transcribe


class PerformanceTest(unittest.TestCase):
    def test_grace_notes_without_moving_main_attacks(self):
        events = [ScoreEvent(61, 0, .3), ScoreEvent(62, .30, .049, 68),
                  ScoreEvent(63, .349, .049, 75), ScoreEvent(64, .398, .2)]
        before = plan_performance(events)
        after = plan_performance(events, arrangement=Arrangement(repair=True))
        self.assertEqual(len(before.dense), 2)
        self.assertEqual(after.advanced, 2)
        self.assertEqual([n.start for n in after.notes[::3]], [0, .398])
        self.assertAlmostEqual(after.notes[1].start, .278)
        self.assertAlmostEqual(after.notes[0].duration, .278)
        self.assertEqual(events[1].start, .30)

    def test_does_not_advance_loud_attacks_or_compress_earlier_notes(self):
        for at, velocity in [(0, 50), (.055, 50), (.3, 110)]:
            events = [ScoreEvent(60, at, .048, velocity), ScoreEvent(62, at+.048, .1, 90)]
            if at == .055:
                events.insert(0, ScoreEvent(61, 0, .055, 110))
            result = plan_performance(events, arrangement=Arrangement(repair=True))
            self.assertEqual(result.advanced, 0)
            self.assertEqual(result.notes[-1].pitch, 62)

    def test_range_and_time_losses_do_not_double_count(self):
        events = [ScoreEvent(30, 0, .02), ScoreEvent(30, .02, .4), ScoreEvent(60, .5, .5)]
        p = plan_performance(events, auto_fit=False, octave_only=True)
        self.assertEqual((p.dense, p.outside), ([0], [.02]))
        p = plan_performance(events, octave_only=True, arrangement=Arrangement('smart'))
        self.assertEqual(p.lost, 1)
        p = plan_performance(events, auto_fit=False, octave_only=True, arrangement=Arrangement('full'))
        self.assertEqual(p.folded, 1)
        self.assertEqual(p.notes[0].pitch % 12, 6)

    def test_styles_preserve_spacing_and_rest(self):
        e = [ScoreEvent(60, 0, .29), ScoreEvent(62, .3, .3), ScoreEvent(62, 1, .2)]
        for style in ('natural', 'score', 'lyric', 'bright', 'fast'):
            p = plan_performance(e, arrangement=Arrangement(style=style))
            self.assertEqual([n.start for n in p.notes], [0, .3, 1])
            self.assertLessEqual(p.notes[1].duration, .300001)
            if style == 'lyric':
                self.assertAlmostEqual(p.notes[0].duration, .3)
                self.assertEqual(p.notes[0].gap_ms, 8)
            if style == 'bright':
                self.assertLess(p.notes[0].duration, .29)

    def test_preview_round_trip_and_sample_accurate_seek(self):
        for pitch in range(48, 86):
            self.assertEqual(PlayNote(0, 1, *to_action(pitch)).pitch, pitch)
        notes = [PlayNote(0, .2, 1), PlayNote(.2, .104, 2)]
        a, b = tones(notes, 2)
        self.assertAlmostEqual(a.start, .012)
        self.assertAlmostEqual(a.end, .080)
        self.assertAlmostEqual(b.end-b.start, .040)
        synth = Synth(notes, 2, rate=44100)
        buf = synth.render(8820)
        self.assertTrue(buf.any())
        synth.seek(.05)
        np.testing.assert_array_equal(buf[2205:], synth.render(6615))
        self.assertFalse(np.array_equal(buf, Synth(notes, 2, True).render(8820)))

    def test_library_grace_notes(self):
        path = next((Path(__file__).resolve().parents[1] / 'scores').glob('千本樱*.mid'))
        s = load_score(path)
        p = plan_performance(s.events, octave_only=True, arrangement=Arrangement('smart','natural',True))
        self.assertEqual((p.advanced, len(p.notes)), (99, 610))
        self.assertTrue(all(y.start - x.start > .05999 for x, y in zip(p.notes,p.notes[1:])))
        self.assertGreaterEqual(len(preview_midi(path, s.midi_analysis.source_sha256)), 610)
        with self.assertRaises(ValueError):
            preview_midi(path, 'changed')


class AudioTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / '音频.wav'
        self.tune = np.hstack([np.r_[.4*np.sin(2*np.pi*f*np.arange(17640)/44100),np.zeros(4410)]
                              for f in [440,494,523,587]*3])

    def check_tune(self, ext, use_ai=False):
        path = self.path.with_suffix(ext)
        sf.write(path, self.tune, 44100)
        before = path.read_bytes()
        result = transcribe(path, neural=use_ai)
        self.assertEqual(path.read_bytes(), before)
        self.assertLessEqual(abs(result.bpm-120), 2)
        mid = path.with_suffix('.mid')
        mid.write_bytes(result.data)
        score = load_score(mid)
        self.assertEqual([n.pitch for n in score.events], [69,71,72,74]*3)
        self.assertAlmostEqual(score.events[-1].start, 5.5, delta=.06)

    def test_audio_round_trip(self):
        for ext in ('.mp3', '.wav', '.flac'):
            with self.subTest(ext=ext):
                self.check_tune(ext)

    @unittest.skipUnless(neural.available(), '未安装可选 AI 模型')
    def test_ai_round_trip(self):
        self.check_tune('.wav', True)

    def test_cancel_silence_and_center(self):
        done = Event()
        done.set()
        with self.assertRaises(InterruptedError):
            transcribe(self.path, cancel=done)
        sf.write(self.path, np.zeros(44100), 44100)
        with self.assertRaises(ValueError):
            transcribe(self.path)
        with self.assertRaisesRegex(ValueError, '双声道'):
            transcribe(self.path, center=True)
        sf.write(self.path, np.column_stack([self.tune]*2), 44100)
        self.assertEqual(transcribe(self.path, center=True).written, 12)

    def test_optional_separation_cancellation(self):
        sf.write(self.path, self.tune, 44100)
        done = Event()
        done.set()
        with patch.object(separation, 'available', return_value=True), patch('subprocess.Popen') as popen:
            job = popen.return_value.__enter__.return_value
            job.poll.return_value = None
            with self.assertRaises(InterruptedError):
                separation.vocals(self.path, self.path.parent, done)
            job.kill.assert_called_once()
