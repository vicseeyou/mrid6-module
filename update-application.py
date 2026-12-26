#!/usr/bin/python3 -I
"""Download and install a newer 驯龙高手 package from the fixed release source.

The root dispatcher calls this tool without arguments.  It never accepts a URL,
path or version from the caller: it reads the public manifest, validates the
package size, SHA-256 and archive metadata, then runs pacman -U.  It does not
restart the application or the computer.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

PACKAGE_NAME = "mrid6-gpu-mode-switch"
APP_VERSION = "2026.12.20-5"
REPO = "vicseeyou/mrid6-module"
REF = "main"
API_ROOT = f"https://api.github.com/repos/{REPO}/contents"
RAW_ROOT = f"https://raw.githubusercontent.com/{REPO}/{REF}"
MANIFEST_NAME = "updates/latest.json"
MANIFEST_URLS = (
    f"{API_ROOT}/{MANIFEST_NAME}?ref={REF}",
    f"{RAW_ROOT}/{MANIFEST_NAME}",
)
ALLOWED_HOSTS = frozenset({
    "api.github.com",
    "raw.githubusercontent.com",
    "github.com",
    "objects.githubusercontent.com",
})
MAX_MANIFEST_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 128 * 1024 * 1024
VERSION_RE = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})-(\d+)$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_PATHS = frozenset({
    ".PKGINFO",
    "usr/lib/mrid6-gpu-mode-switch/app_updater.py",
    "usr/lib/mrid6-gpu-mode-switch/maintenance_panel.py",
    "usr/lib/mrid6-module/mrid6-module-maintenance.py",
    "usr/lib/mrid6-module/mrid6-module-tools/update-application.py",
    "usr/lib/mrid6-gpu-mode-switch/plasma-nm/libplasmanm_internal.so",
})


class UpdateError(RuntimeError):
    """A user-facing update failure that is safe to display."""


def version_key(version):
    match = VERSION_RE.fullmatch(version or "")
    if not match:
        raise UpdateError("版本号格式无效。")
    year, month, day, release = match.groups()
    return int(year), int(month), int(day), int(release)


def package_filename(version):
    version_key(version)
    return f"{PACKAGE_NAME}-{version}-x86_64.pkg.tar.zst"


def package_urls(version):
    filename = package_filename(version)
    return (
        f"{API_ROOT}/dist/{filename}?ref={REF}",
        f"{RAW_ROOT}/dist/{filename}",
    )


def validate_manifest(data):
    if not isinstance(data, dict):
        raise UpdateError("更新清单格式无效。")
    if data.get("schema") != 1:
        raise UpdateError("更新清单版本不受支持。")
    if data.get("package") != PACKAGE_NAME:
        raise UpdateError("更新清单不是“驯龙高手”的软件包。")
    version = data.get("version")
    version_key(version)
    filename = package_filename(version)
    if data.get("file") != filename:
        raise UpdateError("更新清单中的文件名与版本不匹配。")
    size = data.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= MAX_PACKAGE_BYTES:
        raise UpdateError("更新清单中的软件包大小无效。")
    digest = data.get("sha256")
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        raise UpdateError("更新清单中的 SHA256 无效。")
    notes = data.get("notes", "")
    if not isinstance(notes, str) or len(notes) > 2000:
        raise UpdateError("更新说明格式无效。")
    return {
        "version": version,
        "file": filename,
        "size": size,
        "sha256": digest,
        "notes": notes.strip(),
    }


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
            raise UpdateError("更新地址重定向到了不受信任的主机。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url, *, accept=None, timeout=20):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise UpdateError("更新只允许使用 HTTPS。")
    headers = {"User-Agent": f"{PACKAGE_NAME}/{APP_VERSION}"}
    if accept:
        headers["Accept"] = accept
    opener = urllib.request.build_opener(_SafeRedirect)
    return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)


def fetch_manifest(opener=open_url):
    errors = []
    for url in MANIFEST_URLS:
        try:
            accept = "application/vnd.github.raw+json" if "api.github.com" in url else None
            with opener(url, accept=accept) as response:
                raw = response.read(MAX_MANIFEST_BYTES + 1)
            if len(raw) > MAX_MANIFEST_BYTES:
                raise UpdateError("更新清单过大。")
            return validate_manifest(json.loads(raw.decode("utf-8")))
        except (OSError, ValueError, UpdateError, urllib.error.URLError) as exc:
            errors.append(str(exc))
    raise UpdateError(
        "无法获取更新信息，请检查网络连接；如果仓库尚未公开也会检查失败。"
        + (f"（{errors[-1]}）" if errors else "")
    )


def installed_version(*, run=subprocess.run):
    """Return the installed package version, falling back to this build."""
    try:
        result = run(
            ["/usr/bin/pacman", "-Q", PACKAGE_NAME],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=30, check=False, env=dict(os.environ, LC_ALL="C"),
        )
    except (OSError, subprocess.SubprocessError):
        return APP_VERSION
    if result.returncode == 0:
        fields = result.stdout.split()
        if len(fields) >= 2 and fields[0] == PACKAGE_NAME:
            try:
                version_key(fields[1])
            except UpdateError:
                pass
            else:
                return fields[1]
    return APP_VERSION


def download_package(manifest, destination, opener=open_url):
    """Download the fixed package URL into a new file and validate it."""
    destination = Path(destination)
    errors = []
    for url in package_urls(manifest["version"]):
        try:
            accept = "application/vnd.github.raw+json" if "api.github.com" in url else None
            try:
                destination.unlink()
            except FileNotFoundError:
                pass
            digest = hashlib.sha256()
            size = 0
            with opener(url, accept=accept, timeout=60) as response, open(destination, "xb") as out:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > manifest["size"]:
                        raise UpdateError("下载的软件包大于更新清单中的大小。")
                    digest.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if size != manifest["size"]:
                raise UpdateError("下载的软件包大小与更新清单不一致。")
            if digest.hexdigest() != manifest["sha256"]:
                raise UpdateError("下载软件包的 SHA256 校验失败。")
            return destination
        except (OSError, UpdateError, urllib.error.URLError) as exc:
            errors.append(str(exc))
    raise UpdateError("无法下载软件包：" + (errors[-1] if errors else "未知错误"))


def verify_package(path, expected_version):
    """Validate package structure and identity before asking pacman to install."""
    expected_version_key = version_key(expected_version)
    try:
        with tarfile.open(path, "r:zst") as archive:
            members = archive.getmembers()
            names = set()
            for member in members:
                name = member.name
                if member.isdir() and name.endswith("/"):
                    name = name[:-1]
                if (not name or name.startswith("/") or "\x00" in name
                        or any(part in ("", ".", "..") for part in name.split("/"))):
                    raise UpdateError("软件包包含不安全的路径。")
                if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                    raise UpdateError("软件包包含不支持的链接或特殊文件。")
                if name == ".BUILDINFO":
                    raise UpdateError("软件包包含构建机软件清单（.BUILDINFO），拒绝安装。")
                if name != ".PKGINFO" and name != ".INSTALL" and name != ".MTREE" and not (
                        name == "usr" or name.startswith("usr/")):
                    raise UpdateError("软件包包含未知的顶层文件：" + name)
                if name in names:
                    raise UpdateError("软件包包含重复条目：" + name)
                names.add(name)
            missing = sorted(REQUIRED_PATHS - names)
            if missing:
                raise UpdateError("软件包缺少必需文件：" + "、".join(missing))
            metadata = archive.extractfile(".PKGINFO")
            if metadata is None:
                raise UpdateError("软件包缺少 .PKGINFO。")
            text = metadata.read(16 * 1024).decode("utf-8", "replace")
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise UpdateError("软件包无法读取：" + str(exc)) from exc
    fields = {}
    for line in text.splitlines():
        if " = " in line and not line.startswith("#"):
            key, value = line.split(" = ", 1)
            fields[key.strip()] = value.strip()
    if fields.get("pkgname") != PACKAGE_NAME:
        raise UpdateError("软件包名称不是 mrid6-gpu-mode-switch。")
    if fields.get("arch") != "x86_64":
        raise UpdateError("软件包架构不是 x86_64。")
    packaged = fields.get("pkgver", "")
    if version_key(packaged) != expected_version_key:
        raise UpdateError("软件包版本与更新清单不一致。")
    return fields


def install_package(path, *, run=subprocess.run):
    env = dict(os.environ, LC_ALL="C", PATH="/usr/bin:/usr/sbin")
    try:
        result = run(
            ["/usr/bin/pacman", "-U", "--noconfirm", str(path)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
            timeout=1200, check=False, env=env,
        )
    except subprocess.TimeoutExpired:
        raise UpdateError("pacman 安装超时。")
    except OSError as exc:
        raise UpdateError("无法启动 pacman：" + str(exc))
    text = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
    if result.returncode != 0:
        raise UpdateError("pacman 安装失败：" + (text or f"返回状态 {result.returncode}"))
    return text


def update_application(
    *, current_version=None, fetch=fetch_manifest, opener=open_url,
    run=subprocess.run, staging_parent="/var/tmp",
):
    manifest = fetch(opener)
    target = manifest["version"]
    current = current_version or installed_version(run=run)
    if version_key(target) <= version_key(current):
        return False, f"当前已安装版本 {current}，无需更新。"
    staging = Path(tempfile.mkdtemp(prefix="mrid6-update-", dir=staging_parent))
    try:
        download_package(manifest, staging / manifest["file"], opener)
        verify_package(staging / manifest["file"], target)
        print(f"正在安装 {PACKAGE_NAME} {target}…", flush=True)
        output = install_package(staging / manifest["file"], run=run)
        if output:
            print(output, flush=True)
    finally:
        try:
            for entry in staging.iterdir():
                entry.unlink()
            staging.rmdir()
        except OSError:
            pass
    return True, (
        f"已安装“驯龙高手”{target}。请关闭并重新打开“驯龙高手”，"
        "并按提示注销重新登录或重启 Plasma；未自动重启电脑。"
    )


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args:
        raise SystemExit("This updater takes no arguments.")
    if os.geteuid() != 0:
        raise SystemExit("仅允许通过桌面授权更新。")
    try:
        _changed, message = update_application()
    except (UpdateError, OSError, ValueError) as exc:
        print("应用更新未完成：" + str(exc), file=sys.stderr, flush=True)
        return 1
    print(message, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())