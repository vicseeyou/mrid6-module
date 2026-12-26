#!/usr/bin/python3 -I
"""Download and install a newer 驯龙高手 package from GitHub Releases.

The root dispatcher calls this tool without arguments.  It never accepts a URL,
path or version from the caller: it reads the fixed public Releases API,
validates the attached package size, SHA256 and archive metadata, then runs
pacman -U.  It does not restart the application or the computer.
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
APP_VERSION = "2026.12.26-1"
REPO = "vicseeyou/mrid6-module"
API_ROOT = f"https://api.github.com/repos/{REPO}"
RELEASES_LATEST_URL = f"{API_ROOT}/releases/latest"
ALLOWED_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
})
MAX_RELEASE_BYTES = 512 * 1024
MAX_PACKAGE_BYTES = 128 * 1024 * 1024
VERSION_RE = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})-(\d+)$")
TAG_RE = re.compile(r"^v(\d{4})\.(\d{2})\.(\d{2})-(\d+)$")
DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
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


def release_tag(version):
    version_key(version)
    return f"v{version}"


def validate_release(data):
    """Validate a GitHub Releases API response and return clean fields."""
    if not isinstance(data, dict):
        raise UpdateError("更新信息格式无效。")
    if data.get("draft") is not False or data.get("prerelease") is not False:
        raise UpdateError("只接受已发布的正式版本，不安装草稿或预发布版本。")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not TAG_RE.fullmatch(tag):
        raise UpdateError("发布标签格式无效。")
    version = tag[1:]
    filename = package_filename(version)
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("更新信息缺少软件包附件列表。")
    matches = [asset for asset in assets
               if isinstance(asset, dict) and asset.get("name") == filename]
    if len(matches) != 1:
        raise UpdateError("发布中缺少唯一匹配当前版本的软件包附件。")
    asset = matches[0]
    size = asset.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= MAX_PACKAGE_BYTES:
        raise UpdateError("发布附件中的软件包大小无效。")
    digest = asset.get("digest")
    match = DIGEST_RE.fullmatch(digest) if isinstance(digest, str) else None
    if not match:
        raise UpdateError("发布附件缺少可用的 SHA256 摘要。")
    asset_id = asset.get("id")
    if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
        raise UpdateError("发布附件 ID 无效。")
    notes = data.get("body", "")
    if not isinstance(notes, str):
        raise UpdateError("更新说明格式无效。")
    return {
        "version": version,
        "tag": tag,
        "file": filename,
        "size": size,
        "sha256": match.group(1),
        "asset_id": asset_id,
    }


def package_urls(release):
    asset_id = release.get("asset_id")
    if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
        raise UpdateError("发布附件 ID 无效。")
    version = release.get("version")
    filename = package_filename(version)
    if release.get("file") != filename:
        raise UpdateError("发布附件文件名与版本不匹配。")
    tag = release_tag(version)
    return (
        f"{API_ROOT}/releases/assets/{asset_id}",
        f"https://github.com/{REPO}/releases/download/{tag}/{filename}",
    )


def _is_allowed_url(url):
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname in ALLOWED_HOSTS
        and port in (None, 443)
        and not parts.username
        and not parts.password
    )


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_allowed_url(newurl):
            raise UpdateError("更新地址重定向到了不受信任的主机。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url, *, accept=None, timeout=20):
    if not _is_allowed_url(url):
        raise UpdateError("更新只允许使用固定的 HTTPS 地址。")
    headers = {"User-Agent": f"{PACKAGE_NAME}/{APP_VERSION}"}
    if accept:
        headers["Accept"] = accept
    opener = urllib.request.build_opener(_SafeRedirect)
    return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)


def fetch_release(opener=open_url):
    """Fetch and validate the latest published GitHub Release."""
    try:
        with opener(RELEASES_LATEST_URL,
                    accept="application/vnd.github+json") as response:
            raw = response.read(MAX_RELEASE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("尚未找到已发布的正式版本。") from exc
        raise UpdateError(f"无法获取更新信息（HTTP {exc.code}），请稍后重试。") from exc
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise UpdateError("无法获取更新信息，请检查网络连接：" + str(exc)) from exc
    if len(raw) > MAX_RELEASE_BYTES:
        raise UpdateError("更新信息过大。")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError("更新信息格式无效。") from exc
    return validate_release(data)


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


def download_package(release, destination, opener=open_url):
    """Download the fixed Release asset into a new file and validate it."""
    destination = Path(destination)
    errors = []
    for url in package_urls(release):
        try:
            is_api_asset = "/releases/assets/" in url
            accept = "application/octet-stream" if is_api_asset else None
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
                    if size > release["size"]:
                        raise UpdateError("下载的软件包大于发布附件中的大小。")
                    digest.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if size != release["size"]:
                raise UpdateError("下载的软件包大小与发布附件不一致。")
            if digest.hexdigest() != release["sha256"]:
                raise UpdateError("下载软件包的 SHA256 校验失败。")
            return destination
        except (OSError, UpdateError, urllib.error.URLError) as exc:
            errors.append(str(exc))
    try:
        destination.unlink()
    except OSError:
        pass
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
        raise UpdateError("软件包版本与发布标签不一致。")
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
    *, current_version=None, fetch=fetch_release, opener=open_url,
    run=subprocess.run, staging_parent="/var/tmp",
):
    release = fetch(opener)
    target = release["version"]
    current = current_version or installed_version(run=run)
    if version_key(target) <= version_key(current):
        return False, f"当前已安装版本 {current}，无需更新。"
    staging = Path(tempfile.mkdtemp(prefix="mrid6-update-", dir=staging_parent))
    try:
        download_package(release, staging / release["file"], opener)
        verify_package(staging / release["file"], target)
        print(f"正在安装 {PACKAGE_NAME} {target}…", flush=True)
        output = install_package(staging / release["file"], run=run)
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