"""Protocol tests for the long-lived helper session command."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

spec = importlib.util.spec_from_file_location("gpu_mode_helper_session_test", ROOT / "gpu-mode-helper.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


class SessionProtocolTest(unittest.TestCase):
    @staticmethod
    def fake_set_gpu(mode):
        if mode not in {"hybrid", "discrete"}:
            raise ValueError
        return mode

    def run_session(self, commands: bytes):
        state = {"kb_mode": "fixed", "kb_color": "97 53 131", "brightness": "3"}
        calls = []

        def read_value(path):
            return state[path]

        def set_value(finder, value, **_kwargs):
            state[finder()] = value
            calls.append(("set", finder(), value))
            return value

        def set_mode(value):
            state["kb_mode"] = value
            calls.append(("mode", value))
            return value

        def set_brightness(value):
            state["brightness"] = value
            calls.append(("brightness", value))
            return value

        def set_color(parts):
            state["kb_color"] = " ".join(parts)
            calls.append(("color", state["kb_color"]))
            return state["kb_color"]

        read_fd, write_fd = os.pipe()
        os.write(write_fd, commands)
        os.close(write_fd)
        old_stdin = sys.stdin
        sys.stdin = os.fdopen(read_fd, "rb", buffering=0)
        output = io.StringIO()
        error = io.StringIO()
        try:
            with patch.object(helper, "find_control", side_effect=lambda n: n), \
                 patch.object(helper, "find_brightness", return_value="brightness"), \
                 patch.object(helper, "read_value", side_effect=read_value), \
                 patch.object(helper, "set_value", side_effect=set_value), \
                 patch.object(helper, "set_led_mode", side_effect=set_mode), \
                 patch.object(helper, "set_led_brightness", side_effect=set_brightness), \
                 patch.object(helper, "set_led_color", side_effect=set_color), \
                 patch.object(helper, "notify_upower"), \
                 patch.object(helper, "set_gpu", side_effect=self.fake_set_gpu), \
                 patch.object(helper, "acquire_lock", return_value=99), \
                 patch.object(helper, "release_lock"), \
                 patch.object(helper.time, "sleep"), \
                 patch.object(helper.signal, "signal", return_value=None), \
                 contextlib.redirect_stdout(output), \
                 contextlib.redirect_stderr(error):
                rc = helper.session_main()
        finally:
            sys.stdin.close()
            sys.stdin = old_stdin
        return rc, output.getvalue().splitlines(), state, calls, error.getvalue()

    def test_one_session_handles_gpu_led_and_restarted_effects(self):
        rc, lines, state, calls, error = self.run_session(
            b"ping\n"
            b"gpu hybrid\n"
            b"led-apply fixed 2 1 2 3\n"
            b"stream-start 3\n"
            b"frame 10 20 30\n"
            b"stream-stop\n"
            b"stream-start 2\n"
            b"stream-stop\n"
            b"ping\n"
        )
        self.assertEqual(rc, 0, error)
        self.assertEqual(lines[0], "OK READY")
        self.assertEqual(lines[1], "OK")
        self.assertEqual(lines[2], "OK hybrid")
        self.assertEqual(lines[3], "OK fixed 2 1 2 3")
        self.assertIn("OK READY", lines[4:6])
        self.assertIn("OK STOPPED", lines)
        self.assertEqual(lines[-1], "OK")
        self.assertEqual(state, {"kb_mode": "fixed", "kb_color": "1 2 3", "brightness": "2"})
        self.assertIn(("mode", "fixed"), calls)

    def test_commands_rejected_while_new_effect_is_active(self):
        rc, lines, _state, _calls, _error = self.run_session(
            b"stream-start 3\n"
            b"gpu hybrid\n"
            b"led-apply fixed 1 1 2 3\n"
            b"frame 1 2 3\n"
            b"stream-stop\n"
        )
        self.assertEqual(rc, 0)
        self.assertEqual(lines[0], "OK READY")
        self.assertTrue(any(line.startswith("OK READY") for line in lines[1:]))
        self.assertTrue(lines[2].startswith("ERR "))
        self.assertTrue(lines[3].startswith("ERR "))
        self.assertEqual(lines[-1], "OK STOPPED")

    def test_invalid_commands_do_not_kill_session(self):
        rc, lines, _state, _calls, _error = self.run_session(
            b"gpu bad\n"
            b"frame 1 2 3\n"
            b"nonsense\n"
            b"ping\n"
        )
        self.assertEqual(rc, 0)
        self.assertEqual(lines[0], "OK READY")
        self.assertTrue(lines[1].startswith("ERR "))
        self.assertTrue(lines[2].startswith("ERR "))
        self.assertTrue(lines[3].startswith("ERR "))
        self.assertEqual(lines[-1], "OK")


if __name__ == "__main__":
    unittest.main()
