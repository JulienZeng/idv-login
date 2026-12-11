# coding=UTF-8
# Copyright (c) 2026 KKeygen. SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations
import os
import json
import sys
import threading
from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout
from logutil import setup_logger
logger = setup_logger()

def configure_windows_app_identity():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        set_app_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [wintypes.LPCWSTR]
        set_app_id.restype = ctypes.c_long
        set_app_id("KKeygen.idv-login.GUI")
    except Exception as exc:
        logger.debug(f"设置 Windows 应用标识失败: {type(exc).__name__}")


def _launcher_icon_path() -> str:
    candidates = []
    install_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.extend([
        os.path.join(install_root, "icon.ico"),
        os.path.join(install_root, "assets", "icon.ico"),
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "icon.ico"),
    ])
    bundle_root = getattr(sys, "_MEIPASS", "")
    if bundle_root:
        candidates.extend([
            os.path.join(bundle_root, "icon.ico"),
            os.path.join(bundle_root, "assets", "icon.ico"),
        ])
    return next((path for path in candidates if os.path.isfile(path)), "")


def configure_application_icon(app):
    icon_path = _launcher_icon_path()
    if not icon_path:
        logger.warning("未找到启动器图标，任务栏可能继续使用 Qt 默认图标")
        return
    icon = QIcon(icon_path)
    if icon.isNull():
        logger.warning("启动器图标无法读取")
        return
    app.setWindowIcon(icon)


def _minimize_console_window():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        get_console_window = ctypes.windll.kernel32.GetConsoleWindow
        get_console_window.argtypes = []
        get_console_window.restype = wintypes.HWND
        show_window = ctypes.windll.user32.ShowWindow
        show_window.argtypes = [wintypes.HWND, ctypes.c_int]
        show_window.restype = wintypes.BOOL
        hwnd = get_console_window()
        if hwnd:
            show_window(hwnd, 6)
    except Exception as exc:
        logger.debug(f"最小化控制台窗口失败: {type(exc).__name__}")


def register_url_scheme():
    pass


class _UISignalRouter(QObject):
    open_game_sig = pyqtSignal(str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._callback = None
        self.open_game_sig.connect(self._on_open_game)

    def set_callback(self, callback):
        self._callback = callback

    @pyqtSlot(str, str, str)
    def _on_open_game(self, game_id: str, initial_view: str, relogin_task: str):
        if self._callback:
            self._callback(game_id, initial_view, relogin_task)


class _MainThreadDispatcher(QObject):
    _dispatch_sig = pyqtSignal(object, object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._dispatch_sig.connect(self._execute)

    @pyqtSlot(object, object, object)
    def _execute(self, fn, args, bag):
        try:
            bag["value"] = fn(*args)
        except Exception as e:
            bag["error"] = e
        finally:
            bag["event"].set()

    def run_sync(self, fn, *args):
        if threading.current_thread() is threading.main_thread():
            return fn(*args)
        bag = {"event": threading.Event(), "value": None, "error": None}
        self._dispatch_sig.emit(fn, args, bag)
        bag["event"].wait()
        if bag["error"] is not None:
            raise bag["error"]
        return bag["value"]


class _ConsoleWindow(QDialog):
    """Display the bounded process output without relying on a WebUI version."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("IDV Login · 运行日志")
        self.resize(820, 520)
        self._cursor = -1
        self.output = QPlainTextEdit(self)
        self.output.setReadOnly(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.output)
        layout.addWidget(buttons)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._refresh)

    def _refresh(self):
        from console_capture import read_console_output
        snapshot = read_console_output()
        if snapshot["cursor"] == self._cursor:
            return
        scroll = self.output.verticalScrollBar()
        position = scroll.value()
        follow = position == scroll.maximum()
        self.output.setPlainText(snapshot["output"])
        scroll.setValue(scroll.maximum() if follow else position)
        self._cursor = snapshot["cursor"]

    def showEvent(self, event):
        self._refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)


class _HotfixWindow(QDialog):
    """Manual fallback for pages that do not expose the WebUI hotfix settings."""

    def __init__(self, request):
        super().__init__()
        self._request = request
        self._ids = []
        self._task_id = ""
        self.setWindowTitle("IDV Login · 热更新")
        self.resize(600, 400)
        self.details = QPlainTextEdit(self)
        self.details.setReadOnly(True)
        self.status = QLabel("新版界面可在“应用设置 → 热更新”中选择更新。", self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.reload_button = QPushButton("重新读取", self)
        self.install_button = QPushButton("安装全部可用更新并重启", self)
        self.install_button.setEnabled(False)
        self.reload_button.clicked.connect(self._reload)
        self.install_button.clicked.connect(self._install)
        layout = QVBoxLayout(self)
        for widget in (self.status, self.details, self.reload_button, self.install_button):
            layout.addWidget(widget)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._poll)

    def _call(self, path, **kwargs):
        code, _, body = self._request("/_idv-login/" + path, **kwargs)
        data = json.loads(body)
        if code >= 400:
            raise RuntimeError(data.get("error") or "热更新请求失败")
        return data

    def _reload(self):
        if self._task_id:
            self._timer.start()
            self._poll()
            return
        self._ids = []
        self.install_button.setEnabled(False)
        try:
            data = self._call("hotfix-status")
            items = data.get("items", [])
            self.details.setPlainText("当前版本：" + data.get("version", "") + "\n\n" +
                "\n\n".join(
                    f"{item['module']}（{'可安装' if item['applyable'] else '不可安装'}）\n"
                    f"{item.get('note') or '未提供说明'}\n{item.get('message', '')}"
                    for item in items
                ))
            if not data.get("available"):
                self.status.setText(data.get("available_reason") or "热更新清单不可用。")
                return
            self._ids = [item["id"] for item in items if item["applyable"]]
            self.install_button.setEnabled(bool(self._ids) and data.get("install_and_restart") is True)
            self.status.setText("下载和校验完成后会重启工具。关闭此窗口不会跳过更新。"
                                if self._ids else "当前没有可安装的热更新。")
        except Exception:
            self.status.setText("无法读取热更新，请稍后重新读取。")

    def _install(self):
        if self._task_id or not self.install_button.isEnabled():
            return
        self.install_button.setEnabled(False)
        try:
            data = self._call("hotfix-apply", method="POST", json_body={"ids": list(self._ids)})
            if data.get("success") is not True or not data.get("task_id"):
                raise RuntimeError("未能确认安装任务")
            self._task_id = data["task_id"]
            self.status.setText("正在下载和校验；完成后将自动重启工具。")
            self._timer.start()
        except Exception:
            self.status.setText("未能开始安装，请重新读取热更新状态。")

    def _poll(self):
        try:
            task = self._call("native/task-status", args={"task_id": self._task_id})
        except Exception:
            # Keep the task ID: a failed status read must not submit a second install.
            self._timer.stop()
            self.status.setText("无法确认安装结果；重新读取可继续查询当前任务。")
            return
        if task.get("status") != "done":
            return
        self._timer.stop()
        if task.get("success") and task.get("restarting"):
            self.status.setText("下载和校验完成，工具正在重启。")
        else:
            self._task_id = ""
            self.status.setText(task.get("error") or "安装未完成，请重新读取后重试。")

    def showEvent(self, event):
        self._reload()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)


class UIManager:
    def __init__(self, *, game_helper, ui_logger):
        self.game_helper = game_helper
        self.ui_logger = ui_logger
        self._window = None
        self._router = _UISignalRouter()
        self._router.set_callback(self._do_open_for_game)
        self._dispatcher = _MainThreadDispatcher()
        self._tray = None
        self._tray_menu = None
        self._console_window = None
        self._hotfix_window = None
        self._setup_tray()

    def _setup_tray(self):
        if sys.platform != "win32" or sys.stdin is not None:
            return
        from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
        app = QApplication.instance()
        if app is None or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self._tray_menu = QMenu()
        self._tray_menu.addAction("打开启动器", lambda: self.open_for_game())
        self._tray_menu.addAction("查看运行日志", lambda: self.show_console_output())
        self._tray_menu.addAction("检查热更新", lambda: self.show_hotfix_updates())
        self._tray_menu.addSeparator()
        self._tray_menu.addAction("退出工具", lambda: app.quit())
        self._tray = QSystemTrayIcon(app.windowIcon(), app)
        self._tray.setToolTip("IDV Login（右键可退出工具）")
        self._tray.setContextMenu(self._tray_menu)
        self._tray.activated.connect(
            lambda reason: self.open_for_game()
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None
        )
        app.aboutToQuit.connect(self._tray.hide)
        self._tray.show()

    def show_console_output(self):
        if self._console_window is None:
            self._console_window = _ConsoleWindow()
        self._console_window.show()
        self._console_window.raise_()
        self._console_window.activateWindow()

    def show_hotfix_updates(self):
        if self._hotfix_window is None:
            from local_handler import LocalRequestHandler
            handler = LocalRequestHandler(game_helper=self.game_helper, logger=self.ui_logger)
            self._hotfix_window = _HotfixWindow(handler.handle_simple)
        self._hotfix_window.show()
        self._hotfix_window.raise_()
        self._hotfix_window.activateWindow()

    def open_for_game(self, game_id='', initial_view='', relogin_task=''):
        self._router.open_game_sig.emit(game_id, initial_view, relogin_task)

    def start_system_move(self):
        def move():
            window = self._window
            if window is None or not window.isVisible():
                return False
            handle = window.windowHandle()
            return bool(handle and handle.startSystemMove())
        return bool(self._dispatcher.run_sync(move))

    def toggle_maximized(self):
        def toggle():
            if self._window is None or not self._window.isVisible():
                return False
            self._window.toggle_maximized()
            return True
        return bool(self._dispatcher.run_sync(toggle))

    def _force_foreground(self):
        if self._window is None:
            return
        from local_handler import LocalRequestHandler
        LocalRequestHandler._force_dialog_foreground(self._window)
