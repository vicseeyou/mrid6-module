"""No-hardware tests for keyboard effects, helper streams and helper sessions."""
from __future__ import annotations

import array
import contextlib
import fcntl
import importlib.util
import io
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


effects = load("keyboard_effects", ROOT / "keyboard_effects.py")
helper = load("gpu_mode_helper_test", ROOT / "gpu-mode-helper.py")


class EffectsTest(unittest.TestCase):
    def test_cycle_color_is_valid_and_changes_over_period(self):
        red = effects.cycle_color(0, 12)
        green = effects.cycle_color(4, 12)
        blue = effects.cycle_color(8, 12)
        self.assertEqual(red, (255, 0, 0))
        self.assertGreater(green[1], green[0])
        self.assertGreater(blue[2], blue[1])
        self.assertEqual(red, effects.cycle_color(12, 12))

    def test_audio_envelope_bounded_and_silence_has_visible_floor(self):
        envelope = effects.AudioEnvelope()
        silence = envelope.color([0] * effects.SAMPLES, 3)
        self.assertTrue(all(0 <= c <= 255 for c in silence))
        self.assertGreaterEqual(max(silence), 60)
        tone = [round(12000 * math.sin(2 * math.pi * 100 * i / effects.RATE))
                for i in range(effects.SAMPLES)]
        color = envelope.color(tone, 3)
        self.assertTrue(all(0 <= c <= 255 for c in color))
        self.assertGreater(max(color), max(silence))
        # Even after quiet audio the floor keeps the whole keyboard visibly lit.
        for _ in range(5):
            color = envelope.color([0] * effects.SAMPLES, 3)
            self.assertGreaterEqual(max(color), 60)

    def test_audio_envelope_stays_bounded_for_loud_and_odd_input(self):
        envelope = effects.AudioEnvelope()
        for amplitude in (32767, 20000, 4000, 0):
            for frequency in (60, 80, 160, 400, 1000, 2500, 7000):
                tone = [round(amplitude * math.sin(2 * math.pi * frequency * i / effects.RATE))
                        for i in range(effects.SAMPLES)]
                color = envelope.color(tone, 10)
                self.assertEqual(len(color), 3)
                self.assertTrue(all(1 <= c <= 255 for c in color))
        self.assertGreaterEqual(envelope.level, 0.0)
        self.assertLessEqual(envelope.level, 1.0)

    def test_audio_source_is_default_sink_monitor_not_microphone(self):
        class Result:
            def __init__(self, stdout):
                self.stdout = stdout

        with patch.object(effects.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(effects.subprocess, "run", side_effect=[
                 Result("speaker_sink\n"),
                 Result("63 speaker_sink.monitor PipeWire s16le\n64 mic_source PipeWire s16le\n"),
             ]):
            self.assertEqual(effects.monitor_source(), "speaker_sink.monitor")

    def test_audio_source_missing_monitor_fails_closed(self):
        class Result:
            stdout = "64 mic_source PipeWire s16le\n"

        with patch.object(effects.shutil, "which", return_value="/usr/bin/tool"), \
             patch.object(effects.subprocess, "run", side_effect=[
                 type("Sink", (), {"stdout": "speaker_sink\n"})(), Result()
             ]):
            with self.assertRaisesRegex(RuntimeError, "不会改为读取麦克风"):
                effects.monitor_source()


def _state_key(path):
    return "brightness" if path == "brightness" else path


class HelperStreamTest(unittest.TestCase):
    def _lock_patches(self):
        return [
            patch.object(helper, "acquire_lock", return_value=99),
            patch.object(helper, "release_lock"),
        ]

    def _run_stream(self, frames, *, fail_mode=None):
        state = {"kb_mode": "fixed", "kb_color": "97 53 131", "brightness": "2"}
        writes = []

        def set_color(parts):
            state["kb_color"] = " ".join(parts)
            writes.append(state["kb_color"])
            return state["kb_color"]

        def set_value(finder, value, **_kwargs):
            path = finder()
            state[_state_key(path)] = value
            return value

        def set_mode(value):
            state["kb_mode"] = value
            if fail_mode:
                raise RuntimeError("灯效已停止")
            return value

        read_fd, write_fd = os.pipe()
        os.write(write_fd, frames)
        os.close(write_fd)
        old_stdin = sys.stdin
        sys.stdin = os.fdopen(read_fd, "rb", buffering=0)
        output = io.StringIO()
        patches = [
            patch.object(helper, "find_control", side_effect=lambda name: name),
            patch.object(helper, "find_brightness", return_value="brightness"),
            patch.object(helper, "read_value", side_effect=lambda p: state[_state_key(p)]),
            patch.object(helper, "set_value", side_effect=set_value),
            patch.object(helper, "set_led_mode", side_effect=set_mode),
            patch.object(helper, "set_led_brightness",
                         side_effect=lambda v: state.__setitem__("brightness", v) or v),
            patch.object(helper, "set_led_color", side_effect=set_color),
            patch.object(helper, "notify_upower"),
            patch.object(helper.signal, "signal", return_value=None),
            *self._lock_patches(),
        ]
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            sleep = stack.enter_context(patch.object(helper.time, "sleep"))
            output_ctx = stack.enter_context(contextlib.redirect_stdout(output))
            try:
                result = helper.stream_led("3")
                raised = None
            except (ValueError, RuntimeError) as exc:
                result = None
                raised = exc
        sys.stdin.close()
        sys.stdin = old_stdin
        return state, writes, output.getvalue(), sleep, result, raised

    def test_led_stream_validates_frames_and_restores_snapshot(self):
        state, writes, output, sleep, result, raised = self._run_stream(
            b"255 0 0\n0 255 0\n"
        )
        self.assertIsNone(raised)
        self.assertEqual(result, "STOPPED")
        self.assertEqual(writes, ["255 0 0", "0 255 0"])
        self.assertEqual(state, {"kb_mode": "fixed", "kb_color": "97 53 131", "brightness": "2"})
        self.assertGreaterEqual(sleep.call_count, 2)
        self.assertIn("AUTHORIZED", output)
        self.assertIn("READY", output)

    def test_led_stream_rejects_invalid_frames_but_restores(self):
        state, _writes, _output, _sleep, _result, raised = self._run_stream(b"999 0 0\n")
        self.assertIsInstance(raised, ValueError)
        self.assertEqual(state, {"kb_mode": "fixed", "kb_color": "97 53 131", "brightness": "2"})

    def test_led_stream_restores_snapshot_when_startup_is_interrupted(self):
        state, _writes, _output, _sleep, _result, raised = self._run_stream(
            b"", fail_mode=True
        )
        self.assertIsInstance(raised, RuntimeError)
        self.assertEqual(state, {"kb_mode": "fixed", "kb_color": "97 53 131", "brightness": "2"})

    def test_main_serializes_helper_writes_with_shared_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = os.path.join(tmp, "helper.lock")
            with patch.object(helper, "LOCK_PATH", lock_path), \
                 patch.object(helper, "_main", return_value=0) as inner:
                holder = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(holder, fcntl.LOCK_EX)
                    error = io.StringIO()
                    with contextlib.redirect_stderr(error):
                        self.assertEqual(helper.main(["led-apply"]), 1)
                    self.assertIn("正忙", error.getvalue())
                    inner.assert_not_called()
                finally:
                    os.close(holder)
                self.assertEqual(helper.main(["led-apply"]), 0)
                inner.assert_called_once()


class BrightnessCooperationTest(unittest.TestCase):
    @contextlib.contextmanager
    def running_stream(self, *, reset_on_color=False):
        state = {"kb_mode": "fixed", "kb_color": "97 53 131", "brightness": "2"}

        def write(finder, value, **_kwargs):
            state[finder()] = value
            return value

        def color(parts):
            state["kb_color"] = " ".join(parts)
            if reset_on_color:
                state["brightness"] = "3"
            return state["kb_color"]

        with contextlib.ExitStack() as stack:
            for item in [
                patch.object(helper, "find_control", side_effect=lambda name: name),
                patch.object(helper, "find_brightness", return_value="brightness"),
                patch.object(helper, "read_value", side_effect=lambda path: state[path]),
                patch.object(helper, "set_value", side_effect=write),
                patch.object(helper, "set_led_color", side_effect=color),
                patch.object(helper, "notify_upower"),
                patch.object(helper.time, "sleep"),
            ]:
                stack.enter_context(item)
            stream = helper.LedStream("3")
            stream.start()
            yield stream, state

    def test_desktop_dimming_survives_color_writes_and_stop(self):
        with self.running_stream(reset_on_color=True) as (stream, state):
            state["brightness"] = "1"
            stream.frame(["1", "2", "3"])
            self.assertEqual(state["brightness"], "1")
            stream.restore()
            self.assertEqual(state, {"kb_mode": "fixed", "kb_color": "97 53 131", "brightness": "1"})

    def test_desktop_off_pauses_color_writes_and_later_resumes(self):
        with self.running_stream(reset_on_color=True) as (stream, state):
            state["brightness"] = "0"
            stream.frame(["1", "2", "3"])
            self.assertEqual(state["brightness"], "0")
            self.assertEqual(state["kb_color"], "97 53 131")
            state["brightness"] = "2"
            stream.frame(["1", "2", "3"])
            self.assertEqual(state["brightness"], "2")
            self.assertEqual(state["kb_color"], "1 2 3")

    def test_stop_keeps_brightness_changed_after_the_last_frame(self):
        with self.running_stream() as (stream, state):
            stream.frame(["1", "2", "3"])
            state["brightness"] = "0"
            stream.restore()
            self.assertEqual(state["brightness"], "0")
            self.assertEqual(state["kb_color"], "97 53 131")

    def test_unchanged_desktop_restores_original_snapshot(self):
        with self.running_stream() as (stream, state):
            stream.frame(["1", "2", "3"])
            stream.restore()
            self.assertEqual(state["brightness"], "2")


class EffectShutdownTest(unittest.TestCase):
    def test_lost_session_during_stop_finishes_without_new_authorization(self):
        finished = Mock()
        session = Mock(state="ready")
        effect = effects.EffectSession("cycle", 3, 14, 3, finished, session)

        def request(command, **_kwargs):
            if command.startswith("frame "):
                session.state = "failed"
                effect.stop()
                raise RuntimeError("helper exited")
            return "READY"

        session.request.side_effect = request
        effect._run()
        session.wait_ready.assert_not_called()
        finished.assert_called_once()
        self.assertIn("helper exited", finished.call_args.args[0])

    def test_cancelled_start_still_delivers_completion(self):
        finished = Mock()
        session = Mock(state="authorizing")
        session.wait_ready.return_value = False
        effect = effects.EffectSession("cycle", 3, 14, 3, finished, session)
        effect._run()
        session.request.assert_not_called()
        finished.assert_called_once_with(None)


if __name__ == "__main__":
    unittest.main()
