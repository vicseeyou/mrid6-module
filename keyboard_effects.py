"""Unprivileged, app-scoped keyboard effects. Audio stays in memory, never recorded.

The only privileged subprocess is the installed fixed-scope helper session.
It receives validated short commands and RGB integers over stdin, not
executable code, paths, or audio samples.
"""
from __future__ import annotations

import array
import colorsys
import math
import os
import select
import shutil
import subprocess
import sys
import threading
import time

from privileged_session import HelperSession

HELPER = "/usr/lib/mrid6-module/mrid6-gpu-mode-helper.py"
RATE = 16000
SAMPLES = 1600
# Audio-reactive colour doubles as perceived brightness. Keep a visible low
# glow in silence instead of driving the firmware down to near-black.
AUDIO_MIN_BRIGHTNESS = 0.25


def cycle_color(elapsed, period):
    return tuple(round(c * 255) for c in colorsys.hsv_to_rgb((elapsed / period) % 1, 1, 1))


class AudioEnvelope:
    """RMS + bass onset envelope; spectral bands guide hue, not note detection."""
    def __init__(self):
        self.level = 0.0
        self.bass_average = 0.0
        self.hue = 0.6

    def color(self, samples, sensitivity):
        if not samples:
            raise ValueError("音频帧为空")
        values = [v / 32768 for v in samples]
        rms = math.sqrt(sum(v * v for v in values) / len(values))
        powers = []
        for frequency in (80, 160, 400, 1000, 2500):
            coefficient = 2 * math.cos(2 * math.pi * frequency / RATE)
            a = b = 0.0
            for value in values:
                current = value + coefficient * a - b
                b, a = a, current
            powers.append(max(0, a * a + b * b - coefficient * a * b) / len(values) ** 2)
        bass = math.sqrt(sum(powers[:2]))
        self.bass_average = 0.9 * self.bass_average + 0.1 * bass
        onset = max(0, bass - self.bass_average) * sensitivity * 5
        target = min(1, rms * sensitivity * 3 + onset)
        self.level += (target - self.level) * (0.8 if target > self.level else 0.25)
        energy = sum(powers)
        if energy > 1e-8:
            hue = sum(p * i for i, p in enumerate(powers)) / (4 * energy) * 0.8
            self.hue += (hue - self.hue) * 0.25
        # RGB scaling gives smooth perceived intensity without toggling the
        # coarse 0..3 hardware brightness every frame. Keep a visible floor so
        # silence dims the keyboard instead of looking like the backlight died.
        value = AUDIO_MIN_BRIGHTNESS + (1.0 - AUDIO_MIN_BRIGHTNESS) * self.level
        return tuple(max(1, round(c * 255)) for c in colorsys.hsv_to_rgb(self.hue, 0.95, value))


def monitor_source():
    if not shutil.which("pactl") or not shutil.which("parec"):
        raise RuntimeError("声音响应需要 pactl 和 parec（Arch: libpulse）。")
    result = subprocess.run(["pactl", "get-default-sink"], capture_output=True,
                            text=True, timeout=3, check=True)
    sink = result.stdout.strip()
    if not sink or "\n" in sink:
        raise RuntimeError("找不到默认播放设备")
    source = sink + ".monitor"
    result = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True,
                            text=True, timeout=3, check=True)
    if not any(len(line.split()) > 1 and line.split()[1] == source for line in result.stdout.splitlines()):
        raise RuntimeError("默认输出没有播放监视源；不会改为读取麦克风。")
    return source


class _Cancelled(Exception):
    """Internal marker: the caller stopped while waiting for authorization."""


class EffectSession:
    def __init__(self, mode, brightness, period, sensitivity, finished, helper_session=None):
        if mode not in {"cycle", "audio"} or brightness not in (1, 2, 3):
            raise ValueError("请选择灯效模式和非零亮度")
        if not 2 <= period <= 60 or not 0.5 <= sensitivity <= 10:
            raise ValueError("灯效参数超出范围")
        self.mode, self.brightness = mode, brightness
        self.period, self.sensitivity = period, sensitivity
        self.finished = finished
        self.helper_session = helper_session
        self.stopping = threading.Event()
        self.started = False

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.stopping.set()

    def _request(self, command: str, timeout: float = 15, *, authorize=True) -> str:
        if self.helper_session is None:
            raise RuntimeError("授权会话不可用")
        if self.helper_session.state != "ready":
            if not authorize:
                raise RuntimeError("授权会话已断开，辅助程序将尝试恢复原设置")
            if not self.helper_session.wait_ready(cancel_event=self.stopping):
                raise _Cancelled()
        return self.helper_session.request(command, timeout=timeout)

    def _run(self):
        audio = None
        error = None
        started = False
        try:
            if self.stopping.is_set():
                return
            source = monitor_source() if self.mode == "audio" else None
            if self.stopping.is_set():
                return
            self._request("stream-start %d" % self.brightness, timeout=20)
            self.started = True
            started = True
            if self.stopping.is_set():
                # Stop was requested during stream-start.  Always let the
                # helper restore before finishing.
                self._request("stream-stop", timeout=20, authorize=False)
                self.started = False
                started = False
                return
            if source:
                audio = subprocess.Popen(["parec", "--raw", "--format=s16le", "--rate=16000",
                                          "--channels=1", "--latency-msec=50", "--device=" + source],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            envelope = AudioEnvelope()
            start = time.monotonic()
            while not self.stopping.is_set():
                tick = time.monotonic()
                if audio:
                    data = bytearray()
                    deadline = tick + 3
                    while len(data) < SAMPLES * 2 and not self.stopping.is_set():
                        if time.monotonic() > deadline:
                            raise RuntimeError("播放音频采集超时")
                        if select.select([audio.stdout], [], [], 0.1)[0]:
                            chunk = os.read(audio.stdout.fileno(), SAMPLES * 2 - len(data))
                            if not chunk:
                                raise RuntimeError("播放设备已断开；请重新启动声音响应。")
                            data.extend(chunk)
                    if self.stopping.is_set():
                        break
                    samples = array.array("h", data)
                    if sys.byteorder != "little":
                        samples.byteswap()
                    color = envelope.color(samples, self.sensitivity)
                else:
                    color = cycle_color(tick - start, self.period)
                self._request("frame %d %d %d" % color, timeout=5)
                self.stopping.wait(max(0, 0.1 - (time.monotonic() - tick)))
        except _Cancelled:
            error = None
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            error = str(exc)
        finally:
            started = self.started
            if audio is not None:
                try:
                    audio.terminate()
                except OSError:
                    pass
                try:
                    audio.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        audio.kill()
                    except OSError:
                        pass
                    try:
                        audio.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
                try:
                    if audio.stdout is not None:
                        audio.stdout.close()
                except OSError:
                    pass
            if started:
                try:
                    self._request("stream-stop", timeout=20, authorize=False)
                    started = False
                    self.started = False
                except (OSError, ValueError, RuntimeError) as exc:
                    detail = str(exc)
                    if error:
                        if detail not in error:
                            error = f"{error}；恢复失败：{detail}"
                    else:
                        error = f"恢复失败：{detail}"
            self.finished(error)
