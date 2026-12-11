"""The legacy-page fallback uses the same manual-update API as the new WebUI."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from PyQt6.QtWidgets import QApplication
from native_uimgr import _HotfixWindow


def response(data, code=200):
    return code, {}, json.dumps(data).encode()


class HotfixWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.snapshot = {'available': True, 'version': 'v6.3.4-stable', 'install_and_restart': True,
                         'items': [{'id': 'fixture-id', 'module': 'fixture', 'note': '更新说明',
                                    'applyable': True, 'status': 'pending'}]}
        self.request = Mock(return_value=response(self.snapshot))
        self.window = _HotfixWindow(self.request)
        self.window.show()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)

    def start_install(self):
        self.request.return_value = response({'success': True, 'task_id': 'task-1'}, 202)
        self.window.install_button.click()

    def test_read_and_close_do_not_install_or_skip(self):
        self.assertIn('更新说明', self.window.details.toPlainText())
        self.window.close()
        self.request.assert_called_once_with('/_idv-login/hotfix-status')

    def test_explicit_install_submits_once_and_resumes_same_task_after_reopen(self):
        self.start_install()
        self.request.assert_called_with('/_idv-login/hotfix-apply', method='POST',
                                        json_body={'ids': ['fixture-id']})
        self.assertFalse(self.window.install_button.isEnabled())
        self.window._install()
        self.assertEqual(self.request.call_count, 2)
        self.window.close()
        self.assertFalse(self.window._timer.isActive())
        self.request.return_value = response({'status': 'pending'})
        self.window.show()
        self.request.assert_called_with('/_idv-login/native/task-status', args={'task_id': 'task-1'})

    def test_status_failure_retains_task_and_never_resubmits(self):
        self.start_install()
        self.request.side_effect = RuntimeError('offline')
        self.window._poll()
        self.assertEqual(self.window._task_id, 'task-1')
        self.assertFalse(self.window._timer.isActive())
        self.request.side_effect = None
        self.request.return_value = response({'status': 'done', 'success': True, 'restarting': True})
        self.window.reload_button.click()
        self.assertIn('正在重启', self.window.status.text())
        self.assertFalse(self.window.install_button.isEnabled())

    def test_failed_task_can_be_retried_after_rereading(self):
        self.start_install()
        self.request.return_value = response({'status': 'done', 'success': False, 'error': '校验失败'})
        self.window._poll()
        self.assertEqual(self.window._task_id, '')
        self.assertIn('校验失败', self.window.status.text())
        self.request.return_value = response(self.snapshot)
        self.window.reload_button.click()
        self.assertTrue(self.window.install_button.isEnabled())

    def test_unavailable_catalog_disables_install(self):
        self.snapshot.update(available=False, available_reason='目录尚不可用')
        self.request.return_value = response(self.snapshot)
        self.window.reload_button.click()
        self.assertFalse(self.window.install_button.isEnabled())
        self.assertIn('目录尚不可用', self.window.status.text())

    def test_rejected_install_requires_reread(self):
        self.request.return_value = response({'error': '正在安装热更新'}, 409)
        self.window.install_button.click()
        self.assertFalse(self.window.install_button.isEnabled())
        self.assertEqual(self.window._task_id, '')
        self.assertIn('重新读取', self.window.status.text())


if __name__ == '__main__':
    unittest.main()
