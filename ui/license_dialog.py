"""商业版首次启动激活窗口。"""
from __future__ import annotations

from ui.qt import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    Qt,
)

from core.license import (
    CARD_PREFIX,
    ONLINE_REQUIRED,
    License,
    LicenseError,
    get_machine_code,
    load_license,
    save_license,
)
from core.online_license import activate_online


class ActivationDialog(QDialog):
    def __init__(self, machine: str, reason: str = ''):
        super().__init__()
        self.setWindowTitle('口琴自动演奏器 · 商业版激活')
        self.setMinimumWidth(560)
        self.setModal(True)
        self._license: License | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        title = QLabel('需要激活才能使用')
        title.setStyleSheet('font-size: 18px; font-weight: 700;')
        layout.addWidget(title)

        intro = QLabel(
            '本软件为单机授权：激活后与本机硬件绑定，一份授权仅限一台电脑使用。\n'
            '输入卖家提供的卡密即可自动联网绑定本机，无需发送机器码；'
            '同一卡密在另一台电脑激活会被拒绝，转发程序文件夹也无法运行。'
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        layout.addWidget(QLabel('本机机器码（发给卖家获取激活码）：'))
        row = QHBoxLayout()
        self.machine_edit = QLabel(machine)
        self.machine_edit.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.machine_edit.setStyleSheet(
            'font-family: Consolas, monospace; font-size: 14px; font-weight: 700;'
            'padding: 8px; background: #f2f4f8; border: 1px solid #d0d7e2; border-radius: 4px;'
        )
        row.addWidget(self.machine_edit, 1)
        copy_btn = QPushButton('复制机器码')
        copy_btn.clicked.connect(self._copy_machine)
        row.addWidget(copy_btn)
        layout.addLayout(row)

        layout.addWidget(QLabel('激活码：'))
        self.code_edit = QPlainTextEdit()
        self.code_edit.setPlaceholderText('请粘贴 DHK1. 通用卡密，或 DH1. 专属激活码')
        self.code_edit.setFixedHeight(90)
        layout.addWidget(self.code_edit)

        self.status = QLabel(reason)
        self.status.setStyleSheet('color: #c62828;')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        quit_btn = QPushButton('退出')
        quit_btn.clicked.connect(self.reject)
        buttons.addWidget(quit_btn)
        self.ok_btn = QPushButton('激活并启动')
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self._activate)
        buttons.addWidget(self.ok_btn)
        layout.addLayout(buttons)

    def _copy_machine(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.machine_edit.text())
            self.status.setStyleSheet('color: #2e7d32;')
            self.status.setText('机器码已复制到剪贴板')

    def _activate(self) -> None:
        code = self.code_edit.toPlainText().strip()
        if not code:
            self.status.setStyleSheet('color: #c62828;')
            self.status.setText('请输入激活码')
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        QApplication.processEvents()
        try:
            if ONLINE_REQUIRED and code.startswith(CARD_PREFIX + '.'):
                self._license = activate_online(code)
            else:
                self._license = save_license(code)
        except LicenseError as exc:
            self._status_error(str(exc))
            return
        except OSError as exc:
            self._status_error(f'无法保存授权文件：{exc}')
            return
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(
            self,
            '激活成功',
            f'授权已绑定至本机。\n有效期：{self._license.expires}\n'
            f'买家：{self._license.buyer or "-"}　序号：{self._license.serial or "-"}',
        )
        self.accept()

    def _status_error(self, text: str) -> None:
        self.status.setStyleSheet('color: #c62828;')
        self.status.setText(text)

    def license(self) -> License | None:
        return self._license


def activate_dialog(reason: str = '') -> License | None:
    try:
        machine = get_machine_code()
    except LicenseError as exc:
        QMessageBox.critical(None, '无法启动', str(exc))
        return None
    existing = load_license(machine=machine)
    if existing is not None and not reason:
        return existing
    dialog = ActivationDialog(machine, reason)
    if dialog.exec() != QDialog.Accepted:
        return None
    return dialog.license()
