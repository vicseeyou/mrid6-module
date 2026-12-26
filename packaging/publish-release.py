#!/usr/bin/python3 -I
"""Create, verify and publish a GitHub Release for 驯龙高手.

This is a maintainer-only publishing helper.  It never runs as root, uses the
fixed public repository and a local token file (never a command-line token),
creates a draft Release first, uploads the package asset, verifies the uploaded
asset's size and SHA256, and only then publishes the Release.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request

PACKAGE_NAME = "mrid6-gpu-mode-switch"
REPO = "vicseeyou/mrid6-module"
API_ROOT = f"https://api.github.com/repos/{REPO}"
UPLOAD_ROOT = f"https://uploads.github.com/repos/{REPO}"
WEB_ROOT = f"https://github.com/{REPO}"
DEFAULT_TOKEN_FILE = "/tmp/opencode/mrid6-release-token"
MAX_RELEASE_BYTES = 4 * 1024 * 1024
MAX_PACKAGE_BYTES = 128 * 1024 * 1024
LOGIN_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
VERSION_RE = re.compile(r"^(\d{4})\.(\d{2})\.(\d{2})-(\d+)$")
DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
REQUIRED_PATHS = frozenset({
    ".PKGINFO",
    "usr/lib/mrid6-gpu-mode-switch/app_updater.py",
    "usr/lib/mrid6-gpu-mode-switch/maintenance_panel.py",
    "usr/lib/mrid6-module/mrid6-module-maintenance.py",
    "usr/lib/mrid6-module/mrid6-module-tools/update-application.py",
    "usr/lib/mrid6-gpu-mode-switch/plasma-nm/libplasmanm_internal.so",
})
ALLOWED_REDIRECT_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "uploads.github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
})


class ReleaseError(RuntimeError):
    """A safe-to-display publishing failure."""


@dataclass(frozen=True)
class PackageInfo:
    path: Path
    filename: str
    version: str
    size: int
    sha256: str


def read_version(pkgbuild_path):
    """Read pkgver/pkgrel from the single PKGBUILD used by this repository."""
    text = Path(pkgbuild_path).read_text(encoding="utf-8")
    pkgver = re.search(r"^pkgver=(\S+)$", text, re.M)
    pkgrel = re.search(r"^pkgrel=(\S+)$", text, re.M)
    if not pkgver or not pkgrel:
        raise ReleaseError("PKGBUILD 缺少 pkgver 或 pkgrel。")
    version = f"{pkgver.group(1)}-{pkgrel.group(1)}"
    if not VERSION_RE.fullmatch(version):
        raise ReleaseError("PKGBUILD 中的版本号格式无效。")
    return version


def expected_filename(version):
    if not VERSION_RE.fullmatch(version or ""):
        raise ReleaseError("版本号格式无效。")
    return f"{PACKAGE_NAME}-{version}-x86_64.pkg.tar.zst"


def validate_package(package_path, version):
    """Validate the built package before it is uploaded to GitHub Releases."""
    path = Path(package_path)
    filename = expected_filename(version)
    if path.name != filename:
        raise ReleaseError("软件包文件名与版本不一致。")
    try:
        info = path.lstat()
    except OSError as exc:
        raise ReleaseError("无法读取软件包：" + str(exc)) from exc
    if not stat.S_ISREG(info.st_mode):
        raise ReleaseError("软件包不是普通文件。")
    if not 0 < info.st_size <= MAX_PACKAGE_BYTES:
        raise ReleaseError("软件包大小无效。")
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        with tarfile.open(path, "r:zst") as archive:
            names = set()
            for member in archive.getmembers():
                name = member.name
                if member.isdir() and name.endswith("/"):
                    name = name[:-1]
                if (not name or name.startswith("/") or "\x00" in name
                        or any(part in ("", ".", "..") for part in name.split("/"))):
                    raise ReleaseError("软件包包含不安全的路径。")
                if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                    raise ReleaseError("软件包包含不支持的链接或特殊文件。")
                if name == ".BUILDINFO":
                    raise ReleaseError("软件包仍包含 .BUILDINFO，拒绝发布。")
                if name != ".PKGINFO" and name != ".INSTALL" and name != ".MTREE" and not (
                        name == "usr" or name.startswith("usr/")):
                    raise ReleaseError("软件包包含未知的顶层文件：" + name)
                if name in names:
                    raise ReleaseError("软件包包含重复条目：" + name)
                names.add(name)
            missing = sorted(REQUIRED_PATHS - names)
            if missing:
                raise ReleaseError("软件包缺少必需文件：" + "、".join(missing))
            metadata = archive.extractfile(".PKGINFO")
            if metadata is None:
                raise ReleaseError("软件包缺少 .PKGINFO。")
            text = metadata.read(64 * 1024).decode("utf-8", "replace")
    except ReleaseError:
        raise
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise ReleaseError("无法读取软件包：" + str(exc)) from exc
    fields = {}
    for line in text.splitlines():
        if " = " in line and not line.startswith("#"):
            key, value = line.split(" = ", 1)
            fields[key.strip()] = value.strip()
    if fields.get("pkgname") != PACKAGE_NAME:
        raise ReleaseError("软件包名称不是 mrid6-gpu-mode-switch。")
    if fields.get("arch") != "x86_64":
        raise ReleaseError("软件包架构不是 x86_64。")
    if fields.get("pkgver") != version:
        raise ReleaseError("软件包版本与 PKGBUILD 不一致。")
    return PackageInfo(path, filename, version, info.st_size, digest.hexdigest())


def load_token(token_path):
    """Read a single-line token from a user-only regular file."""
    path = Path(token_path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise ReleaseError("无法读取发布令牌文件。") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
        raise ReleaseError("发布令牌必须是当前用户拥有的普通文件。")
    if info.st_mode & 0o077:
        raise ReleaseError("发布令牌文件权限必须为 600（不能允许其他用户读取）。")
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ReleaseError("无法读取发布令牌文件。") from exc
    if not token or any(ch.isspace() for ch in token):
        raise ReleaseError("发布令牌文件格式无效。")
    return token


def make_body(notes, package):
    text = notes.strip()
    if not text:
        raise ReleaseError("Release 说明为空。")
    return (
        f"{text}\n\n---\n\n"
        f"安装包：`{package.filename}`\n\n"
        f"大小：{package.size} 字节\n\n"
        f"SHA256：`{package.sha256}`"
    )


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            parts = urllib.parse.urlsplit(newurl)
            port = parts.port
        except ValueError as exc:
            raise ReleaseError("发布请求重定向地址无效。") from exc
        if (parts.scheme != "https" or parts.hostname not in ALLOWED_REDIRECT_HOSTS
                or port not in (None, 443) or parts.username or parts.password):
            raise ReleaseError("发布请求重定向到了不受信任的主机。")
        result = super().redirect_request(req, fp, code, msg, headers, newurl)
        if result is not None and parts.hostname != urllib.parse.urlsplit(req.full_url).hostname:
            # Never forward the bearer token to a different host (for example
            # the signed storage URL used for Release asset downloads).
            result.remove_header("Authorization")
        return result


class PublishClient:
    """Small GitHub Releases API client; the token is only sent to GitHub."""

    def __init__(self, token, *, opener=urllib.request.urlopen, timeout=60):
        if not token or any(ch.isspace() for ch in token):
            raise ReleaseError("发布令牌格式无效。")
        self.token = token
        self._opener = opener
        self._timeout = timeout
        self._safe_opener = urllib.request.build_opener(_SafeRedirect)

    def _open(self, request, *, timeout):
        return self._opener(request, timeout=timeout)

    def _request(self, method, url, *, payload=None, headers=None,
                 timeout=60, accept_404=False):
        req_headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{PACKAGE_NAME}-publisher",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {self.token}",
        }
        req_headers.update(headers or {})
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            # Use the restricted opener so the bearer token can never follow a
            # redirect to a host other than GitHub.
            with self._safe_opener.open(request, timeout=timeout) as response:
                return response.status, response.read(MAX_RELEASE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raw = exc.read(4096)
            if accept_404 and exc.code == 404:
                return 404, raw
            message = ""
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("message"), str):
                    message = parsed["message"][:300]
            except (UnicodeDecodeError, ValueError):
                pass
            raise ReleaseError(
                f"GitHub API 请求失败（HTTP {exc.code}）" + (f"：{message}" if message else "")
            ) from exc
        except (OSError, urllib.error.URLError) as exc:
            raise ReleaseError("无法连接 GitHub API：" + str(exc)) from exc

    @staticmethod
    def _json(raw):
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ReleaseError("GitHub API 返回了无效的 JSON。") from exc
        if not isinstance(data, dict):
            raise ReleaseError("GitHub API 返回的发布信息格式无效。")
        return data

    def get_release_by_tag(self, tag):
        url = f"{API_ROOT}/releases/tags/{urllib.parse.quote(tag, safe='')}"
        status, raw = self._request("GET", url, timeout=30, accept_404=True)
        if status == 404:
            return None
        release = self._json(raw)
        if release.get("tag_name") != tag:
            raise ReleaseError("GitHub 返回的发布标签与请求不一致。")
        return release

    def get_release(self, release_id):
        url = f"{API_ROOT}/releases/{release_id}"
        status, raw = self._request("GET", url, timeout=30)
        if status != 200:
            raise ReleaseError(f"无法读取 Release（HTTP {status}）。")
        return self._json(raw)

    def create_draft(self, tag, name, body):
        payload = {
            "tag_name": tag,
            "target_commitish": "main",
            "name": name,
            "body": body,
            "draft": True,
            "prerelease": False,
            "generate_release_notes": False,
        }
        status, raw = self._request("POST", f"{API_ROOT}/releases", payload=payload)
        if status != 201:
            raise ReleaseError(f"创建草稿 Release 失败（HTTP {status}）。")
        return self._json(raw)

    def update_release(self, release_id, payload):
        status, raw = self._request("PATCH", f"{API_ROOT}/releases/{release_id}", payload=payload)
        if status != 200:
            raise ReleaseError(f"更新 Release 失败（HTTP {status}）。")
        return self._json(raw)

    def upload_asset(self, release_id, package):
        query = urllib.parse.urlencode({"name": package.filename})
        url = f"{UPLOAD_ROOT}/releases/{release_id}/assets?{query}"
        try:
            body = package.path.read_bytes()
        except OSError as exc:
            raise ReleaseError("无法读取待上传的软件包。") from exc
        if len(body) != package.size or hashlib.sha256(body).hexdigest() != package.sha256:
            raise ReleaseError("软件包在发布前发生变化。")
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{PACKAGE_NAME}-publisher",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/octet-stream",
        })
        try:
            with self._safe_opener.open(request, timeout=300) as response:
                status = response.status
                raw = response.read(MAX_RELEASE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            exc.read(4096)
            raise ReleaseError(f"上传 Release 附件失败（HTTP {exc.code}）。") from exc
        except (OSError, urllib.error.URLError) as exc:
            raise ReleaseError("上传 Release 附件失败：" + str(exc)) from exc
        if status != 201:
            raise ReleaseError(f"上传 Release 附件失败（HTTP {status}）。")
        return self._json(raw)

    def download_asset(self, asset_id, *, max_bytes, timeout=120):
        url = f"{API_ROOT}/releases/assets/{asset_id}"
        request = urllib.request.Request(url, headers={
            "Accept": "application/octet-stream",
            "User-Agent": f"{PACKAGE_NAME}-publisher",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {self.token}",
        })
        digest = hashlib.sha256()
        total = 0
        try:
            with self._safe_opener.open(request, timeout=timeout) as response:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ReleaseError("上传后的软件包附件大于预期大小。")
                    digest.update(chunk)
        except ReleaseError:
            raise
        except urllib.error.HTTPError as exc:
            raise ReleaseError(f"下载 Release 附件核对失败（HTTP {exc.code}）。") from exc
        except (OSError, urllib.error.URLError) as exc:
            raise ReleaseError("下载 Release 附件核对失败：" + str(exc)) from exc
        return total, digest.hexdigest()


def _asset_matches(asset, package):
    if not isinstance(asset, dict):
        return False, "附件信息格式无效。"
    if asset.get("name") != package.filename:
        return False, "附件文件名不匹配。"
    if asset.get("size") != package.size:
        return False, "附件大小不匹配。"
    digest = asset.get("digest")
    match = DIGEST_RE.fullmatch(digest) if isinstance(digest, str) else None
    if not match:
        return False, "附件缺少可用的 SHA256 摘要。"
    if match.group(1) != package.sha256:
        return False, "附件的 SHA256 摘要不匹配。"
    return True, ""


def _verify_asset(client, release, package, *, attempts=1, sleep=time.sleep):
    release_id = release.get("id")
    if isinstance(release_id, bool) or not isinstance(release_id, int) or release_id <= 0:
        raise ReleaseError("Release ID 无效。")
    last_error = "Release 中缺少匹配的软件包附件。"
    for attempt in range(attempts):
        current = client.get_release(release_id)
        assets = current.get("assets")
        if not isinstance(assets, list):
            raise ReleaseError("Release 缺少附件列表。")
        matches = [asset for asset in assets
                   if isinstance(asset, dict) and asset.get("name") == package.filename]
        if len(matches) > 1:
            raise ReleaseError("Release 中有多个同名软件包附件。")
        if len(matches) == 1:
            ok, reason = _asset_matches(matches[0], package)
            if ok:
                asset_id = matches[0].get("id")
                if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
                    raise ReleaseError("Release 附件 ID 无效。")
                size, digest = client.download_asset(asset_id, max_bytes=package.size)
                if size != package.size or digest != package.sha256:
                    raise ReleaseError("已上传附件的实际大小或 SHA256 与本地软件包不一致。")
                return current, matches[0]
            last_error = reason
        if attempt + 1 < attempts:
            sleep(1)
    raise ReleaseError("上传后的附件核对失败：" + last_error)


def publish_release(package, notes, client, *, sleep=time.sleep):
    """Create a draft if needed, upload, verify, then publish; safe if rerun."""
    tag = f"v{package.version}"
    body = make_body(notes, package)
    title = f"驯龙高手 {package.version}"
    existing = client.get_release_by_tag(tag)
    if existing is not None:
        release_id = existing.get("id")
        if isinstance(release_id, bool) or not isinstance(release_id, int) or release_id <= 0:
            raise ReleaseError("已存在同标签 Release，但 Release ID 无效。")
        draft = existing.get("draft")
        prerelease = existing.get("prerelease")
        if prerelease is not False or draft not in (True, False):
            raise ReleaseError("已存在同名预发布或状态异常的 Release，拒绝覆盖。")
        if draft is False:
            current, _asset = _verify_asset(client, existing, package, attempts=1)
            if current.get("tag_name") != tag:
                raise ReleaseError("已发布 Release 的标签不一致。")
            return {"status": "already", "tag": tag, "release_id": release_id,
                    "url": f"{WEB_ROOT}/releases/tag/{tag}"}
        assets = existing.get("assets")
        if not isinstance(assets, list):
            raise ReleaseError("已存在的草稿 Release 缺少附件列表。")
        names = [asset.get("name") if isinstance(asset, dict) else None for asset in assets]
        unexpected = [name for name in names if name != package.filename]
        if unexpected or names.count(package.filename) > 1:
            raise ReleaseError("已存在同名草稿 Release，但附件与预期不符，拒绝覆盖。")
        updated = client.update_release(release_id, {"body": body, "draft": True})
        if updated.get("draft") is not True or updated.get("tag_name") != tag:
            raise ReleaseError("更新草稿 Release 后状态异常。")
        release = updated
        if not names:
            uploaded = client.upload_asset(release_id, package)
            if uploaded.get("name") != package.filename:
                raise ReleaseError("上传的附件文件名异常。")
            attempts = 5
        else:
            # Existing same-name draft asset must match exactly before it is published.
            attempts = 1
    else:
        created = client.create_draft(tag, title, body)
        release_id = created.get("id")
        if (isinstance(release_id, bool) or not isinstance(release_id, int) or release_id <= 0
                or created.get("tag_name") != tag or created.get("draft") is not True
                or created.get("prerelease") is not False):
            raise ReleaseError("创建草稿 Release 后返回状态异常。")
        existing_assets = created.get("assets")
        if existing_assets not in (None, []):
            raise ReleaseError("新建草稿 Release 意外包含附件，拒绝继续。")
        uploaded = client.upload_asset(release_id, package)
        if uploaded.get("name") != package.filename:
            raise ReleaseError("上传的附件文件名异常。")
        release = created
        attempts = 5
    current, asset = _verify_asset(client, release, package, attempts=attempts, sleep=sleep)
    if (current.get("tag_name") != tag or current.get("draft") is not True
            or current.get("prerelease") is not False):
        raise ReleaseError("核对附件时 Release 状态异常，拒绝发布。")
    published = client.update_release(release_id, {"draft": False, "prerelease": False})
    if (published.get("draft") is not False or published.get("prerelease") is not False
            or published.get("tag_name") != tag):
        raise ReleaseError("发布 Release 后返回状态异常。")
    published_assets = published.get("assets")
    if not isinstance(published_assets, list) or not any(
            isinstance(item, dict) and item.get("name") == package.filename
            and item.get("size") == package.size
            and item.get("digest") == f"sha256:{package.sha256}"
            for item in published_assets):
        raise ReleaseError("Release 已发布，但无法确认附件摘要。")
    return {"status": "published", "tag": tag, "release_id": release_id,
            "asset_id": asset.get("id"), "url": f"{WEB_ROOT}/releases/tag/{tag}"}


def CLI(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--package", required=True)
    parser.add_argument("--notes")
    parser.add_argument("--token-file", default=os.environ.get(
        "MRID6_RELEASE_TOKEN_FILE", DEFAULT_TOKEN_FILE))
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        raise ReleaseError("请以桌面维护者用户运行发布脚本，不要使用 sudo。")
    root = Path(args.repo_root).resolve()
    version = read_version(root / "packaging" / "mrid6-gpu-mode-switch" / "PKGBUILD")
    package = validate_package(Path(args.package), version)
    notes_path = Path(args.notes) if args.notes else root / "updates" / "notes.txt"
    try:
        notes = notes_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseError("无法读取 Release 说明：" + str(exc)) from exc
    token = load_token(args.token_file)
    client = PublishClient(token)
    result = publish_release(package, notes, client)
    if result["status"] == "already":
        print(f"该版本已发布且附件校验一致，无需重复上传：{result['url']}", flush=True)
    else:
        print(f"已发布 {package.filename}（{package.size} 字节，SHA256 {package.sha256}）："
              f"{result['url']}", flush=True)
    return 0


def main(argv=None):
    try:
        return CLI(argv)
    except ReleaseError as exc:
        print("发布失败：" + str(exc), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())