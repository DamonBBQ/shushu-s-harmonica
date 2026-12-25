"""The only Qt owner of update jobs, progress, user consent and cancellation."""
from __future__ import annotations

import sys
import time
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

from ui.qt import QObject, Qt, QUrl, Signal, Slot
from ui.qt import QDesktopServices
from ui.qt import (
    QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QVBoxLayout,
)

from core.app_updater import WINDOWS_ARCH, ApplicationUpdater, PreparedUpdate
from core.update_http import RELEASES, UpdateCancelled
from core.update_service import UpdateReport, check_updates
from core.updater import ScoreUpdater
from core.version import __version__
from ui.widgets import CheckBox

_AUTO = 'updates/checkAtStartup'
_LAST = 'updates/lastSuccessfulCheck'
_ATTEMPT = 'updates/lastAttempt'


def _size(size):
    return f'{size / 1048576:.1f} MB' if size >= 1048576 else f'{max(1, (size + 1023) // 1024)} KB'


def _label(text, role='hint'):
    label = QLabel(text)
    label.setObjectName(role)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


class _Job(QObject):
    phase = Signal(str)
    progress = Signal(int, int, str)
    committing = Signal()
    finished = Signal(object)

    def __init__(self, kind, scores_dir, report):
        super().__init__()
        self.kind = kind
        self.scores_dir = scores_dir
        self.report = report
        self.cancel = Event()

    def run(self):
        try:
            if self.kind == 'check':
                result = check_updates(self.scores_dir, self.cancel, self.phase.emit)
            elif self.kind == 'app':
                result = ApplicationUpdater(cancel=self.cancel, phase=self.phase.emit).prepare_update(
                    self.report.release, Path(sys.executable).resolve().parent, self.scores_dir,
                    self.progress.emit)
            else:
                scores = self.report.scores
                result = ScoreUpdater(self.scores_dir, cancel=self.cancel).install_updates(
                    scores.updates, self.progress.emit, removed=scores.removed,
                    snapshot=scores.snapshot, committing=self.committing.emit)
        except Exception as exc:
            result = exc
        self.finished.emit(result)


class UpdateCenter(QDialog):
    busy_changed = Signal(bool)
    summary = Signal(str)
    log = Signal(str)
    available = Signal(bool)
    scores_installed = Signal()
    restarting = Signal()

    def __init__(self, parent, scores_dir, settings):
        super().__init__(parent)
        self.setWindowTitle('更新中心')
        self.setObjectName('updateCenter')
        self.resize(620, 510)
        self.scores_dir = scores_dir
        self.settings = settings
        self.job = None
        self.report = UpdateReport()
        self.background = False
        self.finalizing = False
        self.packaged = bool(getattr(sys, 'frozen', False))
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)
        header = QHBoxLayout()
        header.addWidget(_label('更新中心', 'title'), 1)
        self.checked_at = _label('')
        self.checked_at.setWordWrap(False)
        header.addWidget(self.checked_at)
        root.addLayout(header)

        def section(title, action):
            panel = QFrame()
            panel.setObjectName('panel')
            row = QHBoxLayout(panel)
            row.setContentsMargins(14, 12, 14, 12)
            column = QVBoxLayout()
            column.setSpacing(4)
            column.addWidget(_label(title, 'section'))
            subtitle = _label('')
            column.addWidget(subtitle)
            row.addLayout(column, 1)
            button = QPushButton(action)
            button.setAutoDefault(False)
            row.addWidget(button)
            root.addWidget(panel)
            return subtitle, button

        self.app_status, self.app_action = section(
            f'程序  v{__version__}', '下载新版' if self.packaged else '查看发布页')
        self.app_action.setObjectName('primary')
        self.app_action.clicked.connect(self._application)
        self.score_status, self.score_action = section('内置曲库', '同步曲库')
        self.score_action.clicked.connect(self._scores)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.document().setDocumentMargin(12)
        self.details.setAccessibleName('更新详情与曲目变更')
        self.details.setMinimumHeight(68)
        root.addWidget(self.details, 1)
        self.status = _label('')
        root.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setAccessibleName('更新进度')
        self.progress.setTextVisible(False)
        self.progress.setObjectName('miniTimeline')
        self.progress.setFixedHeight(6)
        root.addWidget(self.progress)
        controls = QHBoxLayout()
        self.auto = CheckBox('启动时检查更新（每天一次）')
        self.auto.setChecked(settings.value(_AUTO, False, type=bool))
        self.auto.toggled.connect(lambda on: settings.setValue(_AUTO, on))
        controls.addWidget(self.auto, 1)
        self.recheck = QPushButton('重新检查')
        self.recheck.clicked.connect(self.check)
        self.recheck.setFocus()
        self.dismiss = QPushButton('关闭')
        self.dismiss.clicked.connect(self.reject)
        for button in (self.recheck, self.dismiss):
            button.setAutoDefault(False)
            controls.addWidget(button)
        root.addLayout(controls)
        self._show_time()

    def _last_check(self, key=_LAST):
        try:
            return int(self.settings.value(key, 0))
        except (TypeError, ValueError, OverflowError):
            return 0

    def _show_time(self):
        last = self._last_check()
        self.checked_at.setText('上次成功检查  ' + time.strftime('%m-%d %H:%M', time.localtime(last))
                                if 0 < last <= time.time() else '尚未完成检查')

    def startup_check(self):
        if (self.auto.isChecked() and self.job is None and not self.isVisible()
                and not 0 <= time.time() - self._last_check(_ATTEMPT) < 86400):
            self.background = True
            self.check()

    def show_center(self):
        self.open()
        if self.background:
            self.background = False
            self.busy_changed.emit(True)
        elif self.job is None:
            self.check()

    def check(self):
        if self.job is not None:
            return
        self.report = UpdateReport()
        self.settings.setValue(_ATTEMPT, int(time.time()))
        self.app_status.setText('正在查询正式版本…')
        self.score_status.setText('等待核对本地文件…')
        self.details.setPlainText('检查期间不会修改程序或曲谱。\n可以单独同步曲库，本地同名曲谱会保留。')
        self._start('check', '正在连接 GitHub…')

    def _start(self, kind, message):
        if self.job is not None:
            return
        self.finalizing = False
        self.job = job = _Job(kind, self.scores_dir, self.report)
        job.phase.connect(self._phase)
        job.progress.connect(self._progress)
        job.committing.connect(self._commit)
        job.finished.connect(self._finish)
        if not self.background:
            self.busy_changed.emit(True)
        self._controls()
        self._phase(message)
        Thread(target=job.run, daemon=True, name='Update-' + kind).start()

    def _controls(self):
        idle = self.job is None
        self.progress.setVisible(not idle)
        self.recheck.setEnabled(idle)
        self.dismiss.setText('关闭' if idle else '取消')
        self.dismiss.setEnabled(True)
        self.app_action.setEnabled(idle and (bool(self.report.release) or not self.packaged))
        scores = self.report.scores
        self.score_action.setEnabled(idle and bool(scores and scores.changed))

    def reject(self):
        if self.job is None:
            super().reject()
        elif not self.finalizing:
            self.job.cancel.set()
            self.dismiss.setEnabled(False)
            self.status.setText('正在取消，等待本次网络请求结束…')

    @Slot(str)
    def _phase(self, message):
        if self.job and not self.job.cancel.is_set():
            self.status.setText(message)
            self.progress.setRange(0, 0)

    @Slot(int, int, str)
    def _progress(self, done, total, name):
        if not self.job or self.job.cancel.is_set():
            return
        self.progress.setRange(0, total)
        self.progress.setValue(done)
        item = self.status.fontMetrics().elidedText(name, Qt.ElideMiddle, 300)
        self.status.setText(f'下载程序  {_size(done)} / {_size(total)}   ·   {done * 100 // total}%'
                            if self.job.kind == 'app' else f'校验曲谱  {done}/{total}   ·   {item}')

    @Slot()
    def _commit(self):
        self.finalizing = True
        self.dismiss.setEnabled(False)
        self._phase('正在备份并写入曲库，请稍候…')

    def _message(self, message):
        self.status.setText(message)
        self.log.emit(message)
        if not self.background:
            self.summary.emit(message)

    def _render(self):
        report = self.report
        release, scores = report.release, report.scores
        details = []
        if report.app_error:
            self.app_status.setText('程序检查失败，请查看详情')
            details.append('程序检查失败  ·  ' + report.app_error)
        elif release:
            self.app_status.setText(f'发现 v{release.version}   ·   Windows {WINDOWS_ARCH}   ·   {_size(release.size)}')
            details.append(f'v{release.version} 更新说明\n' + (release.notes or '此版本未附说明。'))
        else:
            self.app_status.setText('未发现更高的正式版本')

        if report.score_error:
            self.score_status.setText('曲库检查失败，请查看详情')
            details.append('曲库检查失败  ·  ' + report.score_error)
        elif scores:
            if scores.changed:
                added = set(scores.added)
                size = f'   ·   {_size(scores.download_size)}' if scores.updates else ''
                self.score_status.setText(f'新增 {len(added)}   ·   修改 {len(scores.updates) - len(added)}'
                                          f'   ·   移除 {len(scores.removed)}{size}')
                names = [('新增' if item.name in added else '修改') + '    ' + item.name
                         for item in scores.updates]
                names.extend('移除    ' + name for name in scores.removed)
                details.insert(0, '\n'.join(names))
            else:
                self.score_status.setText(f'已核对 {scores.total} 首   ·   无待同步曲目')
            if scores.local_conflicts:
                details.append('保留本地同名曲谱\n' + '\n'.join(scores.local_conflicts))
        if not self.packaged:
            details.append('当前从源码运行，可从发布页获取新版。更新中心仅写入内置曲谱。')
        if report.success and not report.available:
            details.insert(0, '本地曲谱与收藏均已保留。\n启动时检查只会在主窗口提示有更新，不会自动安装。')
        self.details.setPlainText('\n\n'.join(details))
        self.available.emit(report.available)

    @Slot(object)
    def _finish(self, result):
        job, self.job = self.job, None
        try:
            if isinstance(result, UpdateCancelled) or (job.cancel.is_set() and job.kind != 'scores'):
                if isinstance(result, PreparedUpdate):
                    result.cleanup()
                if job.kind == 'check':
                    self.app_status.setText('已取消检查')
                    self.score_status.setText('已取消检查')
                    self.details.clear()
                self._message('已取消，未写入更新')
            elif isinstance(result, Exception):
                self.details.setPlainText(str(result))
                self._message('更新失败，请查看详情后重试')
                self.log.emit(str(result))
            elif job.kind == 'check':
                self.report = result
                if result.success:
                    self.settings.setValue(_LAST, int(time.time()))
                    self._show_time()
                for error in (result.app_error, result.score_error):
                    if error:
                        self.log.emit(error)
                self._render()
                if not result.success:
                    self._message('检查未全部完成，请查看详情' if result.scores or not result.app_error
                                  else '更新检查失败，请检查网络后重试')
                elif result.available:
                    self._message('有可用更新，请选择要更新的内容')
                else:
                    self._message('检查完成，暂无可用更新')
            elif job.kind == 'scores':
                count = len(result.installed) + len(job.report.scores.removed)
                self.report = replace(self.report, scores=replace(
                    job.report.scores, updates=(), removed=(), added=(), snapshot=()))
                self.scores_installed.emit()
                self._render()
                if result.backup_dir:
                    self.details.appendPlainText(f'\n旧曲谱已备份至 {result.backup_dir}')
                    self.log.emit(f'曲库备份目录 {result.backup_dir}')
                self._message(f'曲库已更新（{count} 项变化）')
            else:
                self._confirm_install(result)
        finally:
            if not self.background:
                self.busy_changed.emit(False)
            self.background = False
            self._controls()

    def _scores(self):
        scores = self.report.scores
        if self.job or not scores or not scores.changed:
            return
        answer = QMessageBox.question(
            self, '同步曲库',
            f'将下载 {len(scores.updates)} 首，移除 {len(scores.removed)} 首内置曲谱。\n'
            '替换和移除前会先备份，清单外的本地曲谱保持不变。继续同步吗？',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            self._start('scores', '正在准备同步曲库…')

    def _application(self):
        if self.job or (self.packaged and not self.report.release):
            return
        if not self.packaged:
            if not QDesktopServices.openUrl(QUrl(RELEASES + '/latest')):
                self.details.setPlainText('请在浏览器中打开 ' + RELEASES + '/latest')
            return
        self._start('app', '正在连接程序下载服务…')

    def _confirm_install(self, prepared):
        self.progress.hide()
        self.status.setText('已验证程序包，等待确认安装')
        answer = QMessageBox.question(
            self, '重启并安装',
            f'v{self.report.release.version} 已通过 SHA-256 和内容校验。现在退出并安装吗？\n\n'
            '新版包含内置曲库。清单外的本地曲目和设置会保留。选择否将清理临时文件。',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            prepared.cleanup()
            self._message('已取消安装，临时文件已清理')
            return
        try:
            self.settings.sync()
            prepared.launch()
        except Exception as exc:
            prepared.cleanup()
            self.details.setPlainText(str(exc))
            self._message('更新助手启动失败，请查看详情')
            return
        self.accept()
        self.restarting.emit()
