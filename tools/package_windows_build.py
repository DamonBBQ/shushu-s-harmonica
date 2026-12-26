from argparse import ArgumentParser
from datetime import datetime
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from core.app_updater import ApplicationUpdater
from core.updater import UpdateError
from core.version import __version__
from tools.copy_bundled_scores import copy_bundled_scores
from tools.publish_release import RELEASE_NAME, sha256_of


def package_windows_build(project: Path, version: str = __version__, *, from_build: bool = False, x86: bool = False) -> Path:
    dist = project / ('dist-x86' if x86 else 'dist')
    installed = dist / 'HarmonicaPlayer'
    app = project / 'build' / ('packaged-x86' if x86 else 'packaged') / 'HarmonicaPlayer' if from_build else installed
    runtime = app / '_internal'
    if not (app / 'HarmonicaPlayer.exe').is_file() or not runtime.is_dir():
        raise ValueError('PyInstaller 输出缺少 HarmonicaPlayer.exe 或 _internal')
    # 商业版防篡改清单：用卖家私钥对 EXE 与关键运行库做 RSA 签名，随安装包一起分发
    from core.guard import write_integrity_manifest

    manifest = write_integrity_manifest(app)
    if manifest is not None:
        print(f'已生成防篡改清单 {manifest}')
    dependencies = sorted(path for path in runtime.rglob('*') if path.is_file())
    if not dependencies:
        raise ValueError('PyInstaller 输出缺少运行依赖')

    dist.mkdir(exist_ok=True)
    archive_path = dist / RELEASE_NAME.format(version=version)
    if x86:
        archive_path = archive_path.with_name(archive_path.name.replace('-x64.zip', '-x86.zip'))
    checksum_path = archive_path.with_suffix('.zip.sha256')
    with TemporaryDirectory(dir=dist) as temporary:
        staging = Path(temporary)
        staged_scores = staging / 'scores'
        copy_bundled_scores(project / 'scores', staged_scores)
        staged_version = staging / 'app-version.txt'
        staged_version.write_text(version + '\n', encoding='utf-8')
        staged_zip = staging / archive_path.name
        with ZipFile(staged_zip, 'w', compression=ZIP_DEFLATED) as archive:
            # Do not publish personal exports or logs left beside the EXE.
            for path in (app / 'HarmonicaPlayer.exe', *dependencies):
                archive.write(path, path.relative_to(app.parent).as_posix())
            for path in sorted(staged_scores.iterdir()):
                archive.write(path, f'{app.name}/scores/{path.name}')
            archive.write(staged_version, f'{app.name}/{staged_version.name}')

        staged_checksum = staging / checksum_path.name
        staged_checksum.write_text(sha256_of(staged_zip) + '\n', encoding='ascii')
        # Merge local scores only after sealing the distributable archive.
        ApplicationUpdater.merge_local_scores(installed / 'scores', staged_scores)
        copytree(staged_scores, app / 'scores', dirs_exist_ok=True)
        staged_version.replace(app / staged_version.name)
        if from_build:
            backup = None
            if installed.exists():
                stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
                backup = installed.rename(dist / f'HarmonicaPlayer-backup-{stamp}')
                print(f'已保留上一次打包目录 {backup}')
            try:
                app.rename(installed)
            except OSError:
                if backup is not None:
                    backup.rename(installed)
                raise
        staged_zip.replace(archive_path)
        staged_checksum.replace(checksum_path)
    return archive_path


if __name__ == '__main__':
    parser = ArgumentParser(description='整理 Windows 程序、内置曲库和发布包')
    parser.add_argument('--from-build', action='store_true', help='使用 build/packaged 中的新构建')
    parser.add_argument('--x86', action='store_true')
    args = parser.parse_args()
    try:
        archive = package_windows_build(Path.cwd(), from_build=args.from_build, x86=args.x86)
    except (OSError, ValueError, UpdateError) as exc:
        raise SystemExit(f'生成发布包失败（{exc}）') from exc
    print(f'发布包 {archive}')
    print(f'校验文件 {archive.with_suffix(".zip.sha256")}')
