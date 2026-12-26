"""No-root tests for GitHub Releases update checks and the fixed-source updater."""

from __future__ import annotations

from compression import zstd
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import unittest
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_updater

SPEC = importlib.util.spec_from_file_location(
    "update_application_test", ROOT / "update-application.py")
updater = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(updater)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False


class FakeOpener:
    def __init__(self, mapping):
        self.mapping = mapping
        self.urls = []

    def __call__(self, url, *, accept=None, timeout=20):
        self.urls.append(url)
        value = self.mapping.get(url)
        if value is None:
            raise urllib.error.URLError("模拟网络不通")
        if isinstance(value, BaseException):
            raise value
        return FakeResponse(value)


def valid_release(**overrides):
    asset = {
        "id": 424242,
        "name": "mrid6-gpu-mode-switch-2026.12.26-1-x86_64.pkg.tar.zst",
        "size": 100,
        "digest": "sha256:" + "a" * 64,
    }
    asset_overrides = overrides.pop("asset", None)
    if asset_overrides:
        asset.update(asset_overrides)
    release = {
        "tag_name": "v2026.12.26-1",
        "draft": False,
        "prerelease": False,
        "body": "更新说明",
        "assets": [asset],
    }
    release.update(overrides)
    return release


class VersionAndReleaseTest(unittest.TestCase):
    def test_version_ordering_and_validation(self):
        self.assertGreater(app_updater.version_key("2026.12.20-5"),
                           app_updater.version_key("2026.12.20-4"))
        self.assertGreater(app_updater.version_key("2026.12.21-1"),
                           app_updater.version_key("2026.12.20-9"))
        with self.assertRaises(app_updater.UpdateError):
            app_updater.version_key("../2026.12.20-5")

    def test_release_validation_accepts_valid_and_rejects_bad_fields(self):
        for module in (app_updater, updater):
            clean = module.validate_release(valid_release())
            self.assertEqual(clean["version"], "2026.12.26-1")
            self.assertEqual(clean["tag"], "v2026.12.26-1")
            self.assertEqual(clean["file"], valid_release()["assets"][0]["name"])
            self.assertEqual(clean["sha256"], "a" * 64)
            self.assertEqual(clean["asset_id"], 424242)
            bad_cases = [
                {"draft": True},
                {"draft": None},
                {"prerelease": True},
                {"prerelease": 1},
                {"tag_name": "2026.12.26-1"},
                {"tag_name": "v2026.12.26"},
                {"tag_name": "../v2026.12.26-1"},
                {"tag_name": "v2026.12.20-5"},
                {"assets": None},
                {"assets": []},
                {"assets": [{"id": 1, "name": "other.pkg.tar.zst", "size": 100,
                             "digest": "sha256:" + "a" * 64}]},
                {"assets": [
                    {"id": 1, "name": "mrid6-gpu-mode-switch-2026.12.26-1-x86_64.pkg.tar.zst",
                     "size": 100, "digest": "sha256:" + "a" * 64},
                    {"id": 2, "name": "mrid6-gpu-mode-switch-2026.12.26-1-x86_64.pkg.tar.zst",
                     "size": 100, "digest": "sha256:" + "b" * 64},
                ]},
                {"asset": {"id": 0}},
                {"asset": {"id": True}},
                {"asset": {"size": 0}},
                {"asset": {"size": True}},
                {"asset": {"size": 128 * 1024 * 1024 + 1}},
                {"asset": {"digest": None}},
                {"asset": {"digest": "md5:" + "a" * 32}},
                {"asset": {"digest": "sha256:" + "A" * 64}},
                {"asset": {"digest": "sha256:" + "a" * 63}},
                {"body": None},
            ]
            for bad in bad_cases:
                with self.subTest(module=module.__name__, field=bad):
                    with self.assertRaises(module.UpdateError):
                        module.validate_release(valid_release(**bad))
            with self.subTest(module=module.__name__, field="not a dict"):
                with self.assertRaises(module.UpdateError):
                    module.validate_release([])

    def test_fixed_urls_and_constants_match_package_version(self):
        self.assertEqual(app_updater.APP_VERSION, updater.APP_VERSION)
        self.assertEqual(app_updater.API_ROOT, updater.API_ROOT)
        self.assertEqual(app_updater.REPO, "vicseeyou/mrid6-module")
        self.assertEqual(app_updater.RELEASES_LATEST_URL,
                         "https://api.github.com/repos/vicseeyou/mrid6-module/releases/latest")
        self.assertEqual(app_updater.RELEASES_LATEST_URL, updater.RELEASES_LATEST_URL)
        self.assertIn("release-assets.githubusercontent.com", app_updater.ALLOWED_HOSTS)
        pkgbuild = (ROOT / "packaging" / "mrid6-gpu-mode-switch" / "PKGBUILD").read_text(
            encoding="utf-8")
        version = re.search(r"^pkgver=(\S+)$", pkgbuild, re.M).group(1)
        rel = re.search(r"^pkgrel=(\S+)$", pkgbuild, re.M).group(1)
        self.assertEqual(f"{version}-{rel}", app_updater.APP_VERSION)
        release = app_updater.validate_release(valid_release())
        api_url, web_url = app_updater.package_urls(release)
        self.assertTrue(api_url.startswith(
            "https://api.github.com/repos/vicseeyou/mrid6-module/releases/assets/"))
        self.assertTrue(web_url.startswith(
            "https://github.com/vicseeyou/mrid6-module/releases/download/v2026.12.26-1/"))
        self.assertEqual(release["release_url"],
                         "https://github.com/vicseeyou/mrid6-module/releases/tag/v2026.12.26-1")

    def test_url_policy_restricts_https_hosts_and_redirects(self):
        for module in (app_updater, updater):
            for good in ("https://api.github.com/x", "https://github.com/x",
                         "https://release-assets.githubusercontent.com/x",
                         "https://api.github.com:443/x"):
                with self.subTest(module=module.__name__, good=good):
                    self.assertTrue(module._is_allowed_url(good))
            for bad in ("http://api.github.com/x", "https://example.com/x",
                        "https://api.github.com:444/x", "https://user:pass@api.github.com/x",
                        "https://raw.githubusercontent.com/x", "file:///etc/passwd"):
                with self.subTest(module=module.__name__, bad=bad):
                    self.assertFalse(module._is_allowed_url(bad))
            handler = module._SafeRedirect()
            request = module.urllib.request.Request("https://api.github.com/x")
            req = handler.redirect_request(
                request, None, 302, "Found", {},
                "https://release-assets.githubusercontent.com/x")
            self.assertIsNotNone(req)
            with self.assertRaises(module.UpdateError):
                handler.redirect_request(
                    request, None, 302, "Found", {},
                    "https://example.com/x")


class CheckForUpdateTest(unittest.TestCase):
    def test_available_and_latest_and_error_states(self):
        result = app_updater.check_for_update(
            "2026.12.20-5", fetch=lambda: app_updater.validate_release(valid_release()))
        self.assertEqual(result["state"], "available")
        self.assertEqual(result["version"], "2026.12.26-1")
        self.assertEqual(result["tag"], "v2026.12.26-1")
        self.assertEqual(result["notes"], "更新说明")

        same = app_updater.check_for_update(
            "2026.12.26-1", fetch=lambda: app_updater.validate_release(valid_release()))
        self.assertEqual(same["state"], "latest")
        self.assertIn("2026.12.26-1", same["detail"])

        older = app_updater.check_for_update(
            "2027.01.01-1", fetch=lambda: app_updater.validate_release(valid_release()))
        self.assertEqual(older["state"], "latest")
        self.assertIn("高于发布版本", older["detail"])

        def broken():
            raise app_updater.UpdateError("尚未找到已发布的正式版本。")

        failed = app_updater.check_for_update("2026.12.20-5", fetch=broken)
        self.assertEqual(failed["state"], "error")
        self.assertIn("尚未找到已发布的正式版本", failed["detail"])

    def test_release_fetch_uses_fixed_latest_api_and_detects_404(self):
        raw = json.dumps(valid_release()).encode()
        opener = FakeOpener({app_updater.RELEASES_LATEST_URL: raw})
        fetched = app_updater.fetch_release(opener)
        self.assertEqual(fetched["version"], "2026.12.26-1")
        self.assertEqual(opener.urls, [app_updater.RELEASES_LATEST_URL])
        with self.assertRaises(app_updater.UpdateError):
            app_updater.fetch_release(FakeOpener({}))

        missing = FakeOpener({
            app_updater.RELEASES_LATEST_URL: urllib.error.HTTPError(
                app_updater.RELEASES_LATEST_URL, 404, "Not Found", {}, None),
        })
        with self.assertRaises(app_updater.UpdateError) as caught:
            app_updater.fetch_release(missing)
        self.assertIn("尚未找到已发布的正式版本", str(caught.exception))

        limited = FakeOpener({
            app_updater.RELEASES_LATEST_URL: urllib.error.HTTPError(
                app_updater.RELEASES_LATEST_URL, 403, "Forbidden", {}, None),
        })
        with self.assertRaises(app_updater.UpdateError) as caught:
            app_updater.fetch_release(limited)
        self.assertIn("HTTP 403", str(caught.exception))

    def test_draft_and_prerelease_are_never_installed(self):
        with self.assertRaises(app_updater.UpdateError):
            app_updater.fetch_release(FakeOpener({
                app_updater.RELEASES_LATEST_URL: json.dumps(
                    valid_release(draft=True)).encode(),
            }))
        with self.assertRaises(updater.UpdateError):
            updater.fetch_release(FakeOpener({
                updater.RELEASES_LATEST_URL: json.dumps(
                    valid_release(prerelease=True)).encode(),
            }))


def make_package(version="2026.12.26-1", *, overrides=None, omit=(), extras=()):
    files = {name: b"x" for name in updater.REQUIRED_PATHS}
    files[".PKGINFO"] = (
        "pkgname = mrid6-gpu-mode-switch\narch = x86_64\n"
        f"pkgver = {version}\nlicense = GPL-2.0-or-later\n"
    ).encode()
    for name in omit:
        files.pop(name)
    files.update(overrides or {})
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.mode = 0o644
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for info in extras:
            archive.addfile(info)
    return zstd.compress(raw.getvalue(), level=3)


class UpdaterDownloadVerifyTest(unittest.TestCase):
    def test_download_checks_size_and_sha256_and_falls_back(self):
        content = b"fake package"
        release = updater.validate_release(valid_release(asset={
            "size": len(content),
            "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
        }))
        api_url, web_url = updater.package_urls(release)
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / release["file"]
            opener = FakeOpener({api_url: content})
            updater.download_package(release, destination, opener)
            self.assertEqual(destination.read_bytes(), content)
            self.assertEqual(opener.urls, [api_url])

            with self.assertRaises(updater.UpdateError):
                updater.download_package(dict(release, sha256="0" * 64),
                                         destination, FakeOpener({api_url: content}))
            with self.assertRaises(updater.UpdateError):
                updater.download_package(dict(release, size=3),
                                         destination, FakeOpener({api_url: content}))
            self.assertFalse(destination.exists())

            fallback = FakeOpener({web_url: content})
            updater.download_package(release, destination, fallback)
            self.assertEqual(fallback.urls, [api_url, web_url])
            self.assertEqual(destination.read_bytes(), content)

    def test_verify_package_accepts_valid_package_with_directory(self):
        directory = tarfile.TarInfo("usr/lib/mrid6-gpu-mode-switch/")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package.pkg.tar.zst"
            path.write_bytes(make_package(extras=[directory]))
            fields = updater.verify_package(path, "2026.12.26-1")
        self.assertEqual(fields["pkgname"], "mrid6-gpu-mode-switch")
        self.assertEqual(fields["pkgver"], "2026.12.26-1")

    def test_verify_package_rejects_buildinfo_and_bad_members(self):
        cases = []
        cases.append(("buildinfo", dict(overrides={".BUILDINFO": b"installed = ..."})))
        cases.append(("missing file", dict(omit=("usr/lib/mrid6-gpu-mode-switch/app_updater.py",))))
        cases.append(("old version", dict(version="2026.12.20-5")))
        cases.append(("wrong name", dict(overrides={
            ".PKGINFO": b"pkgname = other\narch = x86_64\npkgver = 2026.12.26-1\n"})))
        cases.append(("wrong arch", dict(overrides={
            ".PKGINFO": b"pkgname = mrid6-gpu-mode-switch\narch = aarch64\npkgver = 2026.12.26-1\n"})))
        traversal = tarfile.TarInfo("../evil")
        traversal.size = 1
        cases.append(("traversal", dict(extras=[traversal])))
        link = tarfile.TarInfo("usr/evil")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        cases.append(("symlink", dict(extras=[link])))
        for label, options in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                if label == "traversal":
                    raw = io.BytesIO()
                    with tarfile.open(fileobj=raw, mode="w") as archive:
                        for name in sorted(updater.REQUIRED_PATHS):
                            data = (b"pkgname = mrid6-gpu-mode-switch\narch = x86_64\n"
                                    b"pkgver = 2026.12.26-1\n") if name == ".PKGINFO" else b"x"
                            info = tarfile.TarInfo(name)
                            info.size = len(data)
                            archive.addfile(info, io.BytesIO(data))
                        traversal_data = b"x"
                        extra = tarfile.TarInfo("../evil")
                        extra.size = len(traversal_data)
                        archive.addfile(extra, io.BytesIO(traversal_data))
                    path = Path(tmp) / "package.pkg.tar.zst"
                    path.write_bytes(zstd.compress(raw.getvalue(), level=3))
                elif label == "symlink":
                    path = Path(tmp) / "package.pkg.tar.zst"
                    path.write_bytes(make_package(extras=[link]))
                else:
                    path = Path(tmp) / "package.pkg.tar.zst"
                    path.write_bytes(make_package(**options))
                with self.assertRaises(updater.UpdateError):
                    updater.verify_package(path, "2026.12.26-1")

    def test_update_application_installs_verified_package_and_cleans_staging(self):
        package = make_package()
        release_raw = json.dumps(valid_release()).encode()
        release = updater.validate_release(valid_release(asset={
            "size": len(package),
            "digest": "sha256:" + hashlib.sha256(package).hexdigest(),
        }))
        mapping = {
            updater.RELEASES_LATEST_URL: json.dumps(valid_release(asset={
                "size": len(package),
                "digest": "sha256:" + hashlib.sha256(package).hexdigest(),
            })).encode(),
            updater.package_urls(release)[0]: package,
        }
        calls = []

        def run(args, **kwargs):
            calls.append(list(args))
            return type("Result", (), {"returncode": 0, "stdout": "安装成功", "stderr": ""})()

        with tempfile.TemporaryDirectory() as tmp:
            changed, message = updater.update_application(
                current_version="2026.12.20-5", opener=FakeOpener(mapping),
                run=run, staging_parent=tmp,
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertTrue(changed)
        self.assertIn("2026.12.26-1", message)
        self.assertEqual(calls, [["/usr/bin/pacman", "-U", "--noconfirm",
                                   calls[0][3]]])
        self.assertIn("mrid6-gpu-mode-switch-2026.12.26-1-x86_64.pkg.tar.zst", calls[0][3])
        self.assertTrue(release_raw)

    def test_update_application_skips_when_already_current(self):
        package = make_package()
        release_raw = json.dumps(valid_release(asset={
            "size": len(package),
            "digest": "sha256:" + hashlib.sha256(package).hexdigest(),
        })).encode()
        mapping = {updater.RELEASES_LATEST_URL: release_raw}
        called = []

        def run(args, **kwargs):
            called.append(list(args))
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        changed, message = updater.update_application(
            current_version="2026.12.26-1", opener=FakeOpener(mapping), run=run,
        )
        self.assertFalse(changed)
        self.assertIn("无需更新", message)
        self.assertEqual(called, [])

    def test_update_application_rejects_mismatched_package_before_pacman(self):
        package = make_package(version="2026.12.20-5")
        release = valid_release(asset={
            "size": len(package),
            "digest": "sha256:" + hashlib.sha256(package).hexdigest(),
        })
        mapping = {
            updater.RELEASES_LATEST_URL: json.dumps(release).encode(),
            updater.package_urls(updater.validate_release(release))[0]: package,
        }
        called = []

        def run(args, **kwargs):
            called.append(list(args))
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(updater.UpdateError):
                updater.update_application(
                    current_version="2026.12.20-5", opener=FakeOpener(mapping),
                    run=run, staging_parent=tmp,
                )
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(called, [])

    def test_installed_version_reads_pacman_and_rejects_arguments(self):
        def run(args, **kwargs):
            return type("Result", (), {
                "returncode": 0, "stdout": "mrid6-gpu-mode-switch 2026.12.20-5\n", "stderr": "",
            })()

        self.assertEqual(updater.installed_version(run=run), "2026.12.20-5")
        with self.assertRaises(SystemExit):
            updater.main(["https://example.com/evil.pkg.tar.zst"])
        with self.assertRaises(SystemExit):
            updater.main(["v2026.12.26-1"])


if __name__ == "__main__":
    unittest.main()