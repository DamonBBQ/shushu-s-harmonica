"""Frozen-build smoke test. Does not access the audio output device or input backend."""
from pathlib import Path
from tempfile import TemporaryDirectory


def check():
    import numpy as np
    import soundfile as sf
    from ui.qt import QT5
    if QT5:
        from PySide2.QtMultimedia import QAudioFormat
    else:
        from PySide6.QtMultimedia import QAudioFormat

    from .preview import Synth
    from .transcribe import transcribe
    from .score import load_score

    QAudioFormat()
    with TemporaryDirectory() as temp:
        wav = Path(temp) / 'tone.wav'
        sf.write(wav, .4 * np.sin(2 * np.pi * 440 * np.arange(22050) / 22050), 22050)
        for neural in (False, True):
            midi = wav.with_suffix('.mid')
            midi.write_bytes(transcribe(wav, neural=neural).data)
            events = load_score(midi).events
            if not any(n.pitch == 69 for n in events) or not Synth(events, 1).render(22050).any():
                raise RuntimeError('转谱或试听自检失败')
