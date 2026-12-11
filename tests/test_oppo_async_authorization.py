"""Keep OPPO's post-login network exchange off the GUI thread."""
import queue
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from test_channel_credential_reuse import adapter


class OppoAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.dispatched = queue.Queue()
        cls, _ = adapter('oppoChannelHandler.py', 'oppoChannel', ('request_user_login',),
            threading=threading, app_state=SimpleNamespace(run_on_main_thread=self.dispatched.put),
            prefer_device_id_from_login_resp=lambda *args: None, DEFAULT_CONSTS=None)
        self.record = cls()
        self.record.uuid, self.record.game_id = 'fixture', 'h55'
        self.record.loginResp, self.record.oppo_open_account = {'ssoid': 'old'}, {'old': True}
        self.record.unisdk_cache = {'old': True}
        self.record.mark_manual_login_success = Mock()
        self.record.oppoLogin = SimpleNamespace(webLogin=lambda **kwargs: kwargs['on_complete'](self.response))
        self.record._ensure_authorized = Mock(return_value=True)
        self.response = dict(accountToken=dict(idToken='fixture', accessToken='fixture', refreshToken='fixture'),
                             ssoid='new', primaryToken='fixture', refreshTicket='fixture')

    def test_slow_authorization_returns_without_blocking_and_dispatches_completion(self):
        started, release = threading.Event(), threading.Event()
        caller = threading.get_ident()
        def authorize():
            self.assertNotEqual(threading.get_ident(), caller)
            started.set()
            if not release.wait(3):
                raise TimeoutError('test authorization was not released')
            return True
        self.record._ensure_authorized.side_effect = authorize
        done = Mock()
        try:
            self.record.request_user_login(on_complete=done)
            self.assertTrue(started.wait(1))
            self.assertTrue(self.dispatched.empty())
            done.assert_not_called()
        finally:
            release.set()
        callback = self.dispatched.get(timeout=2)
        done.assert_not_called()
        callback()
        done.assert_called_once_with(True)
        self.assertEqual(self.record.unisdk_cache, {})
        self.record.mark_manual_login_success.assert_called_once_with('h55')

    def test_failed_authorization_restores_credentials_and_reports_once(self):
        previous = self.record.loginResp, self.record.oppo_open_account
        error = TimeoutError('synthetic timeout')
        self.record._ensure_authorized.side_effect = error
        done = Mock()
        self.record.request_user_login(on_complete=done)
        self.dispatched.get(timeout=2)()
        done.assert_called_once_with(error)
        self.assertIs(self.record.loginResp, previous[0])
        self.assertIs(self.record.oppo_open_account, previous[1])
        self.record.mark_manual_login_success.assert_not_called()

    def test_cancel_does_not_authorize_or_report_success(self):
        self.response = None
        done = Mock()
        self.record.request_user_login(on_complete=done)
        self.dispatched.get(timeout=2)()
        done.assert_called_once_with(None)
        self.record._ensure_authorized.assert_not_called()

    def test_synchronous_caller_keeps_synchronous_return(self):
        self.record.oppoLogin.webLogin = lambda **kwargs: self.response
        self.assertIs(self.record.request_user_login(), True)
        self.assertTrue(self.dispatched.empty())


if __name__ == '__main__':
    unittest.main()
