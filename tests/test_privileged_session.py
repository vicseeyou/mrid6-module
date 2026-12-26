"""Shared authorization/helper session tests and keyboard effect tests."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import privileged_session as ps


FAKE_SESSION_SERVER = r"""
import json, sys, time
state_file = sys.argv[1]
with open(state_file, "r", encoding="utf-8") as f:
    mode = f.read().strip() or "ok"

if mode == "fail-auth":
    print("授权被拒绝", file=sys.stderr)
    sys.exit(1)

def log(entry):
    with open(state_file, "a", encoding="utf-8") as f:
        f.write(entry + "\n")

if mode == "cancel-auth":
    time.sleep(30)
    sys.exit(0)

print("OK READY", flush=True)
active = False
for raw in sys.stdin:
    parts = raw.split()
    if not parts:
        continue
    cmd = parts[0]
    if cmd == "ping":
        print("OK", flush=True)
    elif cmd == "gpu" and len(parts) == 2:
        log("GPU " + parts[1])
        print("OK " + parts[1], flush=True)
    elif cmd == "led-apply" and len(parts) == 6:
        log("LED " + " ".join(parts[1:]))
        print("OK fixed 3 97 53 131", flush=True)
    elif cmd in ("stream-start", "stream-stop") or cmd == "frame":
        log(" ".join(parts))
        if cmd == "stream-start":
            active = True
        elif cmd == "stream-stop":
            active = False
        if active and cmd == "stream-start":
            time.sleep(0.05)
        print("OK READY" if cmd == "stream-start" else ("OK STOPPED" if cmd == "stream-stop" else "OK"), flush=True)
    elif cmd == "fail":
        print("ERR 模拟失败", flush=True)
    else:
        print("ERR 无效命令", flush=True)
log("EXIT")
"""


class HelperSessionTest(__import__("unittest").TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.script = os.path.join(self.tmp.name, "fake-session.py")
        with open(self.script, "w", encoding="utf-8") as stream:
            stream.write(FAKE_SESSION_SERVER)
        self.state = os.path.join(self.tmp.name, "state.txt")
        with open(self.state, "w", encoding="utf-8") as stream:
            stream.write("ok")

    def make_session(self):
        session = ps.HelperSession("unused-helper")
        session._helper_command = lambda: [sys.executable, self.script, self.state]
        return session

    @staticmethod
    def wait_for(predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.03)
        return False

    def test_one_authorization_serves_multiple_commands(self):
        session = self.make_session()
        self.addCleanup(session.close)
        session.start()
        self.assertTrue(session.wait_ready())
        self.assertEqual(session.state, "ready")
        self.assertEqual(session.request("gpu hybrid"), "hybrid")
        self.assertEqual(session.request("led-apply fixed 3 97 53 131"),
                         "fixed 3 97 53 131")
        time.sleep(0.2)
        with open(self.state, encoding="utf-8") as stream:
            log = stream.read()
        self.assertIn("GPU hybrid", log)
        self.assertIn("LED fixed 3 97 53 131", log)
        session.close()
        self.assertTrue(self.wait_for(lambda: "EXIT" in Path(self.state).read_text()))
        self.assertEqual(session.state, "closed")

    def test_one_session_can_restart_effect_after_stop(self):
        session = self.make_session()
        self.addCleanup(session.close)
        session.start()
        self.assertTrue(session.wait_ready())
        self.assertEqual(session.request("stream-start 3"), "READY")
        self.assertEqual(session.request("frame 1 2 3"), "")
        self.assertEqual(session.request("stream-stop"), "STOPPED")
        self.assertEqual(session.request("stream-start 2"), "READY")
        self.assertEqual(session.request("stream-stop"), "STOPPED")
        self.assertEqual(session.state, "ready")

    def test_failed_authorization_can_be_retried(self):
        with open(self.state, "w", encoding="utf-8") as stream:
            stream.write("fail-auth")
        session = self.make_session()
        self.addCleanup(session.close)
        session.start()
        with self.assertRaisesRegex(RuntimeError, "授权被拒绝"):
            session.wait_ready()
        self.assertEqual(session.state, "failed")
        # Simulate the user retrying with a healthy helper.
        with open(self.state, "w", encoding="utf-8") as stream:
            stream.write("ok")
        self.assertTrue(session.wait_ready())
        self.assertEqual(session.request("ping"), "")

    def test_request_failure_does_not_drop_session(self):
        session = self.make_session()
        self.addCleanup(session.close)
        session.start()
        self.assertTrue(session.wait_ready())
        with self.assertRaisesRegex(RuntimeError, "模拟失败"):
            session.request("fail")
        self.assertEqual(session.state, "ready")
        self.assertEqual(session.request("ping"), "")

    def test_unexpected_helper_exit_marks_session_failed(self):
        session = self.make_session()
        self.addCleanup(session.close)
        session.start()
        self.assertTrue(session.wait_ready())
        # Kill the helper process directly, then the next request reports it.
        proc = session._proc
        proc.kill()
        proc.wait(timeout=3)
        with self.assertRaises(RuntimeError):
            session.request("ping")
        self.assertEqual(session.state, "failed")

    def test_cancel_while_prompt_open_returns_without_finishing_until_cancelled(self):
        with open(self.state, "w", encoding="utf-8") as stream:
            stream.write("cancel-auth")
        session = self.make_session()
        self.addCleanup(session.close)
        session.start()
        cancel = threading.Event()
        result = []
        thread = threading.Thread(
            target=lambda: result.append(session.wait_ready(cancel_event=cancel))
        )
        thread.start()
        self.assertTrue(self.wait_for(lambda: session.last_proc is not None))
        cancel.set()
        thread.join(timeout=3)
        self.assertEqual(result, [False])
        self.assertEqual(session.state, "authorizing")
        # The prompt process is still alive; closing the session ends it.
        proc = session.last_proc
        self.assertIsNotNone(proc)
        self.assertIsNone(proc.poll())
        session.close()
        self.assertIsNotNone(proc.poll())


if __name__ == "__main__":
    import unittest
    unittest.main()
