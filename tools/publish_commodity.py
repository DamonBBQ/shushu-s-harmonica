#!/usr/bin/env python3
"""一键把当前更新提交并推送到 Git 的「商品版」分支。

用法（在仓库根目录或双击 发布商品版.bat）：
  python tools/publish_commodity.py                    提交全部改动并推送
  python tools/publish_commodity.py -m "更新说明"       指定提交说明
  python tools/publish_commodity.py --set-remote <url> 绑定另一个仓库地址（远程名 commodity）并推送
  python tools/publish_commodity.py --no-push          只做本地提交，不推送
  python tools/publish_commodity.py --no-sync-main     跳过自动合并 main 的步骤
  python tools/publish_commodity.py --status           只查看当前状态，不改动
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRANCH = '商品版'
COMMODITY_REMOTE = 'commodity'


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ['git', *args], cwd=ROOT, capture_output=True, text=True,
        encoding='utf-8', errors='replace', check=check,
    )


def out(text: str = '') -> None:
    print(text, flush=True)


def fail(message: str, code: int = 1) -> int:
    print(f'[失败] {message}', file=sys.stderr, flush=True)
    return code


def remote_url(name: str) -> str:
    result = run('remote', 'get-url', name, check=False)
    return result.stdout.strip() if result.returncode == 0 else ''


def pick_remote() -> tuple[str, str]:
    """返回 (remote 名, 地址)。优先用商品版专用远程 commodity，其次 origin。"""
    url = remote_url(COMMODITY_REMOTE)
    if url:
        return COMMODITY_REMOTE, url
    url = remote_url('origin')
    if url:
        return 'origin', url
    return '', ''


def bind_remote(url: str) -> None:
    if remote_url(COMMODITY_REMOTE):
        run('remote', 'set-url', COMMODITY_REMOTE, url)
        out(f'已更新商品版远程仓库：{url}')
    else:
        run('remote', 'add', COMMODITY_REMOTE, url)
        out(f'已绑定商品版远程仓库：{url}')


def ensure_branch() -> None:
    local = run('rev-parse', '--verify', '--quiet', f'refs/heads/{BRANCH}', check=False)
    if local.returncode == 0:
        current = run('rev-parse', '--abbrev-ref', 'HEAD', check=False).stdout.strip()
        if current != BRANCH:
            run('checkout', BRANCH)
            out(f'已切换到「{BRANCH}」分支')
        return
    # 本地还没有商品版分支：基于当前分支创建并切换
    base = run('rev-parse', '--abbrev-ref', 'HEAD', check=False).stdout.strip() or '商品版'
    run('checkout', '-b', BRANCH)
    out(f'已基于「{base}」创建并切换到「{BRANCH}」分支')


def ref_exists(ref: str) -> bool:
    return run('rev-parse', '--verify', '--quiet', ref, check=False).returncode == 0


def is_ancestor(ancestor: str, descendant: str) -> bool:
    return run('merge-base', '--is-ancestor', ancestor, descendant, check=False).returncode == 0


def sync_remote_branch(remote: str) -> bool:
    """远程「商品版」有别人/Actions 自动同步的新提交时先合并，避免推送被拒。"""
    fetched = run('fetch', remote, BRANCH, check=False)
    if fetched.returncode != 0:
        out('无法访问远程「商品版」，稍后推送时再试。')
        return True
    ref = f'{remote}/{BRANCH}'
    if not ref_exists(ref) or is_ancestor(ref, 'HEAD'):
        return True
    out(f'远程「{BRANCH}」有新提交（如 GitHub Actions 自动同步），先合并到本地...')
    result = run('merge', '--no-edit', ref, check=False)
    if result.returncode != 0:
        conflicts = run('diff', '--name-only', '--diff-filter=U', check=False).stdout.strip()
        run('merge', '--abort', check=False)
        out(f'合并远程「{BRANCH}」时发生冲突，已撤销合并，请手动处理后再运行发布脚本：')
        out(conflicts or (result.stdout or result.stderr).strip())
        return False
    return True


def sync_main() -> bool:
    """把 main 的最新提交合并进「商品版」，保持主分支与商品版同步。冲突时撤销合并并返回 False。"""
    for ref, label in (('main', '本地 main'), ('origin/main', '远程 main')):
        if ref == 'origin/main':
            fetched = run('fetch', 'origin', 'main', check=False)
            if fetched.returncode != 0:
                out('无法访问远程 main（网络不可用？），跳过与远程 main 的同步。')
                continue
        if not ref_exists(ref):
            continue
        if is_ancestor(ref, 'HEAD'):
            continue
        out(f'主分支有更新，正在把{label}（{ref}）合并到「{BRANCH}」...')
        result = run('merge', '--no-edit', ref, check=False)
        if result.returncode != 0:
            conflicts = run('diff', '--name-only', '--diff-filter=U', check=False).stdout.strip()
            run('merge', '--abort', check=False)
            out(f'合并{label}时发生冲突，已撤销本次合并，请手动解决后重试：')
            out(conflicts or (result.stdout or result.stderr).strip())
            out('处理方法：git checkout 商品版 → git merge main → 解决冲突并提交 → 再运行发布脚本')
            return False
        out(f'已把{label}合并到「{BRANCH}」')
    return True


def print_status() -> None:
    out(f'仓库：{ROOT}')
    branch = run('rev-parse', '--abbrev-ref', 'HEAD', check=False).stdout.strip()
    out(f'当前分支：{branch}（商品版分支：{BRANCH}）')
    status = run('status', '--short', '--branch', check=False).stdout.strip()
    out(status or '工作区干净')
    name, url = pick_remote()
    if url:
        out(f'推送远程：{name} -> {url}')
    else:
        out('推送远程：未配置')
    recent = run('log', '--oneline', '-3', check=False).stdout.strip()
    if recent:
        out('最近提交：')
        out(recent)


def main() -> int:
    parser = argparse.ArgumentParser(description='提交并发布商品版分支')
    parser.add_argument('-m', '--message', default='', help='提交说明（默认带时间）')
    parser.add_argument('--set-remote', metavar='URL', default='', help='绑定/更新商品版专用远程仓库地址')
    parser.add_argument('--no-push', action='store_true', help='只本地提交，不推送')
    parser.add_argument('--no-sync-main', action='store_true', help='跳过自动合并 main 的步骤')
    parser.add_argument('--status', action='store_true', help='只查看状态')
    args = parser.parse_args()

    if not (ROOT / '.git').exists():
        return fail('当前目录不是 Git 仓库')

    if args.status:
        print_status()
        return 0

    if args.set_remote:
        bind_remote(args.set_remote)

    ensure_branch()

    run('add', '-A')
    staged = run('diff', '--cached', '--quiet', check=False)
    committed = False
    if staged.returncode != 0:
        message = args.message.strip() or f'更新商品版 {datetime.now():%Y-%m-%d %H:%M}'
        result = run('commit', '-m', message, check=False)
        if result.returncode != 0:
            return fail(f'提交失败：{(result.stderr or result.stdout).strip()}')
        committed = True
        out(f'已提交：{message}')
    else:
        out('没有新的文件改动，跳过提交')

    name, url = pick_remote()
    if not args.no_sync_main:
        if url and not sync_remote_branch(name):
            return 3
        if not sync_main():
            return 3

    if args.no_push:
        out('已按 --no-push 跳过推送')
        return 0

    if not url:
        out('未配置任何 Git 远程仓库，改动已提交到本地「商品版」分支。')
        out('要同步到远程，请先绑定仓库地址：')
        out('  发布商品版.bat --set-remote <你的仓库地址>')
        return 0

    out(f'正在推送到 {name}（{url}）的「{BRANCH}」分支...')
    result = run('push', '-u', name, BRANCH, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        out('推送失败，改动仍已保存在本地「商品版」分支，可稍后重试。')
        out('如远程仓库地址或权限有变，可用 --set-remote <仓库地址> 重新绑定。')
        out(f'git 输出：{detail}')
        return 2
    out(f'已推送「{BRANCH}」分支到 {name}')
    if committed:
        out('商品版发布完成')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
