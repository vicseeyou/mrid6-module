"""No-root tests for the public update manifest and fixed-source updater."""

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


def valid_manifest(**overrides):
    manifest = {
        "schema": 1,
        "package": "mrid6-gpu-mode-switch",
        "version": "2026.12.20-5",
        "file": "mrid6-gpu-mode-switch-2026.12.20-5-x86_64.pkg.tar.zst",
        "size": 100,
        "sha256": "a" * 64,
        "notes": "更新说明",
    }
    manifest.update(overrides)
    return manifest


class VersionAndManifestTest(unittest.TestCase):
    def test_version_ordering_and_validation(self):
        self.assertGreater(app_updater.version_key("2026.12.20-5"),
                           app_updater.version_key("2026.12.20-4"))
        self.assertGreater(app_updater.version_key("2026.12.21-1"),
                           app_updater.version_key("2026.12.20-9"))
        with self.assertRaises(app_updater.UpdateError):
            app_updater.version_key("../2026.12.20-5")

    def test_manifest_validation_accepts_valid_and_rejects_bad_fields(self):
        for module in (app_updater, updater):
            clean = module.validate_manifest(valid_manifest())
            self.assertEqual(clean["version"], "2026.12.20-5")
            self.assertEqual(clean["notes"], "更新说明")
            bad_cases = [
                {"schema": 2},
                {"package": "other"},
                {"version": "bad"},
                {"file": "other.pkg.tar.zst"},
                {"size": 0},
                {"size": True},
                {"sha256": "xyz"},
                {"notes": "x" * 2001},
                {"sha256": "A" * 64},
            ]
            for bad in bad_cases:
                with self.subTest(module=module.__name__, field=bad):
                    with self.assertRaises(module.UpdateError):
                        module.validate_manifest(valid_manifest(**bad))

    def test_fixed_urls_and_constants_match_package_version(self):
        self.assertEqual(app_updater.APP_VERSION, updater.APP_VERSION)
        self.assertEqual(app_updater.API_ROOT, updater.API_ROOT)
        self.assertEqual(app_updater.REPO, "vicseeyou/mrid6-module")
        pkgbuild = (ROOT / "packaging" / "mrid6-gpu-mode-switch" / "PKGBUILD").read_text(
            encoding="utf-8")
        version = re.search(r"^pkgver=(\S+)$", pkgbuild, re.M).group(1)
        rel = re.search(r"^pkgrel=(\S+)$", pkgbuild, re.M).group(1)
        self.assertEqual(f"{version}-{rel}", app_updater.APP_VERSION)
        self.assertTrue(app_updater.package_urls("2026.12.20-5")[0].startswith(
            "https://api.github.com/repos/vicseeyou/mrid6-module/contents/dist/"))
        self.assertTrue(app_updater.MANIFEST_URLS[0].startswith(
            "https://api.github.com/repos/vicseeyou/mrid6-module/contents/updates/latest.json"))


class CheckForUpdateTest(unittest.TestCase):
    def test_available_and_latest_and_error_states(self):
        result = app_updater.check_for_update(
            "2026.12.20-4", fetch=lambda: app_updater.validate_manifest(valid_manifest()))
        self.assertEqual(result["state"], "available")
        self.assertEqual(result["version"], "2026.12.20-5")
        self.assertEqual(result["notes"], "更新说明")

        same = app_updater.check_for_update(
            "2026.12.20-5", fetch=lambda: app_updater.validate_manifest(valid_manifest()))
        self.assertEqual(same["state"], "latest")
        self.assertIn("2026.12.20-5", same["detail"])

        older = app_updater.check_for_update(
            "2026.12.21-1", fetch=lambda: app_updater.validate_manifest(valid_manifest()))
        self.assertEqual(older["state"], "latest")

        def broken():
            raise app_updater.UpdateError("仓库尚未公开")

        failed = app_updater.check_for_update("2026.12.20-4", fetch=broken)
        self.assertEqual(failed["state"], "error")
        self.assertIn("仓库尚未公开", failed["detail"])

    def test_manifest_fetch_falls_back_to_raw_after_api_failure(self):
        raw = json.dumps(valid_manifest()).encode()
        opener = FakeOpener({app_updater.MANIFEST_URLS[1]: raw})
        fetched = app_updater.fetch_manifest(opener)
        self.assertEqual(fetched["version"], "2026.12.20-5")
        self.assertEqual(opener.urls, list(app_updater.MANIFEST_URLS))
        with self.assertRaises(app_updater.UpdateError):
            app_updater.fetch_manifest(FakeOpener({}))


def make_package(version="2026.12.20-5", *, overrides=None, omit=(), extras=()):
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
    def test_download_checks_size_and_sha256(self):
        content = b"fake package"
        manifest = {
            "version": "2026.12.20-5",
            "file": "mrid6-gpu-mode-switch-2026.12.20-5-x86_64.pkg.tar.zst",
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        url = updater.package_urls(manifest["version"])[0]
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / manifest["file"]
            opener = FakeOpener({url: content})
            updater.download_package(manifest, destination, opener)
            self.assertEqual(destination.read_bytes(), content)
            self.assertEqual(opener.urls, [url])

            with self.assertRaises(updater.UpdateError):
                updater.download_package(dict(manifest, sha256="0" * 64),
                                         destination, FakeOpener({url: content}))
            with self.assertRaises(updater.UpdateError):
                updater.download_package(dict(manifest, size=3),
                                         destination, FakeOpener({url: content}))

    def test_verify_package_accepts_valid_package_with_directory(self):
        directory = tarfile.TarInfo("usr/lib/mrid6-gpu-mode-switch/")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package.pkg.tar.zst"
            path.write_bytes(make_package(extras=[directory]))
            fields = updater.verify_package(path, "2026.12.20-5")
        self.assertEqual(fields["pkgname"], "mrid6-gpu-mode-switch")
        self.assertEqual(fields["pkgver"], "2026.12.20-5")

    def test_verify_package_rejects_buildinfo_and_bad_members(self):
        cases = []
        cases.append(("buildinfo", dict(overrides={".BUILDINFO": b"installed = ..."})))
        cases.append(("missing file", dict(omit=("usr/lib/mrid6-gpu-mode-switch/app_updater.py",))))
        cases.append(("old version", dict(version="2026.12.20-4")))
        cases.append(("wrong name", dict(overrides={
            ".PKGINFO": b"pkgname = other\narch = x86_64\npkgver = 2026.12.20-5\n"})))
        cases.append(("wrong arch", dict(overrides={
            ".PKGINFO": b"pkgname = mrid6-gpu-mode-switch\narch = aarch64\npkgver = 2026.12.20-5\n"})))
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
                    path = Path(tmp) / "package.pkg.tar.zst"
                    raw = io.BytesIO()
                    with tarfile.open(fileobj=raw, mode="w") as archive:
                        for name in sorted(updater.REQUIRED_PATHS):
                            data = (b"pkgname = mrid6-gpu-mode-switch\narch = x86_64\n"
                                    b"pkgver = 2026.12.20-5\n") if name == ".PKGINFO" else b"x"
                            info = tarfile.TarInfo(name)
                            info.size = len(data)
                            archive.addfile(info, io.BytesIO(data))
                        traversal_data = b"x"
                        extra = tarfile.TarInfo("../evil")
                        extra.size = len(traversal_data)
                        archive.addfile(extra, io.BytesIO(traversal_data))
                    path.write_bytes(zstd.compress(raw.getvalue(), level=3))
                elif label == "symlink":
                    path = Path(tmp) / "package.pkg.tar.zst"
                    path.write_bytes(make_package(extras=[link]))
                else:
                    path = Path(tmp) / "package.pkg.tar.zst"
                    path.write_bytes(make_package(**options))
                with self.assertRaises(updater.UpdateError):
                    updater.verify_package(path, "2026.12.20-5")

    def test_update_application_installs_verified_package_and_cleans_staging(self):
        package = make_package()
        manifest_raw = json.dumps(valid_manifest(
            size=len(package), sha256=hashlib.sha256(package).hexdigest())).encode()
        mapping = {
            updater.MANIFEST_URLS[0]: manifest_raw,
            updater.package_urls("2026.12.20-5")[0]: package,
        }
        calls = []

        def run(args, **kwargs):
            calls.append(list(args))
            return type("Result", (), {"returncode": 0, "stdout": "安装成功", "stderr": ""})()

        with tempfile.TemporaryDirectory() as tmp:
            changed, message = updater.update_application(
                current_version="2026.12.20-4", opener=FakeOpener(mapping),
                run=run, staging_parent=tmp,
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertTrue(changed)
        self.assertIn("2026.12.20-5", message)
        self.assertEqual(calls, [["/usr/bin/pacman", "-U", "--noconfirm",
                                   calls[0][3]]])
        self.assertIn("mrid6-gpu-mode-switch-2026.12.20-5-x86_64.pkg.tar.zst", calls[0][3])

    def test_update_application_skips_when_already_current(self):
        package = make_package()
        manifest_raw = json.dumps(valid_manifest(
            size=len(package), sha256=hashlib.sha256(package).hexdigest())).encode()
        mapping = {updater.MANIFEST_URLS[0]: manifest_raw}
        called = []

        def run(args, **kwargs):
            called.append(list(args))
            return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        changed, message = updater.update_application(
            current_version="2026.12.20-5", opener=FakeOpener(mapping), run=run,
        )
        self.assertFalse(changed)
        self.assertIn("无需更新", message)
        self.assertEqual(called, [])

    def test_installed_version_reads_pacman_and_rejects_arguments(self):
        def run(args, **kwargs):
            return type("Result", (), {
                "returncode": 0, "stdout": "mrid6-gpu-mode-switch 2026.12.20-5\n", "stderr": "",
            })()

        self.assertEqual(updater.installed_version(run=run), "2026.12.20-5")
        with self.assertRaises(SystemExit):
            updater.main(["https://example.com/evil.pkg.tar.zst"])


if __name__ == "__main__":
    unittest.main()