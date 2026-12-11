"""Classify process failures without turning transient failures into fatal ones."""
import ctypes
import logging
from pathlib import Path
import sys
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from webview2_host import WebView2Host
from test_webview2_custom_schemes import source_class


class ProcessFailureTests(unittest.TestCase):
    def test_only_browser_or_main_renderer_failure_is_fatal(self):
        for kind in range(10):
            host = SimpleNamespace(_closed=False, _closing=False, _notify=Mock())
            data = dict(kind=kind, page_id=1, reason=3, exit_code=-1, runtime_version='136.0.0.0')
            with self.subTest(kind=kind), self.assertLogs('webview2_host', logging.WARNING) as logs:
                WebView2Host._deliver(host, 'process_failed', data)
            self.assertIn('exit_code=-1', logs.output[0])
            event, delivered = host._notify.call_args.args
            self.assertEqual(event, 'error' if kind in (0, 1) else 'process_failed')
            self.assertEqual(delivered['kind'], kind)

    def test_failure_during_intentional_shutdown_does_not_reenter_ui(self):
        host = SimpleNamespace(_closed=False, _closing=True, _notify=Mock())
        WebView2Host._deliver(host, 'process_failed', {'kind': 0, 'page_id': 1})
        host._notify.assert_not_called()

    def test_native_callback_reports_details_without_closing_page(self):
        cls = source_class('webview2_com.py', 'ComHost', {'process_failed'},
                           I=SimpleNamespace(ICoreWebView2ProcessFailedEventArgs2=object()), COMError=OSError)
        host = cls()
        host.closing, host.runtime, host.emit = False, '136.0.0.0', Mock()
        args = Mock()
        args.get_ProcessFailedKind.return_value = 6
        args.QueryInterface.return_value.get_Reason.return_value = 3
        args.QueryInterface.return_value.get_ExitCode.return_value = -1
        host.process_failed(SimpleNamespace(closed=False, id=1), args)
        host.emit.assert_called_once_with('process_failed', page_id=1, kind=6, reason=3,
                                         exit_code=-1, runtime_version='136.0.0.0')

    def test_callback_diagnostics_do_not_include_exception_secrets(self):
        cls = source_class('webview2_com.py', 'ComHost', {'error'},
                           C=ctypes, E_FAIL=-2147467259, Path=Path, traceback=traceback)
        host = cls()
        host.emit = Mock()
        try:
            raise ValueError('secret-token-should-not-be-logged')
        except ValueError as error:
            host.error('com_callback', error)
        data = host.emit.call_args.kwargs
        self.assertEqual(data['exception'], 'ValueError')
        self.assertTrue(data['stack'])
        self.assertNotIn('secret-token', str(data))


if __name__ == '__main__':
    unittest.main()
