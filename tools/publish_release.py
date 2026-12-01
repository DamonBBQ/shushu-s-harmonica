#!/usr/bin/env python3
"""把当前版本发布到 GitHub Release，并自动创建对应 tag（如 v1.5.8）。

依赖：仅 Python 标准库，不需要 gh CLI。

准备 token（只需一次）：
    1. 打开 https://github.com/settings/tokens
    2. 生成 Fine-grained token，仓库选 shushu-s-harmonica，
       权限给 Contents: Read and write（classic token 则勾 repo）
    3. 设置环境变量：
         PowerShell:  $env:GH_TOKEN = "github_pat_xxx"
         cmd:         set GH_TOKEN=github_pat_xxx
         临时（Git Bash）: export GH_TOKEN=github_pat_xxx

用法：
    python tools/publish_release.py --dry-run   # 只检查，不调用接口
    python tools/publish_release.py             # 正式发布

常用参数：
    --version 1.5.8        指定版本，默认读 core/version.py
    --zip 路径             指定发布包，默认在桌面/dist 目录里找
    --notes "说明"         自定义 Release 说明
    --notes-file 路径      从文件读取说明
    --target main          tag 指向的分支或 commit，默认 main
    --no-clobber           已存在同名资产时失败，而不是覆盖

如果已安装 gh CLI，等价的一行命令是：
    gh release create v1.5.8 <zip> <zip>.sha256 --title v1.5.8 --generate-notes --latest
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_BASE = 'https://api.github.com'
ROOT = Path(__file__).resolve().parent.parent
RELEASE_NAME = 'HarmonicaPlayer-{version}-windows-x64.zip'


def setup_stdout() -> None:
    """避免 Windows 控制台因编码问题打印中文时报错。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


def info(message: str) -> None:
    print(f'[release] {message}', flush=True)


def fail(message: str, code: int = 1) -> None:
    print(f'[release] 错误: {message}', file=sys.stderr, flush=True)
    raise SystemExit(code)


def read_version() -> str:
    path = ROOT / 'core' / 'version.py'
    if not path.is_file():
        fail(f'找不到版本文件: {path}')
    match = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]",
                      path.read_text(encoding='utf-8'))
    if not match:
        fail(f'无法从 {path} 解析 __version__')
    return match.group(1)


def git(*args: str) -> str:
    result = subprocess.run(
        ['git', *args], cwd=str(ROOT),
        capture_output=True, text=True, encoding='utf-8', errors='replace',
    )
    if result.returncode != 0:
        fail(f'git {" ".join(args)} 失败: {result.stderr.strip()}')
    return result.stdout.strip()


def detect_repo() -> str:
    """从 git remote 解析 owner/repo，兼容 https 与 ssh 两种地址。"""
    try:
        url = git('remote', 'get-url', 'origin')
    except SystemExit:
        fail('无法读取 origin 远程地址，请用 --repo owner/name 指定')
        raise
    patterns = (
        r'^https?://[^/]+/(?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?/?$',
        r'^git@[^:]+:(?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?/?$',
    )
    for pattern in patterns:
        match = re.match(pattern, url)
        if match:
            return f"{match.group('owner')}/{match.group('repo')}"
    fail(f'无法从远程地址解析仓库: {url}')
    raise AssertionError('unreachable')


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def locate_zip(version: str, explicit: Path | None) -> Path:
    name = RELEASE_NAME.format(version=version)
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit if explicit.is_absolute() else ROOT / explicit)
    else:
        candidates.extend([
            Path.home() / 'Desktop' / name,
            ROOT / f'dist-{version}' / name,
            ROOT / 'dist' / name,
            ROOT / name,
        ])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    searched = '\n  '.join(str(item) for item in candidates)
    fail(f'找不到发布包 {name}，已查找:\n  {searched}\n可用 --zip 指定路径')
    raise AssertionError('unreachable')


def ensure_checksum(zip_path: Path) -> Path:
    """确保 .sha256 存在，且内容与实际文件一致。"""
    checksum_path = zip_path.with_name(zip_path.name + '.sha256')
    actual = sha256_of(zip_path)
    if checksum_path.is_file():
        recorded = checksum_path.read_text(encoding='ascii', errors='replace').strip()
        recorded = recorded.split()[0] if recorded else ''
        if recorded and recorded.lower() != actual:
            fail(f'{checksum_path.name} 与压缩包不匹配\n  文件记录: {recorded}\n  实际值:   {actual}')
        if not recorded:
            checksum_path.write_text(actual, encoding='ascii')
    else:
        info(f'.sha256 不存在，自动生成: {checksum_path.name}')
        checksum_path.write_text(actual, encoding='ascii')
    info(f'压缩包 SHA256: {actual}')
    return checksum_path


def api(method: str, url: str, token: str, payload: dict | None = None,
        raw: bytes | None = None, content_type: str | None = None) -> tuple[int, object]:
    """调用 GitHub API；成功返回解析后的 JSON（或 None），失败返回原始文本。"""
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'HarmonicaPlayer-Releaser',
    }
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    elif raw is not None:
        data = raw
        headers['Content-Type'] = content_type or 'application/octet-stream'

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            body = response.read()
            return response.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode('utf-8', 'replace')
    except urllib.error.URLError as exc:
        fail(f'网络请求失败（{exc.reason}），可稍后重试: {method} {url}')


def default_notes(version: str) -> str:
    tag = f'v{version}'
    lines = [f'## HarmonicaPlayer {tag}', '']
    try:
        log = git('log', '--oneline', '-6')
    except SystemExit:
        log = ''
    if log:
        lines.append('### 最近提交')
        for line in log.splitlines():
            lines.append(f'- {line.strip()}')
        lines.append('')
    lines.extend([
        '### 安装说明',
        '1. 下载并解压 `' + RELEASE_NAME.format(version=version) + '`',
        '2. 双击 `HarmonicaPlayer.exe` 运行',
        '',
        '> 这是 one-folder 打包，请勿只单独复制 EXE，需连同 `_internal` 和 `scores` 目录一起使用。',
    ])
    return '\n'.join(lines)


def get_release(repo: str, tag: str, token: str) -> dict | None:
    status, body = api('GET', f'{API_BASE}/repos/{repo}/releases/tags/{tag}', token)
    if status == 200 and isinstance(body, dict):
        return body
    if status == 404:
        return None
    fail(f'查询 Release 失败（HTTP {status}）: {body}')
    raise AssertionError('unreachable')


def create_release(repo: str, tag: str, token: str, notes: str, target: str) -> dict:
    info(f'创建 Release {tag}（target={target}）')
    status, body = api('POST', f'{API_BASE}/repos/{repo}/releases', token, payload={
        'tag_name': tag,
        'target_commitish': target,
        'name': tag,
        'body': notes,
        'draft': False,
        'prerelease': False,
    })
    if status == 201 and isinstance(body, dict):
        return body
    if status == 422:
        existing = get_release(repo, tag, token)
        if existing is not None:
            info(f'Release {tag} 已存在，继续复用')
            return existing
        fail('创建 Release 被拒绝（422）。常见原因：target 分支不存在，或该 tag 已被其他 Release 占用。\n'
             f'接口返回: {body}')
    if status in (401, 403):
        fail(f'权限不足（HTTP {status}）。请确认 token 具备 Contents: Read and write 权限。\n{body}')
    fail(f'创建 Release 失败（HTTP {status}）: {body}')
    raise AssertionError('unreachable')


def delete_asset(repo: str, asset_id: int, token: str) -> None:
    status, body = api('DELETE', f'{API_BASE}/repos/{repo}/releases/assets/{asset_id}', token)
    if status not in (204, 200, 404):
        fail(f'删除旧资产失败（HTTP {status}）: {body}')


def upload_asset(repo: str, release: dict, path: Path, token: str, clobber: bool) -> None:
    release_id = release['id']
    existing = {asset['name']: asset for asset in release.get('assets', [])}
    if path.name in existing:
        if not clobber:
            fail(f'资产 {path.name} 已存在，如需覆盖请去掉 --no-clobber')
        info(f'覆盖已有资产: {path.name}')
        delete_asset(repo, existing[path.name]['id'], token)

    upload_url = release['upload_url'].split('{', 1)[0]
    url = f'{upload_url}?{urllib.parse.urlencode({"name": path.name})}'
    size_mb = path.stat().st_size / 1024 / 1024
    info(f'上传 {path.name}（{size_mb:.2f} MB）...')
    status, body = api('POST', url, token, raw=path.read_bytes())
    if status in (200, 201):
        info(f'上传完成: {path.name}')
        return
    fail(f'上传 {path.name} 失败（HTTP {status}）: {body}')


def main(argv: list[str] | None = None) -> int:
    setup_stdout()
    parser = argparse.ArgumentParser(
        description='发布 HarmonicaPlayer 到 GitHub Release 并自动创建 tag')
    parser.add_argument('--version', help='版本号，默认读取 core/version.py')
    parser.add_argument('--repo', help='owner/name，默认从 git remote 解析')
    parser.add_argument('--zip', type=Path, help='发布包路径')
    parser.add_argument('--notes', help='Release 说明文本')
    parser.add_argument('--notes-file', type=Path, help='从文件读取 Release 说明')
    parser.add_argument('--target', default='main', help='tag 指向的分支或 commit，默认 main')
    parser.add_argument('--token', help='GitHub token，默认读 GH_TOKEN / GITHUB_TOKEN')
    parser.add_argument('--no-clobber', action='store_true', help='已存在同名资产时报错而不是覆盖')
    parser.add_argument('--dry-run', action='store_true', help='只做本地检查，不调用 GitHub 接口')
    args = parser.parse_args(argv)

    version = args.version or read_version()
    tag = f'v{version}'
    repo = args.repo or detect_repo()
    zip_path = locate_zip(version, args.zip)
    checksum_path = ensure_checksum(zip_path)

    if args.notes_file is not None:
        notes = args.notes_file.read_text(encoding='utf-8')
    elif args.notes:
        notes = args.notes
    else:
        notes = default_notes(version)

    info(f'仓库: {repo}')
    info(f'版本: {version}  →  tag: {tag}')
    info(f'发布包: {zip_path}')
    info(f'校验文件: {checksum_path}')

    token = args.token or os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')

    if args.dry_run:
        info('dry-run 模式，以下操作会被执行（未实际调用接口）:')
        print(f'  1. 确保 tag {tag} 指向 {args.target}')
        print(f'  2. 创建/复用 Release {tag}（正式版，非 Draft / Pre-release）')
        print(f'  3. 上传 {zip_path.name} 与 {checksum_path.name}')
        print(f'  4. 访问 https://github.com/{repo}/releases/tag/{tag}')
        if not token:
            info('提示: 未检测到 token，正式发布前需设置 GH_TOKEN')
        return 0

    if not token:
        fail('未找到 GitHub token。请设置环境变量 GH_TOKEN 或 GITHUB_TOKEN，'
             '或用 --token 传入。\n生成地址: https://github.com/settings/tokens')

    release = get_release(repo, tag, token)
    if release is None:
        release = create_release(repo, tag, token, notes, args.target)
    else:
        info(f'Release {tag} 已存在，直接补充资产')
        if release.get('draft'):
            api('PATCH', f'{API_BASE}/repos/{repo}/releases/{release["id"]}',
                token, payload={'draft': False})
            info('已把 Draft 状态改为正式发布')

    upload_asset(repo, release, zip_path, token, clobber=not args.no_clobber)
    upload_asset(repo, release, checksum_path, token, clobber=not args.no_clobber)

    info('完成。')
    info(f'Release 页面: {release.get("html_url", f"https://github.com/{repo}/releases/tag/{tag}")}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
