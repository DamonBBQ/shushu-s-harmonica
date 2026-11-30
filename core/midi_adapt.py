from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import mido

from .mapping import OCTAVE_SHIFTS, RANGE_HIGH, RANGE_LOW, OctaveFit, fit_octave
from .midi_preprocess import (
    _MAX_MIDI_BYTES,
    _smpte_parameters,
    MidiAnalysisResult,
    MidiNoteEvent,
    MidiPreprocessOptions,
    preprocess_midi,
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

    snapshot = source.read_bytes()
    if len(snapshot) > _MAX_MIDI_BYTES:
        raise ValueError('MIDI 文件超过 64 MiB 限制，请先拆分或精简后再导出')
    source_hash = hashlib.sha256(snapshot).hexdigest()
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

    tempo_map = _tempo_map(analysis.tempo_changes)
    for event, pitch, next_start in events:
        start_tick = event.start_tick
        if event.end_tick is not None and event.end_tick >= start_tick:
            end_tick = event.end_tick
        else:
            end_tick = _seconds_to_tick(
                event.start + event.duration, analysis.ticks_per_beat, tempo_map,
            )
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


def _tempo_map(changes: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    for tick, tempo in changes:
        if result and result[-1][0] == tick:
            result[-1] = (tick, tempo)
        else:
            result.append((tick, tempo))
    if not result or result[0][0] != 0:
        result.insert(0, (0, 500_000))
    return result


def _seconds_to_tick(
    seconds: float,
    ticks_per_beat: int,
    tempo_map: Sequence[tuple[int, int]],
) -> int:
    if seconds <= 0:
        return 0
    smpte = _smpte_parameters(ticks_per_beat)
    if smpte is not None:
        frame_rate, ticks_per_frame = smpte
        return max(1, round(seconds * frame_rate * ticks_per_frame))
    current_tick = 0
    current_time = 0.0
    tempo = 500_000
    for tick, next_tempo in tempo_map:
        if tick > current_tick:
            segment_end = current_time + mido.tick2second(
                tick - current_tick, ticks_per_beat, tempo,
            )
            if seconds <= segment_end + 1e-9:
                elapsed_ticks = (seconds - current_time) * ticks_per_beat * 1_000_000 / tempo
                return current_tick + max(1, round(elapsed_ticks))
            current_time = segment_end
            current_tick = tick
        tempo = next_tempo
    elapsed_ticks = (seconds - current_time) * ticks_per_beat * 1_000_000 / tempo
    return current_tick + max(1, round(elapsed_ticks))
