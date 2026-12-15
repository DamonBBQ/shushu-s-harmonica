from __future__ import annotations

import os
import tempfile
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

import mido

from .mapping import OCTAVE_SHIFTS, RANGE_HIGH, RANGE_LOW, fit_octave
from .midi_preprocess import (
    _smpte_parameters,
    MidiAnalysisResult,
    MidiNoteEvent,
    MidiPreprocessOptions,
    preprocess_midi,
    sha256_file,
)


@dataclass(frozen=True)
class MidiExportResult:
    path: Path
    source_sha256: str
    octave_shift: int
    exported_notes: int
    dropped_notes: int


def export_harmonica_midi(
    source: str | Path,
    destination: str | Path,
    *,
    options: MidiPreprocessOptions | Mapping[str, object] | None = None,
    analysis: MidiAnalysisResult | None = None,
    octave_shift: int | None = None,
    cache_dir: str | Path | None = None,
    overwrite: bool = False,
) -> MidiExportResult:
    source = Path(source).resolve()
    destination = Path(destination).resolve()
    if source == destination:
        raise ValueError('导出路径不能覆盖原始 MIDI 文件')
    if destination.exists() and not overwrite:
        raise FileExistsError(f'导出文件已存在：{destination.name}')
    if octave_shift is not None and octave_shift not in OCTAVE_SHIFTS:
        raise ValueError('八度摆位只能是 0、-12、+12、-24 或 +24 半音')

    source_hash = sha256_file(source, midi_limit=True)
    if analysis is None:
        analysis = preprocess_midi(
            source, options, cache_dir=cache_dir, source_sha256=source_hash,
        )
    elif analysis.source_sha256 != source_hash:
        raise ValueError('曲谱文件已变化，请重新选择后再导出')

    fit = fit_octave(event.pitch for event in analysis.events)
    shift = fit.shift if octave_shift is None else octave_shift
    selected = _select_export_events(analysis.events, shift)
    if not selected:
        raise ValueError('当前八度摆位下没有可演奏的音符')

    output = mido.MidiFile(type=0, ticks_per_beat=analysis.ticks_per_beat)
    track = output.add_track()
    absolute = _absolute_messages(analysis, selected, shift)
    end_tick = max(
        analysis.track_end_tick,
        max((event[0] for event in absolute), default=0),
    )
    absolute.append((end_tick, 3, len(absolute), mido.MetaMessage('end_of_track')))
    previous_tick = 0
    for tick, _priority, _order, message in sorted(absolute, key=lambda item: item[:3]):
        track.append(message.copy(time=tick - previous_tick))
        previous_tick = tick

    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f'.{destination.stem}-', suffix='.mid', dir=destination.parent,
    )
    os.close(descriptor)
    try:
        output.save(temporary)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return MidiExportResult(
        path=destination,
        source_sha256=source_hash,
        octave_shift=shift,
        exported_notes=len(selected),
        dropped_notes=len(analysis.events) - len(selected),
    )


def _select_export_events(
    events: Sequence[MidiNoteEvent], shift: int,
) -> list[tuple[MidiNoteEvent, int, int | None]]:
    ordered = sorted(events, key=lambda event: (event.start_tick, event.start, event.pitch))
    selected = []
    for index, event in enumerate(ordered):
        pitch = event.pitch + shift
        if RANGE_LOW <= pitch <= RANGE_HIGH and event.duration > 0:
            next_start = ordered[index + 1].start_tick if index + 1 < len(ordered) else None
            selected.append((event, pitch, next_start))
    return selected


def _absolute_messages(
    analysis: MidiAnalysisResult,
    events: Sequence[tuple[MidiNoteEvent, int, int | None]],
    shift: int,
) -> list[tuple[int, int, int, mido.Message]]:
    messages: list[tuple[int, int, int, mido.Message]] = [
        (0, 0, 0, mido.MetaMessage('track_name', name='Harmonica melody')),
        (0, 0, 1, mido.MetaMessage('text', text=f'Harmonica mono; octave shift {shift:+d}')),
    ]
    order = 2
    for tick, tempo in analysis.tempo_changes:
        messages.append((tick, 0, order, mido.MetaMessage('set_tempo', tempo=tempo)))
        order += 1
    for tick, numerator, denominator, clocks, thirty_seconds in analysis.time_signatures:
        messages.append((tick, 0, order, mido.MetaMessage(
            'time_signature',
            numerator=numerator,
            denominator=denominator,
            clocks_per_click=clocks,
            notated_32nd_notes_per_beat=thirty_seconds,
        )))
        order += 1
    for tick, key in analysis.key_signatures:
        messages.append((tick, 0, order, mido.MetaMessage('key_signature', key=key)))
        order += 1

    to_tick = _tick_converter(analysis)
    for event, pitch, next_start in events:
        start_tick = event.start_tick
        if event.end_tick is not None and event.end_tick >= start_tick:
            end_tick = event.end_tick
        else:
            # A repaired note may be shorter than half a tick in a coarse MIDI.
            end_tick = max(start_tick + 1, to_tick(event.start + event.duration))
        if next_start is not None:
            end_tick = min(end_tick, next_start)
        if end_tick <= start_tick:
            continue
        velocity = max(1, min(127, event.velocity))
        messages.append((start_tick, 2, order, mido.Message(
            'note_on', channel=0, note=pitch, velocity=velocity,
        )))
        order += 1
        messages.append((end_tick, 1, order, mido.Message(
            'note_off', channel=0, note=pitch, velocity=0,
        )))
        order += 1
    return messages


def _tick_converter(analysis: MidiAnalysisResult) -> Callable[[float], int]:
    """Index tempo boundaries once instead of rescanning them for every repaired note."""
    ticks_per_beat = analysis.ticks_per_beat
    smpte = _smpte_parameters(ticks_per_beat)
    if smpte is not None:
        frame_rate, ticks_per_frame = smpte
        return lambda seconds: round(seconds * frame_rate * ticks_per_frame)

    tempos = analysis.effective_tempos
    starts = [0.0]
    for (tick, tempo), (next_tick, _) in zip(tempos, tempos[1:]):
        starts.append(starts[-1] + mido.tick2second(next_tick - tick, ticks_per_beat, tempo))

    def to_tick(seconds: float) -> int:
        index = bisect_right(starts, seconds) - 1
        tick, tempo = tempos[index]
        return tick + round((seconds - starts[index]) * ticks_per_beat * 1_000_000 / tempo)

    return to_tick
