from argparse import ArgumentParser
from pathlib import Path
from shutil import copy2

from core.updater import SCORE_MANIFEST_NAME, ScoreUpdater, UpdateError


def copy_bundled_scores(source: Path, destination: Path) -> None:
    names = ScoreUpdater(source).bundled_score_names()
    destination.mkdir(parents=True, exist_ok=True)
    for name in (*sorted(names), SCORE_MANIFEST_NAME):
        copy2(source / name, destination / name)


if __name__ == '__main__':
    parser = ArgumentParser(description='复制发布包自带的 Git 曲谱和清单')
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    try:
        copy_bundled_scores(args.source, args.destination)
    except (OSError, UpdateError) as exc:
        parser.exit(1, f'复制内置曲库失败：{exc}\n')
