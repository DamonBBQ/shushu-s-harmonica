import sys

from ui.qt import qt_exec
from ui.qt import Qt
from ui.qt import QApplication

from core.version import __version__
from ui.main_window import MainWindow


def main() -> int:
    # 商业版启动闸门：防篡改自检 + 防调试（源码运行时自动跳过）
    from core.guard import startup_gate

    gate_error = startup_gate()
    cli_flags = ('--audio-self-test', '--machine-code', '--license-info', '--online-check', '--activate')
    if gate_error and any(flag in sys.argv for flag in cli_flags):
        print(gate_error, file=sys.stderr)
        return 1

    if '--audio-self-test' in sys.argv:
        from core.audio_check import check
        check()
        return 0

    # 商业版：激活与在线复核必须在创建任何业务窗口之前完成，未授权直接退出。
    from core.license import (
        CARD_PREFIX,
        ONLINE_REQUIRED,
        LicenseError,
        activate_or_exit,
        get_machine_code,
        save_license,
    )
    from core.online_license import activate_online, check_on_startup

    if '--machine-code' in sys.argv:
        print(get_machine_code())
        return 0
    if '--license-info' in sys.argv:
        from core.license import COMMERCIAL_EDITION, UPDATES_ENABLED, ACTIVATION_URL, load_license
        code = get_machine_code()
        lic = load_license()
        state = (
            f'已激活 | 有效期 {lic.expires} | 买家 {lic.buyer or "-"} | 序号 {lic.serial or "-"}'
            if lic else '未激活'
        )
        print(f'商业版 {COMMERCIAL_EDITION} | 机器码 {code} | 在线更新 {UPDATES_ENABLED} | '
              f'在线激活 {"开" if ONLINE_REQUIRED else "关"} | {state}')
        if ACTIVATION_URL:
            print(f'服务器 {ACTIVATION_URL}')
        return 0
    if '--online-check' in sys.argv:
        ok, reason = check_on_startup(timeout=6)
        print('在线复核通过' if ok else f'在线复核失败：{reason}')
        return 0 if ok else 1
    if '--activate' in sys.argv:
        index = sys.argv.index('--activate')
        if index + 1 >= len(sys.argv):
            print('缺少激活码参数', file=sys.stderr)
            return 2
        argument = sys.argv[index + 1].strip()
        try:
            lic = (activate_online(argument) if ONLINE_REQUIRED and argument.startswith(CARD_PREFIX + '.')
                   else save_license(argument))
        except (LicenseError, OSError) as exc:
            print(f'激活失败：{exc}', file=sys.stderr)
            return 1
        print(f'激活成功：{lic.machine} | 有效期 {lic.expires} | {lic.buyer or "-"}')
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName('Delta Harmonica Player')
    app.setApplicationVersion(__version__)
    if gate_error:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.critical(None, '无法启动', gate_error)
        return 1
    if activate_or_exit() is None:
        return 0
    ok, reason = check_on_startup()
    if not ok:
        from ui.license_dialog import activate_dialog

        if activate_dialog(reason) is None:
            return 0

    window = MainWindow()
    window.setWindowTitle(f'{window.windowTitle()} v{app.applicationVersion()}')
    window.closed.connect(app.quit, Qt.QueuedConnection)
    window.show()
    from core.guard import start_guard

    start_guard(app, window)
    return qt_exec(app)


if __name__ == '__main__':
    raise SystemExit(main())
