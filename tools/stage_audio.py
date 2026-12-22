"""Stage the unmodified ONNX model and notices without bundling training code."""
from hashlib import sha256
from importlib.metadata import distribution
from pathlib import Path
from shutil import copyfile

from core.neural import MODEL_HASH, model_path


def stage():
    source = model_path()
    if not source or sha256(source.read_bytes()).hexdigest() != MODEL_HASH:
        raise ValueError('离线音高模型校验失败')
    target = Path('build/audio_model')
    target.mkdir(parents=True, exist_ok=True)
    copyfile(source, target / 'nmp.onnx')
    for package, names in [('basic-pitch', ['LICENSE', 'NOTICE']),
                           ('onnxruntime', ['LICENSE', 'ThirdPartyNotices.txt'])]:
        dist = distribution(package)
        for name in names:
            file = next(file for file in dist.files if file.name == name)
            copyfile(file.locate(), target / f'{package}-{name}')


if __name__ == '__main__':
    stage()
