"""Tests for package build helpers: .BUILDINFO stripping and Release publishing."""

from __future__ import annotations

from compression import zstd
import gzip
import hashlib
import importlib.util
import io
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


strip = _load("mrid6_strip_buildinfo", "packaging/strip-buildinfo.py")
publisher = _load("mrid6_publish_release", "packaging/publish-release.py")


def make_raw_package(version="2026.12.26-1", *, buildinfo=True, omit=(), symlink=False):
    names = set(publisher.REQUIRED_PATHS)
    names.discard(".PKGINFO")
    names.update({"usr", "usr/bin/example"})
    names -= set(omit)
    entries = {}
    if buildinfo:
        entries[".BUILDINFO"] = (
            b"format = 2\nbuilddir = /build/private\n"
            b"installed = firefox-1.0-1-x86_64\n"
        )
    entries[".PKGINFO"] = (
        "pkgname = mrid6-gpu-mode-switch\narch = x86_64\n"
        f"pkgver = {version}\n"
    ).encode()
    mtree = (
        b"#mtree\n/set type=file uid=0 gid=0 mode=644\n"
        b"./.BUILDINFO time=1798273378.0 size=80 sha256digest=" + b"0" * 64 + b"\n"
        b"./.PKGINFO time=1798273378.0 size=60 sha256digest=" + b"1" * 64 + b"\n"
        b"./usr time=1798273378.0 mode=755 type=dir\n"
    )
    entries[".MTREE"] = gzip.compress(mtree, compresslevel=9, mtime=0)
    for name in sorted(names):
        if "/" in name:
            entries[name] = b"x"
    entries["usr/bin/example"] = b"payload"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            info.mtime = 1798273378
            info.mode = 0o755 if name in (".MTREE",) else 0o644
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if symlink:
            link = tarfile.TarInfo("usr/evil")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            archive.addfile(link)
    return raw.getvalue()


class StripBuildinfoTest(unittest.TestCase):
    def test_removes_buildinfo_and_mtree_entry_but_keeps_payload(self):
        original = make_raw_package()
        cleaned = strip.strip_buildinfo(zstd.compress(original, level=3))
        with tarfile.open(fileobj=io.BytesIO(zstd.decompress(cleaned)), mode="r:") as archive:
            members = {member.name.rstrip("/"): member for member in archive.getmembers()}
            self.assertNotIn(".BUILDINFO", members)
            self.assertIn(".PKGINFO", members)
            self.assertIn(".MTREE", members)
            self.assertIn("usr/bin/example", members)
            self.assertEqual(members["usr/bin/example"].mode, 0o644)
            self.assertEqual(members["usr/bin/example"].uid, 0)
            self.assertEqual(archive.extractfile(members["usr/bin/example"]).read(), b"payload")
            mtree = gzip.decompress(archive.extractfile(members[".MTREE"]).read())
        self.assertNotIn(b"./.BUILDINFO", mtree)
        self.assertIn(b"./.PKGINFO", mtree)
        self.assertTrue(mtree.startswith(b"#mtree\n"))

    def test_strip_is_idempotent_and_writes_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mrid6-gpu-mode-switch-2026.12.26-1-x86_64.pkg.tar.zst"
            path.write_bytes(zstd.compress(make_raw_package(), level=3))
            self.assertTrue(strip.strip_package(path))
            first = path.read_bytes()
            self.assertFalse(strip.strip_package(path))
            self.assertEqual(path.read_bytes(), first)
            with tarfile.open(path, "r:zst") as archive:
                self.assertNotIn(".BUILDINFO", archive.getnames())

    def test_rejects_non_zstd_input(self):
        with self.assertRaises(ValueError):
            strip.strip_buildinfo(b"not a package")


class PublishHelpersTest(unittest.TestCase):
    def write_package(self, tmp, version="2026.12.26-1", **options):
        target = Path(tmp)
        target.mkdir(parents=True, exist_ok=True)
        path = target / publisher.expected_filename(version)
        raw = make_raw_package(version, **options)
        if options.get("buildinfo", True):
            raw = zstd.decompress(strip.strip_buildinfo(zstd.compress(raw, level=3)))
        path.write_bytes(zstd.compress(raw, level=3))
        return path

    def test_reads_version_and_validates_clean_package(self):
        pkgbuild = ROOT / "packaging" / "mrid6-gpu-mode-switch" / "PKGBUILD"
        version = publisher.read_version(pkgbuild)
        text = pkgbuild.read_text(encoding="utf-8")
        pkgver = re.search(r"^pkgver=(\S+)$", text, re.M).group(1)
        pkgrel = re.search(r"^pkgrel=(\S+)$", text, re.M).group(1)
        self.assertEqual(version, f"{pkgver}-{pkgrel}")
        self.assertEqual(publisher.expected_filename(version),
                         f"mrid6-gpu-mode-switch-{version}-x86_64.pkg.tar.zst")
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_package(tmp, version)
            info = publisher.validate_package(path, version)
            self.assertEqual(info.filename, path.name)
            self.assertEqual(info.version, version)
            self.assertEqual(info.size, path.stat().st_size)
            self.assertEqual(info.sha256, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_rejects_buildinfo_bad_name_missing_files_and_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            with_buildinfo = Path(tmp) / publisher.expected_filename("2026.12.26-1")
            with_buildinfo.write_bytes(zstd.compress(make_raw_package(), level=3))
            with self.assertRaises(publisher.ReleaseError):
                publisher.validate_package(with_buildinfo, "2026.12.26-1")
            wrong_name = Path(tmp) / "other.pkg.tar.zst"
            wrong_name.write_bytes(with_buildinfo.read_bytes())
            with self.assertRaises(publisher.ReleaseError):
                publisher.validate_package(wrong_name, "2026.12.26-1")
            missing = self.write_package(tmp + "/missing", omit=(
                "usr/lib/mrid6-gpu-mode-switch/app_updater.py",))
            with self.assertRaises(publisher.ReleaseError):
                publisher.validate_package(missing, "2026.12.26-1")
            wrong_version = self.write_package(tmp + "/wrong", version="2026.12.20-5")
            with self.assertRaises(publisher.ReleaseError):
                publisher.validate_package(wrong_version, "2026.12.26-1")
            link = self.write_package(tmp + "/link", symlink=True)
            with self.assertRaises(publisher.ReleaseError):
                publisher.validate_package(link, "2026.12.26-1")

    def test_token_file_must_be_user_only_regular_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "token"
            token.write_text("dummy-token\n", encoding="utf-8")
            token.chmod(0o600)
            self.assertEqual(publisher.load_token(token), "dummy-token")
            token.chmod(0o644)
            with self.assertRaises(publisher.ReleaseError):
                publisher.load_token(token)
            token.chmod(0o600)
            token.write_text("two words\n", encoding="utf-8")
            with self.assertRaises(publisher.ReleaseError):
                publisher.load_token(token)
            link = Path(tmp) / "token-link"
            link.symlink_to(token)
            with self.assertRaises(publisher.ReleaseError):
                publisher.load_token(link)

    def test_redirect_handler_rejects_unknown_hosts_and_drops_token(self):
        handler = publisher._SafeRedirect()
        import urllib.request
        request = urllib.request.Request(
            "https://api.github.com/x",
            headers={"Authorization": "Bearer dummy", "User-Agent": "test"},
        )
        redirected = handler.redirect_request(
            request, None, 302, "Found", {},
            "https://release-assets.githubusercontent.com/x")
        self.assertIsNotNone(redirected)
        self.assertNotIn("Authorization", redirected.headers)
        same_host = handler.redirect_request(
            request, None, 302, "Found", {}, "https://api.github.com/y")
        self.assertEqual(same_host.headers.get("Authorization"), "Bearer dummy")
        with self.assertRaises(publisher.ReleaseError):
            handler.redirect_request(
                request, None, 302, "Found", {}, "https://example.com/x")
        with self.assertRaises(publisher.ReleaseError):
            handler.redirect_request(
                request, None, 302, "Found", {}, "http://api.github.com/x")

    def test_body_contains_notes_and_package_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_package(tmp)
            info = publisher.validate_package(path, "2026.12.26-1")
        body = publisher.make_body("  修复更新检查。  \n", info)
        self.assertIn("修复更新检查。", body)
        self.assertIn(info.filename, body)
        self.assertIn(str(info.size), body)
        self.assertIn(info.sha256, body)
        with self.assertRaises(publisher.ReleaseError):
            publisher.make_body("  \n", info)


class FakeClient:
    def __init__(self, *, package, existing=None, upload_digest=None,
                 upload_size=None, publish_drop_asset=False):
        self.package = package
        self.release = existing
        self.upload_digest = upload_digest
        self.upload_size = upload_size
        self.publish_drop_asset = publish_drop_asset
        self.calls = []
        self._next_id = 100

    def get_release_by_tag(self, tag):
        self.calls.append(("get_by_tag", tag))
        return self.release

    def create_draft(self, tag, name, body):
        self.calls.append(("create_draft", tag, name, body))
        self.release = {
            "id": 7, "tag_name": tag, "name": name, "body": body,
            "draft": True, "prerelease": False, "assets": [],
        }
        return dict(self.release)

    def update_release(self, release_id, payload):
        self.calls.append(("update_release", release_id, dict(payload)))
        assert release_id == self.release["id"]
        self.release.update(payload)
        if payload.get("draft") is False and self.publish_drop_asset:
            self.release["assets"] = []
        return dict(self.release, assets=list(self.release.get("assets", [])))

    def upload_asset(self, release_id, package):
        self.calls.append(("upload_asset", release_id, package.filename))
        asset = {
            "id": 99, "name": package.filename,
            "size": self.upload_size if self.upload_size is not None else package.size,
            "digest": ("sha256:" + self.upload_digest if self.upload_digest is not None
                       else "sha256:" + package.sha256),
        }
        self.release.setdefault("assets", []).append(asset)
        return dict(asset)

    def get_release(self, release_id):
        self.calls.append(("get_release", release_id))
        return dict(self.release, assets=[dict(asset) for asset in self.release.get("assets", [])])

    def download_asset(self, asset_id, *, max_bytes):
        self.calls.append(("download_asset", asset_id))
        return self.package.size, self.package.sha256


class PublishReleaseTest(unittest.TestCase):
    def package(self, tmp):
        path = Path(tmp) / publisher.expected_filename("2026.12.26-1")
        path.write_bytes(zstd.compress(make_raw_package(buildinfo=False), level=3))
        return publisher.validate_package(path, "2026.12.26-1")

    def test_creates_draft_uploads_verifies_then_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(tmp)
        client = FakeClient(package=package)
        result = publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["tag"], "v2026.12.26-1")
        kinds = [call[0] for call in client.calls]
        self.assertEqual(kinds, [
            "get_by_tag", "create_draft", "upload_asset", "get_release",
            "download_asset", "update_release",
        ])
        self.assertIn("create_draft", kinds)
        self.assertEqual(kinds[0], "get_by_tag")
        self.assertEqual(kinds[-1], "update_release")
        self.assertEqual(kinds[-3:-1], ["get_release", "download_asset"])
        self.assertEqual(client.calls[-1][2], {"draft": False, "prerelease": False})
        self.assertIs(client.release["draft"], False)
        self.assertEqual(client.release["assets"][0]["digest"], "sha256:" + package.sha256)

    def test_failed_upload_verification_never_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(tmp)
        client = FakeClient(package=package, upload_digest="0" * 64)
        with self.assertRaises(publisher.ReleaseError):
            publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)
        self.assertNotIn("update_release", [call[0] for call in client.calls])
        self.assertIs(client.release["draft"], True)

    def test_failed_size_verification_never_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(tmp)
        client = FakeClient(package=package, upload_size=package.size + 1)
        with self.assertRaises(publisher.ReleaseError):
            publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)
        self.assertNotIn("update_release", [call[0] for call in client.calls])

    def test_rerun_on_published_release_verifies_and_does_not_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(tmp)
        published = {
            "id": 7, "tag_name": "v2026.12.26-1", "draft": False, "prerelease": False,
            "assets": [{"id": 99, "name": package.filename, "size": package.size,
                        "digest": "sha256:" + package.sha256}],
        }
        client = FakeClient(package=package, existing=published)
        result = publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)
        self.assertEqual(result["status"], "already")
        kinds = [call[0] for call in client.calls]
        self.assertEqual(kinds, ["get_by_tag", "get_release", "download_asset"])

    def test_rerun_on_published_release_with_bad_digest_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(tmp)
        published = {
            "id": 7, "tag_name": "v2026.12.26-1", "draft": False, "prerelease": False,
            "assets": [{"id": 99, "name": package.filename, "size": package.size,
                        "digest": "sha256:" + "0" * 64}],
        }
        client = FakeClient(package=package, existing=published)
        with self.assertRaises(publisher.ReleaseError):
            publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)

    def test_existing_draft_reuses_matching_asset_and_rejects_surprises(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(tmp)
        matching = {
            "id": 7, "tag_name": "v2026.12.26-1", "draft": True, "prerelease": False,
            "assets": [{"id": 99, "name": package.filename, "size": package.size,
                        "digest": "sha256:" + package.sha256}],
        }
        client = FakeClient(package=package, existing=matching)
        result = publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)
        self.assertEqual(result["status"], "published")
        kinds = [call[0] for call in client.calls]
        self.assertNotIn("upload_asset", kinds)
        self.assertIn("update_release", kinds)

        unexpected = {
            "id": 7, "tag_name": "v2026.12.26-1", "draft": True, "prerelease": False,
            "assets": [{"id": 99, "name": "other.pkg.tar.zst", "size": package.size,
                        "digest": "sha256:" + package.sha256}],
        }
        client = FakeClient(package=package, existing=unexpected)
        with self.assertRaises(publisher.ReleaseError):
            publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)

        prerelease = dict(matching, prerelease=True)
        client = FakeClient(package=package, existing=prerelease)
        with self.assertRaises(publisher.ReleaseError):
            publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)

    def test_publish_must_confirm_asset_is_present_after_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(tmp)
        client = FakeClient(package=package, publish_drop_asset=True)
        with self.assertRaises(publisher.ReleaseError):
            publisher.publish_release(package, "更新说明", client, sleep=lambda _s: None)


if __name__ == "__main__":
    unittest.main()