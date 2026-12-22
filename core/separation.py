"""Optional source-only vocal isolation in a cancellable worker process."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path


def available():
    return not getattr(sys, 'frozen', False) and importlib.util.find_spec('demucs') is not None


def vocals(path: Path, folder: Path, cancel):
    if not available():
        raise RuntimeError('当前环境未安装人声分离模块')
    import soundfile as sf
    from .transcribe import MAX_SECONDS
    with sf.SoundFile(path) as source:
        if not (0 < source.frames <= MAX_SECONDS * source.samplerate and source.channels <= 2
                and 8000 <= source.samplerate <= 192000):
            raise ValueError('人声分离仅支持 10 分钟以内的单声道或立体声音频')
    command = [sys.executable, '-I', '-m', 'demucs.separate', '-n', 'htdemucs',
               '--two-stems', 'vocals', '-o', str(folder), str(path.resolve())]
    with (folder / 'process.log').open('wb') as log:
        with subprocess.Popen(command, cwd=folder, stdout=log, stderr=log,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as job:
            while job.poll() is None:
                if cancel.wait(.2):
                    job.kill()
                    raise InterruptedError('已取消人声分离')
    files = list(folder.glob('htdemucs/*/vocals.wav'))
    if job.returncode or len(files) != 1:
        raise RuntimeError('人声分离失败，请检查模型下载、音频解码或改用普通模式')
    return files[0]
