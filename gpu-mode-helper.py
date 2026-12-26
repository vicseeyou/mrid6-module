#!/usr/bin/python3
"""Privileged, fixed-scope helper for MRID6 GPU and keyboard light attributes."""

from __future__ import annotations

import fcntl
import glob
import os
import re
import select
import signal
import subprocess
import sys
import time

GUID = "B60BFB48-3E5B-49E4-A0E9-8CFFE1B3434B"
LED_PATH = "/sys/class/leds/bitland-mifs-wmi::kbd_backlight"
# Raw firmware names do not establish working effects on every model.
# Software effects use fixed mode; retain legacy values for old callers.
MODES = ("off", "cyclic", "fixed", "custom")
SYSFS_ROOT = "/sys/devices"
COLOR_RE = re.compile(r"^(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])$")
LOCK_PATH = "/run/mrid6-keyboard-helper.lock"


def find_control(name: str) -> str:
    for device in sorted(glob.glob(f"/sys/bus/wmi/devices/{GUID}*")):
        path = os.path.join(device, name)
        resolved = os.path.realpath(path)
        if os.path.isfile(path) and resolved.startswith(SYSFS_ROOT + os.sep):
            return path
    raise RuntimeError(f"未找到 MRID6 键盘灯接口：{name}")


def find_brightness() -> str:
    path = os.path.realpath(LED_PATH)
    brightness = os.path.join(path, "brightness")
    if not os.path.isdir(path) or not os.path.isfile(brightness):
        raise RuntimeError("未找到 MRID6 键盘背光接口")
    return brightness


def read_value(path: str) -> str:
    with open(path, encoding="ascii") as stream:
        return stream.read().strip()


def write_value(path: str, value: str):
    with open(path, "w", encoding="ascii") as stream:
        stream.write(value + "\n")


def set_value(finder, value: str, *, label: str = "设置", retry: bool = False):
    path = finder()
    attempts = 2 if retry else 1
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            write_value(path, value)
        except OSError as error:
            # Some MRID6 WMI SET calls apply the value but still report EIO.
            # Trust the sysfs readback, which is what actually matters.
            try:
                actual = read_value(path)
            except OSError:
                actual = None
            if actual == value:
                return actual
            last_error = error
        else:
            try:
                actual = read_value(path)
            except OSError as error:
                actual = None
                last_error = error
            if actual == value:
                return actual
            if last_error is None:
                last_error = RuntimeError(f"{label}写入后回读为 {actual or '未知'}，未能确认设置")
        if attempt + 1 < attempts:
            time.sleep(0.15)
    raise RuntimeError(f"{label}失败：{last_error}") from last_error


def set_gpu(mode: str):
    if mode not in {"hybrid", "discrete"}:
        raise ValueError
    return set_value(lambda: find_control("gpu_mode"), mode, label="显卡模式")


def notify_upower(brightness: str) -> None:
    """Ask UPower to refresh the exported keyboard backlight state.

    UPower only broadcasts the top-level KbdBacklight BrightnessChanged signal
    when the change goes through its own SetBrightness method.  KDE's
    "Brightness and Color" applet listens for that event through PowerDevil,
    so mirror the value we just wrote.  This is best-effort only: sysfs
    readback above remains the source of truth.
    """
    try:
        subprocess.run(
            [
                "/usr/bin/busctl",
                "--system",
                "call",
                "org.freedesktop.UPower",
                "/org/freedesktop/UPower/KbdBacklight",
                "org.freedesktop.UPower.KbdBacklight",
                "SetBrightness",
                "i",
                brightness,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def set_led_brightness(value: str):
    if value not in {"0", "1", "2", "3"}:
        raise ValueError
    actual = set_value(find_brightness, value, label="键盘灯亮度", retry=True)
    notify_upower(actual)
    return actual


def set_led_mode(value: str):
    if value not in MODES:
        raise ValueError
    return set_value(lambda: find_control("kb_mode"), value, label="键盘灯模式", retry=True)


def set_led_color(parts: list[str]):
    if len(parts) != 3 or not all(COLOR_RE.fullmatch(part) for part in parts):
        raise ValueError
    return set_value(
        lambda: find_control("kb_color"), " ".join(parts), label="键盘灯颜色", retry=True
    )


def apply_led(mode: str, brightness: str, color: list[str]):
    if mode not in MODES or brightness not in {"0", "1", "2", "3"}:
        raise ValueError
    if len(color) != 3 or not all(COLOR_RE.fullmatch(part) for part in color):
        raise ValueError
    color_text = " ".join(color)

    # The vendor app writes mode=2 ("fixed") first, waits ~500 ms, then
    # writes the color; writing the color first can make the firmware ignore
    # a following mode change.  Brightness goes last because color/mode
    # changes can reset it on MRID6.
    try:
        mode_current = read_value(find_control("kb_mode"))
    except OSError:
        mode_current = None
    if mode_current != mode:
        set_led_mode(mode)
        time.sleep(0.5)
    try:
        color_current = read_value(find_control("kb_color"))
    except OSError:
        color_current = None
    if color_current != color_text:
        set_led_color(color)
    # Color/mode changes can reset brightness on MRID6, so apply it last and
    # retry after the firmware settles.
    try:
        brightness_current = read_value(find_brightness())
    except OSError:
        brightness_current = None
    if brightness_current != brightness:
        time.sleep(0.1)
        set_value(find_brightness, brightness, label="键盘灯亮度", retry=True)
        # The firmware may briefly reset brightness again after the first write.
        for _ in range(3):
            time.sleep(0.15)
            try:
                if read_value(find_brightness()) == brightness:
                    break
            except OSError:
                continue
        else:
            set_value(find_brightness, brightness, label="键盘灯亮度", retry=True)

    actual_mode = read_value(find_control("kb_mode"))
    actual_color = read_value(find_control("kb_color"))
    actual_brightness = read_value(find_brightness())
    if actual_mode != mode or actual_color != color_text or actual_brightness != brightness:
        raise RuntimeError(
            f"回读不一致：模式={actual_mode or '未知'} 颜色={actual_color or '未知'} 亮度={actual_brightness or '未知'}"
        )
    notify_upower(actual_brightness)
    return actual_mode, actual_brightness, actual_color


def acquire_lock():
    fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise RuntimeError("键盘灯控制正忙，请先停止灯效。")
    return fd


def release_lock(fd):
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


class LedStream:
    """Bounded RGB stream state with snapshot/restore semantics."""

    def __init__(self, brightness: str):
        if brightness not in {"1", "2", "3"}:
            raise ValueError
        self.brightness = brightness
        self.paths = [find_control("kb_mode"), find_control("kb_color"), find_brightness()]
        self.original = [read_value(path) for path in self.paths]
        self.last_write = 0.0
        self.active = False
        self.ready = False

    def start(self):
        self.active = True
        # The vendor app writes fixed mode first, waits, then brightness.
        set_led_mode("fixed")
        time.sleep(0.5)
        set_led_brightness(self.brightness)
        self.ready = True

    def follow_brightness(self):
        """Honor desktop/hotkey changes, including idle dimming and lights off."""
        if not self.ready:
            return
        actual = read_value(self.paths[2])
        if actual not in {"0", "1", "2", "3"}:
            raise RuntimeError("无法读取键盘灯亮度")
        if actual != self.brightness:
            self.brightness = actual
            # A newer user/desktop decision takes priority over our snapshot.
            self.original[2] = actual

    def frame(self, parts: list[str]):
        if not self.active:
            raise RuntimeError("灯效未启动")
        if len(parts) != 3 or not all(COLOR_RE.fullmatch(p) for p in parts):
            raise ValueError("无效 RGB 帧")
        # Enforce <=10 writes/sec even for an untrusted producer.
        time.sleep(max(0, 0.1 - (time.monotonic() - self.last_write)))
        self.follow_brightness()
        self.last_write = time.monotonic()
        if self.brightness == "0":
            # Color writes can wake firmware backlights. Wait for the desktop
            # or hotkey to turn them on again instead of undoing idle blanking.
            return
        color_text = " ".join(parts)
        if read_value(self.paths[1]) != color_text:
            set_led_color(parts)
            # Firmware may reset hardware brightness on color writes.
            if read_value(self.paths[2]) != self.brightness:
                set_value(find_brightness, self.brightness, label="灯效亮度", retry=True)
                notify_upower(self.brightness)
        self.last_write = time.monotonic()

    def restore(self):
        """Restore the pre-stream snapshot; raise if any step fails."""
        if not self.active:
            return
        errors = []
        try:
            # Also catch a change immediately followed by Stop, before a frame.
            self.follow_brightness()
        except (OSError, RuntimeError) as exc:
            errors.append(str(exc))
        self.ready = False
        for path, value in zip(self.paths, self.original):
            try:
                set_value(lambda p=path: p, value, label="恢复键盘灯", retry=True)
                time.sleep(0.5 if path == self.paths[0] else 0.1)
            except (OSError, RuntimeError) as exc:
                errors.append(str(exc))
        # Color/mode writes can reset brightness slightly later on MRID6.
        for _ in range(3):
            try:
                if read_value(self.paths[2]) == self.original[2]:
                    break
            except OSError:
                pass
            time.sleep(0.15)
        else:
            try:
                set_value(find_brightness, self.original[2], label="恢复键盘灯亮度", retry=True)
            except (OSError, RuntimeError) as exc:
                errors.append(str(exc))
        actual = []
        for path in self.paths:
            try:
                actual.append(read_value(path))
            except OSError as exc:
                actual.append(None)
                errors.append(str(exc))
        if not errors and actual != self.original:
            errors.append(
                "恢复后回读不一致：模式=%s 颜色=%s 亮度=%s"
                % tuple(value or "未知" for value in actual)
            )
        try:
            notify_upower(read_value(self.paths[2]))
        except (OSError, RuntimeError):
            pass
        # Keep the snapshot pending if any step failed so a later retry (e.g.
        # stream-stop or session exit) can attempt restoration again.
        self.active = bool(errors)
        if errors:
            raise RuntimeError("恢复失败：" + "；".join(errors))


def stream_led(brightness: str, *, lock_held: bool = False):
    """Legacy standalone stream command.

    The desktop app now normally uses the shared `session` command, but this
    bounded standalone interface is kept compatible for tests/older callers.
    When called from main() the shared lock is already held.
    """
    if brightness not in {"1", "2", "3"}:
        raise ValueError
    if lock_held:
        return _stream_led_locked(brightness)
    lock_fd = acquire_lock()
    try:
        return _stream_led_locked(brightness)
    finally:
        release_lock(lock_fd)


def _stream_led_locked(brightness: str):
    stream = LedStream(brightness)
    old_handlers = {}

    def interrupted(_signum, _frame):
        raise RuntimeError("灯效已停止")

    for sig in (signal.SIGTERM, signal.SIGINT):
        old_handlers[sig] = signal.signal(sig, interrupted)
    active_error = None
    restore_errors = []
    try:
        # Handshake: from here until READY the caller must close stdin (EOF)
        # instead of killing pkexec, so the finally block can restore.
        print("AUTHORIZED", flush=True)
        stream.start()
        print("READY", flush=True)
        pending = b""
        while True:
            if not select.select([sys.stdin.fileno()], [], [], 3)[0]:
                raise RuntimeError("灯效连接超时，已恢复原设置")
            chunk = os.read(sys.stdin.fileno(), 256)
            if not chunk:
                break
            pending += chunk
            if len(pending) > 512:
                raise ValueError("灯效数据过长")
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                try:
                    parts = line.decode("ascii").split()
                except UnicodeDecodeError as exc:
                    raise ValueError("无效 RGB 帧") from exc
                stream.frame(parts)
                print("OK", flush=True)
    except (OSError, ValueError, RuntimeError) as exc:
        active_error = exc
    finally:
        # Attempt restore even if further termination signals arrive.
        for sig in old_handlers:
            try:
                signal.signal(sig, signal.SIG_IGN)
            except (OSError, ValueError):
                pass
        try:
            stream.restore()
        except (OSError, RuntimeError) as exc:
            restore_errors.append(str(exc))
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass
    if restore_errors:
        detail = "；".join(restore_errors)
        if active_error is not None:
            raise RuntimeError(f"{active_error}；{detail}") from active_error
        raise RuntimeError(detail)
    if active_error is not None:
        raise active_error
    return "STOPPED"


def _session_reply(text: str):
    print(text, flush=True)


def _session_read_line(stdin_fd: int, pending: bytes):
    """Read one command line with a short select cycle so signals are handled."""
    while b"\n" not in pending:
        if select.select([stdin_fd], [], [], 0.5)[0]:
            chunk = os.read(stdin_fd, 1)
            if not chunk:
                return None, pending
            pending += chunk
            if len(pending) > 1024:
                raise ValueError("命令过长")
    line, pending = pending.split(b"\n", 1)
    return line, pending


def session_main():
    """One authorization for many bounded commands over stdin/stdout.

    Protocol lines from client: `gpu MODE`, `led-apply ...`, `stream-start N`,
    `frame R G B`, `stream-stop`, `ping`. Replies are `OK ...` or `ERR ...`.
    """
    old_handlers = {}

    def interrupted(_signum, _frame):
        raise RuntimeError("辅助程序已停止")

    for sig in (signal.SIGTERM, signal.SIGINT):
        old_handlers[sig] = signal.signal(sig, interrupted)
    try:
        lock_fd = acquire_lock()
    except (OSError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass
        return 1
    stream = None

    def release_stream():
        nonlocal stream
        if stream is None:
            return []
        try:
            stream.restore()
        except (OSError, RuntimeError) as exc:
            return [str(exc)]
        stream = None
        return []

    try:
        print("OK READY", flush=True)
        stdin_fd = sys.stdin.fileno()
        pending = b""
        while True:
            raw, pending = _session_read_line(stdin_fd, pending)
            if raw is None:
                break
            try:
                text = raw.decode("ascii")
            except UnicodeDecodeError:
                _session_reply("ERR 无效命令")
                continue
            parts = text.split()
            if not parts:
                continue
            cmd = parts[0]
            try:
                if cmd == "ping" and len(parts) == 1:
                    _session_reply("OK")
                elif cmd == "gpu" and len(parts) == 2:
                    if stream is not None:
                        raise RuntimeError("灯效正在运行，请先停止灯效")
                    result = set_gpu(parts[1])
                    _session_reply("OK " + result)
                elif cmd in ("led-apply", "led-brightness", "led-mode", "led-color"):
                    if stream is not None:
                        raise RuntimeError("键盘灯控制正忙，请先停止灯效")
                    if cmd == "led-apply" and len(parts) == 6:
                        result = " ".join(apply_led(parts[1], parts[2], parts[3:]))
                    elif cmd == "led-brightness" and len(parts) == 2:
                        result = set_led_brightness(parts[1])
                    elif cmd == "led-mode" and len(parts) == 2:
                        result = set_led_mode(parts[1])
                    elif cmd == "led-color" and len(parts) == 4:
                        result = set_led_color(parts[1:])
                    else:
                        raise ValueError
                    _session_reply("OK " + result)
                elif cmd == "stream-start" and len(parts) == 2:
                    if stream is not None:
                        raise RuntimeError("灯效已在运行")
                    candidate = LedStream(parts[1])
                    try:
                        candidate.start()
                    except (OSError, ValueError, RuntimeError) as exc:
                        try:
                            candidate.restore()
                        except (OSError, RuntimeError) as restore_exc:
                            # Keep the pending snapshot so helper exit retries.
                            stream = candidate
                            raise RuntimeError(
                                f"{exc}；恢复失败：{restore_exc}"
                            ) from exc
                        raise
                    stream = candidate
                    _session_reply("OK READY")
                elif cmd == "frame" and len(parts) == 4:
                    if stream is None:
                        raise RuntimeError("没有正在运行的灯效")
                    try:
                        stream.frame(parts[1:])
                    except (OSError, ValueError, RuntimeError) as exc:
                        errors = release_stream()
                        if errors:
                            raise RuntimeError(
                                f"{exc}；恢复失败：{'；'.join(errors)}"
                            ) from exc
                        raise
                    _session_reply("OK")
                elif cmd == "stream-stop" and len(parts) == 1:
                    errors = release_stream()
                    if errors:
                        raise RuntimeError("；".join(errors))
                    _session_reply("OK STOPPED")
                else:
                    raise ValueError
            except (OSError, ValueError, RuntimeError) as exc:
                message = " ".join(str(exc).splitlines()) or "无效命令"
                _session_reply("ERR " + message)
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
    finally:
        for sig in old_handlers:
            try:
                signal.signal(sig, signal.SIG_IGN)
            except (OSError, ValueError):
                pass
        errors = release_stream()
        release_lock(lock_fd)
        if errors:
            print("；".join(errors), file=sys.stderr)
        for sig, handler in old_handlers.items():
            try:
                signal.signal(sig, handler)
            except (OSError, ValueError):
                pass
    return 0


def _main(argv: list[str]) -> int:
    # Keep the original one-argument GPU MUX call compatible with older UI copies.
    if len(argv) == 2 and argv[1] in {"hybrid", "discrete"}:
        commands = [("gpu", argv[1])]
    elif len(argv) >= 2:
        commands = [argv[1:]]
    else:
        commands = []

    try:
        result = None
        for command in commands:
            name = command[0]
            if name == "gpu" and len(command) == 2:
                result = set_gpu(command[1])
            elif name == "led-brightness" and len(command) == 2:
                result = set_led_brightness(command[1])
            elif name == "led-mode" and len(command) == 2:
                result = set_led_mode(command[1])
            elif name == "led-color" and len(command) == 4:
                result = set_led_color(command[1:])
            elif name == "led-apply" and len(command) == 6:
                result = apply_led(command[1], command[2], command[3:])
            elif name == "led-stream" and len(command) == 2:
                result = stream_led(command[1], lock_held=True)
            else:
                raise ValueError
        if result is None:
            raise ValueError
        if isinstance(result, tuple):
            print(" ".join(result))
        else:
            print(result)
        return 0
    except ValueError as error:
        if str(error):
            print(str(error), file=sys.stderr)
            return 1
        print(
            "用法：mrid6-gpu-mode-helper.py {hybrid|discrete}；"
            "led-brightness {0|1|2|3}；led-mode {off|cyclic|fixed|custom}；"
            "led-color R G B；led-apply MODE BRIGHTNESS R G B；led-stream {1|2|3}；session",
            file=sys.stderr,
        )
        return 2
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[1] == "session":
        try:
            return session_main()
        except KeyboardInterrupt:
            return 130
        except (OSError, RuntimeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    # All other helper writes share one lock, including legacy invocations.
    try:
        fd = acquire_lock()
        try:
            return _main(argv)
        finally:
            release_lock(fd)
    except (OSError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
