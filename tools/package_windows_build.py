from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from core.updater import UpdateError
from core.version import __version__
from tools.copy_bundled_scores import copy_bundled_scores
from tools.publish_release import RELEASE_NAME, sha256_of


def package_windows_build(project: Path, version: str = __version__) -> Path:
    dist = project / 'dist'
    app = dist / 'HarmonicaPlayer'
    if not (app / 'HarmonicaPlayer.exe').is_file() or not (app / '_internal').is_dir():
        raise ValueError('PyInstaller 输出缺少 HarmonicaPlayer.exe 或 _internal')

    archive_path = dist / RELEASE_NAME.format(version=version)
    checksum_path = archive_path.with_suffix('.zip.sha256')
    with TemporaryDirectory(dir=dist) as temporary:
        staging = Path(temporary)
        staged_scores = staging / 'scores'
        copy_bundled_scores(project / 'scores', staged_scores)
        staged_version = staging / 'app-version.txt'
        staged_version.write_text(version + '\n', encoding='utf-8')
        staged_zip = staging / archive_path.name
        with ZipFile(staged_zip, 'w', compression=ZIP_DEFLATED) as archive:
            for child in sorted(app.iterdir()):
                if child.name in ('scores', 'app-version.txt'):
                    continue
                paths = child.rglob('*') if child.is_dir() else (child,)
                for path in paths:
                    if path.is_file():
                        archive.write(path, path.relative_to(dist).as_posix())
            for path in sorted(staged_scores.iterdir()):
                archive.write(path, f'{app.name}/scores/{path.name}')
            archive.write(staged_version, f'{app.name}/{staged_version.name}')

        staged_checksum = staging / checksum_path.name
        staged_checksum.write_text(sha256_of(staged_zip) + '\n', encoding='ascii')
        copytree(staged_scores, app / 'scores', dirs_exist_ok=True)
        staged_version.replace(app / staged_version.name)
        staged_zip.replace(archive_path)
        staged_checksum.replace(checksum_path)
    return archive_path


if __name__ == '__main__':
    try:
        archive = package_windows_build(Path.cwd())
    except (OSError, ValueError, UpdateError) as exc:
        raise SystemExit(f'生成发布包失败（{exc}）') from exc
    print(f'发布包 {archive}')
    print(f'校验文件 {archive.with_suffix(".zip.sha256")}')
