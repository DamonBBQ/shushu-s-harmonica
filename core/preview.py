"""Local audition. Render only the requested block, never the entire song."""
from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass

from .mapping import MIN_HOLD_MS, PREP_MS, PlayNote


@dataclass(frozen=True)
class Tone:
    start: float
    end: float
    pitch: int
    level: float


def tones(events, speed: float) -> list[Tone]:
    result = []
    for event in events:
        start = event.start / speed
        end = (event.start + event.duration) / speed
        if isinstance(event, PlayNote):
            start += PREP_MS / 1000
            end = max(start + MIN_HOLD_MS / 1000, end - event.gap_ms / 1000)
            level = .8
        else:
            level = math.sqrt(event.velocity / 127)
        if end > start:
            result.append(Tone(start, end, event.pitch, level))
    return sorted(result, key=lambda tone: tone.start)


class Synth:
    def __init__(self, events, speed, piano=False, rate=44100):
        self.tones = tones(events, speed)
        self.starts = [n.start for n in self.tones]
        self.rate = rate
        self.piano = piano
        self.seek(0)

    def seek(self, seconds):
        self.frame = round(seconds * self.rate)
        self.index = bisect_left(self.starts, seconds)
        self.active = [n for n in self.tones[:self.index] if n.end > seconds][-32:]

    def render(self, frames):
        import numpy as np

        start = self.frame / self.rate
        end = (self.frame + frames) / self.rate
        self.active = [n for n in self.active if n.end > start]
        stop = bisect_left(self.starts, end, self.index)
        self.active.extend(self.tones[max(self.index, stop - 32):stop])
        self.index = stop
        self.active = self.active[-32:]
        buf = np.zeros(frames)
        for n in self.active:
            first = max(0, round(n.start * self.rate) - self.frame)
            last = min(frames, round(n.end * self.rate) - self.frame)
            if last <= first:
                continue
            t = (np.arange(first, last) + self.frame) / self.rate - n.start
            freq = 440 * 2 ** ((n.pitch - 69) / 12)
            angle = 2 * math.pi * freq * t
            env = np.clip(np.minimum(t / .004, (n.end - n.start - t) / .009), 0, 1)
            if self.piano:
                signal = np.sin(angle) + .38 * np.sin(2.001 * angle) * np.exp(-4 * t)
                env *= np.exp(-2.6 * t)
            else:
                signal = np.sin(angle) + .27 * np.sin(2 * angle) + .16 * np.sin(3 * angle)
            buf[first:last] += signal * env * n.level
        self.frame += frames
        return (np.tanh(buf * .38) * 24576).astype('<i2')
