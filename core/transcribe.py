"""Offline audio -> melody -> single-track MIDI, preserving absolute onset times."""
from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path

import mido
import numpy as np
import soundfile as sf

from .score import ScoreEvent
from .mapping import Arrangement, plan_performance

RATE = 22050
HOP = 256
MAX_SECONDS = 600


@dataclass
class Transcription:
    data: bytes
    bpm: int | None
    detected: int
    written: int


def _check(cancel):
    if cancel and cancel.is_set():
        raise InterruptedError('已取消转谱')


def _center(samples):
    # Attenuate stereo side energy per frequency bin. This is not a voice classifier.
    if samples.shape[1] != 2:
        raise ValueError('提取中央声部需要双声道音频')
    mid = samples.mean(axis=1)
    side = (samples[:, 0] - samples[:, 1]) * .5
    window = np.sqrt(np.hanning(2048))
    result = np.zeros_like(mid)
    for i in range(0, len(mid)-2047, 1024):
        section = slice(i, i + 2048)
        signal = np.fft.rfft(mid[section] * window)
        background = np.fft.rfft(side[section] * window)
        ratio = np.abs(background) / (np.abs(signal) + 1e-8)
        mask = np.clip(1 - ratio ** 2, 0, 1)
        result[section] += np.fft.irfft(signal * mask) * window
    return result


def _read(path, center, cancel):
    with sf.SoundFile(path) as stream:
        if (stream.channels not in (1, 2) or not 8000 <= stream.samplerate <= 192000
                or not 0 < stream.frames <= MAX_SECONDS * stream.samplerate):
            raise ValueError('需要 10 分钟以内、8–192 kHz 的单声道或立体声音频')
        blocks = []
        for i in range(MAX_SECONDS + 1):
            block = stream.read(stream.samplerate, dtype="float32", always_2d=True)
            if not len(block):
                break
            _check(cancel)
            if i >= MAX_SECONDS:
                raise ValueError('音频超过 10 分钟')
            if not np.isfinite(block).all():
                raise ValueError('音频中有无效采样')
            count = round(len(block) * RATE / stream.samplerate)
            times = np.arange(count) * stream.samplerate / RATE
            index = np.arange(len(block))
            blocks.append(np.column_stack([np.interp(times, index, x) for x in block.T]).astype('f'))
        if not blocks:
            raise ValueError('音频为空')
        data = np.concatenate(blocks)
    y = _center(data) if center else data.mean(axis=1)
    if len(y) < RATE // 10:
        raise ValueError('音频过短')
    y -= y.mean()
    peak = np.max(np.abs(y))
    if peak < 1e-5:
        raise ValueError('未检测到有效声音')
    return y / peak


def _periodic_pitch(y, cancel, progress):
    """Estimate a dominant periodic pitch using a normalized difference function."""
    frame = 1536
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(y, frame // 2), frame)[::HOP]
    pitches, powers = [], []
    lags = np.arange(1, 330)
    for start in range(0, len(frames), 128):
        _check(cancel)
        progress(10 + int(70 * start / len(frames)))
        x = frames[start:start + 128].astype('d')
        energy = np.pad(np.cumsum(x*x, axis=1), ((0, 0), (1, 0)))
        powers.extend(np.sqrt(energy[:, -1] / frame))
        spectrum = np.fft.rfft(x, 4096)
        corr = np.fft.irfft(abs(spectrum)**2)
        diff = energy[:, -1:] - energy[:, lags] + energy[:, frame-lags] - 2*corr[:, lags]
        norm = diff * lags / np.maximum(np.cumsum(diff, axis=1), 1e-10)
        for row in norm:
            valleys = np.flatnonzero((row[1:-1] <= row[:-2]) & (row[1:-1] < row[2:])
                                     & (row[1:-1] < .22)) + 1
            valleys = valleys[valleys >= 13]
            if not len(valleys):
                pitches.append(0)
                continue
            k = valleys[0]
            a, b, c = row[k-1:k+2]
            period = k + 1 + .5*(a-c) / max(a-2*b+c, 1e-10)
            pitches.append(round(69 + 12 * math.log2(RATE / period / 440)))
    powers = np.array(powers)
    pitches = np.where(powers > .035 * np.percentile(powers, 98), pitches, 0)
    return pitches, powers, np.zeros(len(powers), dtype=bool)


def _bpm(envelope):
    rise = np.maximum(0, np.diff(envelope))
    if len(rise) < 3*RATE/HOP or np.max(rise) <= 1e-6:
        return None
    rise = np.convolve(rise, [.25, .5, .25], mode='same')
    rise -= rise.mean()
    size = 1 << (2 * len(rise)).bit_length()
    corr = np.fft.irfft(abs(np.fft.rfft(rise, size))**2)
    low, high = round(60 * RATE/HOP/190), round(60 * RATE/HOP/60)
    peak = low + np.argmax(corr[low:high+1])
    half = round(peak / 2)
    if peak >= 2 * low and corr[half] > .85 * corr[peak]:
        peak = half
    if corr[peak] < .16 * corr[0]:
        return None
    return round(60 * RATE / HOP / peak)


def _segment(pitches, power, attacks, length):
    smooth = np.median(np.lib.stride_tricks.sliding_window_view(
        np.pad(pitches, 2, mode='edge'), 5), axis=1).astype(int)
    edges = np.flatnonzero((np.diff(smooth) != 0) | attacks[1:]) + 1
    events = []
    start = 0
    for stop in [*edges, len(smooth)]:
        pitch = int(smooth[start])
        at = start * HOP/RATE
        duration = min(length, stop * HOP/RATE) - at
        if pitch and duration >= .055:
            velocity = min(118, 52 + round(80 * float(power[start:stop].mean())))
            if (events and pitch == events[-1].pitch and not attacks[start]
                    and at - events[-1].start - events[-1].duration < .045):
                events[-1].duration = at + duration - events[-1].start
            else:
                events.append(ScoreEvent(pitch, at, duration, velocity))
        start = stop
    return events


def melody_midi(events, bpm):
    plan = plan_performance(events, octave_only=True, arrangement=Arrangement('full', 'score', True))
    if not plan.notes:
        raise ValueError('未找到稳定的旋律，请尝试清唱、独奏或更清晰的人声')
    midi = mido.MidiFile(type=0, ticks_per_beat=1920)
    track = midi.add_track()
    tempo = mido.bpm2tempo(bpm or 120)
    track.append(mido.MetaMessage('set_tempo', tempo=tempo))
    track.append(mido.Message('program_change', program=22))
    previous = 0
    for note in plan.notes:
        start = round(mido.second2tick(note.start, midi.ticks_per_beat, tempo))
        end = round(mido.second2tick(note.start + note.duration, midi.ticks_per_beat, tempo))
        track.append(mido.Message('note_on', note=note.pitch, velocity=95, time=start - previous))
        track.append(mido.Message('note_off', note=note.pitch, velocity=0, time=end - start))
        previous = end
    out = io.BytesIO()
    midi.save(file=out)
    return Transcription(out.getvalue(), bpm, len(events), len(plan.notes))


def transcribe(path: Path, *, center=False, neural=False, cancel=None, progress=lambda n: None):
    _check(cancel)
    progress(1)
    y = _read(path, center, cancel)
    _check(cancel)
    if neural:
        from .neural import infer
        pitches, power, attacks = infer(y, cancel, progress)
    else:
        pitches, power, attacks = _periodic_pitch(y, cancel, progress)
    _check(cancel)
    progress(85)
    events = _segment(pitches, power, attacks, len(y)/RATE)
    bpm = _bpm(power)
    if len(events) >= 5:
        intervals = np.diff([n.start for n in events])
        beat = float(np.median(intervals))
        if (.32 <= beat <= 1 and np.mean(abs(intervals - beat) < .04) >= .8
                and (not bpm or abs(bpm*beat - 30) < 2)):
            bpm = round(60 / float(np.mean(intervals[abs(intervals-beat) < .04])))
    result = melody_midi(events, bpm)
    _check(cancel)
    progress(100)
    return result
