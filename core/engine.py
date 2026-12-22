from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Sequence

from .input_backend import InputBackend
from .mapping import DEFAULT_GAP_MS, MIN_HOLD_MS, PREP_MS, PlayNote

_GAP = DEFAULT_GAP_MS / 1000.0
_PREP = PREP_MS / 1000.0
_MIN_HOLD = MIN_HOLD_MS / 1000.0
_MIN_PLAYABLE = _PREP + _MIN_HOLD
_TIME_EPSILON = 1e-9
_POLL_INTERVAL = 0.005


@dataclass
class PlaybackOptions:
    speed: float = 1.0
    loop: bool = False
    countdown: float = 3.0
    require_foreground: bool = True
    score_length: float | None = None


class _Stopped(Exception):
    pass


class _Paused(Exception):
    def __init__(self, state: str, observed_at: float):
        self.state = state
        self.observed_at = observed_at


class Player:
    def __init__(self, backend: InputBackend,
                 on_state: Callable[[str], None],
                 on_log: Callable[[str], None],
                 foreground_ok: Callable[[], bool] | None = None,
                 on_progress: Callable[[int, int, PlayNote], None] | None = None):
        self._backend = backend
        self._on_state = on_state
        self._on_log = on_log
        self._foreground_ok = foreground_ok or (lambda: True)
        self._on_progress = on_progress
        self._thread: threading.Thread | None = None
        self._play_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._resume_event = threading.Event()
        self._resume_event.set()
        self._state = 'idle'
        self._t0 = 0.0
        self._duration = 0.0
        self._countdown_end = 0.0
        # Publish an immutable snapshot at each transition. The UI can poll it
        # without waiting on the input worker or receiving ticks during rests.
        self._position: tuple[float | None, float] = (None, 0.0)

    @property
    def active(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def countdown_remaining(self) -> int:
        """Whole seconds still displayed before the playback session starts."""
        if self._state != 'countdown':
            return 0
        return max(0, math.ceil(self._countdown_end - time.perf_counter()))

    @property
    def elapsed_seconds(self) -> float:
        """Playback time at the selected speed, excluding countdown and pauses."""
        origin, limit = self._position
        if origin is None:
            return limit
        return min(limit, max(0.0, time.perf_counter() - origin))

    def play(self, notes: Sequence[PlayNote], opts: PlaybackOptions | None = None) -> bool:
        with self._play_lock:
            if self.active or not notes:
                return False
            self._stop_event.clear()
            self._resume_event.set()
            self._position = (None, 0.0)
            opts = opts or PlaybackOptions()
            self._thread = threading.Thread(target=self._run, args=(list(notes), opts), daemon=True)
            self._thread.start()
        return True

    def request_stop(self) -> None:
        """Ask the worker to stop without waiting for input or cleanup."""
        self._stop_event.set()

    def stop(self, timeout: float = 0.5) -> bool:
        """Request a stop and report whether the worker has exited."""
        self.request_stop()
        thread = self._thread
        if thread and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=timeout)
        return thread is None or not thread.is_alive()

    def pause(self) -> None:
        if self.active:
            self._resume_event.clear()

    def resume(self) -> None:
        self._resume_event.set()

    def toggle_pause(self) -> None:
        if not self.active:
            return
        if self._resume_event.is_set():
            self.pause()
        else:
            self.resume()

    def _set_state(self, state: str, *, force: bool = False) -> None:
        if force or state != self._state:
            self._state = state
            self._on_state(state)

    def _start_clock(self, origin: float) -> None:
        self._t0 = origin
        self._position = (origin, self._duration)
        self._set_state('playing')

    def _run(self, notes: Sequence[PlayNote], opts: PlaybackOptions) -> None:
        try:
            self._check_stop()
            speed = opts.speed
            if not math.isfinite(speed) or speed <= 0:
                raise ValueError('播放速度必须为有限正数')
            if not math.isfinite(opts.countdown):
                raise ValueError('倒计时必须为有限数值')
            score_end = max(note.start + note.duration for note in notes)
            if opts.score_length is not None:
                if not math.isfinite(opts.score_length):
                    raise ValueError('曲谱时长必须为有限数值')
                score_end = max(score_end, opts.score_length)
            self._duration = score_end / speed
            if not math.isfinite(self._duration):
                raise ValueError('播放时长必须为有限数值')
            total = len(notes)

            self._countdown(max(opts.countdown, 0.0))
            self._backend.begin_session()
            while True:
                self._start_clock(time.perf_counter())
                missed = 0
                for index, note in enumerate(notes):
                    start = note.start / speed
                    next_start = notes[index + 1].start / speed if index + 1 < total else math.inf
                    end = min((note.start + note.duration) / speed, next_start)
                    # Repaired 52 ms notes have no wakeup margin. Allow up to
                    # one tail gap of slack, without moving the next onset.
                    deadline = min(next_start, max(end, start + _MIN_PLAYABLE + _GAP))
                    self._wait_on_timeline(start, opts)
                    if self._on_progress:
                        self._on_progress(index + 1, total, note)
                    if not self._play_on_timeline(start, end, deadline, note, opts):
                        missed += 1

                if missed:
                    self._on_log(f'已跳过 {missed} 个可用演奏时间不足的音符')
                self._wait_on_timeline(self._duration + (0.8 if opts.loop else 0.0), opts)
                if not opts.loop:
                    break
            self._check_stop()
            self._position = (None, self._duration)
            self._on_log('演奏结束')
            self._set_state('finished')
        except _Stopped:
            self._on_log('已停止演奏')
        except Exception as exc:
            self._on_log(f'播放出错：{exc}')
        finally:
            if self._state != 'finished':
                self._position = (None, 0.0)
            try:
                self._backend.release_all()
            except Exception as exc:
                self._on_log(f'释放输入失败：{exc}')
            try:
                self._backend.end_session()
            except Exception as exc:
                self._on_log(f'关闭输入会话失败：{exc}')
            with self._play_lock:
                self._thread = None
                # An immediate stop or validation failure can precede countdown.
                # The UI still needs a completion signal to unlock the controls.
                self._set_state('idle', force=True)

    def _check_stop(self) -> None:
        if self._stop_event.is_set():
            raise _Stopped

    def _countdown(self, seconds: float) -> None:
        self._countdown_end = time.perf_counter() + seconds
        if seconds > 0:
            self._set_state('countdown')
            self._on_log(f'倒计时 {seconds:.0f} 秒，请切回游戏并打开口琴界面')
        while True:
            self._check_stop()
            remaining = self._countdown_end - time.perf_counter()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.02))

    def _pause_state(self, opts: PlaybackOptions) -> str | None:
        if not self._resume_event.is_set():
            return 'paused'
        if opts.require_foreground and not self._foreground_ok():
            return 'waiting_game'
        return None

    def _check_playing(self, opts: PlaybackOptions) -> None:
        self._check_stop()
        state = self._pause_state(opts)
        # Resolving foreground ownership may have allowed another thread to stop or pause.
        self._check_stop()
        if not self._resume_event.is_set():
            state = 'paused'
        if state is not None:
            raise _Paused(state, time.perf_counter())

    def _wait_until(self, deadline: float, opts: PlaybackOptions) -> None:
        while True:
            self._check_playing(opts)
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return
            time.sleep(min(remaining, _POLL_INTERVAL))

    def _wait_for_resume(self, pause: _Paused, opts: PlaybackOptions,
                         *, replay_from: float | None = None) -> None:
        elapsed = max(0.0, pause.observed_at - self._t0)
        self._position = (None, min(self._duration, elapsed))
        state = pause.state
        while state is not None:
            self._check_stop()
            if state == 'waiting_game' and state != self._state:
                self._on_log('游戏窗口不在前台，已暂停（切回后自动继续）')
            self._set_state(state)
            time.sleep(0.01)
            state = self._pause_state(opts)
        self._check_stop()
        self._start_clock(time.perf_counter() - (elapsed if replay_from is None else replay_from))

    def _wait_on_timeline(self, music_time: float, opts: PlaybackOptions) -> None:
        while True:
            try:
                self._wait_until(self._t0 + music_time, opts)
                return
            except _Paused as pause:
                self._wait_for_resume(pause, opts)

    def _play_on_timeline(self, start: float, end: float, deadline: float, note: PlayNote,
                          opts: PlaybackOptions) -> bool:
        if end - start + _TIME_EPSILON < _MIN_PLAYABLE:
            return False
        while True:
            try:
                return self._play_note(self._t0 + end, self._t0 + deadline, note, opts)
            except _Paused as pause:
                # Replaying the current note preserves its attack and its place in the score.
                self._wait_for_resume(pause, opts, replay_from=start)

    def _play_note(self, slot_end: float, deadline: float,
                   note: PlayNote, opts: PlaybackOptions) -> bool:
        if time.perf_counter() + _PREP + _MIN_HOLD > deadline + _TIME_EPSILON:
            return False
        backend = self._backend
        buttons = []
        if note.shift:
            buttons.append('left' if note.shift < 0 else 'right')
        if note.sharp:
            buttons.append('middle')

        pressed_buttons: list[str] = []
        key_pressed = False
        try:
            for button in buttons:
                self._check_playing(opts)
                backend.mouse_down(button)
                pressed_buttons.append(button)

            self._wait_until(time.perf_counter() + _PREP, opts)
            self._check_playing(opts)
            if time.perf_counter() + _MIN_HOLD > deadline + _TIME_EPSILON:
                return False
            self._check_stop()
            backend.key_down(note.key_index)
            key_pressed = True

            # Use the scheduled tail gap to absorb a late wakeup without moving the next onset.
            release_at = max(slot_end - note.gap_ms / 1000, time.perf_counter() + _MIN_HOLD)
            self._wait_until(min(release_at, deadline), opts)
            return True
        finally:
            self._release_note(note.key_index if key_pressed else None, pressed_buttons)

    def _release_note(self, key: int | None, buttons: list[str]) -> None:
        failures = []
        if key is not None:
            try:
                self._backend.key_up(key)
            except Exception as exc:
                failures.append(f'松开按键失败：{exc}')
        for button in reversed(buttons):
            try:
                self._backend.mouse_up(button)
            except Exception as exc:
                failures.append(f'松开鼠标键失败：{exc}')
        if failures:
            raise RuntimeError('，'.join(failures))
