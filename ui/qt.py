"""Qt 5.15 for Win32, Qt 6 for other targets."""
import sys
from contextlib import contextmanager

QT5 = sys.platform == 'win32' and sys.maxsize == 2**31 - 1

if QT5:
    from PySide2 import QtCore, QtGui, QtWidgets
    from PySide2.QtWidgets import QShortcut
else:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtGui import QShortcut


def qt_exec(target, *args):
    return target.exec_(*args) if QT5 else target.exec(*args)


def mouse_pos(event):
    return event.pos() if QT5 else event.position().toPoint()


def global_pos(event):
    return event.globalPos() if QT5 else event.globalPosition().toPoint()


@contextmanager
def QSignalBlocker(obj):
    blocked = obj.blockSignals(True)
    try:
        yield
    finally:
        obj.blockSignals(blocked)


QAbstractItemView = QtWidgets.QAbstractItemView
QApplication = QtWidgets.QApplication
QBrush = QtGui.QBrush
QCheckBox = QtWidgets.QCheckBox
QCloseEvent = QtGui.QCloseEvent
QColor = QtGui.QColor
QComboBox = QtWidgets.QComboBox
QCursor = QtGui.QCursor
QDesktopServices = QtGui.QDesktopServices
QDialog = QtWidgets.QDialog
QEvent = QtCore.QEvent
QFileDialog = QtWidgets.QFileDialog
QFrame = QtWidgets.QFrame
QGridLayout = QtWidgets.QGridLayout
QGuiApplication = QtGui.QGuiApplication
QHBoxLayout = QtWidgets.QHBoxLayout
QHeaderView = QtWidgets.QHeaderView
QHideEvent = QtGui.QHideEvent
QIcon = QtGui.QIcon
QKeySequence = QtGui.QKeySequence
QLabel = QtWidgets.QLabel
QLineEdit = QtWidgets.QLineEdit
QListWidget = QtWidgets.QListWidget
QListWidgetItem = QtWidgets.QListWidgetItem
QMainWindow = QtWidgets.QMainWindow
QMenu = QtWidgets.QMenu
QMessageBox = QtWidgets.QMessageBox
QModelIndex = QtCore.QModelIndex
QMouseEvent = QtGui.QMouseEvent
QObject = QtCore.QObject
QPainter = QtGui.QPainter
QPainterPath = QtGui.QPainterPath
QPalette = QtGui.QPalette
QPen = QtGui.QPen
QPixmap = QtGui.QPixmap
QPlainTextEdit = QtWidgets.QPlainTextEdit
QPoint = QtCore.QPoint
QPointF = QtCore.QPointF
QPolygonF = QtGui.QPolygonF
QProgressBar = QtWidgets.QProgressBar
QPushButton = QtWidgets.QPushButton
QRect = QtCore.QRect
QRectF = QtCore.QRectF
QRunnable = QtCore.QRunnable
QScreen = QtGui.QScreen
QSettings = QtCore.QSettings
QSize = QtCore.QSize
QSizePolicy = QtWidgets.QSizePolicy
QSlider = QtWidgets.QSlider
QSpinBox = QtWidgets.QSpinBox
QStandardPaths = QtCore.QStandardPaths
QStyle = QtWidgets.QStyle
QStyleOptionButton = QtWidgets.QStyleOptionButton
QStyleOptionViewItem = QtWidgets.QStyleOptionViewItem
QStyledItemDelegate = QtWidgets.QStyledItemDelegate
QTabWidget = QtWidgets.QTabWidget
QTableWidget = QtWidgets.QTableWidget
QTableWidgetItem = QtWidgets.QTableWidgetItem
QThread = QtCore.QThread
QThreadPool = QtCore.QThreadPool
QTimer = QtCore.QTimer
QToolTip = QtWidgets.QToolTip
QUrl = QtCore.QUrl
QVBoxLayout = QtWidgets.QVBoxLayout
QWidget = QtWidgets.QWidget
Qt = QtCore.Qt
Signal = QtCore.Signal
Slot = QtCore.Slot
