from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from http.client import IncompleteRead
from pathlib import Path
from threading import Event
from typing import Callable
from urllib.error import HTTPError
from urllib.request import Request

from core.midi_preprocess import MIDI_SUFFIXES
from core.update_http import (
    API, UpdateError, checkpoint, read_url as _read_url, retry, safe_component, urlopen,
)
from core.updater import SCORE_MANIFEST_NAME, ScoreUpdater
from core.version import __version__

WINDOWS_ARCH = 'x86' if sys.maxsize == 2**31 - 1 else 'x64'
_RELEASE_URL = f'{API}/releases/latest'
_MAX_METADATA_BYTES = 1024 * 1024
_MAX_PACKAGE_BYTES = 512 * 1024 * 1024
_MAX_UNPACKED_BYTES = 2 * 1024 * 1024 * 1024
_MAX_ARCHIVE_ENTRIES = 30_000
_VERSION = re.compile(r'([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})')
_SHA256 = re.compile(r'[0-9a-fA-F]{64}')
_PACKAGE_ROOT = 'HarmonicaPlayer'

ProgressCallback = Callable[[int, int, str], None]


@dataclass(frozen=True)
class ApplicationRelease:
    version: str
    tag: str
    asset_name: str
    download_url: str
    size: int
    sha256: str
    notes: str = ''


@dataclass(frozen=True)
class PreparedUpdate:
    staging_dir: Path
    install_dir: Path
    script_path: Path
    config_path: Path

    def cleanup(self) -> None:
        shutil.rmtree(self.staging_dir, ignore_errors=True)

    def launch(self) -> None:
        if sys.platform != 'win32':
            raise UpdateError('程序自动更新仅支持 Windows')
        powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / (
            'System32/WindowsPowerShell/v1.0/powershell.exe')
        if not powershell.is_file():
            raise UpdateError('未找到 Windows PowerShell，无法执行程序更新')
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            [str(powershell), '-NoProfile', '-ExecutionPolicy', 'Bypass',
             '-File', str(self.script_path), str(self.config_path)],
            cwd=self.install_dir.parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
        )


def parse_version(value: str) -> tuple[int, int, int]:
    match = _VERSION.fullmatch(value.strip().removeprefix('v'))
    if match is None:
        raise UpdateError(f'版本号格式不正确：{value}')
    return tuple(int(part) for part in match.groups())


def _safe_download_url(url: str) -> bool:
    return re.fullmatch(re.escape(API) + r'/releases/assets/[0-9]+', url) is not None


def _asset(assets, name):
    found = [a for a in assets if isinstance(a, dict) and a.get('name') == name]
    if len(found) > 1:
        raise UpdateError(f'发布文件重名 {name}，已取消更新')
    if found and found[0].get('state', 'uploaded') != 'uploaded':
        raise UpdateError(f'发布文件尚未上传完成，请稍后重试（{name}）')
    return found[0] if found else None


class ApplicationUpdater:
    def __init__(self, *, cancel: Event | None = None, phase: Callable[[str], None] | None = None):
        self.cancel = cancel
        self.phase = phase or (lambda message: None)

    @staticmethod
    def installed_version(install_dir: str | Path | None = None) -> str:
        """读取安装目录的版本标记；缺失或无效时回退到编译版本。"""
        if install_dir is not None:
            marker = Path(install_dir) / 'app-version.txt'
            try:
                value = marker.read_text(encoding='utf-8').strip()
            except (OSError, UnicodeDecodeError):
                value = ''
            if value:
                try:
                    version = parse_version(value)
                except UpdateError:
                    pass
                else:
                    return '.'.join(map(str, version))
        return __version__

    def check_for_update(self, current_version: str = __version__) -> ApplicationRelease | None:
        from core.license import UPDATES_ENABLED
        if not UPDATES_ENABLED:
            return None
        try:
            raw = _read_url(
                _RELEASE_URL,
                _MAX_METADATA_BYTES,
                accept='application/vnd.github+json',
                allow_missing=True, resource='程序版本', cancel=self.cancel,
            )
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        try:
            release = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UpdateError('GitHub 返回的程序版本信息无法解析') from exc
        if not isinstance(release, dict):
            raise UpdateError('GitHub 返回的程序版本信息格式不正确')
        if release.get('draft') or release.get('prerelease'):
            return None

        tag = release.get('tag_name')
        if not isinstance(tag, str):
            raise UpdateError('GitHub 发布版本缺少版本号')
        try:
            remote_version = parse_version(tag)
        except UpdateError as exc:
            raise UpdateError(f'GitHub 发布版本无效：{tag}') from exc
        if remote_version <= parse_version(current_version):
            return None

        assets = release.get('assets')
        if not isinstance(assets, list):
            raise UpdateError('GitHub 发布版本缺少文件清单')
        version = '.'.join(str(part) for part in remote_version)
        asset_name = f'HarmonicaPlayer-{version}-windows-{WINDOWS_ARCH}.zip'
        package = _asset(assets, asset_name)
        if package is None:
            raise UpdateError(f'已发布 v{version}，但 Windows 更新包尚未就绪')

        download_url = package.get('url')
        size = package.get('size')
        if not isinstance(download_url, str) or not _safe_download_url(download_url):
            raise UpdateError('程序更新包下载地址不安全，已取消更新')
        if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= _MAX_PACKAGE_BYTES:
            raise UpdateError('程序更新包大小无效，已取消更新')

        checksum_asset = _asset(assets, f'{asset_name}.sha256')
        checksum_url = checksum_asset.get('url') if checksum_asset else None
        if not isinstance(checksum_url, str) or not _safe_download_url(checksum_url):
            raise UpdateError('程序更新包缺少有效的 SHA-256 校验文件')
        try:
            checksum_data = _read_url(
                checksum_url, 4096, accept='application/octet-stream', resource='程序校验文件',
                cancel=self.cancel).decode('ascii', errors='strict').split()
        except UnicodeDecodeError as exc:
            raise UpdateError('程序更新包的 SHA-256 校验文件无法解析') from exc
        if not checksum_data or _SHA256.fullmatch(checksum_data[0]) is None:
            raise UpdateError('程序更新包的 SHA-256 校验值无效')
        if len(checksum_data) > 2 or (len(checksum_data) == 2 and checksum_data[1].lstrip('*') != asset_name):
            raise UpdateError('校验文件与 Windows 更新包名称不一致')
        digest = package.get('digest')
        if digest is not None and digest != f'sha256:{checksum_data[0].lower()}':
            raise UpdateError('发布文件与 SHA-256 校验文件不一致，请稍后重试')
        body = release.get('body')
        return ApplicationRelease(
            version=version,
            tag=tag,
            asset_name=asset_name,
            download_url=download_url,
            size=size,
            sha256=checksum_data[0].lower(),
            notes=body.strip()[:4000] if isinstance(body, str) else '',
        )

    def download(
        self,
        release: ApplicationRelease,
        destination: Path,
        progress: ProgressCallback | None = None,
    ) -> Path:
        if not _safe_download_url(release.download_url):
            raise UpdateError('程序更新包下载地址不安全，已取消下载')
        if not 0 < release.size <= _MAX_PACKAGE_BYTES:
            raise UpdateError('更新包大小无效')
        checkpoint(self.cancel)
        temporary = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False, suffix='.part') as output:
                temporary = Path(output.name)
                digest = hashlib.sha256()

                def transfer():
                    nonlocal digest
                    offset = output.tell()
                    headers = {'User-Agent': 'HarmonicaPlayer-Updater', 'Accept': 'application/octet-stream'}
                    if offset:
                        headers['Range'] = f'bytes={offset}-'
                        self.phase('连接中断，正在重新请求更新包…')
                    request = Request(release.download_url, headers=headers)
                    with urlopen(request, timeout=20) as response:
                        status = getattr(response, 'status', 200)
                        if status == 206:
                            expected = f'bytes {offset}-{release.size - 1}/{release.size}'
                            if response.headers.get('Content-Range') != expected:
                                raise UpdateError('续传范围不一致，已停止下载')
                        elif status == 200:
                            # The server may ignore Range. Never append a full response.
                            output.seek(0)
                            output.truncate()
                            digest = hashlib.sha256()
                        else:
                            raise UpdateError(f'下载程序包失败（HTTP {status}）')
                        declared = response.headers.get('Content-Length')
                        if declared and declared.isdigit() and int(declared) != release.size - output.tell():
                            raise UpdateError('程序更新包大小与发布清单不一致')
                        while output.tell() < release.size:
                            checkpoint(self.cancel)
                            chunk = response.read(min(256 * 1024, release.size - output.tell()))
                            if not chunk:
                                raise IncompleteRead(b'', release.size - output.tell())
                            try:
                                output.write(chunk)
                            except OSError as exc:
                                raise UpdateError(f'写入临时文件失败：{exc}') from exc
                            digest.update(chunk)
                            if progress:
                                progress(output.tell(), release.size, release.asset_name)
                        if response.read(1):
                            raise UpdateError('程序更新包超过发布清单大小')

                retry(transfer, '程序更新包', self.cancel)
            checkpoint(self.cancel)
            if digest.hexdigest() != release.sha256:
                raise UpdateError('程序更新包 SHA-256 校验失败，已取消更新')
            os.replace(temporary, destination)
            return destination
        except OSError as exc:
            raise UpdateError(f'保存程序更新包失败：{exc}') from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def prepare_update(
        self,
        release: ApplicationRelease,
        install_dir: Path,
        scores_dir: Path,
        progress: ProgressCallback | None = None,
    ) -> PreparedUpdate:
        install_dir = install_dir.resolve()
        if not install_dir.is_dir():
            raise UpdateError(f'未找到程序目录：{install_dir}')
        try:
            staging_dir = Path(tempfile.mkdtemp(prefix='.HarmonicaPlayer-update-', dir=install_dir.parent))
        except OSError as exc:
            raise UpdateError(f'无法创建更新目录，请检查程序安装位置是否可写：{exc}') from exc

        try:
            original_names = ScoreUpdater(scores_dir).managed_score_names()
            # Recheck ownership and managed files after the user confirms restart.
            previous_scores = {}
            for name in sorted(original_names | {SCORE_MANIFEST_NAME}):
                checkpoint(self.cancel)
                source = scores_dir / name
                if source.is_symlink():
                    raise UpdateError(f'曲库包含链接文件 {name}，请先检查')
                if not source.exists():
                    previous_scores[name] = None
                    continue
                digest = hashlib.sha256()
                with source.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(256 * 1024), b''):
                        checkpoint(self.cancel)
                        digest.update(chunk)
                previous_scores[name] = digest.hexdigest()
            archive = staging_dir / 'update.zip'
            self.download(release, archive, progress)
            extracted = staging_dir / 'payload'
            checkpoint(self.cancel)
            self.phase('校验通过，正在解压 Windows 更新包…')
            self._extract_package(archive, extracted, self.cancel)
            self.phase('正在核对版本、运行库与本地曲谱…')
            app_dir = extracted / _PACKAGE_ROOT
            self._validate_package(app_dir, release.version)
            checkpoint(self.cancel)
            old_scores, new_scores = self.merge_local_scores(
                scores_dir, app_dir / 'scores', copy_local=False)
            checkpoint(self.cancel)

            # Only move application-owned entries, even if the user extracted the
            # application directly into a folder containing unrelated documents.
            app_files = ['HarmonicaPlayer.exe', '_internal', 'app-version.txt',
                         f'scores/{SCORE_MANIFEST_NAME}']

            if original_names != old_scores:
                raise UpdateError('更新期间本地曲库清单已变化，请重新检查更新')
            backup_dir = staging_dir.with_name(f'{staging_dir.name}-backup')
            log_path = install_dir.parent / '.HarmonicaPlayer-update.log'
            config_path = staging_dir / 'update-config.json'
            config_path.write_text(json.dumps({
                'process_id': os.getpid(),
                'install_dir': str(install_dir),
                'staged_app': str(app_dir),
                'backup_dir': str(backup_dir),
                'staging_dir': str(staging_dir),
                'log_path': str(log_path),
                'score_snapshot': previous_scores,
                'previous_paths': app_files + [f'scores/{name}' for name in sorted(old_scores)],
                'incoming_paths': app_files + [f'scores/{name}' for name in sorted(new_scores)],
            }), encoding='utf-8')
            script_path = staging_dir / 'apply-update.ps1'
            script_path.write_text(_APPLY_SCRIPT, encoding='utf-8-sig')
            checkpoint(self.cancel)
            return PreparedUpdate(staging_dir, install_dir, script_path, config_path)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

    @staticmethod
    def _extract_package(archive: Path, destination: Path, cancel: Event | None = None) -> None:
        try:
            with zipfile.ZipFile(archive) as package:
                entries = package.infolist()
                if len(entries) > _MAX_ARCHIVE_ENTRIES:
                    raise UpdateError('程序更新包文件数量过多')
                total_size = 0
                seen: set[str] = set()
                for entry in entries:
                    checkpoint(cancel)
                    name = entry.filename
                    if '\\' in name or '\0' in name:
                        raise UpdateError('程序更新包包含不安全的路径')
                    clean_name = name[:-1] if name.endswith('/') else name
                    parts = clean_name.split('/')
                    if (not parts or any(not safe_component(part) for part in parts)
                            or parts[0] != _PACKAGE_ROOT):
                        raise UpdateError('程序更新包包含不安全的路径')
                    normalized = '/'.join(parts).casefold()
                    if normalized in seen:
                        raise UpdateError('程序更新包包含重复文件名')
                    seen.add(normalized)
                    mode = entry.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        raise UpdateError('程序更新包包含符号链接，已取消更新')
                    if entry.is_dir():
                        continue
                    total_size += entry.file_size
                    if entry.file_size > _MAX_PACKAGE_BYTES or total_size > _MAX_UNPACKED_BYTES:
                        raise UpdateError('程序更新包解压后超过允许大小')
                    target = destination.joinpath(*parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with package.open(entry) as source, target.open('wb') as output:
                        shutil.copyfileobj(source, output)
                destination.mkdir(parents=True, exist_ok=True)
        except UpdateError:
            raise
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
            raise UpdateError(f'程序更新包损坏或使用了不支持的压缩格式：{exc}') from exc
        except OSError as exc:
            raise UpdateError(f'解压程序更新包失败：{exc}') from exc

    @staticmethod
    def _validate_package(app_dir: Path, version: str) -> None:
        executable = app_dir / 'HarmonicaPlayer.exe'
        if not executable.is_file() or not (app_dir / '_internal').is_dir():
            raise UpdateError('程序更新包缺少 EXE 或运行依赖')
        try:
            packaged_version = (app_dir / 'app-version.txt').read_text(encoding='utf-8').strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise UpdateError('程序更新包缺少有效的版本标记') from exc
        if packaged_version != version:
            raise UpdateError('程序更新包版本与发布版本不一致')
        scores = app_dir / 'scores'
        if not scores.is_dir():
            raise UpdateError('程序更新包缺少内置曲库')
        ScoreUpdater(scores).bundled_score_names()
        if not executable.stat().st_size or not any(p.is_file() for p in (app_dir / '_internal').rglob('*')):
            raise UpdateError('程序更新包的 EXE 或运行依赖为空')

    @staticmethod
    def merge_local_scores(scores_dir: Path, packaged_scores: Path, *,
                           copy_local: bool = True) -> tuple[set[str], set[str]]:
        """保留本地曲谱，返回仅允许替换的旧版、新版内置曲目。"""
        managed = ScoreUpdater(scores_dir).managed_score_names()
        packaged_managed = ScoreUpdater(packaged_scores).managed_score_names()
        if not scores_dir.is_dir():
            return managed, packaged_managed
        managed_casefold = {name.casefold() for name in managed}
        packaged_by_casefold = {name.casefold(): name for name in packaged_managed}
        local_conflicts: set[str] = set()
        try:
            for source in scores_dir.iterdir():
                if (source.name.casefold() == SCORE_MANIFEST_NAME
                        or source.name.casefold() in managed_casefold):
                    continue
                if copy_local and source.name == '.update-backups' and source.is_dir():
                    shutil.copytree(source, packaged_scores / source.name, dirs_exist_ok=True)
                    continue
                if source.suffix.lower() not in (*MIDI_SUFFIXES, '.txt') or not source.is_file():
                    continue
                packaged_name = packaged_by_casefold.get(source.name.casefold())
                if packaged_name is not None:
                    if not copy_local or source.name != packaged_name:
                        (packaged_scores / packaged_name).unlink(missing_ok=True)
                    local_conflicts.add(packaged_name)
                if copy_local:
                    shutil.copy2(source, packaged_scores / source.name)
            if local_conflicts:
                (packaged_scores / SCORE_MANIFEST_NAME).write_text(
                    ScoreUpdater._serialize_manifest(packaged_managed - local_conflicts),
                    encoding='utf-8',
                )
        except OSError as exc:
            raise UpdateError(f'保留本地曲谱失败：{exc}') from exc
        return managed, packaged_managed - local_conflicts


_APPLY_SCRIPT = r'''$ErrorActionPreference = 'Stop'
$configPath = $args[0]
$config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
$backedUp = @()
$installed = @()
function Move-AppEntry($from, $to, $name) {
    $source = Join-Path $from $name
    $target = Join-Path $to $name
    if ($name -eq '_internal') {
        [IO.Directory]::Move($source, $target)
    } else {
        [IO.File]::Move($source, $target)
    }
}
function Write-UpdateError($issue) {
    try { $issue | Out-File -LiteralPath $config.log_path -Append -Encoding utf8 }
    catch { } # A locked log must never prevent rollback.
}
try {
    $process = Get-Process -Id ([int]$config.process_id) -ErrorAction SilentlyContinue
    if ($process) { Wait-Process -Id ([int]$config.process_id) -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $config.backup_dir) { throw '更新备份目录已存在，已取消替换' }
    foreach ($entry in $config.score_snapshot.PSObject.Properties) {
        $path = Join-Path $config.install_dir ('scores/' + $entry.Name)
        $hash = $null
        if (Test-Path -LiteralPath $path) {
            $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash
        }
        if ($hash -ne $entry.Value) { throw ('曲谱在准备更新后已改变，取消替换 ' + $entry.Name) }
    }
    [IO.Directory]::CreateDirectory((Join-Path $config.backup_dir 'scores')) | Out-Null
    [IO.Directory]::CreateDirectory((Join-Path $config.install_dir 'scores')) | Out-Null
    foreach ($name in $config.previous_paths) {
        if (Test-Path -LiteralPath (Join-Path $config.install_dir $name)) {
            Move-AppEntry $config.install_dir $config.backup_dir $name
            $backedUp += $name
        }
    }
    foreach ($name in $config.incoming_paths) {
        Move-AppEntry $config.staged_app $config.install_dir $name
        $installed += $name
    }
    $executable = Join-Path $config.install_dir 'HarmonicaPlayer.exe'
    $started = Start-Process -FilePath $executable -WorkingDirectory $config.install_dir -PassThru
    if ($started -and $started.WaitForExit(3000)) { throw '新版程序启动后提前退出' }
} catch {
    Write-UpdateError $_
    foreach ($name in $installed) {
        try { Move-AppEntry $config.install_dir $config.staged_app $name }
        catch { Write-UpdateError $_ }
    }
    foreach ($name in $backedUp) {
        try { Move-AppEntry $config.backup_dir $config.install_dir $name }
        catch { Write-UpdateError $_ }
    }
    exit 1
}
# The new application is running. Cleanup must never trigger another replacement.
try {
    $archive = Join-Path $config.install_dir 'scores/.update-backups'
    [IO.Directory]::CreateDirectory($archive) | Out-Null
    $folder = Join-Path $archive ('app-' + [Guid]::NewGuid().ToString('N'))
    [IO.Directory]::Move((Join-Path $config.backup_dir 'scores'), $folder)
    Remove-Item -LiteralPath $config.backup_dir -Recurse -Force
} catch { Write-UpdateError $_ }
Remove-Item -LiteralPath $config.staging_dir -Recurse -Force -ErrorAction SilentlyContinue
'''
