"""Offline OPPO multi-account import, persistence and login selection regressions."""
import ast
import base64
import copy
import json
import os
import queue
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
from typing import Any, Dict, Optional, Tuple
from unittest.mock import Mock, patch

import test_game_credential_lifecycle as lifecycle


class OppoSubaccountTests(unittest.TestCase):
    def setUp(self):
        # Reuse the isolated base Channel/manager harness, without loading the app.
        self.fixture = lifecycle.CredentialLifecycleTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.manager = self.fixture.manager
        self.app = self.fixture.app
        self.dispatched = queue.Queue()
        self.app.run_on_main_thread = self.dispatched.put
        self.app.cloud_res = None
        self.app.fake_device = {'udid': 'fixture-device'}
        utils = sys.modules['channelHandler.channelUtils']
        utils.buildSAUTH = lambda channel, app, uid, token, game, version, extra: dict(
            gameid=game, login_channel=channel, sdkuid=uid, sessionid=token)
        utils.postSignedData = Mock(return_value={
            'unisdk_login_json': base64.b64encode(b'{"username":"fixture"}').decode()})
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'records.json'
        env = {'FP_CHANNEL_RECORD': str(self.path)}
        self.genv = types.SimpleNamespace(get=lambda key, default=None: env.get(key, default),
                                         set=lambda key, value, *args: env.update({key: value}),
                                         discard_cached=Mock())
        namespace = dict(channelmgr=types.SimpleNamespace(channel=self.fixture.Base),
                         time=time, json=json, base64=base64, copy=copy, uuid=uuid, threading=threading,
                         Any=Any, Dict=Dict, Optional=Optional, genv=self.genv,
                         app_state=self.app, setup_logger=lambda: self.fixture.logger,
                         getShortGameId=utils.getShortGameId, OppoLogin=Mock(),
                         DEFAULT_CONSTS=None, prefer_device_id_from_login_resp=lambda *args: None)
        self.labels, self.Adapter = lifecycle.source_classes('channelHandler/oppoChannelHandler.py',
            ('_account_labels', 'oppoChannel'), namespace)
        self.original_login = self.Adapter.request_user_login
        self.login_factory = namespace['OppoLogin']
        self.accounts = [{'account_id': 'child-A', 'account_name': '小号 A'},
                         {'account_id': 'child-B', 'account_name': '小号 B'}]
        self.fetch = Mock(side_effect=lambda *args, **kwargs: (
            dict(sessionid='fixture-ticket', sdk_version='fixture-sdk', extra_data='', realname=''),
            copy.deepcopy(self.accounts)))
        self.Adapter._get_gamesdk_accounts = self.fetch
        self.select_accounts = self.Adapter._select_accounts
        self.selector = Mock(side_effect=lambda accounts, **kwargs: accounts)
        self.Adapter._select_accounts = self.selector
        self.login_result = True

        def login(record, on_complete=None, **kwargs):
            record.loginResp = {'accountToken': {'idToken': 'fixture-parent-token'}}
            if on_complete:
                on_complete(self.login_result)
                return None
            return self.login_result
        self.Adapter.request_user_login = login
        ns = self.fixture.namespace
        ns['genv'] = self.genv
        ns['_manual_adapter'] = lambda name: (self.Adapter, 'phone-') if name == 'oppo' else (None, '')
        lifecycle.source_classes('channelmgr.py', ('_load_channel_records', 'legacy_record_source'), ns)
        self.Policy, = lifecycle.source_classes('account_list_policy.py', ('AccountListPolicy',),
            dict(genv=self.genv, getShortGameId=utils.getShortGameId, re=re))
        self.settings = dict(enabled=True, auto_import_new=True, limit_enabled=False,
                             games={'h55': {'enabled': True, 'account_uuids': []}})
        self.Policy.get_settings = lambda _: self.settings
        self.Policy.games = lambda _: [{'game_id': 'h55', 'short_game_id': 'h55', 'name': '测试游戏'}]
        self.Policy._save_settings = Mock()
        sys.modules['account_list_policy'].AccountListPolicy = self.Policy
        path_patch = patch.object(sys, 'path', [str(lifecycle.SRC)] + sys.path)
        path_patch.start()
        self.addCleanup(path_patch.stop)
        # Exercise the production atomic serializer against only a temp file.
        self.manager.save_records = types.MethodType(self.fixture.Manager.save_records, self.manager)
        self.manager._pending_login_channel = None

    def do_import(self, *, asynchronous=False):
        if asynchronous:
            done = Mock()
            self.manager.manual_import('oppo', 'h55', on_complete=done)
            self.wait_for(done)
            done.assert_called_once_with(True)
            self.assertIsNone(self.manager._pending_login_channel)
        else:
            self.assertIs(self.manager.manual_import('oppo', 'h55'), True)
        return self.manager.channels

    def wait_for(self, done):
        deadline = time.monotonic() + 5
        while not done.called and time.monotonic() < deadline:
            try:
                self.dispatched.get(timeout=.1)()
            except queue.Empty:
                pass
        self.assertTrue(done.called, 'OPPO import did not complete')

    def test_batch_import_persists_two_independent_bound_records(self):
        a, b = self.do_import()
        self.assertNotEqual(a.uuid, b.uuid)
        self.assertEqual([a.name, b.name], ['小号 A', '小号 B'])
        self.assertEqual([a.chosen_account_id, b.chosen_account_id], ['child-A', 'child-B'])
        self.assertFalse(a.crossGames or b.crossGames)
        self.assertEqual(len(json.loads(self.path.read_text())), 2)
        self.assertEqual(self.settings['games']['h55']['account_uuids'], [a.uuid, b.uuid])
        a.loginResp['accountToken']['idToken'] = 'changed-fixture'
        a.oppo_open_account['chosen_account']['account_id'] = 'changed-fixture'
        a.unisdk_cache['h55']['packet']['token'] = 'changed-fixture'
        self.assertEqual(b.loginResp['accountToken']['idToken'], 'fixture-parent-token')
        self.assertEqual(b.current_sdkuid(), 'child-B')
        self.assertNotEqual(b.unisdk_cache['h55']['packet']['token'], 'changed-fixture')

    def test_callback_import_and_login_page_selection_after_restart(self):
        self.do_import(asynchronous=True)
        restored = self.fixture.Manager()
        rows = restored.list_channels('h55')
        self.assertEqual({row['name'] for row in rows}, {'小号 A', '小号 B'})
        self.assertEqual(restored.list_channels('g37'), [])
        expected = {'小号 A': 'child-A', '小号 B': 'child-B'}
        self.selector.reset_mock()
        for row in rows:
            record = restored.query_channel(row['uuid'])
            packet = record.request_unisdk('h55', force=True)
            self.assertEqual(self.fixture.channel_cache.packet_identity(packet), ('h55', 'oppo', expected[row['name']]))
        self.selector.assert_not_called()
        policy = self.Policy(restored)
        self.assertEqual(len(policy._candidates('h55')), 2)
        self.assertEqual(len(policy.select()['h55']), 2)

    def test_reimport_keeps_uuid_and_custom_name_without_duplicate_rows(self):
        a, b = self.do_import()
        a.name = '我的 A'
        a_uuid, b_uuid = a.uuid, b.uuid
        self.manager.save_records()
        self.selector.side_effect = lambda accounts, **kwargs: accounts[:1]
        self.do_import()
        self.assertEqual(len(self.manager.channels), 2)
        self.assertIs(self.manager.query_channel(b_uuid), b)
        updated = self.manager.query_channel(a_uuid)
        self.assertIsNot(updated, a)
        self.assertEqual(updated.name, '我的 A')
        self.assertEqual(updated.chosen_account_id, 'child-A')

    def test_missing_bound_child_never_falls_back_even_with_only_one_sibling(self):
        a, b = self.do_import()
        self.accounts = self.accounts[1:]
        self.selector.reset_mock()
        for interactive in (True, False):
            with self.assertRaises(ValueError):
                a.request_unisdk('h55', interactive=interactive, force=True)
            self.assertEqual(a.chosen_account_id, 'child-A')
            self.assertEqual(a.sdk_identity('h55'), ('h55', 'oppo', 'child-A'))
        self.selector.assert_not_called()
        self.assertEqual(b.request_unisdk('h55', force=True)['user_id'], 'child-B')

    def test_reimport_upgrades_old_fixed_child_without_a_cached_packet(self):
        a, b = self.do_import()
        a.name = '旧版 A'
        a.crossGames = True  # Old imports retained the parent account's flag.
        a.unisdk_cache.clear()
        self.manager.save_records()
        self.do_import()
        self.assertEqual(len(self.manager.channels), 2)
        updated = self.manager.query_channel(a.uuid)
        self.assertEqual(updated.name, '旧版 A')
        self.assertFalse(updated.crossGames)
        self.assertEqual(updated.sdk_identity('h55'), ('h55', 'oppo', 'child-A'))

    def test_cannot_use_bound_child_for_another_game(self):
        a, _ = self.do_import()
        self.fetch.reset_mock()
        with self.assertRaises(ValueError):
            a.request_unisdk('g37', force=True)
        self.fetch.assert_not_called()

    def test_cancel_preserves_existing_records_and_file(self):
        self.do_import()
        previous, content = self.manager.channels[:], self.path.read_bytes()
        self.selector.side_effect = None
        self.selector.return_value = None
        done = Mock()
        self.manager.manual_import('oppo', 'h55', on_complete=done)
        self.wait_for(done)
        done.assert_called_once_with(None)
        self.assertEqual(self.manager.channels, previous)
        self.assertEqual(self.path.read_bytes(), content)

    def test_failure_issuing_second_child_does_not_save_first_child(self):
        def fetch(*args, **kwargs):
            # Discovery and A succeed; B vanishes before issuing its credential.
            accounts = self.accounts if self.fetch.call_count < 3 else self.accounts[:1]
            return dict(sessionid='fixture', sdk_version='fixture', extra_data='', realname=''), accounts
        self.fetch.side_effect = fetch
        self.assertIs(self.manager.manual_import('oppo', 'h55'), False)
        self.assertEqual(self.manager.channels, [])
        self.assertFalse(self.path.exists())

    def test_save_failure_rolls_back_reimported_rows(self):
        self.do_import()
        previous, content = self.manager.channels[:], self.path.read_bytes()
        self.manager.save_records = Mock(side_effect=OSError('fixture-write-failed'))
        self.assertIs(self.manager.manual_import('oppo', 'h55'), False)
        self.assertEqual(self.manager.channels, previous)
        self.assertEqual(self.path.read_bytes(), content)

    def test_single_child_still_shows_selection_instead_of_silently_skipping_it(self):
        self.accounts = self.accounts[:1]
        self.do_import()
        self.selector.assert_called_once_with(self.accounts, multiple=True)
        self.assertEqual(self.manager.channels[0].chosen_account_id, 'child-A')

    def test_duplicate_display_names_are_distinct(self):
        self.accounts[0]['account_name'] = self.accounts[1]['account_name'] = '同名小号'
        a, b = self.do_import()
        self.assertNotEqual(a.name, b.name)
        self.assertNotIn('child-', a.name + b.name)

    def test_qt_multi_selector_saves_both_and_disables_empty_selection(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PyQt6.QtCore import Qt, QTimer
        from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QListWidget
        qt_app = QApplication.instance() or QApplication([])
        record = self.Adapter({'login_channel': 'oppo', 'code': 'fixture'}, game_id='h55')
        errors = []

        def choose():
            dialog = record._active_dialog
            try:
                lst = dialog.findChild(QListWidget)
                ok = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
                lst.item(0).setCheckState(Qt.CheckState.Unchecked)
                self.assertFalse(ok.isEnabled())
                for i in range(lst.count()):
                    lst.item(i).setCheckState(Qt.CheckState.Checked)
                self.assertTrue(ok.isEnabled())
                ok.click()
            except Exception as error:
                errors.append(error)
                dialog.reject()

        QTimer.singleShot(0, choose)
        self.assertEqual(self.select_accounts(record, self.accounts, multiple=True), self.accounts)
        self.assertEqual(errors, [])
        self.assertIsNone(record._active_dialog)
        qt_app.processEvents()

    def test_qt_selector_cancel_returns_no_records(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication
        qt_app = QApplication.instance() or QApplication([])
        record = self.Adapter({'login_channel': 'oppo', 'code': 'fixture'}, game_id='h55')
        QTimer.singleShot(0, lambda: record._active_dialog.reject())
        self.assertIsNone(self.select_accounts(record, self.accounts, multiple=True))
        self.assertIsNone(record._active_dialog)
        qt_app.processEvents()

    def test_real_import_route_reaches_multi_dialog_after_browser_completion(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PyQt6.QtCore import Qt, QTimer
        from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QListWidget
        qt_app = QApplication.instance() or QApplication([])
        qt_app.setProperty('_main_loop_running', True)
        self.addCleanup(lambda: qt_app.setProperty('_main_loop_running', False))
        self.app.channels_helper = self.manager
        self.Adapter.request_user_login = self.original_login
        authorization_threads = []
        self.Adapter._ensure_authorized = lambda _: authorization_threads.append(threading.get_ident()) or True
        response = dict(accountToken=dict(idToken='fixture', accessToken='fixture', refreshToken='fixture'),
                        ssoid='fixture-parent', primaryToken='fixture', refreshTicket='fixture')
        self.login_factory.return_value.webLogin.side_effect = lambda **kwargs: kwargs['on_complete'](response)
        main_thread = threading.get_ident()
        fetch_threads = []
        original_fetch = self.fetch.side_effect
        def fetch(*args, **kwargs):
            fetch_threads.append(threading.get_ident())
            return original_fetch(*args, **kwargs)
        self.fetch.side_effect = fetch
        dialogs, errors = [], []
        def select(record, accounts, **kwargs):
            self.assertEqual(threading.get_ident(), main_thread)
            def choose():
                dialog = record._active_dialog
                try:
                    dialogs.append(dialog.windowTitle())
                    lst = dialog.findChild(QListWidget)
                    self.assertEqual(lst.count(), 2)
                    for i in range(lst.count()):
                        lst.item(i).setCheckState(Qt.CheckState.Checked)
                    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
                except Exception as error:
                    errors.append(error)
                    dialog.reject()
            QTimer.singleShot(0, choose)
            return self.select_accounts(record, accounts, **kwargs)
        self.Adapter._select_accounts = select
        tree = ast.parse((lifecycle.SRC / 'local_handler.py').read_text())
        owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'LocalRequestHandler')
        owner.body = [n for n in owner.body if isinstance(n, ast.FunctionDef)
                      and n.name in ('_import_channel', '_import_status', '_json_response')]
        ns = dict(app_state=self.app, json=json, Tuple=Tuple)
        exec(compile(ast.Module(body=[owner], type_ignores=[]), 'local_handler.py', 'exec'), ns)
        handler = ns['LocalRequestHandler']()
        handler._pending_imports = ns['LocalRequestHandler']._pending_imports = {}
        status, _, body = handler._import_channel({'channel': 'oppo', 'game_id': 'h55'}, None, 'GET')
        self.assertEqual(status, 200)
        task = json.loads(body)
        self.assertEqual(task['status'], 'pending')
        self.assertFalse(self.path.exists())
        deadline = time.monotonic() + 5
        while handler._pending_imports[task['task_id']]['status'] == 'pending' and time.monotonic() < deadline:
            try:
                self.dispatched.get(timeout=.1)()
            except queue.Empty:
                qt_app.processEvents()
        _, _, body = handler._import_status({'task_id': task['task_id']}, None, 'GET')
        self.assertEqual(json.loads(body), {'status': 'done', 'success': True})
        self.assertEqual(dialogs, ['保存 OPPO 小号'])
        self.assertEqual(errors, [])
        self.assertTrue(fetch_threads and all(t != main_thread for t in fetch_threads))
        self.assertTrue(authorization_threads and all(t != main_thread for t in authorization_threads))
        self.assertEqual(len(json.loads(self.path.read_text())), 2)
        self.assertEqual({r.chosen_account_id for r in self.manager.channels}, {'child-A', 'child-B'})
        qt_app.processEvents()


if __name__ == '__main__':
    unittest.main()
