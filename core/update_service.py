"""Check independent release and score channels without writing to the installation."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Callable

from core.app_updater import ApplicationRelease, ApplicationUpdater
from core.update_http import UpdateCancelled, checkpoint
from core.updater import ScoreUpdater, UpdateCheck
from core.version import __version__


@dataclass(frozen=True)
class UpdateReport:
    release: ApplicationRelease | None = None
    scores: UpdateCheck | None = None
    app_error: str = ''
    score_error: str = ''

    @property
    def available(self) -> bool:
        return bool(self.release or (self.scores and self.scores.changed))

    @property
    def success(self) -> bool:
        return not self.app_error and not self.score_error


def check_updates(scores_dir: Path, cancel: Event, phase: Callable[[str], None]) -> UpdateReport:
    """Always finish both checks unless cancelled, even when one channel fails."""
    release = scores = None
    app_error = score_error = ''
    checkpoint(cancel)
    phase('正在检查程序版本…')
    try:
        # The running binary is authoritative, even with a stale version file.
        release = ApplicationUpdater(cancel=cancel).check_for_update(__version__)
    except UpdateCancelled:
        raise
    except Exception as exc:
        app_error = str(exc) or type(exc).__name__
    checkpoint(cancel)
    phase('正在核对曲库清单…')
    try:
        scores = ScoreUpdater(scores_dir, cancel=cancel).check_for_updates()
    except UpdateCancelled:
        raise
    except Exception as exc:
        score_error = str(exc) or type(exc).__name__
    checkpoint(cancel)
    return UpdateReport(release, scores, app_error, score_error)
