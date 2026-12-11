"""Real staged WebView2 lifecycle check with an isolated profile and fixture API.

Does not start the login tool, alter proxy/certificates, or access user accounts.
"""
import logging
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'dist' / 'src'))
from PyQt6.QtWidgets import QApplication
from fever_uimgr import UIManager
from fever_webview2_bridge import ENTRY, json_response
from webview2_host import runtime_status, shutdown_hosts


class FixtureAPI:
    documents = 0
    unavailable = False

    def __init__(self, **kwargs):
        pass

    @staticmethod
    def _force_dialog_foreground(window):
        window.raise_()

    def handle_simple(self, path, method, query, body):
        if path == '/_idv-login/index':
            FixtureAPI.documents += 1
            html = '''<!doctype html><html><head><meta charset="utf-8"></head>
<body>WebView2 lifecycle check<script>
window.documentNumber = %d;
window.probeStatus = 'pending';
window.ping = () => {
  window.probeStatus = 'pending';
  fetch('/_idv-login/test-ping').then(r => {window.probeStatus = r.status;})
    .catch(() => {window.probeStatus = 'failed';});
};
window.ping();
</script></body></html>''' % FixtureAPI.documents
            return 200, {'Content-Type': 'text/html; charset=utf-8'}, html.encode()
        if path == '/_idv-login/test-ping':
            return json_response(503 if FixtureAPI.unavailable else 200, {'ok': True})
        return json_response(404, {'error': 'Unknown test route'})


@contextmanager
def login_fixture_page():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'<!doctype html><html><body>OPPO bridge fixture</body></html>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/'
        finally:
            server.shutdown()
            worker.join(timeout=2)


def main():
    if sys.platform != 'win32':
        raise RuntimeError('This check requires real Windows WebView2')
    logging.basicConfig(level=logging.INFO)
    if not runtime_status()['available']:
        from webview2_setup import ensure_runtime
        ensure_runtime(print)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)

    def wait_until(predicate, label, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError('Timed out: ' + label)

    config = {}
    with tempfile.TemporaryDirectory(prefix='idv-fever-smoke-') as directory, patch.dict(sys.modules, {
        'envmgr': SimpleNamespace(genv=SimpleNamespace(
            get=lambda key, default=None: directory if key == 'FP_WORKDIR' else config.get(key, default),
            set=lambda key, value, *args: config.__setitem__(key, value))),
        'channel_relogin': SimpleNamespace(cancel_web_login=lambda task: None),
        'local_handler': SimpleNamespace(LocalRequestHandler=FixtureAPI),
    }), patch('fever_uimgr._minimize_console_window'):
        manager = UIManager(game_helper=None, ui_logger=logging.getLogger('fever-smoke'))
        manager._tray = object()  # Exercise tray behavior without a desktop tray dependency.
        try:
            manager.open_for_game()
            wait_until(lambda: manager._window and manager._window._ready, 'WebView2 ready')
            window = manager._window
            host = window.host
            events = []
            def record(name, data):
                events.append((name, data))
                window._event(name, data)
            host._on_event = record

            def evaluate(script):
                result = []
                host.evaluate(1, script, lambda value, error: result.append((value, error)))
                wait_until(lambda: bool(result), 'script result')
                value, error = result[0]
                if error:
                    raise error
                return value

            def ping(expected=200):
                evaluate('window.ping(); true')
                wait_until(lambda: evaluate('window.probeStatus') != 'pending', 'API response')
                assert evaluate('window.probeStatus') == expected, events[-10:]

            wait_until(lambda: window._document_url == ENTRY, 'initial document')
            wait_until(lambda: evaluate('window.probeStatus') == 200, 'initial API response')
            initial_number = evaluate('window.documentNumber')
            for _ in range(20):
                evaluate("window.chrome.webview.postMessage({__idv_window_control__:'close'}); true")
                wait_until(lambda: not window.isVisible(), 'close to tray')
                manager.open_for_game()
                wait_until(window.isVisible, 'reopen from tray')
                assert manager._window is window and window.host is host
                assert evaluate('window.documentNumber') == initial_number
                ping()
            print('PASS: 20 tray close/reopen cycles preserve the page and API connection', flush=True)

            for _ in range(10):
                previous = window._navigation_id
                events.clear()
                evaluate('location.reload(); true')
                wait_until(lambda: window._navigation_id != previous and window._document_url == ENTRY,
                           'same-URL reload authorization')
                wait_until(lambda: evaluate('window.probeStatus') == 200, 'reload first API response')
                assert any(name == 'content_loading' for name, _ in events)
                assert not any(name == 'url' for name, _ in events), 'reload unexpectedly emitted SourceChanged'
            print('PASS: 10 same-URL reloads authorize the first API call without SourceChanged', flush=True)

            manager.open_for_game('h55', 'settings')
            target = ENTRY + '?game_id=h55&view=settings'
            wait_until(lambda: window._document_url == target, 'explicit game navigation')
            wait_until(lambda: evaluate('window.probeStatus') == 200, 'game API response')
            number = evaluate('window.documentNumber')
            window.close()
            manager.open_for_game()
            wait_until(window.isVisible, 'reopen selected game')
            assert evaluate('window.documentNumber') == number
            assert window._document_url == target
            print('PASS: explicit game navigation works and survives tray reopening', flush=True)

            # Exercise the real OPPO bridge and login-browser shutdown without
            # contacting OPPO or creating a real channel account.
            import app_state
            from channelHandler.oppoLogin.oppoChannel_windows import OppoLogin
            app_state.app = app
            app_state._ensure_invoker()
            app.setProperty('_main_loop_running', True)
            with login_fixture_page() as login_url:
                for _ in range(3):
                    completed = []
                    login = OppoLogin(start_url=login_url)
                    login.webLogin(on_complete=completed.append)
                    browser = login._active_browser
                    def login_ready():
                        assert not browser._startup_error, browser._startup_error
                        return (browser.session and browser.session._started
                                and browser.session.pages.get('main') and browser.session.pages['main'].ready)
                    wait_until(login_ready, 'OPPO document and injected bridge ready')
                    dispatched = []
                    browser.session._host.evaluate(1, """(() => {
                      if (!window.HeytapNativeApi) return false;
                      window.HeytapNativeApi.invoke('vip.onFinish', JSON.stringify({loginResp:{fixture:true}}), 'fixture');
                      return true;
                    })()""", lambda value, error: dispatched.append((value, error)))
                    wait_until(lambda: bool(dispatched), 'OPPO bridge dispatch')
                    assert dispatched == [(True, None)], dispatched
                    wait_until(lambda: bool(completed), 'OPPO completion and profile release', timeout=40)
                    assert completed == [{'fixture': True}], completed
                    assert browser.session._host_closed
                    manager.open_for_game()
                    wait_until(window.isVisible, 'launcher after OPPO completion')
                    assert window.host is host and window._failure is None
                    ping()
            print('PASS: 3 real OPPO bridge completion/shutdown cycles keep the launcher connected', flush=True)

            # Kill only this temporary test page's renderer, then use the native
            # retry button to verify profile release and a fresh working host.
            host.call_devtools(1, 'Page.crash', {})
            wait_until(lambda: window._failure is not None, 'renderer crash notice')
            wait_until(lambda: window._retry_button.isEnabled(), 'crashed profile release', timeout=40)
            assert 'renderer_exited' in window._failure_text.text()
            window._retry_button.click()
            wait_until(lambda: manager._window is not window and manager._window._ready, 'retry new WebView2')
            window, host = manager._window, manager._window.host
            wait_until(lambda: window._document_url == ENTRY, 'recovered document')
            wait_until(lambda: evaluate('window.probeStatus') == 200, 'recovered API')
            print('PASS: real renderer crash reports its kind and retry restores the launcher', flush=True)

            FixtureAPI.unavailable = True
            ping(503)
            window._document_url = ''  # Reproduce the old invalid authorization state too.
            evaluate("window.chrome.webview.postMessage({__idv_window_control__:'close'}); true")
            wait_until(lambda: not window.isVisible(), 'close with unavailable API')
            print('PASS: close works with unavailable API and cleared document authorization', flush=True)
        finally:
            if manager._window:
                manager._window.hide()
            from browser_runtime import BrowserRuntime
            BrowserRuntime.shutdown()
            shutdown_hosts()
            app.processEvents()


if __name__ == '__main__':
    main()
