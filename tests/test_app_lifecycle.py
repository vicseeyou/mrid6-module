"""Application lifecycle checks without a window, polkit prompt or hardware."""

import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gpu_mode_app_test", ROOT / "gpu-mode-switch.py")
app_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app_module)


class AppLifecycleTest(unittest.TestCase):
    def make_app(self, *, state="authorizing", gpu_busy=False, panel_busy=True):
        panel = SimpleNamespace(busy=panel_busy, effect_session=None)
        panel.wait_for_idle_and_then = Mock()
        window = SimpleNamespace(
            keyboard_light=panel, _gpu_busy=gpu_busy, close_page=Mock(),
            tray_warning=Mock(),
        )
        return SimpleNamespace(
            quitting=False, _tray_timer=None, helper_session=Mock(state=state),
            window=window, _stop_tray=Mock(), _finish_quit=Mock(),
        )

    def test_quit_cancels_authorization_during_fixed_color_apply(self):
        app = self.make_app()
        app_module.GpuModeApp._request_quit(app)
        app.helper_session.close.assert_called_once()
        app.window.keyboard_light.wait_for_idle_and_then.assert_called_once_with(app._finish_quit)
        self.assertTrue(app.quitting)

    def test_quit_cancels_authorization_during_gpu_apply(self):
        app = self.make_app(gpu_busy=True)
        app_module.GpuModeApp._request_quit(app)
        app.helper_session.close.assert_called_once()
        self.assertTrue(app.window._quit_requested)
        app._finish_quit.assert_not_called()

    def test_quit_keeps_ready_helper_until_effect_restores(self):
        app = self.make_app(state="ready")
        app_module.GpuModeApp._request_quit(app)
        app.helper_session.close.assert_not_called()
        app.window.keyboard_light.wait_for_idle_and_then.assert_called_once()

    def test_window_cannot_hide_without_a_working_tray(self):
        window = SimpleNamespace(
            app=SimpleNamespace(quitting=False, tray_available=Mock(return_value=False), _start_tray=Mock()),
            set_visible=Mock(), tray_warning=Mock(), reset_warning=Mock(),
        )
        self.assertTrue(app_module.GpuModeWindow._close(window, None))
        window.set_visible.assert_not_called()
        window.app._start_tray.assert_called_once()
        window.tray_warning.set_visible.assert_called_once_with(True)

    def test_window_hides_with_a_working_tray(self):
        window = SimpleNamespace(
            app=SimpleNamespace(quitting=False, tray_available=Mock(return_value=True)),
            set_visible=Mock(),
        )
        self.assertTrue(app_module.GpuModeWindow._close(window, None))
        window.set_visible.assert_called_once_with(False)

    def test_window_does_not_hide_during_repair(self):
        window = SimpleNamespace(
            app=SimpleNamespace(quitting=False, tray_available=Mock(return_value=True)),
            set_visible=Mock(), tray_warning=Mock(),
            maintenance=SimpleNamespace(is_busy=lambda: True),
        )
        self.assertTrue(app_module.GpuModeWindow._close(window, None))
        window.set_visible.assert_not_called()
        window.tray_warning.set_visible.assert_called_once_with(True)
        self.assertIn("安装或修复", window.tray_warning.set_text.call_args.args[0])

    def test_quit_waits_for_an_active_repair(self):
        app = SimpleNamespace(
            _quitting_done=False, _finish_timer=None, _finish_quit=Mock(),
            _check_repair_quit=Mock(), window=SimpleNamespace(maintenance=SimpleNamespace(is_busy=lambda: True)),
        )
        with patch.object(app_module.GLib, "timeout_add", return_value=123) as timeout_add:
            app_module.GpuModeApp._finish_quit_when_repaired(app)
            timeout_add.assert_called_once_with(500, app._check_repair_quit)
        app._finish_quit.assert_not_called()
        self.assertEqual(app._finish_timer, 123)
        app.window.maintenance = SimpleNamespace(is_busy=lambda: False)
        app_module.GpuModeApp._finish_quit_when_repaired(app)
        app._finish_quit.assert_called_once()

    def test_quit_does_not_start_multiple_repair_timers(self):
        app = SimpleNamespace(
            _quitting_done=False, _finish_timer=None, _finish_quit=Mock(),
            _check_repair_quit=Mock(), window=SimpleNamespace(maintenance=SimpleNamespace(is_busy=lambda: True)),
        )
        with patch.object(app_module.GLib, "timeout_add", return_value=123):
            app_module.GpuModeApp._finish_quit_when_repaired(app)
        with patch.object(app_module.GLib, "timeout_add") as timeout_add:
            app_module.GpuModeApp._finish_quit_when_repaired(app)
            timeout_add.assert_not_called()
        self.assertEqual(app._finish_timer, 123)

    def test_repair_timer_callback_clears_source_before_rechecking(self):
        app = SimpleNamespace(_finish_timer=123, _finish_quit_when_repaired=Mock())
        self.assertFalse(app_module.GpuModeApp._check_repair_quit(app))
        self.assertIsNone(app._finish_timer)
        app._finish_quit_when_repaired.assert_called_once()

    def test_tray_crash_restores_access_to_the_window(self):
        app = SimpleNamespace(
            quitting=False, tray_process=Mock(), _stop_tray=Mock(), _tray_unavailable=Mock(),
        )
        app.tray_process.poll.return_value = 1
        self.assertTrue(app_module.GpuModeApp._check_tray(app))
        app._stop_tray.assert_called_once()
        app._tray_unavailable.assert_called_once()

    def test_plasma_tray_disappearance_restores_window(self):
        app = SimpleNamespace(_watcher_present=True, window=Mock(), _tray_unavailable=Mock())
        app_module.GpuModeApp._watcher_vanished(app)
        self.assertFalse(app._watcher_present)
        app._tray_unavailable.assert_called_once()

    def test_readiness_requires_a_handshake(self):
        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        with os.fdopen(read_fd, "rb", buffering=0) as output:
            proc = SimpleNamespace(stdout=output, poll=lambda: None)
            app = SimpleNamespace(
                quitting=False, tray_process=proc, _tray_ready=False,
                _tray_output=b"", _tray_started=app_module.time.monotonic(),
                _watcher_present=True, window=Mock(), _stop_tray=Mock(), _tray_unavailable=Mock(),
            )
            try:
                app_module.GpuModeApp._check_tray(app)
                self.assertFalse(app._tray_ready)
                os.write(write_fd, b"READY\n")
                app_module.GpuModeApp._check_tray(app)
                self.assertTrue(app_module.GpuModeApp.tray_available(app))
            finally:
                os.close(write_fd)


if __name__ == "__main__":
    unittest.main()
