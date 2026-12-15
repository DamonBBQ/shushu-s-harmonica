import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import mido

from core.mapping import PlayNote, build_play_notes, fit_octave, to_action
from core.midi_adapt import export_harmonica_midi
from core.midi_preprocess import MidiPreprocessOptions, preprocess_midi
from core.score import ScoreEvent


class MidiAdaptTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def make_midi(self, pitches=(36, 38), ticks_per_beat=480):
        midi = mido.MidiFile(type=1, ticks_per_beat=ticks_per_beat)
        tempo = midi.add_track()
        tempo.extend((
            mido.MetaMessage('set_tempo', tempo=500_000, time=0),
            mido.MetaMessage('time_signature', numerator=4, denominator=4, time=0),
            mido.MetaMessage('key_signature', key='C', time=0),
            mido.MetaMessage('end_of_track', time=0),
        ))
        melody = midi.add_track()
        melody.append(mido.MetaMessage('track_name', name='Melody', time=0))
        for index, pitch in enumerate(pitches):
            melody.append(mido.Message('note_on', note=pitch, velocity=90, time=0 if index == 0 else 240))
            melody.append(mido.Message('note_off', note=pitch, velocity=0, time=480))
        melody.append(mido.MetaMessage('end_of_track', time=240))
        return midi

    def save(self, midi, name='source.mid'):
        path = self.directory / name
        midi.save(path)
        return path

    def test_octave_fit_preserves_pitch_classes_and_uses_one_shift(self):
        fit = fit_octave((36, 43, 48, 52, 55, 60, 64, 67, 72))
        self.assertEqual(fit.shift, 12)
        self.assertEqual(fit.playable, fit.total)
        self.assertEqual((fit.source_low, fit.source_high), (36, 72))
        self.assertEqual((fit.target_low, fit.target_high), (48, 84))

    def test_playback_octave_only_does_not_fold_individual_notes(self):
        events = [ScoreEvent(36, 0.0, 0.5), ScoreEvent(43, 0.5, 0.5)]
        notes, applied, dropped = build_play_notes(events, octave_only=True)
        self.assertEqual((applied, dropped), (12, 0))
        self.assertEqual(notes, [
            PlayNote(0.0, 0.5, *to_action(48)),
            PlayNote(0.5, 0.5, *to_action(55)),
        ])

    def test_playback_drops_out_of_range_notes_after_global_fit(self):
        events = [ScoreEvent(30, 0.0, 0.5), ScoreEvent(40, 0.5, 0.5), ScoreEvent(90, 1.0, 0.5)]
        notes, applied, dropped = build_play_notes(events, octave_only=True)
        self.assertEqual(applied, 24)
        self.assertEqual(dropped, 1)
        self.assertEqual(notes, [
            PlayNote(0.0, 0.5, *to_action(54)),
            PlayNote(0.5, 0.5, *to_action(64)),
        ])

    def test_oversized_source_is_rejected_before_export(self):
        source = self.save(self.make_midi())
        destination = self.directory / 'melody_only.mid'
        with (patch('core.midi_preprocess._MAX_MIDI_BYTES', 8),
              patch.object(Path, 'read_bytes', side_effect=AssertionError('unbounded read'))):
            with self.assertRaisesRegex(ValueError, '超过 64 MiB'):
                export_harmonica_midi(source, destination)

        self.assertFalse(destination.exists())

    def test_export_is_single_track_monophonic_and_keeps_rhythm_metadata(self):
        source = self.save(self.make_midi())
        original = source.read_bytes()
        destination = self.directory / 'melody_only.mid'

        result = export_harmonica_midi(source, destination)

        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(result.octave_shift, 12)
        self.assertEqual((result.exported_notes, result.dropped_notes), (2, 0))
        exported = mido.MidiFile(destination)
        self.assertEqual(exported.type, 0)
        self.assertEqual(len(exported.tracks), 1)
        track = exported.tracks[0]
        notes = [message for message in track if message.type in ('note_on', 'note_off')]
        self.assertEqual([(message.type, message.note) for message in notes], [
            ('note_on', 48), ('note_off', 48), ('note_on', 50), ('note_off', 50),
        ])
        self.assertEqual([message.channel for message in notes], [0, 0, 0, 0])
        self.assertEqual([message.time for message in notes], [0, 480, 240, 480])
        self.assertTrue(any(message.type == 'set_tempo' and message.tempo == 500_000 for message in track))
        self.assertTrue(any(message.type == 'time_signature' and message.numerator == 4 for message in track))
        self.assertTrue(any(message.type == 'key_signature' and message.key == 'C' for message in track))
        self.assertEqual(track[-1].type, 'end_of_track')
        self.assertEqual(track[-1].time, 240)
        merged = mido.MidiFile(type=0, ticks_per_beat=exported.ticks_per_beat)
        merged.tracks = [mido.merge_tracks(exported.tracks)]
        self.assertLessEqual(merged.length, mido.MidiFile(source).length)

    def test_export_preserves_smpte_division_and_repairs_in_frame_ticks(self):
        midi = mido.MidiFile(type=0, ticks_per_beat=480)
        track = midi.add_track()
        track.extend((
            mido.MetaMessage('set_tempo', tempo=1_000_000, time=0),
            mido.Message('note_on', note=72, velocity=90, time=0),
            mido.Message('note_off', note=72, time=10),
        ))
        source = self.save(midi, 'smpte.mid')
        payload = bytearray(source.read_bytes())
        payload[12:14] = b'\xe7\x28'
        source.write_bytes(payload)
        destination = self.directory / 'smpte-export.mid'

        result = export_harmonica_midi(source, destination)

        self.assertEqual(result.exported_notes, 1)
        self.assertEqual(destination.read_bytes()[12:14], b'\xe7\x28')
        exported = mido.MidiFile(destination)
        self.assertEqual(exported.ticks_per_beat, -6360)
        notes = [message for message in exported.tracks[0]
                 if message.type in ('note_on', 'note_off')]
        self.assertEqual([message.time for message in notes], [0, 80])
        round_trip = preprocess_midi(destination)
        self.assertTrue(round_trip.is_smpte)
        self.assertAlmostEqual(round_trip.events[0].duration, 0.08)

    def test_repaired_short_note_at_low_resolution_keeps_at_least_one_tick(self):
        midi = mido.MidiFile(type=0, ticks_per_beat=2)
        midi.add_track().extend((
            mido.Message('note_on', note=60, time=4),
            mido.Message('note_off', note=60, time=0),
            mido.MetaMessage('end_of_track', time=4),
        ))
        source = self.save(midi)
        destination = self.directory / 'coarse.mid'

        result = export_harmonica_midi(source, destination)

        notes = [message for message in mido.MidiFile(destination).tracks[0]
                 if message.type in ('note_on', 'note_off')]
        self.assertEqual(result.exported_notes, 1)
        self.assertEqual([(m.type, m.time) for m in notes], [('note_on', 4), ('note_off', 1)])

    def test_repaired_note_across_tempo_boundary_uses_effective_tempo(self):
        midi = mido.MidiFile(type=0, ticks_per_beat=1000)
        midi.add_track().extend((
            mido.Message('note_on', note=60, time=320),
            mido.Message('note_off', note=60, time=1),
            mido.MetaMessage('set_tempo', tempo=250_000, time=79),
            mido.MetaMessage('set_tempo', tempo=1_000_000, time=0),
            mido.Message('note_on', note=62, time=200),
            mido.Message('note_off', note=62, time=1),
        ))
        source = self.save(midi)
        destination = self.directory / 'variable-tempo.mid'

        export_harmonica_midi(source, destination)

        exported = preprocess_midi(destination, MidiPreprocessOptions(short_note_strategy='keep'))
        self.assertEqual(exported.tempo_changes, ((400, 250_000), (400, 1_000_000)))
        self.assertEqual([(e.start_tick, e.end_tick) for e in exported.events], [(320, 440), (600, 680)])
        for event in exported.events:
            self.assertAlmostEqual(event.duration, 0.08)

    def test_export_preserves_rest_at_dropped_note_onset(self):
        for division in (480, -6360):
            with self.subTest(division=division):
                midi = mido.MidiFile(type=0, ticks_per_beat=division)
                track = midi.add_track()
                track.extend((
                    mido.Message('note_on', note=60, velocity=90, time=0),
                    mido.Message('note_on', note=127, velocity=90, time=480),
                    mido.Message('note_off', note=60, velocity=0, time=480),
                    mido.Message('note_off', note=127, velocity=0, time=0),
                    mido.Message('note_on', note=62, velocity=90, time=0),
                    mido.Message('note_off', note=62, velocity=0, time=480),
                    mido.MetaMessage('end_of_track', time=240),
                ))
                source = self.save(midi, f'dropped-onset-{division}.mid')
                destination = self.directory / f'dropped-onset-{division}-export.mid'

                result = export_harmonica_midi(
                    source, destination,
                    options=MidiPreprocessOptions(short_note_strategy='keep'),
                )

                self.assertEqual((result.exported_notes, result.dropped_notes), (2, 1))
                exported = mido.MidiFile(destination)
                tick = 0
                absolute = []
                for message in exported.tracks[0]:
                    tick += message.time
                    if message.type in ('note_on', 'note_off'):
                        absolute.append((tick, message.type, message.note))
                self.assertEqual(absolute, [
                    (0, 'note_on', 60),
                    (480, 'note_off', 60),
                    (960, 'note_on', 62),
                    (1440, 'note_off', 62),
                ])

    def test_manual_octave_shift_and_source_hash_check(self):
        source = self.save(self.make_midi((72, 74)))
        analysis = preprocess_midi(source, options=MidiPreprocessOptions(mode='auto'))
        destination = self.directory / 'manual.mid'

        result = export_harmonica_midi(
            source, destination, analysis=analysis, octave_shift=-24,
        )

        self.assertEqual(result.octave_shift, -24)
        exported = mido.MidiFile(destination)
        pitches = [message.note for message in exported.tracks[0]
                   if message.type == 'note_on' and message.velocity > 0]
        self.assertEqual(pitches, [48, 50])
        source.write_bytes(source.read_bytes() + b'changed')
        with self.assertRaisesRegex(ValueError, '文件已变化'):
            export_harmonica_midi(source, self.directory / 'stale.mid', analysis=analysis)

    def test_export_refuses_to_replace_source_or_existing_file(self):
        source = self.save(self.make_midi())
        original = source.read_bytes()
        with self.assertRaisesRegex(ValueError, '不能覆盖原始'):
            export_harmonica_midi(source, source, overwrite=True)
        destination = self.directory / 'exists.mid'
        destination.write_bytes(b'keep')
        with self.assertRaises(FileExistsError):
            export_harmonica_midi(source, destination)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(destination.read_bytes(), b'keep')

    def test_export_reports_source_digest(self):
        source = self.save(self.make_midi())
        result = export_harmonica_midi(source, self.directory / 'digest.mid')
        self.assertEqual(result.source_sha256, hashlib.sha256(source.read_bytes()).hexdigest())


if __name__ == '__main__':
    unittest.main()
