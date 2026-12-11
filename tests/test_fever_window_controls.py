"""Exercise window controls through the existing trusted WebView2 bridge."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

try:
    import fever_uimgr
except ImportError:
    fever_uimgr = None

from fever_webview2_bridge import ORIGIN, RequestRejected, authorize

PATH = '/_idv-login/webview2/window-controls'


def request(**changes):
    result = {'url': ORIGIN + PATH, 'page_id': 1, 'method': 'POST',
              'resource_context': 8, 'is_document_entry': False,
              'header_items': [('Origin', ORIGIN), ('X-IDV-UI', 'fever-webview2'),
                               ('Content-Type', 'application/json')],
              'body': b'{"action":"close"}'}
    result.update(changes)
    return result


class ControlAuthorizationTests(unittest.TestCase):
    def test_only_trusted_top_level_context_is_allowed(self):
        self.assertEqual(authorize(request(), ORIGIN + '/index.html')[1], PATH)
        for changes, document in (
            ({'page_id': 2}, ORIGIN + '/index.html'),
            ({'url': 'https://attacker.invalid' + PATH}, ORIGIN + '/index.html'),
            ({}, 'https://attacker.invalid/index.html'),
            ({'header_items': [('Origin', 'https://attacker.invalid'),
                               ('X-IDV-UI', 'fever-webview2')]}, ORIGIN + '/index.html'),
            ({'header_items': [('Origin', ORIGIN)]}, ORIGIN + '/index.html'),
        ):
            with self.subTest(changes=changes, document=document), self.assertRaises(RequestRejected):
                authorize(request(**changes), document)


@unittest.skipIf(fever_uimgr is None, 'PyQt6 is unavailable')
class ControlActionTests(unittest.TestCase):
    def test_only_three_actions_and_response_precedes_action(self):
        class Window:
            def __init__(self): self.events = []
            def _finish_request(self, rid, result): self.events.append(('response', rid, result))
            def showMinimized(self): self.events.append('minimize')
            def toggle_maximized(self): self.events.append('maximize')
            def close(self): self.events.append('close')

        for action in ('minimize', 'maximize', 'close'):
            window, pending = Window(), []
            with self.subTest(action=action), patch.object(fever_uimgr.QTimer, 'singleShot',
                    side_effect=lambda delay, callback: pending.append(callback)):
                fever_uimgr.FeverWindow._native_action(window, 17, PATH, {'action': action}, 'POST')
                self.assertEqual(len(pending), 1)
                self.assertEqual(window.events[0][0:2], ('response', 17))
                self.assertEqual(json.loads(window.events[0][2][2]), {'success': True})
                self.assertEqual(len(window.events), 1)
                pending[0]()
                self.assertEqual(window.events[-1], action)

        for value in ('restart', '', None, [], {}):
            with self.subTest(value=value), self.assertRaises(RequestRejected) as error:
                fever_uimgr.FeverWindow._native_action(Window(), 17, PATH, {'action': value}, 'POST')
            self.assertEqual(error.exception.status, 400)
        with self.assertRaises(RequestRejected) as error:
            fever_uimgr.FeverWindow._native_action(Window(), 17, PATH, {}, 'GET')
        self.assertEqual(error.exception.status, 405)

    def test_windowless_close_keeps_tray_service_or_quits_without_tray(self):
        for stdin, tray, should_quit in ((None, None, True), (None, object(), False),
                                         (object(), None, False)):
            window = SimpleNamespace(_dialogs=[], host=None, _ready=False,
                                     manager=SimpleNamespace(_tray=tray), hide=Mock())
            event, app = Mock(), Mock()
            with self.subTest(console=stdin is not None, tray=tray is not None), \
                    patch.object(fever_uimgr, 'sys', SimpleNamespace(platform='win32', stdin=stdin)), \
                    patch.object(fever_uimgr.QApplication, 'instance', return_value=app), \
                    patch.dict(sys.modules, {'channel_relogin': SimpleNamespace(cancel_web_login=Mock())}):
                fever_uimgr.FeverWindow.closeEvent(window, event)
            if should_quit:
                app.quit.assert_called_once()
                event.accept.assert_called_once()
                window.hide.assert_not_called()
            else:
                app.quit.assert_not_called()
                window.hide.assert_called_once()
                event.ignore.assert_called_once()

    def test_tray_actions_reopen_ui_and_request_clean_qt_exit(self):
        from PyQt6 import QtWidgets
        import native_uimgr
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        manager = SimpleNamespace(_tray=None, _tray_menu=None, open_for_game=Mock(),
                                  show_console_output=Mock(), show_hotfix_updates=Mock())
        tray_type = Mock()
        tray_type.isSystemTrayAvailable.return_value = True
        with patch.object(native_uimgr, 'sys', SimpleNamespace(platform='win32', stdin=None)), \
                patch.object(QtWidgets, 'QSystemTrayIcon', tray_type), \
                patch.object(QtWidgets.QApplication, 'quit') as quit_app:
            native_uimgr.UIManager._setup_tray(manager)
            actions = manager._tray_menu.actions()
            actions[0].trigger()
            manager.open_for_game.assert_called_once_with()
            actions[1].trigger()
            manager.show_console_output.assert_called_once_with()
            actions[2].trigger()
            manager.show_hotfix_updates.assert_called_once_with()
            actions[-1].trigger()
            quit_app.assert_called_once_with()
            activated = manager._tray.activated.connect.call_args.args[0]
            activated(tray_type.ActivationReason.DoubleClick)
            self.assertEqual(manager.open_for_game.call_count, 2)
            manager._tray.show.assert_called_once()
        manager._tray_menu.deleteLater()
        app.processEvents()

    def test_native_console_shows_bounded_output_without_a_web_page(self):
        from PyQt6 import QtWidgets
        from native_uimgr import _ConsoleWindow
        import console_capture
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        buffer = console_capture._ConsoleBuffer(max_chars=32)
        with patch.object(console_capture, '_buffer', buffer):
            window = _ConsoleWindow()
            buffer.append('\x1b[31m启动提示\x1b[0m\n')
            window.show()
            self.assertEqual(window.output.toPlainText(), '启动提示\n')
            self.assertTrue(window._timer.isActive())
            buffer.append('x' * 40)
            window._refresh()
            self.assertEqual(window.output.toPlainText(), 'x' * 32)
            window.close()
            self.assertFalse(window._timer.isActive())
            window.deleteLater()
            app.processEvents()

    @unittest.skipUnless(shutil.which('node'), 'Node.js is unavailable')
    def test_javascript_rejects_untrusted_context_and_dispatches_buttons(self):
        # Run the actual injected script with a tiny DOM and transport, not a
        # copy of the handler. This catches syntax, origin and dispatch errors.
        harness = r'''
const vm = require('vm');
const source = require('fs').readFileSync(0, 'utf8');
function run(origin, path, inFrame) {
  const requests = [], callbacks = {}, buttons = ['minimize','maximize','close'].map(action => ({
    dataset: {action}, addEventListener(name, handler) { this[name] = handler; }
  }));
  const document = {body:{children:[], appendChild(x) {this.children.push(x);}},
    addEventListener(n, f) {callbacks[n] = f;}, createElement() {
      return {style:{}, attachShadow() {return {set innerHTML(v) {}, querySelectorAll() {return buttons;}};}};
    }};
  const win = {}; win.top = inFrame ? {} : win;
  const context = {window:win, document, location:{origin, pathname:path},
    fetch:(url, init) => {requests.push({url, init}); return Promise.resolve({});},
    JSON};
  vm.runInNewContext(source, context);
  if (callbacks.DOMContentLoaded) callbacks.DOMContentLoaded();
  return {document, requests, buttons};
}
for (const x of [run('https://evil.invalid','/index.html',false),
  run('https://idv-ui.invalid','/other',false), run('https://idv-ui.invalid','/index.html',true)]) {
  if (x.document.body.children.length || x.requests.length) throw Error('untrusted frame installed controls');
}
const x = run('https://idv-ui.invalid','/index.html',false);
if (x.document.body.children.length !== 1) throw Error('controls not installed');
for (const button of x.buttons) { let stopped=false; button.click({stopPropagation(){stopped=true;}}); if (!stopped) throw Error('click bubbled'); }
if (x.requests.length !== 3) throw Error('wrong request count');
for (let i=0;i<3;i++) {
 const req=x.requests[i];
 if (req.url !== '/_idv-login/webview2/window-controls' || req.init.method !== 'POST'
     || JSON.parse(req.init.body).action !== x.buttons[i].dataset.action) throw Error('incorrect action');
}
'''
        subprocess.run([shutil.which('node'), '-e', harness], input=fever_uimgr.WINDOW_CONTROLS_SCRIPT,
                       text=True, check=True, capture_output=True)


if __name__ == '__main__':
    unittest.main()
