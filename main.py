import sys

from ui.qt import qt_exec
from ui.qt import Qt
from ui.qt import QApplication

from core.version import __version__
from ui.main_window import MainWindow


def main() -> int:
    if '--audio-self-test' in sys.argv:
        from core.audio_check import check
        check()
        return 0

    # 商业版：激活必须在创建任何业务窗口之前完成，未授权直接退出。
    from core.license import LicenseError, get_machine_code, save_license, activate_or_exit

    if '--machine-code' in sys.argv:
        print(get_machine_code())
        return 0
    if '--license-info' in sys.argv:
        from core.license import COMMERCIAL_EDITION, UPDATES_ENABLED, load_license
        code = get_machine_code()
        lic = load_license()
        state = (
            f'已激活 | 有效期 {lic.expires} | 买家 {lic.buyer or "-"} | 序号 {lic.serial or "-"}'
            if lic else '未激活'
        )
        print(f'商业版 {COMMERCIAL_EDITION} | 机器码 {code} | 在线更新 {UPDATES_ENABLED} | {state}')
        return 0
    if '--activate' in sys.argv:
        index = sys.argv.index('--activate')
        if index + 1 >= len(sys.argv):
            print('缺少激活码参数', file=sys.stderr)
            return 2
        try:
            lic = save_license(sys.argv[index + 1])
        except (LicenseError, OSError) as exc:
            print(f'激活失败：{exc}', file=sys.stderr)
            return 1
        print(f'激活成功：{lic.machine} | 有效期 {lic.expires} | {lic.buyer}')
        return 0
    app = QApplication(sys.argv)
    app.setApplicationName('Delta Harmonica Player')
    app.setApplicationVersion(__version__)
    if activate_or_exit() is None:
        return 0

    window = MainWindow()
    window.setWindowTitle(f'{window.windowTitle()} v{app.applicationVersion()}')
    window.closed.connect(app.quit, Qt.QueuedConnection)
    window.show()
    return qt_exec(app)


if __name__ == '__main__':
    raise SystemExit(main())
