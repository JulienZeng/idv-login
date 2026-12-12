"""Exercise staged OPPO and vivo imports and native selection with synthetic credentials.

Never starts main.py, changes system settings or contacts a channel service.
"""
import base64
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

SOURCE = Path(os.environ.get('IDV_TEST_SOURCE_ROOT', Path(__file__).resolve().parents[1] / 'dist/src'))
sys.path.insert(0, str(SOURCE))
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QListWidget


def main():
    vivo = "--vivo" in sys.argv
    channel, provider = ("nearme_vivo", "vivo") if vivo else ("oppo", "OPPO")
    title = f"保存 {provider} 小号"
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setProperty('_main_loop_running', True)
    if sys.platform == 'win32':
        assert app.platformName() == 'windows'
        assert sys.maxsize == 2**63 - 1, '64-bit Python required'
    with tempfile.TemporaryDirectory(prefix='idv-subaccounts-smoke-') as directory:
        record_path = Path(directory) / 'channels.json'
        config = {'FP_CHANNEL_RECORD': str(record_path), 'FP_WORKDIR': directory}
        genv = SimpleNamespace(get=lambda key, default=None: config.get(key, default),
                               set=lambda key, value, *args, **kwargs: config.update({key: value}))
        response = dict(accountToken=dict(idToken='fixture', accessToken='fixture', refreshToken='fixture'),
                        ssoid='fixture-parent', primaryToken='fixture', refreshTicket='fixture')

        class Login:
            def __init__(self, **kwargs):
                pass

            def webLogin(self, *, on_complete, **kwargs):
                QTimer.singleShot(0, lambda: on_complete(response))

        class VivoLogin:
            def __init__(self, package):
                self.cookies = {}
                self.cookieRecords = None

            def webLogin(self, cookies, on_complete=None, **kwargs):
                if on_complete:
                    self.cookies = {"fixture": "parent"}
                    self.cookieRecords = [{"name": "fixture", "value": "parent"}]
                else:
                    assert cookies == {"fixture": "parent"}
                    if sys.platform == "win32":
                        assert kwargs["cookie_records"] == [{"name": "fixture", "value": "parent"}]
                data = dict(openId="fixture-parent", nickName="vivo",
                            subAccounts=[dict(subOpenId=a["account_id"], nickName=a["account_name"])
                                         for a in accounts])
                if on_complete:
                    QTimer.singleShot(0, lambda: on_complete(data))
                else:
                    return data

            def loginSubAccount(self, selected):
                worker_threads.append(threading.get_ident())
                assert self.cookies == {"fixture": "parent"}
                return "token-" + selected

        with patch.dict(sys.modules, {
            'envmgr': SimpleNamespace(genv=genv),
            'logutil': SimpleNamespace(setup_logger=lambda: Mock(), user_notice=Mock(), safe_exception=Mock()),
            'cloudRes': SimpleNamespace(CloudRes=Mock()),
            'cloudSync': SimpleNamespace(CloudSyncManager=Mock()),
            'channelHandler.vivoLogin.vivoChannel': SimpleNamespace(VivoLogin=VivoLogin),
            'channelHandler.oppoLogin.oppoChannel': SimpleNamespace(OppoLogin=Login),
        }):
            import app_state
            from channelmgr import ChannelManager
            from channelHandler.oppoChannelHandler import oppoChannel
            from channelHandler.vivoChannelHandler import vivoChannel
            from channelHandler import channelUtils
            from local_handler import LocalRequestHandler
            from buildinfo import VERSION
            assert re.fullmatch(r'v?\d+\.\d+\.\d+-(stable|beta)(?:\+[\w.-]+)?', VERSION), VERSION
            config['VERSION'] = VERSION
            app_state.app = app
            app_state._ensure_invoker()
            app_state.fake_device = {'udid': 'fixture-device'}
            manager = object.__new__(ChannelManager)
            manager.channels, manager.db_sync, manager.game_helper = [], None, None
            manager.logger = Mock()
            manager._pending_login_channel = None
            app_state.channels_helper = manager
            handler = object.__new__(LocalRequestHandler)
            handler.logger = Mock()
            main_thread = threading.get_ident()
            worker_threads = []
            accounts = [{'account_id': 'fixture-A', 'account_name': '小号 A'},
                        {'account_id': 'fixture-B', 'account_name': '小号 B'}]

            def fetch(*args, **kwargs):
                worker_threads.append(threading.get_ident())
                return dict(sessionid='fixture-ticket', sdk_version='fixture', extra_data='', realname=''), accounts

            errors, shown = [], []
            timer = QTimer()
            timer.setInterval(25)
            def choose():
                record = manager._pending_login_channel
                dialog = getattr(record, '_active_dialog', None)
                if dialog is None:
                    return
                timer.stop()
                try:
                    assert dialog.windowTitle() == title
                    lst = dialog.findChild(QListWidget)
                    assert lst.count() == 2
                    for i in range(lst.count()):
                        lst.item(i).setCheckState(Qt.CheckState.Checked)
                    shown.append(dialog.windowTitle())
                    output = Path(f'build-reports/{provider.lower()}-subaccounts-dialog.png')
                    output.parent.mkdir(parents=True, exist_ok=True)
                    assert dialog.grab().save(str(output))
                    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
                except Exception as error:
                    errors.append(error)
                    dialog.reject()
            timer.timeout.connect(choose)
            timer.start()
            with patch.object(oppoChannel, '_ensure_authorized', return_value=True), \
                 patch.object(oppoChannel, '_get_gamesdk_accounts', side_effect=fetch), \
                 patch.object(channelUtils, '_get_my_ip', return_value='127.0.0.1'), \
                 patch.object(channelUtils, 'postSignedData', return_value={
                     'unisdk_login_json': base64.b64encode(b'{"username":"fixture"}').decode()}):
                status, _, body = handler.handle_simple('/_idv-login/import', args={'channel': channel, 'game_id': 'h55'})
                task = json.loads(body)
                assert status == 200 and task['status'] == 'pending'
                deadline = time.monotonic() + 20
                while handler._pending_imports[task['task_id']]['status'] == 'pending' and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.01)
                status, _, body = handler.handle_simple('/_idv-login/import-status', args={'task_id': task['task_id']})
                assert status == 200 and json.loads(body) == {'status': 'done', 'success': True}, errors
                assert shown == [title] and not errors
                assert worker_threads and all(t != main_thread for t in worker_threads)
                saved = json.loads(record_path.read_text(encoding='utf-8'))
                assert len(saved) == 2 and len({r['uuid'] for r in saved}) == 2
                adapter = vivoChannel if vivo else oppoChannel
                restored = [adapter.from_dict(r).restore_common(r) for r in saved]
                if vivo:
                    assert [r.chosenAccount for r in restored] == ['fixture-A', 'fixture-B']
                    assert [r.name for r in restored] == ['vivo-小号 A', 'vivo-小号 B']
                    assert len(worker_threads) == 2
                assert [r.request_unisdk('h55', force=True)['user_id'] for r in restored] == ['fixture-A', 'fixture-B']
            timer.stop()
            status, _, body = handler.handle_simple('/_idv-login/health')
            assert status == 200 and json.loads(body)['version'] == VERSION
            print(f'PASS: {provider} staged import route, browser completion, visible A/B checkboxes, two persisted rows and separate restored logins')
            print('PASS: compatible package version and background credential preparation')


if __name__ == '__main__':
    main()
