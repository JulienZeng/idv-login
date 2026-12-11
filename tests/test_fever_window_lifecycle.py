"""Exercise tray reopening and navigation authorization without system setup."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from PyQt6.QtWidgets import QApplication
from fever_uimgr import FeverWindow
from fever_webview2_bridge import ENTRY, ORIGIN


class WindowLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        stub = SimpleNamespace(cancel_web_login=Mock())
        self.patch = patch.dict(sys.modules, {'channel_relogin': stub})
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.window = FeverWindow(SimpleNamespace(_tray=object(), ui_logger=Mock()))
        self.window.host = Mock()
        self.window._ready = True
        self.window._document_url = ENTRY
        self.window._navigation_id = 1
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)

    def test_repeated_tray_reopen_preserves_document_and_does_not_navigate(self):
        for _ in range(20):
            self.window.close()
            self.window.open()
            self.assertTrue(self.window.isVisible())
            self.assertEqual(self.window._document_url, ENTRY)
            self.assertEqual(self.window._navigation_id, 1)
        self.window.host.navigate.assert_not_called()
        self.window.host.close.assert_not_called()

    def test_explicit_target_navigates_but_plain_reopen_keeps_selected_game(self):
        target = ENTRY + '?game_id=h55&view=settings'
        self.window.open('h55', 'settings')
        self.window.host.navigate.assert_called_once_with(1, target)
        self.window.close()
        self.window.open()
        self.window.host.navigate.assert_called_once_with(1, target)
        self.assertEqual(self.window._pending_url, target)

    def test_same_url_reload_restores_authorization_before_first_api_request(self):
        # WebView2 does not emit SourceChanged when reloading the current URL.
        self.window._event('navigation', dict(page_id=1, allowed=True, navigation_id=2))
        self.assertEqual(self.window._document_url, '')
        self.window._event('content_loading', dict(page_id=1, navigation_id=2,
                                                 url=ENTRY, is_error_page=False))
        self.window.jobs = Mock()
        self.window._request(dict(request_id=17, page_id=1, url=ORIGIN+'/_idv-login/hotfix-status',
            method='GET', resource_context=8, header_items=[('X-IDV-UI', 'fever-webview2')]))
        self.window.jobs.submit.assert_called_once()
        self.window.host.respond.assert_not_called()

    def test_stale_foreign_and_error_documents_cannot_restore_authorization(self):
        self.window._event('navigation', dict(page_id=1, allowed=True, navigation_id=2))
        for changes in ({'navigation_id': 1}, {'page_id': 2}, {'is_error_page': True},
                        {'url': 'https://evil.invalid/index.html'}):
            self.window._event('content_loading', dict(
                dict(page_id=1, navigation_id=2, url=ENTRY, is_error_page=False), **changes))
            self.assertEqual(self.window._document_url, '')

    def test_close_message_still_works_when_api_authorization_is_unavailable(self):
        self.window.open()
        self.window._document_url = ''
        self.window._event('message', dict(page_id=1, source=ENTRY, is_frame=False,
                            value={'__idv_window_control__': 'close'}))
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())
        self.window.host.close.assert_not_called()

    def test_untrusted_messages_cannot_control_window(self):
        self.window.open()
        for changes in ({'page_id': 2}, {'is_frame': True},
                        {'source': 'https://evil.invalid/index.html'},
                        {'value': {'__idv_window_control__': 'restart'}},
                        {'value': {'__idv_window_control__': []}}):
            self.window._event('message', dict(dict(page_id=1, source=ENTRY, is_frame=False,
                value={'__idv_window_control__': 'close'}), **changes))
            self.app.processEvents()
            self.assertTrue(self.window.isVisible())

    def test_retry_waits_for_profile_release_and_uses_native_button(self):
        self.window.manager.open_for_game = Mock()
        self.window._event('error', dict(operation='renderer_exited', hresult=-2147467259))
        self.assertFalse(self.window._retry_button.isEnabled())
        self.assertIn('renderer_exited', self.window._failure_text.text())
        self.window.host.close.assert_called_once()
        self.window._event('closed', {'safe_to_release': True})
        self.assertTrue(self.window._retry_button.isEnabled())
        self.window._retry_button.click()
        self.window.manager.open_for_game.assert_called_once_with()

    def test_retry_cannot_reuse_unreleased_profile(self):
        self.window._event('error', dict(operation='browser_exited', hresult=-2147467259))
        self.window._event('closed', {'safe_to_release': False})
        self.assertFalse(self.window._retry_button.isEnabled())


if __name__ == '__main__':
    unittest.main()
