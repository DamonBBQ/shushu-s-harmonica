from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from .midi_preprocess import (
    MIDI_SUFFIXES,
    MidiAnalysisResult,
    MidiNoteEvent,
    MidiPreprocessOptions,
    preprocess_midi,
)

SCORE_SUFFIXES = (*MIDI_SUFFIXES, '.txt')
_NOTE_OFFSETS = (0, 2, 4, 5, 7, 9, 11)
_TXT_TOKEN = re.compile(r'([b#^]*)([0-8i])(-*)', re.IGNORECASE)
# Accept Chinese IME punctuation without folding unrelated glyphs (e.g. ①)
# or rewriting the title supplied by the user.
_TXT_SYMBOLS = str.maketrans({
    **{code: code - 0xFEE0 for code in range(ord('！'), ord('～') + 1)},
    '♯': '#', '−': '-',
})
_ARTIST_GENERIC = re.compile(
    r'三角洲|口琴|适配|演奏|单轨|单音|片段|副歌|简化|完整版|完美版|简洁版|调教|'
    r'ff14|vocaloid|midi|^(?:版|伴奏|旋律|主旋律|独奏|合奏|精选|合集|改编|纯音乐)$',
    re.IGNORECASE,
)
_ARTIST_BRACKETS = re.compile(
    r'[【\[（(]([^【\[\]（）()]+)[】\]）)]|[\{｛]([^{}｛｝]+)[\}｝]'
)
_ARTIST_SUFFIX = re.compile(r'\s*(?:[\(（][^()（）]*[\)）]|\s+\d+)\s*$')


@dataclass
class ScoreEvent:
    pitch: int
    start: float
    duration: float
    velocity: int = 80
    alternatives: tuple[ScoreEvent, ...] = field(default=(), repr=False)


@dataclass
class Score:
    name: str
    events: list[ScoreEvent]
    length: float
    source_sha256: str | None = None
    midi_analysis: MidiAnalysisResult | None = field(default=None, repr=False, compare=False)


def load_score(
    path: str | Path,
    *,
    midi_options: MidiPreprocessOptions | None = None,
    cache_dir: str | Path | None = None,
    source_sha256: str | None = None,
) -> Score:
    path = Path(path)
    if is_midi_path(path):
        return load_midi(
            path, options=midi_options, cache_dir=cache_dir, source_sha256=source_sha256,
        )
    return load_txt(path, source_sha256=source_sha256)


def is_midi_path(path: str | Path) -> bool:
    return Path(path).suffix.lower() in MIDI_SUFFIXES


def score_artist_candidates(name: str) -> tuple[str, ...]:
    stem = Path(name).stem.strip()
    candidates: list[str] = []

    def add(value: str) -> None:
        value = _ARTIST_SUFFIX.sub('', value).strip(' \t-_—－·')
        if (len(value) < 2 or len(value) > 24 or value.isdigit()
                or _ARTIST_GENERIC.search(value) or value in candidates):
            return
        candidates.append(value)

    for match in _ARTIST_BRACKETS.finditer(stem):
        add(next(group for group in match.groups() if group is not None))

    stem = _ARTIST_BRACKETS.sub('', stem).strip()
    for separator in (' - ', '—', '－'):
        if separator in stem:
            left, right = stem.rsplit(separator, 1)
            add(right)
            add(left)
            stem = right
            break
    else:
        if '--' in stem:
            left, right = stem.rsplit('--', 1)
            add(right)
            add(left)
            stem = right
        elif stem.count('-') == 1:
            left, right = stem.split('-', 1)
            add(right)
            add(left)
            stem = right

    tokens = stem.split()
    for size in range(1, min(3, len(tokens)) + 1):
        if len(tokens) >= size:
            add(' '.join(tokens[:size]))
            add(' '.join(tokens[-size:]))
    return tuple(candidates)


def assign_score_artists(names: Iterable[str], minimum: int = 3) -> dict[str, str]:
    unique_names = tuple(dict.fromkeys(names))
    candidates = {name: score_artist_candidates(name) for name in unique_names}
    counts = Counter(
        artist for values in candidates.values() for artist in set(values)
    )
    assignments: dict[str, str] = {}
    for name, values in candidates.items():
        eligible = [artist for artist in values if counts[artist] >= minimum]
        if eligible:
            assignments[name] = max(eligible, key=counts.__getitem__)
    return assignments


def load_midi(
    path: str | Path,
    *,
    options: MidiPreprocessOptions | None = None,
    cache_dir: str | Path | None = None,
    source_sha256: str | None = None,
) -> Score:
    path = Path(path)
    analysis = preprocess_midi(
        path, options, cache_dir=cache_dir, source_sha256=source_sha256,
    )
    return Score(
        name=path.stem,
        events=[_to_score_event(event) for event in analysis.events],
        length=analysis.length,
        source_sha256=analysis.source_sha256,
        midi_analysis=analysis,
    )


def _to_score_event(event: MidiNoteEvent) -> ScoreEvent:
    return ScoreEvent(
        pitch=event.pitch,
        start=event.start,
        duration=event.duration,
        velocity=event.velocity,
        alternatives=tuple(_to_score_event(item) for item in event.alternatives),
    )


def load_txt(path: str | Path, *, source_sha256: str | None = None) -> Score:
    path = Path(path)
    snapshot = path.read_bytes()
    source_hash = hashlib.sha256(snapshot).hexdigest()
    if source_sha256 is not None and source_hash != source_sha256:
        raise ValueError('曲谱文件已变化，请重新选择后再解析')
    try:
        text = snapshot.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValueError('简谱 TXT 无法读取，请将文件另存为 UTF-8 编码') from exc
    title = path.stem
    bpm = 100
    grid = 1
    body: list[tuple[int, str]] = []

    for line_number, raw in enumerate(text.splitlines(), 1):
        line = re.split(r'[/／]{2}', raw, maxsplit=1)[0].strip()
        if not line:
            continue
        fields = re.split('[=＝]', line, maxsplit=1)
        header = fields[0].translate(_TXT_SYMBOLS).strip().upper() if len(fields) == 2 else ''
        if header == 'TITLE':
            title = fields[1].strip() or title
        elif header == 'BPM':
            try:
                tempo_value = float(fields[1].translate(_TXT_SYMBOLS))
            except ValueError as exc:
                raise ValueError(f'第 {line_number} 行的 BPM 必须是数字') from exc
            if not isfinite(tempo_value):
                raise ValueError(f'第 {line_number} 行的 BPM 必须是有限数字')
            bpm = round(max(20, min(300, tempo_value)))
        elif header == 'GRID':
            try:
                grid = max(1, min(16, int(fields[1].translate(_TXT_SYMBOLS))))
            except ValueError as exc:
                raise ValueError(f'第 {line_number} 行的 GRID 必须是整数') from exc
        elif re.match(r'@format(?:\s|=|$)', line, re.IGNORECASE):
            raise ValueError(f'第 {line_number} 行声明了暂不支持的 @format 曲谱，请导入 MIDI 或基本简谱 TXT')
        elif '键位标记' in line or re.match(r'小节\s+\d+\s*\(', line):
            raise ValueError(f'第 {line_number} 行识别到键位文本谱，请转换为 MIDI 或基本简谱 TXT 后导入')
        else:
            body.append((line_number, line))

    unit = 60.0 / bpm / grid
    cursor = 0.0
    events: list[ScoreEvent] = []
    last_event: ScoreEvent | None = None

    for line_number, line in body:
        for original in re.split(r'[\s|｜]+', line):
            if not original:
                continue
            token = original.translate(_TXT_SYMBOLS)
            if set(token) == {'-'}:
                if cursor == 0:
                    raise ValueError(f'第 {line_number} 行的 {original!r} 前需要有音符或休止符')
                extension = len(token) * unit
                if last_event is not None:
                    last_event.duration += extension
                cursor += extension
                continue
            match = _TXT_TOKEN.fullmatch(token)
            if not match:
                raise ValueError(f'第 {line_number} 行含有无法识别的记号 {original!r}')
            prefix, symbol, trailing = match.groups()
            prefix, symbol = prefix.lower(), symbol.lower()
            duration = (1 + len(trailing)) * unit
            if symbol == '0':
                cursor += duration
                last_event = None
                continue
            is_high_do = symbol in ('8', 'i')
            degree = 1 if is_high_do else int(symbol)
            octave = prefix.count('^') - prefix.count('b') + (1 if is_high_do else 0)
            pitch = 60 + octave * 12 + _NOTE_OFFSETS[degree - 1] + (1 if '#' in prefix else 0)
            event = ScoreEvent(pitch=pitch, start=cursor, duration=duration)
            events.append(event)
            cursor += duration
            last_event = event

    if not events:
        raise ValueError('TXT 中没有可解析的音符（支持 1-7、8/i、b 降调、^ 升调、# 半音、0 休止、- 延长）')

    return Score(name=title, events=events, length=cursor, source_sha256=source_hash)
