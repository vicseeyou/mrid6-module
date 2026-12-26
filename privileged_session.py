"""Single authorized helper session for the desktop apps.

The user authorizes one long-lived helper process when the app is opened.
Subsequent GPU/keyboard actions reuse that process over its private stdin/stdout
pipes, so no further password prompts appear until the app is quit.
"""

from __future__ import annotations

import os
import select
import subprocess
import threading
import time

HELPER = "/usr/lib/mrid6-module/mrid6-gpu-mode-helper.py"
AUTHORIZE_TIMEOUT = 120
REQUEST_TIMEOUT = 15


class HelperSession:
    def __init__(self, helper: str = HELPER):
        self.helper = helper
        self._request_lock = threading.Lock()
        self._cond = threading.Condition()
        self._state = "idle"  # idle | authorizing | ready | failed | closed
        self._error = None
        self._generation = 0
        self._proc = None
        self._pending = b""
        self._closed = False
        self._listeners = []
        self.last_proc = None

    def add_listener(self, callback):
        with self._cond:
            self._listeners.append(callback)

    @property
    def state(self) -> str:
        with self._cond:
            return self._state

    @property
    def error(self):
        with self._cond:
            return self._error

    def _notify(self, state: str, error):
        with self._cond:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(state, error)
            except Exception:
                pass

    def _set_state(self, generation: int, state: str, error=None):
        with self._cond:
            if generation != self._generation or self._closed:
                return
            self._state = state
            self._error = error
            if state != "ready":
                self._proc = None
            self._cond.notify_all()
        self._notify(state, error)

    def _helper_command(self):
        # Kept as a method for tests and a single obvious place to audit the
        # privileged command line.
        return ["/usr/bin/pkexec", "/usr/bin/python3", "-I", self.helper, "session"]

    @staticmethod
    def _read_stderr(proc, timeout=0.6) -> str:
        if proc is None or proc.stderr is None:
            return ""
        try:
            if not select.select([proc.stderr], [], [], timeout)[0]:
                return ""
            data = os.read(proc.stderr.fileno(), 4096)
        except (OSError, ValueError):
            return ""
        return data.decode("utf-8", "replace").strip()

    @staticmethod
    def _drain_or_detach(proc):
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            exit_code = proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            exit_code = None
        except (OSError, subprocess.SubprocessError):
            exit_code = -1
        if exit_code is not None:
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
            return
        # If pkexec is still waiting for the polkit prompt we cannot signal
        # it; drain its pipes in the background so it is reaped when the user
        # eventually dismisses the prompt.
        def wait_and_close():
            try:
                proc.wait()
            except (OSError, subprocess.SubprocessError):
                pass
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
        threading.Thread(target=wait_and_close, daemon=True).start()

    def _read_line(self, proc, deadline: float, *, check_closed: bool):
        """Return a line, EOF sentinel None, or CLOSED sentinel when aborted."""
        while True:
            if b"\n" in self._pending:
                raw, self._pending = self._pending.split(b"\n", 1)
                return raw.decode("utf-8", "replace").strip()
            if check_closed and self._closed:
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("系统授权或辅助程序操作超时")
            try:
                ready = select.select([proc.stdout], [], [], min(0.1, remaining))[0]
            except (OSError, ValueError) as exc:
                raise RuntimeError("辅助程序输出已关闭") from exc
            if not ready:
                continue
            try:
                chunk = os.read(proc.stdout.fileno(), 1)
            except OSError as exc:
                raise RuntimeError("读取辅助程序回复失败") from exc
            if not chunk:
                return None
            if chunk == b"\n":
                raw, self._pending = self._pending, b""
                return raw.decode("utf-8", "replace").strip()
            self._pending += chunk
            if len(self._pending) > 4096:
                raise RuntimeError("辅助程序回复过长")

    def start(self):
        old_prompt = None
        with self._cond:
            if self._closed or self._state in ("authorizing", "ready"):
                return
            old_prompt, self.last_proc = self.last_proc, None
            self._generation += 1
            generation = self._generation
            self._state = "authorizing"
            self._error = None
            self._cond.notify_all()
        if old_prompt is not None and old_prompt.poll() is None:
            try:
                old_prompt.terminate()
            except OSError:
                pass
        self._notify("authorizing", None)
        threading.Thread(target=self._authorize, args=(generation,), daemon=True).start()

    def wait_ready(self, cancel_event=None, timeout: float = AUTHORIZE_TIMEOUT + 10) -> bool:
        """Wait for authorization, starting it on first use or retry.

        Returns True when ready, False if cancel_event fired while waiting.
        Raises RuntimeError with the authorization/helper error on failure.
        """
        deadline = time.monotonic() + timeout
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return False
            launch = False
            old_prompt = None
            with self._cond:
                if self._closed:
                    raise RuntimeError("授权会话已关闭")
                if self._state == "ready":
                    return True
                if self._state in ("failed", "idle"):
                    old_prompt, self.last_proc = self.last_proc, None
                    generation = self._generation + 1
                    self._generation = generation
                    self._state = "authorizing"
                    self._error = None
                    launch = True
                else:
                    generation = self._generation
                self._cond.notify_all()
            if launch:
                if old_prompt is not None and old_prompt.poll() is None:
                    try:
                        old_prompt.terminate()
                    except OSError:
                        pass
                self._notify("authorizing", None)
                threading.Thread(
                    target=self._authorize, args=(generation,), daemon=True
                ).start()
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return False
                with self._cond:
                    if self._generation != generation:
                        break
                    if self._state == "ready":
                        return True
                    if self._state == "failed":
                        raise RuntimeError(self._error or "系统授权未完成")
                    if self._closed:
                        raise RuntimeError("授权会话已关闭")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError("系统授权超时")
                    self._cond.wait(min(0.1, remaining))

    @staticmethod
    def _terminate_prompt(proc):
        """Stop an authorization/prompt process that is not our ready helper."""
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except (OSError, subprocess.SubprocessError):
                    pass
            except (OSError, subprocess.SubprocessError):
                pass
        HelperSession._close_pipes(proc)

    def _authorize(self, generation: int):
        proc = None
        error = None
        try:
            proc = subprocess.Popen(
                self._helper_command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            with self._cond:
                if generation != self._generation or self._closed:
                    cancelled = True
                else:
                    cancelled = False
                    self._pending = b""
                    self.last_proc = proc
            if cancelled:
                self._terminate_prompt(proc)
                return
            line = self._read_line(
                proc, time.monotonic() + AUTHORIZE_TIMEOUT, check_closed=True
            )
            if line is not False and line is None and proc.poll() is None:
                # EOF can arrive before the child status is observable.
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            if line is False:
                self._terminate_prompt(proc)
                return
            if line != "OK READY":
                detail = self._read_stderr(proc)
                if line is None and proc.poll() is not None:
                    # pkexec returns status 126/127 with its own stderr text.
                    detail = detail or "系统授权已取消或辅助程序未能启动。"
                elif line and line.startswith("ERR "):
                    detail = detail or line[4:].strip()
                error = detail or line or "系统授权已取消或辅助程序未能启动。"
                self._terminate_prompt(proc)
            else:
                with self._cond:
                    if generation != self._generation or self._closed:
                        cancel = True
                    else:
                        cancel = False
                        self._proc = proc
                        self._state = "ready"
                        self._error = None
                        self._ever_ready = True
                        self._cond.notify_all()
                if cancel:
                    self._terminate_prompt(proc)
                    return
                with self._cond:
                    if self.last_proc is proc:
                        self.last_proc = None
                self._notify("ready", None)
                return
        except (OSError, RuntimeError) as exc:
            error = str(exc)
            if proc is not None:
                self._terminate_prompt(proc)
        with self._cond:
            if self.last_proc is proc:
                self.last_proc = None
        if error is not None:
            self._set_state(generation, "failed", error)

    def _session_lost(self, message: str):
        with self._cond:
            if self._closed:
                return
            generation = self._generation
            proc = self._proc
            self._proc = None
        if proc is not None:
            self._drain_or_detach(proc)
        self._set_state(generation, "failed", message)

    def request(self, command: str, timeout: float = REQUEST_TIMEOUT) -> str:
        """Send one validated command line to the authorized helper session."""
        if "\n" in command or "\r" in command:
            raise ValueError("辅助程序命令不能包含换行")
        with self._request_lock:
            with self._cond:
                if self._closed:
                    raise RuntimeError("授权会话已关闭")
                if self._state != "ready" or self._proc is None:
                    raise RuntimeError(self._error or "尚未完成系统授权")
                proc = self._proc
            try:
                proc.stdin.write((command + "\n").encode("utf-8"))
            except OSError as exc:
                message = self._read_stderr(proc) or "授权辅助程序已退出"
                self._session_lost(message)
                raise RuntimeError(message) from exc
            try:
                line = self._read_line(
                    proc, time.monotonic() + timeout, check_closed=True
                )
            except RuntimeError as exc:
                detail = self._read_stderr(proc)
                self._session_lost(detail or str(exc))
                raise
            if line is None or line is False:
                detail = self._read_stderr(proc) or "授权辅助程序已退出"
                self._session_lost(detail)
                raise RuntimeError(detail)
            if line.startswith("ERR "):
                raise RuntimeError(line[4:].strip() or "辅助程序操作失败")
            if line == "OK":
                return ""
            if line.startswith("OK "):
                return line[3:].strip()
            message = "授权辅助程序回复无效"
            self._session_lost(message)
            raise RuntimeError(message)

    def close(self):
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._generation += 1
            self._state = "closed"
            self._error = None
            proc, self._proc = self._proc, None
            prompt, self.last_proc = self.last_proc, None
            self._cond.notify_all()
        if proc is not None:
            # Closing stdin makes the helper exit (and restore any snapshot).
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1)
                except (OSError, subprocess.SubprocessError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
            except (OSError, subprocess.SubprocessError):
                pass
            self._close_pipes(proc)
        if prompt is not None and prompt is not proc:
            self._terminate_prompt(prompt)

    @staticmethod
    def _close_pipes(proc):
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except OSError:
                pass
