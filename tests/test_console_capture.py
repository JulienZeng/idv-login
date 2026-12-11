"""Exercise logging without standard streams, without starting the application."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE_ROOT = Path(os.environ.get(
    "IDV_TEST_SOURCE_ROOT", Path(__file__).resolve().parents[1] / "src"
)).resolve()

PROBE = r'''
import io, pathlib, sys, traceback
sys.path.insert(0, sys.argv[1])
result = pathlib.Path("result.txt")
try:
    if sys.argv[2] == "native":
        import ctypes
        assert not ctypes.windll.kernel32.GetConsoleWindow()
        assert sys.stdin is None and sys.stdout is None and sys.stderr is None
    else:
        sys.stdin = sys.stdout = sys.stderr = None
    from console_capture import install_console_capture, read_console_output
    install_console_capture()
    stream = sys.stdout
    install_console_capture()
    assert stream is sys.stdout
    assert not stream.isatty()
    assert stream.encoding == "utf-8"
    try:
        stream.fileno()
    except io.UnsupportedOperation:
        pass
    else:
        raise AssertionError("windowless stream unexpectedly has a file descriptor")
    print("中文输出")
    print("stderr diagnostic", file=sys.stderr)
    from logutil import setup_logger, user_notice
    setup_logger().info("windowless log record")
    user_notice("user instruction only")
    output = read_console_output()["output"]
    for expected in ("中文输出", "stderr diagnostic", "windowless log record", "user instruction only"):
        assert expected in output, expected
    assert "\x1b" not in output
    assert read_console_output(read_console_output()["cursor"])["output"] == ""
    log = pathlib.Path("log.txt").read_text(encoding="utf-8")
    assert "windowless log record" in log
    assert "user instruction only" not in log
    result.write_text("ok", encoding="utf-8")
except BaseException:
    result.write_text(traceback.format_exc(), encoding="utf-8")
    raise SystemExit(1)
'''


class WindowlessLoggingTests(unittest.TestCase):
    def _run_probe(self, executable, mode):
        with tempfile.TemporaryDirectory() as directory:
            # Do not pipe stdio: the native probe must see pythonw's real None streams.
            with subprocess.Popen(
                [str(executable), "-B", "-c", PROBE, str(SOURCE_ROOT), mode],
                cwd=directory,
            ) as process:
                try:
                    code = process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise
            result = Path(directory) / "result.txt"
            detail = result.read_text(encoding="utf-8") if result.exists() else "probe did not start"
            self.assertEqual(code, 0, detail)
            self.assertEqual(detail, "ok")

    def test_logging_with_missing_standard_streams(self):
        self._run_probe(sys.executable, "simulated")

    @unittest.skipUnless(sys.platform == "win32", "requires Windows pythonw.exe")
    def test_embedded_pythonw_has_no_console_and_keeps_logs(self):
        executable = Path(sys.executable).with_name("pythonw.exe")
        self.assertTrue(executable.is_file())
        self._run_probe(executable, "native")

    def test_fatal_notice_does_not_read_missing_stdin(self):
        import importlib.util
        from types import SimpleNamespace
        from unittest import mock
        spec = importlib.util.spec_from_file_location("capture_test", SOURCE_ROOT / "console_capture.py")
        if not Path(spec.origin).exists():
            spec = importlib.util.spec_from_file_location("capture_test", SOURCE_ROOT / "console_capture.pyc")
        capture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(capture)
        message_box = mock.Mock()
        with mock.patch.object(capture, "sys", SimpleNamespace(platform="win32", stdin=None)), \
                mock.patch("ctypes.windll", SimpleNamespace(user32=SimpleNamespace(MessageBoxW=message_box)), create=True), \
                mock.patch("builtins.input") as read_input:
            capture.wait_for_exit("启动失败，请检查日志。")
        read_input.assert_not_called()
        message_box.assert_called_once_with(0, "启动失败，请检查日志。", "IDV Login", 0x10)


if __name__ == "__main__":
    unittest.main()
