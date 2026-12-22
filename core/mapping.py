from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from math import inf, isfinite
from typing import Iterable

from .score import ScoreEvent

KEY_LABELS = ('Z', 'X', 'C', 'V', 'B', 'N', 'M', ',')
KEY_SCANCODES = (0x2C, 0x2D, 0x2E, 0x2F, 0x30, 0x31, 0x32, 0x33)

BASE_OCTAVE = 4
RANGE_LOW = 48
RANGE_HIGH = 85
OCTAVE_SHIFTS = (0, -12, 12, -24, 24)
PREP_MS = 12
MIN_HOLD_MS = 40
DEFAULT_GAP_MS = 20
_SHORT_NOTE_THRESHOLD = 0.072

_NATURAL_KEY = {0: 0, 2: 1, 4: 2, 5: 3, 7: 4, 9: 5, 11: 6}
_SHARP_BASE = {1: 0, 3: 2, 6: 5, 8: 7, 10: 9}


@dataclass(frozen=True)
class PlayNote:
    start: float
    duration: float
    key_index: int
    shift: int = 0
    sharp: bool = False
    gap_ms: int = DEFAULT_GAP_MS

    @property
    def pitch(self) -> int:
        return 60 + (0, 2, 4, 5, 7, 9, 11, 12)[self.key_index] + 12 * self.shift + int(self.sharp)


@dataclass(frozen=True)
class OctaveFit:
    shift: int
    playable: int
    total: int
    source_low: int
    source_high: int
    target_low: int
    target_high: int

    @property
    def dropped(self) -> int:
        return self.total - self.playable


def describe_action(note: PlayNote) -> str:
    mods = []
    if note.shift < 0:
        mods.append('降八度')
    elif note.shift > 0:
        mods.append('升八度')
    if note.sharp:
        mods.append('升半音')
    label = KEY_LABELS[note.key_index]
    return label + ('（' + '+'.join(mods) + '）' if mods else '')


def auto_transpose(pitches: Iterable[int]) -> int:
    counts = Counter(pitches)
    best_t, best_hits = 0, -1
    for t in range(-30, 31):
        hits = sum(counts[pitch] for pitch in range(RANGE_LOW - t, RANGE_HIGH - t + 1))
        if hits > best_hits or (hits == best_hits and abs(t) < abs(best_t)):
            best_t, best_hits = t, hits
    return best_t


def fit_octave(pitches: Iterable[int]) -> OctaveFit:
    values = tuple(pitches)
    if not values:
        return OctaveFit(0, 0, 0, 0, 0, 0, 0)
    source_low, source_high = min(values), max(values)
    best_shift = 0
    best_playable = -1
    for shift in OCTAVE_SHIFTS:
        playable = sum(RANGE_LOW <= pitch + shift <= RANGE_HIGH for pitch in values)
        if playable > best_playable:
            best_shift, best_playable = shift, playable
    target = [pitch + best_shift for pitch in values if RANGE_LOW <= pitch + best_shift <= RANGE_HIGH]
    return OctaveFit(
        shift=best_shift,
        playable=len(target),
        total=len(values),
        source_low=source_low,
        source_high=source_high,
        target_low=min(target) if target else 0,
        target_high=max(target) if target else 0,
    )


def _fold(pitch: int) -> int:
    if pitch < RANGE_LOW:
        return RANGE_LOW + (pitch - RANGE_LOW) % 12
    if pitch > RANGE_HIGH:
        return RANGE_HIGH - (RANGE_HIGH - pitch) % 12
    return pitch


def to_action(pitch: int) -> tuple[int, int, bool]:
    if not RANGE_LOW <= pitch <= RANGE_HIGH:
        raise ValueError(f'MIDI 音高 {pitch} 超出游戏音域 {RANGE_LOW}～{RANGE_HIGH}')
    pc = pitch % 12
    octave = pitch // 12 - 1
    shift = octave - BASE_OCTAVE
    # 最高音区只支持 do / #do：C6 = 逗号+右键，C#6 再按中键
    if pc in (0, 1) and octave > BASE_OCTAVE:
        return 7, 1 if octave > BASE_OCTAVE + 1 else 0, pc == 1
    if pc in _SHARP_BASE:
        return _NATURAL_KEY[_SHARP_BASE[pc]], shift, True
    return _NATURAL_KEY[pc], shift, False


STYLES = {'score': '原谱', 'natural': '自然', 'lyric': '抒情', 'bright': '欢快', 'fast': '极速'}
RANGES = {'original': '原调优先', 'smart': '智能移调', 'full': '完整演奏'}


@dataclass(frozen=True)
class Arrangement:
    mode: str = 'original'
    style: str = 'score'
    repair: bool = False

    def __post_init__(self):
        if (self.mode not in RANGES or self.style not in STYLES
                or type(self.repair) is not bool):
            raise ValueError('无效的演奏设置')


@dataclass
class Performance:
    notes: list[PlayNote]
    applied: int
    dense: list[float]
    outside: list[float]
    advanced: int = 0
    folded: int = 0

    @property
    def lost(self):
        return len(self.dense) + len(self.outside)


def _select(candidates, next_start, required):
    repairable = None
    for candidate in candidates:
        available = next_start - candidate.start
        duration = min(candidate.duration, available)
        if duration + 1e-9 >= required:
            return candidate, duration
        if (candidate.duration + 1e-9 < _SHORT_NOTE_THRESHOLD
                and available + 1e-9 >= required
                and (repairable is None or candidate.duration > repairable[0].duration)):
            repairable = (candidate, min(required, available))
    return repairable


def _restore(groups, slots, speed):
    """Keep existing attacks fixed. Reserve space before a softer grace note chain."""
    previous = []
    last = -inf
    for slot in slots:
        previous.append(last)
        if slot:
            last = slot[0].start
    span = .060 * speed
    count = 0
    following = None
    for i in reversed(range(len(slots))):
        if slots[i]:
            following = slots[i][0]
            continue
        event = groups[i][1][0]
        if (not following or event.alternatives or event.velocity > following.velocity
                or event.start >= following.start):
            continue
        start = following.start - span
        if start < 0 or start - previous[i] < span - 1e-9:
            continue
        if 0 < event.start - start <= .024 * speed + 1e-9:
            following = replace(event, start=start, duration=span)
            slots[i] = (following, span)
            count += 1
    return count


def _smart_shift(events, transpose):
    # Prefer the original key when coverage ties. Weight sustained melody notes
    # above ornaments only as a tie breaker.
    counts, weights = Counter(), Counter()
    for event, duration in events:
        pitch = event.pitch + transpose
        counts[pitch] += 1
        weights[pitch] += min(duration, 1) * event.velocity

    def quality(shift):
        fits = [p for p in counts if RANGE_LOW <= p + shift <= RANGE_HIGH]
        return (sum(counts[p] for p in fits), shift % 12 == 0,
                sum(weights[p] for p in fits), -abs(shift))
    return max(range(-30, 31), key=quality)


def _articulate(notes, style, speed):
    for i, note in enumerate(notes):
        nxt = notes[i + 1] if i + 1 < len(notes) else None
        interval = (nxt.start - note.start) / speed if nxt else inf
        length = note.duration / speed
        rest = interval - length
        repeated = nxt and note.pitch == nxt.pitch
        if style == 'lyric':
            gap = 24 if repeated else 8
            if not repeated and rest < .065:
                length = interval
        elif style == 'natural':
            gap = 30 if repeated else (24 if rest > .12 else 12)
            if not repeated and rest < .035:
                length = interval
        elif style == 'bright':
            gap = 28 if repeated else 20
            length -= min(.080, .16 * length)
        else:  # Keep more room for short attacks at high speed.
            gap = 10 if interval < .125 else 16
        duration = min(interval, max((PREP_MS + MIN_HOLD_MS) / 1000, length))
        notes[i] = replace(note, duration=duration * speed, gap_ms=gap)


def plan_performance(events: Iterable[ScoreEvent], transpose: int = 0, auto_fit: bool = True,
                     *, speed: float = 1.0, octave_only: bool = False,
                     arrangement: Arrangement = Arrangement()) -> Performance:
    if not isfinite(speed) or speed <= 0:
        raise ValueError('播放速度必须为有限的正数')
    groups = []
    for event in events:
        candidates = (event, *event.alternatives)
        groups.append((min(candidate.start for candidate in candidates), candidates))
    groups.sort(key=lambda group: group[0])
    if not groups:
        return Performance([], 0, [], [])
    required = (PREP_MS + MIN_HOLD_MS) / 1000 * speed
    slots = [_select(group, groups[i+1][0] if i+1 < len(groups) else inf, required)
             for i, (_, group) in enumerate(groups)]
    advanced = _restore(groups, slots, speed) if arrangement.repair else 0
    playable = [slot for slot in slots if slot]
    applied = transpose
    if auto_fit:
        if arrangement.mode == 'smart':
            applied += _smart_shift(playable, transpose)
        elif octave_only or arrangement.mode == 'full':
            applied += fit_octave(group[0].pitch + transpose for _, group in groups).shift
        else:
            applied += auto_transpose(e.pitch + transpose for e, _ in playable)
    result = Performance([], applied, [g[0] for g, slot in zip(groups, slots) if not slot],
                         [], advanced)
    for i, (event, duration) in enumerate(playable):
        pitch = event.pitch + applied
        if not RANGE_LOW <= pitch <= RANGE_HIGH:
            if arrangement.mode != 'full' and (octave_only or arrangement.mode == 'smart'):
                result.outside.append(event.start)
                continue
            pitch = _fold(pitch)
            result.folded += 1
        if i + 1 < len(playable):
            duration = min(duration, playable[i + 1][0].start - event.start)
        result.notes.append(PlayNote(event.start, duration, *to_action(pitch)))
    if arrangement.style != 'score':
        _articulate(result.notes, arrangement.style, speed)
    return result


def build_play_notes(events: Iterable[ScoreEvent], transpose: int = 0,
                     auto_fit: bool = True, *, speed: float = 1.0,
                     octave_only: bool = False) -> tuple[list[PlayNote], int, int]:
    plan = plan_performance(events, transpose, auto_fit, speed=speed, octave_only=octave_only)
    return plan.notes, plan.applied, plan.lost
