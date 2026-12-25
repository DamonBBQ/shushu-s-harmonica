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
    app = QApplication(sys.argv)
    app.setApplicationName('Delta Harmonica Player')
    app.setApplicationVersion(__version__)
    window = MainWindow()
    window.setWindowTitle(f'{window.windowTitle()} v{app.applicationVersion()}')
    window.closed.connect(app.quit, Qt.QueuedConnection)
    window.show()
    return qt_exec(app)


if __name__ == '__main__':
    raise SystemExit(main())
