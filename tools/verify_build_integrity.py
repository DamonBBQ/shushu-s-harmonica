"""打包后自动校验完整性清单。

校验内容：
1. 清单 RSA 签名（防止伪造清单）与逐文件 SHA-256（防止 EXE/DLL 被改动）；
2. 关键运行文件覆盖完整性（防止清单漏签新生成的 DLL/运行库）；
3. 发布 ZIP 内的清单与文件、以及 ZIP 的 .sha256 校验文件；
4. 可选的额外目录（例如桌面分发目录）校验。

用法：
  python -m tools.verify_build_integrity
  python -m tools.verify_build_integrity --x86
  python -m tools.verify_build_integrity --dir "C:\\...\\HarmonicaPlayer"
  python -m tools.verify_build_integrity --zip "dist\\HarmonicaPlayer-2.1.0-windows-x64.zip"
"""
from __future__ import annotations

import hashlib
import json
from argparse import ArgumentParser
from fnmatch import fnmatch
from pathlib import Path
from zipfile import ZipFile

from core.guard import (
    MANIFEST_NAME,
    _MANIFEST_PATTERNS,
    verify_integrity,
)
from core.version import __version__
from tools.publish_release import RELEASE_NAME


def _manifest_payload(root: Path) -> dict:
    """读取并返回清单 payload（调用前已确认签名有效）。"""
    data = json.loads((root / '_internal' / MANIFEST_NAME).read_text(encoding='utf-8'))
    from core.guard import _b64url_decode

    return json.loads(_b64url_decode(data['payload']).decode('utf-8'))


def _expected_key_files(root: Path) -> set[str]:
    """收集所有必须被清单覆盖的关键文件（相对程序根目录）。"""
    expected: set[str] = set()
    for pattern in _MANIFEST_PATTERNS:
        for path in root.glob(pattern):
            if path.is_file():
                expected.add(path.relative_to(root).as_posix())
    return expected


def verify_directory(root: Path, *, label: str = '') -> list[str]:
    """校验一个已解包的程序目录，返回问题列表（空列表表示通过）。"""
    name = label or str(root)
    ok, reason = verify_integrity(root)
    if not ok:
        return [f'{name}: {reason}']
    try:
        files = _manifest_payload(root).get('files') or {}
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return [f'{name}: 无法读取完整性清单内容']
    expected = _expected_key_files(root)
    missing = sorted(expected - set(files))
    if missing:
        return [f'{name}: 完整性清单漏签关键文件: {", ".join(missing)}']
    return []


def verify_zip(archive: Path, *, app_name: str = 'HarmonicaPlayer',
               check_checksum: bool = True) -> list[str]:
    """校验发布 ZIP 内的完整性清单、关键文件与 .sha256 校验文件。"""
    problems: list[str] = []
    if not archive.is_file():
        return [f'发布包不存在: {archive}']
    if check_checksum:
        checksum = archive.with_suffix('.zip.sha256')
        if not checksum.is_file():
            problems.append(f'缺少 ZIP 校验文件: {checksum}')
        else:
            expected = checksum.read_text(encoding='ascii').strip().lower()
            actual = hashlib.sha256(archive.read_bytes()).hexdigest()
            if expected != actual:
                problems.append(f'ZIP 校验文件与实际内容不符: {checksum}')
    with ZipFile(archive) as bundle:
        broken = bundle.testzip()
        if broken is not None:
            return problems + [f'ZIP 内文件损坏: {broken}']
        manifest_entry = f'{app_name}/_internal/{MANIFEST_NAME}'
        if manifest_entry not in bundle.namelist():
            return problems + [f'发布包缺少完整性清单: {manifest_entry}']
        try:
            payload = _manifest_payload_from_zip(bundle, manifest_entry)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            return problems + [f'发布包中的完整性清单已损坏: {manifest_entry}']
        files = payload.get('files') or {}
        if not isinstance(files, dict) or 'HarmonicaPlayer.exe' not in files:
            return problems + [f'发布包中的完整性清单内容无效: {manifest_entry}']
        names = set(bundle.namelist())
        for relative in files:
            entry = f'{app_name}/{relative}'
            if entry not in names:
                problems.append(f'发布包缺少清单登记的文件: {entry}')
                continue
            digest = hashlib.sha256(bundle.read(entry)).hexdigest()
            if digest != files[relative]:
                problems.append(f'发布包内文件与清单哈希不符: {entry}')
        # 核对关键运行文件没有被清单漏签
        prefix = f'{app_name}/'
        expected = {
            name[len(prefix):]
            for name in names
            if name.startswith(prefix)
            and any(fnmatch(name[len(prefix):], pattern) for pattern in _MANIFEST_PATTERNS)
        }
        missing = sorted(expected - set(files))
        if missing:
            problems.append(f'发布包清单漏签关键文件: {", ".join(missing)}')
    return problems


def _manifest_payload_from_zip(bundle: ZipFile, manifest_entry: str) -> dict:
    from core.guard import _b64url_decode

    data = json.loads(bundle.read(manifest_entry).decode('utf-8'))
    return json.loads(_b64url_decode(data['payload']).decode('utf-8'))


def verify_build(project: Path, *, version: str = __version__, x86: bool = False,
                 extra_dirs: tuple[Path, ...] = (), check_zip: bool = True,
                 check_checksum: bool = True) -> bool:
    """校验打包产物（dist 目录 + ZIP + 额外目录），打印报告并返回是否全部通过。"""
    dist = project / ('dist-x86' if x86 else 'dist')
    app = dist / 'HarmonicaPlayer'
    archive_name = RELEASE_NAME.format(version=version)
    if x86:
        archive_name = archive_name.replace('-x64.zip', '-x86.zip')
    archive = dist / archive_name

    problems: list[str] = []
    checked = 0
    print('=== 打包完整性清单校验 ===')
    print(f'程序目录: {app}')
    if app.is_dir():
        problems.extend(verify_directory(app, label=f'目录 {app}'))
        checked += 1
    else:
        problems.append(f'缺少程序目录: {app}')

    if check_zip:
        print(f'发布包: {archive}')
        problems.extend(verify_zip(archive, check_checksum=check_checksum))
        checked += 1

    for extra in extra_dirs:
        print(f'额外目录: {extra}')
        problems.extend(verify_directory(extra, label=f'目录 {extra}'))
        checked += 1

    if problems:
        print('完整性校验失败：')
        for item in problems:
            print('  - ' + item)
        print('请检查打包日志；不要分发未通过校验的产物。')
        return False
    count = len(_manifest_payload(app).get('files') or {}) if app.is_dir() else 0
    print(f'校验通过：{checked} 项产物，清单签名有效，{count} 个关键文件哈希一致。')
    return True


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description='打包后校验完整性清单')
    parser.add_argument('--project', type=Path, default=Path.cwd(), help='项目根目录（默认当前目录）')
    parser.add_argument('--version', default=__version__, help='版本号（用于定位发布 ZIP）')
    parser.add_argument('--x86', action='store_true', help='校验 dist-x86 产物')
    parser.add_argument('--dir', type=Path, action='append', default=[], help='额外校验的程序目录，可重复')
    parser.add_argument('--zip', type=Path, help='只校验指定 ZIP（不校验 dist 目录）')
    parser.add_argument('--skip-zip', action='store_true', help='跳过 dist ZIP 校验')
    parser.add_argument('--no-checksum', action='store_true', help='跳过 ZIP 的 .sha256 校验')
    args = parser.parse_args(argv)

    if args.zip is not None:
        problems = verify_zip(args.zip, check_checksum=not args.no_checksum)
        if problems:
            for item in problems:
                print('  - ' + item)
            return 1
        print(f'ZIP 校验通过: {args.zip}')
        return 0

    return 0 if verify_build(
        args.project,
        version=args.version,
        x86=args.x86,
        extra_dirs=tuple(args.dir),
        check_zip=not args.skip_zip,
        check_checksum=not args.no_checksum,
    ) else 1


if __name__ == '__main__':
    raise SystemExit(main())
