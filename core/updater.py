from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Callable
from urllib.parse import quote

from core.score import SCORE_SUFFIXES, load_score
from core.update_http import API, RAW, UpdateError, checkpoint, read_url as _read_url, safe_component

_BRANCH = 'main'
SCORE_MANIFEST_NAME = '.git-scores.json'
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_SCORE_BYTES = 8 * 1024 * 1024
_MAX_TOTAL_BYTES = 64 * 1024 * 1024
_GIT_SHA = re.compile(r'[0-9a-fA-F]{40}')


@dataclass(frozen=True)
class RemoteScore:
    name: str
    blob_sha: str
    size: int
    revision: str = _BRANCH


@dataclass(frozen=True)
class UpdateCheck:
    updates: tuple[RemoteScore, ...]
    total: int
    local_conflicts: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    added: tuple[str, ...] = ()
    snapshot: tuple = field(default=(), compare=False, repr=False)

    @property
    def changed(self):
        return bool(self.updates or self.removed)

    @property
    def download_size(self):
        return sum(item.size for item in self.updates)


@dataclass(frozen=True)
class InstallResult:
    installed: tuple[Path, ...]
    backup_dir: Path | None
    removed: tuple[Path, ...] = ()


ProgressCallback = Callable[[int, int, str], None]


def git_blob_sha(data: bytes) -> str:
    # Git blob IDs include a header, so they differ from a plain SHA-1 of the file.
    header = f'blob {len(data)}\0'.encode('ascii')
    return hashlib.sha1(header + data).hexdigest()


def _valid_score_name(name: object) -> bool:
    return (isinstance(name, str) and Path(name).suffix.lower() in SCORE_SUFFIXES
            and safe_component(name) and Path(name).name == name)


def _parse_manifest(raw: str) -> set[str]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise UpdateError('Git 曲目清单格式损坏，已取消更新') from exc
    if (not isinstance(data, dict) or type(data.get('version')) is not int or data.get('version') != 1
            or not isinstance(data.get('scores'), list)):
        raise UpdateError('Git 曲目清单格式不正确，已取消更新')

    managed: set[str] = set()
    seen: set[str] = set()
    for name in data['scores']:
        if not _valid_score_name(name):
            raise UpdateError('Git 曲目清单包含无效文件名，已取消更新')
        if name.casefold() in seen:
            raise UpdateError(f'Git 曲目清单包含重复曲目 {name}，已取消更新')
        seen.add(name.casefold())
        managed.add(name)
    return managed


def _fetch_remote_scores(cancel: Event | None = None) -> tuple[RemoteScore, ...]:
    # Both the directory and every download must refer to the same immutable commit.
    def metadata(path):
        raw = _read_url(f'{API}/git/{path}', 8 * 1024 * 1024, cancel=cancel,
                        accept='application/vnd.github+json', resource='曲库清单')
        try:
            data = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeError) as exc:
            raise UpdateError('GitHub 曲库清单无法解析') from exc
        if not isinstance(data, dict):
            raise UpdateError('GitHub 曲库清单格式不正确')
        return data

    ref = metadata(f'ref/heads/{_BRANCH}').get('object')
    if (not isinstance(ref, dict) or ref.get('type') != 'commit'
            or not isinstance(ref.get('sha'), str) or not _GIT_SHA.fullmatch(ref['sha'])):
        raise UpdateError('无法确定曲库版本，请重新检查')
    revision = ref['sha']
    tree = metadata(f'trees/{revision}?recursive=1')
    if tree.get('truncated') is not False or not isinstance(tree.get('tree'), list):
        raise UpdateError('远端曲库清单不完整，已停止同步')
    scores = []
    seen = set()
    manifest = None
    for entry in tree['tree']:
        path = entry.get('path') if isinstance(entry, dict) else None
        if not isinstance(path, str):
            raise UpdateError('GitHub 曲库清单格式不正确')
        if not path.startswith('scores/') or path.count('/') != 1:
            continue
        name = path.split('/')[1]
        if name != SCORE_MANIFEST_NAME and Path(name).suffix.lower() not in SCORE_SUFFIXES:
            continue
        if (entry.get('type') != 'blob' or entry.get('mode') not in ('100644', '100755')
                or (name != SCORE_MANIFEST_NAME and not _valid_score_name(name))):
            raise UpdateError(f'曲库包含不支持的文件或路径 {name}')
        if name.casefold() in seen:
            raise UpdateError(f'更新清单包含重复曲目 {name}，已取消更新')
        seen.add(name.casefold())
        sha, size = entry.get('sha'), entry.get('size')
        if not isinstance(sha, str) or not _GIT_SHA.fullmatch(sha):
            raise UpdateError(f'曲库文件 {name} 校验值无效')
        if type(size) is not int or not 0 < size <= _MAX_SCORE_BYTES:
            raise UpdateError(f'曲库文件 {name} 大小无效')
        if name == SCORE_MANIFEST_NAME:
            manifest = sha.lower()
        else:
            scores.append(RemoteScore(name, sha.lower(), size, revision))
    if not scores or not manifest:
        raise UpdateError('GitHub 曲库未提供有效的内置曲谱和清单')
    raw = _read_url(f'{RAW}/{revision}/scores/{SCORE_MANIFEST_NAME}', _MAX_MANIFEST_BYTES,
                    resource='曲库归属清单', cancel=cancel)
    if git_blob_sha(raw) != manifest:
        raise UpdateError('远端曲目清单校验失败，已停止同步')
    try:
        names = _parse_manifest(raw.decode('utf-8'))
    except UnicodeError as exc:
        raise UpdateError('远端曲目清单编码无效') from exc
    if names != {score.name for score in scores}:
        raise UpdateError('远端文件与内置曲目清单不一致，已停止同步')
    return tuple(sorted(scores, key=lambda score: score.name.casefold()))


class ScoreUpdater:
    def __init__(self, scores_dir: str | Path, *, cancel: Event | None = None):
        self.scores_dir = Path(scores_dir)
        self.cancel = cancel

    def _snapshot(self, names):
        # Detect edits between the preview, the download and the first write.
        result = []
        for name in sorted({SCORE_MANIFEST_NAME, *names}):
            path = self.scores_dir / name
            if path.is_symlink():
                raise UpdateError(f'拒绝替换链接文件 {name}')
            try:
                info = path.stat()
            except FileNotFoundError:
                result.append((name, None))
            else:
                if not path.is_file():
                    raise UpdateError(f'更新目标不是普通文件 {name}')
                result.append((name, info.st_size, info.st_mtime_ns, info.st_ino))
        return tuple(result)

    def managed_score_names(self) -> set[str]:
        return self._load_managed_scores()

    def mark_local(self, name: str) -> None:
        """导入与已删除的内置曲目同名的文件时，解除其 Git 归属。"""
        managed = self._load_managed_scores()
        remaining = {entry for entry in managed if entry.casefold() != name.casefold()}
        if remaining == managed:
            return
        try:
            with tempfile.TemporaryDirectory(prefix='.update-', dir=self.scores_dir) as temporary:
                staged = Path(temporary) / SCORE_MANIFEST_NAME
                staged.write_text(self._serialize_manifest(remaining), encoding='utf-8')
                os.replace(staged, self.scores_dir / SCORE_MANIFEST_NAME)
        except OSError as exc:
            raise UpdateError(f'无法将 {name} 标记为本地曲谱：{exc}') from exc

    def bundled_score_names(self) -> set[str]:
        managed = self._load_managed_scores()
        if not managed:
            raise UpdateError('内置曲库缺少有效的 Git 曲目清单')
        present = {entry.name for entry in self.scores_dir.iterdir() if entry.is_file()}
        missing = sorted(managed - present)
        if missing:
            raise UpdateError('内置曲库缺少清单中的曲谱：' + '、'.join(missing))
        return managed

    def _matching_managed_name(self, name: str, managed: set[str]) -> str | None:
        if name in managed:
            return name
        for existing in managed:
            if existing.casefold() != name.casefold():
                continue
            try:
                if (self.scores_dir / existing).samefile(self.scores_dir / name):
                    # A separate hard link or symlink can have the same file ID.
                    if not any(entry.name == name for entry in self.scores_dir.iterdir()):
                        return existing
            except FileNotFoundError:
                continue
        return None

    def check_for_updates(self) -> UpdateCheck:
        from core.license import UPDATES_ENABLED
        if not UPDATES_ENABLED:
            return UpdateCheck(updates=(), total=0)
        remote_scores = _fetch_remote_scores(self.cancel)
        checkpoint(self.cancel)
        managed_scores = self._load_managed_scores()
        matched_names: set[str] = set()
        updates: list[RemoteScore] = []
        local_conflicts: list[str] = []
        added = []
        for remote in remote_scores:
            checkpoint(self.cancel)
            path = self.scores_dir / remote.name
            try:
                managed_name = self._matching_managed_name(remote.name, managed_scores)
                if managed_name is not None:
                    matched_names.add(managed_name)
                if managed_name is None and path.exists():
                    local_conflicts.append(remote.name)
                    continue
                if path.stat().st_size > _MAX_SCORE_BYTES * 2:
                    raise UpdateError(f'本地曲谱 {remote.name} 过大，请先检查此文件')
                local_data = path.read_bytes()
            except FileNotFoundError:
                updates.append(remote)
                added.append(remote.name)
                continue
            except OSError as exc:
                raise UpdateError(f'无法读取本地曲谱 {remote.name}：{exc}') from exc
            if managed_name is None:
                local_conflicts.append(remote.name)
                continue
            if git_blob_sha(local_data) != remote.blob_sha:
                # Windows checkouts may convert LF to CRLF while Git stores normalized text.
                if (path.suffix.lower() == '.txt'
                        and git_blob_sha(local_data.replace(b'\r\n', b'\n')) == remote.blob_sha):
                    continue
                updates.append(remote)
        removed = tuple(sorted(managed_scores - matched_names, key=str.casefold))
        return UpdateCheck(
            updates=tuple(updates),
            total=len(remote_scores),
            local_conflicts=tuple(local_conflicts),
            removed=removed, added=tuple(added),
            snapshot=self._snapshot([item.name for item in updates] + list(removed)),
        )

    def install_updates(
        self,
        updates: tuple[RemoteScore, ...],
        progress: ProgressCallback | None = None,
        *,
        removed: tuple[str, ...] = (),
        snapshot: tuple = (),
        committing: Callable[[], None] | None = None,
    ) -> InstallResult:
        checkpoint(self.cancel)
        if not updates and not removed:
            return InstallResult(installed=(), backup_dir=None)
        if any(not _valid_score_name(update.name) for update in updates):
            raise UpdateError('更新清单包含无效文件名，已取消更新')
        if sum(update.size for update in updates) > _MAX_TOTAL_BYTES:
            raise UpdateError('本次曲库更新超过允许的总大小，已取消下载')
        managed_scores = self._load_managed_scores()
        unknown_removals = set(removed) - managed_scores
        if unknown_removals:
            raise UpdateError('准备删除的曲目不在 Git 清单中，已取消更新')

        try:
            self.scores_dir.mkdir(parents=True, exist_ok=True)
            # Update an existing case-insensitive alias using its local spelling.
            target_names = {
                update.name: self._matching_managed_name(update.name, managed_scores) or update.name
                for update in updates
            }
        except OSError as exc:
            raise UpdateError(f'无法准备曲库目录：{exc}') from exc
        update_names = set(target_names.values())
        if len({name.casefold() for name in update_names}) != len(updates):
            raise UpdateError('更新清单包含重复曲目，已取消更新')
        if update_names & set(removed):
            raise UpdateError('同一曲谱不能同时更新和删除，已取消更新')
        updated_managed = (managed_scores | update_names) - set(removed)
        manifest_changed = updated_managed != managed_scores

        watched = [item.name for item in updates] + list(removed)
        initial = self._snapshot(watched)
        if snapshot and snapshot != initial:
            raise UpdateError('检查后本地曲库已变化，请重新检查更新')
        installed: list[Path] = []
        removed_paths: list[Path] = []
        replaced: list[tuple[Path, Path | None]] = []
        backup_dir: Path | None = None
        try:
            with tempfile.TemporaryDirectory(prefix='.update-', dir=self.scores_dir) as staging_name:
                staging = Path(staging_name)
                for index, update in enumerate(updates, 1):
                    checkpoint(self.cancel)
                    data = self._download(update)
                    checkpoint(self.cancel)
                    staged_path = staging / update.name
                    staged_path.write_bytes(data)
                    try:
                        load_score(staged_path)
                    except Exception as exc:
                        raise UpdateError(f'下载的曲谱 {update.name} 无法解析：{exc}') from exc
                    if progress:
                        progress(index, len(updates), update.name)

                checkpoint(self.cancel)
                if self._load_managed_scores() != managed_scores:
                    raise UpdateError('下载期间本地曲库清单已变化，请重新检查更新')

                if self._snapshot(watched) != initial:
                    for name in update_names - managed_scores:
                        if (self.scores_dir / name).exists():
                            raise UpdateError(f'本地同名曲谱 {name} 已保留，请重新检查更新')
                    raise UpdateError('下载期间本地曲谱已变化，请重新检查更新')

                if manifest_changed:
                    (staging / SCORE_MANIFEST_NAME).write_text(
                        self._serialize_manifest(updated_managed), encoding='utf-8')

                if committing:
                    committing()
                checkpoint(self.cancel)
                for name in removed:
                    target = self.scores_dir / name
                    if not target.exists():
                        continue
                    if backup_dir is None:
                        backup_dir = self._new_backup_dir()
                    backup = backup_dir / name
                    shutil.copy2(target, backup)
                    target.unlink()
                    replaced.append((target, backup))
                    removed_paths.append(target)

                for update in updates:
                    name = target_names[update.name]
                    target = self.scores_dir / name
                    staged_path = staging / update.name
                    if name not in managed_scores:
                        data = staged_path.read_bytes()
                        try:
                            with target.open('xb') as output:
                                replaced.append((target, None))
                                output.write(data)
                        except FileExistsError as exc:
                            raise UpdateError(f'本地同名曲谱 {update.name} 已保留，已取消本次更新') from exc
                        installed.append(target)
                        continue

                    backup: Path | None = None
                    if target.exists():
                        if backup_dir is None:
                            backup_dir = self._new_backup_dir()
                        backup = backup_dir / name
                        shutil.copy2(target, backup)
                    os.replace(staged_path, target)
                    replaced.append((target, backup))
                    installed.append(target)

                if manifest_changed:
                    target = self.scores_dir / SCORE_MANIFEST_NAME
                    backup: Path | None = None
                    if target.exists():
                        if backup_dir is None:
                            backup_dir = self._new_backup_dir()
                        backup = backup_dir / SCORE_MANIFEST_NAME
                        shutil.copy2(target, backup)
                    os.replace(staging / SCORE_MANIFEST_NAME, target)
                    replaced.append((target, backup))
        except UpdateError as exc:
            try:
                self._rollback(replaced)
            except UpdateError as rollback_exc:
                raise UpdateError(f'{exc}；{rollback_exc}') from exc
            raise
        except OSError as exc:
            try:
                self._rollback(replaced)
            except UpdateError as rollback_exc:
                raise UpdateError(f'安装曲库更新失败：{exc}；{rollback_exc}') from exc
            raise UpdateError(f'安装曲库更新失败：{exc}') from exc

        return InstallResult(
            installed=tuple(installed), backup_dir=backup_dir, removed=tuple(removed_paths))

    def _load_managed_scores(self) -> set[str]:
        path = self.scores_dir / SCORE_MANIFEST_NAME
        try:
            raw = path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return set()
        except (OSError, UnicodeDecodeError) as exc:
            raise UpdateError(f'无法读取 Git 曲目清单：{exc}') from exc
        return _parse_manifest(raw)

    @staticmethod
    def _serialize_manifest(scores: set[str]) -> str:
        payload = {'version': 1, 'scores': sorted(scores, key=str.casefold)}
        return json.dumps(payload, ensure_ascii=False, indent=2) + '\n'

    def _download(self, update: RemoteScore) -> bytes:
        if update.revision != _BRANCH and not _GIT_SHA.fullmatch(update.revision):
            raise UpdateError('曲库版本无效')
        data = _read_url(
            f'{RAW}/{update.revision}/scores/{quote(update.name, safe="")}',
            _MAX_SCORE_BYTES, cancel=self.cancel,
            resource=update.name,
        )
        if len(data) != update.size:
            raise UpdateError(f'{update.name} 的下载大小与更新清单不一致')
        if git_blob_sha(data) != update.blob_sha:
            raise UpdateError(f'{update.name} 的校验值不匹配，已取消更新')
        return data

    def _new_backup_dir(self) -> Path:
        root = self.scores_dir / '.update-backups'
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        backup_dir = root / stamp
        backup_dir.mkdir()
        return backup_dir

    @staticmethod
    def _rollback(replaced: list[tuple[Path, Path | None]]) -> None:
        errors: list[str] = []
        for target, backup in reversed(replaced):
            try:
                if backup is None:
                    target.unlink(missing_ok=True)
                else:
                    shutil.copy2(backup, target)
            except OSError as exc:
                errors.append(f'{target.name}：{exc}')
        if errors:
            raise UpdateError('部分文件回滚失败：' + '；'.join(errors))
