# SPDX-License-Identifier: GPL-3.0-or-later
"""Native selection and worker dispatch shared by OPPO and vivo imports."""
from contextvars import copy_context
import threading


def run_worker(operation, deliver):
    import app_state
    context = copy_context()

    def worker():
        try:
            result = context.run(operation)
        except Exception as error:
            result = error
        app_state.run_on_main_thread(lambda: deliver(result))

    threading.Thread(target=worker, name="subaccount-import", daemon=True).start()


def select_accounts(owner, provider, accounts, labels, *, multiple=False):
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import (
        QApplication, QDialog, QDialogButtonBox, QLabel, QListWidget,
        QListWidgetItem,
    )
    from native_ui.dialogs import configure_account_list, dialog_layout, primary_button

    app_inst = QApplication.instance()
    if app_inst is None:
        import sys
        app_inst = QApplication(sys.argv)
    dialog = QDialog(QApplication.activeWindow())
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.setWindowTitle(f"保存 {provider} 小号" if multiple else f"选择 {provider} 小号")
    layout = dialog_layout(dialog)
    hint = QLabel(f"当前游戏返回 {len(accounts)} 个小号。勾选要保存的小号（可多选），每个小号将单独显示在登录页。"
                  if multiple else "请选择此条记录要绑定的小号：")
    hint.setWordWrap(True)
    layout.addWidget(hint)
    lst = QListWidget(dialog)
    configure_account_list(lst, len(accounts))
    for index, label in enumerate(labels):
        item = QListWidgetItem(label, lst)
        if multiple:
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if index == 0 else Qt.CheckState.Unchecked)
    lst.setCurrentRow(0)
    layout.addWidget(lst)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.layout().setSpacing(8)
    ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
    primary_button(ok)
    ok.setText("保存所选小号" if multiple else "确认")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    if multiple:
        lst.itemChanged.connect(lambda _: ok.setEnabled(any(
            lst.item(i).checkState() == Qt.CheckState.Checked for i in range(lst.count()))))
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    owner._active_dialog = dialog
    def foreground():
        if owner._active_dialog is dialog:
            dialog.raise_()
            dialog.activateWindow()
    QTimer.singleShot(0, foreground)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        if multiple:
            return [account for index, account in enumerate(accounts)
                    if lst.item(index).checkState() == Qt.CheckState.Checked]
        row = lst.currentRow()
        return [accounts[row]] if 0 <= row < len(accounts) else None
    finally:
        owner._active_dialog = None
        dialog.deleteLater()
